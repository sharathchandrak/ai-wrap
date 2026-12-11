"""Bounded, Windows-safe store for scrubbed raw captures (D5-safe, pure stdlib).

A capture is the scrubbed raw diff/log/check output saved under
``.ai-context/local/logs/captures/`` so a cloud agent can read a narrow line slice instead of the
whole text. Nothing is ever written in a repository without ``.ai-context/``.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from aiorch.compress.filtering import normalize_newlines

DEFAULT_MAX_CAPTURE_BYTES = 512_000
DEFAULT_MAX_CAPTURE_FILES = 50
DEFAULT_MAX_CAPTURE_TOTAL_BYTES = 10_485_760

_BANNER_RESERVE = 192  # bytes held back for the omission banner (worst case ~110 bytes)
_POSIX = os.name != "nt"  # module constant so tests can exercise both write branches
_LOCAL_DIR = "local"
_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})


def _context_dir(root: Path) -> Path:
    return root / ".ai-context"


def _telemetry_disabled() -> bool:
    return os.environ.get("AI_WRAP_NO_TELEMETRY", "").strip().lower() in _TRUTHY_ENV


@dataclass
class CaptureSlice:
    """Capture text plus the line mapping needed to translate original line numbers to capture lines."""

    text: str
    truncated: bool = False
    head_lines: int = 0
    omitted_lines: int = 0
    tail_orig_start: int = 1
    banner_lines: int = 0


def captures_dir(root: Path) -> Path:
    return _context_dir(root) / _LOCAL_DIR / "logs" / "captures"


def _byte_clip(raw: bytes, max_bytes: int, total_lines: int) -> CaptureSlice:
    """Fallback for giant single lines / tiny caps: plain byte clip, remapping disabled."""
    return CaptureSlice(
        text=raw[:max_bytes].decode("utf-8", errors="ignore"),
        truncated=True,
        head_lines=0,
        omitted_lines=total_lines,
        tail_orig_start=total_lines + 1,
        banner_lines=0,
    )


def _trim_middle(raw: bytes, total_lines: int, max_bytes: int) -> CaptureSlice:
    avail = max_bytes - _BANNER_RESERVE
    if avail <= 0:
        return _byte_clip(raw, max_bytes, total_lines)
    head_budget = avail // 5
    tail_budget = avail - head_budget
    head_end = raw.rfind(b"\n", 0, head_budget)  # 0x0A never occurs inside a multi-byte UTF-8 sequence
    head = raw[: head_end + 1] if head_end >= 0 else b""
    newline_at = raw.find(b"\n", len(raw) - tail_budget)
    tail = raw[newline_at + 1 :] if newline_at >= 0 else b""
    if not head and not tail:
        return _byte_clip(raw, max_bytes, total_lines)

    head_lines = head.count(b"\n")
    tail_lines = tail.count(b"\n") + 1 if tail else 0
    omitted_lines = max(0, total_lines - head_lines - tail_lines)
    omitted_bytes = len(raw) - len(head) - len(tail)
    banner = f"... ({omitted_lines} lines / {omitted_bytes} bytes omitted from 500KB capture by ai-wrap) ...\n"
    text = head.decode("utf-8", errors="ignore") + banner + tail.decode("utf-8", errors="ignore")
    return CaptureSlice(
        text=text,
        truncated=True,
        head_lines=head_lines,
        omitted_lines=omitted_lines,
        tail_orig_start=total_lines - tail_lines + 1,
        banner_lines=banner.count("\n"),
    )


def bound_capture_text(scrubbed_text: str, *, max_bytes: int = DEFAULT_MAX_CAPTURE_BYTES) -> CaptureSlice:
    """Newline-normalize and, when over ``max_bytes``, keep head 20% + banner + tail 80% on line boundaries."""
    text = normalize_newlines(scrubbed_text)
    total_lines = text.count("\n") + 1  # identical to len(text.split("\n"))
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return CaptureSlice(text=text, truncated=False, head_lines=total_lines, tail_orig_start=1)
    return _trim_middle(raw, total_lines, max_bytes)


def _capture_entries(cap_dir: Path) -> list[tuple[int, str, int, Path]]:
    entries: list[tuple[int, str, int, Path]] = []
    try:
        children = list(cap_dir.iterdir())
    except OSError:
        return entries
    for child in children:
        try:
            if child.suffix != ".log" or child.is_symlink() or not child.is_file():
                continue
            stat = child.stat()
        except OSError:
            continue
        entries.append((stat.st_mtime_ns, child.name, stat.st_size, child))
    return entries


def _evict_captures(cap_dir: Path, *, keep: Path, max_files: int, max_total_bytes: int) -> None:
    entries = _capture_entries(cap_dir)
    count = len(entries)
    total = sum(e[2] for e in entries)
    for _mtime, _name, size, path in sorted(e for e in entries if e[3] != keep):
        if count <= max_files and total <= max_total_bytes:
            return
        try:
            path.unlink()
        except OSError:
            continue
        count -= 1
        total -= size


def _write_private(target: Path, text: str) -> None:
    if _POSIX:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return
    with target.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def write_capture(
    root: Path,
    *,
    kind: Literal["diff", "log", "tier0", "shell"],
    scrubbed_text: str,
    max_bytes: int = DEFAULT_MAX_CAPTURE_BYTES,
    max_files: int = DEFAULT_MAX_CAPTURE_FILES,
    max_total_bytes: int = DEFAULT_MAX_CAPTURE_TOTAL_BYTES,
) -> tuple[str | None, CaptureSlice]:
    """Persist a scrubbed capture. Returns ``(repo-relative POSIX path | None, slice_info)``.

    The path is ``None`` (and nothing is written) in uninitialized repositories or when the disk write fails
    (fail-open). ``slice_info`` is always returned so callers can still label line ranges.
    """
    slice_info = bound_capture_text(scrubbed_text, max_bytes=min(max_bytes, max_total_bytes))
    if _telemetry_disabled() or not _context_dir(root).is_dir():
        return None, slice_info
    cap_dir = captures_dir(root)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = cap_dir / f"{stamp}-{kind}-{secrets.token_hex(3)}.log"
    try:
        cap_dir.mkdir(parents=True, exist_ok=True)
        _write_private(target, slice_info.text)
    except OSError:
        return None, slice_info
    _evict_captures(cap_dir, keep=target, max_files=max_files, max_total_bytes=max_total_bytes)
    return f".ai-context/local/logs/captures/{target.name}", slice_info


def prune_captures(root: Path, *, cutoff_ts: float | None) -> int:
    """Delete direct, non-symlink ``.log`` captures older than ``cutoff_ts`` (all when ``None``)."""
    cap_dir = captures_dir(root)
    if not cap_dir.is_dir():
        return 0
    deleted = 0
    for mtime_ns, _name, _size, path in _capture_entries(cap_dir):
        if cutoff_ts is not None and mtime_ns / 1e9 >= cutoff_ts:
            continue
        try:
            path.unlink()
        except OSError:
            continue
        deleted += 1
    return deleted
