"""Async DeepSeek calls with bounded concurrency and structured output."""

import asyncio
import json
import re
from dataclasses import dataclass
from time import perf_counter
from typing import Generic, TypeVar

from openai import APITimeoutError, AsyncOpenAI, AuthenticationError
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from pydantic import BaseModel

from app.config import DEEPSEEK_BASE_URL, OPENROUTER_BASE_URL, OPENROUTER_DEFAULT_MODEL, Settings
from app.engine.prompts import build_json_format_repair_messages


_CONCURRENCY_GATE = asyncio.Semaphore(4)
_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)
T = TypeVar("T")
ModelT = TypeVar("ModelT", bound=BaseModel)


class LLMError(RuntimeError):
    """Safe upstream failure details for callers and traces."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class LLMResult(Generic[T]):
    value: T
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int


class LLMClient:
    def __init__(self, settings: Settings, api_key_override: str | None = None):
        api_key = (api_key_override if api_key_override is not None else settings.deepseek_api_key).strip()
        if not api_key:
            raise LLMError("INVALID_API_KEY", "请配置有效的 DeepSeek / OpenRouter API Key。")
        self._is_openrouter = api_key.startswith("sk-or-")
        if self._is_openrouter:
            base_url = OPENROUTER_BASE_URL
            self.model = (
                settings.deepseek_model
                if "/" in settings.deepseek_model
                else OPENROUTER_DEFAULT_MODEL
            )
        else:
            base_url = DEEPSEEK_BASE_URL
            self.model = settings.deepseek_model
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=60.0,
            max_retries=1,
        )

    async def __aenter__(self) -> "LLMClient":
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self._client.close()

    async def _complete(self, messages: list[dict], temperature: float, **options) -> ChatCompletion:
        if self._is_openrouter and "extra_body" not in options:
            options["extra_body"] = {"reasoning": {"enabled": False}}
        last_error: LLMError | None = None
        for attempt in range(3):
            try:
                async with _CONCURRENCY_GATE:
                    resp = await self._client.chat.completions.create(
                        model=self.model, messages=messages, temperature=temperature, **options
                    )
                if resp.choices:
                    return resp
                last_error = LLMError("UPSTREAM_TIMEOUT", "上游模型节点瞬时超时，请稍后重试。")
            except AuthenticationError:
                last_error = LLMError("INVALID_API_KEY", "DeepSeek API Key 验证失败。")
                break
            except APITimeoutError:
                last_error = LLMError("UPSTREAM_TIMEOUT", "DeepSeek 响应超时。")
            except Exception:
                last_error = LLMError("INTERNAL_ERROR", "DeepSeek 请求失败。")
            if attempt < 2:
                await asyncio.sleep(0.5 * (attempt + 1))
        raise last_error or LLMError("INTERNAL_ERROR", "DeepSeek 未返回消息。")

    async def call_with_tools(
        self, messages: list[dict], tools: list[dict], temperature: float = 0.1
    ) -> LLMResult[ChatCompletionMessage]:
        started_at = perf_counter()
        response = await self._complete(messages, temperature, tools=tools, max_tokens=600)
        if not response.choices:
            raise LLMError("INTERNAL_ERROR", "DeepSeek 未返回消息。")
        return _result(response.choices[0].message, [response], started_at)

    async def call_json(
        self,
        messages: list[dict],
        schema_cls: type[ModelT],
        temperature: float = 0.1,
        *,
        max_tokens: int | None = None,
        repair_json: bool = True,
    ) -> LLMResult[ModelT]:
        started_at = perf_counter()
        options = {"response_format": {"type": "json_object"}}
        if max_tokens is not None:
            options["max_tokens"] = max_tokens
        response = await self._complete(messages, temperature, **options)
        raw_output = _content(response)
        decoded, err_hint = _parse(raw_output, schema_cls)
        if decoded is not None:
            return _result(decoded, [response], started_at)

        if repair_json:
            repair = await self._complete(
                build_json_format_repair_messages(raw_output, schema_cls, err_hint), 0.0, **options
            )
            decoded, _ = _parse(_content(repair), schema_cls)
            if decoded is not None:
                return _result(decoded, [response, repair], started_at)
        raise LLMError("INTERNAL_ERROR", "DeepSeek 未返回符合约定的 JSON 对象。")


def _content(response: ChatCompletion) -> str:
    return (response.choices[0].message.content or "") if response.choices else ""


def _parse(raw_output: str, schema_cls: type[ModelT]) -> tuple[ModelT | None, str]:
    text = raw_output.strip()
    fenced = _JSON_FENCE.fullmatch(text)
    if fenced:
        text = fenced[1]
    try:
        return schema_cls.model_validate(json.loads(text)), ""
    except ValueError as exc:
        return None, str(exc)[:800]


def _result(value: T, responses: list[ChatCompletion], started_at: float) -> LLMResult[T]:
    return LLMResult(
        value=value,
        prompt_tokens=sum(response.usage.prompt_tokens for response in responses if response.usage),
        completion_tokens=sum(response.usage.completion_tokens for response in responses if response.usage),
        latency_ms=round((perf_counter() - started_at) * 1000),
    )
