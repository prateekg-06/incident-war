"""Unit and optional live tests for IncidentMemoryClient and seed_history."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import Settings
from src.memory.hindsight_client import IncidentMemoryClient
from src.memory.seed_history import seed_demo_scenario


def _make_mock_hindsight() -> AsyncMock:
    mock = AsyncMock()
    mock.alist_mental_models.return_value = SimpleNamespace(items=[])
    mock.alist_directives.return_value = SimpleNamespace(items=[])
    mock.arecall.return_value = SimpleNamespace(
        results=[
            SimpleNamespace(
                id="mem-1",
                text="GITHUB_TOKEN=[REDACTED:github_token] during INC-2291 triage",
                type="experience",
                context="slack-triage",
                occurred_start="2026-08-14T21:24:11Z",
                mentioned_at=None,
                proof_count=2,
                metadata={"incident_id": "INC-2291"},
            )
        ],
        entities={"payments-api": {"type": "service"}},
    )
    mock.areflect.return_value = SimpleNamespace(
        text="Do not scale pods; root cause matches INC-2291 connection leak.",
        based_on=[{"id": "mem-1", "text": "INC-2291"}],
        structured_output=None,
    )
    return mock


@pytest.mark.asyncio
async def test_ensure_bank_setup_enables_memory_defense_and_is_idempotent():
    """Verify Memory Defense is enabled and Mental Model / Directive creation is idempotent."""
    mock_hs = _make_mock_hindsight()
    client = IncidentMemoryClient(settings=Settings(), client=mock_hs)

    res = await client.ensure_bank_setup("svc-payments-api", "payments-api")
    assert res["memory_defense_enabled"] is True

    mock_hs.acreate_bank.assert_awaited_once()
    mock_hs.aupdate_bank_config.assert_awaited_once_with(
        "svc-payments-api",
        memory_defense={
            "enabled": True,
            "rules": [{"on": "sensitive_data", "action": "redact"}],
        },
    )
    mock_hs.acreate_mental_model.assert_awaited_once()
    mock_hs.acreate_directive.assert_awaited_once()

    # Second run when model & directive already exist should NOT recreate them
    mock_hs.alist_mental_models.return_value = SimpleNamespace(
        items=[SimpleNamespace(id="service-reliability-profile", name="Profile", content="...")]
    )
    mock_hs.alist_directives.return_value = SimpleNamespace(
        items=[SimpleNamespace(name="block-failed-remediations", content="...", priority=10)]
    )
    await client.ensure_bank_setup("svc-payments-api", "payments-api")
    assert mock_hs.acreate_mental_model.await_count == 1
    assert mock_hs.acreate_directive.await_count == 1


@pytest.mark.asyncio
async def test_recall_reflect_and_redaction_overview():
    """Verify async recall, reflect, and [REDACTED:...] detection in overview."""
    mock_hs = _make_mock_hindsight()
    mock_hs.alist_mental_models.return_value = SimpleNamespace(
        items=[SimpleNamespace(id="service-reliability-profile", name="Profile", content="Pool leaks")]
    )
    client = IncidentMemoryClient(settings=Settings(), client=mock_hs)

    recall_bundle = await client.recall_incident_context("svc-payments-api", "timeout")
    assert len(recall_bundle.items) == 1
    assert recall_bundle.items[0].redacted_markers == ["[REDACTED:github_token]"]

    reflect_bundle = await client.reflect_on_incident("svc-payments-api", "What happened?")
    assert "INC-2291" in reflect_bundle.text
    assert len(reflect_bundle.based_on) == 1

    overview = await client.get_memory_overview("svc-payments-api")
    assert len(overview.mental_models) == 1
    assert len(overview.redacted_proofs) == 1
    assert "[REDACTED:github_token]" in overview.redacted_proofs[0]


@pytest.mark.asyncio
async def test_seed_demo_scenario_retains_all_inc_2291_artifacts():
    """Verify demo seeder retains deploy, 16 Slack messages, post-mortem, and outcome."""
    mock_hs = _make_mock_hindsight()
    client = IncidentMemoryClient(settings=Settings(), client=mock_hs)

    summary = await seed_demo_scenario(client, "svc-payments-api")
    assert summary["bank_id"] == "svc-payments-api"
    # 1 deploy + 16 slack messages + 1 postmortem + 1 failed-fix outcome = 19
    assert summary["retained_count"] == 19
    assert summary["verified_recall_count"] == 1
    assert mock_hs.aretain.await_count == 19


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_hindsight_roundtrip():
    """Optional live test against a running Hindsight server (run with `pytest -m live`)."""
    client = IncidentMemoryClient(settings=Settings())
    await client.ensure_bank_setup("test-live-incident-war", "test-svc")
    await client.retain_event(
        bank_id="test-live-incident-war",
        content="Test leaked token ghp_1234567890abcdef1234567890abcdef1234 in log.",
        context="smoke-test",
    )
    overview = await client.get_memory_overview("test-live-incident-war")
    assert overview.bank_id == "test-live-incident-war"
