"""Ambiguity-only triage via the local router model (resident-aware for 6 GB VRAM).

Cloud on ANY failure: triage must never block work (guardrail 3).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from aiorch.compress.ollama_client import OllamaClient, OllamaError
from aiorch.compress.service import active_profile, make_client
from aiorch.config import GlobalConfig, load_repo_config
from aiorch.router.rules import last_user_text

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


def triage(payload: dict, root: Path, *, global_cfg: GlobalConfig | None = None) -> tuple[str, str]:
    """-> (tier, reason). Uses a resident model when max_loaded_models <= 1 to avoid VRAM swaps."""
    try:
        if global_cfg is None:
            profile, _ = active_profile(root)
            client = make_client()
        else:
            repo_cfg = load_repo_config(root)
            profile = global_cfg.profile(repo_cfg.profile)
            client = OllamaClient(
                global_cfg.ollama.base_url,
                connect_timeout=global_cfg.ollama.connect_timeout_s,
                read_timeout=global_cfg.ollama.read_timeout_s,
            )

        with client:
            triage_model = profile.router
            if profile.max_loaded_models <= 1:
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
