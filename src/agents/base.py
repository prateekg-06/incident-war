"""Resilient Groq LLM agent base with structured JSON retries and safe fallbacks."""

from __future__ import annotations

import json
import re
from typing import Any, TypeVar

from groq import AsyncGroq
from pydantic import BaseModel, Field, ValidationError

from src.config import Settings, get_settings

T = TypeVar("T", bound=BaseModel)

CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class EvidenceItem(BaseModel):
    """Single memory or artifact citation backing an agent conclusion."""

    snippet: str
    timestamp: str | None = None
    source: str = ""


class AgentReport(BaseModel):
    """Standard structured output returned by every specialist War Room agent."""

    agent_name: str
    summary: str
    root_cause_hypothesis: str
    evidence: list[EvidenceItem] = Field(default_factory=list)
    blocked_actions: list[str] = Field(default_factory=list)
    recommended_action: str
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    requires_human_approval: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


class GroqAgentBase:
    """Base helper for Groq-backed agents with 3-attempt JSON/tool validation retries."""

    def __init__(
        self,
        settings: Settings | None = None,
        groq_client: Any | None = None,
        max_attempts: int = 3,
    ) -> None:
        self._settings = settings or get_settings()
        self._max_attempts = max_attempts
        if groq_client is not None:
            self._groq = groq_client
        elif self._settings.groq_api_key.strip():
            self._groq = AsyncGroq(api_key=self._settings.groq_api_key.strip())
        else:
            self._groq = None

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        fallback: T,
    ) -> T:
        """Call Groq up to `max_attempts` times, feeding parse errors back for self-repair."""
        if self._groq is None:
            return fallback

        schema_hint = json.dumps(response_model.model_json_schema(), indent=2)
        messages: list[dict[str, str]] = [
            {
                "role": "system",
                "content": (
                    f"{system_prompt}\n\n"
                    "Respond ONLY with valid JSON matching this schema:\n"
                    f"{schema_hint}"
                ),
            },
            {"role": "user", "content": user_prompt},
        ]

        last_error = ""
        for attempt in range(1, self._max_attempts + 1):
            try:
                completion = await self._groq.chat.completions.create(
                    model=self._settings.groq_model,
                    messages=messages,
                    temperature=0.1,
                    response_format={"type": "json_object"},
                )
                raw_content = completion.choices[0].message.content or ""
                cleaned = _strip_json_fences(raw_content)
                data = json.loads(cleaned)
                return response_model.model_validate(data)
            except (json.JSONDecodeError, ValidationError) as err:
                last_error = str(err)
                messages.append(
                    {
                        "role": "assistant",
                        "content": raw_content if "raw_content" in locals() else "",
                    }
                )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Attempt {attempt} failed JSON/schema validation: {last_error}. "
                            "Return ONLY corrected valid JSON matching the schema."
                        ),
                    }
                )
            except Exception as err:
                last_error = str(err)
                if attempt == self._max_attempts:
                    break

        return fallback
