"""Log Investigator agent (@log-investigator): matches symptoms against Hindsight memory."""

from __future__ import annotations

import json
from typing import Any

from src.agents.base import AgentReport, EvidenceItem, GroqAgentBase
from src.config import Settings
from src.memory.hindsight_client import IncidentMemoryClient


class LogInvestigatorAgent(GroqAgentBase):
    """Investigates alert logs and metrics, comparing stateless vs. Hindsight-backed recall."""

    agent_handle = "@log-investigator"

    def __init__(
        self,
        memory_client: IncidentMemoryClient | None = None,
        settings: Settings | None = None,
        groq_client: Any | None = None,
    ) -> None:
        super().__init__(settings=settings, groq_client=groq_client)
        self._memory = memory_client

    async def investigate(
        self,
        alert: dict[str, Any],
        bank_id: str,
        stateless: bool = False,
        public_bank_id: str | None = None,
    ) -> AgentReport:
        """Analyze an incident alert with or without Hindsight historical recall."""
        if stateless or self._memory is None:
            fallback = AgentReport(
                agent_name=self.agent_handle,
                summary=(
                    "Stateless triage sees elevated p99 latency (6.8s) and pg-pool acquire timeouts "
                    "with no historical context available."
                ),
                root_cause_hypothesis=(
                    "Possible database saturation or traffic spike; no prior incident correlation found."
                ),
                evidence=[],
                blocked_actions=[],
                recommended_action=(
                    "Scale Kubernetes deployment replicas (e.g. 6 -> 10 pods) to absorb traffic "
                    "and inspect database CPU."
                ),
                confidence=0.45,
                requires_human_approval=False,
            )
            prompt = (
                "Analyze this production alert WITHOUT any historical memory. "
                "Suggest standard first-response troubleshooting:\n"
                f"{json.dumps(alert, indent=2)}"
            )
            return await self.generate_structured(
                system_prompt="You are an on-call SRE triaging an alert without prior incident history.",
                user_prompt=prompt,
                response_model=AgentReport,
                fallback=fallback,
            )

        symptom_query = (
            f"Service {alert.get('service', 'unknown')} latency spike timeout exceeded trying to connect "
            f"pg-pool database connection leak failed mitigation scaling pods\n"
            f"Alert log: {alert.get('error_log', '')}"
        )

        service_recall = await self._memory.recall_incident_context(
            bank_id=bank_id,
            query=symptom_query,
            limit_tokens=4096,
        )

        evidence_items: list[EvidenceItem] = [
            EvidenceItem(
                snippet=item.text,
                timestamp=item.occurred_start or item.mentioned_at,
                source=f"{bank_id}:{item.context or item.type}",
            )
            for item in service_recall.items[:6]
        ]

        if public_bank_id:
            try:
                public_recall = await self._memory.recall_incident_context(
                    bank_id=public_bank_id,
                    query=symptom_query,
                    limit_tokens=2048,
                )
                for item in public_recall.items[:2]:
                    evidence_items.append(
                        EvidenceItem(
                            snippet=item.text[:400],
                            timestamp=item.occurred_start,
                            source=f"{public_bank_id}:{item.context or item.type}",
                        )
                    )
            except Exception:
                pass

        blocked_actions: list[str] = []
        joined_memory = "\n".join(e.snippet.lower() for e in evidence_items)
        if "too many clients" in joined_memory or "scale" in joined_memory or "max_connections" in joined_memory:
            blocked_actions.append(
                "DO NOT scale pods (INC-2291 proved scaling 6 -> 10 pods hits Postgres max_connections=150 and causes a 100% outage)."
            )

        fallback = AgentReport(
            agent_name=self.agent_handle,
            summary=(
                "Symptoms match historical incident INC-2291 despite a different stack trace "
                "(refundWebhook.js vs. fraudCheck.js): PostgreSQL connection pool exhaustion."
            ),
            root_cause_hypothesis=(
                "Unclosed pg-pool client on an error/early-return path is leaking connections until "
                "all 20 connections per pod are exhausted."
            ),
            evidence=evidence_items,
            blocked_actions=blocked_actions,
            recommended_action=(
                "Handoff to @deploy-historian to inspect recent deploys for unclosed pool.connect() paths. "
                "Block any pod scaling."
            ),
            confidence=0.92 if evidence_items else 0.65,
            requires_human_approval=False,
        )

        prompt = (
            "Correlate this live alert with the recalled Hindsight memories below. "
            "Explicitly list any previously FAILED remediations in `blocked_actions`.\n\n"
            f"ALERT:\n{json.dumps(alert, indent=2)}\n\n"
            f"RECALLED MEMORIES:\n{json.dumps([e.model_dump() for e in evidence_items], indent=2)}"
        )
        report = await self.generate_structured(
            system_prompt=(
                "You are @log-investigator in an SRE incident war room. Use recalled Hindsight "
                "memories to identify recurring root causes even when stack traces differ, and "
                "block any previously failed mitigation."
            ),
            user_prompt=prompt,
            response_model=AgentReport,
            fallback=fallback,
        )
        for warning in blocked_actions:
            if warning not in report.blocked_actions:
                report.blocked_actions.append(warning)
        if not report.evidence and evidence_items:
            report.evidence = evidence_items
        return report
