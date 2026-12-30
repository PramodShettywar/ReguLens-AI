"""Provider-neutral LLM access through LangChain, plus the no-LLM demo mode.

Demo mode is not a language model: `get_llm` returns None and every agent then uses its
extractive or rule-based path, which the API labels as such.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, TypeVar, get_args

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, SecretStr, ValidationError
from sqlalchemy.orm import Session

from ..config import LLMProvider, get_settings
from ..models import AppSetting

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

DEFAULT_MODELS: dict[str, str] = {
    "demo": "extractive",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-opus-5-6",
    "google": "gemini-2.5-flash",
    "ollama": "llama3.2",
}


class LLMError(Exception):
    """The provider failed or returned output that does not match the requested schema."""


class LLMConfig(BaseModel):
    provider: LLMProvider = "demo"
    model: str = ""

    @property
    def resolved_model(self) -> str:
        return self.model or DEFAULT_MODELS[self.provider]

    @property
    def label(self) -> str:
        if self.provider == "demo":
            return "Demo mode (extractive, no LLM)"
        return f"{self.provider}/{self.resolved_model}"


def load_llm_config(session: Session) -> LLMConfig:
    row = session.get(AppSetting, "llm")
    if row:
        return LLMConfig(**row.value)
    settings = get_settings()
    return LLMConfig(provider=settings.llm_provider, model=settings.llm_model)


def _key(provider: str) -> SecretStr | None:
    s = get_settings()
    return {
        "openai": s.openai_api_key,
        "anthropic": s.anthropic_api_key,
        "google": s.google_api_key,
    }.get(provider)


def provider_status() -> list[dict[str, Any]]:
    """Which providers could be used right now. Never exposes key material."""
    return [
        {
            "provider": p,
            "default_model": DEFAULT_MODELS[p],
            "configured": p in {"demo", "ollama"} or bool(_key(p) and _key(p).get_secret_value()),
            "needs_key": p not in {"demo", "ollama"},
        }
        for p in get_args(LLMProvider)
    ]


def _build(config: LLMConfig) -> BaseChatModel:
    settings = get_settings()
    model, timeout = config.resolved_model, settings.llm_timeout_seconds
    key = _key(config.provider)
    if config.provider != "ollama" and not (key and key.get_secret_value()):
        raise LLMError(f"No API key is configured for provider '{config.provider}'")
    # Sampling parameters are deliberately left at provider defaults: several current
    # models reject `temperature` outright.
    if config.provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            model_name=model, api_key=key, timeout=timeout, max_tokens_to_sample=16000, stop=None
        )
    if config.provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=model, api_key=key, timeout=timeout, base_url=settings.openai_base_url)
    if config.provider == "google":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(model=model, google_api_key=key, timeout=timeout)
    from langchain_ollama import ChatOllama

    return ChatOllama(model=model, base_url=settings.ollama_base_url, client_kwargs={"timeout": timeout})


@dataclass
class LLM:
    chat: BaseChatModel
    label: str

    def generate(self, system: str, user: str) -> str:
        try:
            reply = self.chat.invoke([SystemMessage(system), HumanMessage(user)])
        except Exception as exc:  # each SDK has its own exception hierarchy
            raise LLMError(f"{type(exc).__name__}: {str(exc)[:300]}") from exc
        text = reply.text if isinstance(reply.text, str) else reply.text()
        if not text.strip():
            reason = (reply.response_metadata or {}).get("stop_reason")
            raise LLMError(f"The model returned no text (stop reason: {reason})")
        return text

    def generate_json(self, system: str, user: str, schema: type[T]) -> T:
        """JSON-by-prompt with validation: portable across providers and local models."""
        instruction = (
            f"{system}\n\nReply with one JSON object only, no prose and no code fence, matching "
            f"this JSON Schema:\n{json.dumps(schema.model_json_schema())}"
        )
        error = ""
        for _ in range(2):
            raw = self.generate(instruction, user + error)
            try:
                return schema.model_validate(parse_json_object(raw))
            except (ValidationError, ValueError) as exc:
                log.warning("Model output failed validation: %s", str(exc)[:200])
                error = (
                    f"\n\nYour previous reply was rejected: {str(exc)[:500]}. "
                    "Return only a valid JSON object."
                )
        raise LLMError("The model did not return valid structured output")


def parse_json_object(raw: str) -> Any:
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    start = raw.find("{")
    if start < 0:
        raise ValueError("no JSON object found")
    return json.JSONDecoder().raw_decode(raw[start:])[0]


def get_llm(config: LLMConfig) -> LLM | None:
    return None if config.provider == "demo" else LLM(_build(config), config.label)
