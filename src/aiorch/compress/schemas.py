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


def _trim_field(obj: BaseModel, attr: str, budget_tokens: int, root_summary: BaseModel) -> bool:
    """Truncate a text field just enough to fit the budget. Returns True when it changed the value."""
    value = getattr(obj, attr, None)
    if isinstance(value, str) and value:
        over_chars = (estimate_tokens(root_summary.model_dump_json()) - budget_tokens) * 4
        if over_chars > 0:
            setattr(obj, attr, value[: max(0, len(value) - over_chars - 4)].rstrip() + " ...")
            return True
    return False


def _over(summary: BaseModel, budget_tokens: int) -> bool:
    return estimate_tokens(summary.model_dump_json()) > budget_tokens


def _omission_notes(dropped: list[tuple[str, int]], truncated: list[str]) -> list[str]:
    parts = [f"omitted {n} {label}" for label, n in dropped if n]
    if truncated:
        parts.append("truncated " + ", ".join(truncated))
    return ["budget trimmed: " + "; ".join(parts)] if parts else []


def _has_signature(text: str, signatures: set[str] | None) -> bool:
    lowered = text.lower()
    return bool(signatures) and any(sig.lower() in lowered for sig in signatures or ())


def _promote_signature_cause(s: LogSummary, signatures: set[str] | None) -> None:
    """Move the first root cause that cites a known error signature to index 0 before trailing ones are dropped."""
    if not signatures or _has_signature(f"{s.root_causes[0].cause} {s.root_causes[0].evidence}", signatures):
        return
    for idx, hyp in enumerate(s.root_causes[1:], start=1):
        if _has_signature(f"{hyp.cause} {hyp.evidence}", signatures):
            s.root_causes.insert(0, s.root_causes.pop(idx))
            return


def _enforce_log_budget(s: LogSummary, budget_tokens: int, signatures: set[str] | None) -> list[str]:
    dropped_fix = 0
    while s.fix_options and _over(s, budget_tokens):
        s.fix_options.pop()
        dropped_fix += 1
    dropped_causes = 0
    if len(s.root_causes) > 1 and _over(s, budget_tokens):
        _promote_signature_cause(s, signatures)
        while len(s.root_causes) > 1 and _over(s, budget_tokens):
            s.root_causes.pop()
            dropped_causes += 1
    truncated: list[str] = []
    if s.root_causes and _over(s, budget_tokens):
        first = s.root_causes[0]
        keep_evidence = _has_signature(first.evidence, signatures)
        for attr in ("cause", "evidence") if keep_evidence else ("evidence", "cause"):
            if _over(s, budget_tokens) and _trim_field(first, attr, budget_tokens, s):
                truncated.append(attr)
    return _omission_notes([("fix option(s)", dropped_fix), ("root cause(s)", dropped_causes)], truncated)


def _enforce_diff_budget(s: DiffSummary, budget_tokens: int) -> list[str]:
    dropped_risks = 0
    while s.risks and _over(s, budget_tokens):
        s.risks.pop()
        dropped_risks += 1
    dropped_files = 0
    while len(s.files) > 1 and _over(s, budget_tokens):
        s.files.pop()
        dropped_files += 1
    truncated: list[str] = []
    for obj, attr in ((s, "test_notes"), (s, "intent"), (s.files[0] if s.files else s, "change")):
        if _over(s, budget_tokens) and _trim_field(obj, attr, budget_tokens, s):
            truncated.append(attr)
    return _omission_notes([("risk(s)", dropped_risks), ("file(s)", dropped_files)], truncated)


def enforce_budget_with_notes(
    summary: DiffSummary | LogSummary, budget_tokens: int, *, error_signatures: set[str] | None = None
) -> tuple[DiffSummary | LogSummary, list[str]]:
    """Trim optional items, then long text, until the JSON fits. Never drops the last evidence item.

    Returns the trimmed copy plus explicit omission notices (empty when nothing was dropped).
    """
    s = summary.model_copy(deep=True)
    if isinstance(s, LogSummary):
        return s, _enforce_log_budget(s, budget_tokens, error_signatures)
    return s, _enforce_diff_budget(s, budget_tokens)


def enforce_budget(summary: DiffSummary | LogSummary, budget_tokens: int) -> DiffSummary | LogSummary:
    """Backward-compatible wrapper returning only the trimmed summary."""
    return enforce_budget_with_notes(summary, budget_tokens)[0]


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
