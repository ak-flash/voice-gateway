from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator

import aiohttp

from server.core.security import UrlSecurityError, validate_llm_target

log = logging.getLogger("llm")


class LlmError(RuntimeError):
    pass


class LlmNotConfigured(LlmError):
    pass


class CircuitOpen(LlmError):
    pass


@dataclass
class LlmResponse:
    text: str
    model: str
    latency_ms: float
    tokens: int = 0


class OpenAiCompatibleProvider:
    """Внешний OpenAI-совместимый LLM — только для общих вопросов."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 20.0,
        proxy: str = "",
        max_retries: int = 1,
        circuit_failures: int = 3,
        circuit_cooldown_s: float = 30.0,
        allow_insecure_http: bool = False,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self.proxy = proxy or None
        self.max_retries = max_retries
        self.circuit_failures = circuit_failures
        self.circuit_cooldown_s = circuit_cooldown_s
        self.allow_insecure_http = allow_insecure_http
        self._failures = 0
        self._open_until = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

    @property
    def circuit_open(self) -> bool:
        return self._failures >= self.circuit_failures and time.monotonic() < self._open_until

    def _check_circuit(self) -> None:
        if self.circuit_open:
            raise CircuitOpen("circuit breaker открыт: внешний LLM временно недоступен")

    async def _validate_target(self) -> None:
        try:
            await validate_llm_target(self.base_url, allow_insecure_http=self.allow_insecure_http)
        except UrlSecurityError as exc:
            raise LlmError(str(exc)) from exc

    def _on_failure(self) -> None:
        self._failures += 1
        if self._failures >= self.circuit_failures:
            self._open_until = time.monotonic() + self.circuit_cooldown_s

    def _on_success(self) -> None:
        self._failures = 0
        self._open_until = 0.0

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    async def chat(self, messages: list[dict[str, str]], *, temperature: float = 0.2) -> LlmResponse:
        if not self.configured:
            raise LlmNotConfigured("внешний LLM не настроен (нет ключа/base_url)")
        self._check_circuit()
        await self._validate_target()
        url = f"{self.base_url}/chat/completions"
        payload = {"model": self.model, "messages": messages, "temperature": temperature, "stream": False}
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            t0 = time.perf_counter()
            try:
                timeout = aiohttp.ClientTimeout(total=self.timeout_s)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(url, json=payload, headers=self._headers(), proxy=self.proxy,
                                            allow_redirects=False) as resp:
                        body = await resp.text()
                        if 300 <= resp.status < 400:
                            raise LlmError(f"LLM redirect запрещён: {resp.status}")
                        if resp.status >= 500 and attempt < self.max_retries:
                            raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=resp.status)
                        if resp.status >= 400:
                            raise LlmError(f"LLM HTTP {resp.status}")
                        data = json.loads(body)
                content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                if not isinstance(content, str) or not content.strip():
                    raise LlmError("пустой ответ LLM")
                self._on_success()
                usage = data.get("usage") or {}
                tokens = int(usage.get("total_tokens") or 0)
                return LlmResponse(content.strip(), self.model, (time.perf_counter() - t0) * 1000, tokens)
            except asyncio.TimeoutError as exc:
                last_exc = LlmError("таймаут LLM")
                last_exc.__cause__ = exc
            except LlmError as exc:
                last_exc = exc
            except (aiohttp.ClientError, json.JSONDecodeError, KeyError, TypeError, AttributeError, IndexError) as exc:
                last_exc = LlmError(f"ошибка LLM: {type(exc).__name__}")
            if attempt < self.max_retries:
                await asyncio.sleep(0.2 * (attempt + 1))
        self._on_failure()
        raise last_exc or LlmError("LLM недоступен")

    async def stream_chat(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        """Стриминг SSE `data: {...}` → дельты текста."""
        if not self.configured:
            raise LlmNotConfigured("внешний LLM не настроен")
        self._check_circuit()
        await self._validate_target()
        url = f"{self.base_url}/chat/completions"
        payload = {"model": self.model, "messages": messages, "stream": True}
        timeout = aiohttp.ClientTimeout(total=self.timeout_s)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json=payload, headers=self._headers(), proxy=self.proxy,
                                        allow_redirects=False) as resp:
                    if 300 <= resp.status < 400:
                        raise LlmError(f"LLM redirect запрещён: {resp.status}")
                    if resp.status >= 400:
                        raise LlmError(f"LLM HTTP {resp.status}")
                    async for raw in resp.content:
                        line = raw.decode("utf-8", errors="ignore").strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            obj = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        delta = ((obj.get("choices") or [{}])[0].get("delta") or {}).get("content")
                        if delta:
                            yield delta
            self._on_success()
        except asyncio.TimeoutError as exc:
            self._on_failure()
            raise LlmError("таймаут LLM") from exc
        except LlmError:
            self._on_failure()
            raise
        except aiohttp.ClientError as exc:
            self._on_failure()
            raise LlmError(f"ошибка LLM: {type(exc).__name__}") from exc
