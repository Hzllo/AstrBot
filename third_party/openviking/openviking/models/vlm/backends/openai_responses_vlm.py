# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Ordinary API-key Responses requests with the existing OpenAI client ownership."""

import time
from pathlib import Path
from typing import Any

from openviking.models.model_error import ModelError, ModelErrorKind, model_error_boundary

from ..base import ToolResultMediaMode, VLMResponse, bind_vlm_usage_error
from .codex_responses_adapter import (
    _build_chat_completion_like_response,
    _convert_message_for_responses,
    _convert_tools_for_responses,
    _stringify_response_payload,
)
from .openai_vlm import OpenAIVLM


class OpenAIResponsesVLM(OpenAIVLM):
    """Use Responses without Codex authentication or a Chat Completions fallback."""

    def tool_result_media_mode(self) -> ToolResultMediaMode:
        return "native"

    def _responses_kwargs(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        instructions: list[str] = []
        messages: list[dict[str, Any]] = []
        for message in kwargs["messages"]:
            if message.get("role") in {"system", "developer"}:
                instructions.append(_stringify_response_payload(message.get("content")))
            else:
                messages.extend(_convert_message_for_responses(message))
        result: dict[str, Any] = {"model": kwargs["model"], "input": messages, "store": False}
        if instructions:
            result["instructions"] = "\n\n".join(instructions)
        tools = _convert_tools_for_responses(kwargs.get("tools"))
        if tools:
            result["tools"] = tools
            choice = kwargs.get("tool_choice", "auto")
            if isinstance(choice, dict) and choice.get("type") == "function":
                choice = {
                    "type": "function",
                    "name": choice.get("name") or choice["function"]["name"],
                }
            elif isinstance(choice, str) and choice not in {"auto", "none", "required"}:
                choice = {"type": "function", "name": choice}
            result["tool_choice"] = choice
        cap = kwargs.get("max_completion_tokens", kwargs.get("max_tokens"))
        if cap is not None:
            result["max_output_tokens"] = cap
        if "temperature" in kwargs:
            result["temperature"] = kwargs["temperature"]
        if kwargs.get("reasoning_effort") is not None:
            result["reasoning"] = {"effort": kwargs["reasoning_effort"]}
        if kwargs.get("extra_body"):
            result["extra_body"] = dict(kwargs["extra_body"])
        return result

    def _result(self, response: Any, has_tools: bool, elapsed: float) -> str | VLMResponse:
        converted = _build_chat_completion_like_response(response, self.model)
        if converted.usage is not None:
            converted.usage.prompt_tokens_details = getattr(
                response.usage, "input_tokens_details", None
            )
            converted.usage.completion_tokens_details = getattr(
                response.usage, "output_tokens_details", None
            )
        message = converted.choices[0].message
        refused = any(
            getattr(part, "type", None) == "refusal"
            for item in response.output or []
            for part in getattr(item, "content", []) or []
        )
        status = getattr(response, "status", None)
        reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
        if (
            status != "completed"
            or response.error
            or refused
            or not (message.content or message.tool_calls)
        ):
            kind = ModelErrorKind.INVALID_REQUEST
            if refused or reason == "content_filter":
                kind = ModelErrorKind.CONTENT_SAFETY
            elif status == "failed":
                kind = ModelErrorKind.TRANSIENT_SERVICE_ERROR
            error = ModelError(
                kind,
                "Responses model did not return a complete usable result.",
                provider=self.provider,
            )
            usage = converted.usage
            with bind_vlm_usage_error(error):
                if usage is not None:
                    self.update_token_usage(
                        model_name=self.model,
                        provider=self.provider,
                        prompt_tokens=usage.prompt_tokens,
                        completion_tokens=usage.completion_tokens,
                        duration_seconds=elapsed,
                        prompt_cached_tokens=getattr(
                            usage.prompt_tokens_details, "cached_tokens", 0
                        )
                        or 0,
                        completion_reasoning_tokens=getattr(
                            usage.completion_tokens_details, "reasoning_tokens", 0
                        )
                        or 0,
                    )
                else:
                    self.record_failed_call(duration_seconds=elapsed, error=error)
            raise error
        self._handle_chat_completion(converted, duration_seconds=elapsed)
        if has_tools:
            return self._build_vlm_response(converted, has_tools=True)
        return self._clean_response(self._extract_content_from_response(converted))

    def _complete(self, kwargs: dict[str, Any], has_tools: bool) -> str | VLMResponse:
        started = time.perf_counter()
        response = self.get_client().responses.create(**self._responses_kwargs(kwargs))
        return self._result(response, has_tools, time.perf_counter() - started)

    async def _complete_async(self, kwargs: dict[str, Any], has_tools: bool) -> str | VLMResponse:
        started = time.perf_counter()
        response = await self.get_async_client().responses.create(**self._responses_kwargs(kwargs))
        return self._result(response, has_tools, time.perf_counter() - started)

    @model_error_boundary
    def get_completion(
        self,
        prompt: str = "",
        thinking: bool | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        messages: list[dict[str, Any]] | None = None,
    ) -> str | VLMResponse:
        kwargs = self._build_text_kwargs(prompt, tools, tool_choice, messages, thinking)
        return self._complete(kwargs, tools is not None)

    @model_error_boundary
    async def get_completion_async(
        self,
        prompt: str = "",
        thinking: bool | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        messages: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> str | VLMResponse:
        kwargs = self._build_text_kwargs(
            prompt, tools, tool_choice, messages, thinking, max_tokens, reasoning_effort
        )
        return await self._complete_async(kwargs, tools is not None)

    @model_error_boundary
    def get_vision_completion(
        self,
        prompt: str = "",
        images: list[str | Path | bytes] | None = None,
        thinking: bool | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        messages: list[dict[str, Any]] | None = None,
    ) -> str | VLMResponse:
        kwargs = self._build_vision_kwargs(prompt, images, tools, tool_choice, messages, thinking)
        return self._complete(kwargs, tools is not None)

    @model_error_boundary
    async def get_vision_completion_async(
        self,
        prompt: str = "",
        images: list[str | Path | bytes] | None = None,
        thinking: bool | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        messages: list[dict[str, Any]] | None = None,
    ) -> str | VLMResponse:
        kwargs = self._build_vision_kwargs(prompt, images, tools, tool_choice, messages, thinking)
        return await self._complete_async(kwargs, tools is not None)
