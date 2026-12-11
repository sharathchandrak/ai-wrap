"""Local LLM HTTP runtime protocol and OpenAI-compatible backend (D5-safe)."""

from __future__ import annotations

import json
import time
from typing import Any, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from aiorch.compress.ollama_client import (
    OLLAMA_CAPABILITIES,
    BackendCapabilities,
    ChatResult,
    ModelNotFoundError,
    OllamaClient,
    OllamaError,
    OllamaOfflineError,
    RunStats,
    StructuredOutputError,
    _strip_think_and_fences,
    _validate_float_vec,
    canonical_model_id,
    canonical_ollama_tag,
)
from aiorch.config import GlobalConfig, normalize_openai_v1_url, resolve_embed_runtime, resolve_runtime_url

T = TypeVar("T", bound=BaseModel)

LocalRuntimeError = OllamaError
RuntimeOfflineError = OllamaOfflineError
OllamaBackend = OllamaClient

_OPENAI_COMPAT_CAPABILITIES = BackendCapabilities(
    backend="openai_compat",
    can_pull=False,
    can_inspect_loaded=False,
    can_switch_model=False,
    can_switch_embed=False,
    can_embed=True,
)
_CONTEXT_OVERFLOW_HINTS = ("context", "n_ctx", "too many tokens")

__all__ = [
    "BackendCapabilities",
    "ChatResult",
    "LocalRuntime",
    "LocalRuntimeError",
    "ModelNotFoundError",
    "OLLAMA_CAPABILITIES",
    "OllamaBackend",
    "OllamaClient",
    "OllamaError",
    "OllamaOfflineError",
    "OpenAICompatBackend",
    "RunStats",
    "RuntimeOfflineError",
    "StructuredOutputError",
    "build_capabilities",
    "canonical_model_id",
]


class LocalRuntime(Protocol):
    """Protocol satisfied by local runtime clients (`OllamaClient`, `OpenAICompatBackend`)."""

    base_url: str

    @property
    def capabilities(self) -> BackendCapabilities: ...  # pragma: no cover

    def list_models(self) -> list[str]: ...  # pragma: no cover

    def loaded_models(self) -> set[str]: ...  # pragma: no cover

    def ensure_model(self, model: str) -> str: ...  # pragma: no cover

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
    ) -> tuple[T, RunStats, int]: ...  # pragma: no cover

    def embed(
        self,
        *,
        model: str,
        inputs: str | list[str],
        keep_alive: str = "5m",
        num_gpu: int | None = None,
    ) -> list[list[float]]: ...  # pragma: no cover

    def close(self) -> None: ...  # pragma: no cover

    def __enter__(self) -> LocalRuntime: ...  # pragma: no cover

    def __exit__(self, *exc: object) -> None: ...  # pragma: no cover


def build_capabilities(
    cfg: GlobalConfig,
    *,
    installed_count: int = 0,
    split_embed_count: int = 0,
) -> BackendCapabilities:
    """Compute runtime and split-embed capability flags from config plus optional probe counts."""
    backend = cfg.local_runtime.backend
    embed_spec = resolve_embed_runtime(cfg)
    can_embed = embed_spec is not None
    can_switch_embed = False
    if embed_spec is not None:
        emb_backend, emb_url, _ = embed_spec
        if emb_backend == "ollama":
            can_switch_embed = True
        elif emb_backend == backend and emb_url == resolve_runtime_url(cfg):
            can_switch_embed = installed_count > 1
        else:
            can_switch_embed = split_embed_count > 1
    if backend == "ollama":
        return BackendCapabilities(
            backend="ollama",
            can_pull=True,
            can_inspect_loaded=True,
            can_switch_model=True,
            can_switch_embed=can_switch_embed,
            can_embed=can_embed,
        )
    if backend == "openai_compat":
        return BackendCapabilities(
            backend="openai_compat",
            can_pull=False,
            can_inspect_loaded=False,
            can_switch_model=installed_count > 1,
            can_switch_embed=can_switch_embed,
            can_embed=can_embed,
        )
    return BackendCapabilities(
        backend="none",
        can_pull=False,
        can_inspect_loaded=False,
        can_switch_model=False,
        can_switch_embed=can_switch_embed,
        can_embed=can_embed,
    )


def _match_listed_model(requested: str, listed: list[str]) -> str | None:
    if requested in listed:
        return requested
    if "/" not in requested:
        req_canon = canonical_ollama_tag(requested)
        for item in listed:
            if "/" not in item and canonical_ollama_tag(item) == req_canon:
                return item
    return None


def _is_context_overflow(body_text: str) -> bool:
    low = body_text.lower()
    return any(hint in low for hint in _CONTEXT_OVERFLOW_HINTS)


def _extract_sse_chunk(data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if err := data.get("error"):
        raise LocalRuntimeError(f"OpenAI-compatible stream error: {err}")
    choices = data.get("choices") or []
    piece = ""
    if choices and isinstance(choices[0], dict):
        delta = choices[0].get("delta") or {}
        if isinstance(delta, dict):
            content = delta.get("content")
            if isinstance(content, str):
                piece = content
    usage = data.get("usage")
    return piece, (usage if isinstance(usage, dict) else {})


class OpenAICompatBackend:
    """OpenAI-compatible local runtime client (`llama-server`, LM Studio, vLLM, LocalAI)."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        *,
        api_key: str | None = None,
        connect_timeout: float = 3.0,
        read_timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = normalize_openai_v1_url(base_url)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._read_timeout = read_timeout
        self._cached_models: list[str] | None = None
        self._client = httpx.Client(
            base_url=f"{self.base_url}/",
            headers=headers,
            timeout=httpx.Timeout(read_timeout, connect=connect_timeout),
            transport=transport,
        )

    @property
    def capabilities(self) -> BackendCapabilities:
        return _OPENAI_COMPAT_CAPABILITIES

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> OpenAICompatBackend:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _offline(self, detail: str) -> RuntimeOfflineError:
        return RuntimeOfflineError(
            f"Local OpenAI-compatible runtime problem at {self.base_url}: {detail} "
            "(verify server status or local_runtime.base_url in config.toml)."
        )

    def _map_status_error(self, status_code: int, body: str, *, model: str = "", offline_501: bool = False) -> None:
        if status_code == 404:
            if model:
                raise ModelNotFoundError(f"Model '{model}' not found at {self.base_url}.")
            raise LocalRuntimeError(f"Endpoint returned HTTP 404 at {self.base_url}: {body[:200]}")
        if status_code in (401, 403):
            raise LocalRuntimeError(f"Authentication failed at {self.base_url} (HTTP {status_code}).")
        if status_code == 429 or (status_code >= 500 and (offline_501 or status_code != 501)):
            raise self._offline(f"returned HTTP {status_code}: {body[:200]}")
        raise LocalRuntimeError(f"OpenAI-compatible endpoint returned HTTP {status_code}: {body[:300]}")

    def _fetch_models_raw(self) -> tuple[int, list[str]]:
        try:
            resp = self._client.get("models")
        except httpx.ConnectError as exc:
            raise self._offline("cannot connect") from exc
        except httpx.TimeoutException as exc:
            raise self._offline("connection timed out") from exc
        except httpx.HTTPError as exc:
            raise self._offline(f"HTTP error calling /models: {exc}") from exc
        if resp.status_code in (404, 405):
            return resp.status_code, []
        if resp.status_code != 200:
            self._map_status_error(resp.status_code, resp.text, offline_501=True)
        try:
            payload = resp.json()
        except (ValueError, TypeError) as exc:
            raise LocalRuntimeError(f"Unexpected non-JSON /models response from {self.base_url}: {exc}") from exc
        items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            raise LocalRuntimeError(f"Unexpected /models payload from {self.base_url}.")
        models = sorted(
            {
                str(item["id"])
                for item in items
                if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
            }
        )
        return 200, models

    def list_models(self) -> list[str]:
        status, models = self._fetch_models_raw()
        if status != 200:
            raise LocalRuntimeError(f"OpenAI-compatible /models endpoint returned HTTP {status} at {self.base_url}.")
        self._cached_models = models
        return models

    def loaded_models(self) -> set[str]:
        return set()

    def ensure_model(self, model: str) -> str:
        if self._cached_models is not None:
            listed = self._cached_models
        else:
            status, listed = self._fetch_models_raw()
            if status in (404, 405):
                return model
            self._cached_models = listed
        if not listed:
            return model
        if matched := _match_listed_model(model, listed):
            return matched
        if len(listed) == 1:
            return listed[0]
        raise ModelNotFoundError(
            f"Model '{model}' is not served on {self.base_url}. Available: {', '.join(listed[:8])}"
        )

    def _build_chat_payload(
        self,
        *,
        model: str,
        system: str,
        user: str,
        response_model: type[T],
        num_predict: int,
        use_json_object: bool,
        include_stream_options: bool,
    ) -> dict[str, Any]:
        fmt: dict[str, Any] = (
            {"type": "json_object"}
            if use_json_object
            else {
                "type": "json_schema",
                "json_schema": {
                    "name": response_model.__name__,
                    "schema": response_model.model_json_schema(),
                    "strict": True,
                },
            }
        )
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": True,
            "temperature": 0.2,
            "max_tokens": num_predict,
            "response_format": fmt,
        }
        if include_stream_options:
            payload["stream_options"] = {"include_usage": True}
        return payload

    def _read_json_chat_response(self, resp: httpx.Response, start: float) -> ChatResult:
        raw = resp.read()
        end = time.perf_counter()
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise LocalRuntimeError(f"Invalid JSON from /chat/completions: {exc}") from exc
        choices = data.get("choices") or []
        msg = choices[0].get("message", {}) if choices and isinstance(choices[0], dict) else {}
        content = str(msg.get("content") or "") if isinstance(msg, dict) else ""
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return ChatResult(
            content=content,
            stats=RunStats(
                ttft_ms=int((end - start) * 1000),
                total_ms=int((end - start) * 1000),
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                eval_tokens=int(usage.get("completion_tokens") or 0),
            ),
        )

    def _read_chat_response(self, resp: httpx.Response, start: float) -> ChatResult:
        ctype = resp.headers.get("content-type", "").lower()
        if "application/json" in ctype and "text/event-stream" not in ctype:
            return self._read_json_chat_response(resp, start)
        chunks: list[str] = []
        usage_final: dict[str, Any] = {}
        first_at: float | None = None
        for line in resp.iter_lines():
            if not line.startswith("data:"):
                continue
            raw_data = line[5:].strip()
            if not raw_data:
                continue
            if raw_data == "[DONE]":
                break
            try:
                data = json.loads(raw_data)
            except ValueError as exc:
                raise LocalRuntimeError(f"Unexpected non-JSON SSE event from {self.base_url}: {exc}") from exc
            piece, usage = _extract_sse_chunk(data)
            if piece:
                first_at = first_at or time.perf_counter()
                chunks.append(piece)
            if usage:
                usage_final = usage
        end = time.perf_counter()
        return ChatResult(
            content="".join(chunks),
            stats=RunStats(
                ttft_ms=int(((first_at or end) - start) * 1000),
                total_ms=int((end - start) * 1000),
                prompt_tokens=int(usage_final.get("prompt_tokens") or 0),
                eval_tokens=int(usage_final.get("completion_tokens") or 0),
            ),
        )

    def _stream_with_compat(
        self,
        *,
        model: str,
        system: str,
        user: str,
        response_model: type[T],
        num_predict: int,
        flags: list[bool],
    ) -> ChatResult:
        # flags = [can_downgrade_schema, can_drop_stream_options]
        start = time.perf_counter()
        while True:
            payload = self._build_chat_payload(
                model=model,
                system=system,
                user=user,
                response_model=response_model,
                num_predict=num_predict,
                use_json_object=not flags[0],
                include_stream_options=flags[1],
            )
            try:
                with self._client.stream("POST", "chat/completions", json=payload) as resp:
                    if resp.status_code == 200:
                        return self._read_chat_response(resp, start)
                    body = resp.read().decode("utf-8", errors="replace")[:400]
                    if resp.status_code in (400, 422) and not _is_context_overflow(body):
                        if "stream_options" in body.lower() and flags[1]:
                            flags[1] = False
                            continue
                        if flags[0]:
                            flags[0] = False
                            continue
                        if flags[1]:
                            flags[1] = False
                            continue
                    self._map_status_error(resp.status_code, body, model=model, offline_501=True)
            except httpx.ConnectError as exc:
                raise self._offline("cannot connect") from exc
            except httpx.TimeoutException as exc:
                raise self._offline(f"no data for {self._read_timeout:.0f}s mid-generation") from exc
            except httpx.HTTPError as exc:
                raise self._offline(f"HTTP stream error: {exc}") from exc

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
        del num_ctx, keep_alive
        effective_model = self.ensure_model(model)
        flags = [True, True]  # [can_downgrade_schema, can_drop_stream_options] persisted across G2 retry
        last_error = ""
        for attempt in (1, 2):
            sys_prompt = system
            if attempt == 2:
                sys_prompt += (
                    "\nYour previous reply was invalid. Return ONLY a JSON object matching"
                    " the required schema. No prose, no markdown fences, no commentary."
                )
            result = self._stream_with_compat(
                model=effective_model,
                system=sys_prompt,
                user=user,
                response_model=response_model,
                num_predict=num_predict,
                flags=flags,
            )
            try:
                cleaned = _strip_think_and_fences(result.content)
                return response_model.model_validate_json(cleaned), result.stats, attempt
            except ValidationError as exc:
                last_error = str(exc).splitlines()[0][:200]
        raise StructuredOutputError(
            f"Local model '{effective_model}' returned invalid structured output twice ({last_error})."
        )

    def embed(
        self,
        *,
        model: str,
        inputs: str | list[str],
        keep_alive: str = "5m",
        num_gpu: int | None = None,
    ) -> list[list[float]]:
        del keep_alive, num_gpu
        effective_model = self.ensure_model(model)
        try:
            resp = self._client.post("embeddings", json={"model": effective_model, "input": inputs})
        except httpx.ConnectError as exc:
            raise self._offline("cannot connect") from exc
        except httpx.TimeoutException as exc:
            raise self._offline("embedding request timed out") from exc
        except httpx.HTTPError as exc:
            raise self._offline(f"HTTP error calling /embeddings: {exc}") from exc
        if resp.status_code != 200:
            self._map_status_error(resp.status_code, resp.text, model=effective_model, offline_501=False)
        try:
            payload = resp.json()
        except (ValueError, TypeError) as exc:
            raise LocalRuntimeError(f"Invalid JSON from {self.base_url}/embeddings: {exc}") from exc
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or not rows:
            raise LocalRuntimeError(f"{self.base_url}/embeddings response missing 'data' list.")
        ordered = sorted(
            enumerate(rows),
            key=lambda pair: pair[1].get("index", pair[0]) if isinstance(pair[1], dict) else pair[0],
        )
        vectors = [
            _validate_float_vec(
                item.get("embedding") if isinstance(item, dict) else None,
                source=f"POST {self.base_url}/embeddings",
            )
            for _, item in ordered
        ]
        expected = 1 if isinstance(inputs, str) else len(inputs)
        if len(vectors) != expected:
            raise LocalRuntimeError(
                f"POST {self.base_url}/embeddings returned {len(vectors)} vectors (expected {expected})."
            )
        return vectors
