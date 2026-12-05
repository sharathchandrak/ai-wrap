"""Structured-output schemas (Ollama `format` JSON schema mode) + budget guard.

Field caps make the ~1,200-token output budget structurally enforceable on a
3B model; ``enforce_budget`` is the deterministic post-check backstop.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

from aiorch.compress.filtering import estimate_tokens

Short = Annotated[str, Field(max_length=300)]
Medium = Annotated[str, Field(max_length=600)]


class FileDigest(BaseModel):
    path: Short
    change: Medium


class DiffSummary(BaseModel):
    intent: Medium
    files: list[FileDigest] = Field(default_factory=list, max_length=25)
    risks: list[Short] = Field(default_factory=list, max_length=8)
    test_notes: Medium = ""


class Hypothesis(BaseModel):
    cause: Medium
    evidence: Medium = ""


class LogSummary(BaseModel):
    severity: Annotated[str, Field(max_length=40)] = "unknown"
    root_causes: list[Hypothesis] = Field(default_factory=list, max_length=4)
    fix_options: list[Medium] = Field(default_factory=list, max_length=6)


def enforce_budget(summary: DiffSummary | LogSummary, budget_tokens: int) -> DiffSummary | LogSummary:
    """Trim list items, then long text fields, until the JSON fits the budget."""
    s = summary.model_copy(deep=True)
    for attr in ("files", "root_causes", "risks", "fix_options"):
        items = getattr(s, attr, None)
        while items and estimate_tokens(s.model_dump_json()) > budget_tokens:
            items.pop()
    if estimate_tokens(s.model_dump_json()) > budget_tokens:
        for attr in ("test_notes", "intent", "evidence"):
            value = getattr(s, attr, None)
            if isinstance(value, str) and value:
                over_chars = (estimate_tokens(s.model_dump_json()) - budget_tokens) * 4
                if over_chars > 0:
                    setattr(s, attr, value[: max(0, len(value) - over_chars - 4)].rstrip() + " ...")
    return s


def render_diff_brief(summary: DiffSummary, *, notes: list[str] | None = None) -> str:
    """Markdown rendering used by the CLI and HANDOFF.md's AI Diff Brief section."""
    lines = [f"**Intent:** {summary.intent}", "", "**Key changes:**"]
    lines += [f"- `{f.path}` - {f.change}" for f in summary.files] or ["- _None reported._"]
    lines += ["", "**Risks:**"]
    lines += [f"- {r}" for r in summary.risks] or ["- _None reported._"]
    if summary.test_notes:
        lines += ["", f"**Verify with:** {summary.test_notes}"]
    if notes:
        lines += ["", "**Input filtering:** " + "; ".join(notes)]
    return "\n".join(lines)


def render_log_brief(summary: LogSummary) -> str:
    lines = [f"**Severity:** {summary.severity}", "", "**Root-cause candidates:**"]
    lines += [f"- {h.cause}" + (f" - evidence: {h.evidence}" if h.evidence else "") for h in summary.root_causes] or [
        "- _None identified._"
    ]
    lines += ["", "**Fix options:**"]
    lines += [f"- {o}" for o in summary.fix_options] or ["- _None suggested._"]
    return "\n".join(lines)
