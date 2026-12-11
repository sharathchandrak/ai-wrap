"""Minimal Ollama client: streaming structured chat with Pydantic validation.

Streaming is deliberate (ADR Phase 2 / guardrail G3): httpx's read timeout then
measures silence BETWEEN chunks — correct for slow or remote hosts —
and time-to-first-chunk yields a true TTFT metric. A non-streaming call would
turn read_timeout into a total-wall-time cap and abort legitimate cold loads.

No cloud calls, ever. Local (or LAN/VPN) Ollama only.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class OllamaError(RuntimeError):
    """Base error. ``str(exc)`` is user-facing; CLIs must not show tracebacks."""


class OllamaOfflineError(OllamaError):
    pass


class ModelNotFoundError(OllamaError):
    pass


class StructuredOutputError(OllamaError):
    pass


@dataclass
class RunStats:
    ttft_ms: int = 0
    total_ms: int = 0
    prompt_tokens: int = 0
    eval_tokens: int = 0
    load_ms: int = 0


def canonical_ollama_tag(model: str) -> str:
    """Canonicalize bare Ollama model tags to ':latest' without mutating digests or .gguf filenames."""
    clean = model.strip()
    if not clean:
        return ""
    last = clean.rsplit("/", 1)[-1]
    if last and ":" not in last and "@" not in last and not last.lower().endswith(".gguf"):
        return f"{clean}:latest"
    return clean


def canonical_model_id(model: str, backend: str = "ollama") -> str:
    """Canonicalize a model ID for the active backend ('ollama' appends ':latest' when untagged)."""
    clean = model.strip()
    if not clean:
        return ""
    if backend == "ollama":
        return canonical_ollama_tag(clean)
    return clean


@dataclass(frozen=True)
class BackendCapabilities:
    """Capabilities advertised by a local inference runtime."""

    backend: Literal["ollama", "openai_compat", "none"]
    can_pull: bool
    can_inspect_loaded: bool
    can_switch_model: bool
    can_switch_embed: bool
    can_embed: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "backend": self.backend,
            "can_pull": self.can_pull,
            "can_inspect_loaded": self.can_inspect_loaded,
            "can_switch_model": self.can_switch_model,
            "can_switch_embed": self.can_switch_embed,
            "can_embed": self.can_embed,
        }


OLLAMA_CAPABILITIES = BackendCapabilities(
    backend="ollama",
    can_pull=True,
    can_inspect_loaded=True,
    can_switch_model=True,
    can_switch_embed=True,
    can_embed=True,
)


@dataclass
class ChatResult:
    content: str
    stats: RunStats


_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*([\s\S]*?)\s*```$", re.IGNORECASE)


def _strip_think_and_fences(raw: str) -> str:
    cleaned = _THINK_BLOCK_RE.sub("", raw).strip()
    fence = _CODE_FENCE_RE.match(cleaned)
    return fence.group(1).strip() if fence else cleaned


class OllamaClient:
    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        *,
        connect_timeout: float = 3.0,
        read_timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._read_timeout = read_timeout
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(read_timeout, connect=connect_timeout),
            transport=transport,
        )

    @property
    def capabilities(self) -> BackendCapabilities:
        """Return runtime capability flags for Ollama."""
        return OLLAMA_CAPABILITIES

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> OllamaClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _offline(self, detail: str) -> OllamaOfflineError:
        return OllamaOfflineError(
            f"Ollama problem at {self.base_url}: {detail} "
            "(start it with `ollama serve`, or fix ollama.base_url in config.toml)."
        )

    def version(self) -> str | None:
        """Return Ollama server version from /api/version, or None if unavailable."""
        try:
            resp = self._client.get("/api/version")
        except httpx.ConnectError as exc:
            raise self._offline("cannot connect") from exc
        except httpx.TimeoutException as exc:
            raise self._offline("connection timed out") from exc
        if resp.status_code != 200:
            return None
        try:
            val = resp.json().get("version")
            return str(val) if val else None
        except ValueError:
            return None

    def list_models(self) -> list[str]:
        """Return sorted model names installed on this Ollama server."""
        try:
            resp = self._client.get("/api/tags")
        except httpx.ConnectError as exc:
            raise self._offline("cannot connect") from exc
        except httpx.TimeoutException as exc:
            raise self._offline("connection timed out") from exc
        except httpx.HTTPError as exc:
            raise self._offline(f"HTTP error calling /api/tags: {exc}") from exc
        if resp.status_code != 200:
            raise self._offline(f"/api/tags returned HTTP {resp.status_code}")
        try:
            data = resp.json()
        except (ValueError, TypeError) as exc:
            raise OllamaError(f"Unexpected non-JSON /api/tags response from {self.base_url}: {exc}") from exc
        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            raise OllamaError(f"Unexpected /api/tags payload from {self.base_url}.")
        return sorted(
            {str(m["name"]) for m in models if isinstance(m, dict) and isinstance(m.get("name"), str) and m.get("name")}
        )

    def ensure_model(self, model: str) -> str:
        canon = canonical_ollama_tag(model)
        names = {canonical_ollama_tag(name) for name in self.list_models()}
        if canon not in names:
            raise ModelNotFoundError(f"Model '{model}' is not pulled on {self.base_url}. Run: ollama pull {model}")
        return canon

    def pull_model(
        self,
        model: str,
        *,
        on_progress: Callable[[str, int, int], None] | None = None,
    ) -> None:
        """Stream POST /api/pull until completion, reporting progress via callback."""
        try:
            with self._client.stream(
                "POST",
                "/api/pull",
                json={"name": model, "stream": True},
                timeout=httpx.Timeout(max(self._read_timeout, 120.0), connect=3.0),
            ) as resp:
                if resp.status_code != 200:
                    body = resp.read().decode("utf-8", errors="replace")[:300]
                    raise OllamaError(f"Failed to pull '{model}' (HTTP {resp.status_code}): {body}")
                for line in resp.iter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    if err := data.get("error"):
                        raise OllamaError(f"Ollama pull '{model}' failed: {err}")
                    if on_progress is not None:
                        on_progress(
                            str(data.get("status", "")),
                            int(data.get("completed") or 0),
                            int(data.get("total") or 0),
                        )
        except httpx.ConnectError as exc:
            raise self._offline("cannot connect") from exc
        except httpx.TimeoutException as exc:
            raise self._offline("model pull timed out") from exc
        except json.JSONDecodeError as exc:
            raise OllamaError(f"Unexpected non-JSON /api/pull stream from Ollama: {exc}") from exc

    def loaded_models(self) -> set[str]:
        """Return currently VRAM-resident model names from Ollama /api/ps."""
        try:
            resp = self._client.get("/api/ps")
        except httpx.ConnectError as exc:
            raise self._offline("cannot connect") from exc
        except httpx.TimeoutException as exc:
            raise self._offline("connection timed out") from exc
        except httpx.HTTPError as exc:
            raise self._offline(f"HTTP error calling /api/ps: {exc}") from exc
        if resp.status_code != 200:
            return set()
        try:
            data = resp.json()
        except (ValueError, TypeError):
            return set()
        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            return set()
        return {str(m["name"]) for m in models if isinstance(m, dict) and isinstance(m.get("name"), str) and m["name"]}

    def _read_stream_chunks(
        self, resp: httpx.Response, model: str, start: float
    ) -> tuple[list[str], dict[str, Any], float | None]:
        if resp.status_code != 200:
            body = resp.read().decode("utf-8", errors="replace")[:400]
            if resp.status_code == 404:
                raise ModelNotFoundError(f"Model '{model}' not found on {self.base_url}. Run: ollama pull {model}")
            raise OllamaError(f"Ollama returned HTTP {resp.status_code}: {body}")
        chunks: list[str] = []
        final: dict[str, Any] = {}
        first_at: float | None = None
        for line in resp.iter_lines():
            if not line.strip():
                continue
            data = json.loads(line)
            piece = data.get("message", {}).get("content", "")
            if piece:
                if first_at is None:
                    first_at = time.perf_counter()
                chunks.append(piece)
            if data.get("done"):
                final = data
        return chunks, final, first_at

    def _stream_chat_payload(
        self, payload: dict[str, Any], model: str, start: float
    ) -> tuple[list[str], dict[str, Any], float | None]:
        with self._client.stream("POST", "/api/chat", json=payload) as resp:
            if resp.status_code == 400 and "think" in payload:
                resp.read()
                fallback = {k: v for k, v in payload.items() if k != "think"}
                with self._client.stream("POST", "/api/chat", json=fallback) as retry_resp:
                    return self._read_stream_chunks(retry_resp, model, start)
            return self._read_stream_chunks(resp, model, start)

    def chat(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: dict[str, Any] | None = None,
        num_ctx: int = 8192,
        temperature: float = 0.2,
        keep_alive: str = "30m",
        num_gpu: int | None = None,
        think: bool | None = None,
        num_predict: int | None = None,
    ) -> ChatResult:
        options: dict[str, Any] = {"num_ctx": num_ctx, "temperature": temperature}
        if num_gpu is not None:
            options["num_gpu"] = num_gpu
        if num_predict is not None:
            options["num_predict"] = num_predict
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": True,
            "options": options,
            "keep_alive": keep_alive,
        }
        if schema is not None:
            payload["format"] = schema
        if think is not None:
            payload["think"] = think
        start = time.perf_counter()
        try:
            chunks, final, first_at = self._stream_chat_payload(payload, model, start)
        except httpx.ConnectError as exc:
            raise self._offline("cannot connect") from exc
        except httpx.TimeoutException as exc:
            raise self._offline(f"no data for {self._read_timeout:.0f}s mid-generation (remote host slow?)") from exc
        except json.JSONDecodeError as exc:
            raise OllamaError(f"Unexpected non-JSON streaming response from Ollama: {exc}") from exc

        end = time.perf_counter()
        stats = RunStats(
            ttft_ms=int(((first_at or end) - start) * 1000),
            total_ms=int((end - start) * 1000),
            prompt_tokens=int(final.get("prompt_eval_count") or 0),
            eval_tokens=int(final.get("eval_count") or 0),
            load_ms=int((final.get("load_duration") or 0) / 1e6),
        )
        return ChatResult(content="".join(chunks), stats=stats)

    def chat_structured(
        self,
        *,
        model: str,
        system: str,
        user: str,
        response_model: type[T],
        num_ctx: int = 8192,
        keep_alive: str = "30m",
        num_predict: int = 1024,
    ) -> tuple[T, RunStats, int]:
        """Validate against a Pydantic model via Ollama `format` (JSON schema).

        Guardrail G2: one corrective retry on malformed output, then a clean
        StructuredOutputError. Returns (validated, stats_of_success, attempts).
        """
        last_error = ""
        for attempt in (1, 2):
            sys_prompt = system
            if attempt == 2:
                sys_prompt += (
                    "\nYour previous reply was invalid. Return ONLY a JSON object matching"
                    " the required schema. No prose, no markdown fences, no commentary."
                )
            result = self.chat(
                model=model,
                system=sys_prompt,
                user=user,
                schema=response_model.model_json_schema(),
                num_ctx=num_ctx,
                keep_alive=keep_alive,
                think=False,
                num_predict=num_predict,
            )
            try:
                cleaned = _strip_think_and_fences(result.content)
                return response_model.model_validate_json(cleaned), result.stats, attempt
            except ValidationError as exc:
                last_error = str(exc).splitlines()[0][:200]
        raise StructuredOutputError(
            f"Local model '{model}' returned invalid structured output twice ({last_error}). "
            "Try a smaller diff/log, or pin a stronger router model in config."
        )

    def embed(
        self,
        *,
        model: str,
        inputs: str | list[str],
        keep_alive: str = "5m",
        num_gpu: int | None = None,
    ) -> list[list[float]]:
        """Generate normalized embedding vectors via Ollama POST /api/embed."""
        payload: dict[str, Any] = {"model": model, "input": inputs, "keep_alive": keep_alive}
        if num_gpu is not None:
            payload["options"] = {"num_gpu": num_gpu}
        try:
            resp = self._client.post("/api/embed", json=payload)
        except httpx.ConnectError as exc:
            raise self._offline("cannot connect") from exc
        except httpx.TimeoutException as exc:
            raise self._offline("embedding request timed out") from exc
        except httpx.HTTPError as exc:
            raise self._offline(f"HTTP error calling /api/embed: {exc}") from exc
        if resp.status_code == 404:
            raise ModelNotFoundError(f"Model '{model}' not found on {self.base_url}. Run: ollama pull {model}")
        if resp.status_code != 200:
            raise OllamaError(f"Ollama /api/embed returned HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            data = resp.json()
        except (ValueError, TypeError) as exc:
            raise OllamaError(f"Invalid JSON from Ollama /api/embed: {exc}") from exc
        embeddings = data.get("embeddings") if isinstance(data, dict) else None
        if not isinstance(embeddings, list) or not embeddings:
            raise OllamaError("Ollama /api/embed response missing 'embeddings' list.")
        return [_validate_float_vec(vec) for vec in embeddings]


def _validate_float_vec(vec: object, *, source: str = "Ollama /api/embed") -> list[float]:
    if not isinstance(vec, list) or not vec:
        raise OllamaError(f"{source} returned an invalid or empty vector.")
    out: list[float] = []
    for item in vec:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise OllamaError(f"{source} returned a non-numeric vector element.")
        val = float(item)
        if not math.isfinite(val):
            raise OllamaError(f"{source} returned a non-finite vector element.")
        out.append(val)
    return out
