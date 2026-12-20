"""Tests for BandRoomDispatcher and WarRoomOrchestrator."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from src.config import Settings
from src.memory.hindsight_client import MemoryOverview, RecallBundle, RecalledMemory, ReflectBundle
from src.warroom.band_runner import BandRoomDispatcher
from src.warroom.orchestrator import WarRoomOrchestrator

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_mock_memory() -> AsyncMock:
    mem = AsyncMock()
    mem.recall_incident_context.return_value = RecallBundle(
        bank_id="svc-payments-api",
        query="timeout",
        items=[
            RecalledMemory(
                id="m1",
                text="INC-2291: scaling pods 6->10 caused FATAL: sorry, too many clients already (max_connections=150).",
                type="experience",
                context="runbook-outcome",
                occurred_start="2026-08-14T21:15:00Z",
            )
        ],
    )
    mem.get_memory_overview.return_value = MemoryOverview(
        bank_id="svc-payments-api",
        mental_models=[{"id": "service-reliability-profile", "content": "Pool leak risk"}],
    )
    mem.reflect_on_incident.return_value = ReflectBundle(
        bank_id="svc-payments-api",
        query="reflect",
        text="Rollback v4.18.0 and avoid scaling pods.",
        based_on=[{"text": "INC-2291"}],
    )
    return mem


@pytest.mark.asyncio
async def test_band_room_dispatcher_records_mentions_in_dry_run():
    """Verify BandRoomDispatcher formats @mentions in dry-run mode without requiring live keys."""
    dispatcher = BandRoomDispatcher(settings=Settings(band_dry_run=True))
    msg = await dispatcher.post_message(
        sender="@log-investigator",
        mentions=["@deploy-historian"],
        content="Matched INC-2291",
    )
    assert msg.mode == "band-dry-run"
    assert msg.mentions == ["@deploy-historian"]
    assert len(dispatcher.transcript) == 1


@pytest.mark.asyncio
async def test_orchestrator_stateless_vs_hindsight_and_approval_writeback():
    """Verify Hindsight mode pauses for approval and writes INC-2409 back on approve."""
    mock_mem = _make_mock_memory()
    orch = WarRoomOrchestrator(memory_client=mock_mem, settings=Settings())

    alert = {
        "incident_id": "INC-2409",
        "service": "payments-api",
        "error_log": "Error: timeout exceeded at refundWebhook.js:88",
    }
    deploy = {"version": "v4.18.0", "diff": "refundWebhook.js early return"}

    stateless_res = await orch.run_triage(alert, deploy, stateless=True)
    assert stateless_res.mode == "stateless"
    assert stateless_res.status == "completed_no_guardrails"
    assert stateless_res.pending_approval is None
    assert mock_mem.recall_incident_context.await_count == 0

    hindsight_res = await orch.run_triage(alert, deploy, stateless=False)
    assert hindsight_res.mode == "hindsight"
    assert hindsight_res.status == "awaiting_approval"
    assert hindsight_res.pending_approval is not None
    assert len(hindsight_res.room_transcript) == 4
    assert any("DO NOT scale pods" in b for b in hindsight_res.blocked_actions)

    resolution = await orch.approve_and_resolve("INC-2409", approved_by="priya.sre")
    assert resolution.status == "resolved"
    assert resolution.retained_to_hindsight is True
    assert mock_mem.retain_event.await_count == 2


@pytest.mark.asyncio
async def test_orchestrator_real_repo_triage_reads_local_git():
    """Verify run_real_repo_triage pulls genuine commits from incident-war itself."""
    mock_mem = _make_mock_memory()
    orch = WarRoomOrchestrator(memory_client=mock_mem, settings=Settings())

    result = await orch.run_real_repo_triage(
        repo_or_slug=str(PROJECT_ROOT),
        symptom_query="Latency spike and timeout after latest commit",
    )
    assert result.mode == "hindsight"
    assert result.status == "awaiting_approval"
    assert len(result.room_transcript) == 4
