"""Lean history manager over repo telemetry + handoff checkpoints (D5-safe)."""

from __future__ import annotations

import csv
import difflib
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiorch.compress.captures import prune_captures
from aiorch.state.schema import SessionState
from aiorch.state.store import handoff_path, save_state
from aiorch.telemetry.db import connect, connect_global, db_path, global_db_path
from aiorch.telemetry.usage import parse_since

VALID_HISTORY_KINDS = ("all", "handoff", "request", "compression")
_MODE_TAGS = {"deterministic": "det", "hybrid": "hyb", "deterministic_fallback": "fallback"}


def _request_rows(conn, cutoff_iso: str, provider: str | None, limit: int) -> list[dict]:
    sql = (
        "SELECT id, ts, provider, model, tier, route_reason, status, failover_from,"
        " prompt_tokens, completion_tokens, latency_ms, error"
        " FROM request_log WHERE ts >= ?"
    )
    params: list[object] = [cutoff_iso]
    if provider:
        sql += " AND provider = ?"
        params.append(provider)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [
        {
            "kind": "request",
            "id": int(r["id"]),
            "ts": str(r["ts"]),
            "provider": str(r["provider"] or ""),
            "model": str(r["model"] or ""),
            "status": str(r["status"]),
            "tokens": int(r["prompt_tokens"] or 0) + int(r["completion_tokens"] or 0),
            "summary": (
                f"{r['route_reason'] or '-'}"
                + (f" (from {r['failover_from']})" if r["failover_from"] else "")
                + (f" err={r['error']}" if r["error"] else "")
            ),
        }
        for r in rows
    ]


def _compression_row(r) -> dict:
    raw = int(r["raw_est_tokens"] or 0)
    emitted = int(r["emitted_est_tokens"] or 0)
    saved = int(r["net_tokens_saved"] or 0)
    mode = str(r["mode"] or "")
    if raw > 0:
        tag = _MODE_TAGS.get(mode, mode[:8])
        tokens = emitted
        summary = f"{r['kind']} [{tag}] {raw}->{emitted}t saved={saved}t"
    else:  # legacy v2 row (or a run recorded before offload accounting)
        tokens = int(r["prompt_tokens"] or 0) + int(r["eval_tokens"] or 0)
        summary = f"{r['kind']} in~{r['input_est_tokens']} -> out {r['eval_tokens']} ({r['total_ms']}ms)"
    return {
        "kind": "compression",
        "id": int(r["id"]),
        "ts": str(r["ts"]),
        "provider": "local",
        "model": str(r["model"] or ""),
        "status": str(r["status"]),
        "tokens": tokens,
        "summary": summary,
        "mode": mode,
        "fidelity_status": str(r["fidelity_status"] or ""),
        "raw_est_tokens": raw,
        "emitted_est_tokens": emitted,
        "net_tokens_saved": saved,
    }


def _compression_rows(conn, cutoff_iso: str, limit: int) -> list[dict]:
    rows = conn.execute(
        "SELECT id, ts, kind, model, status, prompt_tokens, eval_tokens, input_est_tokens, total_ms,"
        " mode, fidelity_status, raw_est_tokens, emitted_est_tokens, net_tokens_saved"
        " FROM compression_runs WHERE ts >= ? ORDER BY id DESC LIMIT ?",
        (cutoff_iso, limit),
    ).fetchall()
    return [_compression_row(r) for r in rows]


def _handoff_rows(conn, cutoff_iso: str, limit: int) -> list[dict]:
    rows = conn.execute(
        "SELECT id, ts, head_sha, branch, objective, trigger"
        " FROM handoff_checkpoints WHERE ts >= ? ORDER BY id DESC LIMIT ?",
        (cutoff_iso, limit),
    ).fetchall()
    return [
        {
            "kind": "handoff",
            "id": int(r["id"]),
            "ts": str(r["ts"]),
            "provider": str(r["trigger"] or "update"),
            "model": str(r["branch"] or ""),
            "status": (str(r["head_sha"] or "")[:7] or "n/a"),
            "tokens": 0,
            "summary": str(r["objective"] or "(no objective)"),
        }
        for r in rows
    ]


def query_history(
    root: Path,
    *,
    kind: str = "all",
    provider: str | None = None,
    since: str = "7d",
    limit: int = 30,
) -> list[dict]:
    """Return a unified newest-first timeline across requests, compressions, and handoffs."""
    if kind not in VALID_HISTORY_KINDS:
        raise ValueError(f"Unknown history kind '{kind}'. Choose from: {', '.join(VALID_HISTORY_KINDS)}")
    if not db_path(root).exists():
        return []
    cutoff_iso = parse_since(since).isoformat()
    cap = max(1, limit)
    items: list[dict] = []
    with connect(root) as conn:
        if kind in ("all", "request"):
            items.extend(_request_rows(conn, cutoff_iso, provider, cap))
        if kind in ("all", "compression") and (not provider or provider == "local"):
            items.extend(_compression_rows(conn, cutoff_iso, cap))
        if kind in ("all", "handoff") and not provider:
            items.extend(_handoff_rows(conn, cutoff_iso, cap))
    items.sort(key=lambda row: row["ts"], reverse=True)
    return items[:cap]


def get_checkpoint(root: Path, checkpoint_id: int) -> dict | None:
    if not db_path(root).exists():
        return None
    with connect(root) as conn:
        row = conn.execute(
            "SELECT id, ts, head_sha, branch, objective, next_action, trigger, state_json, handoff_md"
            " FROM handoff_checkpoints WHERE id = ?",
            (checkpoint_id,),
        ).fetchone()
    return dict(row) if row else None


def diff_checkpoint(root: Path, checkpoint_id: int) -> str:
    """Return a unified diff between checkpoint ``checkpoint_id`` and current HANDOFF.md."""
    ckpt = get_checkpoint(root, checkpoint_id)
    if ckpt is None:
        raise ValueError(f"Handoff checkpoint #{checkpoint_id} not found.")
    current_path = handoff_path(root)
    current_text = current_path.read_text(encoding="utf-8") if current_path.exists() else ""
    lines = difflib.unified_diff(
        str(ckpt["handoff_md"]).splitlines(keepends=True),
        current_text.splitlines(keepends=True),
        fromfile=f"checkpoint #{checkpoint_id} ({ckpt['ts']})",
        tofile=".ai-context/HANDOFF.md (current)",
    )
    diff_text = "".join(lines)
    return diff_text or "(no differences from current HANDOFF.md)"


def restore_checkpoint(root: Path, checkpoint_id: int) -> dict:
    """Restore SESSION_STATE.json and HANDOFF.md from a stored handoff checkpoint."""
    ckpt = get_checkpoint(root, checkpoint_id)
    if ckpt is None:
        raise ValueError(f"Handoff checkpoint #{checkpoint_id} not found.")
    state = SessionState.model_validate_json(str(ckpt["state_json"]))
    save_state(root, state, record_checkpoint=False)
    return {
        "restored_id": checkpoint_id,
        "ts": ckpt["ts"],
        "head_sha": ckpt["head_sha"],
        "objective": state.current_objective,
    }


def format_history_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    fields = ["kind", "id", "ts", "provider", "model", "status", "tokens", "summary"]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def _prune_local_db(
    root: Path,
    cutoff_iso: str,
    cutoff_day: str,
    *,
    is_all: bool,
    metrics_only: bool,
    counts: dict[str, int],
) -> None:
    tables = (
        ("request_log", "compression_runs")
        if metrics_only
        else ("request_log", "compression_runs", "handoff_checkpoints")
    )
    with connect(root) as conn:
        for table in tables:
            cur = conn.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff_iso,))
            counts[table] = int(cur.rowcount or 0)
        if is_all:
            cur = conn.execute("DELETE FROM savings_daily")
        else:
            cur = conn.execute("DELETE FROM savings_daily WHERE day < ?", (cutoff_day,))
        counts["savings_daily"] = int(cur.rowcount or 0)


def prune_history(
    root: Path,
    *,
    older_than: str = "30d",
    include_global: bool = True,
    metrics_only: bool = False,
) -> dict[str, int]:
    """Delete telemetry/checkpoint rows older than ``older_than``; returns deleted row counts."""
    is_all = older_than.strip().lower() == "all"
    cutoff_dt = (datetime.now(UTC) + timedelta(seconds=1)) if is_all else parse_since(older_than)
    cutoff_iso = cutoff_dt.isoformat()

    counts = {
        "request_log": 0,
        "compression_runs": 0,
        "handoff_checkpoints": 0,
        "savings_daily": 0,
        "quota_events": 0,
        "captures": 0,
    }
    if db_path(root).exists():
        _prune_local_db(
            root,
            cutoff_iso,
            cutoff_dt.strftime("%Y-%m-%d"),
            is_all=is_all,
            metrics_only=metrics_only,
            counts=counts,
        )
    counts["captures"] = prune_captures(root, cutoff_ts=None if is_all else cutoff_dt.timestamp())
    if include_global and global_db_path().exists():
        with connect_global() as gconn:
            cur = gconn.execute("DELETE FROM quota_events WHERE ts < ?", (cutoff_iso,))
            counts["quota_events"] = int(cur.rowcount or 0)
    return counts
