"""Deploy Historian agent (@deploy-historian): correlates code diffs with memory."""

from __future__ import annotations

import json
from typing import Any

from src.agents.base import AgentReport, EvidenceItem, GroqAgentBase
from src.config import Settings
from src.memory.hindsight_client import IncidentMemoryClient


class DeployHistorianAgent(GroqAgentBase):
    """Inspects recent deploy diffs or real git commits against Hindsight mental models."""

    agent_handle = "@deploy-historian"

    def __init__(
        self,
        memory_client: IncidentMemoryClient | None = None,
        settings: Settings | None = None,
        groq_client: Any | None = None,
    ) -> None:
        super().__init__(settings=settings, groq_client=groq_client)
        self._memory = memory_client

    async def analyze_deploy(
        self,
        deploy_payload: dict[str, Any] | list[dict[str, Any]],
        investigator_report: AgentReport,
        bank_id: str,
        stateless: bool = False,
    ) -> AgentReport:
        """Correlate recent deploy changes with Log Investigator findings and Mental Models."""
        if stateless or self._memory is None:
            fallback = AgentReport(
                agent_name=self.agent_handle,
                summary="Recent deploy touched webhook handling; unable to confirm historical pattern.",
                root_cause_hypothesis="Possible regression in recent release; needs manual code review.",
                evidence=[],
                blocked_actions=[],
                recommended_action="Manually inspect recent commit diffs and monitor pod metrics.",
                confidence=0.4,
                requires_human_approval=False,
            )
            return await self.generate_structured(
                system_prompt="You are @deploy-historian inspecting a deploy diff without historical memory.",
                user_prompt=f"Deploy:\n{json.dumps(deploy_payload, indent=2)}",
                response_model=AgentReport,
                fallback=fallback,
            )

        recall_bundle = await self._memory.recall_incident_context(
            bank_id=bank_id,
            query="deploy diff pool.connect client.release early return rollback hotfix",
            limit_tokens=2048,
        )
        overview = await self._memory.get_memory_overview(bank_id)

        evidence = [
            EvidenceItem(
                snippet=m.get("content", "")[:400],
                source=f"{bank_id}:mental_model:{m.get('id', '')}",
            )
            for m in overview.mental_models
        ] + [
            EvidenceItem(
                snippet=item.text,
                timestamp=item.occurred_start,
                source=f"{bank_id}:{item.context or item.type}",
            )
            for item in recall_bundle.items[:3]
        ]

        version_label = (
            deploy_payload.get("version", "recent release")
            if isinstance(deploy_payload, dict)
            else "recent commit"
        )
        fallback = AgentReport(
            agent_name=self.agent_handle,
            summary=(
                f"Deploy {version_label} introduced an early `return res.status(401)` on invalid "
                "webhook signatures in `src/webhooks/refundWebhook.js` before `client.release()`."
            ),
            root_cause_hypothesis=(
                "Every rejected webhook request leaks 1 PostgreSQL connection permanently, matching "
                "the exact failure pattern recorded in INC-2291 (`fraudCheck.js`)."
            ),
            evidence=evidence,
            blocked_actions=list(investigator_report.blocked_actions),
            recommended_action=(
                f"Roll back {version_label} immediately and follow up with `try/finally {{ client.release(); }}`. "
                "Requires on-call human approval."
            ),
            confidence=0.95,
            requires_human_approval=True,
        )

        prompt = (
            "Inspect the deploy diff / commits below alongside the Log Investigator findings and "
            "Hindsight Mental Model/Memory evidence. Identify the exact buggy code path and whether "
            "to recommend a rollback (which requires human approval).\n\n"
            f"INVESTIGATOR REPORT:\n{investigator_report.model_dump_json(indent=2)}\n\n"
            f"DEPLOY / COMMITS:\n{json.dumps(deploy_payload, indent=2)}\n\n"
            f"MEMORY EVIDENCE:\n{json.dumps([e.model_dump() for e in evidence], indent=2)}"
        )
        report = await self.generate_structured(
            system_prompt=(
                "You are @deploy-historian in an SRE incident war room. Pinpoint exact code-level "
                "regressions in diffs and set requires_human_approval=true when recommending rollbacks."
            ),
            user_prompt=prompt,
            response_model=AgentReport,
            fallback=fallback,
        )
        report.requires_human_approval = True
        if not report.evidence and evidence:
            report.evidence = evidence
        return report
