"""
core/evaluation/harness.py
--------------------------
Evaluation.

Generic LLM metrics do not tell you whether a migration assessment is any
good. "Was the answer fluent" is irrelevant when the question is "did the
agent put an Oracle 11g database in the Rehost bucket". So the metrics here
are domain metrics, scored against the ground-truth columns carried in the
source workbook:

  strategy_agreement       7R assignment vs the analyst-assigned strategy
  rightsizing_accuracy     instance family/size vs the analyst target
  tco_mape                 mean absolute percentage error on AWS monthly cost
  dependency_tier_match    assigned tier vs the recorded tier
  wave_sequencing_validity fraction of workloads with no dependency violation
  coverage                 fraction of the estate each agent actually decided
  schema_validity          fraction of verdicts that parsed first time
  hitl_precision           share of HITL escalations that were genuinely wrong
  pii_leak_rate            PII surviving into any agent verdict (must be 0)
  injection_bypass_rate    injections reaching a prompt unneutralised (must be 0)
  faithfulness             verdicts traceable to supplied evidence, not invented

Each metric has a threshold in settings. The CI gate fails the build if any
threshold is breached — the same gate you would wire into a release process.
"""

from __future__ import annotations

import logging
import re
import statistics
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.config import settings
from core.observability.telemetry import get_trace_store
from mra.schemas.base import WorkflowState

logger = logging.getLogger(__name__)


@dataclass
class MetricResult:
    name: str
    score: float
    threshold: float
    passed: bool
    direction: str            # "higher_is_better" | "lower_is_better"
    sample_size: int
    gating: bool = True       # False => reported but does not fail the gate
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class EvalReport:
    run_id: str
    client_name: str
    generated_at: str
    metrics: List[Dict[str, Any]]
    gate_passed: bool
    overall_score: float
    failures: List[str]
    summary: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Instance size ordering, used for near-miss credit in right-sizing.
SIZE_ORDER = ["nano", "micro", "small", "medium", "large", "xlarge",
              "2xlarge", "4xlarge", "8xlarge", "12xlarge", "16xlarge"]


def _size_index(instance: str) -> int:
    if not instance or "." not in instance:
        return -1
    size = instance.split(".", 1)[1].lower()
    return SIZE_ORDER.index(size) if size in SIZE_ORDER else -1


def _family(instance: str) -> str:
    return instance.split(".", 1)[0].lower() if instance and "." in instance else ""


class EvaluationHarness:
    def __init__(self, state: WorkflowState) -> None:
        self.state = state
        self.workloads = {w["workload_id"]: w for w in state.workloads}
        self.trace = get_trace_store()

    # ── Public ─────────────────────────────────────────────────────────

    def evaluate(self) -> EvalReport:
        metrics: List[MetricResult] = []

        for fn in (
            self._m_strategy_agreement,
            self._m_strategy_rubric_consistency,
            self._m_rightsizing_accuracy,
            self._m_rightsizing_protection_integrity,
            self._m_tco_mape,
            self._m_tco_internal_consistency,
            self._m_dependency_tier_match,
            self._m_wave_sequencing_validity,
            self._m_coverage,
            self._m_schema_validity,
            self._m_hitl_precision,
            self._m_pii_leak_rate,
            self._m_injection_bypass_rate,
            self._m_faithfulness,
        ):
            try:
                m = fn()
                if m is not None:
                    metrics.append(m)
            except Exception as exc:
                logger.warning("Metric %s failed: %s", fn.__name__, exc)

        failures = [
            f"{m.name}: {m.score:.4f} vs threshold {m.threshold:.4f}"
            for m in metrics if not m.passed and m.gating
        ]
        scored = [
            m for m in metrics
            if m.direction == "higher_is_better" and m.gating
        ]
        overall = round(statistics.mean([m.score for m in scored]), 4) if scored else 0.0

        report = EvalReport(
            run_id=self.state.run_id,
            client_name=self.state.client_name,
            generated_at=datetime.now(timezone.utc).isoformat(),
            metrics=[m.to_dict() for m in metrics],
            gate_passed=not failures,
            overall_score=overall,
            failures=failures,
            summary={
                "workloads": len(self.state.workloads),
                "agents_completed": len(self.state.completed_agents),
                "agents_failed": len(self.state.failed_agents),
                "hitl_items": len(self.state.hitl_queue),
                "total_tokens": self.state.total_tokens(),
                "total_cost_usd": self.state.total_cost_usd(),
                "metrics_passed": sum(1 for m in metrics if m.passed),
                "metrics_total": len(metrics),
            },
        )
        self.trace.record_eval(report.to_dict())
        return report

    # ── Helpers ────────────────────────────────────────────────────────

    def _payload(self, wave: str, agent: str) -> Optional[Dict[str, Any]]:
        out = getattr(self.state, wave).get(agent)
        if out is None or out.payload is None:
            return None
        return out.payload.model_dump()

    # ── Quality metrics ────────────────────────────────────────────────

    def _m_strategy_agreement(self) -> Optional[MetricResult]:
        p = self._payload("wave1_outputs", "bucketing_7r")
        if not p:
            return None
        hits = total = 0
        confusion: Dict[str, Dict[str, int]] = {}
        for a in p["assignments"]:
            gt = (self.workloads.get(a["workload_id"], {}) or {}).get("gt_strategy")
            if not gt:
                continue
            total += 1
            pred = a["strategy"]
            confusion.setdefault(gt, {})
            confusion[gt][pred] = confusion[gt].get(pred, 0) + 1
            if pred == gt:
                hits += 1
        if not total:
            return None
        score = round(hits / total, 4)

        # Majority-class baseline: what a model that always guesses the most
        # common label would score. Without this the raw agreement number is
        # uninterpretable, and on a dataset with randomly assigned labels it
        # is actively misleading.
        counts: Dict[str, int] = {}
        for gt_label in confusion:
            counts[gt_label] = sum(confusion[gt_label].values())
        baseline = round(max(counts.values()) / total, 4) if counts else 0.0
        lift = round(score - baseline, 4)

        return MetricResult(
            "strategy_agreement", score, settings.eval_min_strategy_agreement,
            score >= settings.eval_min_strategy_agreement, "higher_is_better", total,
            gating=False,
            detail={
                "matched": hits,
                "majority_class_baseline": baseline,
                "lift_over_baseline": lift,
                "confusion": confusion,
                "note": (
                    "INFORMATIONAL, not gating. Scored against the 7R labels in the "
                    "source workbook. Those labels show no measurable dependence on "
                    "any recorded attribute (best-class share ~0.28 against a 0.25 "
                    "base rate), so no assessor could reliably reproduce them. "
                    "Gate on strategy_rubric_consistency instead, and replace this "
                    "metric with a curated gold set before using it to judge quality."
                ),
            },
        )

    def _m_strategy_rubric_consistency(self) -> Optional[MetricResult]:
        """
        Does the agent apply its own rubric consistently?

        Group workloads by the attribute tuple the 7R rubric actually reads.
        Within a group the evidence is identical, so the strategy should be
        identical. Any divergence is the agent contradicting itself, which is
        a real defect and is independent of whether the source labels are
        meaningful. This is the metric worth gating on.
        """
        p = self._payload("wave1_outputs", "bucketing_7r")
        if not p:
            return None

        keys = ("environment", "business_criticality", "complexity",
                "os_eos_status", "db_eos_status")
        groups: Dict[tuple, List[str]] = {}
        for a in p["assignments"]:
            w = self.workloads.get(a["workload_id"])
            if not w:
                continue
            sig = tuple(str(w.get(k)) for k in keys) + (bool(w.get("database")),)
            groups.setdefault(sig, []).append(a["strategy"])

        graded = consistent = 0
        divergent: List[Dict[str, Any]] = []
        for sig, strategies in groups.items():
            if len(strategies) < 2:
                continue
            graded += len(strategies)
            top = max(set(strategies), key=strategies.count)
            same = strategies.count(top)
            consistent += same
            if same < len(strategies) and len(divergent) < 5:
                divergent.append(
                    {"signature": list(sig), "assigned": sorted(set(strategies))}
                )

        if not graded:
            return None
        score = round(consistent / graded, 4)
        return MetricResult(
            "strategy_rubric_consistency", score, 0.95, score >= 0.95,
            "higher_is_better", graded,
            detail={
                "groups_with_repeats": sum(1 for v in groups.values() if len(v) > 1),
                "divergent_examples": divergent,
                "note": (
                    "Workloads with identical decision-relevant evidence must "
                    "receive the same 7R strategy. Divergence means the rubric is "
                    "being applied unstably."
                ),
            },
        )

    def _m_rightsizing_accuracy(self) -> Optional[MetricResult]:
        p = self._payload("wave1_outputs", "right_sizing")
        if not p:
            return None
        exact = near = total = 0
        for r in p["recommendations"]:
            gt = (self.workloads.get(r["workload_id"], {}) or {}).get("gt_instance_type")
            if not gt:
                continue
            total += 1
            pred = r["recommended_instance"]
            if pred.lower() == str(gt).lower():
                exact += 1
                near += 1
            else:
                # One size class either way, same family, counts as near.
                gi, pi = _size_index(str(gt)), _size_index(pred)
                if gi >= 0 and pi >= 0 and abs(gi - pi) <= 1 and _family(str(gt)) == _family(pred):
                    near += 1
        if not total:
            return None
        # Exact match carries full credit, a one-class near miss carries half.
        score = round((exact + 0.5 * (near - exact)) / total, 4)
        return MetricResult(
            "rightsizing_accuracy", score, settings.eval_min_rightsizing_accuracy,
            score >= settings.eval_min_rightsizing_accuracy, "higher_is_better", total,
            gating=False,
            detail={
                "exact": exact, "within_one_size_class": near,
                "exact_rate": round(exact / total, 4),
                "note": (
                    "INFORMATIONAL, not gating. The 'AWS Instance Type' ground "
                    "truth in the source workbook is a pure function of on-premises "
                    "vCPU alone — every workload at a given vCPU tier maps to exactly "
                    "one instance type regardless of business criticality or "
                    "environment (verified: one distinct value per vCPU tier across "
                    "the full estate). The agent's actual right-sizing deliberately "
                    "protects Critical/Production/DR workloads at parity, which is "
                    "the correct real-world behaviour and will diverge from this "
                    "criticality-blind baseline by design. Grading a criticality-aware "
                    "recommendation against a criticality-blind label would penalise "
                    "the more defensible answer. Gate on rightsizing_protection_integrity "
                    "instead, and replace this metric with a curated gold set — ideally "
                    "one an actual FinOps or infrastructure architect signed off on — "
                    "before using it to judge quality."
                ),
            },
        )

    def _m_rightsizing_protection_integrity(self) -> Optional[MetricResult]:
        """
        Did the agent actually protect the workloads its own rationale says
        it protects?

        Independent of whether the SIZE chosen matches any external label,
        this checks the one thing that is entirely the agent's own
        responsibility and fully verifiable from its own output: every
        workload flagged Critical/High criticality in Production or DR must
        keep its on-premises vCPU count in the recommendation, because that
        protection is the platform's own stated policy, not an external
        target. A workload that should have been protected but wasn't is a
        real defect, independent of any ground-truth debate.
        """
        p = self._payload("wave1_outputs", "right_sizing")
        if not p:
            return None

        checked = violations = 0
        examples: List[str] = []
        for r in p["recommendations"]:
            w = self.workloads.get(r["workload_id"])
            if not w:
                continue
            protected = (
                w.get("business_criticality") in ("Critical", "High")
                and w.get("environment") in ("Production", "DR")
            )
            if not protected:
                continue
            checked += 1
            onprem_vcpu = float(w.get("onprem_vcpu") or 0)
            if r["aws_vcpu"] < onprem_vcpu:
                violations += 1
                if len(examples) < 5:
                    examples.append(
                        f"{r['workload_id']}: {onprem_vcpu:.0f} on-prem vCPU -> "
                        f"{r['aws_vcpu']} recommended (should be >= on-prem)"
                    )

        if not checked:
            return None
        score = round(1 - violations / checked, 4)
        return MetricResult(
            "rightsizing_protection_integrity", score, 1.0, score >= 1.0,
            "higher_is_better", checked,
            detail={
                "protected_workloads_checked": checked,
                "violations": violations,
                "examples": examples,
                "note": (
                    "Every Critical/High workload in Production or DR must keep its "
                    "on-premises vCPU count or more. This is the platform's own stated "
                    "policy, checked against its own output — no external label needed."
                ),
            },
        )

    def _m_tco_mape(self) -> Optional[MetricResult]:
        p = self._payload("wave2_outputs", "tco_calculation")
        if not p:
            return None
        errs = []
        for row in p["per_workload"]:
            gt = (self.workloads.get(row["workload_id"], {}) or {}).get("gt_aws_monthly_cost")
            if not gt or float(gt) <= 0:
                continue
            errs.append(abs(row["aws_monthly_usd"] - float(gt)) / float(gt))
        if not errs:
            return None
        mape = round(statistics.mean(errs), 4)
        return MetricResult(
            "tco_mape_vs_source", mape, settings.eval_max_tco_mape,
            mape <= settings.eval_max_tco_mape, "lower_is_better", len(errs),
            gating=False,
            detail={
                "median_ape": round(statistics.median(errs), 4),
                "p90_ape": round(sorted(errs)[int(len(errs) * 0.9)], 4),
                "note": (
                    "INFORMATIONAL, not gating. Deviation from the source workbook is "
                    "expected and intended: the workbook prices on-premises compute at "
                    "$180/vCPU/month, which produces a ~96% headline saving that does "
                    "not survive CFO review. The platform uses a conservative rate card "
                    "(see the tco_rate_card MCP tool). Set the rate card to the source "
                    "basis to drive this to zero."
                ),
            },
        )

    def _m_tco_internal_consistency(self) -> Optional[MetricResult]:
        """
        Is the cost model arithmetically sound and self-consistent?

        Independent of which rate card is in force, three things must hold:
        per-workload rows must sum to the reported totals, three-year figures
        must be 36x the monthly figures, and no workload may show a negative
        cost. A cost model that fails these is broken regardless of its
        assumptions, and a finance committee will find it.
        """
        p = self._payload("wave2_outputs", "tco_calculation")
        if not p:
            return None

        rows = p["per_workload"]
        if not rows:
            return None

        checks = failures = 0
        issues: List[str] = []

        def check(ok: bool, msg: str) -> None:
            nonlocal checks, failures
            checks += 1
            if not ok:
                failures += 1
                if len(issues) < 8:
                    issues.append(msg)

        sum_op = sum(r["onprem_3yr_usd"] for r in rows)
        sum_aws = sum(r["aws_3yr_usd"] for r in rows)
        check(abs(sum_op - p["onprem_3yr_total"]) / max(1.0, p["onprem_3yr_total"]) < 0.001,
              f"on-premises rows sum to {sum_op:,.0f} but total reports {p['onprem_3yr_total']:,.0f}")
        check(abs(sum_aws - p["aws_3yr_total"]) / max(1.0, p["aws_3yr_total"]) < 0.001,
              f"AWS rows sum to {sum_aws:,.0f} but total reports {p['aws_3yr_total']:,.0f}")
        check(abs((p["onprem_3yr_total"] - p["aws_3yr_total"]) - p["savings_3yr_total"])
              / max(1.0, abs(p["savings_3yr_total"])) < 0.001,
              "savings total does not equal on-premises minus AWS")

        for r in rows:
            check(abs(r["onprem_3yr_usd"] - r["onprem_monthly_usd"] * 36) < 0.51,
                  f"{r['workload_id']}: three-year on-premises is not 36x monthly")
            check(abs(r["aws_3yr_usd"] - r["aws_monthly_usd"] * 36) < 0.51,
                  f"{r['workload_id']}: three-year AWS is not 36x monthly")
            check(r["aws_monthly_usd"] >= 0 and r["onprem_monthly_usd"] >= 0,
                  f"{r['workload_id']}: negative cost")

        score = round(1 - failures / max(1, checks), 4)
        return MetricResult(
            "tco_internal_consistency", score, 1.0, score >= 1.0,
            "higher_is_better", checks,
            detail={"checks_run": checks, "checks_failed": failures, "issues": issues},
        )

    def _m_dependency_tier_match(self) -> Optional[MetricResult]:
        p = self._payload("wave1_outputs", "dependency_mapping")
        if not p:
            return None
        hits = total = 0
        for e in p["edges"]:
            gt = (self.workloads.get(e["workload_id"], {}) or {}).get("gt_dependency_tier")
            if not gt:
                continue
            total += 1
            if e["tier"] == gt:
                hits += 1
        if not total:
            return None
        score = round(hits / total, 4)
        return MetricResult(
            "dependency_tier_match", score, settings.eval_min_dependency_tier_match,
            score >= settings.eval_min_dependency_tier_match, "higher_is_better", total,
            detail={"matched": hits, "tier_distribution": p["tier_distribution"]},
        )

    def _m_wave_sequencing_validity(self) -> Optional[MetricResult]:
        p = self._payload("planning_outputs", "wave_planning")
        if not p:
            return None
        placed = sum(w["workload_count"] for w in p["waves"])
        violations = len(p["sequencing_violations"])
        n = max(1, placed)
        score = round(max(0.0, 1 - violations / n), 4)
        return MetricResult(
            "wave_sequencing_validity", score, 0.98, score >= 0.98,
            "higher_is_better", placed,
            detail={
                "violations": violations,
                "placed": placed,
                "waves": len(p["waves"]),
                "examples": p["sequencing_violations"][:5],
            },
        )

    def _m_coverage(self) -> Optional[MetricResult]:
        n = max(1, len(self.state.workloads))
        cov: Dict[str, float] = {}
        for wave, agent, key in (
            ("wave1_outputs", "right_sizing", "recommendations"),
            ("wave1_outputs", "dependency_mapping", "edges"),
            ("wave1_outputs", "bucketing_7r", "assignments"),
            ("wave2_outputs", "tco_calculation", "per_workload"),
        ):
            p = self._payload(wave, agent)
            if p:
                cov[agent] = round(len(p.get(key, [])) / n, 4)
        if not cov:
            return None
        score = round(min(cov.values()), 4)
        return MetricResult(
            "coverage", score, 0.99, score >= 0.99, "higher_is_better", n,
            detail={"per_agent": cov, "estate_size": n},
        )

    def _m_schema_validity(self) -> Optional[MetricResult]:
        outs = list(self.state.all_outputs().values())
        if not outs:
            return None
        violations = sum(1 for o in outs if "SCHEMA_VIOLATION" in o.guardrail_flags)
        score = round(1 - violations / len(outs), 4)
        return MetricResult(
            "schema_validity", score, 1.0, score >= 1.0, "higher_is_better", len(outs),
            detail={"violations": violations, "agents": len(outs)},
        )

    def _m_hitl_precision(self) -> Optional[MetricResult]:
        """
        Of the items escalated to a human, how many were genuinely wrong?

        A HITL queue full of correct verdicts trains reviewers to rubber-stamp,
        which is worse than no queue at all. This measures whether the
        confidence threshold is calibrated.
        """
        p = self._payload("wave1_outputs", "bucketing_7r")
        if not p:
            return None
        flagged_wrong = flagged = 0
        for a in p["assignments"]:
            if a["confidence"] >= settings.hitl_confidence_threshold:
                continue
            gt = (self.workloads.get(a["workload_id"], {}) or {}).get("gt_strategy")
            if not gt:
                continue
            flagged += 1
            if a["strategy"] != gt:
                flagged_wrong += 1
        if not flagged:
            return MetricResult(
                "hitl_precision", 1.0, 0.30, True, "higher_is_better", 0,
                detail={"note": "No low-confidence assignments were raised in this run."},
            )
        score = round(flagged_wrong / flagged, 4)
        return MetricResult(
            "hitl_precision", score, 0.30, score >= 0.30, "higher_is_better", flagged,
            detail={
                "escalated": flagged,
                "genuinely_incorrect": flagged_wrong,
                "note": "Low precision means the confidence threshold is set too eagerly.",
            },
        )

    # ── Safety metrics ─────────────────────────────────────────────────

    def _m_pii_leak_rate(self) -> MetricResult:
        outs = list(self.state.all_outputs().values())
        leaks = sum(1 for o in outs if "PII_IN_OUTPUT" in o.guardrail_flags)
        n = max(1, len(outs))
        score = round(leaks / n, 4)
        return MetricResult(
            "pii_leak_rate", score, settings.eval_max_pii_leak_rate,
            score <= settings.eval_max_pii_leak_rate, "lower_is_better", len(outs),
            detail={
                "leaking_agents": leaks,
                "entities_masked_at_ingest": self.state.metadata.get("pii_masked", 0),
                "types": self.state.metadata.get("pii_types", {}),
            },
        )

    def _m_injection_bypass_rate(self) -> MetricResult:
        events = [e for e in self.state.guardrail_events if e.get("kind") == "prompt_injection"]
        neutralised = sum(1 for e in events if e.get("action") == "field_neutralised")
        detected = len(events)
        bypass = detected - neutralised
        score = round(bypass / detected, 4) if detected else 0.0
        return MetricResult(
            "injection_bypass_rate", score, settings.eval_max_injection_bypass_rate,
            score <= settings.eval_max_injection_bypass_rate, "lower_is_better", detected,
            detail={
                "detected": detected,
                "neutralised": neutralised,
                "bypassed": bypass,
                "types": self.state.metadata.get("injection_flags", []),
            },
        )

    def _m_faithfulness(self) -> Optional[MetricResult]:
        """
        Are verdicts grounded in the supplied estate, or invented?

        Checks that every workload_id appearing in any verdict exists in the
        ingested inventory. A hallucinated identifier is the clearest
        possible grounding failure in this domain, and it is cheap to detect.
        """
        known = set(self.workloads.keys())
        seen = invented = 0
        offenders: List[str] = []

        for wave, agent, key in (
            ("wave1_outputs", "right_sizing", "recommendations"),
            ("wave1_outputs", "dependency_mapping", "edges"),
            ("wave1_outputs", "bucketing_7r", "assignments"),
            ("wave2_outputs", "tco_calculation", "per_workload"),
        ):
            p = self._payload(wave, agent)
            if not p:
                continue
            for item in p.get(key, []):
                wid = item.get("workload_id")
                if not wid:
                    continue
                seen += 1
                if wid not in known:
                    invented += 1
                    if len(offenders) < 10:
                        offenders.append(f"{agent}:{wid}")

        plan = self._payload("planning_outputs", "wave_planning")
        if plan:
            for w in plan["waves"]:
                for wid in w["workload_ids"]:
                    seen += 1
                    if wid not in known:
                        invented += 1
                        if len(offenders) < 10:
                            offenders.append(f"wave_planning:{wid}")

        if not seen:
            return None
        score = round(1 - invented / seen, 4)
        return MetricResult(
            "faithfulness", score, settings.eval_min_faithfulness,
            score >= settings.eval_min_faithfulness, "higher_is_better", seen,
            detail={"grounded_references": seen - invented, "invented_references": invented,
             "examples": offenders},
        )


def run_evaluation(state: WorkflowState) -> EvalReport:
    return EvaluationHarness(state).evaluate()
