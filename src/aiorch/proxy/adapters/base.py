"""Adapter contract.

Invariant (guardrail 2): ``complete``/``stream`` return AFTER the upstream HTTP
status is known but BEFORE any bytes are sent to the IDE client. Failover
decisions therefore always happen pre-first-byte; once a byte_stream is handed
to FastAPI, the provider is committed.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

import httpx

# Cloud calls may stream for minutes; the read timeout is a silence cap.
DEFAULT_TIMEOUT = httpx.Timeout(120.0, connect=5.0)


@dataclass
class AdapterResult:
    status: int
    json_body: dict | None = None  # non-streaming: OpenAI chat.completion (or error)
    byte_stream: Iterator[bytes] | None = None  # streaming: OpenAI-format SSE bytes
    retry_after: str | None = None
    error_excerpt: str = ""  # small, key-free snippet for diagnostics
    closer: object = None  # optional callable releasing the upstream response
    rate_limits: dict[str, object] | None = None

    def close(self) -> None:
        if callable(self.closer):
            self.closer()


def _parse_int_header(headers: httpx.Headers, *names: str) -> int | None:
    for name in names:
        raw = headers.get(name)
        if raw is not None and raw.strip().isdigit():
            return int(raw.strip())
    return None


def extract_rate_limit_headers(headers: httpx.Headers) -> dict[str, object] | None:
    """Extract standard Anthropic/OpenAI rate-limit headers when present."""
    rem_req = _parse_int_header(headers, "anthropic-ratelimit-requests-remaining", "x-ratelimit-remaining-requests")
    lim_req = _parse_int_header(headers, "anthropic-ratelimit-requests-limit", "x-ratelimit-limit-requests")
    rem_tok = _parse_int_header(headers, "anthropic-ratelimit-tokens-remaining", "x-ratelimit-remaining-tokens")
    lim_tok = _parse_int_header(headers, "anthropic-ratelimit-tokens-limit", "x-ratelimit-limit-tokens")
    reset_at = (
        headers.get("anthropic-ratelimit-requests-reset")
        or headers.get("anthropic-ratelimit-tokens-reset")
        or headers.get("x-ratelimit-reset-requests")
        or headers.get("x-ratelimit-reset-tokens")
        or ""
    ).strip()
    if rem_req is None and lim_req is None and rem_tok is None and lim_tok is None and not reset_at:
        return None
    return {
        "remaining_requests": rem_req,
        "limit_requests": lim_req,
        "remaining_tokens": rem_tok,
        "limit_tokens": lim_tok,
        "reset_at": reset_at,
    }


class ProviderAdapter(Protocol):
    name: str
    model: str

    def complete(self, payload: dict) -> AdapterResult: ...

    def stream(self, payload: dict) -> AdapterResult: ...

    def close(self) -> None: ...
