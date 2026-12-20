"""Approval-gated multi-agent incident triage orchestrator."""

from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel, Field

from src.agents.base import AgentReport
from src.agents.comms_agent import CommsAgent
from src.agents.deploy_historian import DeployHistorianAgent
from src.agents.log_investigator import LogInvestigatorAgent
from src.config import Settings, get_settings
from src.ingestion.public_datasets import fetch_repo_commits
from src.memory.hindsight_client import IncidentMemoryClient
from src.warroom.band_runner import BandRoomDispatcher, RoomMessage


class TriageRunResult(BaseModel):
    """Complete output of a stateless or Hindsight-backed triage run."""

    incident_id: str
    bank_id: str
    mode: str
    status: str
    elapsed_ms: int
    room_transcript: list[RoomMessage] = Field(default_factory=list)
    investigator_report: AgentReport
    deploy_report: AgentReport
    comms_report: AgentReport
    blocked_actions: list[str] = Field(default_factory=list)
    pending_approval: dict[str, Any] | None = None


class ResolutionResult(BaseModel):
    """Result after human approval and Hindsight post-mortem retention."""

    incident_id: str
    bank_id: str
    status: str
    approved_by: str
    action_taken: str
    retained_to_hindsight: bool
    postmortem_markdown: str
    room_transcript: list[RoomMessage] = Field(default_factory=list)


class WarRoomOrchestrator:
    """Coordinates @log-investigator, @deploy-historian, and @comms-agent in a Band Room."""

    def __init__(
        self,
        memory_client: IncidentMemoryClient | None = None,
        settings: Settings | None = None,
        groq_client: Any | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._memory = memory_client or IncidentMemoryClient(settings=self._settings)
        self._investigator = LogInvestigatorAgent(
            memory_client=self._memory,
            settings=self._settings,
            groq_client=groq_client,
        )
        self._historian = DeployHistorianAgent(
            memory_client=self._memory,
            settings=self._settings,
            groq_client=groq_client,
        )
        self._comms = CommsAgent(
            memory_client=self._memory,
            settings=self._settings,
            groq_client=groq_client,
        )
        self._pending: dict[str, TriageRunResult] = {}

    async def run_triage(
        self,
        alert: dict[str, Any],
        deploy: dict[str, Any] | list[dict[str, Any]],
        bank_id: str | None = None,
        stateless: bool = False,
        public_bank_id: str | None = None,
    ) -> TriageRunResult:
        """Run 3-agent incident triage and stop at human approval gate in Hindsight mode."""
        t0 = time.perf_counter()
        target_bank = bank_id or self._settings.service_bank_id
        incident_id = str(alert.get("incident_id", "INC-LIVE"))
        service = str(alert.get("service", "payments-api"))

        room = BandRoomDispatcher(
            settings=self._settings,
            room_name=f"#inc-{service}",
        )
        await room.post_message(
            sender="pagerduty-alert",
            mentions=["@log-investigator", "@deploy-historian"],
            content=(
                f"Alert {incident_id} fired on {service}: "
                f"{str(alert.get('error_log', '')).splitlines()[0][:180]}"
            ),
        )

        inv_report = await self._investigator.investigate(
            alert=alert,
            bank_id=target_bank,
            stateless=stateless,
            public_bank_id=None if stateless else (public_bank_id or self._settings.public_corpus_bank_id),
        )
        block_note = (
            f" BLOCKED: {'; '.join(inv_report.blocked_actions)}"
            if inv_report.blocked_actions
            else ""
        )
        await room.post_message(
            sender="@log-investigator",
            mentions=["@deploy-historian"],
            content=f"{inv_report.summary}{block_note} Next: {inv_report.recommended_action}",
        )

        deploy_report = await self._historian.analyze_deploy(
            deploy_payload=deploy,
            investigator_report=inv_report,
            bank_id=target_bank,
            stateless=stateless,
        )
        await room.post_message(
            sender="@deploy-historian",
            mentions=["@comms-agent", "@oncall-human"],
            content=f"{deploy_report.summary} Recommendation: {deploy_report.recommended_action}",
        )

        comms_report = await self._comms.draft_comms(
            alert=alert,
            investigator_report=inv_report,
            deploy_report=deploy_report,
            bank_id=target_bank,
            stateless=stateless,
        )
        await room.post_message(
            sender="@comms-agent",
            mentions=["@oncall-human"],
            content=(
                f"Drafted status update and post-mortem for {incident_id}. "
                "Awaiting @oncall-human approval before executing rollback & publishing status."
            ),
        )

        blocked = list(
            dict.fromkeys(inv_report.blocked_actions + deploy_report.blocked_actions)
        )
        elapsed_ms = int((time.perf_counter() - t0) * 1000)

        pending_approval = (
            None
            if stateless
            else {
                "incident_id": incident_id,
                "proposed_rollback": deploy_report.recommended_action,
                "status_page_preview": comms_report.extra.get("status_page_update", ""),
                "requires_human_approval": True,
            }
        )

        result = TriageRunResult(
            incident_id=incident_id,
            bank_id=target_bank,
            mode="stateless" if stateless else "hindsight",
            status="completed_no_guardrails" if stateless else "awaiting_approval",
            elapsed_ms=elapsed_ms,
            room_transcript=room.transcript,
            investigator_report=inv_report,
            deploy_report=deploy_report,
            comms_report=comms_report,
            blocked_actions=blocked,
            pending_approval=pending_approval,
        )
        if not stateless:
            self._pending[incident_id] = result
        return result

    async def approve_and_resolve(
        self,
        incident_id: str,
        bank_id: str | None = None,
        approved_by: str = "priya.sre",
        action_taken: str = "Rolled back v4.18.0 and scheduled finally { client.release(); } fix",
    ) -> ResolutionResult:
        """Execute human approval, publish status update, and retain post-mortem to Hindsight."""
        target_bank = bank_id or self._settings.service_bank_id
        pending = self._pending.get(incident_id)

        transcript = list(pending.room_transcript) if pending else []
        postmortem_md = (
            pending.comms_report.extra.get("postmortem_markdown", "")
            if pending
            else f"# Post-Mortem: {incident_id}\n\nAction taken: {action_taken}\nApproved by: {approved_by}\n"
        )

        room = BandRoomDispatcher(settings=self._settings)
        room.transcript = transcript
        await room.post_message(
            sender=f"@{approved_by}",
            mentions=["@deploy-historian", "@comms-agent"],
            content=f"APPROVED: {action_taken}. Publish status update and retain post-mortem.",
        )

        await self._memory.retain_event(
            bank_id=target_bank,
            content=postmortem_md,
            context="post-mortem",
            metadata={"incident_id": incident_id, "approved_by": approved_by, "status": "resolved"},
            tags=[incident_id, "resolved", "post-mortem"],
            document_id=f"{incident_id.lower()}-postmortem",
        )
        await self._memory.retain_event(
            bank_id=target_bank,
            content=(
                f"{incident_id} Resolution Outcome (approved by {approved_by}): "
                f"PROVEN FIX — {action_taken}. Avoided repeating pod scaling outage."
            ),
            context="runbook-outcome",
            metadata={"incident_id": incident_id, "outcome": "proven_fix"},
            tags=[incident_id, "proven-fix", "runbook-outcome"],
            document_id=f"{incident_id.lower()}-outcome",
        )

        await room.post_message(
            sender="@comms-agent",
            mentions=[],
            content=(
                f"{incident_id} resolved and retained into Hindsight bank `{target_bank}`. "
                "Observations and Mental Model will refresh automatically."
            ),
        )

        self._pending.pop(incident_id, None)
        return ResolutionResult(
            incident_id=incident_id,
            bank_id=target_bank,
            status="resolved",
            approved_by=approved_by,
            action_taken=action_taken,
            retained_to_hindsight=True,
            postmortem_markdown=postmortem_md,
            room_transcript=room.transcript,
        )

    async def run_real_repo_triage(
        self,
        repo_or_slug: str,
        symptom_query: str,
        public_bank_id: str | None = None,
    ) -> TriageRunResult:
        """Fetch real git commits from a local repo or GitHub `owner/repo` and triage against public post-mortems."""
        commits = await fetch_repo_commits(repo_or_slug, limit=5)
        alert = {
            "incident_id": f"REAL-{repo_or_slug.split('/')[-1].upper()}",
            "service": repo_or_slug,
            "error_log": symptom_query,
        }
        deploy_payload = [c.model_dump() for c in commits]
        target_bank = public_bank_id or self._settings.public_corpus_bank_id
        return await self.run_triage(
            alert=alert,
            deploy=deploy_payload,
            bank_id=target_bank,
            stateless=False,
            public_bank_id=target_bank,
        )
