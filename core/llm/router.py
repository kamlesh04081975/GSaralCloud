"""
core/llm/router.py
------------------
Model routing.

Not every agent needs the same model. Right-sizing is a deterministic
mapping exercise; gap analysis is a judgement task. Routing each agent to an
appropriate tier is the single largest cost lever in an agentic system, and
it is where most production deployments leave money on the table.

Policy:

  FAST      - high-volume, low-ambiguity, schema-bound extraction
  BALANCED  - domain reasoning with a well-specified rubric  (default)
  DEEP      - open-ended synthesis, conflicting evidence, exec-facing text

The router also escalates: if a BALANCED call returns low confidence or
fails schema validation, the agent may retry one tier up. That escalation is
recorded so the dashboard shows how often it fires and what it costs.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.config import settings
from core.llm.providers import LLMResponse, get_provider
from mra.schemas.base import ModelTier

logger = logging.getLogger(__name__)


# Default tier per agent. Overridable per run via the API.
AGENT_TIER_POLICY: Dict[str, ModelTier] = {
    "right_sizing": ModelTier.FAST,        # deterministic size-class mapping
    "dependency_mapping": ModelTier.BALANCED,
    "bucketing_7r": ModelTier.BALANCED,
    "tco_calculation": ModelTier.FAST,     # arithmetic over a fixed rate card
    "assessment": ModelTier.DEEP,          # CAF judgement, exec-facing
    "gap_analysis": ModelTier.DEEP,        # open-ended current vs target
    "wave_planning": ModelTier.BALANCED,
}

ESCALATION = {
    ModelTier.FAST: ModelTier.BALANCED,
    ModelTier.BALANCED: ModelTier.DEEP,
    ModelTier.DEEP: ModelTier.DEEP,
}


@dataclass
class RoutingDecision:
    agent_type: str
    tier: ModelTier
    model_id: str
    reason: str
    escalated_from: Optional[ModelTier] = None


@dataclass
class RouterTelemetry:
    calls: int = 0
    escalations: int = 0
    failures: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    by_tier: Dict[str, int] = field(default_factory=dict)
    by_model: Dict[str, int] = field(default_factory=dict)
    decisions: List[Dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "calls": self.calls,
            "escalations": self.escalations,
            "failures": self.failures,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "tokens_total": self.tokens_in + self.tokens_out,
            "cost_usd": round(self.cost_usd, 6),
            "by_tier": self.by_tier,
            "by_model": self.by_model,
            "decisions": self.decisions[-50:],
        }


class ModelRouter:
    """Resolves a tier to a concrete model and executes the call."""

    def __init__(self, tier_overrides: Optional[Dict[str, str]] = None) -> None:
        self.policy = dict(AGENT_TIER_POLICY)
        if tier_overrides:
            for agent, tier in tier_overrides.items():
                try:
                    self.policy[agent] = ModelTier(tier)
                except ValueError:
                    logger.warning("Ignoring unknown tier '%s' for agent '%s'", tier, agent)
        self.telemetry = RouterTelemetry()

    # ── Resolution ─────────────────────────────────────────────────────

    def resolve(self, agent_type: str, escalate: bool = False) -> RoutingDecision:
        tier = self.policy.get(agent_type, ModelTier.BALANCED)
        prior = None
        if escalate:
            prior, tier = tier, ESCALATION[tier]

        model_id = self.model_for_tier(tier)
        reason = {
            ModelTier.FAST: "schema-bound extraction over a fixed rubric",
            ModelTier.BALANCED: "domain reasoning against a specified rubric",
            ModelTier.DEEP: "open-ended synthesis for executive-facing output",
        }[tier]
        if escalate:
            reason = f"escalated after low confidence; {reason}"

        return RoutingDecision(agent_type, tier, model_id, reason, prior)

    def model_for_tier(self, tier: ModelTier) -> str:
        if settings.llm_provider == "mock":
            return f"mock-{tier.value}"
        return {
            ModelTier.FAST: settings.model_tier_fast,
            ModelTier.BALANCED: settings.model_tier_balanced,
            ModelTier.DEEP: settings.model_tier_deep,
        }[tier]

    # ── Execution ──────────────────────────────────────────────────────

    async def call(
        self,
        agent_type: str,
        prompt: str,
        system: Optional[str] = None,
        task: Optional[Dict[str, Any]] = None,
        escalate: bool = False,
        max_tokens: Optional[int] = None,
    ) -> tuple[LLMResponse, RoutingDecision]:
        decision = self.resolve(agent_type, escalate=escalate)
        provider = get_provider()

        try:
            resp = await provider.complete(
                prompt=prompt,
                model_id=decision.model_id,
                system=system,
                max_tokens=max_tokens,
                task=task,
            )
        except Exception:
            self.telemetry.failures += 1
            raise

        self.telemetry.calls += 1
        if escalate:
            self.telemetry.escalations += 1
        self.telemetry.tokens_in += resp.input_tokens
        self.telemetry.tokens_out += resp.output_tokens
        self.telemetry.cost_usd += resp.cost_usd
        self.telemetry.by_tier[decision.tier.value] = (
            self.telemetry.by_tier.get(decision.tier.value, 0) + 1
        )
        self.telemetry.by_model[decision.model_id] = (
            self.telemetry.by_model.get(decision.model_id, 0) + 1
        )
        self.telemetry.decisions.append(
            {
                "agent_type": agent_type,
                "tier": decision.tier.value,
                "model_id": decision.model_id,
                "reason": decision.reason,
                "escalated_from": decision.escalated_from.value if decision.escalated_from else None,
                "tokens": resp.total_tokens,
                "cost_usd": resp.cost_usd,
                "latency_ms": resp.latency_ms,
            }
        )
        return resp, decision
