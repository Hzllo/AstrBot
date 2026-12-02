"""Ordinary API-key Responses calls through the native VLM configuration seam."""

import json

import httpx
import openai
import pytest
from pydantic import BaseModel

from openviking.models.model_error import ModelError
from openviking.models.vlm import is_valid_provider
from openviking.models.vlm.llm import StructuredVLM, parse_json_from_response
from openviking.utils.async_client_cache import LoopScopedAsyncClientCache
from openviking_cli.utils.config.vlm_config import VLMConfig


def response_body(text='{"facts":["fixture"]}'):
    return {
        "id": "resp_fixture",
        "object": "response",
        "created_at": 0,
        "status": "completed",
        "model": "fixture-model",
        "output": [
            {
                "id": "msg_fixture",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": 12,
            "output_tokens": 7,
            "total_tokens": 19,
            "input_tokens_details": {"cached_tokens": 3},
            "output_tokens_details": {"reasoning_tokens": 2},
        },
    }


@pytest.fixture
def endpoint(monkeypatch):
    requests, clients = [], []
    payload = response_body()

    def respond(request):
        assert request.url == "https://responses.invalid/v1/responses"
        requests.append(request)
        return httpx.Response(200, json=payload)

    sync_class, async_class = openai.OpenAI, openai.AsyncOpenAI

    def sync_client(**kwargs):
        client = sync_class(
            **{**kwargs, "http_client": httpx.Client(transport=httpx.MockTransport(respond))}
        )
        clients.append(client)
        return client

    def async_client(**kwargs):
        client = async_class(
            **{**kwargs, "http_client": httpx.AsyncClient(transport=httpx.MockTransport(respond))}
        )
        clients.append(client)
        return client

    monkeypatch.setattr(openai, "OpenAI", sync_client)
    monkeypatch.setattr(openai, "AsyncOpenAI", async_client)
    return requests, clients, payload


def configured_vlm(**changes):
    return VLMConfig.model_validate(
        {
            "provider": "openai-responses",
            "model": "fixture-model",
            "api_key": "not-a-real-key",
            "api_base": "https://responses.invalid/v1",
            "extra_headers": {"X-HaulBot-Test": "fixture"},
            "timeout": 17,
            "max_tokens": 128,
            "temperature": 0.25,
            "reasoning_effort": "low",
            "extra_request_body": {"metadata": {"origin": "haulbot"}},
            "max_retries": 0,
            **changes,
        }
    ).get_vlm_instance()


def test_configured_responses_provider_completes_json_without_chat_endpoint(endpoint):
    assert is_valid_provider("openai-responses")
    requests, clients, _ = endpoint
    vlm = configured_vlm()
    try:
        result = vlm.get_completion(
            messages=[
                {"role": "system", "content": "Extract JSON"},
                {"role": "user", "content": "fixture"},
            ]
        )
        assert json.loads(result) == {"facts": ["fixture"]}
        sent = json.loads(requests[0].content)
        assert sent["max_output_tokens"] == 128
        assert sent["temperature"] == 0.25
        assert sent["reasoning"] == {"effort": "low"}
        assert sent["metadata"] == {"origin": "haulbot"}
        assert sent["store"] is False
        assert sent["instructions"] == "Extract JSON"
        assert requests[0].headers["X-HaulBot-Test"] == "fixture"
        assert clients[0].timeout == 17
        usage = vlm.get_token_usage()["total_usage"]
        assert usage["prompt_tokens"] == 12 and usage["completion_tokens"] == 7
    finally:
        vlm.close()
    assert clients[0].is_closed()


@pytest.mark.asyncio
async def test_async_responses_preserve_output_cap_and_usage_details(endpoint):
    requests, clients, _ = endpoint
    vlm = configured_vlm(model="gpt-5-fixture")
    try:
        result = await vlm.get_completion_async(
            "Extract JSON", tools=[], max_tokens=64, reasoning_effort="medium"
        )
        assert parse_json_from_response(result) == {"facts": ["fixture"]}
        sent = json.loads(requests[0].content)
        assert sent["max_output_tokens"] == 64
        assert sent["reasoning"] == {"effort": "medium"}
        assert result.usage["prompt_tokens_details"].cached_tokens == 3
        assert result.usage["completion_tokens_details"].reasoning_tokens == 2
    finally:
        await LoopScopedAsyncClientCache.close_current_loop_clients()
        vlm.close()
    assert clients[0].is_closed()


@pytest.mark.asyncio
async def test_native_structured_extraction_parses_responses_json(endpoint):
    class Facts(BaseModel):
        facts: list[str]

    structured = StructuredVLM(
        {
            "provider": "openai-responses",
            "model": "fixture-model",
            "api_key": "not-a-real-key",
            "api_base": "https://responses.invalid/v1",
        }
    )
    try:
        extracted = await structured.complete_model_async("Extract fixture facts", Facts)
        assert extracted.facts == ["fixture"]
    finally:
        await LoopScopedAsyncClientCache.close_current_loop_clients()


@pytest.mark.asyncio
@pytest.mark.parametrize("async_call", [False, True])
async def test_responses_vision_and_function_choice_use_native_wire_shapes(endpoint, async_call):
    requests, clients, payload = endpoint
    payload["output"] = [
        {
            "type": "function_call",
            "id": "fc_fixture",
            "call_id": "call_fixture",
            "name": "record",
            "arguments": '{"fact":"fixture"}',
            "status": "completed",
        }
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "record",
                "parameters": {"type": "object", "properties": {"fact": {"type": "string"}}},
            },
        }
    ]
    vlm = configured_vlm()
    args = {
        "prompt": "Read fixture",
        "images": [b"\x89PNG\r\n\x1a\nfixture"],
        "tools": tools,
        "tool_choice": "record",
    }
    try:
        result = (
            await vlm.get_vision_completion_async(**args)
            if async_call
            else vlm.get_vision_completion(**args)
        )
        sent = json.loads(requests[0].content)
        assert sent["input"][0]["content"][0]["type"] == "input_image"
        assert sent["input"][0]["content"][0]["image_url"].startswith("data:image/png;base64,")
        assert sent["tools"][0]["name"] == "record"
        assert sent["tool_choice"] == {"type": "function", "name": "record"}
        assert result.tool_calls[0].name == "record" and result.tool_calls[0].arguments == {
            "fact": "fixture"
        }
    finally:
        await LoopScopedAsyncClientCache.close_current_loop_clients()
        vlm.close()
    assert clients[0].is_closed()


@pytest.mark.asyncio
@pytest.mark.parametrize("async_call", [False, True])
@pytest.mark.parametrize("case", ["failed", "incomplete", "refusal", "empty"])
async def test_unsuccessful_responses_are_not_reported_as_completed(endpoint, case, async_call):
    _, clients, payload = endpoint
    if case in {"failed", "incomplete"}:
        payload["status"] = case
    elif case == "refusal":
        payload["output"][0]["content"] = [{"type": "refusal", "refusal": "fixture refusal"}]
    else:
        payload["output"] = []
    vlm = configured_vlm()
    try:
        with pytest.raises(ModelError):
            if async_call:
                await vlm.get_completion_async("fixture")
            else:
                vlm.get_completion("fixture")
    finally:
        await LoopScopedAsyncClientCache.close_current_loop_clients()
        vlm.close()
