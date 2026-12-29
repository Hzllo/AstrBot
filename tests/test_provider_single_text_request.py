"""Check the request body emitted by each SDK against a local endpoint."""

import logging
from copy import deepcopy

import pytest
from aiohttp import web

from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.provider.sources.anthropic_source import ProviderAnthropic
from astrbot.core.provider.sources.chat_request import model_only_extra_body
from astrbot.core.provider.sources.gemini_source import ProviderGoogleGenAI
from astrbot.core.provider.sources.openai_responses_source import (
    ProviderOpenAIResponses,
)
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.core.provider.sources.xai_source import ProviderXAI


@pytest.mark.parametrize("value", [None, "  ", {"tools": ["web_search"]}])
def test_invalid_model_cannot_override_the_turn_model(value):
    assert model_only_extra_body({"model": value}) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("status", "message", "attempts"),
    [(400, "Function calling is not enabled", 1), (429, "rate limited", 3)],
)
@pytest.mark.parametrize(
    "provider_cls",
    [
        ProviderOpenAIOfficial,
        ProviderOpenAIResponses,
        ProviderXAI,
        ProviderAnthropic,
        ProviderGoogleGenAI,
    ],
)
async def test_single_text_request_is_tool_free_and_never_resubmitted(
    provider_cls,
    stream,
    status,
    message,
    attempts,
    unused_tcp_port,
    monkeypatch,
    caplog,
):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    requests = []
    private = "private-owner-question"

    async def handle(request):
        requests.append(await request.json())
        if len(requests) in (3, 4):
            if provider_cls is ProviderGoogleGenAI:
                candidate = {"content": {"role": "model", "parts": [{"text": private}]}}
                return web.json_response({"candidates": [candidate]})
            if provider_cls is ProviderAnthropic:
                return web.json_response(
                    {
                        "id": "test",
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "text", "text": private}],
                    }
                )
            if provider_cls is ProviderOpenAIResponses:
                block = {"type": "output_text", "text": private}
                return web.json_response(
                    {
                        "id": "test",
                        "status": "completed",
                        "output": [
                            {"type": "message", "role": "assistant", "content": [block]}
                        ],
                    }
                )
            choice = {
                "message": {"role": "assistant", "content": private},
                "finish_reason": "stop",
            }
            return web.json_response({"id": "test", "choices": [choice]})
        # Only the first response is recoverable, even if a regression adds retries.
        code, detail = (status, message) if len(requests) == 1 else (400, "stop")
        return web.json_response(
            {"error": {"code": code, "message": detail}}, status=code
        )

    app = web.Application()
    app.router.add_post("/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        config = {
            "model": "gemini-3-flash",
            "api_base": f"http://127.0.0.1:{unused_tcp_port}",
            "key": ["unused", "alternate"],
            "xai_native_search": True,
            "gm_native_search": True,
            "gm_native_coderunner": True,
            "gm_url_context": True,
            "gm_resp_image_modal": True,
            "custom_extra_body": (
                {"temperature": 0.75}
                if provider_cls is ProviderGoogleGenAI
                else {
                    "tools": [{"type": "web_search"}],
                    "tool_choice": "auto",
                    "model": "configured-route",
                    "temperature": 0.75,
                }
            ),
        }
        if provider_cls is ProviderOpenAIOfficial and stream:
            config["custom_extra_body"] = {"extra_body": config["custom_extra_body"]}
        original = deepcopy(config)
        provider = provider_cls(config, {})
        tools = ToolSet(
            [
                FunctionTool(
                    name="clock",
                    description="Read the time.",
                    parameters={"type": "object", "properties": {}},
                )
            ]
        )
        try:
            with pytest.raises(Exception, match=message):
                await provider.text_chat(
                    prompt="hello",
                    model="turn-model",
                    func_tool=tools if status == 400 else None,
                    single_text_request=True,
                    request_max_retries=attempts,
                )
            (sent,) = requests
            assert (
                not {
                    "tools",
                    "tool_choice",
                    "toolConfig",
                    "search_parameters",
                    "temperature",
                    "extra_body",
                }
                & sent.keys()
            )
            assert "single_text_request" not in sent
            if provider_cls is ProviderGoogleGenAI:
                assert sent["generationConfig"]["responseModalities"] == ["TEXT"]
                assert "temperature" not in sent["generationConfig"]

            with pytest.raises(Exception, match="stop"):
                if stream:
                    await anext(
                        provider.text_chat_stream(prompt="hello", request_max_retries=1)
                    )
                else:
                    await provider.text_chat(prompt="hello", request_max_retries=1)
            assert len(requests) == 2
            regular = requests[1]
            assert regular["tools"]
            if provider_cls is not ProviderGoogleGenAI:
                assert regular["temperature"] == 0.75
                assert regular["model"] == "configured-route"
                assert sent["model"] == regular["model"]
            if provider_cls is ProviderXAI:
                assert regular["search_parameters"] == {"mode": "auto"}
            if provider_cls is ProviderGoogleGenAI:
                assert len(regular["tools"]) == 3
                assert regular["generationConfig"]["temperature"] == 0.75
                modalities = ["TEXT"] if stream else ["TEXT", "IMAGE"]
                assert regular["generationConfig"]["responseModalities"] == modalities
            assert config == original
            with caplog.at_level(logging.DEBUG, logger="astrbot"):
                response = await provider.text_chat(
                    prompt="hello", single_text_request=True
                )
            assert response.completion_text == private
            assert private not in caplog.text
            with caplog.at_level(logging.DEBUG, logger="astrbot"):
                regular_reply = await provider.text_chat(prompt="hello")
            assert regular_reply.completion_text == private
            assert private not in caplog.text
        finally:
            await provider.terminate()
    finally:
        await runner.cleanup()
