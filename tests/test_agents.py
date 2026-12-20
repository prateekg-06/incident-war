"""Unit tests for GroqAgentBase retry recovery and the 3 specialist War Room agents."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.agents.base import AgentReport, GroqAgentBase
from src.agents.comms_agent import CommsAgent
from src.agents.deploy_historian import DeployHistorianAgent
from src.agents.log_investigator import LogInvestigatorAgent
from src.config import Settings
from src.memory.hindsight_client import MemoryOverview, RecallBundle, RecalledMemory, ReflectBundle


def _mock_groq_responses(payloads: list[str]) -> AsyncMock:
    mock_groq = AsyncMock()
    responses = [
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=p))])
        for p in payloads
    ]
    mock_groq.chat.completions.create = AsyncMock(side_effect=responses)
    return mock_groq


@pytest.mark.asyncio
async def test_groq_agent_base_retries_on_malformed_json():
    """Verify GroqAgentBase retries and recovers when attempt 1 returns invalid JSON."""
    valid = json.dumps(
        {
            "agent_name": "@test-agent",
            "summary": "Recovered on retry",
            "root_cause_hypothesis": "Pool leak",
            "evidence": [],
            "blocked_actions": [],
            "recommended_action": "Rollback",
            "confidence": 0.9,
            "requires_human_approval": True,
        }
    )
    mock_groq = _mock_groq_responses(["{not valid json", valid])
    base = GroqAgentBase(settings=Settings(), groq_client=mock_groq, max_attempts=3)
    fallback = AgentReport(
        agent_name="@test-agent",
        summary="Fallback",
        root_cause_hypothesis="Fallback",
        recommended_action="Fallback",
    )

    result = await base.generate_structured("sys", "user", AgentReport, fallback)
    assert result.summary == "Recovered on retry"
    assert mock_groq.chat.completions.create.await_count == 2


@pytest.mark.asyncio
async def test_groq_agent_base_returns_fallback_after_exhausting_retries():
    """Verify GroqAgentBase safely returns fallback when all retries fail."""
    mock_groq = _mock_groq_responses(["bad-1", "bad-2", "bad-3"])
    base = GroqAgentBase(settings=Settings(), groq_client=mock_groq, max_attempts=3)
    fallback = AgentReport(
        agent_name="@test-agent",
        summary="Safe fallback",
        root_cause_hypothesis="Unknown",
        recommended_action="Manual review",
    )

    result = await base.generate_structured("sys", "user", AgentReport, fallback)
    assert result.summary == "Safe fallback"
    assert mock_groq.chat.completions.create.await_count == 3


@pytest.mark.asyncio
async def test_log_investigator_stateless_vs_hindsight():
    """Verify stateless mode skips Hindsight while memory mode blocks pod scaling."""
    mock_memory = AsyncMock()
    mock_memory.recall_incident_context.return_value = RecallBundle(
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
    alert = {
        "incident_id": "INC-2409",
        "service": "payments-api",
        "error_log": "Error: timeout exceeded at refundWebhook.js:88",
    }

    agent = LogInvestigatorAgent(memory_client=mock_memory, settings=Settings())

    stateless_report = await agent.investigate(alert, "svc-payments-api", stateless=True)
    assert mock_memory.recall_incident_context.await_count == 0
    assert stateless_report.blocked_actions == []

    hindsight_report = await agent.investigate(alert, "svc-payments-api", stateless=False)
    assert mock_memory.recall_incident_context.await_count == 1
    assert any("DO NOT scale pods" in b for b in hindsight_report.blocked_actions)
    assert len(hindsight_report.evidence) == 1


@pytest.mark.asyncio
async def test_deploy_historian_and_comms_agent_pipeline():
    """Verify DeployHistorian requires approval and CommsAgent generates status + post-mortem."""
    mock_memory = AsyncMock()
    mock_memory.recall_incident_context.return_value = RecallBundle(
        bank_id="svc-payments-api",
        query="deploy",
        items=[RecalledMemory(id="m2", text="INC-2291 missing client.release()", type="world")],
    )
    mock_memory.get_memory_overview.return_value = MemoryOverview(
        bank_id="svc-payments-api",
        mental_models=[{"id": "service-reliability-profile", "content": "Pool leak risk"}],
    )
    mock_memory.reflect_on_incident.return_value = ReflectBundle(
        bank_id="svc-payments-api",
        query="comms",
        text="Recommend rollback of v4.18.0 and keep pods at 6.",
        based_on=[{"text": "INC-2291 runbook outcome"}],
    )

    alert = {"incident_id": "INC-2409", "service": "payments-api"}
    deploy = {"version": "v4.18.0", "diff": "refundWebhook.js early return"}
    inv_report = AgentReport(
        agent_name="@log-investigator",
        summary="Pool exhausted",
        root_cause_hypothesis="Unclosed pg client",
        blocked_actions=["DO NOT scale pods"],
        recommended_action="Check deploy",
    )

    historian = DeployHistorianAgent(memory_client=mock_memory, settings=Settings())
    deploy_report = await historian.analyze_deploy(deploy, inv_report, "svc-payments-api")
    assert deploy_report.requires_human_approval is True
    assert "refundWebhook.js" in deploy_report.summary

    comms = CommsAgent(memory_client=mock_memory, settings=Settings())
    comms_report = await comms.draft_comms(alert, inv_report, deploy_report, "svc-payments-api")
    assert comms_report.requires_human_approval is True
    assert "status_page_update" in comms_report.extra
    assert "postmortem_markdown" in comms_report.extra
    assert "INC-2409" in comms_report.extra["postmortem_markdown"]
