"""
core/agents/base.py
-------------------
Base class for every spoke agent.

A spoke does five things and the base class handles all of them so the
subclass only writes domain logic:

  1. Retrieve prior context from its OWN memory namespace
  2. Build a prompt and route it to an appropriate model tier
  3. Parse the response into its declared verdict schema
  4. Pass the verdict through the output guardrail
  5. Return a typed AgentOutput envelope - never raise

The "never raise" contract matters. A spoke that throws takes down the
wave; a spoke that returns a FAILED envelope with confidence 0.0 lets the
hub route around it and flag the gap for human review.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Type

from pydantic import BaseModel

from core.config import settings
from core.guardrails.engine import GuardrailEngine, GuardrailResult
from core.llm.providers import LLMResponse
from core.llm.router import ModelRouter
from core.mcp.registry import MCPRegistry, get_registry
from core.memory.store import VectorMemory
from core.observability.eventbus import EventType, get_event_bus
from core.observability.telemetry import get_trace_store
from mra.schemas.base import (
    AgentOutput,
    AgentStatus,
    HITLReason,
    ModelTier,
    WorkflowState,
)

logger = logging.getLogger(__name__)


def _sum_responses(resps: List[LLMResponse]) -> Optional[LLMResponse]:
    """Combine every call an agent made, so telemetry shows its true spend."""
    if not resps:
        return None
    return LLMResponse(
        text="",
        model_id=resps[-1].model_id,
        input_tokens=sum(r.input_tokens for r in resps),
        output_tokens=sum(r.output_tokens for r in resps),
        latency_ms=sum(r.latency_ms for r in resps),
        cost_usd=round(sum(r.cost_usd for r in resps), 6),
        provider=resps[-1].provider,
    )


# Keywords structured outputs do not accept; pydantic still enforces them
# when the verdict is validated.
_UNSUPPORTED_SCHEMA_KEYS = {
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minLength", "maxLength", "pattern", "minItems", "maxItems", "uniqueItems",
    "default", "title",
}
_SCALAR_TYPES = {"string", "number", "integer", "boolean"}


def _is_map(s: Any) -> bool:
    return isinstance(s, dict) and s.get("type") == "object" and "properties" not in s


def _strict_node(node: Any) -> Any:
    if isinstance(node, list):
        return [_strict_node(n) for n in node]
    if not isinstance(node, dict):
        return node
    out: Dict[str, Any] = {}
    for k, v in node.items():
        if k in _UNSUPPORTED_SCHEMA_KEYS:
            continue
        if k == "properties":
            props = {}
            for name, ps in v.items():
                if _is_map(ps) or (ps.get("type") == "array" and _is_map(ps.get("items"))):
                    continue  # nested free-form maps are dropped (none expected)
                props[name] = _strict_node(ps)
            out["properties"] = props
        elif k == "$defs":
            out["$defs"] = {n: _strict_node(d) for n, d in v.items()}
        else:
            out[k] = _strict_node(v)
    if out.get("type") == "object" and "properties" in out:
        out["additionalProperties"] = False
        if "required" in out:
            out["required"] = [r for r in out["required"] if r in out["properties"]]
    return out


def _strict_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """
    Pydantic JSON Schema -> structured-outputs schema. Top-level free-form
    maps are converted or dropped and recorded under "x-map-fields" (stripped
    before sending) so the reply can be turned back into the verdict shape.
    """
    plan: Dict[str, str] = {}
    top = dict(schema)
    props = dict(top.get("properties", {}))
    for name, ps in list(props.items()):
        value = ps.get("additionalProperties") if _is_map(ps) else None
        if _is_map(ps) and isinstance(value, dict) and value.get("type") in _SCALAR_TYPES:
            props[name] = {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"key": {"type": "string"},
                                   "value": {"type": value["type"]}},
                    "required": ["key", "value"],
                    "additionalProperties": False,
                },
            }
            plan[name] = "pairs"
        elif _is_map(ps):
            del props[name]
            plan[name] = "drop_object"
        elif ps.get("type") == "array" and _is_map(ps.get("items")):
            del props[name]
            plan[name] = "drop_array"
    top["properties"] = props
    out = _strict_node(top)
    out["x-map-fields"] = plan
    return out


def _chunk_scope_note(chunk: List[Dict[str, Any]]) -> str:
    ids = ", ".join(str(w.get("workload_id")) for w in chunk)
    return (
        f"\n\nSCOPE OF THIS REQUEST: exactly {len(chunk)} workloads, all listed in full "
        f"above (ignore any wording about a larger set or data supplied separately). "
        f"Return exactly one entry for each of these workload_ids: {ids}. "
        "Totals and distributions must cover only these workloads. "
        "Return only the JSON object, no Markdown."
    )


class SpokeAgent(ABC):
    agent_type: str = "base"
    verdict_schema: Type[BaseModel] = BaseModel
    system_prompt: str = "You are a specialist agent in a cloud migration assessment platform."

    def __init__(
        self,
        client_id: str,
        run_id: str,
        router: ModelRouter,
        guardrails: GuardrailEngine,
        memory: VectorMemory,
        registry: Optional[MCPRegistry] = None,
    ) -> None:
        self.client_id = client_id
        self.run_id = run_id
        self.router = router
        self.guardrails = guardrails
        self.memory = memory
        self.tools = registry or get_registry()
        self.trace = get_trace_store()
        self.bus = get_event_bus()
        self.namespace = VectorMemory.namespace(client_id, self.agent_type)

    # ── Public entry point ─────────────────────────────────────────────

    async def run(self, state: WorkflowState) -> AgentOutput:
        t0 = time.monotonic()
        flags: List[str] = []

        with self.trace.span(
            self.run_id, self.agent_type, kind="agent", client_id=self.client_id
        ) as span:
            self.bus.emit(self.run_id, EventType.AGENT_STARTED,
                          f"{self.agent_type} started",
                          agent=self.agent_type, node=state.phase)
            try:
                precedents = self._recall(state)

                if self._use_chunks(state):
                    verdict, resps, decision, chunk_flags, errors = await self._run_chunks(
                        state, precedents
                    )
                    flags.extend(chunk_flags)
                    resp = _sum_responses(resps)
                    if verdict is None:
                        return self._failed(
                            t0, decision, resp,
                            errors=errors or ["Every chunk failed."],
                            reason=HITLReason.GUARDRAIL_BLOCK,
                            flags=flags,
                        )
                else:
                    prompt = self.build_prompt(state, precedents)
                    task = self.build_task(state)
                    gr, resps, decision, call_flags = await self._call_validated(prompt, task)
                    flags.extend(call_flags)
                    resp = _sum_responses(resps)
                    if not gr.passed:
                        return self._failed(
                            t0, decision, resp,
                            errors=["Verdict failed schema validation after escalation."],
                            reason=HITLReason.GUARDRAIL_BLOCK,
                            flags=flags + gr.flags,
                        )
                    verdict = gr.sanitised
                    flags.extend(gr.flags)

                verdict = self.postprocess(verdict, state)
                confidence = self.score_confidence(verdict, state)

                self._remember(state, verdict, confidence)
                self.trace.record_tokens(
                    decision.model_id, resp.input_tokens, resp.output_tokens, resp.cost_usd
                )

                span.attributes.update(
                    {
                        "tokens": resp.total_tokens,
                        "cost_usd": resp.cost_usd,
                        "confidence": confidence,
                        "model_id": decision.model_id,
                        "tier": decision.tier.value,
                    }
                )

                needs_hitl = confidence < settings.hitl_confidence_threshold
                self.bus.emit(
                    self.run_id, EventType.AGENT_COMPLETED,
                    f"{self.agent_type} completed — confidence {confidence:.3f}"
                    + (" (flagged for review)" if needs_hitl else ""),
                    agent=self.agent_type, node=state.phase,
                    level="warn" if needs_hitl else "success",
                    data={
                        "confidence": confidence,
                        "model_tier": decision.tier.value,
                        "model_id": decision.model_id,
                        "tokens": resp.total_tokens,
                        "cost_usd": resp.cost_usd,
                        "latency_ms": int((time.monotonic() - t0) * 1000),
                        "hitl_required": needs_hitl,
                    },
                )
                return AgentOutput(
                    agent_type=self.agent_type,
                    run_id=self.run_id,
                    client_id=self.client_id,
                    status=AgentStatus.COMPLETED,
                    confidence=confidence,
                    hitl_required=needs_hitl,
                    hitl_reason=HITLReason.LOW_CONFIDENCE if needs_hitl else None,
                    model_tier=decision.tier,
                    model_id=decision.model_id,
                    token_usage={
                        "input": resp.input_tokens,
                        "output": resp.output_tokens,
                        "total": resp.total_tokens,
                    },
                    cost_usd=resp.cost_usd,
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    guardrail_flags=flags,
                    payload=verdict,
                )

            except Exception as exc:
                logger.exception("[%s] agent failed: %s", self.agent_type, exc)
                self.bus.emit(self.run_id, EventType.AGENT_FAILED,
                              f"{self.agent_type} failed: {exc}",
                              agent=self.agent_type, node=state.phase, level="error",
                              data={"error": str(exc)})
                self.trace.record_event(
                    self.run_id, "agent_error",
                    {"agent_type": self.agent_type, "error": str(exc)},
                )
                return AgentOutput(
                    agent_type=self.agent_type,
                    run_id=self.run_id,
                    client_id=self.client_id,
                    status=AgentStatus.FAILED,
                    confidence=0.0,
                    hitl_required=True,
                    hitl_reason=HITLReason.MISSING_DATA,
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    errors=[str(exc)],
                    guardrail_flags=flags,
                    payload=None,
                )

    # ── Model call + validation ────────────────────────────────────────

    async def _call_validated(self, prompt: str, task: Dict[str, Any]):
        """
        One model call, parsed and schema-validated, with one escalation
        attempt (one tier up) on failure. Returns (guardrail_result,
        [responses], decision, flags).
        """
        flags: List[str] = []
        resps: List[LLMResponse] = []
        system = self._system_with_schema()
        schema = self._output_schema()
        if schema:
            task = {**task, "output_schema": {k: v for k, v in schema.items()
                                              if not k.startswith("x-")}}
        resp, decision = await self.router.call(
            agent_type=self.agent_type, prompt=prompt, system=system,
            task=task, max_tokens=self._max_tokens(),
        )
        resps.append(resp)
        gr = self._parse_and_validate(resp.text)

        if not gr.passed:
            logger.warning("[%s] schema violation; escalating one model tier", self.agent_type)
            flags.extend(gr.flags)
            for e in gr.events:
                self.trace.record_event(self.run_id, "schema_violation", e)
            resp, decision = await self.router.call(
                agent_type=self.agent_type, prompt=prompt, system=system,
                task=task, escalate=True, max_tokens=self._max_tokens(),
            )
            resps.append(resp)
            gr = self._parse_and_validate(resp.text)
        return gr, resps, decision, flags

    def _system_with_schema(self) -> str:
        """System prompt for live calls; the reply shape is enforced by
        structured outputs (see _output_schema), so no schema text is needed."""
        return self.system_prompt

    def _output_schema(self) -> Optional[Dict[str, Any]]:
        """
        Strict JSON Schema for structured outputs (output_config.format), so
        the model must return the verdict's exact shape. Without it, smaller
        models invent their own layout ("workloads" for "recommendations",
        confidence as "High") and the verdict is rejected.

        Structured outputs require additionalProperties:false on every object,
        so free-form maps (Dict[str, X]) cannot be expressed directly:
          - scalar-valued maps (e.g. assumptions) are sent as [{key, value}]
            lists and turned back into dicts before validation;
          - other maps are left out; they are totals and distributions the
            agent recomputes from the per-workload rows (merge/postprocess).
        """
        if settings.llm_provider == "mock":
            return None
        cls = type(self)
        cached = cls.__dict__.get("_strict_schema")
        if cached is None:
            cached = _strict_schema(self.verdict_schema.model_json_schema())
            cls._strict_schema = cached
        return cached

    def _restore_maps(self, raw: Any) -> Any:
        """Undo _output_schema's map handling on the top-level verdict object."""
        if not isinstance(raw, dict):
            return raw
        plan = (self._output_schema() or {}).get("x-map-fields", {})
        for name, how in plan.items():
            if how == "pairs" and isinstance(raw.get(name), list):
                raw[name] = {
                    str(p.get("key")): p.get("value")
                    for p in raw[name] if isinstance(p, dict) and "key" in p
                }
            elif how == "drop_object":
                raw.setdefault(name, {})
            elif how == "drop_array":
                raw.setdefault(name, [])
        return raw

    def _parse_and_validate(self, text: str) -> GuardrailResult:
        try:
            raw = self._extract_json(text)
        except (ValueError, json.JSONDecodeError) as exc:
            return GuardrailResult(
                passed=False,
                flags=["UNPARSEABLE_OUTPUT"],
                events=[{"kind": "unparseable_output", "agent_type": self.agent_type,
                         "error": str(exc)[:200]}],
            )
        raw = self._restore_maps(raw)
        return self.guardrails.validate_output(raw, self.verdict_schema, self.agent_type)

    def _max_tokens(self) -> Optional[int]:
        if settings.llm_provider == "mock":
            return None
        return self.max_output_tokens

    # ── Chunked execution (live providers only) ────────────────────────

    def _use_chunks(self, state: WorkflowState) -> bool:
        return (
            self.chunkable
            and settings.llm_provider != "mock"
            and len(state.workloads) > settings.llm_chunk_size
        )

    async def _run_chunks(self, state: WorkflowState, precedents: List[str]):
        """
        Send the estate to the model in chunks so every workload gets a real
        verdict, then merge the chunk verdicts into one. A failed chunk is
        reported and skipped; the merge covers the chunks that succeeded.
        """
        size = settings.llm_chunk_size
        chunks = [state.workloads[i:i + size] for i in range(0, len(state.workloads), size)]
        total = len(chunks)
        self._chunk_mode = True

        async def one(idx: int, chunk: List[Dict[str, Any]]):
            view = state.model_copy(update={"workloads": chunk})
            prompt = self.build_prompt(view, precedents) + _chunk_scope_note(chunk)
            task = self.build_task(view)
            try:
                gr, resps, decision, f = await self._call_validated(prompt, task)
            except Exception as exc:  # budget cap, API error, etc.
                logger.warning("[%s] chunk %d/%d failed: %s", self.agent_type, idx + 1, total, exc)
                return idx, None, [], None, [f"chunk {idx + 1}/{total} failed: {exc}"]
            if not gr.passed:
                return idx, None, resps, decision, f + gr.flags + [
                    f"chunk {idx + 1}/{total} failed schema validation after escalation"
                ]
            logger.info("[%s] chunk %d/%d ok (%d workloads)", self.agent_type, idx + 1, total, len(chunk))
            return idx, gr.sanitised, resps, decision, f + gr.flags

        try:
            results = await asyncio.gather(*(one(i, c) for i, c in enumerate(chunks)))
        finally:
            self._chunk_mode = False

        verdicts, all_resps, flags, errors = [], [], [], []
        decision = None
        for idx, verdict, resps, dec, f in sorted(results, key=lambda r: r[0]):
            all_resps.extend(resps)
            decision = dec or decision
            flags.extend(f)
            if verdict is None:
                errors.extend(x for x in f if x.startswith("chunk "))
            else:
                verdicts.append(verdict)

        if errors:
            self.bus.emit(self.run_id, EventType.AGENT_COMPLETED,
                          f"{self.agent_type}: {len(errors)} of {total} chunks failed",
                          agent=self.agent_type, node=state.phase, level="warn",
                          data={"errors": errors[:10]})
        if not verdicts:
            return None, all_resps, decision, flags, errors
        if decision is None:
            decision = self.router.resolve(self.agent_type)
        return self.merge_chunks(verdicts, state), all_resps, decision, flags, errors

    # ── Subclass hooks ─────────────────────────────────────────────────

    # Set True on agents whose verdict has one entry per workload; live runs
    # then send the estate in chunks and merge with merge_chunks().
    chunkable: bool = False
    # Output-token allowance for live calls (None = LLM_MAX_TOKENS).
    max_output_tokens: Optional[int] = 16000
    # True while building a prompt for one chunk; prompts may include full
    # per-workload rows only in this mode.
    _chunk_mode: bool = False

    def merge_chunks(self, verdicts: List[BaseModel], state: WorkflowState) -> BaseModel:
        raise NotImplementedError(f"{self.agent_type} is chunkable but has no merge_chunks()")

    def postprocess(self, verdict: BaseModel, state: WorkflowState) -> BaseModel:
        """Deterministic enrichment after validation. Default: unchanged."""
        return verdict

    @abstractmethod
    def build_prompt(self, state: WorkflowState, precedents: List[str]) -> str:
        ...

    def build_task(self, state: WorkflowState) -> Dict[str, Any]:
        """Structured task descriptor passed to the provider."""
        return {"agent_type": self.agent_type, "workloads": state.workloads}

    def score_confidence(self, verdict: BaseModel, state: WorkflowState) -> float:
        """Default: mean of per-item confidences when present, else 0.8."""
        data = verdict.model_dump()
        for key in ("recommendations", "assignments", "edges"):
            items = data.get(key)
            if items:
                vals = [i.get("confidence") for i in items if i.get("confidence") is not None]
                if vals:
                    return round(sum(vals) / len(vals), 4)
        return 0.8

    def memory_query(self, state: WorkflowState) -> str:
        return f"{self.agent_type} findings for {state.client_name}"

    def memory_note(self, verdict: BaseModel, confidence: float) -> str:
        return f"{self.agent_type} completed with confidence {confidence:.2f}"

    # ── Internals ──────────────────────────────────────────────────────

    def _recall(self, state: WorkflowState) -> List[str]:
        """Namespace-scoped retrieval. No cross-agent reads."""
        try:
            hits = self.memory.search(self.namespace, self.memory_query(state), k=3)
            return [h.text for h in hits if h.score > 0.25]
        except Exception as exc:
            logger.warning("[%s] memory recall failed: %s", self.agent_type, exc)
            return []

    def _remember(self, state: WorkflowState, verdict: BaseModel, confidence: float) -> None:
        try:
            self.memory.write(
                self.namespace,
                self.memory_note(verdict, confidence),
                metadata={
                    "run_id": self.run_id,
                    "agent_type": self.agent_type,
                    "confidence": confidence,
                },
            )
        except Exception as exc:
            logger.warning("[%s] memory write failed: %s", self.agent_type, exc)

    def call_tool(self, name: str, **arguments: Any) -> Any:
        result = self.tools.call(name, arguments, agent_type=self.agent_type)
        self.trace.record_tool_call(name, True)
        self.bus.emit(self.run_id, EventType.TOOL_CALLED,
                      f"{self.agent_type} called MCP tool {name}",
                      agent=self.agent_type,
                      data={"tool": name, "arguments": arguments})
        return result

    @staticmethod
    def _extract_json(text: str) -> Any:
        """Tolerant JSON extraction — models fence, prefix, and chatter."""
        text = (text or "").strip()
        if not text:
            raise ValueError("Empty model response")
        fenced = re.search(r"```(?:json)?\s*(.+?)\s*```", text, re.S)
        if fenced:
            text = fenced.group(1).strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        start = min(
            (i for i in (text.find("{"), text.find("[")) if i != -1),
            default=-1,
        )
        if start == -1:
            raise ValueError(f"No JSON found in response: {text[:180]}")
        closer = "}" if text[start] == "{" else "]"
        end = text.rfind(closer)
        if end <= start:
            raise ValueError(f"Malformed JSON in response: {text[:180]}")
        return json.loads(text[start: end + 1])

    def _failed(self, t0, decision, resp, errors, reason, flags) -> AgentOutput:
        return AgentOutput(
            agent_type=self.agent_type,
            run_id=self.run_id,
            client_id=self.client_id,
            status=AgentStatus.FAILED,
            confidence=0.0,
            hitl_required=True,
            hitl_reason=reason,
            model_tier=decision.tier if decision else ModelTier.BALANCED,
            model_id=decision.model_id if decision else "",
            token_usage={
                "input": resp.input_tokens, "output": resp.output_tokens,
                "total": resp.total_tokens,
            } if resp else {},
            cost_usd=resp.cost_usd if resp else 0.0,
            latency_ms=int((time.monotonic() - t0) * 1000),
            errors=errors,
            guardrail_flags=flags,
            payload=None,
        )
