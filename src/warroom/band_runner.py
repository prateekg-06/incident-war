"""Band AI Desktop integration (band-sdk + BandRoomDispatcher)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from src.config import Settings, get_settings


class RoomMessage(BaseModel):
    """Single message posted inside a Band War Room."""

    timestamp: str
    sender: str
    mentions: list[str] = Field(default_factory=list)
    content: str
    room: str = "#inc-payments-api"
    mode: str = "band-dry-run"


class BandRoomDispatcher:
    """Posts structured @mention handoffs into a Band Room, with dry-run fallback."""

    def __init__(
        self,
        settings: Settings | None = None,
        room_name: str = "#inc-payments-api",
    ) -> None:
        self._settings = settings or get_settings()
        self.room_name = room_name
        self.transcript: list[RoomMessage] = []

    @property
    def is_live_enabled(self) -> bool:
        return (
            not self._settings.band_dry_run
            and bool(self._settings.band_api_key.strip())
            and bool(self._settings.band_agent_id.strip())
        )

    async def post_message(
        self,
        sender: str,
        content: str,
        mentions: list[str] | None = None,
        room_id: str | None = None,
    ) -> RoomMessage:
        """Record a @mention room message and optionally emit via Band REST when live."""
        mode = "band-live" if self.is_live_enabled else "band-dry-run"
        msg = RoomMessage(
            timestamp=datetime.now(timezone.utc).isoformat(),
            sender=sender,
            mentions=mentions or [],
            content=content,
            room=self.room_name,
            mode=mode,
        )
        self.transcript.append(msg)

        if self.is_live_enabled and room_id:
            await self._dispatch_live_message(room_id=room_id, msg=msg)

        return msg

    async def _dispatch_live_message(self, room_id: str, msg: RoomMessage) -> None:
        """Lazy-import BandLink so restricted sandboxes never fail importing native DLLs."""
        try:
            from band import BandLink  # type: ignore

            link = BandLink(
                agent_id=self._settings.band_agent_id,
                api_key=self._settings.band_api_key,
                rest_url=self._settings.band_base_url,
            )
            mention_prefix = " ".join(msg.mentions)
            body = f"{mention_prefix} {msg.content}".strip()
            await link.send_message(room_id=room_id, content=body)
        except Exception:
            # Keep War Room resilient if Band Desktop socket/REST is temporarily unreachable
            pass


async def start_live_band_worker() -> None:
    """Launch a persistent Band Desktop LangGraph agent wired to Groq and Hindsight MCP."""
    from band import Agent  # type: ignore
    from band.adapters import LangGraphAdapter  # type: ignore
    from langchain_groq import ChatGroq
    from langgraph.checkpoint.memory import InMemorySaver

    settings = get_settings()
    if not settings.band_api_key or not settings.band_agent_id:
        raise RuntimeError(
            "BAND_API_KEY and BAND_AGENT_ID must be set to run the live Band Desktop worker."
        )
    if not settings.groq_api_key:
        raise RuntimeError("GROQ_API_KEY must be set for ChatGroq.")

    llm = ChatGroq(
        model=settings.groq_model,
        api_key=settings.groq_api_key,
        temperature=0.1,
    )
    adapter = LangGraphAdapter(
        llm=llm,
        checkpointer=InMemorySaver(),
        additional_instructions=(
            "You are part of the #inc-payments-api incident war room. "
            f"Query Hindsight memory MCP ({settings.hindsight_base_url}/mcp/{settings.service_bank_id}/) "
            "before recommending any remediation, and ALWAYS block previously failed fixes such as "
            "scaling pods during PostgreSQL connection pool saturation."
        ),
    )
    agent = Agent.create(
        adapter=adapter,
        agent_id=settings.band_agent_id,
        api_key=settings.band_api_key,
    )
    await agent.run()


if __name__ == "__main__":
    asyncio.run(start_live_band_worker())
