"""
mra/schemas/verdicts.py
-----------------------
Domain payload schemas — one typed verdict per spoke agent.

These are the contracts the hub validates. If an agent returns something
that does not parse into its declared verdict model, the hub rejects it and
routes that agent to HITL rather than letting malformed data flow downstream.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# ── Domain enums ───────────────────────────────────────────────────────


class MigrationStrategy(str, Enum):
    REHOST = "Rehost"
    REPLATFORM = "Replatform"
    REPURCHASE = "Repurchase"
    REFACTOR = "Refactor"
    RETIRE = "Retire"
    RETAIN = "Retain"
    RELOCATE = "Relocate"


class DependencyTier(str, Enum):
    TIER_0 = "Tier-0"
    TIER_1 = "Tier-1"
    TIER_2 = "Tier-2"
    TIER_3 = "Tier-3"
    TIER_4 = "Tier-4"


class EOSStatus(str, Enum):
    ACTIVE = "Active"
    NEAR_EOS = "Near EOS"
    END_OF_SUPPORT = "End of Support"


class RiskLevel(str, Enum):
    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"
    CRITICAL = "Critical"


# ── Canonical workload ─────────────────────────────────────────────────


class Workload(BaseModel):
    """Normalised workload record. The single unit flowing through the graph."""

    workload_id: str
    application_name: str = ""
    department: str = ""
    environment: str = ""
    app_tier: str = ""

    onprem_vcpu: float = 0.0
    onprem_ram_gb: float = 0.0
    onprem_storage_gb: float = 0.0
    onprem_os: str = ""
    os_eos_status: Optional[EOSStatus] = None
    database: Optional[str] = None
    db_eos_status: Optional[EOSStatus] = None

    upstream_dependencies: List[str] = Field(default_factory=list)
    business_criticality: str = "Medium"
    complexity: str = "Medium"

    shared_data_gb: float = 0.0
    static_data_gb: float = 0.0

    # Ground-truth columns, present only when the uploaded sheet carries
    # them. Used exclusively by the evaluation harness, never by the agents.
    gt_strategy: Optional[str] = None
    gt_dependency_tier: Optional[str] = None
    gt_instance_type: Optional[str] = None
    gt_aws_monthly_cost: Optional[float] = None
    gt_wave: Optional[int] = None


# ── Wave 1 verdicts ────────────────────────────────────────────────────


class InstanceRecommendation(BaseModel):
    workload_id: str
    recommended_instance: str
    aws_vcpu: int
    aws_ram_gb: float
    aws_storage_gb: float
    rightsizing_action: str
    target_service: str
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = ""


class RightSizingVerdict(BaseModel):
    recommendations: List[InstanceRecommendation]
    total_workloads: int
    onprem_vcpu_total: float
    aws_vcpu_total: float
    vcpu_reduction_pct: float
    method: str = "p95 utilisation mapping + size-class heuristics"


class DependencyEdge(BaseModel):
    workload_id: str
    depends_on: List[str] = Field(default_factory=list)
    tier: DependencyTier
    confidence: float = Field(ge=0.0, le=1.0)


class DependencyVerdict(BaseModel):
    edges: List[DependencyEdge]
    tier_distribution: Dict[str, int]
    cycles_detected: List[List[str]] = Field(default_factory=list)
    orphan_workloads: List[str] = Field(default_factory=list)
    total_workloads: int


class StrategyAssignment(BaseModel):
    workload_id: str
    strategy: MigrationStrategy
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = ""
    aws_primary_service: str = ""


class BucketingVerdict(BaseModel):
    assignments: List[StrategyAssignment]
    strategy_distribution: Dict[str, int]
    total_workloads: int


# ── Wave 2 verdicts ────────────────────────────────────────────────────


class WorkloadCost(BaseModel):
    workload_id: str
    onprem_monthly_usd: float
    aws_monthly_usd: float
    onprem_3yr_usd: float
    aws_3yr_usd: float
    savings_3yr_usd: float
    savings_pct: float


class TCOVerdict(BaseModel):
    per_workload: List[WorkloadCost]
    onprem_3yr_total: float
    aws_3yr_total: float
    savings_3yr_total: float
    savings_pct: float
    by_strategy: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    assumptions: Dict[str, str] = Field(default_factory=dict)


class CAFPerspectiveScore(BaseModel):
    perspective: str
    score: float = Field(ge=0.0, le=5.0)
    readiness: str
    finding: str


class AssessmentVerdict(BaseModel):
    caf_scores: List[CAFPerspectiveScore]
    overall_score: float
    readiness_verdict: str
    eos_os_count: int
    eos_db_count: int
    critical_workloads: int
    blocking_findings: List[str] = Field(default_factory=list)


class GapItem(BaseModel):
    dimension: str
    current_state: str
    target_state: str
    severity: RiskLevel
    migration_action: str
    target_wave: int


class GapVerdict(BaseModel):
    gaps: List[GapItem]
    severity_distribution: Dict[str, int]
    critical_gap_count: int


# ── Planning verdict ───────────────────────────────────────────────────


class WavePlan(BaseModel):
    wave_number: int
    name: str
    theme: str
    workload_ids: List[str]
    workload_count: int
    duration_weeks: int
    start_month: int
    risk_level: RiskLevel
    dependency_tiers: List[str]
    tools: List[str] = Field(default_factory=list)
    deployment_plan: str = ""
    cutover_plan: str = ""
    rollback_plan: str = ""
    success_criteria: str = ""
    # Layer 5 outputs
    mps_score: Optional[float] = None      # mean Migration Priority Score
    effort_person_days: Optional[float] = None


class WavePlanningVerdict(BaseModel):
    waves: List[WavePlan]
    total_waves: int
    total_duration_months: int
    sequencing_violations: List[str] = Field(default_factory=list)
    # Layer 5 — Wave Planning Engine outputs
    dependency_cycles: List[List[str]] = Field(default_factory=list)
    total_effort_person_days: Optional[float] = None
    effort_by_strategy: Dict[str, float] = Field(default_factory=dict)
    mps_weights: Dict[str, float] = Field(default_factory=dict)
    top_priority_workloads: List[Dict[str, Any]] = Field(default_factory=list)
