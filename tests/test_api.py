"""FastAPI endpoint tests using TestClient and mocked memory/orchestrator dependencies."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from src.api.server import create_app
from src.config import Settings
from src.memory.hindsight_client import IncidentMemoryClient, MemoryOverview, RecallBundle, RecalledMemory, ReflectBundle
from src.warroom.orchestrator import WarRoomOrchestrator

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _build_test_client() -> tuple[TestClient, AsyncMock]:
    mock_hs = AsyncMock()
    mock_hs.alist_mental_models.return_value = SimpleNamespace(
        items=[SimpleNamespace(id="service-reliability-profile", name="Profile", content="Pool leak risk")]
    )
    mock_hs.alist_directives.return_value = SimpleNamespace(
        items=[SimpleNamespace(name="block-failed-remediations", content="Block scaling", priority=10)]
    )
    mock_hs.arecall.return_value = SimpleNamespace(
        results=[
            SimpleNamespace(
                id="mem-1",
                text="INC-2291: scaling pods 6->10 caused FATAL: sorry, too many clients already; GITHUB_TOKEN=[REDACTED:github_token]",
                type="experience",
                context="runbook-outcome",
                occurred_start="2026-08-14T21:15:00Z",
                mentioned_at=None,
                proof_count=2,
                metadata={"incident_id": "INC-2291"},
            )
        ],
        entities={},
    )
    mock_hs.areflect.return_value = SimpleNamespace(
        text="Rollback v4.18.0 and do not scale pods.",
        based_on=[{"text": "INC-2291"}],
        structured_output=None,
    )

    cfg = Settings()
    mem = IncidentMemoryClient(settings=cfg, client=mock_hs)
    orch = WarRoomOrchestrator(memory_client=mem, settings=cfg)
    app = create_app(settings=cfg, memory_client=mem, orchestrator=orch)
    return TestClient(app), mock_hs


def test_health_and_root_html():
    """Verify GET / and GET /health return 200 with expected configuration fields."""
    client, _ = _build_test_client()

    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert "Incident War Room" in root_resp.text

    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    data = health_resp.json()
    assert data["status"] == "ok"
    assert data["service_bank_id"] == "svc-payments-api"


def test_seed_demo_endpoint():
    """Verify POST /api/seed?mode=demo seeds 19 INC-2291 records."""
    client, mock_hs = _build_test_client()
    resp = client.post("/api/seed?mode=demo")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["mode"] == "demo"
    assert payload["demo"]["retained_count"] == 19
    assert mock_hs.aretain.await_count == 19


def test_stateless_vs_hindsight_triage_and_approve_flow():
    """Verify /api/triage/stateless, /api/triage/hindsight, /api/approve, and /api/memory."""
    client, mock_hs = _build_test_client()

    stateless_resp = client.post("/api/triage/stateless")
    assert stateless_resp.status_code == 200
    assert stateless_resp.json()["mode"] == "stateless"
    assert stateless_resp.json()["blocked_actions"] == []

    hindsight_resp = client.post("/api/triage/hindsight")
    assert hindsight_resp.status_code == 200
    hs_data = hindsight_resp.json()
    assert hs_data["mode"] == "hindsight"
    assert hs_data["status"] == "awaiting_approval"
    assert any("DO NOT scale pods" in b for b in hs_data["blocked_actions"])

    approve_resp = client.post("/api/approve", json={"incident_id": "INC-2409", "approved_by": "priya.sre"})
    assert approve_resp.status_code == 200
    assert approve_resp.json()["status"] == "resolved"
    assert approve_resp.json()["retained_to_hindsight"] is True
    assert mock_hs.aretain.await_count == 2

    mem_resp = client.get("/api/memory/svc-payments-api")
    assert mem_resp.status_code == 200
    mem_data = mem_resp.json()
    assert len(mem_data["redacted_proofs"]) == 1
    assert "[REDACTED:github_token]" in mem_data["redacted_proofs"][0]


def test_real_repo_triage_endpoint_and_validation_error():
    """Verify /api/triage/real-repo reads local repo and returns 400 on invalid repo slug."""
    client, _ = _build_test_client()

    ok_resp = client.post(
        "/api/triage/real-repo",
        json={"repo": str(PROJECT_ROOT), "symptom": "Connection pool timeout after commit"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["mode"] == "hindsight"

    bad_resp = client.post(
        "/api/triage/real-repo",
        json={"repo": "not-a-valid-slug", "symptom": "Timeout"},
    )
    assert bad_resp.status_code == 400
