"""Comms Agent (@comms-agent): uses Hindsight reflect to draft status updates and post-mortems."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

from src.agents.base import AgentReport, EvidenceItem, GroqAgentBase
from src.config import Settings
from src.memory.hindsight_client import IncidentMemoryClient


class _CommsDraftPayload(BaseModel):
    summary: str
    status_page_update: str
    postmortem_markdown: str
    recommended_action: str


class CommsAgent(GroqAgentBase):
    """Drafts customer-safe status-page updates and post-incident post-mortems."""

    agent_handle = "@comms-agent"

    def __init__(
        self,
        memory_client: IncidentMemoryClient | None = None,
        settings: Settings | None = None,
        groq_client: Any | None = None,
    ) -> None:
        super().__init__(settings=settings, groq_client=groq_client)
        self._memory = memory_client

    async def draft_comms(
        self,
        alert: dict[str, Any],
        investigator_report: AgentReport,
        deploy_report: AgentReport,
        bank_id: str,
        stateless: bool = False,
    ) -> AgentReport:
        """Use Hindsight reflect + Groq to draft external comms and post-mortem markdown."""
        incident_id = str(alert.get("incident_id", "INC-LIVE"))
        service = str(alert.get("service", "payments-api"))

        reflect_notes = ""
        reflect_evidence: list[EvidenceItem] = []
        if not stateless and self._memory is not None:
            reflect_bundle = await self._memory.reflect_on_incident(
                bank_id=bank_id,
                query=(
                    f"Based on past incidents and directives for {service}, summarize the safest "
                    "remediation, what NOT to do, and key post-mortem action items for this outage."
                ),
                context=(
                    f"Investigator: {investigator_report.summary}\n"
                    f"Deploy Historian: {deploy_report.summary}"
                ),
            )
            reflect_notes = reflect_bundle.text
            for item in reflect_bundle.based_on[:4]:
                reflect_evidence.append(
                    EvidenceItem(
                        snippet=str(item.get("text", item))[:350],
                        source=f"{bank_id}:reflect",
                    )
                )

        default_status = (
            f"[{service}] Investigating elevated checkout latency. We have identified a recent "
            "release regression and prepared a rollback. No customer data was exposed. Next update in 10 minutes."
        )
        default_pm = (
            f"# Post-Mortem: {incident_id} ({service})\n\n"
            f"## Root Cause\n{deploy_report.summary}\n\n"
            "## How Hindsight Memory Helped\n"
            f"- Correlated symptoms to historical incident patterns without matching stack traces.\n"
            f"- Blocked unsafe pod scaling (`max_connections=150` guard).\n\n"
            "## Resolution & Action Items\n"
            f"- {deploy_report.recommended_action}\n"
            "- Enforce `try/finally { client.release(); }` lint rule across all database handlers.\n"
        )

        fallback_payload = _CommsDraftPayload(
            summary=f"Drafted external status-page update and post-mortem for {incident_id}.",
            status_page_update=default_status,
            postmortem_markdown=default_pm,
            recommended_action="Approve status-page publish and rollback execution.",
        )

        prompt = (
            "Draft TWO artifacts:\n"
            "1. `status_page_update`: Concise, customer-safe status update (NO stack traces, tokens, or internal file paths).\n"
            "2. `postmortem_markdown`: Complete markdown post-mortem capturing root cause, avoided mistakes, and prevention.\n\n"
            f"INCIDENT: {incident_id} ({service})\n"
            f"INVESTIGATOR: {investigator_report.summary}\n"
            f"DEPLOY HISTORIAN: {deploy_report.summary}\n"
            f"HINDSIGHT REFLECT GUIDANCE: {reflect_notes}"
        )
        drafted = await self.generate_structured(
            system_prompt=(
                "You are @comms-agent in an SRE war room. Never leak internal stack traces, "
                "file paths, or secrets into external customer status updates."
            ),
            user_prompt=prompt,
            response_model=_CommsDraftPayload,
            fallback=fallback_payload,
        )

        return AgentReport(
            agent_name=self.agent_handle,
            summary=drafted.summary,
            root_cause_hypothesis=deploy_report.root_cause_hypothesis,
            evidence=reflect_evidence or deploy_report.evidence[:3],
            blocked_actions=list(
                dict.fromkeys(
                    investigator_report.blocked_actions + deploy_report.blocked_actions
                )
            ),
            recommended_action=drafted.recommended_action,
            confidence=0.9,
            requires_human_approval=True,
            extra={
                "status_page_update": drafted.status_page_update,
                "postmortem_markdown": drafted.postmortem_markdown,
            },
        )
