"""Two wire formats, one declared model per session. Keep native turns intact."""

import asyncio
import base64
import json
import os
import random
import re
from contextlib import suppress
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote

import httpcore
import httpx

# HTTPX maps exceptions during iteration but delegates close directly to HTTP Core.
_CLOSE_ERRORS = (
    httpx.TransportError,
    httpcore.NetworkError,
    httpcore.ProtocolError,
    httpcore.TimeoutException,
    OSError,
)


@dataclass(frozen=True)
class Call:
    name: str
    args: dict | None
    id: str = ""


@dataclass
class Observation:
    text: str
    image: bytes = b""
    sources: tuple[str, ...] = ()
    app_attempt: str | None = None  # Compact receipt only for dispatched application calls.


Usage = tuple[int, int, int]  # total input (including cache), output, cache read


@dataclass
class Reply:
    message: dict
    text: str
    calls: list[Call]
    usage: Usage


class ModelError(Exception):
    """Log only the status, never the payload or a credential-bearing URL."""


class Sampler(Protocol):
    async def post(self, url: str, *, headers: dict[str, str], json: dict) -> httpx.Response: ...


class ContextFull(ModelError):
    """Compact complete tool rounds before the next request."""


class Incomplete(ModelError):
    def __init__(self, usage: Usage):
        super().__init__("Incomplete generation. Split work into smaller operations.")
        self.usage = usage


class Terminal(ModelError):
    """Generation ended without a usable response. Do not retry the request."""

    def __init__(self, usage: Usage):
        super().__init__("Provider ended generation.")
        self.usage = usage


def _args(raw) -> dict | None:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def _usage(data: dict, native: bool) -> Usage:
    """Read metering independently of whether the candidate is usable."""

    def count(*path: str) -> int:
        value = data.get("usageMetadata" if native else "usage")
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        return value if type(value) is int and value >= 0 else 0

    if native:
        return (
            count("promptTokenCount"),
            count("candidatesTokenCount") + count("thoughtsTokenCount"),
            count("cachedContentTokenCount"),
        )
    return (
        count("prompt_tokens"),
        count("completion_tokens"),
        count("prompt_tokens_details", "cached_tokens"),
    )


def _blocked(record: dict) -> bool:
    ratings = record.get("safetyRatings")
    return isinstance(ratings, list) and any(
        isinstance(rating, dict) and rating.get("blocked") is True for rating in ratings
    )


def _native(data: dict) -> Reply:
    usage = _usage(data, True)
    feedback = data.get("promptFeedback") or {}
    if feedback.get("blockReason") or _blocked(feedback):
        raise Terminal(usage)
    candidate = data["candidates"][0]
    if _blocked(candidate):
        raise Terminal(usage)
    reason = candidate.get("finishReason")
    if reason in (None, "", "FINISH_REASON_UNSPECIFIED"):
        # A missing finish marker leaves the entire turn unusable, including its tools.
        raise ValueError("unfinished model response")
    if reason in {
        "MAX_TOKENS",
        "MALFORMED_RESPONSE",
        "MALFORMED_FUNCTION_CALL",
        "UNEXPECTED_TOOL_CALL",
        "TOO_MANY_TOOL_CALLS",
    }:
        raise Incomplete(usage)
    if reason != "STOP":
        raise Terminal(usage)
    message = candidate["content"]
    parts = message["parts"]
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    calls = [
        Call(f["name"], _args(f.get("args", {})), f.get("id", ""))
        for p in parts
        if (f := p.get("functionCall")) is not None
    ]
    return Reply(message, text, calls, usage)


def _chat(data: dict) -> Reply:
    choice = data["choices"][0]
    usage = _usage(data, False)
    if not choice.get("finish_reason"):
        raise ValueError("missing finish reason")
    if choice["finish_reason"] == "length":
        raise Incomplete(usage)
    if choice["finish_reason"] not in {"stop", "tool_calls"} or (choice.get("message") or {}).get(
        "refusal"
    ):
        raise Terminal(usage)
    message = choice["message"]
    calls = []
    for i, item in enumerate(message.get("tool_calls") or []):
        fn = item["function"]
        # Some local servers omit IDs. Make both sides of the exchange agree.
        item["id"] = item.get("id") or f"call_{i}"
        calls.append(Call(fn["name"], _args(fn["arguments"]), item["id"]))
    return Reply(message, message.get("content") or "", calls, usage)


def _decode(data: object, native: bool) -> Reply:
    if not isinstance(data, dict):
        raise TypeError("missing model response")
    try:
        reply = _native(data) if native else _chat(data)
        if not isinstance(reply.text, str) or not (reply.text.strip() or reply.calls):
            raise Incomplete(reply.usage)
        # Validate the entire batch before even the first action can mutate state.
        if any(c.args is None or not isinstance(c.name, str) or not c.name for c in reply.calls):
            raise Incomplete(reply.usage)
        return reply
    except (AttributeError, ValueError, IndexError, KeyError, TypeError):
        # Account for metered work in the controller before requesting a replacement.
        usage = _usage(data, native)
        if any(usage):
            raise Incomplete(usage) from None
        raise ValueError("incomplete model response") from None


def _encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class _ResponseStream(httpx.AsyncByteStream):
    """HTTPX closes at the end of iteration, before aread() returns the body."""

    def __init__(self, stream: httpx.AsyncByteStream):
        self.stream = stream

    def __aiter__(self):
        return self.stream.__aiter__()

    async def aclose(self):
        # An interrupted read still propagates, even after the last payload byte.
        with suppress(*_CLOSE_ERRORS):
            await self.stream.aclose()


async def _detail(res: httpx.Response) -> str:
    """Read an error page. A broken transfer may still contain a complete error."""
    parts = []
    try:
        async for part in res.aiter_text():
            parts.append(part)
    except httpx.DecodingError:
        return ""
    except httpx.TransportError:
        with suppress(ValueError):
            data = json.loads("".join(parts))
            if isinstance(data, dict):
                error = data.get("error")
                if isinstance(error, dict):
                    error = error.get("message")
                if isinstance(error, str):
                    return error
        return ""
    return "".join(parts)


class Model:
    def __init__(self, client: Sampler, *, cancelled: asyncio.Event | None = None):
        self.client = client
        self.cancelled = cancelled if cancelled is not None else asyncio.Event()
        self.name = os.environ["MODEL_NAME"]
        provider = os.getenv("MODEL_API", "").partition("/")[0]
        self.native = self.name.startswith("gemini-") and provider != "openai-compatible"
        if self.native:
            if not os.getenv("GOOGLE_GEMINI_BASE_URL") or not os.getenv("GEMINI_API_KEY"):
                raise ModelError("missing native Gemini endpoint or credential")
            root = os.environ["GOOGLE_GEMINI_BASE_URL"].rstrip("/")
            self.url = f"{root}/v1beta/models/{quote(self.name, safe='')}:generateContent"
            self.headers = {"x-goog-api-key": os.environ["GEMINI_API_KEY"]}
        else:
            self.url = os.environ["MODEL_BASE_URL"].rstrip("/") + "/chat/completions"
            self.headers = {"Authorization": "Bearer " + os.environ["MODEL_API_KEY"]}

    def user(self, text: str) -> dict:
        if self.native:
            return {"role": "user", "parts": [{"text": text}]}
        return {"role": "user", "content": text}

    def exchange(self, reply: Reply, observations: list[Observation]) -> list[dict]:
        """Replay thought signatures and parallel call order as a single unit."""
        messages = [reply.message]
        parts, images = [], []
        for call, result in zip(reply.calls, observations, strict=True):
            if self.native:
                response = {"name": call.name, "response": {"output": result.text}}
                if call.id:
                    response["id"] = call.id
                if result.image:
                    blob = {"mimeType": "image/jpeg", "data": _encode(result.image)}
                    response["parts"] = [{"inlineData": blob}]
                parts.append({"functionResponse": response})
            else:
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result.text})
                if result.image:
                    images.append({"type": "text", "text": result.text})
                    url = "data:image/jpeg;base64," + _encode(result.image)
                    images.append({"type": "image_url", "image_url": {"url": url}})
        if parts:
            messages.append({"role": "user", "parts": parts})
        if images:
            messages.append({"role": "user", "content": images})
        return messages

    async def _backoff(self, seconds: float) -> None:
        with suppress(TimeoutError):
            await asyncio.wait_for(self.cancelled.wait(), seconds)

    async def ask(
        self, system: str, history: list[dict], tools: list[dict], *, max_tokens: int | None = None
    ) -> Reply:
        if self.native:
            config = {"maxOutputTokens": max_tokens or 65536}
            if self.name in ("gemini-4-neon", "gemini-4-hydrogen"):
                config["thinkingConfig"] = {"thinkingLevel": "XHIGH"}
            body = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": history,
                "generationConfig": config,
            }
            if tools:
                body["tools"] = [{"functionDeclarations": tools}]
        else:
            body = {
                "model": self.name,
                "messages": [{"role": "system", "content": system}, *history],
                "max_tokens": max_tokens or 8192,
            }
            if tools:
                body["tools"] = [{"type": "function", "function": t} for t in tools]
        # A lost response can still incur provider cost. At most two retries
        # inside the task deadline, before any returned tools can run.
        for delay in (0, 2, 5):
            if delay:
                await self._backoff(delay * random.uniform(0.8, 1.2))
            # Let an earlier response report usage, but never start a new turn or
            # retry after the evaluator has asked this session to stop.
            if self.cancelled.is_set():
                raise asyncio.CancelledError
            try:
                answer = await self._request(body)
                if answer is not None:
                    return answer
            except (httpx.TransportError, httpx.DecodingError):
                pass
            except (TypeError, ValueError):
                raise ModelError("invalid model request") from None
            if self.cancelled.is_set():
                raise asyncio.CancelledError
        raise ModelError("model transport or incomplete response after retries")

    async def _request(self, body: dict) -> Reply | None:
        """One HTTP request. Keep the status even if the error page cannot be decoded."""
        detail = ""
        # Use the stock HTTPX client directly. Respect custom samplers' POST overrides.
        if type(self.client) is httpx.AsyncClient:
            request = self.client.build_request("POST", self.url, headers=self.headers, json=body)
            res = await self.client.send(request, stream=True)
            if isinstance(res.stream, httpx.AsyncByteStream):
                res.stream = _ResponseStream(res.stream)
            try:
                if res.is_success:
                    await res.aread()
                elif res.status_code in (400, 422) or (not self.native and res.status_code == 500):
                    detail = await _detail(res)
            finally:
                await res.aclose()
        else:
            # Buffered samplers expose only POST and return the complete reply.
            res = await self.client.post(self.url, headers=self.headers, json=body)
            if not res.is_success:
                detail = res.text
        if res.is_success:
            try:
                return _decode(res.json(), self.native)
            except (TypeError, ValueError):
                return None
        if self.cancelled.is_set():
            raise asyncio.CancelledError
        status = res.status_code
        if (
            not self.native
            and status == 500
            and re.search(
                r"(?:fail(?:ed|ure)|error) (?:to parse|parsing) (?:a )?tool[_ ]?call"
                r"|XML syntax error.{0,100}(?:function|parameter)",
                detail[:2048],
                re.IGNORECASE,
            )
        ):
            # A local server may report invalid generated arguments as HTTP 500.
            raise Incomplete((0, 0, 0))
        if status in (408, 429) or status >= 500:
            return None
        if status == 413 or (
            status in (400, 422)
            and re.search(
                r"context.?(window|length)|too (long|many tokens)|exceed.{0,40}token|input token count",
                detail,
                re.IGNORECASE,
            )
        ):
            raise ContextFull("input over context limit")
        raise ModelError(f"model HTTP {status}")
