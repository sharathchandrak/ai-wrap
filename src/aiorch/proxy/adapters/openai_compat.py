"""Thin pass-through for backends that already speak OpenAI JSON + SSE.

Used for Ollama (``localhost:11434/v1``) and Gemini
(``generativelanguage.googleapis.com/v1beta/openai``). ``tools``/``tool_calls``
pass through untouched; streaming forwards raw upstream bytes verbatim.
"""

from __future__ import annotations

from collections.abc import Iterator

import httpx

from aiorch.proxy.adapters.base import DEFAULT_TIMEOUT, AdapterResult


class OpenAICompatAdapter:
    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        model: str,
        api_key: str | None = None,
        prefer_requested_model: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.name = name
        self.model = model
        self.prefer_requested_model = prefer_requested_model
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=DEFAULT_TIMEOUT,
            transport=transport,
        )

    def _prepare(self, payload: dict, stream: bool) -> dict:
        body = dict(payload)
        if not (self.prefer_requested_model and body.get("model")):
            body["model"] = self.model or body.get("model", "")
        body["stream"] = stream
        if stream and "stream_options" not in body:
            body["stream_options"] = {"include_usage": True}
        return body

    def complete(self, payload: dict) -> AdapterResult:
        resp = self._client.post("/chat/completions", json=self._prepare(payload, False))
        try:
            data = resp.json()
        except ValueError:
            data = {"error": {"message": resp.text[:400]}}
        return AdapterResult(
            status=resp.status_code,
            json_body=data,
            retry_after=resp.headers.get("retry-after"),
            error_excerpt=resp.text[:300],
            closer=resp.close,
        )

    def stream(self, payload: dict) -> AdapterResult:
        request = self._client.build_request("POST", "/chat/completions", json=self._prepare(payload, True))
        resp = self._client.send(request, stream=True)
        if resp.status_code != 200:
            excerpt = resp.read().decode("utf-8", errors="replace")[:400]
            retry_after = resp.headers.get("retry-after")
            resp.close()
            return AdapterResult(status=resp.status_code, retry_after=retry_after, error_excerpt=excerpt)
        return AdapterResult(status=200, byte_stream=self._passthrough(resp), closer=resp.close)

    @staticmethod
    def _passthrough(resp: httpx.Response) -> Iterator[bytes]:
        try:
            if resp.is_stream_consumed:
                # Some transports (httpx.MockTransport) materialize the body
                # eagerly; the bytes are available via read() in that case.
                yield resp.read()
                return
            yield from resp.iter_raw()
        finally:
            resp.close()

    def close(self) -> None:
        self._client.close()
