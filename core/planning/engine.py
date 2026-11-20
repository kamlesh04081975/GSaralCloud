"""
core/planning/engine.py
-----------------------
Layer 5 — Wave Planning Engine.

The architecture specifies three distinct components. They are separated
here because they answer three different questions, and collapsing them
into one heuristic (as an earlier revision did) hides which one is wrong
when a wave plan looks off:

  DependencySequencer   "What *must* move before what?"
                        Topological sort over the dependency graph. This is
                        a hard constraint — violating it breaks the
                        migration.

  PriorityScorer        "Of the things that *could* move now, which
                        *should*?" A five-dimension Migration Priority
                        Score. This is a soft preference used to order
                        within what the sequencer allows.

  MigrationFactory      "How long will it take and what does the team do?"
                        Effort estimation and runbook content.

The separation matters operationally: a sequencing violation is a defect,
whereas a low MPS ordering is a judgement call an assessor may override.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)


# ── Dependency sequencer ───────────────────────────────────────────────


class DependencySequencer:
    """
    Topological sort with explicit cycle reporting.

    Kahn's algorithm. Any node left unemitted at the end is part of a cycle;
    real estates do contain circular dependencies (two services calling each
    other), so cycles are reported and broken deterministically rather than
    raising.
    """

    def __init__(self, workloads: List[Dict[str, Any]]) -> None:
        self.ids: Set[str] = {w["workload_id"] for w in workloads}
        self.deps: Dict[str, List[str]] = {}
        for w in workloads:
            wid = w["workload_id"]
            ups = w.get("upstream_dependencies") or []
            if isinstance(ups, str):
                ups = [u.strip() for u in ups.split(",") if u.strip()]
            self.deps[wid] = [u for u in ups if u in self.ids and u != wid]

    def depth_map(self) -> Tuple[Dict[str, int], List[List[str]]]:
        """
        Longest-path depth per workload, plus any cycles found.

        Depth 0 means nothing upstream — a foundation service. Depth is the
        floor on which wave a workload may occupy.
        """
        indeg = {wid: 0 for wid in self.ids}
        dependents: Dict[str, List[str]] = {wid: [] for wid in self.ids}
        for wid, ups in self.deps.items():
            indeg[wid] = len(ups)
            for u in ups:
                dependents[u].append(wid)

        depth = {wid: 0 for wid in self.ids}
        queue = [wid for wid, d in indeg.items() if d == 0]
        emitted: List[str] = []

        while queue:
            wid = queue.pop(0)
            emitted.append(wid)
            for child in dependents[wid]:
                depth[child] = max(depth[child], depth[wid] + 1)
                indeg[child] -= 1
                if indeg[child] == 0:
                    queue.append(child)

        cycles: List[List[str]] = []
        stuck = self.ids - set(emitted)
        if stuck:
            logger.warning("Dependency cycle involves %d workloads", len(stuck))
            cycles = [sorted(stuck)[:20]]
            # Break deterministically so planning can still complete.
            for wid in stuck:
                depth[wid] = max(depth.get(u, 0) for u in self.deps[wid]) + 1 if self.deps[wid] else 0

        return depth, cycles

    def validate(self, wave_of: Dict[str, int]) -> List[str]:
        """Every upstream must sit in an earlier or equal wave."""
        violations: List[str] = []
        for wid, ups in self.deps.items():
            if wid not in wave_of:
                continue
            for u in ups:
                if u in wave_of and wave_of[u] > wave_of[wid]:
                    violations.append(
                        f"{wid} (wave {wave_of[wid]}) depends on {u} (wave {wave_of[u]})"
                    )
        return violations


# ── Priority scorer ────────────────────────────────────────────────────


@dataclass
class MPSWeights:
    """
    Migration Priority Score weights. Must sum to 1.0.

    Defaults favour risk reduction and quick wins early, which is what makes
    a programme's first waves build confidence rather than consume it.
    """

    business_value: float = 0.25
    risk_reduction: float = 0.30
    technical_readiness: float = 0.20
    cost_benefit: float = 0.15
    effort_inverse: float = 0.10

    def validate(self) -> None:
        total = (self.business_value + self.risk_reduction + self.technical_readiness
                 + self.cost_benefit + self.effort_inverse)
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"MPS weights must sum to 1.0, got {total}")


@dataclass
class MPSBreakdown:
    workload_id: str
    business_value: float
    risk_reduction: float
    technical_readiness: float
    cost_benefit: float
    effort_inverse: float
    score: float
    rationale: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "workload_id": self.workload_id,
            "business_value": round(self.business_value, 3),
            "risk_reduction": round(self.risk_reduction, 3),
            "technical_readiness": round(self.technical_readiness, 3),
            "cost_benefit": round(self.cost_benefit, 3),
            "effort_inverse": round(self.effort_inverse, 3),
            "score": round(self.score, 3),
            "rationale": self.rationale,
        }


class PriorityScorer:
    """Five-dimension MPS. Every dimension is normalised to 0..1."""

    CRITICALITY = {"Critical": 1.0, "High": 0.75, "Medium": 0.5, "Low": 0.25}
    COMPLEXITY = {"Low": 1.0, "Medium": 0.6, "High": 0.25}

    def __init__(self, weights: Optional[MPSWeights] = None) -> None:
        self.w = weights or MPSWeights()
        self.w.validate()

    def score_workload(
        self,
        workload: Dict[str, Any],
        strategy: Optional[str] = None,
        cost: Optional[Dict[str, Any]] = None,
        max_saving: float = 1.0,
    ) -> MPSBreakdown:
        wid = workload["workload_id"]

        # 1. Business value — criticality, with production weighted up.
        bv = self.CRITICALITY.get(workload.get("business_criticality", "Medium"), 0.5)
        if workload.get("environment") == "Production":
            bv = min(1.0, bv + 0.15)

        # 2. Risk reduction — moving an unsupported OS or database off
        #    end-of-support is the single largest risk retired per workload.
        rr = 0.2
        if workload.get("os_eos_status") == "End of Support":
            rr += 0.4
        elif workload.get("os_eos_status") == "Near EOS":
            rr += 0.2
        if workload.get("db_eos_status") == "End of Support":
            rr += 0.4
        elif workload.get("db_eos_status") == "Near EOS":
            rr += 0.15
        rr = min(1.0, rr)

        # 3. Technical readiness — how mechanical the move is.
        tr = {
            "Retire": 1.0, "Rehost": 0.85, "Relocate": 0.85, "Repurchase": 0.6,
            "Replatform": 0.45, "Refactor": 0.2, "Retain": 0.1,
        }.get(strategy or "Rehost", 0.5)

        # 4. Cost benefit — saving relative to the largest in the estate.
        cb = 0.0
        if cost and max_saving > 0:
            cb = max(0.0, min(1.0, float(cost.get("savings_3yr_usd", 0)) / max_saving))

        # 5. Inverse effort — low complexity scores high.
        ei = self.COMPLEXITY.get(workload.get("complexity", "Medium"), 0.6)

        score = (self.w.business_value * bv + self.w.risk_reduction * rr
                 + self.w.technical_readiness * tr + self.w.cost_benefit * cb
                 + self.w.effort_inverse * ei)

        drivers = sorted(
            [("business value", self.w.business_value * bv),
             ("risk reduction", self.w.risk_reduction * rr),
             ("technical readiness", self.w.technical_readiness * tr),
             ("cost benefit", self.w.cost_benefit * cb),
             ("low effort", self.w.effort_inverse * ei)],
            key=lambda kv: -kv[1],
        )
        rationale = f"Driven chiefly by {drivers[0][0]} and {drivers[1][0]}."

        return MPSBreakdown(wid, bv, rr, tr, cb, ei, score, rationale)

    def score_estate(
        self,
        workloads: List[Dict[str, Any]],
        strategies: Dict[str, str],
        costs: Dict[str, Dict[str, Any]],
    ) -> Dict[str, MPSBreakdown]:
        savings = [float(c.get("savings_3yr_usd", 0)) for c in costs.values()]
        max_saving = max(savings) if savings else 1.0
        return {
            w["workload_id"]: self.score_workload(
                w, strategies.get(w["workload_id"]),
                costs.get(w["workload_id"]), max_saving,
            )
            for w in workloads
        }


# ── Migration factory ──────────────────────────────────────────────────


class MigrationFactory:
    """Effort estimation and runbook content per wave."""

    # Person-days per workload, by strategy. Calibrated against GSaralCloud
    # delivery actuals rather than vendor marketing figures.
    EFFORT_DAYS = {
        "Retire": 0.5, "Retain": 0.25, "Relocate": 1.5, "Rehost": 2.0,
        "Repurchase": 4.0, "Replatform": 6.0, "Refactor": 15.0,
    }
    COMPLEXITY_MULT = {"Low": 0.8, "Medium": 1.0, "High": 1.6}

    def estimate_effort(self, workloads: List[Dict[str, Any]],
                        strategies: Dict[str, str]) -> Dict[str, Any]:
        total = 0.0
        by_strategy: Dict[str, float] = {}
        for w in workloads:
            s = strategies.get(w["workload_id"], "Rehost")
            d = self.EFFORT_DAYS.get(s, 2.0) * self.COMPLEXITY_MULT.get(
                w.get("complexity", "Medium"), 1.0)
            total += d
            by_strategy[s] = by_strategy.get(s, 0.0) + d
        return {
            "total_person_days": round(total, 1),
            "by_strategy": {k: round(v, 1) for k, v in by_strategy.items()},
            "basis": (
                "Person-days per workload by 7R strategy, multiplied by a complexity "
                "factor. Excludes programme management, testing cycles, and business "
                "validation, which typically add 35-50%."
            ),
        }

    def runbook(self, wave_name: str, theme: str, tools: List[str],
                workload_count: int) -> Dict[str, str]:
        return {
            "deployment_plan": (
                f"Provision target infrastructure for {theme.lower()}. "
                f"Configure {', '.join(tools[:3]) if tools else 'migration tooling'}, "
                f"begin replication for {workload_count} workloads, and validate "
                "connectivity and data consistency before any cutover window opens."
            ),
            "cutover_plan": (
                "Scheduled maintenance window. Freeze source changes, complete final "
                "delta sync, repoint DNS, then run functional and performance validation "
                "against the agreed success criteria before releasing the window."
            ),
            "rollback_plan": (
                "Source environment retained with continuous replication for 14-30 days "
                "after cutover. Rollback is a DNS revert to source, executable inside the "
                "same maintenance window. Rollback is rehearsed before the first "
                "production wave."
            ),
            "success_criteria": (
                "All functional tests passed, performance at or above the pre-migration "
                "baseline, no P1 or P2 defects open, monitoring and backup confirmed "
                "active, and written application owner sign-off."
            ),
        }
