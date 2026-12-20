"""Async Hindsight memory wrapper with Memory Defense, Mental Models, and Directives."""

from __future__ import annotations

import re
from typing import Any

from hindsight_client import Hindsight
from pydantic import BaseModel, Field

from src.config import Settings, get_settings

REDACTED_MARKER_RE = re.compile(r"\[REDACTED:[a-z0-9_]+\]")


class RecalledMemory(BaseModel):
    """Normalized memory unit returned from Hindsight recall."""

    id: str = ""
    text: str
    type: str = "world"
    context: str | None = None
    occurred_start: str | None = None
    mentioned_at: str | None = None
    proof_count: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    redacted_markers: list[str] = Field(default_factory=list)


class RecallBundle(BaseModel):
    """Structured recall payload returned to agents and UI."""

    bank_id: str
    query: str
    items: list[RecalledMemory] = Field(default_factory=list)
    entities: dict[str, Any] = Field(default_factory=dict)


class ReflectBundle(BaseModel):
    """Structured reflect payload returned to agents and UI."""

    bank_id: str
    query: str
    text: str
    based_on: list[dict[str, Any]] = Field(default_factory=list)
    structured_output: Any | None = None


class MemoryOverview(BaseModel):
    """Snapshot of a bank's mental models, directives, memories, and redacted secrets."""

    bank_id: str
    mental_models: list[dict[str, Any]] = Field(default_factory=list)
    directives: list[dict[str, Any]] = Field(default_factory=list)
    memories: list[RecalledMemory] = Field(default_factory=list)
    redacted_proofs: list[str] = Field(default_factory=list)


def _stringify_dt(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _to_recalled_memory(item: Any) -> RecalledMemory:
    text = str(getattr(item, "text", "") or "")
    markers = REDACTED_MARKER_RE.findall(text)
    raw_meta = getattr(item, "metadata", None) or {}
    return RecalledMemory(
        id=str(getattr(item, "id", "") or ""),
        text=text,
        type=str(getattr(item, "type", "world") or "world"),
        context=getattr(item, "context", None),
        occurred_start=_stringify_dt(getattr(item, "occurred_start", None)),
        mentioned_at=_stringify_dt(getattr(item, "mentioned_at", None)),
        proof_count=getattr(item, "proof_count", None),
        metadata=dict(raw_meta) if isinstance(raw_meta, dict) else {},
        redacted_markers=markers,
    )


class IncidentMemoryClient:
    """Async wrapper around Hindsight tailored for production incident triage.

    Uses only async Hindsight client methods (`aretain`, `arecall`, `areflect`, etc.)
    so calls never conflict with FastAPI's running asyncio event loop.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        client: Any | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        if client is not None:
            self._client = client
        else:
            api_key = self._settings.hindsight_api_key.strip() or None
            self._client = Hindsight(
                base_url=self._settings.hindsight_base_url,
                api_key=api_key,
            )

    async def ensure_bank_setup(
        self,
        bank_id: str,
        service_name: str,
    ) -> dict[str, Any]:
        """Create/configure a bank with 4-way retrieval, Memory Defense, Mental Model, and Directive."""
        await self._client.acreate_bank(
            bank_id=bank_id,
            name=service_name,
            retain_mission=(
                "Extract incident symptoms, root causes, code files, commit versions, "
                "database/resource limits, successful fixes, and failed remediations."
            ),
            observations_mission=(
                "Consolidate recurring root causes, proven runbook steps, and failed "
                "mitigations that worsened outages, citing proof counts and incident IDs."
            ),
            reflect_mission=(
                "Provide actionable SRE triage guidance grounded in past incident evidence "
                "and explicitly warn against repeating previously failed remediations."
            ),
            enable_observations=True,
            enable_text_search=True,
            enable_temporal_retrieval=True,
            enable_graph_retrieval=True,
            enable_reranking=True,
        )

        # Memory Defense is disabled by default on Hindsight banks; enable redaction explicitly.
        await self._client.aupdate_bank_config(
            bank_id,
            memory_defense={
                "enabled": True,
                "rules": [{"on": "sensitive_data", "action": "redact"}],
            },
        )

        mental_model_id = "service-reliability-profile"
        existing_models = await self._client.alist_mental_models(
            bank_id=bank_id, detail="basic"
        )
        model_items = getattr(existing_models, "items", None) or []
        if not any(getattr(m, "id", None) == mental_model_id for m in model_items):
            await self._client.acreate_mental_model(
                bank_id=bank_id,
                id=mental_model_id,
                name=f"{service_name} Reliability & Known Failure Modes",
                source_query=(
                    "Summarize recurring root causes, fragile code paths, proven fixes, "
                    "and any remediations that previously failed or worsened outages."
                ),
                trigger={"refresh_after_consolidation": True},
            )

        directive_name = "block-failed-remediations"
        existing_directives = await self._client.alist_directives(bank_id=bank_id)
        directive_items = getattr(existing_directives, "items", None) or []
        if not any(getattr(d, "name", None) == directive_name for d in directive_items):
            await self._client.acreate_directive(
                bank_id=bank_id,
                name=directive_name,
                content=(
                    "Always warn against repeating any remediation step that previously "
                    "failed or caused an outage (such as scaling pods when DB connections "
                    "are near max_connections)."
                ),
                priority=10,
                is_active=True,
            )

        return {
            "bank_id": bank_id,
            "memory_defense_enabled": True,
            "mental_model_id": mental_model_id,
            "directive_name": directive_name,
        }

    async def retain_event(
        self,
        bank_id: str,
        content: str,
        context: str,
        timestamp: str | None = None,
        metadata: dict[str, str] | None = None,
        tags: list[str] | None = None,
        document_id: str | None = None,
    ) -> Any:
        """Store an operational incident artifact in Hindsight."""
        return await self._client.aretain(
            bank_id=bank_id,
            content=content,
            timestamp=timestamp,
            context=context,
            document_id=document_id,
            metadata=metadata,
            tags=tags,
        )

    async def recall_incident_context(
        self,
        bank_id: str,
        query: str,
        limit_tokens: int = 4096,
        types: list[str] | None = None,
    ) -> RecallBundle:
        """Run 4-way hybrid recall (semantic + BM25 + graph + temporal) with observations."""
        resp = await self._client.arecall(
            bank_id=bank_id,
            query=query,
            types=types,
            max_tokens=limit_tokens,
            budget="high",
            include_entities=True,
            include_source_facts=True,
            prefer_observations=True,
        )
        raw_results = getattr(resp, "results", None) or []
        entities = getattr(resp, "entities", None) or {}
        return RecallBundle(
            bank_id=bank_id,
            query=query,
            items=[_to_recalled_memory(r) for r in raw_results],
            entities=dict(entities) if isinstance(entities, dict) else {},
        )

    async def reflect_on_incident(
        self,
        bank_id: str,
        query: str,
        context: str | None = None,
        response_schema: dict[str, Any] | None = None,
        apply_all_directives: bool = True,
    ) -> ReflectBundle:
        """Generate directive-aware reasoning across facts, observations, and mental models."""
        resp = await self._client.areflect(
            bank_id=bank_id,
            query=query,
            budget="mid",
            context=context,
            response_schema=response_schema,
            include_facts=True,
            apply_all_directives=apply_all_directives,
        )
        raw_based_on = getattr(resp, "based_on", None) or []
        based_on_list: list[dict[str, Any]] = []
        for entry in raw_based_on:
            if isinstance(entry, dict):
                based_on_list.append(entry)
            elif hasattr(entry, "model_dump"):
                based_on_list.append(entry.model_dump())
            else:
                based_on_list.append({"text": str(entry)})

        return ReflectBundle(
            bank_id=bank_id,
            query=query,
            text=str(getattr(resp, "text", "") or ""),
            based_on=based_on_list,
            structured_output=getattr(resp, "structured_output", None),
        )

    async def get_memory_overview(self, bank_id: str) -> MemoryOverview:
        """Inspect mental models, directives, stored memories, and redacted secret proof."""
        models_resp = await self._client.alist_mental_models(
            bank_id=bank_id, detail="content"
        )
        model_items = getattr(models_resp, "items", None) or []
        mental_models = [
            {
                "id": getattr(m, "id", ""),
                "name": getattr(m, "name", ""),
                "content": getattr(m, "content", None) or "(consolidating...)",
            }
            for m in model_items
        ]

        directives_resp = await self._client.alist_directives(bank_id=bank_id)
        directive_items = getattr(directives_resp, "items", None) or []
        directives = [
            {
                "name": getattr(d, "name", ""),
                "content": getattr(d, "content", ""),
                "priority": getattr(d, "priority", 0),
            }
            for d in directive_items
        ]

        recall_bundle = await self.recall_incident_context(
            bank_id=bank_id,
            query=(
                "incident root cause connection pool failed mitigation scaling pods "
                "runbook postmortem token"
            ),
            types=["observation", "world", "experience"],
            limit_tokens=4096,
        )

        redacted_proofs: list[str] = []
        for item in recall_bundle.items:
            if item.redacted_markers:
                redacted_proofs.append(item.text)

        return MemoryOverview(
            bank_id=bank_id,
            mental_models=mental_models,
            directives=directives,
            memories=recall_bundle.items,
            redacted_proofs=redacted_proofs,
        )
