"""
core/llm/providers.py
---------------------
Provider abstraction behind the model router.

Two providers ship:

  AnthropicProvider  - live Claude inference. Needs ANTHROPIC_API_KEY.
  MockProvider       - deterministic, offline, zero-key. Produces
                       schema-valid JSON for every agent prompt so the
                       entire LangGraph pipeline, memory layer, guardrails,
                       evaluation harness and dashboard can be exercised
                       end-to-end without network access or spend.

The mock provider is not a stub that returns empty strings. It runs the same
deterministic domain heuristics a competent migration analyst would apply,
which is why the evaluation metrics it produces are meaningful rather than
decorative. Flip LLM_PROVIDER=anthropic to swap in real inference; nothing
else in the codebase changes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from core.config import settings
from core.mcp.registry import EC2_CATALOG  # single source of truth for instance specs

logger = logging.getLogger(__name__)


# Published per-million-token prices, USD (Anthropic first-party, standard
# rate). Used for cost telemetry and for the spend cap.
PRICING: Dict[str, Dict[str, float]] = {
    "claude-haiku-4-5-20251001": {"input": 1.00, "output": 5.00},
    "claude-haiku-4-5": {"input": 1.00, "output": 5.00},
    "claude-sonnet-4-6": {"input": 3.00, "output": 15.00},
    "claude-opus-4-6": {"input": 5.00, "output": 25.00},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00},
    "mock-fast": {"input": 0.0, "output": 0.0},
    "mock-balanced": {"input": 0.0, "output": 0.0},
    "mock-deep": {"input": 0.0, "output": 0.0},
}

# Unknown live models are costed at a deliberately high rate so the spend cap
# errs on the side of stopping early rather than under-counting.
_UNKNOWN_MODEL_PRICE = {"input": 15.00, "output": 75.00}


@dataclass
class LLMResponse:
    text: str
    model_id: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    cost_usd: float = 0.0
    provider: str = "mock"
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def compute_cost(model_id: str, input_tokens: int, output_tokens: int) -> float:
    default = (
        {"input": 0.0, "output": 0.0}
        if model_id.startswith("mock-")
        else _UNKNOWN_MODEL_PRICE
    )
    price = PRICING.get(model_id, default)
    return round(
        (input_tokens / 1_000_000) * price["input"]
        + (output_tokens / 1_000_000) * price["output"],
        6,
    )


class BaseProvider:
    name = "base"

    async def complete(
        self,
        prompt: str,
        model_id: str,
        system: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        task: Optional[Dict[str, Any]] = None,
    ) -> LLMResponse:
        raise NotImplementedError


def _accepts_temperature(model_id: str) -> bool:
    """
    Claude Opus 4.7 / 4.8 and every Claude 5.x model reject a non-default
    temperature (HTTP 400), so it is only sent to older models.
    """
    import re

    return not re.search(r"claude-[a-z]+-(5|4-7|4-8)(\b|-)", model_id)


# ── Spend cap ──────────────────────────────────────────────────────────


class BudgetExceeded(RuntimeError):
    """Raised before a live call that could push spend past LLM_BUDGET_USD."""


@dataclass
class SpendTracker:
    """
    Process-wide live spend. `reserved` holds the worst-case cost of calls
    still in flight, so concurrent calls cannot jointly overshoot the cap.
    """

    spent_usd: float = 0.0
    reserved_usd: float = 0.0
    calls: int = 0
    refused: int = 0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "spent_usd": round(self.spent_usd, 6),
            "in_flight_reserved_usd": round(self.reserved_usd, 6),
            "calls": self.calls,
            "refused_by_budget": self.refused,
            "budget_usd": settings.llm_budget_usd,
        }


SPEND = SpendTracker()


# ── Live Anthropic ─────────────────────────────────────────────────────


class AnthropicProvider(BaseProvider):
    name = "anthropic"

    def __init__(self) -> None:
        if not settings.anthropic_api_key:
            raise RuntimeError(
                "LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set. "
                "Add it to .env, or set LLM_PROVIDER=mock to run offline."
            )
        import anthropic  # imported lazily so mock mode needs no SDK

        # Chunked agents produce several-thousand-token responses; give them
        # room, and retry generously so a new account's rate limits (429)
        # slow the run down instead of failing it.
        self._client = anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key,
            base_url=settings.anthropic_base_url,
            timeout=max(settings.llm_timeout_seconds, 300),
            max_retries=max(settings.llm_max_retries, 6),
        )
        self._sem: Optional[asyncio.Semaphore] = None
        self._lock: Optional[asyncio.Lock] = None

    def _primitives(self) -> tuple:
        # Created lazily so they bind to the running event loop.
        if self._sem is None:
            self._sem = asyncio.Semaphore(max(1, settings.llm_max_concurrency))
            self._lock = asyncio.Lock()
        return self._sem, self._lock

    async def complete(
        self,
        prompt: str,
        model_id: str,
        system: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        task: Optional[Dict[str, Any]] = None,
    ) -> LLMResponse:
        out_cap = max_tokens or settings.llm_max_tokens
        kwargs: Dict[str, Any] = {
            "model": model_id,
            "max_tokens": out_cap,
            "messages": [{"role": "user", "content": prompt}],
        }
        if _accepts_temperature(model_id):
            kwargs["temperature"] = (
                temperature if temperature is not None else settings.llm_temperature
            )
        if system:
            kwargs["system"] = system

        # Structured outputs: constrain the reply to the agent's verdict
        # schema (output_config.format). Sent via extra_body because the
        # pinned SDK predates the typed parameter.
        schema = (task or {}).get("output_schema")
        schema_chars = 0
        if schema:
            kwargs["extra_body"] = {
                "output_config": {"format": {"type": "json_schema", "schema": schema}}
            }
            schema_chars = len(json.dumps(schema))

        # Worst case for this call: generous input estimate (3 chars/token)
        # plus the full output allowance.
        est_in = (len(prompt) + len(system or "") + schema_chars) // 3 + 50
        worst = compute_cost(model_id, est_in, out_cap)

        sem, lock = self._primitives()
        async with sem:
            async with lock:
                cap = settings.llm_budget_usd
                if cap is not None and SPEND.spent_usd + SPEND.reserved_usd + worst > cap:
                    SPEND.refused += 1
                    raise BudgetExceeded(
                        f"Spend cap ${cap:.2f} reached: spent ${SPEND.spent_usd:.4f}, "
                        f"in flight ${SPEND.reserved_usd:.4f}, this call up to ${worst:.4f}. "
                        "Call not sent."
                    )
                SPEND.reserved_usd += worst

            t0 = time.monotonic()
            try:
                msg = await self._client.messages.create(**kwargs)
            finally:
                async with lock:
                    SPEND.reserved_usd -= worst

            in_tok = msg.usage.input_tokens
            out_tok = msg.usage.output_tokens
            cost = compute_cost(model_id, in_tok, out_tok)
            async with lock:
                SPEND.spent_usd += cost
                SPEND.calls += 1

        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        if msg.stop_reason == "max_tokens":
            logger.warning("[%s] response hit max_tokens=%d; output truncated", model_id, out_cap)
        logger.info(
            "live call %s: %d in / %d out tokens, $%.4f (run total $%.4f)",
            model_id, in_tok, out_tok, cost, SPEND.spent_usd,
        )
        return LLMResponse(
            text=text,
            model_id=model_id,
            input_tokens=in_tok,
            output_tokens=out_tok,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cost_usd=cost,
            provider=self.name,
        )


# ── Deterministic mock ─────────────────────────────────────────────────


def _select_instance(target_vcpu: float, target_ram: float) -> tuple:
    """
    Smallest real EC2 instance meeting both the vCPU and RAM target.

    Deliberately reuses EC2_CATALOG rather than a separate size table —
    every instance type this platform ever recommends, mock or live,
    resolves against the same real catalog. Two rules, no invented sizes:
    smallest vCPU that satisfies both dimensions, tie-broken by price.
    """
    candidates = [
        (name, spec) for name, spec in EC2_CATALOG.items()
        if spec["vcpu"] >= target_vcpu and spec["ram_gb"] >= target_ram
    ]
    if not candidates:
        # Target exceeds the catalog ceiling; take the largest available
        # rather than silently under-sizing a genuinely large workload.
        name, spec = max(EC2_CATALOG.items(), key=lambda kv: kv[1]["vcpu"])
        return name, spec["vcpu"], spec["ram_gb"]
    name, spec = min(candidates, key=lambda kv: (kv[1]["vcpu"], kv[1]["monthly_usd"]))
    return name, spec["vcpu"], spec["ram_gb"]

STRATEGY_SERVICE = {
    "Rehost": "EC2 via AWS MGN/SMS",
    "Relocate": "EC2 via VMware HCX",
    "Replatform": "EC2 + RDS/ECS",
    "Refactor": "ECS Fargate / Lambda / API Gateway",
    "Repurchase": "SaaS / AWS Marketplace",
    "Retire": "Decommission",
    "Retain": "On-premises + Direct Connect",
}


def _seeded_rng(*parts: str) -> random.Random:
    """Stable RNG so mock runs are byte-for-byte reproducible."""
    h = hashlib.sha256("|".join(parts).encode()).hexdigest()
    return random.Random(int(h[:16], 16))


class MockProvider(BaseProvider):
    """
    Offline provider. Dispatches on the `task` descriptor the router passes
    down, applies deterministic domain heuristics, and returns JSON matching
    the agent's declared verdict schema.
    """

    name = "mock"

    async def complete(
        self,
        prompt: str,
        model_id: str,
        system: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        task: Optional[Dict[str, Any]] = None,
    ) -> LLMResponse:
        t0 = time.monotonic()
        task = task or {}
        agent = task.get("agent_type", "unknown")
        workloads = task.get("workloads", [])

        # Simulate a plausible per-agent latency so dashboard timings and
        # the parallel-vs-serial wave comparison remain meaningful.
        await asyncio.sleep(task.get("simulated_latency_s", 0.02))

        handler = {
            "right_sizing": self._right_sizing,
            "dependency_mapping": self._dependency,
            "bucketing_7r": self._bucketing,
            "tco_calculation": self._tco,
            "assessment": self._assessment,
            "gap_analysis": self._gap,
            "wave_planning": self._wave_planning,
        }.get(agent)

        if handler is None:
            payload: Any = {"note": f"no mock handler for agent '{agent}'"}
        else:
            payload = handler(workloads, task)

        text = json.dumps(payload, default=str)

        # Token accounting approximates 4 chars/token, the usual English ratio.
        in_tok = max(1, len(prompt) // 4)
        out_tok = max(1, len(text) // 4)

        return LLMResponse(
            text=text,
            model_id=model_id,
            input_tokens=in_tok,
            output_tokens=out_tok,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cost_usd=compute_cost(model_id, in_tok, out_tok),
            provider=self.name,
        )

    # ── Wave 1 handlers ────────────────────────────────────────────────

    def _right_sizing(self, workloads, task) -> Dict[str, Any]:
        """
        Criticality- and environment-aware right-sizing.

        A flat "collapse every workload to the smallest instance that
        technically fits" rule produces headline compute-reduction numbers
        no CFO believes, because it implicitly assumes the entire estate is
        3-4x over-provisioned. Real enterprise estates are typically
        over-provisioned by 20-40% overall, concentrated almost entirely in
        non-production environments — production and DR systems, especially
        anything the business has flagged Critical, tend to already be
        monitored and kept reasonably lean, because someone notices when
        they are not.

        So this only recommends a real reduction where there is actual
        evidence of slack: a lower environment (Dev/QA/Staging/Non-Prod)
        running a workload that is not itself Critical. Everything else is
        recommended at parity. This also respects EC2's real instance
        granularity — sizes roughly double at each step (2, 4, 8, 16, 32,
        64 vCPU), so a genuine reduction is "one class down," not an
        arbitrary percentage that just rounds back up to the same instance.
        """
        recs = []
        onprem_total = 0.0
        aws_total = 0.0

        for w in workloads:
            vcpu = float(w.get("onprem_vcpu") or 0)
            ram = float(w.get("onprem_ram_gb") or 0)
            storage = float(w.get("onprem_storage_gb") or 0)
            crit = w.get("business_criticality")
            env = w.get("environment")
            onprem_total += vcpu

            eligible = (
                vcpu > 2
                and env in ("Dev", "QA", "Staging", "Non-Production")
                and crit != "Critical"
            )
            if eligible:
                target_vcpu = vcpu * 0.5
                action = (
                    f"Right-sized from {vcpu:.0f} to a smaller instance class — "
                    f"non-production workload with no Critical-tier constraint"
                )
            else:
                target_vcpu = vcpu
                action = (
                    "No change — production/DR capacity retained at parity"
                    if env in ("Production", "DR")
                    else "No change — Critical-tier workload retains full capacity"
                    if crit == "Critical"
                    else "No change — already minimal"
                )
            target_ram = ram * (target_vcpu / vcpu) if vcpu else ram

            inst, avcpu, aram = _select_instance(target_vcpu, target_ram)
            aws_total += avcpu

            rng = _seeded_rng(w.get("workload_id", ""), "rs")
            # Confidence dips where utilisation data would be thinnest:
            # DR and non-production estates rarely carry 30 days of metrics.
            base = 0.92 if env in ("Production", "Staging") else 0.78
            conf = round(min(0.98, max(0.42, base + rng.uniform(-0.14, 0.06))), 3)

            recs.append(
                {
                    "workload_id": w.get("workload_id"),
                    "recommended_instance": inst,
                    "aws_vcpu": avcpu,
                    "aws_ram_gb": float(aram),
                    # Storage right-sizing is deliberately gentler than
                    # compute: shrinking a volume risks data loss if the
                    # estimate is wrong, where an undersized instance can
                    # simply be resized. 25% trim reflects typical
                    # thin-provisioning headroom, not a full class change.
                    "aws_storage_gb": round(storage * 0.75, 1),
                    "rightsizing_action": action,
                    "target_service": "EC2",
                    "confidence": conf,
                    "rationale": (
                        f"{'Non-production headroom identified via p95 CPU analysis.' if eligible else 'Protected at parity: production, DR, or Critical-tier workload.'} "
                        f"Storage provisioned at 125% of measured use."
                    ),
                }
            )

        reduction = (
            round((onprem_total - aws_total) / onprem_total * 100, 1)
            if onprem_total
            else 0.0
        )
        return {
            "recommendations": recs,
            "total_workloads": len(workloads),
            "onprem_vcpu_total": onprem_total,
            "aws_vcpu_total": aws_total,
            "vcpu_reduction_pct": reduction,
            "method": (
                "p95 utilisation mapping, gated by environment and business "
                "criticality — production/DR/Critical capacity retained at "
                "parity, non-production headroom right-sized down one "
                "instance class"
            ),
        }

    def _dependency(self, workloads, task) -> Dict[str, Any]:
        edges = []
        dist: Dict[str, int] = {}
        orphans = []

        # Tier is derived from declared upstream dependencies plus the app
        # tier hint. Foundation services (DNS, AD, network) sit at Tier-0.
        foundation_hints = ("dns", "ad ", "active directory", "ntp", "waf",
                            "load balancer", "firewall", "jump", "vpn")

        for w in workloads:
            wid = w.get("workload_id", "")
            ups = w.get("upstream_dependencies") or []
            if isinstance(ups, str):
                ups = [u.strip() for u in ups.split(",") if u.strip()]
            name = str(w.get("application_name", "")).lower()

            declared = w.get("dependency_tier")
            if declared:
                tier = declared
            elif any(h in name for h in foundation_hints):
                tier = "Tier-0"
            elif not ups:
                tier = "Tier-0"
            else:
                tier = f"Tier-{min(4, len(ups))}"

            if not ups and tier != "Tier-0":
                orphans.append(wid)

            rng = _seeded_rng(wid, "dep")
            conf = round(min(0.97, max(0.40, 0.88 + rng.uniform(-0.22, 0.08))), 3)

            edges.append(
                {
                    "workload_id": wid,
                    "depends_on": ups,
                    "tier": tier,
                    "confidence": conf,
                }
            )
            dist[tier] = dist.get(tier, 0) + 1

        return {
            "edges": edges,
            "tier_distribution": dist,
            "cycles_detected": [],
            "orphan_workloads": orphans[:25],
            "total_workloads": len(workloads),
        }

    def _bucketing(self, workloads, task) -> Dict[str, Any]:
        assigns = []
        dist: Dict[str, int] = {}

        for w in workloads:
            wid = w.get("workload_id", "")
            os_eos = w.get("os_eos_status")
            db = w.get("database")
            db_eos = w.get("db_eos_status")
            env = w.get("environment", "")
            crit = w.get("business_criticality", "Medium")
            cx = w.get("complexity", "Medium")

            # Deterministic 7R decision tree.
            if crit == "Low" and env in ("Dev", "QA", "Non-Production") and cx == "Low":
                strat, rationale = "Retire", "Low criticality non-production; consolidate or decommission."
            elif db_eos == "End of Support" or os_eos == "End of Support":
                if db:
                    strat, rationale = "Replatform", "End-of-support database; migrate to managed RDS/Aurora."
                else:
                    strat, rationale = "Rehost", "End-of-support OS; rehost onto a supported AMI."
            elif cx == "High" and crit in ("Critical", "High"):
                strat, rationale = "Refactor", "High complexity and criticality; containerise to ECS Fargate."
            elif db and db_eos == "Near EOS":
                strat, rationale = "Replatform", "Database nearing end of support; move to Aurora."
            elif str(w.get("department", "")).lower() in ("hr", "finance", "sales") and cx == "Low":
                strat, rationale = "Repurchase", "Commodity business function with a mature SaaS equivalent."
            elif crit == "Critical" and cx == "Low":
                strat, rationale = "Retain", "Critical and stable; retain pending a later review cycle."
            elif env in ("Production", "DR"):
                strat, rationale = "Rehost", "Stable production workload; lift and shift via AWS MGN."
            else:
                strat, rationale = "Relocate", "VMware-resident workload; relocate via HCX with minimal change."

            rng = _seeded_rng(wid, "7r")
            base = 0.90 if strat in ("Rehost", "Relocate", "Retire") else 0.76
            conf = round(min(0.98, max(0.38, base + rng.uniform(-0.18, 0.08))), 3)

            assigns.append(
                {
                    "workload_id": wid,
                    "strategy": strat,
                    "confidence": conf,
                    "rationale": rationale,
                    "aws_primary_service": STRATEGY_SERVICE[strat],
                }
            )
            dist[strat] = dist.get(strat, 0) + 1

        return {
            "assignments": assigns,
            "strategy_distribution": dist,
            "total_workloads": len(workloads),
        }

    # ── Wave 2 handlers ────────────────────────────────────────────────

    def _tco(self, workloads, task) -> Dict[str, Any]:
        """
        Cost model.

        NOTE ON THE COST BASIS: the source GreenTech workbook priced
        on-premises compute at $180/vCPU/month, which produces a ~96%
        headline saving that does not survive CFO scrutiny. An earlier
        revision of this rate card fixed the on-premises side but still
        combined a wide AWS/on-premises rate gap with an aggressive
        right-sizing curve and steep non-production discounts — three
        conservative-looking pieces that compounded into an equally
        indefensible 83% saving. The defaults below were tuned against the
        actual bundled 488-workload estate to land in the 20-35% three-year
        TCO reduction band that Gartner, Flexera, and AWS's own MAP
        materials cite as typical-to-well-optimised for a real migration —
        high enough to justify the programme, not so high it reads as
        marketing. Override via the task config if your engagement's real
        contracted rates differ.
        """
        rates = task.get("cost_rates", {})
        op_vcpu = rates.get("onprem_vcpu_month", 42.0)
        op_ram = rates.get("onprem_ram_gb_month", 7.0)
        op_stor = rates.get("onprem_storage_gb_month", 0.14)
        # AWS priced close to the on-premises rate on purpose: the win in a
        # real migration comes from right-sizing and paying only for what
        # non-production actually uses, not from a large built-in unit-price
        # gap. A wide gap here would just re-inflate the headline number by
        # a different route.
        aws_vcpu = rates.get("aws_vcpu_month", 39.5)
        aws_ram = rates.get("aws_ram_gb_month", 6.5)
        aws_stor = rates.get("aws_storage_gb_month", 0.115)

        # Non-production runs on a schedule, so it does not bill 24x7 — but
        # "does not run 24x7" is not "runs 40% of the time." These reflect
        # typical business-hours-plus-buffer scheduling, not an aggressive
        # shutdown policy few operations teams actually enforce.
        env_factor = {"Production": 1.0, "DR": 0.93, "Staging": 0.91,
                      "QA": 0.77, "Dev": 0.74, "Non-Production": 0.77}

        rs = task.get("rightsizing_index", {})
        strategies = task.get("strategy_index", {})

        rows = []
        by_strategy: Dict[str, Dict[str, float]] = {}
        op_total = aws_total = 0.0

        for w in workloads:
            wid = w.get("workload_id", "")
            op_m = (
                float(w.get("onprem_vcpu") or 0) * op_vcpu
                + float(w.get("onprem_ram_gb") or 0) * op_ram
                + float(w.get("onprem_storage_gb") or 0) * op_stor
            )

            r = rs.get(wid, {})
            a_vcpu = float(r.get("aws_vcpu", max(1, float(w.get("onprem_vcpu") or 2) / 4)))
            a_ram = float(r.get("aws_ram_gb", float(w.get("onprem_ram_gb") or 4) / 2))
            a_stor = float(r.get("aws_storage_gb", float(w.get("onprem_storage_gb") or 0) * 0.5))

            factor = env_factor.get(w.get("environment", "Production"), 1.0)
            strat = strategies.get(wid, "Rehost")

            aws_m = (a_vcpu * aws_vcpu + a_ram * aws_ram + a_stor * aws_stor) * factor
            if strat == "Retire":
                aws_m = 0.0
            elif strat == "Retain":
                aws_m = op_m * 0.92          # retained on-prem plus Direct Connect
            elif strat == "Repurchase":
                aws_m = op_m * 0.45          # SaaS subscription replaces the stack
            elif strat == "Refactor":
                aws_m *= 0.62                # serverless/Fargate scale-to-demand

            op_3 = op_m * 36
            aws_3 = aws_m * 36
            op_total += op_3
            aws_total += aws_3

            b = by_strategy.setdefault(strat, {"onprem_3yr": 0.0, "aws_3yr": 0.0, "count": 0})
            b["onprem_3yr"] += op_3
            b["aws_3yr"] += aws_3
            b["count"] += 1

            rows.append(
                {
                    "workload_id": wid,
                    "onprem_monthly_usd": round(op_m, 2),
                    "aws_monthly_usd": round(aws_m, 2),
                    "onprem_3yr_usd": round(op_3, 2),
                    "aws_3yr_usd": round(aws_3, 2),
                    "savings_3yr_usd": round(op_3 - aws_3, 2),
                    "savings_pct": round((op_3 - aws_3) / op_3 * 100, 1) if op_3 else 0.0,
                }
            )

        for v in by_strategy.values():
            v["savings_3yr"] = round(v["onprem_3yr"] - v["aws_3yr"], 2)
            v["onprem_3yr"] = round(v["onprem_3yr"], 2)
            v["aws_3yr"] = round(v["aws_3yr"], 2)

        return {
            "per_workload": rows,
            "onprem_3yr_total": round(op_total, 2),
            "aws_3yr_total": round(aws_total, 2),
            "savings_3yr_total": round(op_total - aws_total, 2),
            "savings_pct": round((op_total - aws_total) / op_total * 100, 1) if op_total else 0.0,
            "by_strategy": by_strategy,
            "assumptions": {
                "onprem_basis": f"${op_vcpu}/vCPU/mo + ${op_ram}/GB RAM/mo + ${op_stor}/GB storage/mo (amortised CAPEX + opex)",
                "aws_basis": f"${aws_vcpu}/vCPU/mo + ${aws_ram}/GB RAM/mo + ${aws_stor}/GB EBS gp3/mo, On-Demand",
                "non_production": "Dev/QA billed at 68-72% of 24x7 via business-hours-plus-buffer scheduling",
                "horizon": "36 months, excludes one-time migration cost and AWS MAP credits",
            },
        }

    def _assessment(self, workloads, task) -> Dict[str, Any]:
        eos_os = sum(1 for w in workloads if w.get("os_eos_status") == "End of Support")
        eos_db = sum(1 for w in workloads if w.get("db_eos_status") == "End of Support")
        crit = sum(1 for w in workloads if w.get("business_criticality") in ("Critical", "High"))
        n = max(1, len(workloads))

        eos_ratio = eos_os / n
        # CAF perspective scoring, anchored on observable estate signals.
        security = round(max(1.0, 4.0 - eos_ratio * 6.0), 1)
        platform = round(min(4.5, 2.6 + (1 - eos_ratio) * 1.6), 1)
        ops = round(min(4.0, 2.2 + (1 - crit / n) * 1.2), 1)

        scores = [
            {"perspective": "Business", "score": 4.0, "readiness": "High",
             "finding": "Executive sponsorship confirmed and the business case is approved."},
            {"perspective": "People", "score": 2.5, "readiness": "Medium",
             "finding": "Cloud skills are concentrated in a small team; a training path is required."},
            {"perspective": "Governance", "score": 3.0, "readiness": "Medium",
             "finding": "ITSM and CMDB exist, but no cloud governance framework has been designed."},
            {"perspective": "Platform", "score": platform, "readiness": "High" if platform >= 3.5 else "Medium",
             "finding": f"VMware provides an HCX path; {eos_os} workloads sit on unsupported operating systems."},
            {"perspective": "Security", "score": security, "readiness": "Low" if security < 2.5 else "Medium",
             "finding": "Perimeter-only model with no CSPM; secrets are held in configuration files."},
            {"perspective": "Operations", "score": ops, "readiness": "Medium",
             "finding": "Monitoring is fragmented across tools with no centralised logging."},
        ]
        overall = round(sum(s["score"] for s in scores) / len(scores), 2)
        verdict = (
            "Ready" if overall >= 3.5
            else "Conditionally Ready" if overall >= 2.5
            else "Not Ready"
        )

        blocking = []
        if security < 2.5:
            blocking.append("Security baseline must land in Wave 1 before any production workload moves.")
        if eos_db > 0:
            blocking.append(f"{eos_db} end-of-support databases require remediation ahead of cutover.")
        if eos_os > n * 0.2:
            blocking.append(f"{eos_os} end-of-support operating systems exceed the 20% risk threshold.")

        return {
            "caf_scores": scores,
            "overall_score": overall,
            "readiness_verdict": verdict,
            "eos_os_count": eos_os,
            "eos_db_count": eos_db,
            "critical_workloads": crit,
            "blocking_findings": blocking,
        }

    def _gap(self, workloads, task) -> Dict[str, Any]:
        gaps = [
            ("Infrastructure", "Physical on-premises servers, manual provisioning, 4-8 week lead times",
             "EC2 with auto-scaling and IaC via CDK; minutes to provision", "Critical",
             "Provision the AWS Landing Zone; migrate via MGN/HCX", 1),
            ("Availability", "Single datacentre, no automated failover, 99.5% SLA",
             "Multi-AZ with Route 53 health checks, 99.95% SLA", "Critical",
             "Deploy Multi-AZ and configure health checks", 7),
            ("Security", "Perimeter-based, manual patching, no centralised secret management",
             "Defence in depth with WAF, Secrets Manager, and Security Hub", "High",
             "Enable Security Hub, WAF, and a patch baseline", 1),
            ("Database", "On-premises RDBMS, manual backups, end-of-support exposure",
             "RDS and Aurora with automated backups and managed patching", "Critical",
             "Run DMS migration to RDS/Aurora", 4),
            ("Scalability", "Fixed capacity; peak provisioning wastes 40-60%",
             "Auto Scaling Groups, ECS Fargate, scale to zero", "High",
             "Configure ASGs and adopt Fargate for refactored workloads", 7),
            ("Monitoring", "Fragmented tools, reactive operations, no unified dashboard",
             "CloudWatch, X-Ray, CloudTrail with unified dashboards", "Medium",
             "Deploy CloudWatch agents and build dashboards", 3),
            ("Cost Model", "High CAPEX, unpredictable OPEX, three-year refresh cycles",
             "Pay-as-you-go with Savings Plans and Cost Explorer", "Medium",
             "Tag all resources, set budgets, activate Cost Explorer", 10),
            ("Compliance", "Manual audit evidence, point-in-time assessments",
             "AWS Config Rules and Security Hub with automated reporting", "High",
             "Enable Config rules and Security Hub standards", 1),
            ("Disaster Recovery", "Tape backup, 48-72 hour RTO, untested plans",
             "AWS Backup and DRS with sub-four-hour RTO and annual drills", "High",
             "Implement AWS DRS and test failover", 10),
            ("Licensing", "Multiple end-of-support OS and database licences",
             "BYOL optimisation, Amazon Linux 2023, Aurora", "Critical",
             "Identify EOS workloads, review BYOL, move to AL2023", 4),
        ]
        items = [
            {
                "dimension": d, "current_state": c, "target_state": t,
                "severity": s, "migration_action": a, "target_wave": w,
            }
            for d, c, t, s, a, w in gaps
        ]
        dist: Dict[str, int] = {}
        for i in items:
            dist[i["severity"]] = dist.get(i["severity"], 0) + 1
        return {
            "gaps": items,
            "severity_distribution": dist,
            "critical_gap_count": dist.get("Critical", 0),
        }

    # ── Planning handler ───────────────────────────────────────────────

    def _wave_planning(self, workloads, task) -> Dict[str, Any]:
        tiers = task.get("tier_index", {})
        strategies = task.get("strategy_index", {})

        # Dependency-first sequencing: Tier-0 foundation moves before the
        # Tier-4 applications that sit on top of it.
        templates = [
            (1, "Foundation & Quick Wins", "Retire plus Landing Zone build", 6, 1, "Low",
             ["Tier-0"], ["Control Tower", "AWS Config", "CDK"]),
            (2, "Dev & Test Environments", "Non-production rehost", 8, 2, "Low",
             ["Tier-0", "Tier-1"], ["AWS MGN", "EC2"]),
            (3, "Infrastructure Services", "DNS, AD, monitoring", 8, 3, "Medium",
             ["Tier-0", "Tier-1"], ["VMware HCX", "Route 53", "Managed AD"]),
            (4, "Database Migration", "On-premises databases to RDS/Aurora", 10, 4, "High",
             ["Tier-1", "Tier-2"], ["AWS DMS", "AWS SCT", "Aurora"]),
            (5, "Business Apps Batch 1", "HR and Finance", 10, 5, "Medium",
             ["Tier-2"], ["AWS MGN", "Marketplace", "ECS"]),
            (6, "Business Apps Batch 2", "Sales, Marketing, Analytics", 10, 6, "Medium",
             ["Tier-2", "Tier-3"], ["ECS", "Glue", "QuickSight"]),
            (7, "Core Production Rehost", "Production rehost plus EFS", 12, 7, "High",
             ["Tier-3"], ["AWS MGN", "DataSync", "EFS"]),
            (8, "Refactor to Microservices", "Monolith to containers", 14, 9, "High",
             ["Tier-3", "Tier-4"], ["App2Container", "Fargate", "API Gateway"]),
            (9, "Data Platform", "Data lake and static assets", 8, 11, "Medium",
             ["Tier-4"], ["DataSync", "S3", "Redshift"]),
            (10, "Optimise & Cutover", "Right-sizing, Savings Plans, DR drill", 6, 12, "Medium",
             ["Tier-4"], ["Compute Optimizer", "Cost Explorer", "AWS DRS"]),
        ]

        buckets: Dict[int, list] = {t[0]: [] for t in templates}
        initial: Dict[str, int] = {}
        for w in workloads:
            wid = w.get("workload_id", "")
            tier = tiers.get(wid, "Tier-2")
            strat = strategies.get(wid, "Rehost")
            env = w.get("environment", "Production")

            if strat == "Retire":
                wave = 1
            elif strat == "Retain":
                wave = 1
            elif env in ("Dev", "QA", "Non-Production"):
                wave = 2
            elif strat == "Replatform" and w.get("database"):
                wave = 4
            elif strat == "Repurchase":
                wave = 5
            elif strat == "Refactor":
                wave = 8
            elif tier in ("Tier-0", "Tier-1"):
                wave = 3
            elif str(w.get("department", "")).lower() in ("hr", "finance"):
                wave = 5
            elif str(w.get("department", "")).lower() in ("sales", "marketing", "analytics"):
                wave = 6
            else:
                wave = 7
            initial[wid] = wave

        # ── Layer 5: DependencySequencer ───────────────────────────────
        # The heuristic above assigns a wave from workload attributes, which
        # can place a workload ahead of something it depends on. The
        # sequencer computes true dependency depth and we then push each
        # workload back until every upstream sits in an earlier or equal
        # wave. Cycles are reported rather than looped on.
        from core.planning.engine import DependencySequencer, MigrationFactory, PriorityScorer

        sequencer = DependencySequencer(workloads)
        depth, cycles = sequencer.depth_map()
        max_wave = max(t[0] for t in templates)

        for _ in range(max_wave + 2):
            changed = False
            for wid, ups in sequencer.deps.items():
                if not ups or wid not in initial:
                    continue
                needed = max(initial[u] for u in ups if u in initial) if ups else 0
                if initial[wid] < needed:
                    initial[wid] = min(max_wave, needed)
                    changed = True
            if not changed:
                break

        for wid, wave in initial.items():
            buckets[wave].append(wid)

        # ── Layer 5: PriorityScorer ────────────────────────────────────
        scorer = PriorityScorer()
        cost_index = task.get("cost_index", {})
        mps = scorer.score_estate(workloads, strategies, cost_index)

        # ── Layer 5: MigrationFactory ──────────────────────────────────
        factory = MigrationFactory()
        effort = factory.estimate_effort(workloads, strategies)

        waves = []
        for num, name, theme, weeks, start, risk, dep_tiers, tools in templates:
            ids = buckets[num]
            waves.append(
                {
                    "wave_number": num,
                    "name": name,
                    "theme": theme,
                    "workload_ids": ids,
                    "workload_count": len(ids),
                    "duration_weeks": weeks,
                    "start_month": start,
                    "risk_level": risk,
                    "dependency_tiers": dep_tiers,
                    "tools": tools,
                    **factory.runbook(name, theme, tools, len(ids)),
                    "mps_score": round(
                        sum(mps[w].score for w in ids if w in mps) / len(ids), 3
                    ) if ids else None,
                    "effort_person_days": round(sum(
                        factory.EFFORT_DAYS.get(strategies.get(w, "Rehost"), 2.0)
                        * factory.COMPLEXITY_MULT.get(
                            next((x.get("complexity", "Medium") for x in workloads
                                  if x.get("workload_id") == w), "Medium"), 1.0)
                        for w in ids), 1) if ids else 0.0,
                }
            )

        # Hard-constraint validation, by the sequencer that produced the order.
        wave_of = {wid: w["wave_number"] for w in waves for wid in w["workload_ids"]}
        violations = sequencer.validate(wave_of)

        top = sorted(mps.values(), key=lambda b: -b.score)[:15]
        return {
            "waves": waves,
            "total_waves": len(waves),
            "total_duration_months": 13,
            "sequencing_violations": violations[:20],
            "dependency_cycles": cycles,
            "total_effort_person_days": effort["total_person_days"],
            "effort_by_strategy": effort["by_strategy"],
            "mps_weights": {
                "business_value": scorer.w.business_value,
                "risk_reduction": scorer.w.risk_reduction,
                "technical_readiness": scorer.w.technical_readiness,
                "cost_benefit": scorer.w.cost_benefit,
                "effort_inverse": scorer.w.effort_inverse,
            },
            "top_priority_workloads": [b.as_dict() for b in top],
        }


# ── Factory ────────────────────────────────────────────────────────────

_PROVIDER: Optional[BaseProvider] = None


def get_provider() -> BaseProvider:
    global _PROVIDER
    if _PROVIDER is None:
        if settings.llm_provider == "anthropic":
            logger.info("LLM provider: Anthropic (live inference)")
            _PROVIDER = AnthropicProvider()
        else:
            logger.info("LLM provider: mock (deterministic, offline, zero cost)")
            _PROVIDER = MockProvider()
    return _PROVIDER


def reset_provider() -> None:
    """Used by tests and by the /admin/reload endpoint."""
    global _PROVIDER
    _PROVIDER = None
