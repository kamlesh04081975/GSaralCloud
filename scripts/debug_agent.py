"""
scripts/debug_agent.py
----------------------
Run ONE agent in isolation, with a breakpoint-friendly call stack.

The full pipeline runs seven agents across three graph nodes, which makes
stepping through a single agent's logic in a debugger tedious — you land in
`asyncio.gather` and lose the thread. This harness ingests the inventory,
builds the minimum state that agent needs, and calls it directly.

In VS Code: pick "🔍 Debug a single agent" from the Run panel, set a
breakpoint anywhere in the agent, and press F5.

Change AGENT below to whichever agent you want to inspect.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config import settings                       # noqa: E402
from core.guardrails.engine import GuardrailEngine     # noqa: E402
from core.ingestion.normalizer import DataNormalizer   # noqa: E402
from core.llm.router import ModelRouter                # noqa: E402
from core.memory.store import VectorMemory             # noqa: E402
from mra.agents.spokes import (                        # noqa: E402
    AssessmentAgent, BucketingAgent, DependencyAgent, GapAnalysisAgent,
    RightSizingAgent, TCOAgent, WavePlanningAgent,
)
from mra.schemas.base import WorkflowState             # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(name)s: %(message)s")

# ── Choose the agent to debug ──────────────────────────────────────────
AGENT = RightSizingAgent
#   RightSizingAgent | DependencyAgent | BucketingAgent      (Wave 1)
#   TCOAgent | AssessmentAgent | GapAnalysisAgent            (Wave 2 — needs Wave 1)
#   WavePlanningAgent                                        (needs Wave 1 + 2)

WAVE1 = {RightSizingAgent, DependencyAgent, BucketingAgent}
WAVE2 = {TCOAgent, AssessmentAgent, GapAnalysisAgent}

# Trim the estate so a debug loop is fast. Set to None for the full 488.
SAMPLE_SIZE = 40


async def main() -> None:
    inv = ROOT / settings.default_inventory_path
    records, validation = DataNormalizer().ingest(
        str(inv), sheet_name=settings.default_inventory_sheet
    )
    if SAMPLE_SIZE:
        records = records[:SAMPLE_SIZE]

    print(f"\nIngested {len(records)} workloads "
          f"(completeness {validation.completeness_pct}%)\n")

    state = WorkflowState(
        client_id="debug_client",
        client_name="Debug Client",
        workloads=records,
        validation=validation,
    )

    router = ModelRouter()
    guards = GuardrailEngine()
    memory = VectorMemory()

    def build(cls):
        return cls(client_id=state.client_id, run_id=state.run_id,
                   router=router, guardrails=guards, memory=memory)

    # Satisfy the chosen agent's upstream dependencies so it receives the
    # same state it would see inside the real graph.
    if AGENT not in WAVE1:
        state.phase = "wave1"
        for cls in (RightSizingAgent, DependencyAgent, BucketingAgent):
            out = await build(cls).run(state)
            state.wave1_outputs[out.agent_type] = out
        print("Wave 1 prerequisites satisfied:", list(state.wave1_outputs))

    if AGENT is WavePlanningAgent:
        state.phase = "wave2"
        out = await build(TCOAgent).run(state)
        state.wave2_outputs[out.agent_type] = out
        print("Wave 2 prerequisite (TCO) satisfied")

    state.phase = ("wave1" if AGENT in WAVE1 else
                   "wave2" if AGENT in WAVE2 else "planning")

    print(f"\n{'=' * 70}\nRunning {AGENT.__name__}\n{'=' * 70}")
    # ── Put your breakpoint on the next line ──────────────────────────
    output = await build(AGENT).run(state)

    print(f"\nstatus      {output.status.value}")
    print(f"confidence  {output.confidence}")
    print(f"model       {output.model_id} ({output.model_tier.value})")
    print(f"latency     {output.latency_ms} ms")
    print(f"tokens      {output.token_usage}")
    if output.errors:
        print(f"errors      {output.errors}")

    if output.payload is not None:
        data = output.payload.model_dump()
        print(f"\nverdict schema: {type(output.payload).__name__}")
        preview = json.dumps(data, indent=2, default=str)
        print(preview[:2500] + ("\n... (truncated)" if len(preview) > 2500 else ""))


if __name__ == "__main__":
    asyncio.run(main())
