"""Pre-first-byte routing and failover engine (guardrail 2).

Every upstream attempt resolves its HTTP status BEFORE the response is handed
to FastAPI. 429/529/5xx and transport errors trigger cooldown + replay against
the next candidate; other 4xx pass through to the client unchanged. Streaming
responses are metered incrementally and record accurate completion/error status.
"""

from __future__ import annotations

import email.utils
import json
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from aiorch.config import GlobalConfig, ProviderConfig, is_local_adapter
from aiorch.proxy.injection import maybe_inject, note_provider
from aiorch.router.rules import RoutingError, build_chain, classify, resolve_forced, strip_tags
from aiorch.router.triage import triage
from aiorch.telemetry.db import (
    get_cooldown,
    record_rate_limit_snapshot,
    record_request,
    set_cooldown,
    usage_ratio,
)
from aiorch.telemetry.usage import estimate_cost_usd


class AllProvidersFailed(RuntimeError):
    pass


@dataclass
class EngineResult:
    status: int
    provider: str
    route_reason: str
    json_body: dict | None = None
    byte_stream: Iterator[bytes] | None = None
    closer: object = None

    def close(self) -> None:
        if callable(self.closer):
            self.closer()


def parse_retry_after(value: str | None, default: float = 300.0) -> float:
    if not value:
        return default
    try:
        return max(1.0, float(value))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return default
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return max(1.0, (dt - datetime.now(UTC)).total_seconds())


def _parse_sse_line(
    line: str,
    prompt: int,
    completion: int,
    effective_model: str,
    stream_status: int,
    stream_error: str,
) -> tuple[int, int, str, int, str]:
    if not line.startswith("data:"):
        return prompt, completion, effective_model, stream_status, stream_error
    raw = line[5:].strip()
    if not raw or raw == "[DONE]":
        return prompt, completion, effective_model, stream_status, stream_error
    try:
        obj = json.loads(raw)
    except ValueError:
        return prompt, completion, effective_model, stream_status, stream_error
    if not isinstance(obj, dict):
        return prompt, completion, effective_model, stream_status, stream_error
    if obj.get("model"):
        effective_model = str(obj["model"])
    if obj.get("error"):
        stream_status = 502
        stream_error = str(obj["error"])[:200]
    usage = obj.get("usage")
    if isinstance(usage, dict):
        try:
            prompt = int(usage.get("prompt_tokens") or prompt)
            completion = int(usage.get("completion_tokens") or completion)
        except (ValueError, TypeError):
            pass
    return prompt, completion, effective_model, stream_status, stream_error


def _metered_stream(
    root: Path,
    provider: str,
    model: str,
    tier: str,
    reason: str,
    started: float,
    failover_from: str | None,
    stream: Iterator[bytes],
    *,
    is_local: bool = False,
    provider_cfg: ProviderConfig | None = None,
    client_tag: str = "",
) -> Iterator[bytes]:
    """Pass SSE bytes through unchanged; parse lines incrementally and log true status."""
    buf = b""
    prompt = completion = 0
    effective_model = model
    stream_status = 200
    stream_error = ""
    try:
        for chunk in stream:
            buf += chunk
            while b"\n" in buf:
                raw_line, buf = buf.split(b"\n", 1)
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r")
                prompt, completion, effective_model, stream_status, stream_error = _parse_sse_line(
                    line, prompt, completion, effective_model, stream_status, stream_error
                )
            yield chunk
        if buf.strip():
            line = buf.decode("utf-8", errors="replace").rstrip("\r")
            prompt, completion, effective_model, stream_status, stream_error = _parse_sse_line(
                line, prompt, completion, effective_model, stream_status, stream_error
            )
    except Exception as exc:
        stream_status = 502
        stream_error = str(exc)[:200]
        raise
    finally:
        est_cost = (
            estimate_cost_usd(effective_model, prompt, completion, provider_cfg=provider_cfg, is_local=is_local)
            if stream_status == 200
            else 0.0
        )
        record_request(
            root,
            provider=provider,
            model=effective_model,
            tier=tier,
            route_reason=reason,
            status=stream_status,
            failover_from=failover_from,
            prompt_tokens=prompt,
            completion_tokens=completion,
            latency_ms=int((time.perf_counter() - started) * 1000),
            error=stream_error,
            is_local=is_local,
            subscription=provider_cfg.subscription if provider_cfg else "",
            client_tag=client_tag,
            est_cost_usd=est_cost,
        )


def _resolve_model_pin(requested_model: str, adapters: dict, providers: dict[str, ProviderConfig]) -> str | None:
    if not requested_model:
        return None
    if requested_model in adapters:
        return requested_model
    for name, _ in sorted(providers.items(), key=lambda kv: kv[1].priority):
        adapter = adapters.get(name)
        if adapter is not None and getattr(adapter, "model", "") == requested_model:
            return name
    local_adapter = adapters.get("local")
    if local_adapter is not None and getattr(local_adapter, "model", "") == requested_model:
        return "local"
    return None


def _select_chain(
    root: Path, cleaned: dict, forced: str | None, adapters: dict, global_cfg: GlobalConfig
) -> tuple[list[str], str, str]:
    routing = global_cfg.routing
    requested_model = str(cleaned.get("model", ""))
    if forced == "cloud":
        resolve_forced(forced, global_cfg.providers, adapters)
        return build_chain("cloud", global_cfg.providers, routing, adapters=adapters), "cloud", "override:@cloud"
    if forced:
        return [resolve_forced(forced, global_cfg.providers, adapters)], "forced", f"override:@{forced}"
    if pinned_provider := _resolve_model_pin(requested_model, adapters, global_cfg.providers):
        return [pinned_provider], "forced", "model-alias"
    tier, reason = classify(cleaned, routing)
    if tier == "triage":
        tier, triage_reason = triage(cleaned, root, global_cfg=global_cfg)
        reason = f"{reason};{triage_reason}"
    return build_chain(tier, global_cfg.providers, routing, adapters=adapters), tier, reason


def _skip_reason(
    root: Path, candidate: str, adapters: dict, global_cfg: GlobalConfig, *, pinned: bool
) -> tuple[object | None, str | None]:
    adapter = adapters.get(candidate)
    if adapter is None:
        return None, f"{candidate}:not-configured"
    if not pinned:
        if get_cooldown(root, candidate):
            return None, f"{candidate}:cooldown"
        provider_cfg = global_cfg.providers.get(candidate)
        if provider_cfg and usage_ratio(root, candidate, provider_cfg) >= global_cfg.routing.failover_threshold:
            return None, f"{candidate}:over-{global_cfg.routing.failover_threshold:.0%}-cap"
    return adapter, None


def _finalize_success(
    root: Path,
    candidate: str,
    adapter: object,
    result: object,
    tier: str,
    reason: str,
    started: float,
    previous_failure: str | None,
    *,
    is_local: bool = False,
    provider_cfg: ProviderConfig | None = None,
    client_tag: str = "",
) -> EngineResult:
    note_provider(root, candidate)
    model_name = getattr(adapter, "model", "")
    if result.byte_stream is not None:  # type: ignore[attr-defined]
        metered = _metered_stream(
            root,
            candidate,
            model_name,
            tier,
            reason,
            started,
            previous_failure,
            result.byte_stream,  # type: ignore[attr-defined]
            is_local=is_local,
            provider_cfg=provider_cfg,
            client_tag=client_tag,
        )
        return EngineResult(
            status=200,
            provider=candidate,
            route_reason=reason,
            byte_stream=metered,
            closer=result.closer,  # type: ignore[attr-defined]
        )
    json_body = result.json_body or {}  # type: ignore[attr-defined]
    effective_model = str(json_body.get("model") or model_name)
    usage = json_body.get("usage") or {}
    p_tok = int(usage.get("prompt_tokens") or 0)
    c_tok = int(usage.get("completion_tokens") or 0)
    est_cost = estimate_cost_usd(effective_model, p_tok, c_tok, provider_cfg=provider_cfg, is_local=is_local)
    record_request(
        root,
        provider=candidate,
        model=effective_model,
        tier=tier,
        route_reason=reason,
        status=200,
        failover_from=previous_failure,
        prompt_tokens=p_tok,
        completion_tokens=c_tok,
        latency_ms=int((time.perf_counter() - started) * 1000),
        is_local=is_local,
        subscription=provider_cfg.subscription if provider_cfg else "",
        client_tag=client_tag,
        est_cost_usd=est_cost,
    )
    return EngineResult(
        status=200,
        provider=candidate,
        route_reason=reason,
        json_body=result.json_body,
        closer=result.closer,  # type: ignore[attr-defined]
    )


def handle_chat(
    root: Path,
    payload: dict,
    *,
    adapters: dict,
    global_cfg: GlobalConfig,
    client_tag: str = "",
) -> EngineResult:
    started = time.perf_counter()
    cleaned, forced = strip_tags(payload)
    stream = bool(cleaned.get("stream"))
    chain, tier, reason = _select_chain(root, cleaned, forced, adapters, global_cfg)
    if not chain:
        raise RoutingError("No provider chain available (configure cloud providers or start Ollama).")

    pinned = len(chain) == 1
    last_error = ""
    previous_failure: str | None = None
    skipped: list[str] = []

    for candidate in chain:
        adapter, skip = _skip_reason(root, candidate, adapters, global_cfg, pinned=pinned)
        if skip or adapter is None:
            skipped.append(skip or f"{candidate}:skipped")
            continue
        attempt_payload = maybe_inject(root, cleaned, candidate, enabled=global_cfg.routing.inject_handoff)
        try:
            result = adapter.stream(attempt_payload) if stream else adapter.complete(attempt_payload)  # type: ignore[attr-defined]
        except httpx.TransportError as exc:
            set_cooldown(root, candidate, 30, "network-error")
            record_request(
                root,
                provider=candidate,
                model=adapter.model,  # type: ignore[attr-defined]
                tier=tier,
                route_reason=reason,
                status=0,
                failover_from=previous_failure,
                error=str(exc)[:200],
                client_tag=client_tag,
            )
            previous_failure = candidate
            last_error = f"{candidate}: {exc}"
            continue

        if limits := getattr(result, "rate_limits", None):
            record_rate_limit_snapshot(candidate, **limits)

        if result.status == 200:
            provider_cfg = global_cfg.providers.get(candidate)
            is_local = candidate == "local" or (provider_cfg is not None and is_local_adapter(provider_cfg.adapter))
            return _finalize_success(
                root,
                candidate,
                adapter,
                result,
                tier,
                reason,
                started,
                previous_failure,
                is_local=is_local,
                provider_cfg=provider_cfg,
                client_tag=client_tag,
            )

        record_request(
            root,
            provider=candidate,
            model=adapter.model,  # type: ignore[attr-defined]
            tier=tier,
            route_reason=reason,
            status=result.status,
            failover_from=previous_failure,
            error=result.error_excerpt[:200],
            latency_ms=int((time.perf_counter() - started) * 1000),
            client_tag=client_tag,
        )
        result.close()
        if result.status in (429, 529) or result.status >= 500:
            set_cooldown(root, candidate, parse_retry_after(result.retry_after), f"HTTP {result.status}")
            previous_failure = candidate
            last_error = f"{candidate}: HTTP {result.status}"
            continue
        return EngineResult(
            status=result.status,
            provider=candidate,
            route_reason=reason,
            json_body=result.json_body or {"error": {"message": result.error_excerpt or "upstream error"}},
        )

    raise AllProvidersFailed(
        "All providers exhausted. "
        + (f"Last error: {last_error}. " if last_error else "")
        + (f"Skipped: {', '.join(skipped)}." if skipped else "")
    )
