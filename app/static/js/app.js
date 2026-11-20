/* GSaralCloud MRA Platform — dashboard */

const TOKEN = sessionStorage.getItem('gsc_token');
if (!TOKEN) window.location.href = '/';

let LAST = null;   // most recent run result

const $  = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { Authorization: 'Bearer ' + TOKEN, ...(opts.headers || {}) }
  });
  if (res.status === 401) { sessionStorage.clear(); window.location.href = '/'; return; }
  if (!res.ok) {
    const d = await res.json().catch(() => ({}));
    throw new Error(d.detail || `${res.status} ${res.statusText}`);
  }
  return res.json();
}

const esc = (s) => String(s ?? '').replace(/[&<>"']/g,
  c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));
const num = (n, d = 0) => (n === null || n === undefined || isNaN(n))
  ? '&mdash;' : Number(n).toLocaleString('en-US',
      { minimumFractionDigits: d, maximumFractionDigits: d });
const money = (n) => '$' + num(n, 0);
const pct = (n, d = 1) => (n === null || n === undefined) ? '&mdash;' : Number(n).toFixed(d) + '%';

function statCard(v, l, x = '', cls = '') {
  return `<div class="stat ${cls}"><div class="v">${v}</div>
    <div class="l">${l}</div>${x ? `<div class="x">${x}</div>` : ''}</div>`;
}
function barCell(frac, cls = '') {
  const p = Math.max(0, Math.min(1, frac)) * 100;
  return `<div class="bar ${cls}"><i style="width:${p.toFixed(1)}%"></i></div>`;
}

/* ── Tabs ─────────────────────────────────────────────────────────── */

$$('.tab').forEach(t => t.addEventListener('click', () => {
  $$('.tab').forEach(x => x.classList.remove('active'));
  $$('.panel').forEach(x => x.classList.remove('active'));
  t.classList.add('active');
  $('#panel-' + t.dataset.panel).classList.add('active');
  const p = t.dataset.panel;
  if (p === 'live')   { loadTopology().then(renderGraph); }
  if (p === 'observ') loadObservability();
  if (p === 'tools')  loadTools();
  if (p === 'memory') loadMemory();
}));

$('#logoutBtn').addEventListener('click', async () => {
  await fetch('/api/logout', { method: 'POST' });
  sessionStorage.clear();
  window.location.href = '/';
});

/* Client name follows the chosen file unless the user has typed one.
   Mirrors mra/workflow.py::client_name_from_filename. */
const FILENAME_NOISE = new Set(['inventory', 'inv', 'workload', 'workloads', 'server',
  'servers', 'data', 'raw', 'export', 'extract', 'template', 'mra', 'poc', 'aws',
  'migration', 'assessment', 'final', 'copy', 'draft', 'latest', 'updated', 'new',
  'cmdb', 'rvtools', 'list']);
function clientNameFromFile(name) {
  const stem = String(name || '').replace(/\.[A-Za-z0-9]{2,5}$/, '').replace(/\(\d+\)/g, ' ');
  return stem.split(/[\s_\-.]+/).filter(w => w
      && !FILENAME_NOISE.has(w.toLowerCase())
      && !/^v?\d+([a-z]{0,2})?$/.test(w.toLowerCase()))
    .map(w => /[A-Z]/.test(w) ? w : w.charAt(0).toUpperCase() + w.slice(1))
    .join(' ').slice(0, 80);
}
let clientNameTyped = false;
$('#clientName').addEventListener('input', () => {
  clientNameTyped = $('#clientName').value.trim() !== '';
});

$('#fileInput').addEventListener('change', (e) => {
  const f = e.target.files[0];
  if (!clientNameTyped) $('#clientName').value = f ? clientNameFromFile(f.name) : '';
  $('#uploadNote').innerHTML = f
    ? `Selected <strong>${esc(f.name)}</strong> (${(f.size / 1024).toFixed(0)} KB).
       Column names are resolved by alias, so no reformatting is needed.`
    : 'No file selected &mdash; the bundled GreenTech inventory will be used.';
});

/* ── Bootstrap ────────────────────────────────────────────────────── */

let UPLOADS_ALLOWED = true;

(async function init() {
  $('#userLabel').textContent = sessionStorage.getItem('gsc_user') || '';
  try {
    const c = await api('/api/config');
    const p = $('#providerPill');
    p.textContent = c.llm_provider === 'anthropic' ? 'Claude (live)' : 'Mock provider';
    if (c.llm_provider === 'anthropic') p.classList.add('live');
    $('#envPill').textContent = c.environment;

    UPLOADS_ALLOWED = c.allow_uploads !== false;
    if (!UPLOADS_ALLOWED) {
      // The server rejects an uploaded file regardless of what this does —
      // this only removes the temptation to try. See app/main.py::start_run.
      $('#fileInputField').style.display = 'none';
      $('#sheetNameField').style.display = 'none';
      $('#assessIntro').style.display = 'none';
      $('#uploadNote').hidden = true;
      $('#lockedNote').hidden = false;
    }
  } catch (e) { console.error(e); }
  loadRuns();
})();

/* ── Run ──────────────────────────────────────────────────────────── */

$('#runBtn').addEventListener('click', async () => {
  const btn = $('#runBtn');
  const err = $('#runError');
  err.hidden = true;
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>Running seven agents…';
  $('#runProgress').hidden = false;
  $('#progressStats').innerHTML = statCard('…', 'Executing', 'ingest → wave 1 → wave 2 → plan');

  // Pre-generate the run id so the stream can attach before the POST
  // returns — runs finish in about a second on the mock provider.
  await loadTopology();

  const fd = new FormData();
  // Blank is fine: the server names the run from the file, or GreenTech
  // for the bundled data.
  fd.append('client_name', $('#clientName').value.trim());
  if ($('#sheetName').value) fd.append('sheet_name', $('#sheetName').value);
  if ($('#fileInput').files[0]) fd.append('file', $('#fileInput').files[0]);

  try {
    const r = await api('/api/runs', { method: 'POST', body: fd });
    LAST = r;
    startStream(r.run_id);          // replays the whole run, then goes live
    renderProgress(r);
    renderReports(r);
    renderResults(r);
    renderAgents(r);
    renderEval(r);
    renderGuardrails(r);
    loadRuns();
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false;
    $('#runProgress').hidden = true;
  } finally {
    btn.disabled = false;
    btn.textContent = 'Run assessment';
  }
});

function renderProgress(r) {
  const ev = r.evaluation || {};
  $('#progressStats').innerHTML =
    statCard(num(r.workloads), 'Workloads assessed', esc(r.source || '')) +
    statCard(r.completed_agents.length + '/7', 'Agents completed',
             r.failed_agents.length ? `${r.failed_agents.length} failed` : 'all succeeded',
             r.failed_agents.length ? 'warn' : 'ok') +
    statCard(num(r.duration_seconds, 2) + 's', 'Wall clock',
             num(r.total_tokens) + ' tokens') +
    statCard(ev.gate_passed === undefined ? '&mdash;' : (ev.gate_passed ? 'PASS' : 'FAIL'),
             'Evaluation gate',
             ev.overall_score !== undefined ? 'overall ' + ev.overall_score.toFixed(3) : '',
             ev.gate_passed ? 'ok' : 'err');
}

async function loadRuns() {
  try {
    const d = await api('/api/runs');
    const tb = $('#runsTable tbody');
    if (!d.runs.length) {
      tb.innerHTML = '<tr><td colspan="8" class="empty">No runs yet.</td></tr>';
      return;
    }
    tb.innerHTML = d.runs.map(r => `<tr>
      <td><code>${esc(r.run_id)}</code></td>
      <td>${esc(r.client_name)}</td>
      <td class="num">${num(r.workloads)}</td>
      <td class="num">${num(r.duration_seconds, 2)}</td>
      <td class="num">${num(r.hitl_items)}</td>
      <td class="num">${(r.cost_usd ?? 0).toFixed(5)}</td>
      <td>${r.gate_passed === undefined
            ? '<span class="badge neutral">n/a</span>'
            : r.gate_passed ? '<span class="badge ok">passed</span>'
                            : '<span class="badge err">failed</span>'}</td>
      <td><button class="linkbtn" style="color:var(--accent)"
           onclick="openRun('${esc(r.run_id)}')">view</button></td>
    </tr>`).join('');
  } catch (e) { console.error(e); }
}

window.openRun = async function (id) {
  const r = await api('/api/runs/' + id);
  LAST = r;
  renderResults(r); renderAgents(r); renderEval(r); renderGuardrails(r); renderReports(r);
  $$('.tab').forEach(x => x.classList.remove('active'));
  $$('.panel').forEach(x => x.classList.remove('active'));
  document.querySelector('[data-panel=results]').classList.add('active');
  $('#panel-results').classList.add('active');
};

/* ── Results ──────────────────────────────────────────────────────── */

function renderResults(r) {
  const res = r.results || {};
  const rs = res.right_sizing, tco = res.tco, asm = res.assessment,
        gap = res.gap_analysis, plan = res.wave_plan;
  let h = '';

  h += `<div class="grid c4" style="margin-bottom:1.25rem">
    ${statCard(num(r.workloads), 'Workloads')}
    ${rs ? statCard(pct(rs.vcpu_reduction_pct), 'Compute reduction',
        `${num(rs.onprem_vcpu_total)} &rarr; ${num(rs.aws_vcpu_total)} vCPU`) : ''}
    ${tco ? statCard(money(tco.savings_3yr_total), 'Three-year saving',
        `${pct(tco.savings_pct)} of ${money(tco.onprem_3yr_total)}`) : ''}
    ${asm ? statCard(asm.overall_score + '/5', 'CAF readiness', esc(asm.readiness_verdict),
        asm.overall_score >= 3.5 ? 'ok' : asm.overall_score >= 2.5 ? 'warn' : 'err') : ''}
  </div>`;

  if (res.strategy_distribution || res.tier_distribution) {
    h += '<div class="grid c2">';
    if (res.strategy_distribution) {
      const d = res.strategy_distribution;
      const tot = Object.values(d).reduce((a, b) => a + b, 0);
      h += `<div class="card"><h3>7R strategy distribution</h3>
        <p class="sub">Assigned by the bucketing agent across ${num(tot)} workloads.</p>
        <div class="table-wrap"><table><thead><tr>
          <th>Strategy</th><th class="num">Count</th><th class="num">Share</th><th></th>
        </tr></thead><tbody>${
          Object.entries(d).sort((a, b) => b[1] - a[1]).map(([k, v]) => `<tr>
            <td>${esc(k)}</td><td class="num">${num(v)}</td>
            <td class="num">${pct(v / tot * 100)}</td>
            <td style="width:120px">${barCell(v / tot)}</td></tr>`).join('')
        }</tbody></table></div></div>`;
    }
    if (res.tier_distribution) {
      const d = res.tier_distribution;
      const tot = Object.values(d).reduce((a, b) => a + b, 0);
      h += `<div class="card"><h3>Dependency tiers</h3>
        <p class="sub">Tier-0 is foundation infrastructure and must migrate first.</p>
        <div class="table-wrap"><table><thead><tr>
          <th>Tier</th><th class="num">Count</th><th class="num">Share</th><th></th>
        </tr></thead><tbody>${
          Object.entries(d).sort().map(([k, v]) => `<tr>
            <td>${esc(k)}</td><td class="num">${num(v)}</td>
            <td class="num">${pct(v / tot * 100)}</td>
            <td style="width:120px">${barCell(v / tot)}</td></tr>`).join('')
        }</tbody></table></div></div>`;
    }
    h += '</div>';
  }

  if (tco) {
    h += `<div class="card"><h3>Three-year total cost of ownership</h3>
      <p class="sub">Computed per workload from the shared rate card, then aggregated by strategy.</p>
      <div class="table-wrap"><table><thead><tr>
        <th>Strategy</th><th class="num">Workloads</th><th class="num">On-premises 3-yr</th>
        <th class="num">AWS 3-yr</th><th class="num">Saving</th><th class="num">%</th>
      </tr></thead><tbody>${
        Object.entries(tco.by_strategy || {}).sort((a, b) => b[1].savings_3yr - a[1].savings_3yr)
          .map(([k, v]) => `<tr><td>${esc(k)}</td><td class="num">${num(v.count)}</td>
            <td class="num">${money(v.onprem_3yr)}</td><td class="num">${money(v.aws_3yr)}</td>
            <td class="num">${money(v.savings_3yr)}</td>
            <td class="num">${pct(v.onprem_3yr ? v.savings_3yr / v.onprem_3yr * 100 : 0)}</td></tr>`).join('')
      }<tr style="font-weight:600;background:var(--bg-alt)">
        <td>Total</td><td class="num">${num(r.workloads)}</td>
        <td class="num">${money(tco.onprem_3yr_total)}</td>
        <td class="num">${money(tco.aws_3yr_total)}</td>
        <td class="num">${money(tco.savings_3yr_total)}</td>
        <td class="num">${pct(tco.savings_pct)}</td></tr>
      </tbody></table></div>
      <div class="note"><strong>Cost basis.</strong> ${esc(tco.assumptions?.onprem_basis || '')}
        &mdash; ${esc(tco.assumptions?.aws_basis || '')}. ${esc(tco.assumptions?.horizon || '')}</div>
    </div>`;
  }

  if (asm) {
    h += `<div class="card"><h3>AWS CAF readiness scorecard</h3>
      <p class="sub">Overall ${asm.overall_score}/5 &mdash; ${esc(asm.readiness_verdict)}.
        ${num(asm.eos_os_count)} end-of-support operating systems,
        ${num(asm.eos_db_count)} end-of-support databases.</p>
      <div class="table-wrap"><table><thead><tr>
        <th>Perspective</th><th class="num">Score</th><th>Readiness</th><th></th><th>Finding</th>
      </tr></thead><tbody>${
        asm.caf_scores.map(s => `<tr><td>${esc(s.perspective)}</td>
          <td class="num">${s.score.toFixed(1)}</td>
          <td><span class="badge ${s.readiness === 'High' ? 'ok' : s.readiness === 'Low' ? 'err' : 'warn'}">${esc(s.readiness)}</span></td>
          <td style="width:110px">${barCell(s.score / 5, s.score >= 3.5 ? 'ok' : s.score < 2.5 ? 'err' : '')}</td>
          <td>${esc(s.finding)}</td></tr>`).join('')
      }</tbody></table></div>
      ${asm.blocking_findings?.length ? `<div class="note warn"><strong>Blocking findings.</strong>
        <ul style="margin:.4rem 0 0 1rem">${asm.blocking_findings.map(f => `<li>${esc(f)}</li>`).join('')}</ul></div>` : ''}
    </div>`;
  }

  if (plan) {
    const maxEnd = Math.max(...plan.waves.map(w => w.start_month + w.duration_weeks / 4.33));
    h += `<div class="card"><h3>Migration wave plan</h3>
      <p class="sub">${plan.total_waves} waves over ${plan.total_duration_months} months.
        ${plan.sequencing_violations.length} dependency sequencing violations.</p>
      <div class="table-wrap"><table><thead><tr>
        <th>#</th><th>Wave</th><th class="num">Workloads</th><th class="num">Weeks</th>
        <th>Risk</th><th style="width:38%">Timeline</th>
      </tr></thead><tbody>${
        plan.waves.map(w => {
          const l = (w.start_month - 1) / maxEnd * 100;
          const wd = (w.duration_weeks / 4.33) / maxEnd * 100;
          return `<tr><td class="num">${w.wave_number}</td><td>${esc(w.name)}</td>
            <td class="num">${num(w.workload_count)}</td><td class="num">${w.duration_weeks}</td>
            <td><span class="badge ${w.risk_level === 'High' ? 'err' : w.risk_level === 'Low' ? 'ok' : 'warn'}">${esc(w.risk_level)}</span></td>
            <td><div class="wave-track"><i class="risk-${esc(w.risk_level)}"
              style="left:${l.toFixed(1)}%;width:${Math.max(wd, 6).toFixed(1)}%">M${w.start_month}</i></div></td></tr>`;
        }).join('')
      }</tbody></table></div></div>`;
  }

  if (gap) {
    h += `<div class="card"><h3>Gap register</h3>
      <p class="sub">${gap.gaps.length} dimensions assessed, ${gap.critical_gap_count} critical.</p>
      <div class="table-wrap"><table><thead><tr>
        <th>Dimension</th><th>Current state</th><th>Target state</th>
        <th>Severity</th><th class="num">Wave</th>
      </tr></thead><tbody>${
        gap.gaps.map(g => `<tr><td><strong>${esc(g.dimension)}</strong></td>
          <td>${esc(g.current_state)}</td><td>${esc(g.target_state)}</td>
          <td><span class="badge ${g.severity === 'Critical' ? 'err' : g.severity === 'High' ? 'warn' : 'info'}">${esc(g.severity)}</span></td>
          <td class="num">${g.target_wave}</td></tr>`).join('')
      }</tbody></table></div></div>`;
  }

  $('#resultsBody').innerHTML = h || '<div class="empty"><h3>No results</h3></div>';
}

/* ── Agents ───────────────────────────────────────────────────────── */

function renderAgents(r) {
  const a = r.agents || {};
  const router = r.router || {};
  const wave = { right_sizing: 'Wave 1', dependency_mapping: 'Wave 1', bucketing_7r: 'Wave 1',
                 tco_calculation: 'Wave 2', assessment: 'Wave 2', gap_analysis: 'Wave 2',
                 wave_planning: 'Planning' };

  let h = `<div class="grid c4" style="margin-bottom:1.25rem">
    ${statCard(num(router.calls), 'Model calls', num(router.escalations) + ' escalations')}
    ${statCard(num(r.total_tokens), 'Tokens')}
    ${statCard('$' + (r.total_cost_usd ?? 0).toFixed(5), 'Inference cost',
      r.provider === 'mock' ? 'mock provider — zero spend' : 'live Claude inference')}
    ${statCard(num(r.hitl_items), 'HITL escalations',
      r.hitl_items ? 'awaiting review' : 'none raised', r.hitl_items ? 'warn' : 'ok')}
  </div>`;

  h += `<div class="card"><h3>Agent execution</h3>
    <p class="sub">Hub-and-spoke: the coordinator dispatches each spoke and validates its typed
      verdict at the hub boundary before promoting it downstream.</p>
    <div class="table-wrap"><table><thead><tr>
      <th>Agent</th><th>Stage</th><th>Model tier</th><th>Model</th>
      <th class="num">Confidence</th><th></th><th class="num">Latency ms</th>
      <th class="num">Tokens</th><th>Status</th>
    </tr></thead><tbody>${
      Object.entries(a).map(([k, v]) => `<tr>
        <td><strong>${esc(k)}</strong></td>
        <td><span class="badge neutral">${esc(wave[k] || '')}</span></td>
        <td><span class="badge info">${esc(v.model_tier)}</span></td>
        <td><code>${esc(v.model_id)}</code></td>
        <td class="num">${v.confidence.toFixed(3)}</td>
        <td style="width:100px">${barCell(v.confidence,
            v.confidence >= 0.85 ? 'ok' : v.confidence < 0.65 ? 'err' : '')}</td>
        <td class="num">${num(v.latency_ms)}</td>
        <td class="num">${num(v.tokens)}</td>
        <td>${v.status === 'COMPLETED' ? '<span class="badge ok">completed</span>'
                                       : '<span class="badge err">' + esc(v.status) + '</span>'}
            ${v.hitl_required ? '<span class="badge warn">HITL</span>' : ''}</td>
      </tr>`).join('')
    }</tbody></table></div></div>`;

  if (router.by_tier) {
    h += `<div class="grid c2"><div class="card"><h3>Model routing</h3>
      <p class="sub">Each agent is routed to a tier by task complexity. Routing is the
        largest single cost lever in an agentic system.</p>
      <div class="table-wrap"><table><thead><tr><th>Tier</th><th class="num">Calls</th></tr></thead>
      <tbody>${Object.entries(router.by_tier).map(([k, v]) =>
        `<tr><td><span class="badge info">${esc(k)}</span></td><td class="num">${num(v)}</td></tr>`).join('')}
      </tbody></table></div></div>
      <div class="card"><h3>Routing decisions</h3><p class="sub">Why each agent got the model it got.</p>
      <div class="table-wrap"><table><thead><tr><th>Agent</th><th>Tier</th><th>Reason</th></tr></thead>
      <tbody>${(router.decisions || []).map(d =>
        `<tr><td>${esc(d.agent_type)}</td><td><span class="badge info">${esc(d.tier)}</span></td>
         <td>${esc(d.reason)}</td></tr>`).join('')}</tbody></table></div></div></div>`;
  }

  if (r.hitl_queue?.length) {
    h += `<div class="card"><h3>Human review queue</h3>
      <p class="sub">Items the platform declined to decide autonomously.</p>
      <div class="table-wrap"><table><thead><tr>
        <th>Stage</th><th>Agent</th><th>Reason</th><th class="num">Confidence</th><th>Detail</th>
      </tr></thead><tbody>${
        r.hitl_queue.map(q => `<tr><td>${esc(q.stage)}</td><td>${esc(q.agent || '&mdash;')}</td>
          <td><span class="badge warn">${esc(q.reason)}</span></td>
          <td class="num">${q.confidence !== undefined ? q.confidence.toFixed(3) : '&mdash;'}</td>
          <td>${esc((q.detail || []).join(' '))}</td></tr>`).join('')
      }</tbody></table></div></div>`;
  }

  $('#agentsBody').innerHTML = h;
}

/* ── Evaluation ───────────────────────────────────────────────────── */

function renderEval(r) {
  const ev = r.evaluation;
  if (!ev) { $('#evalBody').innerHTML = '<div class="empty"><h3>No evaluation</h3></div>'; return; }
  const s = ev.summary || {};

  let h = `<div class="grid c4" style="margin-bottom:1.25rem">
    ${statCard(ev.gate_passed ? 'PASSED' : 'FAILED', 'Evaluation gate',
      ev.failures.length ? ev.failures.length + ' breaches' : 'all thresholds met',
      ev.gate_passed ? 'ok' : 'err')}
    ${statCard(ev.overall_score.toFixed(4), 'Overall score', 'mean of gating quality metrics')}
    ${statCard(s.metrics_passed + '/' + s.metrics_total, 'Metrics passed')}
    ${statCard(num(s.workloads), 'Sample size', 'workloads scored')}
  </div>`;

  h += `<div class="card"><h3>Evaluation metrics</h3>
    <p class="sub">Domain metrics scored against ground truth in the source inventory, plus
      safety and consistency checks. Metrics marked <em>informational</em> are reported but
      do not fail the gate &mdash; see the note on each.</p>
    <div class="table-wrap"><table><thead><tr>
      <th>Metric</th><th class="num">Score</th><th class="num">Threshold</th>
      <th></th><th class="num">n</th><th>Result</th>
    </tr></thead><tbody>${
      ev.metrics.map(m => {
        const arrow = m.direction === 'lower_is_better' ? '&le;' : '&ge;';
        const badge = !m.gating ? '<span class="badge info">informational</span>'
          : m.passed ? '<span class="badge ok">pass</span>' : '<span class="badge err">fail</span>';
        const frac = m.direction === 'lower_is_better'
          ? Math.max(0, 1 - m.score) : m.score;
        return `<tr><td><strong>${esc(m.name)}</strong></td>
          <td class="num">${m.score.toFixed(4)}</td>
          <td class="num">${arrow} ${m.threshold}</td>
          <td style="width:110px">${barCell(frac, m.passed ? 'ok' : (m.gating ? 'err' : ''))}</td>
          <td class="num">${num(m.sample_size)}</td><td>${badge}</td></tr>
          ${m.detail?.note ? `<tr><td colspan="6" style="padding-top:0">
            <div class="note ${m.gating ? '' : 'warn'}">${esc(m.detail.note)}</div></td></tr>` : ''}`;
      }).join('')
    }</tbody></table></div></div>`;

  const conf = ev.metrics.find(m => m.name === 'strategy_agreement')?.detail?.confusion;
  if (conf) {
    const preds = [...new Set(Object.values(conf).flatMap(o => Object.keys(o)))].sort();
    h += `<div class="card"><h3>7R confusion matrix</h3>
      <p class="sub">Rows are the labels recorded in the source workbook; columns are the
        agent's assignment.</p>
      <div class="table-wrap"><table><thead><tr><th>Recorded &darr; / Assigned &rarr;</th>
        ${preds.map(p => `<th class="num">${esc(p)}</th>`).join('')}</tr></thead>
      <tbody>${Object.entries(conf).sort().map(([gt, row]) => `<tr><td><strong>${esc(gt)}</strong></td>
        ${preds.map(p => {
          const v = row[p] || 0;
          return `<td class="num" ${gt === p && v ? 'style="background:var(--ok-bg);font-weight:600"' : ''}>${v || ''}</td>`;
        }).join('')}</tr>`).join('')}</tbody></table></div></div>`;
  }

  h += `<div class="card"><h3>Raw evaluation report</h3>
    <p class="sub">The same JSON the CI gate consumes.</p>
    <pre class="json">${esc(JSON.stringify(ev, null, 2))}</pre></div>`;

  $('#evalBody').innerHTML = h;
}

/* ── Guardrails ───────────────────────────────────────────────────── */

function renderGuardrails(r) {
  const g = r.guardrails || {};
  const types = g.pii_types || {};
  const injTypes = {};
  (g.injection_flags || []).forEach(t => injTypes[t] = (injTypes[t] || 0) + 1);

  let h = `<div class="grid c4" style="margin-bottom:1.25rem">
    ${statCard(num(g.pii_masked), 'PII entities masked',
      'redacted before any inference call', g.pii_masked ? 'warn' : 'ok')}
    ${statCard(num(Object.keys(types).length), 'PII types detected')}
    ${statCard(num((g.injection_flags || []).length), 'Injection attempts',
      'all neutralised', (g.injection_flags || []).length ? 'warn' : 'ok')}
    ${statCard(num(Object.keys(injTypes).length), 'Injection classes')}
  </div>`;

  if (!g.pii_masked && !(g.injection_flags || []).length) {
    h += `<div class="note">This inventory contained no detectable PII or injection payloads,
      so the guardrails had nothing to act on. To see them fire, generate the adversarial
      fixture with <code>python scripts/make_adversarial_fixture.py</code> and upload
      <code>data/greentech_adversarial.xlsx</code>.</div>`;
  }

  if (Object.keys(types).length) {
    h += `<div class="grid c2"><div class="card"><h3>PII masked at ingestion</h3>
      <p class="sub">Detected and redacted before any data left the process, which is the
        DPDP Act 2023 requirement for third-party inference.</p>
      <div class="table-wrap"><table><thead><tr><th>Entity type</th><th class="num">Count</th></tr></thead>
      <tbody>${Object.entries(types).sort((a, b) => b[1] - a[1]).map(([k, v]) =>
        `<tr><td><span class="badge warn">${esc(k)}</span></td><td class="num">${num(v)}</td></tr>`).join('')}
      </tbody></table></div></div>`;
    h += `<div class="card"><h3>Injection classes detected</h3>
      <p class="sub">Free-text columns in an uploaded inventory are untrusted input.</p>
      <div class="table-wrap"><table><thead><tr><th>Class</th><th class="num">Count</th></tr></thead>
      <tbody>${Object.entries(injTypes).sort((a, b) => b[1] - a[1]).map(([k, v]) =>
        `<tr><td><span class="badge err">${esc(k)}</span></td><td class="num">${num(v)}</td></tr>`).join('')
        || '<tr><td colspan="2" class="empty">None detected.</td></tr>'}
      </tbody></table></div></div></div>`;
  }

  if ((g.events || []).length) {
    h += `<div class="card"><h3>Guardrail event log</h3>
      <p class="sub">First ${g.events.length} events from this run.</p>
      <div class="table-wrap"><table><thead><tr>
        <th>Kind</th><th>Workload</th><th>Field</th><th>Type</th><th>Match</th><th>Action</th>
      </tr></thead><tbody>${
        g.events.map(e => `<tr>
          <td><span class="badge ${e.kind === 'prompt_injection' ? 'err' : 'warn'}">${esc(e.kind)}</span></td>
          <td><code>${esc(e.workload_id || '&mdash;')}</code></td>
          <td>${esc(e.field || '&mdash;')}</td><td>${esc(e.type || '&mdash;')}</td>
          <td style="max-width:340px">${esc(e.match || JSON.stringify(e.types || ''))}</td>
          <td><span class="badge neutral">${esc(e.action || '')}</span></td></tr>`).join('')
      }</tbody></table></div></div>`;
  }

  $('#guardBody').innerHTML = h;
}

/* ── Observability ────────────────────────────────────────────────── */

async function loadObservability() {
  try {
    const d = await api('/api/dashboard');
    const s = d.summary;
    let h = `<div class="grid c4" style="margin-bottom:1.25rem">
      ${statCard(num(s.total_runs), 'Total runs', num(s.completed_runs) + ' completed')}
      ${statCard(num(s.total_agent_executions), 'Agent executions')}
      ${statCard(num(s.total_tokens), 'Tokens', '$' + s.total_cost_usd.toFixed(5))}
      ${statCard(num(s.avg_run_seconds, 2) + 's', 'Mean run time')}
    </div>`;

    h += `<div class="card"><h3>Per-agent performance</h3>
      <p class="sub">Aggregated across every run in this session.</p>
      <div class="table-wrap"><table><thead><tr>
        <th>Agent</th><th class="num">Runs</th><th class="num">Errors</th>
        <th class="num">Mean ms</th><th class="num">p50</th><th class="num">p95</th>
        <th class="num">Mean confidence</th><th class="num">Tokens</th><th class="num">Cost $</th>
      </tr></thead><tbody>${
        Object.entries(d.by_agent).map(([k, v]) => `<tr><td><strong>${esc(k)}</strong></td>
          <td class="num">${num(v.runs)}</td>
          <td class="num">${v.errors ? '<span class="badge err">' + v.errors + '</span>' : '0'}</td>
          <td class="num">${num(v.avg_ms, 1)}</td><td class="num">${num(v.p50_ms)}</td>
          <td class="num">${num(v.p95_ms)}</td><td class="num">${v.avg_confidence.toFixed(3)}</td>
          <td class="num">${num(v.tokens)}</td><td class="num">${v.cost_usd.toFixed(5)}</td></tr>`).join('')
        || '<tr><td colspan="9" class="empty">No agent executions yet.</td></tr>'
      }</tbody></table></div></div>`;

    if (Object.keys(d.guardrails).length) {
      h += `<div class="card"><h3>Guardrail events by kind</h3>
        <div class="table-wrap"><table><thead><tr><th>Kind</th><th class="num">Count</th></tr></thead>
        <tbody>${Object.entries(d.guardrails).map(([k, v]) =>
          `<tr><td>${esc(k)}</td><td class="num">${num(v)}</td></tr>`).join('')}
        </tbody></table></div></div>`;
    }

    if (d.eval_history?.length) {
      h += `<div class="card"><h3>Evaluation history</h3>
        <div class="table-wrap"><table><thead><tr>
          <th>Run</th><th class="num">Overall</th><th>Gate</th><th>Timestamp</th>
        </tr></thead><tbody>${
          d.eval_history.slice().reverse().map(e => `<tr><td><code>${esc(e.run_id)}</code></td>
            <td class="num">${(e.overall ?? 0).toFixed(4)}</td>
            <td>${e.gate_passed ? '<span class="badge ok">passed</span>'
                                : '<span class="badge err">failed</span>'}</td>
            <td>${esc((e.ts || '').replace('T', ' ').slice(0, 19))}</td></tr>`).join('')
        }</tbody></table></div></div>`;
    }

    h += `<div class="note">Prometheus metrics are exposed at
      <code>/metrics</code> for scraping. Set <code>LANGFUSE_ENABLED=true</code> with
      credentials to mirror spans to a self-hosted Langfuse instance.</div>`;

    $('#observBody').innerHTML = h;
  } catch (e) {
    $('#observBody').innerHTML = `<div class="form-error">${esc(e.message)}</div>`;
  }
}

/* ── MCP ──────────────────────────────────────────────────────────── */

async function loadTools() {
  try {
    const d = await api('/api/mcp/tools');
    const t = d.telemetry || {};
    let h = `<div class="grid c3" style="margin-bottom:1.25rem">
      ${statCard(num(d.tools.length), 'Registered tools')}
      ${statCard(num(t.total_calls), 'Invocations')}
      ${statCard(num(t.total_errors), 'Errors', '', t.total_errors ? 'err' : 'ok')}
    </div>`;

    h += `<div class="card"><h3>Registered MCP tools</h3>
      <p class="sub">Agents call these for facts rather than reciting them from model weights.
        Served in Model Context Protocol <code>tools/list</code> format.</p>
      <div class="table-wrap"><table><thead><tr>
        <th>Tool</th><th>Description</th><th>Required arguments</th>
        <th class="num">Calls</th><th class="num">Mean ms</th>
      </tr></thead><tbody>${
        d.tools.map(tool => {
          const stat = (t.by_tool || {})[tool.name] || {};
          return `<tr><td><code>${esc(tool.name)}</code></td>
            <td>${esc(tool.description)}</td>
            <td>${(tool.inputSchema.required || []).map(x =>
              `<span class="badge neutral">${esc(x)}</span>`).join(' ') || '&mdash;'}</td>
            <td class="num">${num(stat.calls || 0)}</td>
            <td class="num">${num(stat.avg_ms || 0, 1)}</td></tr>`;
        }).join('')
      }</tbody></table></div></div>`;

    h += `<div class="card"><h3>Try a tool</h3>
      <p class="sub">Invoke any registered tool directly.</p>
      <div class="runbar">
        <div><label for="toolName">Tool</label><select id="toolName">
          ${d.tools.map(x => `<option>${esc(x.name)}</option>`).join('')}</select></div>
        <div style="flex:2 1 320px"><label for="toolArgs">Arguments (JSON)</label>
          <input type="text" id="toolArgs" value='{"product":"RHEL 7"}' /></div>
        <div style="flex:0 0 auto"><button id="toolRun">Invoke</button></div>
      </div>
      <pre class="json" id="toolOut" style="margin-top:1rem">Awaiting invocation…</pre></div>`;

    $('#toolsBody').innerHTML = h;
    $('#toolRun').addEventListener('click', async () => {
      const out = $('#toolOut');
      out.textContent = 'Calling…';
      try {
        const res = await api('/api/mcp/call', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: $('#toolName').value,
            arguments: JSON.parse($('#toolArgs').value || '{}')
          })
        });
        out.textContent = JSON.stringify(res.result, null, 2);
      } catch (e) { out.textContent = 'Error: ' + e.message; }
    });
  } catch (e) {
    $('#toolsBody').innerHTML = `<div class="form-error">${esc(e.message)}</div>`;
  }
}

/* ── Memory ───────────────────────────────────────────────────────── */

async function loadMemory() {
  try {
    const d = await api('/api/memory');
    const ns = d.namespaces || {};
    let h = `<div class="grid c3" style="margin-bottom:1.25rem">
      ${statCard(num(Object.keys(ns).length), 'Namespaces')}
      ${statCard(num(Object.values(ns).reduce((a, b) => a + b, 0)), 'Memory records')}
      ${statCard(num((d.recent_episodes || []).length), 'Episodes recorded')}
    </div>`;

    h += `<div class="card"><h3>Namespaced vector memory</h3>
      <p class="sub">${esc(d.note)}</p>
      <div class="table-wrap"><table><thead><tr>
        <th>Namespace</th><th>Owner</th><th class="num">Records</th>
      </tr></thead><tbody>${
        Object.entries(ns).sort().map(([k, v]) => {
          const owner = k.split(':')[1] || '';
          return `<tr><td><code>${esc(k)}</code></td>
            <td>${owner === 'corpus' ? '<span class="badge info">shared corpus</span>'
                                     : '<span class="badge neutral">' + esc(owner) + '</span>'}</td>
            <td class="num">${num(v)}</td></tr>`;
        }).join('') || '<tr><td colspan="3" class="empty">No memory written yet.</td></tr>'
      }</tbody></table></div></div>`;

    h += `<div class="card"><h3>Episodic memory</h3>
      <p class="sub">Completed runs become retrievable precedents for future engagements.</p>
      <div class="table-wrap"><table><thead><tr>
        <th>Run</th><th>Summary</th><th>Outcome</th><th class="num">Importance</th>
      </tr></thead><tbody>${
        (d.recent_episodes || []).map(e => `<tr><td><code>${esc(e.run_id)}</code></td>
          <td>${esc(e.summary)}</td><td>${esc(e.outcome)}</td>
          <td class="num">${(e.importance ?? 0).toFixed(2)}</td></tr>`).join('')
        || '<tr><td colspan="4" class="empty">No episodes recorded yet.</td></tr>'
      }</tbody></table></div></div>`;

    $('#memoryBody').innerHTML = h;
  } catch (e) {
    $('#memoryBody').innerHTML = `<div class="form-error">${esc(e.message)}</div>`;
  }
}

/* ══ Live execution tracking ═══════════════════════════════════════ */

let TOPOLOGY = null;
let ES = null;                     // active EventSource
const NODE_STATE = {};             // node id -> pending|active|done|errored
const AGENT_STATE = {};            // agent  -> running|done|failed
let LIT_EDGE = null;

const ROWS = [
  ['validate'],
  ['wave1', 'promote'],
  ['wave2', 'plan'],
  ['report', 'hitl_review'],
];

async function loadTopology() {
  if (TOPOLOGY) return TOPOLOGY;
  TOPOLOGY = await api('/api/graph');
  return TOPOLOGY;
}

function resetGraph() {
  Object.keys(NODE_STATE).forEach(k => delete NODE_STATE[k]);
  Object.keys(AGENT_STATE).forEach(k => delete AGENT_STATE[k]);
  LIT_EDGE = null;
}

function renderGraph() {
  if (!TOPOLOGY) return;
  const byId = Object.fromEntries(TOPOLOGY.nodes.map(n => [n.id, n]));
  let h = '';
  ROWS.forEach((row, ri) => {
    h += '<div class="graph-row">';
    row.forEach((id, ci) => {
      const n = byId[id];
      if (!n) return;
      const st = NODE_STATE[id] || 'pending';
      const agents = (TOPOLOGY.agents[id] || []).map(a =>
        `<span class="gagent ${AGENT_STATE[a] || ''}">${esc(a)}</span>`).join('');
      if (ci > 0) {
        const lit = LIT_EDGE && LIT_EDGE.to === id ? 'lit' : '';
        h += `<span class="garrow ${lit}">&rarr;</span>`;
      }
      h += `<div class="gnode ${st}" id="gn-${esc(id)}">
              <div class="gl">${esc(n.label)}</div>
              <div class="gx">${esc(n.layer)}</div>
              ${agents ? `<div class="gagents">${agents}</div>` : ''}
            </div>`;
    });
    h += '</div>';
    if (ri < ROWS.length - 1) h += '<div class="garrow" style="padding-left:4rem">&darr;</div>';
  });
  $('#graphView').innerHTML = h;
}

function applyEvent(e) {
  switch (e.type) {
    case 'run_started':
      resetGraph(); renderGraph(); break;
    case 'node_enter':
      if (e.node) NODE_STATE[e.node] = 'active'; break;
    case 'node_exit':
      if (e.node) NODE_STATE[e.node] = 'done'; break;
    case 'edge_traversed':
      LIT_EDGE = { from: e.edge_from, to: e.edge_to }; break;
    case 'agent_started':
      if (e.agent) AGENT_STATE[e.agent] = 'running'; break;
    case 'agent_completed':
      if (e.agent) AGENT_STATE[e.agent] = 'done'; break;
    case 'agent_failed':
      if (e.agent) AGENT_STATE[e.agent] = 'failed';
      if (e.node) NODE_STATE[e.node] = 'errored';
      break;
    case 'run_failed':
      Object.keys(NODE_STATE).forEach(k => {
        if (NODE_STATE[k] === 'active') NODE_STATE[k] = 'errored';
      });
      break;
    case 'run_completed':
      // Anything never entered was a branch the run did not take.
      TOPOLOGY.nodes.forEach(n => { if (!NODE_STATE[n.id]) NODE_STATE[n.id] = 'skipped'; });
      break;
  }
  renderGraph();
}

function appendEvent(e) {
  const log = $('#eventLog');
  if (log.querySelector('.empty')) log.innerHTML = '';
  const div = document.createElement('div');
  div.className = 'ev ' + (e.level || 'info');
  div.innerHTML = `<span class="seq">${e.seq}</span>` +
                  `<span class="tag">${esc(e.type)}</span>` +
                  `<span class="msg">${esc(e.message)}</span>`;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

function startStream(runId) {
  if (ES) { ES.close(); ES = null; }
  $('#eventLog').innerHTML = '';
  resetGraph(); renderGraph();

  const badge = $('#streamState');
  badge.textContent = 'connecting';
  badge.className = 'badge info';

  // EventSource cannot set headers, so the endpoint authenticates on the
  // gsc_token cookie the login response set.
  ES = new EventSource(`/api/stream/${runId}`);

  ES.onopen = () => { badge.textContent = 'streaming'; badge.className = 'badge ok'; };
  ES.onerror = () => {
    badge.textContent = 'disconnected';
    badge.className = 'badge warn';
  };

  const handle = (evt) => {
    let e; try { e = JSON.parse(evt.data); } catch { return; }
    appendEvent(e);
    applyEvent(e);
    if (e.type === 'run_completed' || e.type === 'run_failed') {
      badge.textContent = e.type === 'run_completed' ? 'complete' : 'failed';
      badge.className = 'badge ' + (e.type === 'run_completed' ? 'ok' : 'err');
      setTimeout(() => { if (ES) { ES.close(); ES = null; } }, 1500);
    }
  };

  ['run_started', 'node_enter', 'node_exit', 'edge_traversed', 'agent_started',
   'agent_completed', 'agent_failed', 'tool_called', 'guardrail_triggered',
   'hitl_raised', 'eval_completed', 'report_generated', 'run_completed',
   'run_failed', 'log'].forEach(t => ES.addEventListener(t, handle));
}

/* ══ Reports ═══════════════════════════════════════════════════════ */

function renderReports(r) {
  const reports = r.reports || {};
  const body = $('#reportsBody');

  if (!Object.keys(reports).length) {
    body.innerHTML = `<div class="card"><h3>No report produced</h3>
      <p class="sub">${r.report_error
        ? 'Report generation failed: ' + esc(r.report_error)
        : 'Run an assessment to generate the Layer 6 deliverables.'}</p></div>`;
    return;
  }

  const meta = {
    workbook: {
      title: 'MRA Workbook (.xlsx)',
      desc: 'Eight sheets: executive summary, workload inventory with agent verdicts, ' +
            'TCO analysis, wave plan, CAF assessment, gap register, right-sizing, ' +
            'and quality metrics. Totals are live formulas.',
    },
    executive_summary: {
      title: 'Executive Summary (.html)',
      desc: 'Self-contained branded summary — open in a browser or attach to an email.',
    },
  };

  let h = `<div class="card"><h3>Layer 6 — generated deliverables</h3>
    <p class="sub">Produced automatically at the end of run
      <code>${esc(r.run_id)}</code> for ${esc(r.client_name)}.</p>`;
  for (const [k, fn] of Object.entries(reports)) {
    const m = meta[k] || { title: k, desc: '' };
    h += `<div class="report-card">
      <div><div class="rt">${esc(m.title)}</div>
        <div class="rd">${esc(m.desc)}</div>
        <div class="rd"><code>${esc(fn)}</code></div></div>
      <a href="/api/reports/${encodeURIComponent(fn)}" download>Download</a>
    </div>`;
  }
  h += `<div class="note">The workbook mirrors the structure of a standard GSaralCloud
    MRA deliverable, so it drops into an existing engagement without reformatting.
    Every total is a formula — change a rate and the dependent figures move.</div></div>`;
  body.innerHTML = h;
}
