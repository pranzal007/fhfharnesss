"""Claude client. Uses forced tool-use so every response is schema-valid JSON (no fence stripping
or brittle parsing), and streaming so long generations don't hit request timeouts."""
from __future__ import annotations

import logging
from typing import Any, Protocol

from .config import Settings

log = logging.getLogger("qa_harness.llm")


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    def call_tool(self, system: str, user: str, tool_name: str, tool_description: str,
                  schema: dict[str, Any], max_tokens: int | None = None) -> dict[str, Any]: ...


class ClaudeClient:
    def __init__(self, settings: Settings):
        if not settings.anthropic_api_key:
            raise LLMError("ANTHROPIC_API_KEY is not set in .env")
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover
            raise LLMError("The 'anthropic' package is missing - run: pip install -r requirements.txt") from exc
        kwargs: dict[str, Any] = {"api_key": settings.anthropic_api_key, "max_retries": 3}
        if settings.ssl_ca_bundle and hasattr(anthropic, "DefaultHttpxClient"):
            kwargs["http_client"] = anthropic.DefaultHttpxClient(verify=settings.ssl_ca_bundle)
        self._anthropic = anthropic
        self.client = anthropic.Anthropic(**kwargs)
        self.model = settings.anthropic_model
        self.max_tokens = settings.llm_max_tokens

    def call_tool(self, system: str, user: str, tool_name: str, tool_description: str,
                  schema: dict[str, Any], max_tokens: int | None = None) -> dict[str, Any]:
        log.info("calling %s (%s, ~%d prompt chars)", self.model, tool_name, len(system) + len(user))
        try:
            with self.client.messages.stream(
                model=self.model,
                max_tokens=max_tokens or self.max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                tools=[{"name": tool_name, "description": tool_description, "input_schema": schema}],
                tool_choice={"type": "tool", "name": tool_name},
            ) as stream:
                message = stream.get_final_message()
        except self._anthropic.APIConnectionError as exc:
            raise LLMError(f"Could not reach the Anthropic API ({exc}). Behind TLS inspection? Set SSL_CA_BUNDLE.") from exc
        except self._anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc

        if message.stop_reason == "max_tokens":
            raise LLMError("Response hit LLM_MAX_TOKENS before finishing - raise LLM_MAX_TOKENS in .env "
                           "or narrow the ticket with --focus.")
        for block in message.content:
            if getattr(block, "type", "") == "tool_use" and block.name == tool_name:
                usage = getattr(message, "usage", None)
                if usage:
                    log.info("tokens: in=%s out=%s", usage.input_tokens, usage.output_tokens)
                return dict(block.input)
        raise LLMError(f"Model did not return the {tool_name} tool call (stop_reason={message.stop_reason}).")
