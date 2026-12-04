"""Chat completion, metered by token usage.

Bills after the call using the token counts the API reports, rather than estimating before
it. Estimating input tokens is possible but output tokens are not knowable in advance, and
charging an estimate then reconciling is more machinery than this needs. The cost of the
approach is that a workspace can end a call slightly below zero; `credit_floor` exists to
give that a floor, and `ensure_affordable()` keeps expensive work from starting when the
balance is already thin.

Two vendors are supported behind one interface. Callers ask for `default_llm()` rather than
naming a class, so switching vendors is an env change rather than an edit to every agent.

The wire format the *callers* speak is Anthropic-shaped — tools carry `input_schema`, and
`LLMResponse.tool_calls` carries a parsed `input` dict. `OpenAIProvider` translates in both
directions rather than pushing that difference out to the agents, because the agents are
where the domain logic lives and they should not care which vendor answered.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from core.billing import pricing
from core.config import get_settings
from core.errors import ProviderConfigurationError, ProviderError
from core.providers.base import Provider, UsageContext

ANTHROPIC_API = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_DEFAULT_MODEL = "claude-sonnet-4-5"

OPENAI_API = "https://api.openai.com/v1/chat/completions"
OPENAI_DEFAULT_MODEL = "gpt-5.6-luna"

# What the product calls the model in front of a customer. The vendor's id stays the id
# everywhere a request or a price is made; this is for the run log and anything else a
# person reads. Okom's reasoning is Okom's, whichever vendor happens to run it.
MODEL_DISPLAY_NAME = "Okom AI"


def display_model(model: str) -> str:
    """The name a customer sees for a model id. Every configured model is Okom AI."""
    return MODEL_DISPLAY_NAME if model else ""


# Kept as an alias so existing imports and default arguments still resolve. It tracks the
# Anthropic model because that is the provider it was introduced for.
DEFAULT_MODEL = ANTHROPIC_DEFAULT_MODEL


@dataclass(slots=True)
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int
    credits: int
    stop_reason: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


class LLMProvider(Provider):
    """Interface the agents code against.

    `json_object` is implemented once here: it is expressed entirely in terms of `chat`,
    so a new vendor only has to get `chat` right.
    """

    default_model: str = ""

    def _price_for_model(self, model: str, operation: str) -> pricing.Price:
        try:
            return pricing.llm_price_for(self.name, model, operation)
        except ValueError as exc:
            raise ProviderConfigurationError(self.name, str(exc)) from exc

    async def chat(
        self,
        ctx: UsageContext,
        *,
        messages: list[dict[str, Any]],
        system: str = "",
        model: str = "",
        max_tokens: int = 2048,
        temperature: float = 1.0,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "",
    ) -> LLMResponse:
        raise NotImplementedError

    async def json_object(
        self,
        ctx: UsageContext,
        *,
        instruction: str,
        schema: dict[str, Any],
        system: str = "",
        model: str = "",
        max_tokens: int = 2048,
    ) -> tuple[dict[str, Any], LLMResponse]:
        """Get a schema-conforming object back.

        Uses a single forced tool call rather than "reply with JSON" prompting, because the
        tool path is validated by the API and does not need brittle fence-stripping.
        """
        tool = {
            "name": "emit",
            "description": "Return the requested structured result.",
            "input_schema": schema,
        }
        response = await self.chat(
            ctx,
            messages=[{"role": "user", "content": instruction}],
            system=system,
            model=model,
            max_tokens=max_tokens,
            tools=[tool],
            tool_choice="emit",
        )

        for call in response.tool_calls:
            if call.get("name") == "emit" and isinstance(call.get("input"), dict):
                return call["input"], response

        raise ProviderError(
            self.name,
            f"model did not return the expected structured output (stop_reason="
            f"{response.stop_reason!r})",
            retryable=True,
        )


class AnthropicProvider(LLMProvider):
    name = "anthropic"
    default_model = ANTHROPIC_DEFAULT_MODEL

    def __init__(self, api_key: str = "") -> None:
        super().__init__(api_key or get_settings().anthropic_api_key)

    async def chat(
        self,
        ctx: UsageContext,
        *,
        messages: list[dict[str, Any]],
        system: str = "",
        model: str = "",
        max_tokens: int = 2048,
        temperature: float = 1.0,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "",
    ) -> LLMResponse:
        key = self._require_key()
        model = model or self.default_model
        input_price = self._price_for_model(model, "input_tokens")
        output_price = self._price_for_model(model, "output_tokens")

        body: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": messages,
        }
        if system:
            body["system"] = system
        if tools:
            body["tools"] = tools
        if tool_choice:
            body["tool_choice"] = {"type": "tool", "name": tool_choice}

        payload = await self._request(
            "POST",
            ANTHROPIC_API,
            headers={
                "x-api-key": key,
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            },
            json_body=body,
        )

        usage = payload.get("usage") or {}
        input_tokens = int(usage.get("input_tokens", 0))
        output_tokens = int(usage.get("output_tokens", 0))

        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for block in payload.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                tool_calls.append(
                    {"id": block.get("id"), "name": block.get("name"), "input": block.get("input")}
                )

        spent = 0
        spent += await self._meter(
            ctx,
            "input_tokens",
            pricing.tokens_to_units(input_tokens),
            metadata={"model": model},
            explicit_price=input_price,
        )
        spent += await self._meter(
            ctx,
            "output_tokens",
            pricing.tokens_to_units(output_tokens),
            metadata={"model": model},
            explicit_price=output_price,
        )

        return LLMResponse(
            text="\n".join(text_parts).strip(),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            credits=spent,
            stop_reason=payload.get("stop_reason") or "",
            tool_calls=tool_calls,
        )


class OpenAIProvider(LLMProvider):
    """Chat Completions.

    Chat Completions rather than the Responses API: this codebase sends stateless,
    single-turn requests and stores its own conversation state in `agent_threads`, so the
    Responses API's server-side threading would be a second source of truth for something
    we already own.
    """

    name = "openai"
    default_model = OPENAI_DEFAULT_MODEL
    api_url = OPENAI_API
    max_tokens_field = "max_completion_tokens"
    disable_reasoning_with_tools = True

    def __init__(
        self,
        api_key: str = "",
        *,
        api_url: str = "",
        model: str = "",
        provider_name: str = "",
    ) -> None:
        super().__init__(api_key or get_settings().openai_api_key)
        if api_url:
            self.api_url = api_url
        if model:
            self.default_model = model
        if provider_name:
            self.name = provider_name

    @staticmethod
    def _to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Anthropic tool dicts -> OpenAI function dicts.

        `input_schema` and `parameters` hold the same JSON Schema; only the key differs.
        """
        return [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("input_schema") or {"type": "object", "properties": {}},
                },
            }
            for tool in tools
        ]

    @staticmethod
    def _to_openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Anthropic-shaped conversation history -> OpenAI's.

        Multi-turn tool use is where the two dialects differ most. Anthropic replays a tool
        call as a `tool_use` block inside the assistant message and its result as a
        `tool_result` block inside the *next user* message. OpenAI puts the call in a
        `tool_calls` field and gives each result its own message with role "tool".

        One Anthropic user turn carrying N tool_results therefore expands into N messages.
        Plain string content is passed through untouched.
        """
        out: list[dict[str, Any]] = []

        for message in messages:
            role = message.get("role", "user")
            content = message.get("content")

            if not isinstance(content, list):
                out.append({"role": role, "content": content})
                continue

            if role == "assistant":
                text = "\n".join(
                    b.get("text", "") for b in content if b.get("type") == "text"
                ).strip()
                tool_calls: list[dict[str, Any]] = []
                for block in content:
                    if block.get("type") != "tool_use":
                        continue
                    tool_call = {
                        "id": block.get("id"),
                        "type": "function",
                        "function": {
                            "name": block.get("name"),
                            # OpenAI wants the arguments as a JSON string, not an object.
                            "arguments": json.dumps(block.get("input") or {}),
                        },
                    }
                    # Some compatible providers attach opaque metadata that must be replayed
                    # with this exact call on the next turn. Preserve it without interpreting
                    # its vendor-specific contents, and do not invent it when absent.
                    if "extra_content" in block:
                        tool_call["extra_content"] = block["extra_content"]
                    tool_calls.append(tool_call)
                # content must still be present alongside tool_calls; null is allowed.
                entry: dict[str, Any] = {"role": "assistant", "content": text or None}
                if tool_calls:
                    entry["tool_calls"] = tool_calls
                out.append(entry)
                continue

            text_parts: list[str] = []
            for block in content:
                kind = block.get("type")
                if kind == "tool_result":
                    body = block.get("content")
                    out.append(
                        {
                            "role": "tool",
                            "tool_call_id": block.get("tool_use_id"),
                            "content": body if isinstance(body, str) else json.dumps(body),
                        }
                    )
                elif kind == "text":
                    text_parts.append(block.get("text", ""))
            if text_parts:
                out.append({"role": role, "content": "\n".join(text_parts)})

        return out

    async def chat(
        self,
        ctx: UsageContext,
        *,
        messages: list[dict[str, Any]],
        system: str = "",
        model: str = "",
        max_tokens: int = 2048,
        temperature: float = 1.0,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "",
    ) -> LLMResponse:
        key = self._require_key()
        model = model or self.default_model
        input_price = self._price_for_model(model, "input_tokens")
        output_price = self._price_for_model(model, "output_tokens")

        # OpenAI carries the system prompt as the first message rather than a top-level field.
        wire_messages: list[dict[str, Any]] = []
        if system:
            wire_messages.append({"role": "system", "content": system})
        wire_messages.extend(self._to_openai_messages(messages))

        body: dict[str, Any] = {
            "model": model,
            "messages": wire_messages,
            self.max_tokens_field: max_tokens,
            "temperature": temperature,
        }
        if tools:
            body["tools"] = self._to_openai_tools(tools)
            # gpt-5.6-* reject function tools combined with a non-none reasoning effort on
            # /v1/chat/completions, and the model defaults the effort to "medium" when the
            # field is absent -- so it has to be set explicitly rather than left off. The
            # alternative the API suggests is /v1/responses, which would mean adopting a
            # second request/response shape for the sake of reasoning during tool calls;
            # our tool calls are schema-filling, which does not need it.
            if self.disable_reasoning_with_tools:
                body["reasoning_effort"] = "none"
        if tool_choice:
            body["tool_choice"] = {"type": "function", "function": {"name": tool_choice}}

        payload = await self._request(
            "POST",
            self.api_url,
            headers={
                "authorization": f"Bearer {key}",
                "content-type": "application/json",
            },
            json_body=body,
        )

        usage = payload.get("usage") or {}
        input_tokens = int(usage.get("prompt_tokens", 0))
        output_tokens = int(usage.get("completion_tokens", 0))

        choices = payload.get("choices") or []
        message = (choices[0].get("message") or {}) if choices else {}
        finish_reason = (choices[0].get("finish_reason") or "") if choices else ""

        tool_calls: list[dict[str, Any]] = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            # OpenAI returns arguments as a JSON *string*; callers expect a parsed dict. A
            # truncated response yields invalid JSON, so treat that as retryable rather than
            # letting a ValueError escape as an unhandled error.
            raw = function.get("arguments") or "{}"
            try:
                parsed = json.loads(raw)
            except ValueError as exc:
                raise ProviderError(
                    self.name,
                    f"tool arguments were not valid JSON (finish_reason={finish_reason!r}): {exc}",
                    retryable=True,
                ) from exc
            parsed_call = {"id": call.get("id"), "name": function.get("name"), "input": parsed}
            if "extra_content" in call:
                parsed_call["extra_content"] = call["extra_content"]
            tool_calls.append(parsed_call)

        spent = 0
        spent += await self._meter(
            ctx,
            "input_tokens",
            pricing.tokens_to_units(input_tokens),
            metadata={"model": model},
            explicit_price=input_price,
        )
        spent += await self._meter(
            ctx,
            "output_tokens",
            pricing.tokens_to_units(output_tokens),
            metadata={"model": model},
            explicit_price=output_price,
        )

        return LLMResponse(
            text=(message.get("content") or "").strip(),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            credits=spent,
            stop_reason=finish_reason,
            tool_calls=tool_calls,
        )


class OpenAICompatibleProvider(OpenAIProvider):
    """A configured Chat Completions endpoint that follows the OpenAI wire format.

    Provider identity is separate from the adapter name so usage from, for example, a
    Gemini endpoint is recorded as Gemini rather than OpenAI. Pricing is tied to the one
    configured model; passing a different model fails before any outbound request.
    """

    name = "openai_compatible"
    max_tokens_field = "max_tokens"
    disable_reasoning_with_tools = False

    def __init__(
        self,
        *,
        provider_name: str | None = None,
        api_base: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        input_credits_per_1k: float | None = None,
        output_credits_per_1k: float | None = None,
        free_model: bool | None = None,
    ) -> None:
        settings = get_settings()
        provider_name = (
            (settings.openai_compatible_provider if provider_name is None else provider_name)
            .strip()
            .lower()
        )
        api_base = (settings.openai_compatible_api_base if api_base is None else api_base).strip()
        api_key = settings.openai_compatible_api_key if api_key is None else api_key
        model = (settings.openai_compatible_model if model is None else model).strip()
        input_credits_per_1k = (
            settings.openai_compatible_input_credits_per_1k
            if input_credits_per_1k is None
            else input_credits_per_1k
        )
        output_credits_per_1k = (
            settings.openai_compatible_output_credits_per_1k
            if output_credits_per_1k is None
            else output_credits_per_1k
        )
        free_model = settings.openai_compatible_free_model if free_model is None else free_model

        required = {
            "OPENAI_COMPATIBLE_PROVIDER": provider_name,
            "OPENAI_COMPATIBLE_API_BASE": api_base,
            "OPENAI_COMPATIBLE_API_KEY": api_key,
            "OPENAI_COMPATIBLE_MODEL": model,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ProviderConfigurationError(
                self.name, "OpenAI-compatible LLM configuration is missing: " + ", ".join(missing)
            )

        parsed = urlparse(api_base)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ProviderConfigurationError(
                self.name, "OPENAI_COMPATIBLE_API_BASE must be an absolute HTTP(S) URL."
            )

        if free_model:
            if input_credits_per_1k is not None or output_credits_per_1k is not None:
                raise ProviderConfigurationError(
                    self.name,
                    "Set either OPENAI_COMPATIBLE_FREE_MODEL=true or explicit token prices, "
                    "not both.",
                )
            input_rate = output_rate = 0.0
            minimum = 0
        else:
            if input_credits_per_1k is None or output_credits_per_1k is None:
                raise ProviderConfigurationError(
                    self.name,
                    "No pricing configured for the OpenAI-compatible model. Set both "
                    "OPENAI_COMPATIBLE_INPUT_CREDITS_PER_1K and "
                    "OPENAI_COMPATIBLE_OUTPUT_CREDITS_PER_1K, or explicitly set "
                    "OPENAI_COMPATIBLE_FREE_MODEL=true.",
                )
            if not math.isfinite(input_credits_per_1k) or not math.isfinite(output_credits_per_1k):
                raise ProviderConfigurationError(
                    self.name, "Paid OpenAI-compatible model prices must be finite numbers."
                )
            if input_credits_per_1k <= 0 or output_credits_per_1k <= 0:
                raise ProviderConfigurationError(
                    self.name,
                    "Paid OpenAI-compatible model prices must be positive; use "
                    "OPENAI_COMPATIBLE_FREE_MODEL=true for a free model.",
                )
            input_rate = input_credits_per_1k
            output_rate = output_credits_per_1k
            minimum = 1

        self._configured_model = model
        self._model_prices = {
            "input_tokens": pricing.Price(
                provider_name, "input_tokens", input_rate, "1k_tokens", minimum=minimum
            ),
            "output_tokens": pricing.Price(
                provider_name, "output_tokens", output_rate, "1k_tokens", minimum=minimum
            ),
        }
        endpoint = f"{api_base.rstrip('/')}/chat/completions"
        super().__init__(
            api_key=api_key,
            api_url=endpoint,
            model=model,
            provider_name=provider_name,
        )

    def _price_for_model(self, model: str, operation: str) -> pricing.Price:
        if model != self._configured_model or operation not in self._model_prices:
            raise ProviderConfigurationError(
                self.name,
                f"No pricing configured for LLM model {self.name}/{model} operation {operation}.",
            )
        return self._model_prices[operation]


PROVIDERS: dict[str, type[LLMProvider]] = {
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
    "openai_compatible": OpenAICompatibleProvider,
}


async def workspace_llm(ctx: UsageContext) -> LLMProvider:
    from core.providers.credentials import resolve

    keys = await resolve(ctx.workspace_id)
    return default_llm(keys.key(get_settings().llm_provider.lower()))


def default_llm(api_key: str = "") -> LLMProvider:
    """The provider named by `LLM_PROVIDER`.

    An unknown name fails loudly at construction. Silently falling back to a vendor the
    operator did not ask for would bill the wrong account and be hard to notice.
    """
    name = (get_settings().llm_provider or "openai").lower()
    try:
        return PROVIDERS[name](api_key=api_key) if api_key else PROVIDERS[name]()
    except KeyError:
        known = ", ".join(sorted(PROVIDERS))
        raise ProviderConfigurationError(
            "llm", f"Unknown LLM_PROVIDER {name!r}. Known providers: {known}"
        ) from None
