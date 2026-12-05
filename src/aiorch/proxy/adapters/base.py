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

    def close(self) -> None:
        if callable(self.closer):
            self.closer()


class ProviderAdapter(Protocol):
    name: str
    model: str

    def complete(self, payload: dict) -> AdapterResult: ...

    def stream(self, payload: dict) -> AdapterResult: ...

    def close(self) -> None: ...
