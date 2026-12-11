"""FastAPI app: OpenAI-compatible localhost proxy (binds loopback only)."""

from __future__ import annotations

import functools
import secrets
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import anyio
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from aiorch import __version__
from aiorch.config import ConfigError, GlobalConfig, global_config_path, load_global_config, set_global_preset
from aiorch.proxy.adapters.factory import _build_local_adapter, build_adapters
from aiorch.proxy.anthropic_ingress import (
    anthropic_to_openai_request,
    estimate_messages_tokens,
    openai_sse_to_anthropic,
    openai_to_anthropic_response,
)
from aiorch.proxy.dashboard import DASHBOARD_HTML
from aiorch.proxy.engine import AllProvidersFailed, handle_chat
from aiorch.router.rules import RoutingError
from aiorch.status import status_report
from aiorch.telemetry.db import clear_cooldown, get_cooldown

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _is_loopback_host(host_header: str) -> bool:
    raw = host_header.strip().lower()
    if not raw:
        return False
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return False
        host = raw[1:end]
        rest = raw[end + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return False
        return host == "::1"
    if ":" in raw:
        host, _, port = raw.partition(":")
        if not port.isdigit():
            return False
        return host in _LOOPBACK_HOSTS
    return raw in _LOOPBACK_HOSTS


def _check_same_origin(request: Request) -> JSONResponse | None:
    sec_fetch = request.headers.get("sec-fetch-site")
    if sec_fetch is not None and sec_fetch.strip().lower() not in ("same-origin", "none"):
        return JSONResponse(status_code=403, content={"error": {"message": "Forbidden cross-site request"}})
    origin = request.headers.get("origin")
    if origin is not None:
        hostname = (urlparse(origin).hostname or "").lower()
        if hostname not in _LOOPBACK_HOSTS:
            return JSONResponse(status_code=403, content={"error": {"message": "Forbidden origin"}})
    return None


def _chat_response(result) -> JSONResponse | StreamingResponse:
    headers = {"x-ai-wrap-provider": result.provider, "x-ai-wrap-route": result.route_reason}
    if result.byte_stream is not None:
        return StreamingResponse(
            result.byte_stream,
            media_type="text/event-stream",
            headers=headers,
            background=BackgroundTask(result.close),
        )
    return JSONResponse(
        content=result.json_body,
        status_code=result.status,
        headers=headers,
        background=BackgroundTask(result.close),
    )


def _anthropic_error(status: int, err_type: str, message: str, *, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"type": "error", "error": {"type": err_type, "message": message}},
        headers=headers,
    )


def _anthropic_response(result, fallback_model: str) -> JSONResponse | StreamingResponse:
    headers = {"x-ai-wrap-provider": result.provider, "x-ai-wrap-route": result.route_reason}
    if result.byte_stream is not None:
        return StreamingResponse(
            openai_sse_to_anthropic(result.byte_stream, fallback_model),
            media_type="text/event-stream",
            headers=headers,
            background=BackgroundTask(result.close),
        )
    if result.status != 200:
        err = (result.json_body or {}).get("error") or {}
        msg = str(err.get("message") if isinstance(err, dict) else err or "Upstream error")
        return JSONResponse(
            status_code=result.status,
            content={"type": "error", "error": {"type": "api_error", "message": msg}},
            headers=headers,
            background=BackgroundTask(result.close),
        )
    return JSONResponse(
        content=openai_to_anthropic_response(result.json_body or {}, fallback_model),
        status_code=200,
        headers=headers,
        background=BackgroundTask(result.close),
    )


async def _parse_messages_payload(request: Request) -> tuple[dict | None, JSONResponse | None]:
    try:
        payload = await request.json()
    except Exception:
        return None, _anthropic_error(400, "invalid_request_error", "Request body must be valid JSON.")
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        return None, _anthropic_error(
            400, "invalid_request_error", "Request body must be a JSON object with a 'messages' list."
        )
    return payload, None


def _extract_client_tag(request: Request) -> str:
    explicit = (request.headers.get("x-ai-wrap-agent") or "").strip()
    if explicit:
        return explicit[:40]
    ua = (request.headers.get("user-agent") or "").strip()
    if not ua:
        return ""
    return ua.split()[0].split("/", 1)[0][:40]


def _models_listing(adapter_map: dict) -> dict:
    seen: dict[str, dict] = {}
    for name, adapter in list(adapter_map.items()):
        seen[name] = {"id": name, "object": "model", "owned_by": "ai-wrap"}
        if adapter.model:
            seen[adapter.model] = {"id": adapter.model, "object": "model", "owned_by": name}
    return {"object": "list", "data": list(seen.values())}


def _register_proxy_routes(
    app: FastAPI,
    root: Path,
    adapter_map: dict,
    cfg: GlobalConfig,
    *,
    reload_cb: Callable[[], None] | None = None,
) -> None:
    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "version": __version__,
            "preset": cfg.routing.preset,
            "providers": {
                name: {"model": adapter.model, "cooldown_until": get_cooldown(root, name)}
                for name, adapter in list(adapter_map.items())
            },
        }

    @app.get("/v1/models")
    def models() -> dict:
        return _models_listing(adapter_map)

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        if reload_cb is not None:
            reload_cb()
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                status_code=400,
                content={"error": {"message": "Request body must be valid JSON.", "type": "invalid_json"}},
            )
        if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "message": "Request body must be a JSON object with a 'messages' list.",
                        "type": "invalid_request_error",
                    }
                },
            )
        try:
            fn = functools.partial(
                handle_chat,
                root,
                payload,
                adapters=adapter_map,
                global_cfg=cfg,
                client_tag=_extract_client_tag(request),
            )
            result = await anyio.to_thread.run_sync(fn)
        except RoutingError as exc:
            return JSONResponse(status_code=400, content={"error": {"message": str(exc), "type": "routing_error"}})
        except AllProvidersFailed as exc:
            return JSONResponse(
                status_code=503, content={"error": {"message": str(exc), "type": "providers_exhausted"}}
            )
        return _chat_response(result)


def _register_anthropic_routes(
    app: FastAPI,
    root: Path,
    adapter_map: dict,
    cfg: GlobalConfig,
    *,
    reload_cb: Callable[[], None] | None = None,
) -> None:
    @app.post("/v1/messages")
    async def messages(request: Request):
        if reload_cb is not None:
            reload_cb()
        payload, invalid = await _parse_messages_payload(request)
        if invalid is not None or payload is None:
            return invalid
        openai_payload = anthropic_to_openai_request(payload)
        try:
            fn = functools.partial(
                handle_chat,
                root,
                openai_payload,
                adapters=adapter_map,
                global_cfg=cfg,
                client_tag=_extract_client_tag(request),
            )
            result = await anyio.to_thread.run_sync(fn)
        except RoutingError as exc:
            return _anthropic_error(400, "invalid_request_error", str(exc))
        except AllProvidersFailed as exc:
            return _anthropic_error(503, "overloaded_error", str(exc))
        return _anthropic_response(result, str(payload.get("model", "")))

    @app.post("/v1/messages/count_tokens")
    async def count_tokens(request: Request):
        payload, invalid = await _parse_messages_payload(request)
        if invalid is not None or payload is None:
            return invalid
        return {"input_tokens": estimate_messages_tokens(payload)}


def _read_config_stat() -> tuple[int, int] | None:
    try:
        st = global_config_path().stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _sync_local_adapter(
    cfg: GlobalConfig,
    disk_cfg: GlobalConfig,
    adapter_map: dict,
    new_coder: str,
    retired_adapters: list[object] | None,
) -> None:
    runtime_changed = disk_cfg.local_runtime != cfg.local_runtime or disk_cfg.ollama.base_url != cfg.ollama.base_url
    if not runtime_changed:
        local_adapter = adapter_map.get("local")
        if local_adapter is not None and hasattr(local_adapter, "model"):
            local_adapter.model = new_coder
        return
    rebuilt = _build_local_adapter(disk_cfg, None)
    if rebuilt is None:
        prev = adapter_map.pop("local", None)
        if prev is not None and retired_adapters is not None:
            retired_adapters.append(prev)
        return
    rebuilt.model = new_coder
    prev = adapter_map.get("local")
    adapter_map["local"] = rebuilt
    if prev is not None and retired_adapters is not None:
        retired_adapters.append(prev)


def _maybe_reload_config(
    cfg: GlobalConfig,
    adapter_map: dict,
    *,
    watch_config: bool,
    profile_override: str | None,
    reload_lock: threading.Lock,
    stat_box: list[tuple[int, int] | None],
    retired_adapters: list[object] | None = None,
) -> None:
    if not watch_config:
        return
    with reload_lock:
        cur_stat = _read_config_stat()
        if cur_stat is None or cur_stat == stat_box[0]:
            return
        try:
            disk_cfg = load_global_config()
            target = profile_override or disk_cfg.default_profile
            new_coder = disk_cfg.profile(target).coder
        except (OSError, ConfigError):
            return
        _sync_local_adapter(cfg, disk_cfg, adapter_map, new_coder, retired_adapters)
        cfg.profiles = disk_cfg.profiles
        cfg.ollama = disk_cfg.ollama
        cfg.local_runtime = disk_cfg.local_runtime
        cfg.routing.preset = disk_cfg.routing.preset
        if profile_override is None:
            cfg.default_profile = disk_cfg.default_profile
        stat_box[0] = cur_stat


async def _update_preset_request(request: Request, cfg: GlobalConfig):
    if denied := _check_same_origin(request):
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"error": {"message": "Request body must be valid JSON."}})
    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"error": {"message": "Request body must be a JSON object."}})
    try:
        set_global_preset(str(body.get("preset", "")))
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": {"message": str(exc)}})
    cfg.routing.preset = str(body["preset"])
    return {"ok": True, "preset": cfg.routing.preset}


def _register_dashboard_routes(
    app: FastAPI,
    root: Path,
    cfg: GlobalConfig,
    *,
    profile_override: str | None,
    reload_cb: Callable[[], None] | None = None,
) -> None:
    @app.get("/api/status")
    def api_status() -> dict:
        if reload_cb is not None:
            reload_cb()
        return status_report(root, cfg, profile_override=profile_override)

    @app.post("/api/preset")
    async def api_preset(request: Request):
        return await _update_preset_request(request, cfg)

    @app.post("/api/cooldowns/{provider}/clear")
    def api_clear_cooldown(provider: str, request: Request):
        if denied := _check_same_origin(request):
            return denied
        return {"ok": True, "provider": provider, "cleared": clear_cooldown(root, provider)}

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard() -> HTMLResponse:
        nonce = secrets.token_urlsafe(16)
        html = DASHBOARD_HTML.replace("__CSP_NONCE__", nonce)
        return HTMLResponse(
            html,
            headers={
                "Content-Security-Policy": (
                    f"default-src 'none'; style-src 'unsafe-inline'; "
                    f"script-src 'nonce-{nonce}'; connect-src 'self'; frame-ancestors 'none'"
                ),
                "Cache-Control": "no-store",
            },
        )


def create_app(
    root: Path | None = None,
    *,
    adapters: dict | None = None,
    global_cfg: GlobalConfig | None = None,
    profile_override: str | None = None,
) -> FastAPI:
    root = (root or Path.cwd()).resolve()
    cfg = global_cfg or load_global_config()
    if profile_override is not None:
        cfg.profile(profile_override)
        cfg.default_profile = profile_override
    watch_config = global_cfg is None
    last_stat = _read_config_stat() if watch_config else None
    adapter_map = adapters if adapters is not None else build_adapters(cfg)
    reload_lock = threading.Lock()
    stat_box: list[tuple[int, int] | None] = [last_stat]
    retired_adapters: list[object] = []

    def reload_cb() -> None:
        _maybe_reload_config(
            cfg,
            adapter_map,
            watch_config=watch_config,
            profile_override=profile_override,
            reload_lock=reload_lock,
            stat_box=stat_box,
            retired_adapters=retired_adapters,
        )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            for adapter in [*list(adapter_map.values()), *retired_adapters]:
                if hasattr(adapter, "close"):
                    adapter.close()

    app = FastAPI(title="ai-wrap", version=__version__, lifespan=lifespan)
    app.state.root = root
    app.state.adapters = adapter_map
    app.state.cfg = cfg

    @app.middleware("http")
    async def enforce_loopback_host(request: Request, call_next):
        if not _is_loopback_host(request.headers.get("host", "")):
            return JSONResponse(
                status_code=403,
                content={
                    "error": {"message": "Forbidden Host header: proxy is loopback-only", "type": "forbidden_host"}
                },
            )
        return await call_next(request)

    _register_proxy_routes(app, root, adapter_map, cfg, reload_cb=reload_cb)
    _register_anthropic_routes(app, root, adapter_map, cfg, reload_cb=reload_cb)
    _register_dashboard_routes(
        app,
        root,
        cfg,
        profile_override=profile_override,
        reload_cb=reload_cb,
    )
    return app
