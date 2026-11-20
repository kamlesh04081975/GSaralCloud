"""
mra/schemas/base.py
-------------------
The A2A (agent-to-agent) contract layer.

Every spoke agent returns an AgentOutput envelope. The Coordinator validates
the envelope at the hub boundary before promoting results to the next wave.
Spokes never call each other directly — all traffic goes hub -> spoke -> hub.
This is what makes a single misbehaving agent degrade one field instead of
corrupting the whole assessment.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ── Enums ──────────────────────────────────────────────────────────────


class ConfidenceLevel(str, Enum):
    HIGH = "HIGH"      # >= 0.85
    MEDIUM = "MEDIUM"  # >= 0.65
    LOW = "LOW"        # <  0.65


class HITLReason(str, Enum):
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    CONFLICTING_AGENTS = "CONFLICTING_AGENTS"
    MISSING_DATA = "MISSING_DATA"
    COMPLIANCE_FLAG = "COMPLIANCE_FLAG"
    GUARDRAIL_BLOCK = "GUARDRAIL_BLOCK"
    MANUAL_OVERRIDE = "MANUAL_OVERRIDE"


class AgentStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    HITL_WAIT = "HITL_WAIT"


class ModelTier(str, Enum):
    FAST = "fast"
    BALANCED = "balanced"
    DEEP = "deep"


# ── A2A envelope ───────────────────────────────────────────────────────


class AgentOutput(BaseModel):
    """
    The single A2A contract. Every spoke returns exactly this shape.

    `payload` carries the domain-specific verdict (a typed Pydantic model
    per agent — see mra/schemas/verdicts.py). Everything else is the
    envelope the hub reasons about: confidence, HITL routing, cost, and
    guardrail outcomes.
    """

    agent_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    agent_type: str
    run_id: str
    client_id: str
    timestamp: datetime = Field(default_factory=_utcnow)
    status: AgentStatus = AgentStatus.COMPLETED

    confidence: float = Field(ge=0.0, le=1.0)
    confidence_level: ConfidenceLevel = ConfidenceLevel.MEDIUM
    hitl_required: bool = False
    hitl_reason: Optional[HITLReason] = None

    # Model routing + cost telemetry
    model_tier: ModelTier = ModelTier.BALANCED
    model_id: str = ""
    token_usage: Dict[str, int] = Field(default_factory=dict)
    cost_usd: float = 0.0
    latency_ms: int = 0

    # Guardrail telemetry
    guardrail_flags: List[str] = Field(default_factory=list)
    pii_entities_masked: int = 0

    errors: List[str] = Field(default_factory=list)
    payload: Any = None

    @field_validator("confidence_level", mode="before")
    @classmethod
    def _derive_level(cls, v, info):
        conf = info.data.get("confidence", 0.0)
        if conf >= 0.85:
            return ConfidenceLevel.HIGH
        if conf >= 0.65:
            return ConfidenceLevel.MEDIUM
        return ConfidenceLevel.LOW


class ValidationResult(BaseModel):
    """Ingestion completeness gate result."""

    valid: bool
    total_records: int
    complete_records: int
    completeness_pct: float
    missing_fields: Dict[str, int] = Field(default_factory=dict)
    critical_failures: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class WorkflowState(BaseModel):
    """
    The LangGraph StateGraph state object.

    This is the shared context the hub owns. Spokes receive it read-only and
    return an AgentOutput; only the Coordinator mutates state. That single
    writer rule is what keeps parallel Wave 1 execution safe.
    """

    run_id: str = Field(default_factory=lambda: f"run_{uuid.uuid4().hex[:8]}")
    client_id: str = "greentech_001"
    client_name: str = "GreenTech Infosystem Ltd"
    created_at: datetime = Field(default_factory=_utcnow)

    phase: str = "ingestion"
    workloads: List[Dict[str, Any]] = Field(default_factory=list)
    validation: Optional[ValidationResult] = None

    wave1_outputs: Dict[str, AgentOutput] = Field(default_factory=dict)
    wave2_outputs: Dict[str, AgentOutput] = Field(default_factory=dict)
    planning_outputs: Dict[str, AgentOutput] = Field(default_factory=dict)

    hitl_queue: List[Dict[str, Any]] = Field(default_factory=list)
    completed_agents: List[str] = Field(default_factory=list)
    failed_agents: List[str] = Field(default_factory=list)

    guardrail_events: List[Dict[str, Any]] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    def all_outputs(self) -> Dict[str, AgentOutput]:
        return {**self.wave1_outputs, **self.wave2_outputs, **self.planning_outputs}

    def total_cost_usd(self) -> float:
        return round(sum(o.cost_usd for o in self.all_outputs().values()), 6)

    def total_tokens(self) -> int:
        return sum(o.token_usage.get("total", 0) for o in self.all_outputs().values())
