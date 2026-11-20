# SETUP — Running Locally in Visual Studio Code

A complete, literal walkthrough. Follow it top to bottom and the platform
runs with no errors.

**Time to first assessment: about 6 minutes**, nearly all of it `pip install`.

**You do not need an API key, an AWS account, Docker, or Node.js to run
this.** The platform ships with a deterministic offline provider and a
bundled 488-workload dataset.

---

## Contents

1. [Prerequisites](#1-prerequisites)
2. [Open the project](#2-open-the-project)
3. [Create the virtual environment](#3-create-the-virtual-environment)
4. [Configure](#4-configure)
5. [Run it](#5-run-it)
6. [Use the dashboard](#6-use-the-dashboard)
7. [Upload your own inventory](#7-upload-your-own-inventory)
8. [Where the output goes](#8-where-the-output-goes)
9. [Adding your API keys](#9-adding-your-api-keys)
10. [Debugging in VS Code](#10-debugging-in-vs-code)
11. [Running the tests](#11-running-the-tests)
12. [Next: Docker, then AWS](#12-next-docker-then-aws)
13. [Troubleshooting](#13-troubleshooting)

---

## 1. Prerequisites

| Requirement | Version | Check |
|---|---|---|
| Python | **3.11 or 3.12** | `python3 --version` |
| Visual Studio Code | any recent | — |
| VS Code Python extension | — | see below |

> **Python 3.13 is not recommended yet.** Some pinned dependencies do not
> publish 3.13 wheels, so `pip install` will try to build from source and
> may fail. Use 3.11 or 3.12.

### Install the Python extension

Open VS Code → Extensions (`Ctrl+Shift+X` / `Cmd+Shift+X`) → search
**Python** → install the Microsoft one.

When you open this folder, VS Code will offer to install the other
recommended extensions (Docker, YAML, REST Client, Excel Viewer). Accept —
they are convenient but none are required.

---

## 2. Open the project

```bash
cd gsaralcloud-mra-platform
code .
```

**Open the folder itself**, not a parent directory. Everything —
`.vscode/launch.json`, the interpreter path, the test discovery — is
relative to the repository root.

---

## 3. Create the virtual environment

### The VS Code way

`Ctrl+Shift+P` / `Cmd+Shift+P` → **Tasks: Run Task** →
**Setup: create venv and install**.

### Or the terminal way

Open a terminal in VS Code (`` Ctrl+` ``):

```bash
python3 -m venv .venv

# macOS / Linux
source .venv/bin/activate
# Windows PowerShell
.venv\Scripts\Activate.ps1

pip install --upgrade pip
pip install -r requirements.txt
```

Installing takes 2–4 minutes.

### Select the interpreter — do not skip this

`Ctrl+Shift+P` → **Python: Select Interpreter** → choose the one under
`./.venv`.

If you skip this, VS Code runs your system Python, none of the packages are
found, and every import shows a red squiggle. It is the single most common
setup mistake.

Confirm the bottom-left status bar reads something like
`Python 3.12.x ('.venv': venv)`.

---

## 4. Configure

```bash
cp .env.example .env
```

On Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

**That is the whole configuration step.** The defaults run everything
offline. `.env` is gitignored, so your keys never reach a commit.

---

## 5. Run it

Three ways. Start with the first.

### A. The dashboard (recommended)

Open the **Run and Debug** panel (`Ctrl+Shift+D`), pick
**▶ Run API server (recommended)** from the dropdown, press **F5**.

The terminal shows:

```
INFO: Uvicorn running on http://127.0.0.1:8000
INFO: Application startup complete.
WARNING app.auth: Demo credentials are at their default value (Admin / Admin).
```

Those warnings are expected and correct — the app is telling you the truth
about its own security posture.

Open <http://127.0.0.1:8000>, sign in with **Admin / Admin**, press
**Run assessment**.

Because it was launched with `--reload`, editing any `.py` file restarts the
server automatically.

### B. The command line

Run and Debug → **▶ Run CLI assessment (bundled data)** → F5.

Or in the terminal:

```bash
python -m mra.workflow
```

This prints the agent telemetry table and the full evaluation table, and
**exits non-zero if the evaluation gate fails** — which is how you would
wire it into a release pipeline.

### C. Docker

See [`RUNBOOK-LOCAL.md`](RUNBOOK-LOCAL.md). Do this after the above works.

---

## 6. Use the dashboard

Ten tabs. In the order worth exploring:

| Tab | What it shows |
|---|---|
| **Run assessment** | Upload an inventory or run the bundled dataset |
| **Live execution** | The LangGraph flow, live — see below |
| **Results** | 7R split, dependency tiers, TCO, CAF scorecard, wave plan, gaps |
| **Reports** | Download the generated workbook and executive summary |
| **Agent telemetry** | Per-agent confidence, model tier, latency, tokens, cost |
| **Evaluation** | 13 quality metrics and the pass/fail gate |
| **Guardrails** | PII masked and injection attempts neutralised |
| **Observability** | Aggregated metrics across every run this session |
| **MCP tools** | Six registered tools; invoke any of them live |
| **Memory** | Per-agent memory namespaces and episodic precedents |

### The Live execution tab

This is what you asked for: at any instant you can see **which node the
graph is on and which edge it just traversed**.

- The active node **pulses blue**; completed nodes turn **green**; branches
  the run did not take go **dashed grey**.
- Agent chips inside Wave 1 and Wave 2 light up individually, so you can see
  the three Wave 1 spokes running **in parallel** and the Wave 2 spokes
  running **serially**.
- Below the diagram, every event streams into a log: node entries, edge
  traversals, agent verdicts with confidence, MCP tool calls, guardrail
  triggers, and HITL escalations.

It is delivered over **Server-Sent Events** (`/api/stream/{run_id}`). A run
finishes in about a second on the mock provider, so the stream **replays the
entire run from the beginning** before going live — you never miss the start
just because the browser connected late.

**To also POST every event to Slack, Teams, or your own collector**, set one
variable in `.env`:

```bash
WEBHOOK_URL=https://hooks.slack.com/services/your/webhook/url
```

Delivery is fire-and-forget and self-disabling: a dead endpoint logs a
warning and stops being retried after ten failures. Observability must never
be able to break an assessment.

---

## 7. Upload your own inventory

On the **Run assessment** tab, choose a file. Accepted: `.xlsx`, `.xlsm`,
`.csv`, `.tsv`.

**You do not need to reformat your data.** Columns are resolved by alias, so
RVTools, AWS ADS, Migration Evaluator, Lansweeper, and hand-maintained CMDB
exports all work. The ingester also detects the real header row, which
matters because the bundled GreenTech workbook has a merged banner above its
actual column names.

The only hard requirement is a workload identifier column, named any of:
`Workload ID`, `Server Name`, `Hostname`, `VM Name`, `Asset ID`.

Everything else is optional and degrades gracefully — missing fields lower
the affected agent's confidence and may route that workload to human review,
rather than failing the run.

**Leave the file input empty** and the bundled GreenTech inventory (488
workloads, sheet `ON-PREMISES INVENTORY`) is used automatically.

### See the guardrails actually fire

The clean inventory contains no PII and no injection payloads, so the
guardrail metrics read zero. To prove they work:

```bash
python scripts/make_adversarial_fixture.py
```

Then upload `data/greentech_adversarial.xlsx` (set **Sheet name** to
`ON-PREMISES INVENTORY`). The Guardrails tab will show **51 PII entities
masked** across 7 types and **29 injection attempts neutralised** across 5
classes — including one hidden in `Application Name` rather than the obvious
`Notes` column. The run still completes: poisoned fields are neutralised,
not fatal.

---

## 8. Where the output goes

Layer 6 runs automatically at the end of every assessment and writes to
`reports/`:

| Artefact | Contents |
|---|---|
| `MRA_<client>_<run_id>.xlsx` | Eight sheets — executive summary, workload inventory with agent verdicts, TCO analysis, wave plan, CAF assessment, gap register, right-sizing, quality metrics |
| `MRA_<client>_<run_id>.html` | Self-contained branded executive summary |

Download both from the **Reports** tab, or open them straight from the VS
Code file explorer (the Excel Viewer extension previews `.xlsx` inline).

**Totals in the workbook are live formulas, not baked-in numbers.** Change a
rate on the TCO sheet and every dependent figure recalculates. That is
deliberate: a workbook of hardcoded values is a screenshot with extra steps,
and it will not survive a finance committee that wants to test an assumption.

The sheet structure deliberately mirrors the GreenTech POC workbook, so the
output drops into an existing engagement without reformatting.

---

## 9. Adding your API keys

Every key lives in `.env`. Nothing is hardcoded anywhere in the source.

```bash
# ── Anthropic (the only key needed for live inference) ──────────────
LLM_PROVIDER=anthropic                  # change from "mock"
ANTHROPIC_API_KEY=sk-ant-your-key-here

# ── Optional: outbound execution webhook ───────────────────────────
WEBHOOK_URL=

# ── Optional: Langfuse tracing (self-host in ap-south-1 for DPDP) ──
LANGFUSE_ENABLED=false
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_HOST=

# ── Optional: real datastores instead of the in-process fallback ───
POSTGRES_HOST=localhost
POSTGRES_PASSWORD=
REDIS_HOST=localhost
```

Restart the server after editing `.env` (F5 again — `--reload` watches `.py`
files, not `.env`).

**What changes with a live key:** the topbar pill flips from *Mock provider*
to *Claude (live)*, runs take 30–90 seconds instead of one, results vary
slightly between runs, and the cost column stops reading zero. Expect roughly
**$0.15–0.60 per assessment**; the Agent telemetry tab reports the exact
figure per agent.

Nothing else in the codebase changes — that is the point of the provider
abstraction in `core/llm/providers.py`.

> **The mock provider is not a stub.** It runs the same deterministic domain
> heuristics a competent migration analyst would apply, which is why the
> evaluation metrics it produces are meaningful rather than decorative. It
> exists so you can exercise the entire pipeline — agents, guardrails,
> memory, evaluation, reporting — with no spend and no network.

---

## 10. Debugging in VS Code

Set a breakpoint by clicking to the left of any line number, then F5.

### Useful places to break

| File | Why |
|---|---|
| `core/orchestrator/coordinator.py` → `_node_wave1` | Watch the graph fan out |
| `core/agents/base.py` → `run()` | The shared agent lifecycle |
| `core/llm/providers.py` → `MockProvider._bucketing` | The 7R decision tree |
| `core/guardrails/engine.py` → `scan_records` | PII and injection detection |
| `core/evaluation/harness.py` → `evaluate` | How each metric is computed |
| `core/output/report_compiler.py` → `build_excel` | Report assembly |

### Debugging one agent in isolation

Stepping through a single agent inside the full pipeline is awkward — you
land in `asyncio.gather` and lose the thread. Use the harness instead:

1. Open `scripts/debug_agent.py`
2. Change the `AGENT = ...` line to the agent you want
3. Run and Debug → **🔍 Debug a single agent** → F5

It ingests the inventory, satisfies that agent's upstream dependencies
automatically (a Wave 2 agent gets real Wave 1 verdicts first), and calls it
directly on a 40-workload sample so the loop is fast.

### Poking the API by hand

Open `api.http` and click **Send Request** above any block (needs the REST
Client extension). Log in first, paste the token into the `@token` variable,
then every other request works.

---

## 11. Running the tests

Terminal:

```bash
pytest tests/ -v
```

Or the Testing panel in the sidebar (the flask icon) — tests are
auto-discovered.

**77 tests, all offline.** No Postgres, no Redis, no API key. A test suite
that needs infrastructure is a test suite that stops being run.

---

## 12. Next: Docker, then AWS

The path you described, in order:

1. **VS Code** — this document. Confirm it runs and the reports generate.
2. **Docker Desktop** — [`RUNBOOK-LOCAL.md`](RUNBOOK-LOCAL.md). Adds real
   Postgres with pgvector and real Redis, so you exercise the persistence
   paths rather than the in-process fallbacks.
3. **AWS EKS** — [`RUNBOOK-AWS.md`](RUNBOOK-AWS.md). Nine ordered scripts,
   about 45–60 minutes.

Same codebase throughout. Only configuration changes.

---

## 13. Troubleshooting

### `ModuleNotFoundError: No module named 'langgraph'`

The virtual environment is not selected. `Ctrl+Shift+P` → **Python: Select
Interpreter** → the `./.venv` entry. Then close and reopen the terminal so
it picks up the new interpreter.

### Imports show red squiggles but the code runs

Pylance is using a different interpreter than the debugger. Select the
`.venv` interpreter (as above), then `Ctrl+Shift+P` → **Developer: Reload
Window**.

### `Address already in use` on port 8000

Something else holds the port:

```bash
# macOS / Linux
lsof -i :8000
# Windows
netstat -ano | findstr :8000
```

Either stop it, or edit the port in `.vscode/launch.json`.

### `.env` not found

You skipped step 4. Run `cp .env.example .env`. The launch configs reference
`${workspaceFolder}/.env` and will not start without it.

### Two warnings about default credentials at startup

Expected and intentional. The app warns while `DEMO_PASSWORD` and
`JWT_SECRET` are at their shipped defaults. Fine on a laptop with synthetic
data; change both before exposing the app anywhere reachable.

### `VectorMemory: pgvector unavailable` / `ContextStore: Redis unavailable`

Expected when running outside Docker. Both stores degrade to in-process
implementations and the assessment runs normally. Start the Docker stack if
you want to exercise the real persistence path.

### Upload rejected with 415

Only `.xlsx`, `.xlsm`, `.csv`, `.tsv` are accepted. Convert legacy `.xls`
first.

### `Could not identify a workload identifier column`

Your sheet needs one of: `Workload ID`, `Server Name`, `Hostname`,
`VM Name`, `Asset ID`. The error message lists the columns it actually
found, which usually reveals the real problem — most often the wrong sheet
was selected. Type the correct sheet name into the **Sheet name** field.

### The Live execution tab shows nothing

The stream attaches when a run starts. Start an assessment from the **Run
assessment** tab, then switch to **Live execution** — the whole run replays
from event 1. To inspect a finished run, `GET /api/events/{run_id}` returns
the full history.

### An agent shows FAILED but the run completed

By design. An agent never raises; it returns a failed envelope so the hub can
route around it and flag the gap for human review. Read the `errors` column
on the Agent telemetry tab.

### Everything is slow with `LLM_PROVIDER=anthropic`

Expected — 30–90 seconds per run against real models. Set
`LLM_PROVIDER=mock` for fast iteration and switch to live only when you want
to see real inference.

---

© GSaralCloud. Internal reference implementation.
