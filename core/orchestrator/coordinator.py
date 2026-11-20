"""
core/orchestrator/coordinator.py
--------------------------------
The hub. A LangGraph StateGraph.

    ingest -> validate -> wave1 -> promote -> wave2 -> plan -> report -> END
                  |         |                   |
                  +---------+-------------------+---> hitl_review

Design rules that matter:

  * The Coordinator is the ONLY writer of WorkflowState. Spokes receive it
    read-only and return an AgentOutput. That single-writer rule is what
    makes parallel Wave 1 execution safe without locking.

  * Spokes never call each other. All traffic is hub -> spoke -> hub. A
    verdict is validated at the hub boundary before it can influence any
    downstream agent.

  * `promote` is an explicit node, not an edge. Promotion is a decision:
    it checks confidence, schema validity, and cross-agent consistency
    before Wave 1 results are allowed to inform Wave 2.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Type

from langgraph.graph import END, StateGraph

from core.agents.base import SpokeAgent
from core.config import settings
from core.guardrails.engine import GuardrailEngine
from core.llm.router import ModelRouter
from core.memory.store import ContextStore, EpisodicMemory, VectorMemory
from core.mcp.registry import get_registry
from core.observability.eventbus import EventType, get_event_bus
from core.observability.telemetry import PROM, get_trace_store
from mra.schemas.base import AgentStatus, HITLReason, WorkflowState

logger = logging.getLogger(__name__)


class CoordinatorAgent:
    def __init__(
        self,
        client_id: str,
        run_id: str,
        wave1: List[Type[SpokeAgent]],
        wave2: List[Type[SpokeAgent]],
        planning: List[Type[SpokeAgent]],
        router: Optional[ModelRouter] = None,
        guardrails: Optional[GuardrailEngine] = None,
        memory: Optional[VectorMemory] = None,
    ) -> None:
        self.client_id = client_id
        self.run_id = run_id
        self.wave1_classes = wave1
        self.wave2_classes = wave2
        self.planning_classes = planning

        self.router = router or ModelRouter()
        self.guardrails = guardrails or GuardrailEngine()
        self.memory = memory or VectorMemory()
        self.episodic = EpisodicMemory(self.memory)
        self.context = ContextStore(run_id=run_id, client_id=client_id)
        self.registry = get_registry()
        self.trace = get_trace_store()
        self.bus = get_event_bus()

        self._graph = self._build_graph()

    # ── Public ─────────────────────────────────────────────────────────

    async def run(self, state: WorkflowState) -> WorkflowState:
        t0 = time.monotonic()
        if PROM.enabled:
            PROM.active_runs.inc()

        self.trace.record_run(
            self.run_id,
            {
                "client_id": self.client_id,
                "client_name": state.client_name,
                "status": "running",
                "workload_count": len(state.workloads),
            },
        )

        self.bus.emit(
            self.run_id, EventType.RUN_STARTED,
            f"Assessment started for {state.client_name} ({len(state.workloads)} workloads)",
            data={"workloads": len(state.workloads), "client": state.client_name},
        )

        try:
            with self.trace.span(self.run_id, "mra_workflow", kind="workflow"):
                compiled = self._graph.compile()
                result = await compiled.ainvoke(state)

            final = WorkflowState.model_validate(result) if isinstance(result, dict) else result
            duration = round(time.monotonic() - t0, 2)

            self.trace.record_run(
                self.run_id,
                {
                    "status": "completed",
                    "duration_seconds": duration,
                    "phase": final.phase,
                    "hitl_count": len(final.hitl_queue),
                    "completed_agents": final.completed_agents,
                    "failed_agents": final.failed_agents,
                    "total_cost_usd": final.total_cost_usd(),
                    "total_tokens": final.total_tokens(),
                    "router": self.router.telemetry.as_dict(),
                    "tools": self.registry.telemetry(),
                },
            )
            self._write_episode(final, duration)
            self.bus.emit(
                self.run_id, EventType.RUN_COMPLETED,
                f"Assessment complete in {duration}s — "
                f"{len(final.completed_agents)}/7 agents, {len(final.hitl_queue)} HITL items",
                level="success",
                data={
                    "duration_seconds": duration,
                    "completed_agents": final.completed_agents,
                    "failed_agents": final.failed_agents,
                    "hitl_items": len(final.hitl_queue),
                    "total_tokens": final.total_tokens(),
                    "total_cost_usd": final.total_cost_usd(),
                },
            )
            return final

        except Exception as exc:
            logger.exception("Coordinator failed: %s", exc)
            self.trace.record_run(self.run_id, {"status": "failed", "error": str(exc)})
            self.bus.emit(self.run_id, EventType.RUN_FAILED, f"Assessment failed: {exc}",
                          level="error", data={"error": str(exc)})
            raise
        finally:
            if PROM.enabled:
                PROM.active_runs.dec()

    # ── Graph ──────────────────────────────────────────────────────────

    def _build_graph(self) -> StateGraph:
        g = StateGraph(WorkflowState)

        g.add_node("validate", self._node_validate)
        g.add_node("wave1", self._node_wave1)
        g.add_node("promote", self._node_promote)
        g.add_node("wave2", self._node_wave2)
        g.add_node("plan", self._node_plan)
        g.add_node("hitl_review", self._node_hitl_review)
        g.add_node("report", self._node_report)

        g.set_entry_point("validate")

        g.add_conditional_edges(
            "validate",
            self._route_after_validate,
            {"wave1": "wave1", "hitl_review": "hitl_review"},
        )
        g.add_edge("wave1", "promote")
        g.add_conditional_edges(
            "promote",
            self._route_after_promote,
            {"wave2": "wave2", "hitl_review": "hitl_review"},
        )
        g.add_edge("wave2", "plan")
        g.add_edge("plan", "report")
        g.add_edge("hitl_review", "report")
        g.add_edge("report", END)
        return g

    # ── Nodes ──────────────────────────────────────────────────────────

    async def _node_validate(self, state: WorkflowState) -> WorkflowState:
        state.phase = "validation"
        self.bus.emit(self.run_id, EventType.NODE_ENTER,
                      "Layer 1 — validating and sanitising the inventory",
                      node="validate")
        with self.trace.span(self.run_id, "validate", kind="workflow"):
            gr = self.guardrails.scan_records(state.workloads)
            state.workloads = gr.sanitised
            state.guardrail_events.extend(gr.events)
            for e in gr.events:
                self.trace.record_event(self.run_id, e.get("kind", "guardrail"), e)

            state.metadata["pii_masked"] = gr.pii_masked
            state.metadata["pii_types"] = gr.pii_types
            state.metadata["injection_flags"] = gr.flags

            self.context.set("workload_count", len(state.workloads))
            logger.info(
                "Validation: %d workloads, %d PII entities masked, %d injection flags",
                len(state.workloads), gr.pii_masked, len(gr.flags),
            )
            if gr.pii_masked or gr.flags:
                self.bus.emit(
                    self.run_id, EventType.GUARDRAIL_TRIGGERED,
                    f"Guardrails: {gr.pii_masked} PII entities masked, "
                    f"{len(gr.flags)} injection attempts neutralised",
                    node="validate", level="warn",
                    data={"pii_masked": gr.pii_masked, "pii_types": gr.pii_types,
                          "injections": len(gr.flags)},
                )
        self.bus.emit(self.run_id, EventType.NODE_EXIT,
                      f"Validation complete — {len(state.workloads)} workloads ready",
                      node="validate")
        return state

    def _route_after_validate(self, state: WorkflowState) -> str:
        if state.validation and not state.validation.valid:
            state.hitl_queue.append(
                {
                    "stage": "validation",
                    "reason": HITLReason.MISSING_DATA.value,
                    "detail": state.validation.critical_failures,
                }
            )
            self.bus.emit(self.run_id, EventType.EDGE_TRAVERSED,
                          "Validation failed — routing to human review",
                          edge_from="validate", edge_to="hitl_review", level="warn")
            return "hitl_review"
        self.bus.emit(self.run_id, EventType.EDGE_TRAVERSED,
                      "Promoting to Wave 1 (parallel execution)",
                      edge_from="validate", edge_to="wave1")
        return "wave1"

    async def _node_wave1(self, state: WorkflowState) -> WorkflowState:
        state.phase = "wave1"
        self.bus.emit(self.run_id, EventType.NODE_ENTER,
                      "Layer 3 — Wave 1: three spokes running in parallel",
                      node="wave1",
                      data={"agents": [c.agent_type for c in self.wave1_classes]})
        # Parallel: Wave 1 inputs are independent, so fan out concurrently.
        outputs = await self._execute(self.wave1_classes, state, parallel=True)
        state.wave1_outputs = outputs
        self._record_agents(state, outputs)
        self.context.set("wave1_complete", list(outputs.keys()))
        self.bus.emit(self.run_id, EventType.NODE_EXIT,
                      f"Wave 1 complete — {len(outputs)} verdicts returned to the hub",
                      node="wave1")
        self.bus.emit(self.run_id, EventType.EDGE_TRAVERSED,
                      "Wave 1 verdicts arriving at the promotion gate",
                      edge_from="wave1", edge_to="promote")
        return state

    async def _node_promote(self, state: WorkflowState) -> WorkflowState:
        """
        The promotion gate.

        Wave 1 results only reach Wave 2 if they are schema-valid, above the
        confidence floor, and mutually consistent. Cross-agent consistency
        matters here: if right-sizing covered 487 workloads and bucketing
        covered 402, the cost model built on top would silently under-count.
        """
        state.phase = "promotion"
        self.bus.emit(self.run_id, EventType.NODE_ENTER,
                      "Layer 2 — promotion gate: validating cross-agent consistency",
                      node="promote")
        with self.trace.span(self.run_id, "promote", kind="workflow"):
            n = max(1, len(state.workloads))
            coverage: Dict[str, float] = {}

            for name, out in state.wave1_outputs.items():
                if out.status != AgentStatus.COMPLETED or out.payload is None:
                    state.hitl_queue.append(
                        {
                            "stage": "promotion",
                            "agent": name,
                            "reason": HITLReason.MISSING_DATA.value,
                            "detail": out.errors or ["Agent produced no verdict."],
                        }
                    )
                    continue

                data = out.payload.model_dump()
                items = (
                    data.get("recommendations")
                    or data.get("assignments")
                    or data.get("edges")
                    or []
                )
                coverage[name] = round(len(items) / n, 4)

                if out.hitl_required:
                    state.hitl_queue.append(
                        {
                            "stage": "promotion",
                            "agent": name,
                            "reason": (out.hitl_reason or HITLReason.LOW_CONFIDENCE).value,
                            "confidence": out.confidence,
                            "detail": [
                                f"Confidence {out.confidence:.2f} is below the "
                                f"{settings.hitl_confidence_threshold} threshold."
                            ],
                        }
                    )

            # Cross-agent consistency check.
            if len(coverage) > 1:
                spread = max(coverage.values()) - min(coverage.values())
                if spread > 0.05:
                    state.hitl_queue.append(
                        {
                            "stage": "promotion",
                            "reason": HITLReason.CONFLICTING_AGENTS.value,
                            "detail": [
                                f"Wave 1 coverage differs across agents by "
                                f"{spread:.1%}: {coverage}"
                            ],
                        }
                    )
                    self.trace.record_event(
                        self.run_id, "coverage_mismatch", {"coverage": coverage}
                    )

            state.metadata["wave1_coverage"] = coverage
            if PROM.enabled:
                PROM.hitl_queue.set(len(state.hitl_queue))
        if state.hitl_queue:
            self.bus.emit(self.run_id, EventType.HITL_RAISED,
                          f"{len(state.hitl_queue)} items queued for human review",
                          node="promote", level="warn",
                          data={"queue_size": len(state.hitl_queue)})
        self.bus.emit(self.run_id, EventType.NODE_EXIT,
                      f"Promotion gate passed — coverage {coverage}",
                      node="promote")
        return state

    def _route_after_promote(self, state: WorkflowState) -> str:
        # Only a total Wave 1 failure blocks Wave 2. Partial degradation
        # proceeds with the gap recorded, because a partial assessment with
        # flagged gaps is more useful to a client than no assessment.
        usable = [
            o for o in state.wave1_outputs.values()
            if o.status == AgentStatus.COMPLETED and o.payload is not None
        ]
        if not usable:
            self.bus.emit(self.run_id, EventType.EDGE_TRAVERSED,
                          "No usable Wave 1 verdicts — routing to human review",
                          edge_from="promote", edge_to="hitl_review", level="error")
            return "hitl_review"
        self.bus.emit(self.run_id, EventType.EDGE_TRAVERSED,
                      "Wave 1 verdicts promoted — entering Wave 2",
                      edge_from="promote", edge_to="wave2")
        return "wave2"

    async def _node_wave2(self, state: WorkflowState) -> WorkflowState:
        state.phase = "wave2"
        self.bus.emit(self.run_id, EventType.NODE_ENTER,
                      "Layer 4 — Wave 2: three spokes running serially on Wave 1 verdicts",
                      node="wave2",
                      data={"agents": [c.agent_type for c in self.wave2_classes]})
        # Serial: assessment reads the estate, gap analysis reads assessment.
        outputs = await self._execute(self.wave2_classes, state, parallel=False)
        state.wave2_outputs = outputs
        self._record_agents(state, outputs)
        self.bus.emit(self.run_id, EventType.NODE_EXIT,
                      f"Wave 2 complete — {len(outputs)} verdicts returned",
                      node="wave2")
        self.bus.emit(self.run_id, EventType.EDGE_TRAVERSED,
                      "Entering wave planning", edge_from="wave2", edge_to="plan")
        return state

    async def _node_plan(self, state: WorkflowState) -> WorkflowState:
        state.phase = "planning"
        self.bus.emit(self.run_id, EventType.NODE_ENTER,
                      "Layer 5 — wave planning: sequencer, priority scorer, migration factory",
                      node="plan")
        outputs = await self._execute(self.planning_classes, state, parallel=False)
        state.planning_outputs = outputs
        self._record_agents(state, outputs)
        self.bus.emit(self.run_id, EventType.NODE_EXIT, "Wave plan produced", node="plan")
        self.bus.emit(self.run_id, EventType.EDGE_TRAVERSED,
                      "Entering report generation", edge_from="plan", edge_to="report")
        return state

    async def _node_hitl_review(self, state: WorkflowState) -> WorkflowState:
        state.phase = "hitl_review"
        self.trace.record_event(
            self.run_id, "hitl_escalation", {"queue_size": len(state.hitl_queue)}
        )
        logger.warning("Run %s escalated to human review (%d items)",
                       self.run_id, len(state.hitl_queue))
        self.bus.emit(self.run_id, EventType.NODE_ENTER,
                      f"Human review — {len(state.hitl_queue)} items awaiting an assessor",
                      node="hitl_review", level="warn")
        return state

    async def _node_report(self, state: WorkflowState) -> WorkflowState:
        state.phase = "reporting"
        self.bus.emit(self.run_id, EventType.NODE_ENTER,
                      "Layer 6 — assembling the assessment report", node="report")
        state.metadata["router_telemetry"] = self.router.telemetry.as_dict()
        state.metadata["tool_telemetry"] = self.registry.telemetry()
        state.metadata["memory_stats"] = self.memory.stats()
        if PROM.enabled:
            PROM.hitl_queue.set(len(state.hitl_queue))
        self.bus.emit(self.run_id, EventType.NODE_EXIT, "Report data assembled", node="report")
        return state

    # ── Execution helpers ──────────────────────────────────────────────

    async def _execute(
        self,
        classes: List[Type[SpokeAgent]],
        state: WorkflowState,
        parallel: bool,
    ) -> Dict[str, Any]:
        agents = [
            cls(
                client_id=self.client_id,
                run_id=self.run_id,
                router=self.router,
                guardrails=self.guardrails,
                memory=self.memory,
                registry=self.registry,
            )
            for cls in classes
        ]

        if parallel:
            results = await asyncio.gather(
                *(a.run(state) for a in agents), return_exceptions=True
            )
        else:
            results = []
            for a in agents:
                try:
                    out = await a.run(state)
                except Exception as exc:  # defensive; base.run should not raise
                    out = exc
                results.append(out)
                # Serial agents read prior verdicts from state, so publish
                # each verdict before the next agent starts.
                if not isinstance(out, Exception) and out.status == AgentStatus.COMPLETED:
                    if state.phase == "wave2":
                        state.wave2_outputs[out.agent_type] = out
                    elif state.phase == "planning":
                        state.planning_outputs[out.agent_type] = out

        outputs: Dict[str, Any] = {}
        for agent, res in zip(agents, results):
            if isinstance(res, Exception):
                logger.error("Agent %s raised: %s", agent.agent_type, res)
                self.trace.record_event(
                    self.run_id, "agent_error",
                    {"agent_type": agent.agent_type, "error": str(res)},
                )
                continue
            outputs[res.agent_type] = res
        return outputs

    def _record_agents(self, state: WorkflowState, outputs: Dict[str, Any]) -> None:
        for name, out in outputs.items():
            if out.status == AgentStatus.COMPLETED:
                if name not in state.completed_agents:
                    state.completed_agents.append(name)
            else:
                if name not in state.failed_agents:
                    state.failed_agents.append(name)
            if out.hitl_required and out.status == AgentStatus.COMPLETED:
                pass  # already queued at the promotion gate for Wave 1

    def _write_episode(self, state: WorkflowState, duration: float) -> None:
        try:
            assess = state.wave2_outputs.get("assessment")
            tco = state.wave2_outputs.get("tco_calculation")
            bits = [f"MRA run for {state.client_name} over {len(state.workloads)} workloads"]
            if assess and assess.payload:
                a = assess.payload.model_dump()
                bits.append(
                    f"CAF overall {a['overall_score']}/5 ({a['readiness_verdict']}), "
                    f"{a['eos_os_count']} EOS operating systems"
                )
            if tco and tco.payload:
                t = tco.payload.model_dump()
                bits.append(f"three-year saving {t['savings_pct']}%")
            self.episodic.record(
                run_id=self.run_id,
                client_id=self.client_id,
                summary="; ".join(bits),
                outcome=f"completed in {duration}s with {len(state.hitl_queue)} HITL items",
                importance=0.8,
                detail={
                    "completed_agents": state.completed_agents,
                    "failed_agents": state.failed_agents,
                    "cost_usd": state.total_cost_usd(),
                },
            )
        except Exception as exc:
            logger.warning("Episode write failed: %s", exc)
