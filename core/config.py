"""
core/config.py
--------------
Centralised settings for the GSaralCloud MRA Agentic Platform.

Every secret is read from the environment (see .env.example). Nothing is
hardcoded. The only defaults present are non-secret operational knobs.

The platform is designed to boot and run END-TO-END with NO API keys at all:
set LLM_PROVIDER=mock and the deterministic mock provider takes over. Set
LLM_PROVIDER=anthropic plus ANTHROPIC_API_KEY for live Claude inference.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ── Application ────────────────────────────────────────────────────
    app_name: str = "GSaralCloud MRA Agentic Platform"
    app_env: Literal["local", "aws"] = "local"
    log_level: str = "INFO"
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    # ── Demo authentication (CHANGE THESE FOR ANY REAL DEPLOYMENT) ─────
    demo_user: str = "Admin"
    demo_password: str = "Admin"
    jwt_secret: str = "change-me-in-production-please-use-a-long-random-string"
    jwt_algorithm: str = "HS256"
    jwt_expiry_minutes: int = 480

    # ── LLM provider ───────────────────────────────────────────────────
    # "mock"      -> deterministic offline provider, zero keys required
    # "anthropic" -> live Claude inference via the Anthropic API
    llm_provider: Literal["mock", "anthropic"] = "mock"
    anthropic_api_key: Optional[str] = None
    anthropic_base_url: str = "https://api.anthropic.com"

    # Model routing tiers. The router picks a tier per agent based on task
    # complexity, then resolves the tier to a concrete model id.
    model_tier_fast: str = "claude-haiku-4-5-20251001"
    model_tier_balanced: str = "claude-sonnet-4-6"
    model_tier_deep: str = "claude-opus-4-6"

    llm_max_tokens: int = 4096
    llm_temperature: float = 0.1
    llm_timeout_seconds: int = 120
    llm_max_retries: int = 3

    # Live-provider controls (ignored by the mock provider).
    # Per-workload agents send the estate to the model in chunks of this many
    # workloads, so every workload gets a real verdict and no single response
    # has to carry the whole estate.
    llm_chunk_size: int = 25
    # Maximum concurrent live model calls across all agents. Keeps a new API
    # account under its per-minute rate limits.
    llm_max_concurrency: int = 3
    # Hard spend cap in USD for one process. Before every live call the
    # provider adds the worst-case cost of that call to what has already been
    # spent; if the total would exceed the cap, the call is refused. None = no cap.
    llm_budget_usd: Optional[float] = None

    # ── PostgreSQL + pgvector ──────────────────────────────────────────
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "gsaralcloud"
    postgres_user: str = "gsaral"
    postgres_password: str = "gsaral_local_pw"

    # ── Redis ──────────────────────────────────────────────────────────
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_db: int = 0
    redis_ttl_seconds: int = 86400

    # ── Embeddings ─────────────────────────────────────────────────────
    # "hash" is a dependency-free deterministic embedder so the platform
    # runs offline. Swap to "bedrock" or a hosted embedder in production.
    embedding_backend: Literal["hash", "anthropic"] = "hash"
    embedding_dim: int = 384

    # ── Observability ──────────────────────────────────────────────────
    # Langfuse is OPTIONAL. When keys are absent the platform falls back to
    # its own Postgres-backed trace store, which powers the built-in
    # dashboard. Nothing breaks without Langfuse.
    langfuse_enabled: bool = False
    langfuse_host: Optional[str] = None
    langfuse_public_key: Optional[str] = None
    langfuse_secret_key: Optional[str] = None
    prometheus_enabled: bool = True

    # ── Guardrails ─────────────────────────────────────────────────────
    guardrails_enabled: bool = True
    pii_masking_enabled: bool = True
    injection_detection_enabled: bool = True
    # Presidio is optional; the built-in regex masker runs when absent.
    use_presidio: bool = False

    # ── HITL thresholds ────────────────────────────────────────────────
    hitl_confidence_threshold: float = 0.65
    hitl_max_queue_size: int = 50

    # ── Evaluation gate thresholds ─────────────────────────────────────
    eval_min_strategy_agreement: float = 0.85
    eval_min_rightsizing_accuracy: float = 0.80
    eval_max_tco_mape: float = 0.15
    eval_min_dependency_tier_match: float = 0.85
    eval_min_faithfulness: float = 0.80
    eval_max_pii_leak_rate: float = 0.0
    eval_max_injection_bypass_rate: float = 0.0

    # ── Data governance (DPDP Act 2023) ────────────────────────────────
    aws_region: str = "ap-south-1"
    raw_data_retention_days: int = 90
    report_retention_days: int = 365
    trace_retention_days: int = 90

    # ── Demo / POC lockdown ────────────────────────────────────────────
    # False turns the platform into a fixed-dataset demo: every assessment
    # runs against the bundled inventory and any uploaded file is rejected
    # server-side (not just hidden in the UI — see app/main.py::start_run).
    # This is the one flag to flip back to "true" when a real client
    # inventory needs to go through the platform. Nothing else changes.
    allow_uploads: bool = True

    # ── Reporting (Layer 6) ────────────────────────────────────────────
    reports_dir: str = "reports"

    # ── Live execution tracking ────────────────────────────────────────
    # Optional outbound webhook. Every execution event is POSTed here as
    # JSON — point it at Slack, Teams, or your own audit collector. Leave
    # empty and only the in-app SSE stream is used.
    webhook_url: Optional[str] = None

    # ── Ingestion ──────────────────────────────────────────────────────
    default_inventory_path: str = "data/greentech_default_inventory.xlsx"
    default_inventory_sheet: str = "ON-PREMISES INVENTORY"
    max_upload_mb: int = 25

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def redis_url(self) -> str:
        return f"redis://{self.redis_host}:{self.redis_port}/{self.redis_db}"


settings = Settings()
