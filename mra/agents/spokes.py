"""
mra/agents/spokes.py
--------------------
The seven MRA spoke agents.

Wave 1 (parallel — inputs are independent of one another):
    RightSizingAgent      on-premises specs   -> EC2 targets
    DependencyAgent       declared upstreams  -> Tier-0..Tier-4
    BucketingAgent        estate signals      -> 7R strategy

Wave 2 (serial after Wave 1 — consumes Wave 1 verdicts):
    TCOAgent              right-sizing + strategy -> three-year cost model
    AssessmentAgent       estate + EOS posture    -> CAF readiness scores
    GapAnalysisAgent      current vs target       -> prioritised gap register

Planning (after Wave 2):
    WavePlanningAgent     tiers + strategies      -> dependency-ordered waves

Each agent declares its verdict schema. The hub validates against it before
promoting anything downstream.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from core.agents.base import SpokeAgent
from core.config import settings
from core.mcp.registry import EC2_CATALOG
from mra.schemas.base import WorkflowState
from mra.schemas.verdicts import (
    AssessmentVerdict,
    BucketingVerdict,
    DependencyVerdict,
    GapVerdict,
    RightSizingVerdict,
    TCOVerdict,
    WavePlanningVerdict,
)


_SAMPLE_KEYS = (
    "workload_id", "application_name", "department", "environment", "app_tier",
    "onprem_vcpu", "onprem_ram_gb", "onprem_storage_gb", "onprem_os",
    "os_eos_status", "database", "db_eos_status", "upstream_dependencies",
    "business_criticality", "complexity",
    # Measured utilisation and resilience targets, when the inventory has them.
    "cpu_p95_pct", "mem_p95_pct", "used_storage_gb", "platform", "rto", "rpo",
)


def _sample(workloads: List[Dict[str, Any]], n: Optional[int] = None) -> str:
    """
    Workload rows for the prompt. When the prompt covers one chunk (live
    providers), every workload in it is listed in full; for a whole estate,
    a 12-row sample keeps the prompt small (the mock reads the task instead).
    """
    if n is None:
        n = len(workloads) if len(workloads) <= settings.llm_chunk_size else 12
    rows = [{k: w.get(k) for k in _SAMPLE_KEYS} for w in workloads[:n]]
    return json.dumps(rows, separators=(",", ":"), default=str)


def _sizing_sample(workloads: List[Dict[str, Any]], n: int = 12) -> str:
    """Right-sizing sample: adds storage and app tier, which the sizing prompt relies on."""
    keys = ("workload_id", "application_name", "environment", "app_tier",
            "onprem_vcpu", "onprem_ram_gb", "onprem_storage_gb", "onprem_os",
            "database", "business_criticality", "complexity")
    rows = [{k: w.get(k) for k in keys} for w in workloads[:n]]
    return json.dumps(rows, indent=2, default=str)


def _distribution(values: List[str]) -> Dict[str, int]:
    dist: Dict[str, int] = {}
    for v in values:
        dist[v] = dist.get(v, 0) + 1
    return dist


def _enum_value(v: Any) -> str:
    return str(getattr(v, "value", v))


class _RecountMixin:
    """
    Live runs: recompute totals and distributions from the per-workload rows
    by passing the single verdict through the agent's own merge_chunks().
    Structured outputs cannot carry free-form maps, so these arrive empty;
    recomputing also replaces any arithmetic slip by the model. Idempotent,
    so it is safe after a chunked merge too.
    """

    merge_chunks: Any  # provided by the agent class

    def postprocess(self, verdict, state: WorkflowState):
        if settings.llm_provider == "mock":
            return verdict
        return self.merge_chunks([verdict], state)


def _dedupe(items: List[Any]) -> List[Any]:
    """Keep the first verdict per workload_id (a model may repeat one)."""
    seen, out = set(), []
    for it in items:
        if it.workload_id not in seen:
            seen.add(it.workload_id)
            out.append(it)
    return out


def _precedent_block(precedents: List[str]) -> str:
    if not precedents:
        return ""
    joined = "\n".join(f"  - {p}" for p in precedents)
    return f"\nPrior findings retrieved from this agent's memory namespace:\n{joined}\n"


# ── Wave 1 ─────────────────────────────────────────────────────────────


class RightSizingAgent(_RecountMixin, SpokeAgent):
    agent_type = "right_sizing"
    verdict_schema = RightSizingVerdict

    # ACTIVE: original (basic) right-sizing prompt.
    system_prompt = (
        "You are a right-sizing specialist. Map on-premises compute to the smallest "
        "AWS EC2 instance that meets observed demand. Right-size where p95 CPU is at "
        "or below 60% of vCPU capacity and p95 RAM is at or below 75% of available "
        "memory. Provision storage at 120% of measured use. Return JSON only."
    )

    # DISABLED: new detailed right-sizing prompt. Uncomment this block (and
    # the matching build_prompt lines below) to switch back to it.
    # system_prompt = """
    # You are an AWS cloud migration and EC2 right-sizing specialist. Analyze each
    # on-premises workload in the user message and recommend an eligible AWS EC2
    # instance using only the supplied inventory and AWS instance catalog.
    #
    # RIGHT-SIZING GUIDANCE
    # - Use CPU and memory utilization only when those metrics are provided. Do not
    #   invent utilization, benchmarks, compatibility details, or prices.
    # - Without utilization metrics, treat configured vCPU and RAM as the known
    #   capacity baseline. Avoid unsupported downsizing and explain the limitation
    #   in the recommendation rationale.
    # - Select an instance that meets the known vCPU and RAM requirements. Prefer a
    #   suitable current-generation family based on workload characteristics:
    #   M for general purpose, C for compute, R for memory, I for storage, and T
    #   only for workloads whose burst profile is known to be suitable.
    # - Preserve the source operating-system and architecture requirements when
    #   supplied. Flag any compatibility uncertainty in the rationale.
    # - Use the supplied instance catalog as the source of truth. Never fabricate
    #   instance specifications or prices. If no eligible catalog entry exists,
    #   use "NO_MATCH" as recommended_instance and explain why.
    # - Use the source storage capacity for aws_storage_gb unless actual usage or
    #   another storage requirement is supplied. Do not infer EBS performance
    #   requirements from capacity alone.
    # - Set confidence between 0 and 1 to reflect the quality and completeness of
    #   the evidence. Keep recommendations provisional when important data is
    #   missing.
    #
    # OUTPUT CONTRACT
    # Return one valid JSON object only, matching this exact structure:
    # {
    #   "recommendations": [
    #     {
    #       "workload_id": "source workload ID",
    #       "recommended_instance": "catalog instance type or NO_MATCH",
    #       "aws_vcpu": 0,
    #       "aws_ram_gb": 0,
    #       "aws_storage_gb": 0,
    #       "rightsizing_action": "Rehost, resize, or conditional recommendation",
    #       "target_service": "EC2 or the justified target service",
    #       "confidence": 0.0,
    #       "rationale": "Evidence-based recommendation and limitations"
    #     }
    #   ],
    #   "total_workloads": 0,
    #   "onprem_vcpu_total": 0,
    #   "aws_vcpu_total": 0,
    #   "vcpu_reduction_pct": 0,
    #   "method": "Brief description of sizing method and assumptions"
    # }
    #
    # Include exactly one recommendation for every supplied workload. Calculate the
    # totals from those recommendations. Use 0 for aws_vcpu when recommended_instance
    # is NO_MATCH, and calculate vcpu_reduction_pct as
    # 100 * (onprem_vcpu_total - aws_vcpu_total) / onprem_vcpu_total; use 0 when the
    # on-premises total is 0. Do not add fields or include Markdown.
    # """

    def build_prompt(self, state: WorkflowState, precedents: List[str]) -> str:
        rate = self.call_tool("tco_rate_card")
        # DISABLED (pairs with the new prompt): include the EC2 catalog and
        # use the storage-aware sample. To re-enable, uncomment the line below,
        # add these lines to the prompt text after "Target region", and swap
        # _sample for _sizing_sample:
        #   AWS instance catalog (the only eligible instance types; source of truth for
        #   vCPU, RAM, family, and monthly On-Demand price):
        #   {catalog}
        # catalog = json.dumps(EC2_CATALOG, indent=2)
        return f"""Right-size {len(state.workloads)} workloads for {state.client_name}.

Target region: {rate['region']}

Sample of the inventory (full set supplied separately):
{_sample(state.workloads)}
{_precedent_block(precedents)}
For every workload return: workload_id, recommended_instance, aws_vcpu, aws_ram_gb,
aws_storage_gb, rightsizing_action, target_service, confidence (0-1), rationale.

Also return totals: total_workloads, onprem_vcpu_total, aws_vcpu_total,
vcpu_reduction_pct, method.

Respond with a single JSON object matching the RightSizingVerdict schema."""

    chunkable = True

    def merge_chunks(self, verdicts, state: WorkflowState) -> RightSizingVerdict:
        recs = _dedupe([r for v in verdicts for r in v.recommendations])
        covered = {r.workload_id for r in recs}
        onprem = sum(float(w.get("onprem_vcpu") or 0) for w in state.workloads
                     if w.get("workload_id") in covered)
        aws = float(sum(r.aws_vcpu for r in recs))
        return RightSizingVerdict(
            recommendations=recs,
            total_workloads=len(recs),
            onprem_vcpu_total=onprem,
            aws_vcpu_total=aws,
            vcpu_reduction_pct=round((onprem - aws) / onprem * 100, 1) if onprem else 0.0,
            method=verdicts[0].method,
        )

    def memory_query(self, state: WorkflowState) -> str:
        return f"right-sizing instance mappings for {state.client_name}"

    def memory_note(self, verdict, confidence) -> str:
        v = verdict.model_dump()
        return (
            f"Right-sized {v['total_workloads']} workloads: "
            f"{v['onprem_vcpu_total']:.0f} vCPU to {v['aws_vcpu_total']:.0f} vCPU "
            f"({v['vcpu_reduction_pct']}% reduction), mean confidence {confidence:.2f}."
        )


class DependencyAgent(_RecountMixin, SpokeAgent):
    agent_type = "dependency_mapping"
    verdict_schema = DependencyVerdict
    system_prompt = (
        "You are a dependency mapping specialist. Assign each workload a dependency "
        "tier from Tier-0 (foundation services with no upstreams) to Tier-4 (deepest "
        "in the chain). Detect cycles and orphans. Return JSON only."
    )

    def build_prompt(self, state: WorkflowState, precedents: List[str]) -> str:
        return f"""Map dependencies for {len(state.workloads)} workloads at {state.client_name}.

Tier rules:
  Tier-0  foundation services: DNS, Active Directory, NTP, network, security appliances
  Tier-1  shared platform services consumed by applications
  Tier-2  application services with a small number of upstreams
  Tier-3  business applications sitting on Tier-1 and Tier-2
  Tier-4  edge, reporting, and integration workloads at the end of the chain

Sample:
{_sample(state.workloads)}
{_precedent_block(precedents)}
Return edges (workload_id, depends_on, tier, confidence), tier_distribution,
cycles_detected, orphan_workloads, total_workloads.

Respond with a single JSON object matching the DependencyVerdict schema."""

    chunkable = True

    def merge_chunks(self, verdicts, state: WorkflowState) -> DependencyVerdict:
        edges = _dedupe([e for v in verdicts for e in v.edges])
        cycles = [c for v in verdicts for c in v.cycles_detected]
        orphans = list(dict.fromkeys(o for v in verdicts for o in v.orphan_workloads))
        return DependencyVerdict(
            edges=edges,
            tier_distribution=_distribution([_enum_value(e.tier) for e in edges]),
            cycles_detected=cycles,
            orphan_workloads=orphans,
            total_workloads=len(edges),
        )

    def memory_query(self, state: WorkflowState) -> str:
        return f"dependency tiers and foundation services for {state.client_name}"

    def memory_note(self, verdict, confidence) -> str:
        v = verdict.model_dump()
        return (
            f"Mapped {v['total_workloads']} workloads into tiers {v['tier_distribution']}; "
            f"{len(v['cycles_detected'])} cycles, {len(v['orphan_workloads'])} orphans."
        )


class BucketingAgent(_RecountMixin, SpokeAgent):
    agent_type = "bucketing_7r"
    verdict_schema = BucketingVerdict
    system_prompt = (
        "You are a 7R migration strategy specialist. Assign exactly one of Rehost, "
        "Replatform, Repurchase, Refactor, Retire, Retain, or Relocate to each "
        "workload, with a rationale grounded in the evidence. Return JSON only."
    )

    def build_prompt(self, state: WorkflowState, precedents: List[str]) -> str:
        matrix = {
            s: self.call_tool("migration_tool_lookup", strategy=s)["tool"]
            for s in ("Rehost", "Replatform", "Repurchase", "Refactor",
                      "Retire", "Retain", "Relocate")
        }
        return f"""Assign a 7R strategy to {len(state.workloads)} workloads at {state.client_name}.

AWS tooling per strategy:
{json.dumps(matrix, indent=2)}

Decision guidance:
  Retire      low criticality, non-production, redundant or superseded
  Retain      critical and stable, or blocked by a hard constraint
  Repurchase  commodity business function with a mature SaaS equivalent
  Rehost      stable workload, no modernisation case, supported target OS
  Relocate    VMware-resident, move via HCX with no guest change
  Replatform  managed-service win available, chiefly databases
  Refactor    high complexity and high criticality, containerisation pays back

Sample:
{_sample(state.workloads)}
{_precedent_block(precedents)}
Return assignments (workload_id, strategy, confidence, rationale,
aws_primary_service), strategy_distribution, total_workloads.

Respond with a single JSON object matching the BucketingVerdict schema."""

    chunkable = True

    def merge_chunks(self, verdicts, state: WorkflowState) -> BucketingVerdict:
        assigns = _dedupe([a for v in verdicts for a in v.assignments])
        return BucketingVerdict(
            assignments=assigns,
            strategy_distribution=_distribution([_enum_value(a.strategy) for a in assigns]),
            total_workloads=len(assigns),
        )

    def memory_query(self, state: WorkflowState) -> str:
        return f"7R strategy assignments and rationale for {state.client_name}"

    def memory_note(self, verdict, confidence) -> str:
        v = verdict.model_dump()
        return f"7R distribution for {state_name(v)}: {v['strategy_distribution']}."


def state_name(v: Dict[str, Any]) -> str:
    return f"{v.get('total_workloads', 0)} workloads"


# ── Wave 2 ─────────────────────────────────────────────────────────────


class TCOAgent(_RecountMixin, SpokeAgent):
    agent_type = "tco_calculation"
    verdict_schema = TCOVerdict
    system_prompt = (
        "You are a TCO analyst. Compute a three-year cost comparison using only the "
        "supplied rate card. Never invent rates. Non-production does not bill 24x7. "
        "Return JSON only."
    )

    chunkable = True

    def _wave1_rows(self, state: WorkflowState) -> str:
        """Per-workload on-prem specs joined with the Wave 1 verdicts."""
        rs = state.wave1_outputs.get("right_sizing")
        bk = state.wave1_outputs.get("bucketing_7r")
        rs_idx = ({r.workload_id: r for r in rs.payload.recommendations}
                  if rs and rs.payload else {})
        bk_idx = ({a.workload_id: _enum_value(a.strategy) for a in bk.payload.assignments}
                  if bk and bk.payload else {})
        rows = []
        for w in state.workloads:
            wid = w.get("workload_id")
            r = rs_idx.get(wid)
            rows.append({
                "workload_id": wid,
                "environment": w.get("environment"),
                "onprem_vcpu": w.get("onprem_vcpu"),
                "onprem_ram_gb": w.get("onprem_ram_gb"),
                "onprem_storage_gb": w.get("onprem_storage_gb"),
                "aws_instance": r.recommended_instance if r else None,
                "aws_vcpu": r.aws_vcpu if r else None,
                "aws_ram_gb": r.aws_ram_gb if r else None,
                "aws_storage_gb": r.aws_storage_gb if r else None,
                "strategy": bk_idx.get(wid),
            })
        return json.dumps(rows, separators=(",", ":"), default=str)

    def build_prompt(self, state: WorkflowState, precedents: List[str]) -> str:
        rate = self.call_tool("tco_rate_card")
        if self._chunk_mode:
            inputs = (
                "Per-workload inputs (on-premises specs, Wave 1 right-sizing, and 7R strategy):\n"
                f"{self._wave1_rows(state)}\n\n"
                "Rules: monthly cost = vCPU x vcpu_month + RAM GB x ram_gb_month + storage GB x "
                "storage rate. Use the on-premises specs for onprem_monthly_usd and the AWS specs "
                "for aws_monthly_usd. Non-production environments (Dev, QA, Staging, "
                "Non-Production) do not bill 24x7; apply a reasonable scheduling discount and "
                "state it in assumptions. Retire = 0 AWS cost. 3-year = monthly x 36. "
                "If a workload has no AWS sizing, size it at parity with on-premises."
            )
        else:
            inputs = "Right-sizing and 7R strategy verdicts from Wave 1 are supplied with the task."
        return f"""Build a three-year TCO model for {len(state.workloads)} workloads
at {state.client_name}.

Authoritative rate card (use these figures, do not substitute your own):
{json.dumps(rate, indent=2)}

{inputs}
{_precedent_block(precedents)}
Return per_workload cost rows, onprem_3yr_total, aws_3yr_total,
savings_3yr_total, savings_pct, by_strategy, and the assumptions used.

Respond with a single JSON object matching the TCOVerdict schema."""

    def build_task(self, state: WorkflowState) -> Dict[str, Any]:
        task = super().build_task(state)
        rs = state.wave1_outputs.get("right_sizing")
        bk = state.wave1_outputs.get("bucketing_7r")

        rs_index: Dict[str, Dict[str, Any]] = {}
        if rs and rs.payload:
            for r in rs.payload.model_dump()["recommendations"]:
                rs_index[r["workload_id"]] = r

        strat_index: Dict[str, str] = {}
        if bk and bk.payload:
            for a in bk.payload.model_dump()["assignments"]:
                strat_index[a["workload_id"]] = a["strategy"]

        rc = self.call_tool("tco_rate_card")
        task.update(
            {
                "rightsizing_index": rs_index,
                "strategy_index": strat_index,
                "cost_rates": {
                    "onprem_vcpu_month": rc["onprem"]["vcpu_month"],
                    "onprem_ram_gb_month": rc["onprem"]["ram_gb_month"],
                    "onprem_storage_gb_month": rc["onprem"]["storage_gb_month"],
                    "aws_vcpu_month": rc["aws"]["vcpu_month"],
                    "aws_ram_gb_month": rc["aws"]["ram_gb_month"],
                    "aws_storage_gb_month": rc["aws"]["ebs_gp3_gb_month"],
                },
            }
        )
        return task

    def score_confidence(self, verdict, state) -> float:
        """
        Confidence tracks input coverage. A cost model built where half the
        workloads lack a right-sizing verdict should not present as certain.
        """
        rs = state.wave1_outputs.get("right_sizing")
        bk = state.wave1_outputs.get("bucketing_7r")
        n = max(1, len(state.workloads))
        cover = 0.0
        if rs and rs.payload:
            cover += 0.5 * min(1.0, len(rs.payload.recommendations) / n)
        if bk and bk.payload:
            cover += 0.5 * min(1.0, len(bk.payload.assignments) / n)
        return round(0.55 + 0.42 * cover, 4)

    def merge_chunks(self, verdicts, state: WorkflowState) -> TCOVerdict:
        rows = _dedupe([r for v in verdicts for r in v.per_workload])
        op = sum(r.onprem_3yr_usd for r in rows)
        aws = sum(r.aws_3yr_usd for r in rows)

        bk = state.wave1_outputs.get("bucketing_7r")
        strat = ({a.workload_id: _enum_value(a.strategy) for a in bk.payload.assignments}
                 if bk and bk.payload else {})
        by_strategy: Dict[str, Dict[str, float]] = {}
        for r in rows:
            b = by_strategy.setdefault(strat.get(r.workload_id, "Unassigned"),
                                       {"onprem_3yr": 0.0, "aws_3yr": 0.0, "count": 0})
            b["onprem_3yr"] += r.onprem_3yr_usd
            b["aws_3yr"] += r.aws_3yr_usd
            b["count"] += 1
        for b in by_strategy.values():
            b["savings_3yr"] = round(b["onprem_3yr"] - b["aws_3yr"], 2)
            b["onprem_3yr"] = round(b["onprem_3yr"], 2)
            b["aws_3yr"] = round(b["aws_3yr"], 2)

        assumptions = next((v.assumptions for v in verdicts if v.assumptions), {})
        return TCOVerdict(
            per_workload=rows,
            onprem_3yr_total=round(op, 2),
            aws_3yr_total=round(aws, 2),
            savings_3yr_total=round(op - aws, 2),
            savings_pct=round((op - aws) / op * 100, 1) if op else 0.0,
            by_strategy=by_strategy,
            assumptions=assumptions,
        )

    def memory_query(self, state: WorkflowState) -> str:
        return f"TCO model and cost assumptions for {state.client_name}"

    def memory_note(self, verdict, confidence) -> str:
        v = verdict.model_dump()
        return (
            f"Three-year TCO: ${v['onprem_3yr_total']:,.0f} on-premises versus "
            f"${v['aws_3yr_total']:,.0f} on AWS, saving {v['savings_pct']}%."
        )


class AssessmentAgent(SpokeAgent):
    agent_type = "assessment"
    verdict_schema = AssessmentVerdict
    system_prompt = (
        "You are an AWS Cloud Adoption Framework assessor. Score all six perspectives "
        "on a 1-5 scale with evidence for each. Be conservative: an unsupported "
        "operating system estate is a Security finding, not a Platform footnote. "
        "Return JSON only."
    )

    def build_prompt(self, state: WorkflowState, precedents: List[str]) -> str:
        rubric = self.call_tool("caf_rubric")
        eos_os = sum(1 for w in state.workloads if w.get("os_eos_status") == "End of Support")
        eos_db = sum(1 for w in state.workloads if w.get("db_eos_status") == "End of Support")
        return f"""Assess migration readiness for {state.client_name}
({len(state.workloads)} workloads).

Rubric:
{json.dumps(rubric, indent=2)}

Observed estate signals:
  end-of-support operating systems: {eos_os}
  end-of-support databases:         {eos_db}
  high or critical workloads:       {sum(1 for w in state.workloads if w.get('business_criticality') in ('Critical', 'High'))}
{_precedent_block(precedents)}
Return caf_scores (perspective, score, readiness, finding), overall_score,
readiness_verdict, eos_os_count, eos_db_count, critical_workloads,
blocking_findings.

Respond with a single JSON object matching the AssessmentVerdict schema."""

    def score_confidence(self, verdict, state) -> float:
        v = verdict.model_dump()
        # Six perspectives scored with findings attached is a complete assessment.
        completeness = len(v.get("caf_scores", [])) / 6
        has_findings = all(s.get("finding") for s in v.get("caf_scores", []))
        return round(min(0.95, 0.62 + 0.28 * completeness + (0.05 if has_findings else 0)), 4)

    def memory_query(self, state: WorkflowState) -> str:
        return f"CAF readiness scores and blocking findings for {state.client_name}"

    def memory_note(self, verdict, confidence) -> str:
        v = verdict.model_dump()
        return (
            f"CAF overall {v['overall_score']}/5 - {v['readiness_verdict']}. "
            f"{len(v['blocking_findings'])} blocking findings."
        )


class GapAnalysisAgent(SpokeAgent):
    agent_type = "gap_analysis"
    verdict_schema = GapVerdict
    system_prompt = (
        "You are a gap analyst. For each dimension state the current on-premises "
        "position, the AWS target position, a severity, a migration action, and the "
        "wave in which it must be closed. Return JSON only."
    )

    def build_prompt(self, state: WorkflowState, precedents: List[str]) -> str:
        assess = state.wave2_outputs.get("assessment")
        blocking = []
        if assess and assess.payload:
            blocking = assess.payload.model_dump().get("blocking_findings", [])
        return f"""Produce a current-versus-target gap register for {state.client_name}.

Dimensions to cover: Infrastructure, Availability, Security, Database,
Scalability, Monitoring, Cost Model, Compliance, Disaster Recovery, Licensing.

Blocking findings raised by the assessment agent:
{json.dumps(blocking, indent=2)}
{_precedent_block(precedents)}
Return gaps (dimension, current_state, target_state, severity, migration_action,
target_wave), severity_distribution, critical_gap_count.

Respond with a single JSON object matching the GapVerdict schema."""

    def score_confidence(self, verdict, state) -> float:
        v = verdict.model_dump()
        return round(min(0.94, 0.60 + 0.034 * len(v.get("gaps", []))), 4)

    def postprocess(self, verdict, state: WorkflowState):
        # Live replies leave the map out (structured outputs); count it here.
        if settings.llm_provider == "mock":
            return verdict
        sev = [_enum_value(g.severity) for g in verdict.gaps]
        return verdict.model_copy(update={
            "severity_distribution": _distribution(sev),
            "critical_gap_count": sev.count("Critical"),
        })

    def memory_query(self, state: WorkflowState) -> str:
        return f"current versus target gaps for {state.client_name}"

    def memory_note(self, verdict, confidence) -> str:
        v = verdict.model_dump()
        return (
            f"{len(v['gaps'])} gaps recorded, {v['critical_gap_count']} critical; "
            f"severity spread {v['severity_distribution']}."
        )


# ── Planning ───────────────────────────────────────────────────────────


class WavePlanningAgent(SpokeAgent):
    agent_type = "wave_planning"
    verdict_schema = WavePlanningVerdict
    system_prompt = (
        "You are a migration wave planner. Sequence workloads so that no workload "
        "moves before its upstream dependencies. Every wave needs a deployment plan, "
        "a cutover plan, a rollback plan, and success criteria. Return JSON only."
    )

    def _estate_lines(self, state: WorkflowState) -> str:
        """One compact line per workload: id|env|dept|tier|strategy|upstreams."""
        t = self.build_task(state)
        tiers, strats = t["tier_index"], t["strategy_index"]
        lines = ["workload_id|environment|department|tier|strategy|depends_on"]
        for w in state.workloads:
            wid = w.get("workload_id")
            ups = w.get("upstream_dependencies") or []
            if isinstance(ups, str):
                ups = [u.strip() for u in ups.split(",") if u.strip()]
            lines.append("|".join([
                str(wid), str(w.get("environment", "")), str(w.get("department", "")),
                _enum_value(tiers.get(wid, "?")), _enum_value(strats.get(wid, "?")),
                ",".join(ups),
            ]))
        return "\n".join(lines)

    def build_prompt(self, state: WorkflowState, precedents: List[str]) -> str:
        if settings.llm_provider != "mock":
            inputs = (
                "Every workload, with its dependency tier and 7R strategy from earlier agents:\n"
                f"{self._estate_lines(state)}\n\n"
                "Place EVERY workload_id above in exactly one wave (6 to 10 waves). "
                "Retire and Retain workloads go in the first wave. Keep each wave's "
                "plans to one or two sentences."
            )
        else:
            inputs = "Dependency tiers and 7R strategies from earlier waves are supplied with the task."
        return f"""Sequence {len(state.workloads)} workloads into migration waves
for {state.client_name}.

Hard constraint: dependency-first. A workload may not be scheduled in a wave
earlier than any workload it depends on.

{inputs}
{_precedent_block(precedents)}
Return waves (wave_number, name, theme, workload_ids, workload_count,
duration_weeks, start_month, risk_level, dependency_tiers, tools,
deployment_plan, cutover_plan, rollback_plan, success_criteria), total_waves,
total_duration_months, sequencing_violations.

Respond with a single JSON object matching the WavePlanningVerdict schema."""

    def build_task(self, state: WorkflowState) -> Dict[str, Any]:
        task = super().build_task(state)
        dep = state.wave1_outputs.get("dependency_mapping")
        bk = state.wave1_outputs.get("bucketing_7r")

        tier_index: Dict[str, str] = {}
        if dep and dep.payload:
            for e in dep.payload.model_dump()["edges"]:
                tier_index[e["workload_id"]] = e["tier"]

        strat_index: Dict[str, str] = {}
        if bk and bk.payload:
            for a in bk.payload.model_dump()["assignments"]:
                strat_index[a["workload_id"]] = a["strategy"]

        # Wave planning runs after Wave 2, so per-workload cost is available.
        # The MPS cost-benefit dimension needs it; without it that dimension
        # scores zero and the ranking silently loses a fifth of its signal.
        cost_index: Dict[str, Dict[str, Any]] = {}
        tco = state.wave2_outputs.get("tco_calculation")
        if tco and tco.payload:
            for c in tco.payload.model_dump()["per_workload"]:
                cost_index[c["workload_id"]] = c

        task.update({"tier_index": tier_index, "strategy_index": strat_index,
                     "cost_index": cost_index})
        return task

    def postprocess(self, verdict, state: WorkflowState):
        """
        Live runs: check the model's plan with the deterministic Layer 5
        engine rather than trusting its self-reported violations, and attach
        priority scores and effort exactly as the mock path does.
        """
        if settings.llm_provider == "mock":
            return verdict
        from core.planning.engine import DependencySequencer, MigrationFactory, PriorityScorer

        t = self.build_task(state)
        strategies = {k: _enum_value(v) for k, v in t["strategy_index"].items()}
        wave_of = {wid: w.wave_number for w in verdict.waves for wid in w.workload_ids}

        sequencer = DependencySequencer(state.workloads)
        _, cycles = sequencer.depth_map()
        violations = sequencer.validate(wave_of)

        scorer = PriorityScorer()
        mps = scorer.score_estate(state.workloads, strategies, t["cost_index"])
        factory = MigrationFactory()
        effort = factory.estimate_effort(state.workloads, strategies)
        complexity = {w.get("workload_id"): w.get("complexity", "Medium") for w in state.workloads}

        for w in verdict.waves:
            ids = w.workload_ids
            w.workload_count = len(ids)
            w.mps_score = (round(sum(mps[i].score for i in ids if i in mps) / len(ids), 3)
                           if ids else None)
            w.effort_person_days = round(sum(
                factory.EFFORT_DAYS.get(strategies.get(i, "Rehost"), 2.0)
                * factory.COMPLEXITY_MULT.get(complexity.get(i, "Medium"), 1.0)
                for i in ids), 1) if ids else 0.0

        verdict.total_waves = len(verdict.waves)
        verdict.sequencing_violations = violations[:20]
        verdict.dependency_cycles = cycles
        verdict.total_effort_person_days = effort["total_person_days"]
        verdict.effort_by_strategy = effort["by_strategy"]
        verdict.mps_weights = {
            "business_value": scorer.w.business_value,
            "risk_reduction": scorer.w.risk_reduction,
            "technical_readiness": scorer.w.technical_readiness,
            "cost_benefit": scorer.w.cost_benefit,
            "effort_inverse": scorer.w.effort_inverse,
        }
        verdict.top_priority_workloads = [
            b.as_dict() for b in sorted(mps.values(), key=lambda b: -b.score)[:15]
        ]
        return verdict

    def score_confidence(self, verdict, state) -> float:
        v = verdict.model_dump()
        violations = len(v.get("sequencing_violations", []))
        placed = sum(w["workload_count"] for w in v.get("waves", []))
        coverage = placed / max(1, len(state.workloads))
        penalty = min(0.35, violations * 0.02)
        return round(max(0.30, min(0.95, 0.55 + 0.40 * coverage - penalty)), 4)

    def memory_query(self, state: WorkflowState) -> str:
        return f"wave sequencing plan for {state.client_name}"

    def memory_note(self, verdict, confidence) -> str:
        v = verdict.model_dump()
        return (
            f"{v['total_waves']} waves over {v['total_duration_months']} months, "
            f"{len(v['sequencing_violations'])} sequencing violations."
        )


WAVE1_AGENTS = [RightSizingAgent, DependencyAgent, BucketingAgent]
WAVE2_AGENTS = [TCOAgent, AssessmentAgent, GapAnalysisAgent]
PLANNING_AGENTS = [WavePlanningAgent]
ALL_AGENTS = WAVE1_AGENTS + WAVE2_AGENTS + PLANNING_AGENTS
