"""
app/main.py
-----------
FastAPI application: API + static UI in one container.

Routes
    GET  /                     login page
    GET  /dashboard            single-page application
    POST /api/login            issue a session token
    POST /api/logout
    GET  /api/session

    POST /api/runs             start an assessment (optional file upload)
    GET  /api/runs             list runs
    GET  /api/runs/{id}        full result for one run
    GET  /api/runs/{id}/spans  execution trace

    GET  /api/dashboard        aggregated metrics for the UI
    GET  /api/evaluation       latest evaluation report
    GET  /api/mcp/tools        MCP tools/list
    POST /api/mcp/call         MCP tools/call
    GET  /api/memory           memory namespace statistics
    GET  /api/config           non-secret runtime configuration

    GET  /health               liveness
    GET  /ready                readiness
    GET  /metrics              Prometheus exposition
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import (
    Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse, JSONResponse, PlainTextResponse, StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.auth import (
    create_token, current_user, decode_token, verify_credentials,
    warn_if_default_credentials,
)
from core.config import settings
from core.mcp.registry import get_registry
from core.memory.store import EpisodicMemory, VectorMemory
from core.observability.eventbus import GRAPH_TOPOLOGY, EventType, get_event_bus
from core.observability.telemetry import get_trace_store
from core.output.report_compiler import generate_reports
from mra.workflow import resolve_client_name, run_mra, summarise

logging.basicConfig(
    level=settings.log_level,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="Agentic Migration Readiness Assessment — LangGraph hub-and-spoke",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],           # single-origin demo; tighten for production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory run registry. Postgres-backed history lives in the trace store.
RUNS: Dict[str, Dict[str, Any]] = {}
RUN_LOCK = asyncio.Lock()


@app.on_event("startup")
async def _startup() -> None:
    warn_if_default_credentials()
    logger.info(
        "%s ready | provider=%s | env=%s", settings.app_name,
        settings.llm_provider, settings.app_env,
    )


# ── Auth ───────────────────────────────────────────────────────────────


class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/login")
async def login(body: LoginRequest, response: Response):
    if not verify_credentials(body.username, body.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
        )
    token = create_token(body.username)
    response.set_cookie(
        "gsc_token", token, httponly=True, samesite="lax",
        max_age=settings.jwt_expiry_minutes * 60,
    )
    return {"token": token, "username": body.username,
            "expires_minutes": settings.jwt_expiry_minutes}


@app.post("/api/logout")
async def logout(response: Response):
    response.delete_cookie("gsc_token")
    return {"ok": True}


@app.get("/api/session")
async def session(user: str = Depends(current_user)):
    return {"username": user, "authenticated": True}


# ── Runs ───────────────────────────────────────────────────────────────


@app.post("/api/runs")
async def start_run(
    file: Optional[UploadFile] = File(default=None),
    client_name: str = Form(default=""),
    sheet_name: Optional[str] = Form(default=None),
    user: str = Depends(current_user),
):
    """
    Start an assessment.

    With no file the bundled GreenTech inventory is used, which is what makes
    the demo runnable with a single click.

    When ALLOW_UPLOADS=false (the EKS demo/POC deployment) this endpoint
    refuses any uploaded file, regardless of what the client sends — the
    UI hides the file input, but that is cosmetic; this check is the actual
    control. Every assessment on that deployment runs against the same
    bundled inventory, which is the point: a public demo URL should not
    let an anonymous visitor feed it arbitrary data.
    """
    if not settings.allow_uploads:
        if file is not None:
            raise HTTPException(
                status_code=403,
                detail=(
                    "Inventory uploads are disabled on this deployment. "
                    "It runs a fixed demonstration dataset only. Set "
                    "ALLOW_UPLOADS=true to enable uploads."
                ),
            )
        # Also pin the sheet to the configured default — "fixed inventory"
        # means fixed, not "any sheet in the bundled workbook."
        sheet_name = None

    source: Any = None
    filename = ""

    if file is not None:
        raw = await file.read()
        size_mb = len(raw) / (1024 * 1024)
        if size_mb > settings.max_upload_mb:
            raise HTTPException(
                status_code=413,
                detail=f"Upload is {size_mb:.1f} MB; the limit is {settings.max_upload_mb} MB.",
            )
        if not file.filename.lower().endswith((".xlsx", ".xlsm", ".csv", ".tsv")):
            raise HTTPException(
                status_code=415,
                detail="Upload an .xlsx, .xlsm, .csv, or .tsv inventory file.",
            )
        source = raw
        filename = file.filename

    # Name the run after the client whose file this is, not a form default.
    client_name = resolve_client_name(client_name, filename)

    run_id = f"run_{uuid.uuid4().hex[:8]}"
    async with RUN_LOCK:
        RUNS[run_id] = {"run_id": run_id, "status": "running", "client_name": client_name}

    try:
        state, report = await run_mra(
            source=source,
            filename=filename,
            sheet_name=sheet_name,
            client_name=client_name,
            run_id=run_id,
        )
        result = summarise(state, report)
        result["status"] = "completed"
        result["source"] = filename or "bundled GreenTech default inventory"
        result["started_by"] = user

        # Layer 6 — Report Generator. A failure here must not lose the
        # assessment: the run succeeded, only the deliverable did not build.
        bus = get_event_bus()
        try:
            artifacts = generate_reports(state, report, outdir=settings.reports_dir)
            result["reports"] = {
                k: Path(v).name for k, v in artifacts.items()
            }
            bus.emit(run_id, EventType.REPORT_GENERATED,
                     f"Report generated: {', '.join(Path(v).name for v in artifacts.values())}",
                     node="report", level="success", data=result["reports"])
        except Exception as exc:
            logger.exception("Report generation failed for %s", run_id)
            result["reports"] = {}
            result["report_error"] = str(exc)
            bus.emit(run_id, EventType.LOG, f"Report generation failed: {exc}",
                     node="report", level="error")
        async with RUN_LOCK:
            RUNS[run_id] = result
        return result

    except Exception as exc:
        logger.exception("Run %s failed", run_id)
        payload = {"run_id": run_id, "status": "failed", "error": str(exc),
                   "client_name": client_name}
        async with RUN_LOCK:
            RUNS[run_id] = payload
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/runs")
async def list_runs(user: str = Depends(current_user)):
    items = [
        {
            "run_id": r.get("run_id"),
            "status": r.get("status"),
            "client_name": r.get("client_name"),
            "workloads": r.get("workloads"),
            "duration_seconds": r.get("duration_seconds"),
            "hitl_items": r.get("hitl_items"),
            "cost_usd": r.get("total_cost_usd"),
            "gate_passed": (r.get("evaluation") or {}).get("gate_passed"),
        }
        for r in RUNS.values()
    ]
    return {"runs": list(reversed(items)), "count": len(items)}


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str, user: str = Depends(current_user)):
    r = RUNS.get(run_id)
    if not r:
        raise HTTPException(status_code=404, detail=f"No such run: {run_id}")
    return r


@app.get("/api/runs/{run_id}/spans")
async def get_spans(run_id: str, user: str = Depends(current_user)):
    return {"run_id": run_id, "spans": get_trace_store().spans(run_id)}


# ── Observability ──────────────────────────────────────────────────────


@app.get("/api/dashboard")
async def dashboard(user: str = Depends(current_user)):
    d = get_trace_store().dashboard()
    d["config"] = {
        "provider": settings.llm_provider,
        "environment": settings.app_env,
        "region": settings.aws_region,
        "guardrails_enabled": settings.guardrails_enabled,
        "hitl_threshold": settings.hitl_confidence_threshold,
    }
    return d


@app.get("/api/evaluation")
async def evaluation(user: str = Depends(current_user)):
    evals = get_trace_store().evals()
    if not evals:
        return {"available": False,
                "message": "No evaluation has run yet. Start an assessment first."}
    return {"available": True, "latest": evals[-1], "history": evals}


@app.get("/api/memory")
async def memory_stats(user: str = Depends(current_user)):
    vm = VectorMemory()
    ep = EpisodicMemory(vm)
    return {
        "namespaces": vm.stats(),
        "recent_episodes": ep.recent(10),
        "note": "Each agent reads only its own namespace. There is no cross-agent read.",
    }


# ── MCP ────────────────────────────────────────────────────────────────


@app.get("/api/mcp/tools")
async def mcp_tools(user: str = Depends(current_user)):
    r = get_registry()
    return {"tools": r.list_tools(), "telemetry": r.telemetry()}


class MCPCall(BaseModel):
    name: str
    arguments: Dict[str, Any] = {}


@app.post("/api/mcp/call")
async def mcp_call(body: MCPCall, user: str = Depends(current_user)):
    try:
        return {"name": body.name, "result": get_registry().call(body.name, body.arguments)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except TypeError as exc:
        raise HTTPException(status_code=422, detail=f"Bad arguments: {exc}")


@app.get("/api/config")
async def config(user: str = Depends(current_user)):
    """Non-secret runtime configuration. No key material is ever returned."""
    return {
        "app_name": settings.app_name,
        "environment": settings.app_env,
        "llm_provider": settings.llm_provider,
        "allow_uploads": settings.allow_uploads,
        "anthropic_key_configured": bool(settings.anthropic_api_key),
        "model_tiers": {
            "fast": settings.model_tier_fast,
            "balanced": settings.model_tier_balanced,
            "deep": settings.model_tier_deep,
        },
        "guardrails": {
            "enabled": settings.guardrails_enabled,
            "pii_masking": settings.pii_masking_enabled,
            "injection_detection": settings.injection_detection_enabled,
            "presidio": settings.use_presidio,
        },
        "thresholds": {
            "hitl_confidence": settings.hitl_confidence_threshold,
            "strategy_agreement": settings.eval_min_strategy_agreement,
            "rightsizing_accuracy": settings.eval_min_rightsizing_accuracy,
            "tco_mape": settings.eval_max_tco_mape,
        },
        "region": settings.aws_region,
        "langfuse_enabled": settings.langfuse_enabled,
    }


# ── Operational ────────────────────────────────────────────────────────


@app.get("/health")
async def health():
    return {"status": "ok", "service": settings.app_name}


@app.get("/ready")
async def ready():
    checks = {"api": True}
    try:
        VectorMemory()
        checks["memory"] = True
    except Exception:
        checks["memory"] = False
    checks["provider"] = settings.llm_provider
    checks["default_inventory"] = Path(settings.default_inventory_path).exists()
    return {"ready": all(v for v in checks.values() if isinstance(v, bool)), "checks": checks}


@app.get("/metrics")
async def metrics():
    if not settings.prometheus_enabled:
        return PlainTextResponse("prometheus disabled\n")
    try:
        from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
    except Exception:
        return PlainTextResponse("prometheus_client not installed\n", status_code=501)


# ── Live execution stream ──────────────────────────────────────────────


@app.get("/api/graph")
async def graph_topology(user: str = Depends(current_user)):
    """The LangGraph node/edge topology, so the UI can draw it before a run."""
    return GRAPH_TOPOLOGY


@app.get("/api/stream/{run_id}")
async def stream_run(run_id: str, request: Request):
    """
    Server-Sent Events for one run.

    Replays everything already emitted, then streams live. That ordering
    matters: a mock-provider run finishes in about a second, so the browser
    almost always connects after the run has started.

    Auth is via the gsc_token cookie — EventSource cannot set headers.
    """
    token = request.cookies.get("gsc_token")
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        decode_token(token)
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid session")

    bus = get_event_bus()

    async def gen():
        q = bus.subscribe(run_id)
        seen = 0
        try:
            for evt in bus.replay(run_id):
                seen = evt.seq
                yield evt.to_sse()
            yield ": replay-complete\n\n"

            while True:
                if await request.is_disconnected():
                    break
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=15.0)
                    if evt.seq > seen:
                        seen = evt.seq
                        yield evt.to_sse()
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"      # keeps proxies from closing
        finally:
            bus.unsubscribe(q, run_id)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",           # disable nginx buffering
        },
    )


@app.get("/api/events/{run_id}")
async def run_events(run_id: str, user: str = Depends(current_user)):
    """Full event history for a run — the non-streaming fallback."""
    return {"run_id": run_id, "events": get_event_bus().history(run_id)}


# ── Reports ────────────────────────────────────────────────────────────


@app.get("/api/runs/{run_id}/reports")
async def list_reports(run_id: str, user: str = Depends(current_user)):
    r = RUNS.get(run_id)
    if not r:
        raise HTTPException(status_code=404, detail=f"No such run: {run_id}")
    return {"run_id": run_id, "reports": r.get("reports", {}),
            "error": r.get("report_error")}


@app.get("/api/reports/{filename}")
async def download_report(filename: str, user: str = Depends(current_user)):
    """
    Download a generated artefact.

    The filename is resolved and confirmed to sit inside the reports
    directory before anything is served, so a crafted name cannot walk out
    of it.
    """
    reports = Path(settings.reports_dir).resolve()
    target = (reports / filename).resolve()
    if not str(target).startswith(str(reports)) or not target.is_file():
        raise HTTPException(status_code=404, detail="Report not found")
    media = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
             if target.suffix == ".xlsx" else "text/html")
    return FileResponse(target, media_type=media, filename=target.name)


# ── Static UI ──────────────────────────────────────────────────────────


@app.get("/")
async def login_page():
    return FileResponse(STATIC_DIR / "login.html")


@app.get("/dashboard")
async def dashboard_page():
    return FileResponse(STATIC_DIR / "app.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=settings.api_host, port=settings.api_port)
