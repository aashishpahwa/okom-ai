"""Vendor translation, checked without a network or a database.

The agents speak one dialect (Anthropic-shaped tools in, parsed `input` dicts out). The
value of `OpenAIProvider` is entirely in translating to and from that dialect, so these
tests stub the HTTP call and the meter and assert on the shapes either side of it.

No DB and no API key: this is the one test module that runs on a bare checkout.
"""

from __future__ import annotations

import json
import math
from typing import Any

import pytest

from core.agents.architect import run_architect
from core.billing import pricing
from core.config import get_settings
from core.errors import ProviderConfigurationError, ProviderError
from core.providers.base import UsageContext
from core.providers.llm import (
    ANTHROPIC_DEFAULT_MODEL,
    OPENAI_API,
    OPENAI_DEFAULT_MODEL,
    AnthropicProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
    default_llm,
)

CTX = UsageContext(workspace_id="ws-1", campaign_id="c-1", node_id="n-1")

SCHEMA = {
    "type": "object",
    "properties": {"headline": {"type": "string"}},
    "required": ["headline"],
}


def _stub(monkeypatch: pytest.MonkeyPatch, provider: Any, payload: dict[str, Any]) -> dict:
    """Capture the outgoing body and return a canned response, billing nothing."""
    sent: dict[str, Any] = {}

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        sent["url"] = url
        sent["headers"] = kwargs.get("headers") or {}
        sent["body"] = kwargs.get("json_body") or {}
        return payload

    async def fake_meter(self: Any, ctx: Any, operation: str, units: float, **kw: Any) -> int:
        sent.setdefault("metered", []).append((operation, units))
        return 0

    monkeypatch.setattr(type(provider), "_request", fake_request, raising=False)
    monkeypatch.setattr(type(provider), "_meter", fake_meter, raising=False)
    return sent


def _openai_payload(
    content: str = "", tool_args: str | None = None, finish: str = "stop"
) -> dict[str, Any]:
    message: dict[str, Any] = {"content": content}
    if tool_args is not None:
        message["tool_calls"] = [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "emit", "arguments": tool_args},
            }
        ]
    return {
        "choices": [{"message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50},
    }


def _compatible(**overrides: Any) -> OpenAICompatibleProvider:
    config: dict[str, Any] = {
        "provider_name": "compatible-test",
        "api_base": "https://llm.example.test/v1/",
        "api_key": "compatible-key",
        "model": "compatible-test-model",
        "free_model": True,
    }
    config.update(overrides)
    return OpenAICompatibleProvider(**config)


async def test_openai_reads_its_own_usage_field_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenAI reports prompt/completion tokens; the rest of the app speaks input/output."""
    provider = OpenAIProvider(api_key="test-key")
    _stub(monkeypatch, provider, _openai_payload(content="hello"))

    response = await provider.chat(CTX, messages=[{"role": "user", "content": "hi"}])

    assert response.text == "hello"
    assert response.input_tokens == 100
    assert response.output_tokens == 50
    # finish_reason fills the slot Anthropic calls stop_reason.
    assert response.stop_reason == "stop"


async def test_openai_translates_anthropic_tool_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    """Callers pass `input_schema`; OpenAI needs `function.parameters`."""
    provider = OpenAIProvider(api_key="test-key")
    sent = _stub(monkeypatch, provider, _openai_payload(tool_args='{"headline": "x"}'))

    await provider.chat(
        CTX,
        messages=[{"role": "user", "content": "hi"}],
        system="be brief",
        tools=[{"name": "emit", "description": "d", "input_schema": SCHEMA}],
        tool_choice="emit",
    )

    tool = sent["body"]["tools"][0]
    assert tool["type"] == "function"
    assert tool["function"]["parameters"] == SCHEMA
    assert "input_schema" not in tool["function"]
    assert sent["body"]["tool_choice"] == {"type": "function", "function": {"name": "emit"}}
    # The system prompt travels as the leading message, not a top-level field.
    assert sent["body"]["messages"][0] == {"role": "system", "content": "be brief"}
    assert "system" not in sent["body"]
    # Reasoning-capable models reject max_tokens.
    assert "max_completion_tokens" in sent["body"]
    assert "max_tokens" not in sent["body"]
    assert sent["headers"]["authorization"] == "Bearer test-key"


async def test_openai_parses_tool_arguments_into_a_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenAI returns arguments as a JSON string; agents index it as a dict."""
    provider = OpenAIProvider(api_key="test-key")
    _stub(monkeypatch, provider, _openai_payload(tool_args='{"headline": "Cut churn"}'))

    data, response = await provider.json_object(CTX, instruction="go", schema=SCHEMA)

    assert data == {"headline": "Cut churn"}
    assert isinstance(response.tool_calls[0]["input"], dict)


async def test_openai_captures_opaque_tool_call_extra_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compatible-provider metadata remains attached to the call that returned it."""
    provider = _compatible()
    payload = _openai_payload(tool_args='{"headline": "Cut churn"}')
    extra_content = {"google": {"thought_signature": "signature-1"}}
    payload["choices"][0]["message"]["tool_calls"][0]["extra_content"] = extra_content
    _stub(monkeypatch, provider, payload)

    response = await provider.chat(CTX, messages=[{"role": "user", "content": "go"}])

    assert response.tool_calls[0]["extra_content"] == extra_content


async def test_architect_replays_tool_call_extra_content_on_the_next_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The complete non-streaming architect round trip preserves opaque call metadata."""
    provider = _compatible()
    first = _openai_payload(tool_args="{}", finish="tool_calls")
    extra_content = {"provider": {"opaque_signature": "signature-1"}}
    first["choices"][0]["message"]["tool_calls"][0].update(
        {
            "function": {"name": "list_node_kinds", "arguments": "{}"},
            "extra_content": extra_content,
        }
    )
    responses = [first, _openai_payload(content="Done.")]
    sent: list[dict[str, Any]] = []

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        sent.append(kwargs.get("json_body") or {})
        return responses.pop(0)

    async def fake_meter(self: Any, ctx: Any, operation: str, units: float, **kw: Any) -> int:
        return 0

    monkeypatch.setattr(OpenAICompatibleProvider, "_request", fake_request)
    monkeypatch.setattr(OpenAICompatibleProvider, "_meter", fake_meter)

    from core.providers.credentials import deployment_credentials

    async def fake_credentials(_workspace_id):
        return deployment_credentials()

    monkeypatch.setattr("core.agents.architect.resolve_credentials", fake_credentials)

    result = await run_architect(
        CTX,
        history=[{"role": "user", "content": "Design a campaign."}],
        llm=provider,
    )

    assert result.reply == "Done."
    assistant = next(message for message in sent[1]["messages"] if message["role"] == "assistant")
    assert assistant["tool_calls"][0]["extra_content"] == extra_content


async def test_architect_reports_each_step_while_it_designs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the new-campaign modal shows while it waits: a report per step, in order."""
    provider = _compatible()
    look = _openai_payload(tool_args="{}", finish="tool_calls")
    look["choices"][0]["message"]["tool_calls"][0]["function"] = {
        "name": "list_node_kinds",
        "arguments": "{}",
    }
    draft = _openai_payload(tool_args="{}", finish="tool_calls")
    broken = {"name": "Broken", "nodes": [{"id": "a", "kind": "no_such_kind", "inputs": []}]}
    draft["choices"][0]["message"]["tool_calls"][0]["function"] = {
        "name": "propose_blueprint",
        "arguments": json.dumps(broken),
    }
    responses = [look, draft, _openai_payload(content="I could not build that one.")]

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        return responses.pop(0)

    async def fake_meter(self: Any, ctx: Any, operation: str, units: float, **kw: Any) -> int:
        return 0

    monkeypatch.setattr(OpenAICompatibleProvider, "_request", fake_request)
    monkeypatch.setattr(OpenAICompatibleProvider, "_meter", fake_meter)

    from core.providers.credentials import deployment_credentials

    async def fake_credentials(_workspace_id):
        return deployment_credentials()

    monkeypatch.setattr("core.agents.architect.resolve_credentials", fake_credentials)

    heard: list[dict[str, Any]] = []

    async def listen(event: dict[str, Any]) -> None:
        heard.append(event)

    result = await run_architect(
        CTX,
        history=[{"role": "user", "content": "Design a campaign."}],
        llm=provider,
        on_progress=listen,
    )

    assert result.reply == "I could not build that one."
    assert [event["stage"] for event in heard] == [
        "thinking",
        "looked",
        "thinking",
        "drafted",
        "thinking",
    ]
    assert heard[0]["message"] == "Reading your brief"
    assert heard[1]["message"].startswith("Looked over the ")
    assert heard[2]["message"] == "Sketching the flow"
    # A draft that fails a check is reported with its steps, so the person sees it revise.
    assert heard[3]["ok"] is False
    assert heard[3]["errors"]
    assert [node["kind"] for node in heard[3]["nodes"]] == ["no_such_kind"]
    assert heard[4]["message"] == "Revising the draft"


async def test_openai_does_not_fabricate_absent_tool_call_extra_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _compatible()
    sent = _stub(monkeypatch, provider, _openai_payload(tool_args="{}"))

    response = await provider.chat(
        CTX,
        messages=[
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "call_0", "name": "emit", "input": {}}],
            }
        ],
    )

    assert "extra_content" not in response.tool_calls[0]
    assert "extra_content" not in sent["body"]["messages"][0]["tool_calls"][0]


async def test_multiple_tool_calls_keep_their_own_extra_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _compatible()
    sent = _stub(monkeypatch, provider, _openai_payload(content="done"))
    extras = [
        {"provider": {"opaque_signature": "first"}},
        {"provider": {"opaque_signature": "second"}},
    ]
    history = [
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": f"call_{index}",
                    "name": "emit",
                    "input": {"index": index},
                    "extra_content": extra,
                }
                for index, extra in enumerate(extras)
            ],
        }
    ]

    await provider.chat(CTX, messages=history)

    calls = sent["body"]["messages"][0]["tool_calls"]
    assert [call["extra_content"] for call in calls] == extras


async def test_truncated_tool_arguments_are_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cut-off response yields invalid JSON. That is worth another attempt, not a crash."""
    provider = OpenAIProvider(api_key="test-key")
    _stub(monkeypatch, provider, _openai_payload(tool_args='{"headline": "Cut ch', finish="length"))

    with pytest.raises(ProviderError) as excinfo:
        await provider.json_object(CTX, instruction="go", schema=SCHEMA)

    assert excinfo.value.retryable is True


async def test_anthropic_still_forces_the_emit_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shared json_object path must keep working for the other vendor."""
    provider = AnthropicProvider(api_key="test-key")
    sent = _stub(
        monkeypatch,
        provider,
        {
            "content": [
                {"type": "tool_use", "id": "t1", "name": "emit", "input": {"headline": "y"}}
            ],
            "usage": {"input_tokens": 10, "output_tokens": 5},
            "stop_reason": "tool_use",
        },
    )

    data, _ = await provider.json_object(CTX, instruction="go", schema=SCHEMA)

    assert data == {"headline": "y"}
    assert sent["body"]["tool_choice"] == {"type": "tool", "name": "emit"}
    assert sent["body"]["tools"][0]["input_schema"] == SCHEMA


async def test_both_vendors_meter_input_and_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unpriced operation bills zero silently, so the call itself must always meter."""
    provider = OpenAIProvider(api_key="test-key")
    sent = _stub(monkeypatch, provider, _openai_payload(content="hi"))

    await provider.chat(CTX, messages=[{"role": "user", "content": "hi"}])

    assert [op for op, _ in sent["metered"]] == ["input_tokens", "output_tokens"]
    assert [units for _, units in sent["metered"]] == [0.1, 0.05]


def test_existing_openai_configuration_is_backward_compatible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "legacy-openai-key")
    get_settings.cache_clear()

    provider = default_llm()

    assert type(provider) is OpenAIProvider
    assert provider.api_key == "legacy-openai-key"
    assert provider.api_url == OPENAI_API
    assert provider.default_model == OPENAI_DEFAULT_MODEL
    get_settings.cache_clear()


def test_existing_anthropic_configuration_is_backward_compatible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "legacy-anthropic-key")
    get_settings.cache_clear()

    provider = default_llm()

    assert type(provider) is AnthropicProvider
    assert provider.api_key == "legacy-anthropic-key"
    assert provider.default_model == ANTHROPIC_DEFAULT_MODEL
    get_settings.cache_clear()


def test_default_llm_builds_configured_openai_compatible_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = {
        "LLM_PROVIDER": "openai_compatible",
        "OPENAI_COMPATIBLE_PROVIDER": "compatible-test",
        "OPENAI_COMPATIBLE_API_BASE": "https://llm.example.test/v1/",
        "OPENAI_COMPATIBLE_API_KEY": "compatible-key",
        "OPENAI_COMPATIBLE_MODEL": "compatible-test-model",
        "OPENAI_COMPATIBLE_FREE_MODEL": "true",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()

    provider = default_llm()

    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.name == "compatible-test"
    assert provider.api_url == "https://llm.example.test/v1/chat/completions"
    assert provider.api_key == "compatible-key"
    assert provider.default_model == "compatible-test-model"
    get_settings.cache_clear()


def test_default_llm_rejects_an_unknown_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    get_settings.cache_clear()

    # An unknown vendor must fail loudly rather than quietly billing the wrong account.
    with pytest.raises(ProviderConfigurationError, match="Unknown LLM_PROVIDER") as excinfo:
        default_llm()

    assert excinfo.value.retryable is False

    get_settings.cache_clear()


@pytest.mark.parametrize(
    ("missing_field", "overrides"),
    [
        ("OPENAI_COMPATIBLE_API_BASE", {"api_base": ""}),
        ("OPENAI_COMPATIBLE_API_KEY", {"api_key": ""}),
        ("OPENAI_COMPATIBLE_MODEL", {"model": ""}),
    ],
)
def test_compatible_configuration_requires_connection_values(
    missing_field: str, overrides: dict[str, Any]
) -> None:
    with pytest.raises(ProviderConfigurationError, match=missing_field) as excinfo:
        _compatible(**overrides)

    assert excinfo.value.retryable is False


def test_compatible_configuration_rejects_unknown_pricing() -> None:
    with pytest.raises(ProviderConfigurationError, match="No pricing configured") as excinfo:
        _compatible(free_model=False)

    assert excinfo.value.retryable is False


@pytest.mark.parametrize("invalid_rate", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("rate_field", ["input_credits_per_1k", "output_credits_per_1k"])
def test_compatible_configuration_rejects_nonfinite_pricing_before_requests(
    monkeypatch: pytest.MonkeyPatch, rate_field: str, invalid_rate: float
) -> None:
    requests: list[dict[str, Any]] = []

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        requests.append({"method": method, "url": url, **kwargs})
        return _openai_payload()

    monkeypatch.setattr(OpenAICompatibleProvider, "_request", fake_request)
    rates = {"input_credits_per_1k": 1.0, "output_credits_per_1k": 1.0}
    rates[rate_field] = invalid_rate

    with pytest.raises(ProviderConfigurationError, match="finite") as excinfo:
        _compatible(free_model=False, **rates)

    assert excinfo.value.retryable is False
    assert requests == []


def test_compatible_configuration_accepts_explicit_free_model() -> None:
    provider = _compatible(free_model=True)

    for operation in ("input_tokens", "output_tokens"):
        price = provider._price_for_model("compatible-test-model", operation)
        assert price.credits_per_unit == 0
        assert price.minimum == 0
        assert pricing.credits_for_price(price, 100) == 0


async def test_compatible_usage_records_provider_and_model_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _compatible()
    events: list[dict[str, Any]] = []

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        return _openai_payload(content="hello")

    async def fake_record_usage(
        workspace_id: str, provider_name: str, operation: str, units: float, **kwargs: Any
    ) -> int:
        events.append(
            {
                "workspace_id": workspace_id,
                "provider": provider_name,
                "operation": operation,
                "units": units,
                **kwargs,
            }
        )
        return 0

    monkeypatch.setattr(OpenAICompatibleProvider, "_request", fake_request)
    monkeypatch.setattr("core.providers.base.credits.record_usage", fake_record_usage)

    await provider.chat(CTX, messages=[{"role": "user", "content": "hi"}])

    assert [event["provider"] for event in events] == ["compatible-test", "compatible-test"]
    assert [event["metadata"]["model"] for event in events] == [
        "compatible-test-model",
        "compatible-test-model",
    ]
    assert all(event["explicit_price"].provider == "compatible-test" for event in events)


async def test_unknown_builtin_model_is_refused_before_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key")
    called = False

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal called
        called = True
        return _openai_payload()

    monkeypatch.setattr(OpenAIProvider, "_request", fake_request)

    with pytest.raises(ProviderConfigurationError, match="No pricing configured") as excinfo:
        await provider.chat(
            CTX,
            messages=[{"role": "user", "content": "hi"}],
            model="unpriced-test-model",
        )

    assert excinfo.value.retryable is False
    assert called is False


async def test_unknown_compatible_model_is_nonretryable_before_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _compatible()
    called = False

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal called
        called = True
        return _openai_payload()

    monkeypatch.setattr(OpenAICompatibleProvider, "_request", fake_request)

    with pytest.raises(ProviderConfigurationError, match="No pricing configured") as excinfo:
        await provider.chat(
            CTX,
            messages=[{"role": "user", "content": "hi"}],
            model="unpriced-compatible-model",
        )

    assert excinfo.value.retryable is False
    assert called is False


async def test_compatible_wire_format_uses_generic_chat_completion_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _compatible()
    sent = _stub(monkeypatch, provider, _openai_payload(tool_args='{"headline": "x"}'))

    await provider.json_object(CTX, instruction="go", schema=SCHEMA)

    assert sent["url"] == "https://llm.example.test/v1/chat/completions"
    assert sent["body"]["model"] == "compatible-test-model"
    assert "max_tokens" in sent["body"]
    assert "max_completion_tokens" not in sent["body"]
    assert "reasoning_effort" not in sent["body"]


async def test_openai_disables_reasoning_effort_when_tools_are_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """gpt-5.6-* 400 on function tools unless reasoning_effort is explicitly "none".

    The model defaults the field to "medium" when it is absent, so omitting it is not the
    same as disabling it -- which is why every structured call failed with HTTP 400.
    """
    provider = OpenAIProvider(api_key="test-key")
    sent = _stub(monkeypatch, provider, _openai_payload(tool_args='{"headline": "x"}'))

    await provider.json_object(CTX, instruction="go", schema=SCHEMA)

    assert sent["body"]["reasoning_effort"] == "none"


async def test_openai_leaves_reasoning_alone_without_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plain completions are unaffected, so they keep the model's default reasoning."""
    provider = OpenAIProvider(api_key="test-key")
    sent = _stub(monkeypatch, provider, _openai_payload(content="hi"))

    await provider.chat(CTX, messages=[{"role": "user", "content": "hi"}])

    assert "reasoning_effort" not in sent["body"]


async def test_openai_translates_multi_turn_tool_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The architect replays tool calls as Anthropic blocks; OpenAI needs its own shape.

    Anthropic keeps a tool call in the assistant message as a `tool_use` block and its
    result in the NEXT USER message as a `tool_result` block. OpenAI puts the call in a
    `tool_calls` field and gives each result a message of its own with role "tool".
    Sending the Anthropic shape verbatim is an HTTP 400: "Invalid value: 'tool_use'".
    """
    provider = OpenAIProvider(api_key="test-key")
    sent = _stub(monkeypatch, provider, _openai_payload(content="done"))

    history = [
        {"role": "user", "content": "design a campaign"},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Checking what is available."},
                {"type": "tool_use", "id": "tu_1", "name": "list_node_kinds", "input": {}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "tu_1", "content": '{"kinds": []}'},
            ],
        },
    ]

    await provider.chat(CTX, messages=history, system="sys", tools=[])

    wire = sent["body"]["messages"]
    assert wire[0] == {"role": "system", "content": "sys"}
    assert wire[1] == {"role": "user", "content": "design a campaign"}

    assistant = wire[2]
    assert assistant["role"] == "assistant"
    assert assistant["content"] == "Checking what is available."
    call = assistant["tool_calls"][0]
    assert call["type"] == "function"
    assert call["function"]["name"] == "list_node_kinds"
    # Arguments must be a JSON *string*, not an object.
    assert isinstance(call["function"]["arguments"], str)

    # The tool_result became its own message, not a content block.
    assert wire[3] == {"role": "tool", "tool_call_id": "tu_1", "content": '{"kinds": []}'}

    # Nothing Anthropic-shaped may survive into the request.
    assert "tool_use" not in json.dumps(wire)
    assert "tool_result" not in json.dumps(wire)


async def test_assistant_with_only_tool_calls_sends_null_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI accepts null content beside tool_calls, but the field must still be there."""
    provider = OpenAIProvider(api_key="test-key")
    sent = _stub(monkeypatch, provider, _openai_payload(content="ok"))

    await provider.chat(
        CTX,
        messages=[
            {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "emit", "input": {"a": 1}},
                ],
            }
        ],
    )

    assistant = sent["body"]["messages"][0]
    assert "content" in assistant
    assert assistant["content"] is None
    assert assistant["tool_calls"][0]["function"]["arguments"] == '{"a": 1}'
