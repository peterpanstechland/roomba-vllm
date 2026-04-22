"""Async OpenAI-compatible VLM client.

Pattern follows NVIDIA-AI-IOT/live-vlm-webui ``vlm_service.py`` but is reduced
to the bits we actually need for benchmarks and (later) the patrol agent:

- single ``analyze_image`` call returns a structured ``VLMResult``
- ``health()`` probes the backend
- ``list_models()`` queries the OpenAI ``/models`` endpoint

The reentrancy lock ("VLM busy → drop frame") lives in ``perception``, not
here, because it's only needed when frames are pushed at video rate.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import io
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from openai import AsyncOpenAI
from PIL import Image

from vlm_client.settings import VLMSettings

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class TokenEvent:
    """Single delta from a streaming chat completion.

    ``kind`` distinguishes ``"reasoning"`` (Gemma 4 thinking trace, surfaced
    by ollama under ``delta.reasoning``) from ``"content"`` (final user-facing
    tokens). UIs typically render reasoning in a collapsed panel and content
    inline.
    """

    text: str
    kind: Literal["content", "reasoning"] = "content"

    @property
    def is_reasoning(self) -> bool:
        return self.kind == "reasoning"


TokenCallback = Callable[[TokenEvent], Awaitable[None] | None]


@dataclass(slots=True)
class VLMResult:
    model: str
    text: str
    latency_s: float
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None

    @property
    def tokens_per_second(self) -> float | None:
        if not self.completion_tokens or self.latency_s <= 0:
            return None
        return self.completion_tokens / self.latency_s


@dataclass(slots=True)
class VLMStreamResult:
    """Streaming inference outcome.

    ``first_token_latency_s`` is the user-perceived "live" responsiveness; it
    fires on the first **visible** token (reasoning or content depending on
    ``include_reasoning``). ``total_latency_s`` is the full decode time.

    ``reasoning_text`` is populated for "thinking" models that ollama
    surfaces under ``delta.reasoning`` (e.g. Gemma 4). For non-thinking models
    it stays empty.
    """

    model: str
    text: str
    reasoning_text: str
    first_token_latency_s: float | None
    total_latency_s: float
    chunk_count: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    finish_reason: str | None = None

    @property
    def effective_completion_tokens(self) -> int:
        """Best estimate of generated tokens, using usage if available."""
        return self.completion_tokens if self.completion_tokens is not None else self.chunk_count

    @property
    def tokens_per_second(self) -> float | None:
        n = self.effective_completion_tokens
        if not n or self.total_latency_s <= 0:
            return None
        return n / self.total_latency_s

    @property
    def visible_text(self) -> str:
        """The text a user actually sees: reasoning (if any) followed by content."""
        if self.reasoning_text and self.text:
            return self.reasoning_text + "\n" + self.text
        return self.reasoning_text or self.text


@dataclass(slots=True)
class ToolCall:
    """One function call requested by the model."""

    name: str
    arguments: dict[str, Any]
    raw_arguments: str
    parse_error: str | None = None
    call_id: str | None = None


@dataclass(slots=True)
class VLMToolResult:
    model: str
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    latency_s: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    finish_reason: str | None = None

    @property
    def tokens_per_second(self) -> float | None:
        if not self.completion_tokens or self.latency_s <= 0:
            return None
        return self.completion_tokens / self.latency_s


def _encode_image_to_data_url(image: Image.Image, fmt: str = "JPEG", quality: int = 90) -> str:
    buf = io.BytesIO()
    if image.mode != "RGB":
        image = image.convert("RGB")
    image.save(buf, format=fmt, quality=quality)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    mime = "image/jpeg" if fmt.upper() in ("JPEG", "JPG") else f"image/{fmt.lower()}"
    return f"data:{mime};base64,{b64}"


class VLMService:
    def __init__(self, settings: VLMSettings | None = None) -> None:
        self.settings = settings or VLMSettings()
        self._client = AsyncOpenAI(
            base_url=self.settings.api_base,
            api_key=self.settings.api_key,
            timeout=self.settings.timeout_s,
        )

    async def analyze_image(
        self,
        image: Image.Image,
        prompt: str | None = None,
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> VLMResult:
        used_model = model or self.settings.model
        used_prompt = prompt or self.settings.prompt
        used_max_tokens = max_tokens if max_tokens is not None else self.settings.max_tokens
        used_temp = temperature if temperature is not None else self.settings.temperature

        data_url = _encode_image_to_data_url(image)
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": used_prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ]

        t0 = time.perf_counter()
        response = await self._client.chat.completions.create(
            model=used_model,
            messages=messages,
            max_tokens=used_max_tokens,
            temperature=used_temp,
        )
        latency = time.perf_counter() - t0

        choice = response.choices[0]
        text = (choice.message.content or "").strip()
        usage = response.usage

        return VLMResult(
            model=used_model,
            text=text,
            latency_s=latency,
            prompt_tokens=getattr(usage, "prompt_tokens", None) if usage else None,
            completion_tokens=getattr(usage, "completion_tokens", None) if usage else None,
            total_tokens=getattr(usage, "total_tokens", None) if usage else None,
        )

    async def stream_tokens(
        self,
        image: Image.Image,
        prompt: str | None = None,
        *,
        system: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        include_reasoning: bool = True,
    ) -> AsyncIterator[str]:
        """Low-level token generator. Yields visible deltas as they arrive.

        For "thinking" models (e.g. Gemma 4 on ollama) the bulk of output
        comes via ``delta.reasoning``; with ``include_reasoning=True`` (the
        default) those tokens are yielded too so the UI shows progress
        instead of stalling. For most call sites prefer
        ``analyze_image_streaming`` which collects latency metrics for you.
        """
        used_model = model or self.settings.model
        used_prompt = prompt or self.settings.prompt
        used_max_tokens = max_tokens if max_tokens is not None else self.settings.max_tokens
        used_temp = temperature if temperature is not None else self.settings.temperature

        data_url = _encode_image_to_data_url(image)
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": used_prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        )

        stream = await self._client.chat.completions.create(
            model=used_model,
            messages=messages,
            max_tokens=used_max_tokens,
            temperature=used_temp,
            stream=True,
            stream_options={"include_usage": True},
        )
        async for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta is None:
                continue
            if delta.content:
                yield delta.content
                continue
            if include_reasoning:
                reasoning = getattr(delta, "reasoning", None)
                if reasoning:
                    yield reasoning

    async def analyze_image_streaming(
        self,
        image: Image.Image,
        prompt: str | None = None,
        *,
        system: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        on_token: TokenCallback | None = None,
        include_reasoning: bool = True,
    ) -> VLMStreamResult:
        """Stream a chat completion and collect FTL + total + text.

        ``on_token`` (sync or async) is called per visible delta chunk — use
        this to push tokens to a WebSocket overlay or stdout in real time.
        See ``stream_tokens`` for ``include_reasoning`` semantics.
        """
        used_model = model or self.settings.model
        used_prompt = prompt or self.settings.prompt
        used_max_tokens = max_tokens if max_tokens is not None else self.settings.max_tokens
        used_temp = temperature if temperature is not None else self.settings.temperature

        data_url = _encode_image_to_data_url(image)
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": used_prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        )

        t0 = time.perf_counter()
        stream = await self._client.chat.completions.create(
            model=used_model,
            messages=messages,
            max_tokens=used_max_tokens,
            temperature=used_temp,
            stream=True,
            stream_options={"include_usage": True},
        )

        first_token_at: float | None = None
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        chunk_count = 0
        finish_reason: str | None = None
        prompt_tokens: int | None = None
        completion_tokens: int | None = None
        total_tokens: int | None = None

        async for chunk in stream:
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                prompt_tokens = getattr(usage, "prompt_tokens", None) or prompt_tokens
                completion_tokens = getattr(usage, "completion_tokens", None) or completion_tokens
                total_tokens = getattr(usage, "total_tokens", None) or total_tokens
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            if choice.finish_reason:
                finish_reason = choice.finish_reason
            delta = choice.delta
            if delta is None:
                continue
            event: TokenEvent | None = None
            if delta.content:
                content_parts.append(delta.content)
                event = TokenEvent(text=delta.content, kind="content")
            else:
                reasoning = getattr(delta, "reasoning", None)
                if reasoning:
                    reasoning_parts.append(reasoning)
                    if include_reasoning:
                        event = TokenEvent(text=reasoning, kind="reasoning")
            if event is None:
                continue
            if first_token_at is None:
                first_token_at = time.perf_counter() - t0
            chunk_count += 1
            if on_token is not None:
                ret = on_token(event)
                if inspect.isawaitable(ret):
                    await ret

        total_latency = time.perf_counter() - t0
        return VLMStreamResult(
            model=used_model,
            text="".join(content_parts),
            reasoning_text="".join(reasoning_parts),
            first_token_latency_s=first_token_at,
            total_latency_s=total_latency,
            chunk_count=chunk_count,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            finish_reason=finish_reason,
        )

    async def analyze_image_with_tools(
        self,
        image: Image.Image,
        tools: list[dict[str, Any]],
        prompt: str | None = None,
        *,
        system: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        tool_choice: str | dict[str, Any] = "auto",
    ) -> VLMToolResult:
        """Single-turn image inference with OpenAI-compatible tool calling.

        Returns the model's free-text reply (often empty when it chose tools)
        plus parsed tool calls. Does NOT execute the tools — that is the
        agent's job.
        """
        used_model = model or self.settings.model
        used_prompt = prompt or self.settings.prompt
        used_max_tokens = max_tokens if max_tokens is not None else self.settings.max_tokens
        used_temp = temperature if temperature is not None else self.settings.temperature

        data_url = _encode_image_to_data_url(image)
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": used_prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        )

        t0 = time.perf_counter()
        response = await self._client.chat.completions.create(
            model=used_model,
            messages=messages,
            tools=tools,
            tool_choice=tool_choice,
            max_tokens=used_max_tokens,
            temperature=used_temp,
        )
        latency = time.perf_counter() - t0

        choice = response.choices[0]
        msg = choice.message
        text = (msg.content or "").strip()
        usage = response.usage

        parsed_calls: list[ToolCall] = []
        for tc in msg.tool_calls or []:
            raw = tc.function.arguments or ""
            args: dict[str, Any] = {}
            err: str | None = None
            try:
                parsed = json.loads(raw) if raw else {}
                if isinstance(parsed, dict):
                    args = parsed
                else:
                    err = f"arguments not a JSON object: {type(parsed).__name__}"
            except json.JSONDecodeError as e:
                err = f"JSON decode failed: {e}"
            parsed_calls.append(
                ToolCall(
                    name=tc.function.name,
                    arguments=args,
                    raw_arguments=raw,
                    parse_error=err,
                    call_id=getattr(tc, "id", None),
                )
            )

        return VLMToolResult(
            model=used_model,
            text=text,
            tool_calls=parsed_calls,
            latency_s=latency,
            prompt_tokens=getattr(usage, "prompt_tokens", None) if usage else None,
            completion_tokens=getattr(usage, "completion_tokens", None) if usage else None,
            total_tokens=getattr(usage, "total_tokens", None) if usage else None,
            finish_reason=choice.finish_reason,
        )

    async def list_models(self) -> list[str]:
        models = await self._client.models.list()
        return sorted({m.id for m in models.data})

    async def health(self) -> bool:
        url = self.settings.api_base.rstrip("/") + "/models"
        try:
            async with httpx.AsyncClient(timeout=5.0) as cx:
                r = await cx.get(url, headers={"Authorization": f"Bearer {self.settings.api_key}"})
                return r.status_code < 500
        except Exception as e:
            logger.warning("VLM health probe failed: %s", e)
            return False

    async def aclose(self) -> None:
        await self._client.close()


async def _quick_smoke(settings: VLMSettings, image: Image.Image) -> VLMResult:
    """Tiny convenience for one-shot scripts; not used by bench."""
    svc = VLMService(settings)
    try:
        return await svc.analyze_image(image)
    finally:
        await svc.aclose()


def quick_smoke_sync(settings: VLMSettings, image: Image.Image) -> VLMResult:
    return asyncio.run(_quick_smoke(settings, image))
