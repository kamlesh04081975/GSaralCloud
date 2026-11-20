"""
core/observability/telemetry.py
-------------------------------
Observability without a hard dependency on external SaaS.

Every span, agent verdict, guardrail event, tool call, and evaluation
result lands in a local trace store. That store is what the built-in
dashboard reads, so the platform is fully observable on a laptop with
nothing running but the app itself.

When Langfuse credentials are present the same spans are mirrored there.
Prometheus metrics are exposed at /metrics for scraping in EKS.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional

from core.config import settings

logger = logging.getLogger(__name__)


# ── Span model ─────────────────────────────────────────────────────────


@dataclass
class Span:
    span_id: str
    run_id: str
    name: str
    kind: str                      # workflow | agent | tool | guardrail | eval
    started_at: float
    ended_at: Optional[float] = None
    status: str = "running"
    parent_id: Optional[str] = None
    attributes: Dict[str, Any] = field(default_factory=dict)

    @property
    def duration_ms(self) -> int:
        if self.ended_at is None:
            return 0
        return int((self.ended_at - self.started_at) * 1000)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["duration_ms"] = self.duration_ms
        d["started_iso"] = datetime.fromtimestamp(
            self.started_at, tz=timezone.utc
        ).isoformat()
        return d


# ── Prometheus ─────────────────────────────────────────────────────────


class _PromMetrics:
    """Thin wrapper so the app runs whether or not prometheus_client exists."""

    def __init__(self) -> None:
        self.enabled = False
        try:
            from prometheus_client import Counter, Gauge, Histogram

            self.agent_runs = Counter(
                "mra_agent_runs_total", "Agent executions", ["agent_type", "status"]
            )
            self.agent_latency = Histogram(
                "mra_agent_latency_seconds", "Agent latency", ["agent_type"],
                buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
            )
            self.tokens = Counter(
                "mra_tokens_total", "Tokens consumed", ["model_id", "direction"]
            )
            self.cost = Counter("mra_cost_usd_total", "Inference cost in USD", ["model_id"])
            self.guardrail_events = Counter(
                "mra_guardrail_events_total", "Guardrail events", ["kind"]
            )
            self.tool_calls = Counter(
                "mra_tool_calls_total", "MCP tool invocations", ["tool", "status"]
            )
            self.hitl_queue = Gauge("mra_hitl_queue_size", "Items awaiting human review")
            self.active_runs = Gauge("mra_active_runs", "In-flight workflow runs")
            self.eval_score = Gauge(
                "mra_eval_score", "Latest evaluation metric score", ["metric"]
            )
            self.enabled = True
        except Exception as exc:  # pragma: no cover
            logger.info("prometheus_client not available (%s); metrics endpoint disabled", exc)


PROM = _PromMetrics()


# ── Trace store ────────────────────────────────────────────────────────


class TraceStore:
    """
    In-memory ring buffer plus optional Postgres persistence.

    The ring buffer keeps the dashboard instant. Postgres keeps history
    across restarts. Neither is required for the platform to function.
    """

    def __init__(self, capacity: int = 5000) -> None:
        self._spans: Deque[Span] = deque(maxlen=capacity)
        self._runs: Dict[str, Dict[str, Any]] = {}
        self._events: Deque[Dict[str, Any]] = deque(maxlen=2000)
        self._evals: Deque[Dict[str, Any]] = deque(maxlen=500)
        self._lock = threading.Lock()
        self._langfuse = None
        self._init_langfuse()

    def _init_langfuse(self) -> None:
        if not (settings.langfuse_enabled and settings.langfuse_public_key):
            return
        try:
            from langfuse import Langfuse

            self._langfuse = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key,
                host=settings.langfuse_host,
            )
            logger.info("Observability: Langfuse mirror active")
        except Exception as exc:
            logger.warning("Langfuse init failed (%s); local trace store only", exc)

    # ── Spans ──────────────────────────────────────────────────────────

    @contextmanager
    def span(
        self,
        run_id: str,
        name: str,
        kind: str = "agent",
        parent_id: Optional[str] = None,
        **attributes: Any,
    ):
        s = Span(
            span_id=uuid.uuid4().hex[:16],
            run_id=run_id,
            name=name,
            kind=kind,
            started_at=time.time(),
            parent_id=parent_id,
            attributes=dict(attributes),
        )
        try:
            yield s
            s.status = "ok"
        except Exception as exc:
            s.status = "error"
            s.attributes["error"] = str(exc)
            raise
        finally:
            s.ended_at = time.time()
            with self._lock:
                self._spans.append(s)
            if kind == "agent" and PROM.enabled:
                PROM.agent_runs.labels(name, s.status).inc()
                PROM.agent_latency.labels(name).observe(s.duration_ms / 1000)
            if self._langfuse:
                try:
                    self._langfuse.span(
                        name=name, metadata={"run_id": run_id, **s.attributes}
                    )
                except Exception:
                    pass

    # ── Records ────────────────────────────────────────────────────────

    def record_run(self, run_id: str, data: Dict[str, Any]) -> None:
        with self._lock:
            existing = self._runs.get(run_id, {})
            existing.update(data)
            existing["run_id"] = run_id
            existing.setdefault("created_at", datetime.now(timezone.utc).isoformat())
            existing["updated_at"] = datetime.now(timezone.utc).isoformat()
            self._runs[run_id] = existing

    def record_event(self, run_id: str, kind: str, payload: Dict[str, Any]) -> None:
        evt = {
            "run_id": run_id,
            "kind": kind,
            "ts": datetime.now(timezone.utc).isoformat(),
            **payload,
        }
        with self._lock:
            self._events.append(evt)
        if PROM.enabled:
            PROM.guardrail_events.labels(kind).inc()

    def record_tokens(self, model_id: str, tin: int, tout: int, cost: float) -> None:
        if PROM.enabled:
            PROM.tokens.labels(model_id, "input").inc(tin)
            PROM.tokens.labels(model_id, "output").inc(tout)
            PROM.cost.labels(model_id).inc(cost)

    def record_tool_call(self, tool: str, ok: bool) -> None:
        if PROM.enabled:
            PROM.tool_calls.labels(tool, "ok" if ok else "error").inc()

    def record_eval(self, result: Dict[str, Any]) -> None:
        with self._lock:
            self._evals.append(result)
        if PROM.enabled:
            for m in result.get("metrics", []):
                try:
                    PROM.eval_score.labels(m["name"]).set(float(m["score"]))
                except Exception:
                    pass

    # ── Reads ──────────────────────────────────────────────────────────

    def spans(self, run_id: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
        with self._lock:
            items = [s for s in self._spans if run_id is None or s.run_id == run_id]
        return [s.to_dict() for s in items[-limit:]]

    def runs(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._runs.values())
        items.sort(key=lambda r: r.get("created_at", ""), reverse=True)
        return items[:limit]

    def run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._runs.get(run_id)

    def events(self, run_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        with self._lock:
            items = [e for e in self._events if run_id is None or e["run_id"] == run_id]
        return items[-limit:]

    def evals(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._evals)[-limit:]

    # ── Dashboard aggregation ──────────────────────────────────────────

    def dashboard(self) -> Dict[str, Any]:
        """Everything the metrics UI needs, in one call."""
        with self._lock:
            spans = list(self._spans)
            runs = list(self._runs.values())
            events = list(self._events)
            evals = list(self._evals)

        agent_spans = [s for s in spans if s.kind == "agent"]
        by_agent: Dict[str, Dict[str, Any]] = {}
        for s in agent_spans:
            e = by_agent.setdefault(
                s.name,
                {"runs": 0, "errors": 0, "total_ms": 0, "p50_ms": 0, "p95_ms": 0,
                 "tokens": 0, "cost_usd": 0.0, "confidence_sum": 0.0, "_lat": []},
            )
            e["runs"] += 1
            e["total_ms"] += s.duration_ms
            e["_lat"].append(s.duration_ms)
            if s.status == "error":
                e["errors"] += 1
            e["tokens"] += int(s.attributes.get("tokens", 0))
            e["cost_usd"] += float(s.attributes.get("cost_usd", 0.0))
            e["confidence_sum"] += float(s.attributes.get("confidence", 0.0))

        for e in by_agent.values():
            lat = sorted(e.pop("_lat"))
            n = len(lat)
            e["avg_ms"] = round(e["total_ms"] / n, 1) if n else 0
            e["p50_ms"] = lat[int(n * 0.50)] if n else 0
            e["p95_ms"] = lat[min(n - 1, int(n * 0.95))] if n else 0
            e["avg_confidence"] = round(e.pop("confidence_sum") / n, 3) if n else 0.0
            e["cost_usd"] = round(e["cost_usd"], 6)
            e["error_rate"] = round(e["errors"] / n, 3) if n else 0.0

        guardrail_counts: Dict[str, int] = {}
        for ev in events:
            guardrail_counts[ev["kind"]] = guardrail_counts.get(ev["kind"], 0) + 1

        completed = [r for r in runs if r.get("status") == "completed"]
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "summary": {
                "total_runs": len(runs),
                "completed_runs": len(completed),
                "total_spans": len(spans),
                "total_agent_executions": len(agent_spans),
                "total_tokens": sum(int(s.attributes.get("tokens", 0)) for s in agent_spans),
                "total_cost_usd": round(
                    sum(float(s.attributes.get("cost_usd", 0.0)) for s in agent_spans), 6
                ),
                "avg_run_seconds": round(
                    sum(r.get("duration_seconds", 0) for r in completed) / len(completed), 2
                ) if completed else 0.0,
                "hitl_items": sum(r.get("hitl_count", 0) for r in runs),
                "guardrail_events": len(events),
            },
            "by_agent": by_agent,
            "guardrails": guardrail_counts,
            "recent_events": events[-30:],
            "latest_eval": evals[-1] if evals else None,
            "eval_history": [
                {"run_id": e.get("run_id"), "gate_passed": e.get("gate_passed"),
                 "overall": e.get("overall_score"), "ts": e.get("generated_at")}
                for e in evals[-20:]
            ],
            "runs": sorted(runs, key=lambda r: r.get("created_at", ""), reverse=True)[:20],
        }


_STORE: Optional[TraceStore] = None


def get_trace_store() -> TraceStore:
    global _STORE
    if _STORE is None:
        _STORE = TraceStore()
    return _STORE
