"""
core/observability/eventbus.py
------------------------------
Live execution tracking.

The dashboard needs to show, at any instant, exactly where the LangGraph
execution is: which node is active, which edge was just traversed, which
agent is running, and what it decided. Polling `/api/runs/{id}` cannot do
that — a run finishes in about a second on the mock provider, so polling
either misses everything or hammers the API.

So the coordinator emits a typed event at every graph transition and this
bus fans it out two ways:

  1. **Server-Sent Events** to any connected browser. SSE rather than
     WebSockets because the traffic is strictly one-way (server → browser),
     it survives proxies and ALBs that mishandle WebSocket upgrades, and it
     reconnects automatically with no client-side code.

  2. **An outbound webhook** (optional). If WEBHOOK_URL is set, each event
     is POSTed to it, so a run can drive a Slack notification, a Teams card,
     or an external audit log.

Design constraints that matter:

  * **Emitting must never block or break a run.** A slow browser, a full
    queue, or a dead webhook endpoint cannot be allowed to stall an
    assessment. Every publish path is non-blocking and every failure is
    swallowed after being logged.

  * **A late subscriber must still see the whole run.** Runs are fast. The
    browser will often connect *after* the run started. Each run keeps a
    replay buffer, so a subscriber receives everything that already happened
    before it starts receiving live events.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Deque, Dict, List, Optional, Set

logger = logging.getLogger(__name__)


class EventType(str, Enum):
    RUN_STARTED = "run_started"
    NODE_ENTER = "node_enter"
    NODE_EXIT = "node_exit"
    EDGE_TRAVERSED = "edge_traversed"
    AGENT_STARTED = "agent_started"
    AGENT_COMPLETED = "agent_completed"
    AGENT_FAILED = "agent_failed"
    TOOL_CALLED = "tool_called"
    GUARDRAIL_TRIGGERED = "guardrail_triggered"
    HITL_RAISED = "hitl_raised"
    EVAL_COMPLETED = "eval_completed"
    REPORT_GENERATED = "report_generated"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"
    LOG = "log"


# The canonical graph topology, shipped to the browser so the UI can draw
# the flow diagram before anything has executed. Keep in step with
# core/orchestrator/coordinator.py::_build_graph.
GRAPH_TOPOLOGY: Dict[str, Any] = {
    "nodes": [
        {"id": "validate",     "label": "Validate",        "layer": "L1 Ingestion"},
        {"id": "wave1",        "label": "Wave 1",          "layer": "L3 Spokes"},
        {"id": "promote",      "label": "Promotion gate",  "layer": "L2 Coordinator"},
        {"id": "wave2",        "label": "Wave 2",          "layer": "L4 Spokes"},
        {"id": "plan",         "label": "Wave planning",   "layer": "L5 Planning"},
        {"id": "hitl_review",  "label": "Human review",    "layer": "L2 Coordinator"},
        {"id": "report",       "label": "Report",          "layer": "L6 Reporting"},
    ],
    "edges": [
        {"source": "validate", "target": "wave1",       "conditional": True},
        {"source": "validate", "target": "hitl_review", "conditional": True},
        {"source": "wave1",    "target": "promote",     "conditional": False},
        {"source": "promote",  "target": "wave2",       "conditional": True},
        {"source": "promote",  "target": "hitl_review", "conditional": True},
        {"source": "wave2",    "target": "plan",        "conditional": False},
        {"source": "plan",     "target": "report",      "conditional": False},
        {"source": "hitl_review", "target": "report",   "conditional": False},
        {"source": "report",   "target": "END",         "conditional": False},
    ],
    "agents": {
        "wave1": ["right_sizing", "dependency_mapping", "bucketing_7r"],
        "wave2": ["tco_calculation", "assessment", "gap_analysis"],
        "plan":  ["wave_planning"],
    },
}


@dataclass
class ExecutionEvent:
    run_id: str
    type: EventType
    message: str
    seq: int = 0
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    node: Optional[str] = None
    edge_from: Optional[str] = None
    edge_to: Optional[str] = None
    agent: Optional[str] = None
    level: str = "info"                      # info | warn | error | success
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["type"] = self.type.value if isinstance(self.type, EventType) else self.type
        return d

    def to_sse(self) -> str:
        """Wire format. The blank line terminates the SSE frame."""
        return f"id: {self.seq}\nevent: {self.type.value}\ndata: {json.dumps(self.to_dict(), default=str)}\n\n"


class EventBus:
    """Per-run replay buffers plus live subscriber fan-out."""

    def __init__(self, replay_size: int = 500, max_runs: int = 50) -> None:
        self._buffers: Dict[str, Deque[ExecutionEvent]] = {}
        self._order: Deque[str] = deque(maxlen=max_runs)
        self._subscribers: Dict[str, Set[asyncio.Queue]] = {}
        self._global_subscribers: Set[asyncio.Queue] = set()
        self._seq: Dict[str, int] = {}
        self._replay_size = replay_size
        self._webhook_url: Optional[str] = None
        self._webhook_failures = 0

    def configure_webhook(self, url: Optional[str]) -> None:
        self._webhook_url = url or None
        if self._webhook_url:
            logger.info("Execution webhook enabled -> %s", self._webhook_url)

    # ── Publish ────────────────────────────────────────────────────────

    def emit(
        self,
        run_id: str,
        type: EventType,
        message: str,
        **kwargs: Any,
    ) -> ExecutionEvent:
        """
        Record and fan out one event.

        Safe to call from sync code. Never raises: an observability failure
        must not take down an assessment.
        """
        seq = self._seq.get(run_id, 0) + 1
        self._seq[run_id] = seq
        evt = ExecutionEvent(run_id=run_id, type=type, message=message, seq=seq, **kwargs)

        buf = self._buffers.get(run_id)
        if buf is None:
            buf = deque(maxlen=self._replay_size)
            self._buffers[run_id] = buf
            if len(self._order) == self._order.maxlen:
                oldest = self._order[0]
                self._buffers.pop(oldest, None)
                self._seq.pop(oldest, None)
            self._order.append(run_id)
        buf.append(evt)

        self._fanout(evt)
        self._dispatch_webhook(evt)
        return evt

    def _fanout(self, evt: ExecutionEvent) -> None:
        targets = list(self._subscribers.get(evt.run_id, set())) + list(self._global_subscribers)
        for q in targets:
            try:
                q.put_nowait(evt)
            except asyncio.QueueFull:
                # A subscriber that cannot keep up is dropped from this
                # event, not disconnected. Losing a frame beats stalling.
                logger.debug("event queue full; dropping frame for one subscriber")
            except Exception:
                pass

    def _dispatch_webhook(self, evt: ExecutionEvent) -> None:
        if not self._webhook_url or self._webhook_failures > 10:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return                                    # no loop; skip silently
        loop.create_task(self._post_webhook(evt))

    async def _post_webhook(self, evt: ExecutionEvent) -> None:
        try:
            import httpx

            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.post(self._webhook_url, json=evt.to_dict())
        except Exception as exc:
            self._webhook_failures += 1
            if self._webhook_failures <= 3:
                logger.warning("Webhook POST failed (%s): %s", self._webhook_failures, exc)
            elif self._webhook_failures == 11:
                logger.warning("Webhook disabled after 10 consecutive failures.")

    # ── Subscribe ──────────────────────────────────────────────────────

    def subscribe(self, run_id: Optional[str] = None, maxsize: int = 1000) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        if run_id:
            self._subscribers.setdefault(run_id, set()).add(q)
        else:
            self._global_subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue, run_id: Optional[str] = None) -> None:
        if run_id:
            self._subscribers.get(run_id, set()).discard(q)
        else:
            self._global_subscribers.discard(q)

    def replay(self, run_id: str, after_seq: int = 0) -> List[ExecutionEvent]:
        """Everything already emitted for a run — how a late subscriber catches up."""
        return [e for e in self._buffers.get(run_id, []) if e.seq > after_seq]

    def history(self, run_id: str) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self._buffers.get(run_id, [])]

    def active_runs(self) -> List[str]:
        return list(self._order)


_BUS: Optional[EventBus] = None


def get_event_bus() -> EventBus:
    global _BUS
    if _BUS is None:
        _BUS = EventBus()
        try:
            from core.config import settings

            _BUS.configure_webhook(getattr(settings, "webhook_url", None))
        except Exception:
            pass
    return _BUS
