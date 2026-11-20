"""
mra/workflow.py
---------------
Top-level entry point. Ingest -> orchestrate -> evaluate.

CLI:
    python -m mra.workflow --client "GreenTech Infosystem Ltd"
    python -m mra.workflow --input path/to/inventory.xlsx --eval-out eval.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.config import settings
from core.evaluation.harness import EvalReport, run_evaluation
from core.guardrails.engine import GuardrailEngine
from core.ingestion.normalizer import DataNormalizer
from core.llm.router import ModelRouter
from core.memory.store import VectorMemory
from core.orchestrator.coordinator import CoordinatorAgent
from mra.agents.spokes import PLANNING_AGENTS, WAVE1_AGENTS, WAVE2_AGENTS
from mra.schemas.base import WorkflowState

logger = logging.getLogger(__name__)


DEFAULT_CLIENT_NAME = "GreenTech Infosystem Ltd"

# File-name words that describe the file rather than the client.
_FILENAME_NOISE = {
    "inventory", "inv", "workload", "workloads", "server", "servers", "data", "raw",
    "export", "extract", "template", "mra", "poc", "aws", "migration", "assessment",
    "final", "copy", "draft", "latest", "updated", "new", "cmdb", "rvtools", "list",
}


def client_name_from_filename(filename: str) -> str:
    """
    Best-effort client name from an uploaded file name, e.g.
    'Sigma_Infosystem_inventory.xlsx' -> 'Sigma Infosystem'. Returns "" when
    nothing meaningful is left (the caller then falls back).
    """
    import re

    stem = Path(str(filename or "")).name
    stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", stem)            # extension
    stem = re.sub(r"\(\d+\)", " ", stem)                         # "(1)" download suffix
    words = [w for w in re.split(r"[\s_\-.]+", stem) if w]
    kept = [
        w for w in words
        if w.lower() not in _FILENAME_NOISE
        and not re.fullmatch(r"v?\d+([a-z]{0,2})?", w.lower())  # versions, counts, dates
    ]
    # Keep the client's own capitalisation; only lift all-lowercase words.
    return " ".join(w if any(c.isupper() for c in w) else w.capitalize() for w in kept)[:80]


def resolve_client_name(client_name: Optional[str], filename: str = "") -> str:
    """
    The name to report under. An explicit name wins, except the stock
    GreenTech default sent alongside a different client's file, which is a
    form left at its default rather than a real choice.
    """
    name = (client_name or "").strip()
    from_file = client_name_from_filename(filename) if filename else ""
    if "greentech" in str(filename).lower():
        from_file = DEFAULT_CLIENT_NAME
    if name and not (
        name == DEFAULT_CLIENT_NAME and from_file and "greentech" not in filename.lower()
    ):
        return name
    return from_file or DEFAULT_CLIENT_NAME


def _default_inventory() -> Path:
    p = Path(settings.default_inventory_path)
    if p.exists():
        return p
    alt = Path(__file__).resolve().parent.parent / settings.default_inventory_path
    if alt.exists():
        return alt
    raise FileNotFoundError(
        f"Default inventory not found at {p} or {alt}. "
        "Upload an inventory or restore data/greentech_default_inventory.xlsx."
    )


async def run_mra(
    source: Any = None,
    filename: str = "",
    sheet_name: Optional[str] = None,
    client_name: Optional[str] = None,
    client_id: Optional[str] = None,
    run_id: Optional[str] = None,
    tier_overrides: Optional[Dict[str, str]] = None,
    evaluate: bool = True,
) -> Tuple[WorkflowState, Optional[EvalReport]]:
    """
    Execute one full MRA assessment.

    `source` may be a path, raw bytes, or a file-like object. When it is None
    the bundled GreenTech inventory is used, which is what makes the demo
    work with no upload. With no client name, it is taken from the file name.
    """
    client_name = resolve_client_name(client_name, filename)
    client_id = client_id or client_name.lower().replace(" ", "_").replace(".", "")[:40]
    run_id = run_id or f"run_{uuid.uuid4().hex[:8]}"
    t0 = time.monotonic()

    if source is None:
        source = str(_default_inventory())
        filename = Path(source).name
        sheet_name = sheet_name or settings.default_inventory_sheet
        logger.info("No upload supplied; using bundled inventory %s", filename)

    # ── Ingest ─────────────────────────────────────────────────────────
    normalizer = DataNormalizer()
    records, validation = normalizer.ingest(source, sheet_name=sheet_name, filename=filename)
    logger.info(
        "Ingested %d workloads from sheet '%s' (header row %d); completeness %.1f%%",
        len(records), normalizer.sheet_used, normalizer.header_row, validation.completeness_pct,
    )

    state = WorkflowState(
        run_id=run_id,
        client_id=client_id,
        client_name=client_name,
        workloads=records,
        validation=validation,
    )
    state.metadata["ingestion"] = {
        "filename": filename or "bundled_default",
        "sheet": normalizer.sheet_used,
        "header_row": normalizer.header_row,
        "columns_mapped": len(normalizer.column_mapping),
        "columns_unresolved": normalizer.unresolved,
    }

    # ── Orchestrate ────────────────────────────────────────────────────
    coordinator = CoordinatorAgent(
        client_id=client_id,
        run_id=run_id,
        wave1=WAVE1_AGENTS,
        wave2=WAVE2_AGENTS,
        planning=PLANNING_AGENTS,
        router=ModelRouter(tier_overrides=tier_overrides),
        guardrails=GuardrailEngine(),
        memory=VectorMemory(),
    )
    final = await coordinator.run(state)
    final.metadata["duration_seconds"] = round(time.monotonic() - t0, 2)

    # ── Evaluate ───────────────────────────────────────────────────────
    report = run_evaluation(final) if evaluate else None
    return final, report


def summarise(state: WorkflowState, report: Optional[EvalReport]) -> Dict[str, Any]:
    """Compact result object for the API and CLI."""
    out: Dict[str, Any] = {
        "run_id": state.run_id,
        "client_name": state.client_name,
        "phase": state.phase,
        "workloads": len(state.workloads),
        "duration_seconds": state.metadata.get("duration_seconds"),
        "completed_agents": state.completed_agents,
        "failed_agents": state.failed_agents,
        "hitl_items": len(state.hitl_queue),
        "hitl_queue": state.hitl_queue[:20],
        "total_tokens": state.total_tokens(),
        "total_cost_usd": state.total_cost_usd(),
        "provider": settings.llm_provider,
        "ingestion": state.metadata.get("ingestion", {}),
        "guardrails": {
            "pii_masked": state.metadata.get("pii_masked", 0),
            "pii_types": state.metadata.get("pii_types", {}),
            "injection_flags": state.metadata.get("injection_flags", []),
            "events": state.guardrail_events[:20],
        },
        "router": state.metadata.get("router_telemetry", {}),
        "tools": state.metadata.get("tool_telemetry", {}),
        "memory": state.metadata.get("memory_stats", {}),
        "agents": {},
        "results": {},
    }

    for name, o in state.all_outputs().items():
        out["agents"][name] = {
            "status": o.status.value,
            "confidence": o.confidence,
            "confidence_level": o.confidence_level.value,
            "hitl_required": o.hitl_required,
            "model_tier": o.model_tier.value,
            "model_id": o.model_id,
            "tokens": o.token_usage.get("total", 0),
            "cost_usd": o.cost_usd,
            "latency_ms": o.latency_ms,
            "guardrail_flags": o.guardrail_flags,
            "errors": o.errors,
        }

    rs = state.wave1_outputs.get("right_sizing")
    if rs and rs.payload:
        d = rs.payload.model_dump()
        out["results"]["right_sizing"] = {
            "onprem_vcpu_total": d["onprem_vcpu_total"],
            "aws_vcpu_total": d["aws_vcpu_total"],
            "vcpu_reduction_pct": d["vcpu_reduction_pct"],
        }

    bk = state.wave1_outputs.get("bucketing_7r")
    if bk and bk.payload:
        out["results"]["strategy_distribution"] = bk.payload.model_dump()["strategy_distribution"]

    dep = state.wave1_outputs.get("dependency_mapping")
    if dep and dep.payload:
        out["results"]["tier_distribution"] = dep.payload.model_dump()["tier_distribution"]

    tco = state.wave2_outputs.get("tco_calculation")
    if tco and tco.payload:
        d = tco.payload.model_dump()
        out["results"]["tco"] = {
            "onprem_3yr_total": d["onprem_3yr_total"],
            "aws_3yr_total": d["aws_3yr_total"],
            "savings_3yr_total": d["savings_3yr_total"],
            "savings_pct": d["savings_pct"],
            "by_strategy": d["by_strategy"],
            "assumptions": d["assumptions"],
        }

    asm = state.wave2_outputs.get("assessment")
    if asm and asm.payload:
        out["results"]["assessment"] = asm.payload.model_dump()

    gap = state.wave2_outputs.get("gap_analysis")
    if gap and gap.payload:
        out["results"]["gap_analysis"] = gap.payload.model_dump()

    plan = state.planning_outputs.get("wave_planning")
    if plan and plan.payload:
        d = plan.payload.model_dump()
        out["results"]["wave_plan"] = {
            "total_waves": d["total_waves"],
            "total_duration_months": d["total_duration_months"],
            "sequencing_violations": d["sequencing_violations"],
            "waves": [
                {k: v for k, v in w.items() if k != "workload_ids"} | {"sample_ids": w["workload_ids"][:5]}
                for w in d["waves"]
            ],
        }

    if report:
        out["evaluation"] = report.to_dict()
    return out


# ── CLI ────────────────────────────────────────────────────────────────


def _cli() -> int:
    ap = argparse.ArgumentParser(description="Run a GSaralCloud MRA assessment.")
    ap.add_argument("--input", default=None, help="Inventory file (defaults to bundled GreenTech data)")
    ap.add_argument("--sheet", default=None, help="Sheet name for Excel input")
    ap.add_argument("--client", default=None,
                    help="Client name (default: taken from the --input file name, "
                         "or GreenTech for the bundled data)")
    ap.add_argument("--out", default=None, help="Write the full result JSON here")
    ap.add_argument("--eval-out", default=None, help="Write the evaluation report JSON here")
    ap.add_argument("--no-eval", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.WARNING if args.quiet else settings.log_level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    state, report = asyncio.run(
        run_mra(
            source=args.input,
            filename=args.input or "",
            sheet_name=args.sheet,
            client_name=args.client,
            evaluate=not args.no_eval,
        )
    )
    result = summarise(state, report)

    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2, default=str))
    if args.eval_out and report:
        Path(args.eval_out).write_text(json.dumps(report.to_dict(), indent=2, default=str))

    _print_console(result, report)
    return 0 if (report is None or report.gate_passed) else 1


def _print_console(result: Dict[str, Any], report: Optional[EvalReport]) -> None:
    line = "=" * 78
    print(f"\n{line}\nGSaralCloud MRA — {result['client_name']}\n{line}")
    print(f"  run id           {result['run_id']}")
    print(f"  provider         {result['provider']}")
    print(f"  workloads        {result['workloads']}")
    print(f"  duration         {result['duration_seconds']}s")
    print(f"  agents completed {len(result['completed_agents'])}/7   failed {len(result['failed_agents'])}")
    print(f"  tokens           {result['total_tokens']:,}   cost ${result['total_cost_usd']}")
    print(f"  HITL items       {result['hitl_items']}")
    print(f"  PII masked       {result['guardrails']['pii_masked']}")

    print(f"\n{'-' * 78}\nAGENT TELEMETRY\n{'-' * 78}")
    print(f"  {'agent':<22}{'tier':<10}{'conf':>7}{'lat ms':>9}{'tokens':>9}{'cost $':>10}")
    for name, a in result["agents"].items():
        print(f"  {name:<22}{a['model_tier']:<10}{a['confidence']:>7.3f}"
              f"{a['latency_ms']:>9}{a['tokens']:>9,}{a['cost_usd']:>10.5f}")

    r = result.get("results", {})
    if "right_sizing" in r:
        d = r["right_sizing"]
        print(f"\n  right-sizing     {d['onprem_vcpu_total']:.0f} vCPU -> "
              f"{d['aws_vcpu_total']:.0f} vCPU  ({d['vcpu_reduction_pct']}% reduction)")
    if "tco" in r:
        d = r["tco"]
        print(f"  three-year TCO   ${d['onprem_3yr_total']:,.0f} -> ${d['aws_3yr_total']:,.0f}"
              f"  (saving {d['savings_pct']}%)")
    if "assessment" in r:
        d = r["assessment"]
        print(f"  CAF readiness    {d['overall_score']}/5 — {d['readiness_verdict']}")
    if "wave_plan" in r:
        d = r["wave_plan"]
        print(f"  wave plan        {d['total_waves']} waves / {d['total_duration_months']} months, "
              f"{len(d['sequencing_violations'])} violations")

    if report:
        print(f"\n{'-' * 78}\nEVALUATION\n{'-' * 78}")
        print(f"  {'metric':<34}{'score':>10}{'threshold':>12}{'n':>8}   gate")
        for m in report.metrics:
            if not m.get("gating", True):
                mark = "info"
            else:
                mark = "PASS" if m["passed"] else "FAIL"
            arrow = "<=" if m["direction"] == "lower_is_better" else ">="
            print(f"  {m['name']:<34}{m['score']:>10.4f}{arrow + str(m['threshold']):>12}"
                  f"{m['sample_size']:>8}   {mark}")
        print(f"\n  overall {report.overall_score:.4f} | "
              f"gate {'PASSED' if report.gate_passed else 'FAILED'}")
        for f in report.failures:
            print(f"    ! {f}")
    print(line + "\n")


if __name__ == "__main__":
    sys.exit(_cli())
