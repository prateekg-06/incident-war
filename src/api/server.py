"""FastAPI backend for the Multi-Agent Incident War Room."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from src.config import Settings, get_settings
from src.memory.hindsight_client import IncidentMemoryClient, MemoryOverview
from src.memory.seed_history import seed_demo_scenario, seed_public_corpus
from src.warroom.orchestrator import (
    ResolutionResult,
    TriageRunResult,
    WarRoomOrchestrator,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEMO_DIR = PROJECT_ROOT / "data" / "demo_scenario"
STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


class SeedRequest(BaseModel):
    """Payload for seeding Hindsight memory banks."""

    mode: Literal["demo", "public", "all"] = "all"


class RealRepoTriageRequest(BaseModel):
    """Payload for running triage on real git commits against public post-mortems."""

    repo: str = Field(..., min_length=1, description="Local repo path or GitHub owner/repo")
    symptom: str = Field(..., min_length=3, description="Observed production symptom or log")


class ApproveRequest(BaseModel):
    """Human-in-the-loop approval payload for rollback & post-mortem retention."""

    incident_id: str = "INC-2409"
    bank_id: str | None = None
    approved_by: str = "priya.sre"
    action_taken: str = (
        "Rolled back v4.18.0 and scheduled finally { client.release(); } fix"
    )


def _load_demo_inc_2409() -> tuple[dict[str, Any], dict[str, Any]]:
    alert = json.loads((DEMO_DIR / "inc_2409_alert.json").read_text(encoding="utf-8"))
    deploy = json.loads((DEMO_DIR / "inc_2409_deploy.json").read_text(encoding="utf-8"))
    return alert, deploy


def create_app(
    settings: Settings | None = None,
    memory_client: IncidentMemoryClient | None = None,
    orchestrator: WarRoomOrchestrator | None = None,
) -> FastAPI:
    """Create and configure the Incident War Room FastAPI application."""
    cfg = settings or get_settings()
    mem = memory_client or IncidentMemoryClient(settings=cfg)
    orch = orchestrator or WarRoomOrchestrator(memory_client=mem, settings=cfg)

    app = FastAPI(
        title="Incident War Room API",
        description="Multi-Agent Production Incident Triage powered by Hindsight Memory, Groq, and Band AI",
        version="0.1.0",
    )

    @app.get("/", include_in_schema=False)
    async def serve_index() -> FileResponse:
        if not STATIC_INDEX.exists():
            raise HTTPException(status_code=404, detail="UI index.html not found")
        return FileResponse(STATIC_INDEX)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "hindsight_base_url": cfg.hindsight_base_url,
            "hindsight_api_key_configured": bool(cfg.hindsight_api_key.strip()),
            "groq_configured": bool(cfg.groq_api_key.strip()),
            "groq_model": cfg.groq_model,
            "band_live_enabled": (
                not cfg.band_dry_run
                and bool(cfg.band_api_key.strip())
                and bool(cfg.band_agent_id.strip())
            ),
            "service_bank_id": cfg.service_bank_id,
            "public_corpus_bank_id": cfg.public_corpus_bank_id,
        }

    @app.post("/api/seed")
    async def seed_memory(
        body: SeedRequest | None = None,
        mode: Literal["demo", "public", "all"] | None = Query(default=None),
    ) -> dict[str, Any]:
        chosen_mode = mode or (body.mode if body else "all")
        result: dict[str, Any] = {"mode": chosen_mode}
        try:
            if chosen_mode in {"demo", "all"}:
                result["demo"] = await seed_demo_scenario(mem, cfg.service_bank_id)
            if chosen_mode in {"public", "all"}:
                result["public"] = await seed_public_corpus(mem, cfg.public_corpus_bank_id)
            return result
        except Exception as err:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to seed Hindsight ({cfg.hindsight_base_url}): {err}",
            ) from err

    @app.post("/api/triage/stateless", response_model=TriageRunResult)
    async def triage_stateless() -> TriageRunResult:
        alert, deploy = _load_demo_inc_2409()
        return await orch.run_triage(
            alert=alert,
            deploy=deploy,
            bank_id=cfg.service_bank_id,
            stateless=True,
        )

    @app.post("/api/triage/hindsight", response_model=TriageRunResult)
    async def triage_hindsight() -> TriageRunResult:
        alert, deploy = _load_demo_inc_2409()
        try:
            return await orch.run_triage(
                alert=alert,
                deploy=deploy,
                bank_id=cfg.service_bank_id,
                stateless=False,
                public_bank_id=cfg.public_corpus_bank_id,
            )
        except Exception as err:
            raise HTTPException(
                status_code=502,
                detail=f"Hindsight triage failed: {err}",
            ) from err

    @app.post("/api/triage/real-repo", response_model=TriageRunResult)
    async def triage_real_repo(payload: RealRepoTriageRequest) -> TriageRunResult:
        try:
            return await orch.run_real_repo_triage(
                repo_or_slug=payload.repo,
                symptom_query=payload.symptom,
                public_bank_id=cfg.public_corpus_bank_id,
            )
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        except Exception as err:
            raise HTTPException(
                status_code=502,
                detail=f"Real-repo triage failed: {err}",
            ) from err

    @app.post("/api/approve", response_model=ResolutionResult)
    async def approve_resolution(payload: ApproveRequest) -> ResolutionResult:
        try:
            return await orch.approve_and_resolve(
                incident_id=payload.incident_id,
                bank_id=payload.bank_id or cfg.service_bank_id,
                approved_by=payload.approved_by,
                action_taken=payload.action_taken,
            )
        except Exception as err:
            raise HTTPException(
                status_code=502,
                detail=f"Approval & Hindsight retention failed: {err}",
            ) from err

    @app.get("/api/memory/{bank_id}", response_model=MemoryOverview)
    async def inspect_memory(bank_id: str) -> MemoryOverview:
        try:
            return await mem.get_memory_overview(bank_id=bank_id)
        except Exception as err:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to read Hindsight bank '{bank_id}': {err}",
            ) from err

    return app


app = create_app()
