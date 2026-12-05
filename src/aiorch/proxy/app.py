"""FastAPI app: OpenAI-compatible localhost proxy (binds loopback only)."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from aiorch import __version__
from aiorch.config import GlobalConfig, load_global_config
from aiorch.proxy.adapters.factory import build_adapters
from aiorch.proxy.engine import AllProvidersFailed, handle_chat
from aiorch.router.rules import RoutingError
from aiorch.telemetry.db import get_cooldown


def create_app(
    root: Path | None = None, *, adapters: dict | None = None, global_cfg: GlobalConfig | None = None
) -> FastAPI:
    root = (root or Path.cwd()).resolve()
    cfg = global_cfg or load_global_config()
    adapter_map = adapters if adapters is not None else build_adapters(cfg)
    app = FastAPI(title="ai-wrap", version=__version__)
    app.state.root = root
    app.state.adapters = adapter_map
    app.state.cfg = cfg

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "version": __version__,
            "preset": cfg.routing.preset,
            "providers": {
                name: {"model": adapter.model, "cooldown_until": get_cooldown(root, name)}
                for name, adapter in adapter_map.items()
            },
        }

    @app.get("/v1/models")
    def models() -> dict:
        seen: dict[str, dict] = {}
        for name, adapter in adapter_map.items():
            seen[name] = {"id": name, "object": "model", "owned_by": "ai-wrap"}
            if adapter.model:
                seen[adapter.model] = {"id": adapter.model, "object": "model", "owned_by": name}
        return {"object": "list", "data": list(seen.values())}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                status_code=400,
                content={"error": {"message": "Request body must be valid JSON.", "type": "invalid_json"}},
            )
        try:
            result = handle_chat(root, payload, adapters=adapter_map, global_cfg=cfg)
        except RoutingError as exc:
            return JSONResponse(status_code=400, content={"error": {"message": str(exc), "type": "routing_error"}})
        except AllProvidersFailed as exc:
            return JSONResponse(
                status_code=503, content={"error": {"message": str(exc), "type": "providers_exhausted"}}
            )
        headers = {"x-ai-wrap-provider": result.provider, "x-ai-wrap-route": result.route_reason}
        if result.byte_stream is not None:
            # Status is already 200 here: failover finished pre-first-byte.
            return StreamingResponse(
                result.byte_stream,
                media_type="text/event-stream",
                headers=headers,
                background=BackgroundTask(result.close),
            )
        return JSONResponse(content=result.json_body, status_code=result.status, headers=headers)

    return app
