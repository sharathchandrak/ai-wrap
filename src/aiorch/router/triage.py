"""Ambiguity-only triage via the local router model (resident-aware for 6 GB VRAM).

Cloud on ANY failure: triage must never block work (guardrail 3).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from aiorch.compress.backend import LocalRuntime
from aiorch.compress.ollama_client import OllamaClient, OllamaError
from aiorch.compress.service import (
    active_profile,
    make_runtime,
)
from aiorch.compress.service import (
    make_client as _service_make_client,
)
from aiorch.config import GlobalConfig, ModelProfile, load_repo_config
from aiorch.router.rules import last_user_text

make_client = _service_make_client
_DEFAULT_MAKE_CLIENT = make_client
_DEFAULT_OLLAMA_CLIENT = OllamaClient

TRIAGE_SYSTEM = (
    "Classify the user's coding-assistant request. "
    "tier='local' for routine tasks (boilerplate, docstrings, summaries, regex, small edits, simple Q&A); "
    "tier='cloud' for complex reasoning (architecture, multi-file refactors, subtle debugging, security). "
    "Return ONLY JSON."
)


class RouteVerdict(BaseModel):
    tier: Literal["local", "cloud"]
    reason: str = ""


def _is_loaded(model: str, loaded: set[str]) -> bool:
    return model in loaded or f"{model}:latest" in loaded


def _build_triage_client(root: Path, global_cfg: GlobalConfig | None) -> tuple[ModelProfile, LocalRuntime | None]:
    if global_cfg is None:
        profile, _ = active_profile(root)
        if make_client is not _DEFAULT_MAKE_CLIENT:
            return profile, make_client()
        return profile, make_runtime()
    repo_cfg = load_repo_config(root)
    profile = global_cfg.profile(repo_cfg.profile)
    if global_cfg.local_runtime.backend == "ollama" and OllamaClient is not _DEFAULT_OLLAMA_CLIENT:
        return profile, OllamaClient(
            global_cfg.ollama.base_url,
            connect_timeout=global_cfg.ollama.connect_timeout_s,
            read_timeout=global_cfg.ollama.read_timeout_s,
        )
    return profile, make_runtime(global_cfg)


def triage(payload: dict, root: Path, *, global_cfg: GlobalConfig | None = None) -> tuple[str, str]:
    """-> (tier, reason). Uses a resident model when max_loaded_models <= 1 to avoid VRAM swaps."""
    try:
        profile, client = _build_triage_client(root, global_cfg)
        if client is None:
            return "cloud", "triage-disabled-no-local-backend"

        with client:
            caps = getattr(client, "capabilities", None)
            triage_model = profile.router
            if (caps is None or caps.can_inspect_loaded) and profile.max_loaded_models <= 1:
                loaded = client.loaded_models()
                if _is_loaded(profile.router, loaded):
                    triage_model = profile.router
                elif _is_loaded(profile.coder, loaded):
                    triage_model = profile.coder
                else:
                    return "cloud", "triage-skipped-cold-vram"
            verdict, _, _ = client.chat_structured(
                model=triage_model,
                system=TRIAGE_SYSTEM,
                user=last_user_text(payload)[:2000],
                response_model=RouteVerdict,
                num_ctx=2048,
                keep_alive="5m",
            )
        return verdict.tier, f"triage:{verdict.reason[:60] or verdict.tier}"
    except (OllamaError, ValueError, OSError):
        return "cloud", "triage-unavailable-default-cloud"
