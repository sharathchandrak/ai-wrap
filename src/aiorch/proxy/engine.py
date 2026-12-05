"""Pre-first-byte routing and failover engine (guardrail 2).

Every upstream attempt resolves its HTTP status BEFORE the response is handed
to FastAPI. 429/529/5xx and network errors trigger cooldown + replay against
the next candidate; other 4xx pass through to the client unchanged. Streaming
responses are metered by a tee that records usage after the stream finishes.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx

from aiorch.config import GlobalConfig
from aiorch.proxy.injection import maybe_inject, note_provider
from aiorch.router.rules import RoutingError, build_chain, classify, resolve_forced, strip_tags
from aiorch.router.triage import triage
from aiorch.telemetry.db import get_cooldown, record_request, set_cooldown, usage_ratio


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
        return default


def _metered_stream(
    root: Path,
    provider: str,
    model: str,
    tier: str,
    reason: str,
    started: float,
    failover_from: str | None,
    stream: Iterator[bytes],
) -> Iterator[bytes]:
    """Pass SSE bytes through unchanged; record usage after the stream ends."""
    tail = b""
    try:
        for chunk in stream:
            tail = (tail + chunk)[-8192:]
            yield chunk
    finally:
        prompt = completion = 0
        for line in tail.decode("utf-8", errors="replace").splitlines():
            if line.startswith("data:") and '"usage"' in line:
                try:
                    usage = json.loads(line[5:].strip()).get("usage") or {}
                    prompt = int(usage.get("prompt_tokens") or prompt)
                    completion = int(usage.get("completion_tokens") or completion)
                except ValueError:
                    pass
        record_request(
            root,
            provider=provider,
            model=model,
            tier=tier,
            route_reason=reason,
            status=200,
            failover_from=failover_from,
            prompt_tokens=prompt,
            completion_tokens=completion,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )


def handle_chat(root: Path, payload: dict, *, adapters: dict, global_cfg: GlobalConfig) -> EngineResult:
    started = time.perf_counter()
    cleaned, forced = strip_tags(payload)
    stream = bool(cleaned.get("stream"))
    routing = global_cfg.routing
    requested_model = str(cleaned.get("model", ""))

    if forced:
        chain = [resolve_forced(forced, global_cfg.providers, adapters)]
        tier, reason = "forced", f"override:@{forced}"
    elif requested_model in adapters:
        chain = [requested_model]  # model-name alias pins the provider
        tier, reason = "forced", "model-alias"
    else:
        tier, reason = classify(cleaned, routing)
        if tier == "triage":
            tier, triage_reason = triage(cleaned, root)
            reason = f"{reason};{triage_reason}"
        chain = build_chain(tier, global_cfg.providers, routing)
    if not chain:
        raise RoutingError("No provider chain available (configure cloud providers or start Ollama).")

    pinned = len(chain) == 1  # explicit user override: no quota filtering, no failover
    last_error = ""
    previous_failure: str | None = None
    skipped: list[str] = []

    for candidate in chain:
        adapter = adapters.get(candidate)
        if adapter is None:
            skipped.append(f"{candidate}:not-configured")
            continue
        if not pinned:
            if get_cooldown(root, candidate):
                skipped.append(f"{candidate}:cooldown")
                continue
            provider_cfg = global_cfg.providers.get(candidate)
            if provider_cfg and usage_ratio(root, candidate, provider_cfg) >= routing.failover_threshold:
                skipped.append(f"{candidate}:over-{routing.failover_threshold:.0%}-cap")
                continue

        attempt_payload = maybe_inject(root, cleaned, candidate, enabled=routing.inject_handoff)
        try:
            result = adapter.stream(attempt_payload) if stream else adapter.complete(attempt_payload)
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            set_cooldown(root, candidate, 30, "network-error")
            record_request(
                root,
                provider=candidate,
                model=adapter.model,
                tier=tier,
                route_reason=reason,
                status=0,
                failover_from=previous_failure,
                error=str(exc)[:200],
            )
            previous_failure = candidate
            last_error = f"{candidate}: {exc}"
            continue

        if result.status == 200:
            note_provider(root, candidate)
            if result.byte_stream is not None:
                metered = _metered_stream(
                    root, candidate, adapter.model, tier, reason, started, previous_failure, result.byte_stream
                )
                return EngineResult(
                    status=200, provider=candidate, route_reason=reason, byte_stream=metered, closer=result.closer
                )
            usage = (result.json_body or {}).get("usage") or {}
            record_request(
                root,
                provider=candidate,
                model=adapter.model,
                tier=tier,
                route_reason=reason,
                status=200,
                failover_from=previous_failure,
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            return EngineResult(
                status=200, provider=candidate, route_reason=reason, json_body=result.json_body, closer=result.closer
            )

        record_request(
            root,
            provider=candidate,
            model=adapter.model,
            tier=tier,
            route_reason=reason,
            status=result.status,
            failover_from=previous_failure,
            error=result.error_excerpt[:200],
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        result.close()
        if result.status in (429, 529) or result.status >= 500:
            set_cooldown(root, candidate, parse_retry_after(result.retry_after), f"HTTP {result.status}")
            previous_failure = candidate
            last_error = f"{candidate}: HTTP {result.status}"
            continue
        # Non-retryable client error: surface upstream's response unchanged.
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
