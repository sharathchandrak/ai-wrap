"""Ambiguity-only triage via the local router model (llama3.2).

Cloud on ANY failure: triage must never block work (guardrail 3).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from aiorch.compress.ollama_client import OllamaError
from aiorch.compress.service import active_profile, make_client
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


def triage(payload: dict, root: Path) -> tuple[str, str]:
    """-> (tier, reason). Uses the profile's router model; 2k-char prompt cap."""
    try:
        profile, _ = active_profile(root)
        with make_client() as client:
            verdict, _, _ = client.chat_structured(
                model=profile.router,
                system=TRIAGE_SYSTEM,
                user=last_user_text(payload)[:2000],
                response_model=RouteVerdict,
                num_ctx=2048,
                keep_alive="5m",
            )
        return verdict.tier, f"triage:{verdict.reason[:60] or verdict.tier}"
    except (OllamaError, ValueError):
        return "cloud", "triage-unavailable-default-cloud"
