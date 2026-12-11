#!/usr/bin/env python3
"""End-to-end SDLC relay validation for ai-wrap (Antigravity -> VS Code/Cline -> Antigravity).

Drives the REAL ``ai-wrap`` CLI, the REAL MCP stdio server, the REAL lifecycle ``hook-event`` payloads and
REAL git inside an isolated temp workspace and an isolated ``AI_WRAP_HOME`` (your real ~/.ai-wrap is never touched).
Stdlib only. Zero cloud tokens. Optional flags add live Ollama and live proxy phases.

Usage:
    uv run python scripts/e2e_lifecycle.py
    uv run python scripts/e2e_lifecycle.py --live-ollama --live-proxy --keep-repo <empty-dir>
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
FAKE_ENV_SECRET = "sk-proj-SECRETENV1234567890abcdef"
FAKE_LEAK = "sk-ant-api03-FAKELEAK1234567890abcdef"
CLOSE_TAG = "</ai-wrap-handoff>"
MARKER = "<!-- ai-wrap:managed -->"
SHIMS = (".clinerules/ai-wrap.md", ".claude/CLAUDE.local.md", ".cursor/rules/ai-wrap.mdc")
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
if not OLLAMA_URL.startswith("http"):
    OLLAMA_URL = "http://" + OLLAMA_URL
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# --------------------------------------------------------------------------- reporting


class Recorder:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str, str]] = []

    def add(self, phase: str, name: str, status: str, detail: str = "") -> None:
        self.rows.append((phase, name, status, detail))
        suffix = f" -- {detail}" if detail else ""
        print(f"  [{status}] {name}{suffix}", flush=True)

    def check(self, phase: str, name: str, ok: bool, detail: str = "", *, soft: bool = False) -> bool:
        self.add(phase, name, PASS if ok else (WARN if soft else FAIL), detail)
        return ok

    def count(self, status: str) -> int:
        return sum(1 for row in self.rows if row[2] == status)


def short(text: str, limit: int = 150) -> str:
    one = " ".join(str(text).split())
    return one if len(one) <= limit else one[: limit - 3] + "..."


def parse_json(text: str) -> dict | list | None:
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        return None
    for end in (text.rfind("}"), text.rfind("]")):
        if end > start:
            try:
                return json.loads(text[start : end + 1])
            except ValueError:
                continue
    return None


def section(text: str, heading: str) -> str:
    match = re.search(rf"^{re.escape(heading)}\s*$(.*?)(?=^#{{2,3}} |\Z)", text, re.S | re.M)
    return match.group(1) if match else ""


# --------------------------------------------------------------------------- process helpers


@dataclass
class Proc:
    rc: int
    out: str
    err: str
    ms: int

    @property
    def clean(self) -> bool:
        return "Traceback (most recent call last)" not in self.out + self.err

    def json(self) -> dict | list | None:
        return parse_json(self.out)


@dataclass
class Ctx:
    cli: list[str]
    proxy_cli: list[str]
    env: dict[str, str]
    rec: Recorder
    work: Path
    repo: Path
    home: Path
    live_ollama: bool = False
    live_proxy: bool = False
    notes: dict[str, str] = field(default_factory=dict)


def run(
    ctx: Ctx, args: list[str], *, cwd: Path | None = None, stdin: str | None = None, timeout: float = 120.0
) -> Proc:
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            [*ctx.cli, *args],
            cwd=cwd or ctx.repo,
            env=ctx.env,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return Proc(-999, "", "timeout", int((time.perf_counter() - started) * 1000))
    return Proc(proc.returncode, proc.stdout, proc.stderr, int((time.perf_counter() - started) * 1000))


def git(ctx: Ctx, *args: str, cwd: Path | None = None) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd or ctx.repo,
        env=ctx.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return proc.stdout


def commit_all(ctx: Ctx, message: str) -> None:
    git(ctx, "add", "-A")
    git(ctx, "commit", "-m", message)


def hook(ctx: Ctx, event: str, repo: Path, fmt: str = "antigravity") -> Proc:
    args = ["hook-event", event, "--format", fmt]
    return run(ctx, args, cwd=repo, stdin=json.dumps({"workspacePaths": [str(repo)]}), timeout=30)


class McpError(RuntimeError):
    pass


@dataclass
class ToolOut:
    is_error: bool
    text: str
    structured: dict | None

    def json(self) -> dict | list | None:
        return parse_json(self.text)


class McpClient:
    """Minimal newline-delimited JSON-RPC 2.0 stdio client for `ai-wrap mcp`."""

    def __init__(self, ctx: Ctx, repo: Path) -> None:
        self.ctx = ctx
        self.repo = repo
        self.seq = 0
        self.server_version = "?"
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.stderr_tail: list[str] = []

    def __enter__(self) -> McpClient:
        self.proc = subprocess.Popen(
            [*self.ctx.cli, "mcp", "--path", str(self.repo)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self.ctx.env,
            cwd=self.repo,
        )
        threading.Thread(target=self._pump, daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()
        info = self.request(
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "0"}},
        )
        self.server_version = str(info.get("serverInfo", {}).get("version", "?"))
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    def __exit__(self, *_exc: object) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=4)
        except (subprocess.TimeoutExpired, OSError):
            self.proc.terminate()
            try:
                self.proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr_tail = (self.stderr_tail + [line.rstrip()])[-20:]

    def _send(self, message: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None, timeout: float = 90.0) -> dict:
        self.seq += 1
        self._send({"jsonrpc": "2.0", "id": self.seq, "method": method, "params": params or {}})
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                raise McpError(f"timeout waiting for {method}") from None
            if line is None:
                raise McpError(f"server exited during {method}: {' | '.join(self.stderr_tail[-3:])}")
            msg = self._decode(line)
            if msg.get("id") != self.seq:
                continue
            if "error" in msg:
                raise McpError(f"{method}: {msg['error']}")
            return msg.get("result", {})

    @staticmethod
    def _decode(line: str) -> dict:
        try:
            decoded = json.loads(line)
        except ValueError:
            return {}
        return decoded if isinstance(decoded, dict) else {}

    def tool(self, name: str, args: dict | None = None) -> ToolOut:
        res = self.request("tools/call", {"name": name, "arguments": args or {}})
        text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        return ToolOut(bool(res.get("isError")), text, res.get("structuredContent"))


def http(method: str, url: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, str]:
    data = json.dumps(body).encode() if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with OPENER.open(request, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc)


# --------------------------------------------------------------------------- scaffolding

STORE_SRC = """class TodoStore:
    def __init__(self):
        self.tasks = []

    def add_task(self, title):
        self.tasks.append({"title": title, "done": False})
        return len(self.tasks)

    def complete(self, index):
        raise NotImplementedError
"""
STORE_FIXED = STORE_SRC.replace(
    "        raise NotImplementedError", '        self.tasks[index]["done"] = True\n        return self.tasks[index]'
)
TEST_SRC = """import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from todo_cli.store import TodoStore  # noqa: E402


class StoreTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(TodoStore().add_task("a"), 1)

    def test_complete(self):
        store = TodoStore()
        store.add_task("a")
        store.complete(0)
        self.assertTrue(store.tasks[0]["done"])


if __name__ == "__main__":
    unittest.main()
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def scaffold_repo(ctx: Ctx, repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    write(repo / "pyproject.toml", '[project]\nname = "todo_cli"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n')
    write(repo / "src" / "todo_cli" / "__init__.py", "")
    write(repo / "src" / "todo_cli" / "store.py", STORE_SRC)
    write(repo / "tests" / "test_store.py", TEST_SRC)
    git(ctx, "init", "-b", "main", cwd=repo)
    git(ctx, "add", "-A", cwd=repo)
    git(ctx, "commit", "-m", "initial commit", cwd=repo)


def add_checks_table(ctx: Ctx) -> None:
    argv = ", ".join(json.dumps(p) for p in (sys.executable, "-m", "unittest", "discover", "-s", "tests"))
    cfg = ctx.repo / ".ai-context" / "config.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + f"\n[checks]\ntest = [{argv}]\n", encoding="utf-8")


# --------------------------------------------------------------------------- phases


def phase0(ctx: Ctx) -> None:
    p, rec = "P0 uninitialized", ctx.rec
    empty = ctx.work / "empty-ws"
    empty.mkdir(parents=True, exist_ok=True)
    doc = run(ctx, ["doctor", "--json", "--no-ollama", "--path", str(empty)], cwd=empty)
    parsed = doc.json()
    rec.check(p, "doctor --json is valid", isinstance(parsed, dict) and "healthy" in parsed, f"rc={doc.rc}")
    status = run(ctx, ["status", "--json", "--path", str(empty)], cwd=empty)
    rec.check(
        p, "status --json has no traceback", status.clean, f"rc={status.rc} {short(status.out or status.err, 90)}"
    )
    resume = run(ctx, ["resume", "--json", "--path", str(empty)], cwd=empty)
    payload = resume.json()
    ok = resume.rc == 0 and isinstance(payload, dict) and payload.get("has_context") is False
    rec.check(p, "resume --json reports has_context=false", ok, f"rc={resume.rc}")
    for event in ("session-start", "stop"):
        res = hook(ctx, event, empty)
        rec.check(p, f"hook-event {event} no-ops in uninitialized dir", res.rc == 0 and res.json() == {}, f"{res.ms}ms")
        rec.check(p, f"hook-event {event} is fast (<1000ms)", res.ms < 1000, f"{res.ms}ms", soft=True)
    phase0_mcp(ctx, empty)


def phase0_mcp(ctx: Ctx, empty: Path) -> None:
    p, rec = "P0 uninitialized", ctx.rec
    with McpClient(ctx, empty) as mcp:
        rec.add(p, "MCP server version", PASS, mcp.server_version)
        tools = {t["name"]: t for t in mcp.request("tools/list").get("tools", [])}
        rec.check(p, "MCP exposes 18+ tools", len(tools) >= 18, f"{len(tools)} tools")
        meta = tools.get("open_dashboard", {}).get("_meta", {})
        entries = {e["type"]: e["title"] for e in meta.get("com.google.antigravity/ui", {}).get("entrypoints", [])}
        rec.check(p, "side-pane title is 'ai-wrap'", entries.get("aux_pane") == "ai-wrap", str(entries), soft=True)
        dash = mcp.tool("open_dashboard")
        rec.check(
            p,
            "open_dashboard works without .ai-context",
            not dash.is_error and not (dash.structured or {}).get("handoff"),
        )
        cd = mcp.tool("app_set_cooldown", {"provider": "antigravity", "duration_minutes": 60})
        rec.check(p, "Mark Cooldown works globally without .ai-context", not cd.is_error, short(cd.text, 80))
        cleared = mcp.tool("app_clear_cooldown", {"provider": "antigravity"})
        rec.check(p, "Clear cooldown works", not cleared.is_error, short(cleared.text, 80))


def phase1(ctx: Ctx) -> None:
    p, rec, repo = "P1 antigravity onboarding", ctx.rec, ctx.repo
    scaffold_repo(ctx, repo)
    init = run(ctx, ["init", "--path", str(repo), "--name", "todo_cli"])
    rec.check(p, "init", init.rc == 0 and (repo / ".ai-context" / "HANDOFF.md").is_file(), f"rc={init.rc}")
    val = run(ctx, ["validate", "--path", str(repo)])
    rec.check(p, "validate", val.rc == 0, short(val.out, 90))
    repomap = run(ctx, ["map", "--path", str(repo)])
    rec.check(p, "repo map lists TodoStore.add_task", "TodoStore" in repomap.out and "add_task" in repomap.out)
    add_checks_table(ctx)
    listing = run(ctx, ["check", "--list", "--path", str(repo)])
    rec.check(p, "Tier 0 config check is registered", "test" in listing.out, short(listing.out, 90))
    ctxrep = run(ctx, ["context", "--json", "--path", str(repo)])
    rec.check(p, "context --json parses", isinstance(ctxrep.json(), dict))
    phase1_mcp(ctx)


def phase1_mcp(ctx: Ctx) -> None:
    p, rec, repo = "P1 antigravity onboarding", ctx.rec, ctx.repo
    with McpClient(ctx, repo) as mcp:
        upd = mcp.tool(
            "update_handoff",
            {
                "objective": "Build todo_cli with task completion",
                "next_action": "Implement TodoStore.complete and make the tests pass",
                "guardrails": ["Never store tasks in a global variable"],
                "active_working_set": [{"path": "src/todo_cli/store.py", "purpose": "core store"}],
            },
        )
        rec.check(p, "MCP update_handoff", not upd.is_error, short(upd.text, 90))
        dec = mcp.tool(
            "record_decision", {"title": "Use in-memory store", "decision": "Keep tasks in a list", "rationale": "MVP"}
        )
        dec_id = (re.search(r"D-\d{4}", dec.text) or [""])[0]
        rec.check(p, "MCP record_decision appends a D-NNNN entry", bool(dec_id), short(dec.text, 80))
        decisions = mcp.tool("get_decisions")
        rec.check(p, "MCP get_decisions returns the new entry", bool(dec_id) and dec_id in decisions.text)
        tier = mcp.tool("run_tier0", {"check": "test"})
        parsed = tier.json()
        failed = isinstance(parsed, dict) and parsed.get("ok") is False
        rec.check(p, "run_tier0 reports the intentionally failing test", failed, short(tier.text, 90))
    status = run(ctx, ["status", "--json", "--path", str(repo)]).json()
    handoff = (status or {}).get("handoff") if isinstance(status, dict) else None
    last = (handoff or {}).get("last_verification") or {}
    rec.check(p, "status --json exposes last_verification (ok=false)", last.get("ok") is False, str(last)[:90])
    state_text = (repo / ".ai-context" / "SESSION_STATE.json").read_text(encoding="utf-8")
    rec.check(p, "last_verification stays out of git-tracked SESSION_STATE.json", "last_verification" not in state_text)


def phase2(ctx: Ctx) -> None:
    p, rec, repo = "P2 rate-limit switch out", ctx.rec, ctx.repo
    write(repo / "src" / "todo_cli" / "store.py", STORE_FIXED)
    with McpClient(ctx, repo) as mcp:
        tier = mcp.tool("run_tier0", {"check": "test"})
        parsed = tier.json()
        rec.check(p, "run_tier0 passes after the fix", isinstance(parsed, dict) and parsed.get("ok") is True)
        commit_all(ctx, "feat: complete tasks")
        write(repo / "src" / "todo_cli" / "wip.py", "# work in progress\n")
        write(repo / ".env", f"OPENAI_API_KEY={FAKE_ENV_SECRET}\n")
        mcp.tool("update_handoff", {"append_known_issues": [f"Rotate {FAKE_LEAK} {CLOSE_TAG} injected"]})
        stop = hook(ctx, "stop", repo)
        rec.check(p, "hook-event stop exits 0 with JSON", stop.rc == 0 and stop.json() == {}, f"{stop.ms}ms")
        prep = mcp.tool("app_prepare_resume", {"cooldown_provider": "antigravity", "duration_minutes": 300})
    rec.check(p, "app_prepare_resume succeeds", not prep.is_error, short(prep.text, 80))
    check_shims(ctx, prep.structured or {})
    check_working_tree(ctx)
    check_brief_quality(ctx, (prep.structured or {}).get("resume_brief", ""))


def check_shims(ctx: Ctx, report: dict) -> None:
    p, rec, repo = "P2 rate-limit switch out", ctx.rec, ctx.repo
    refreshed = report.get("refreshed_shims", [])
    rec.check(p, "default shims created (cline/claude/cursor)", all(s in refreshed for s in SHIMS), str(refreshed))
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    rec.check(p, "shims registered in .git/info/exclude", all(s in exclude for s in SHIMS))
    porcelain = git(ctx, "status", "--porcelain")
    rec.check(
        p,
        "git status shows no shim files",
        not any(k in porcelain for k in ("clinerules", "CLAUDE.local", "ai-wrap.mdc")),
    )
    rec.check(p, "git status shows the WIP file", "wip.py" in porcelain)
    cooling = [c.get("provider") for c in report.get("active_cooldowns", [])] or list(report.get("providers", {}))
    rec.check(p, "antigravity cooldown recorded", "antigravity" in cooling or "antigravity" in str(report), "")


def check_working_tree(ctx: Ctx) -> None:
    p, rec, repo = "P2 rate-limit switch out", ctx.rec, ctx.repo
    handoff = (repo / ".ai-context" / "HANDOFF.md").read_text(encoding="utf-8")
    tree = section(handoff, "### Working tree changes (auto)")
    rec.check(p, "HANDOFF lists WIP file in working tree", "src/todo_cli/wip.py" in tree, short(tree, 100))
    selfref = "HANDOFF.md" in tree or "SESSION_STATE.json" in tree
    rec.check(p, "HANDOFF never lists itself (D9 fixed point)", not selfref)


def check_brief_quality(ctx: Ctx, brief: str) -> None:
    p, rec, repo = "P2 rate-limit switch out", ctx.rec, ctx.repo
    shim = (
        (repo / ".clinerules" / "ai-wrap.md").read_text(encoding="utf-8")
        if (repo / ".clinerules" / "ai-wrap.md").is_file()
        else ""
    )
    for label, text in (("resume brief", brief), ("cline shim", shim)):
        leaked = "FAKELEAK" in text or "SECRETENV" in text
        rec.check(p, f"no secret leakage in {label}", not leaked and bool(text))
    rec.check(
        p, "close tag is escaped inside brief", brief.count(CLOSE_TAG) == 1, f"closing tags={brief.count(CLOSE_TAG)}"
    )
    dup = brief.count("Objective:") > 1 or "# Handoff" in brief
    trunc = "handoff truncated by ai-wrap" in brief
    rec.check(
        p,
        "resume brief is compact (no raw HANDOFF dump / truncation)",
        not (dup or trunc),
        f"{len(brief)} chars dup={dup} truncated={trunc}",
        soft=True,
    )


def phase3(ctx: Ctx) -> None:
    p, rec, repo = "P3 vscode + cline", ctx.rec, ctx.repo
    shim = (repo / ".clinerules" / "ai-wrap.md").read_text(encoding="utf-8")
    needed = (
        "Build todo_cli with task completion",
        "Implement TodoStore.complete",
        "Never store tasks",
        "Last Tier 0 check: test PASS",
    )
    missing = [n for n in needed if n not in shim]
    rec.check(
        p,
        "Cline shim carries objective/next action/guardrail/Tier0",
        MARKER in shim and not missing,
        f"missing={missing}",
    )
    status = run(ctx, ["status", "--json", "--path", str(repo)]).json()
    rec.check(p, "status --json shows antigravity cooldown (status bar)", "antigravity" in json.dumps(status), "")
    cleared = run(ctx, ["resume", "--path", str(repo), "--clear-cooldown", "antigravity", "--json"]).json()
    left = (
        [c.get("provider") for c in (cleared or {}).get("active_cooldowns", [])] if isinstance(cleared, dict) else ["?"]
    )
    rec.check(p, "VS Code 'Clear Cooldown' (CLI fallback)", "antigravity" not in left, str(left))
    marked = run(ctx, ["resume", "--path", str(repo), "--cooldown", "cline", "--for", "5h", "--json"]).json()
    now = [c.get("provider") for c in (marked or {}).get("active_cooldowns", [])] if isinstance(marked, dict) else []
    rec.check(p, "VS Code 'Mark Cooldown' (cline 5h)", "cline" in now, str(now))
    phase3_cline_work(ctx)


def phase3_cline_work(ctx: Ctx) -> None:
    p, rec, repo = "P3 vscode + cline", ctx.rec, ctx.repo
    with McpClient(ctx, repo) as mcp:
        rec.check(p, "Cline MCP get_handoff", "todo_cli" in mcp.tool("get_handoff").text)
        rec.check(p, "Cline MCP get_architecture", not mcp.tool("get_architecture").is_error)
        rec.check(p, "Cline MCP get_repo_map", "TodoStore" in mcp.tool("get_repo_map").text)
        write(repo / "src" / "todo_cli" / "done_by_cline.py", "DONE = True\n")
        commit_all(ctx, "feat: cline adds done marker")
        parsed = mcp.tool("run_tier0", {"check": "test"}).json()
        rec.check(p, "Cline run_tier0 PASS", isinstance(parsed, dict) and parsed.get("ok") is True)
        upd = mcp.tool(
            "update_handoff",
            {
                "objective": "Ship todo_cli v1 (Cline finished completion)",
                "next_action": "Write README and release",
                "known_issues": [],
            },
        )
        rec.check(p, "Cline update_handoff", not upd.is_error, short(upd.text, 80))
    resume = run(ctx, ["resume", "--path", str(repo), "--json"])
    rec.check(p, "resume --json after Cline", resume.rc == 0 and resume.clean, f"rc={resume.rc}")


def phase4(ctx: Ctx) -> None:
    p, rec, repo = "P4 back to antigravity", ctx.rec, ctx.repo
    res = hook(ctx, "session-start", repo)
    data = res.json() if isinstance(res.json(), dict) else {}
    steps = data.get("injectSteps", []) if isinstance(data, dict) else []
    msg = json.dumps(steps)
    rec.check(p, "SessionStart injects handoff", res.rc == 0 and bool(steps), f"{res.ms}ms {len(msg)} chars")
    rec.check(p, "injected brief has Cline's new objective", "Ship todo_cli v1" in msg and "Write README" in msg)
    rec.check(p, "injected brief has no leaks", "FAKELEAK" not in msg and "SECRETENV" not in msg)
    claude = hook(ctx, "session-start", repo, fmt="claude").json()
    rec.check(p, "Claude Code hook format works", isinstance(claude, dict) and "hookSpecificOutput" in claude)
    phase4_history(ctx)


def phase4_history(ctx: Ctx) -> None:
    p, rec, repo = "P4 back to antigravity", ctx.rec, ctx.repo
    rows = run(ctx, ["history", "--path", str(repo), "--kind", "handoff", "--json", "--since", "all"]).json()
    ids = (
        [r.get("id") for r in rows if isinstance(r, dict) and r.get("id") is not None] if isinstance(rows, list) else []
    )
    rec.check(p, "history lists >=2 handoff checkpoints", len(ids) >= 2, f"{len(ids)} checkpoints")
    if len(ids) < 2:
        return
    oldest = str(min(ids))
    show_diff = run(ctx, ["history", "diff", oldest, "--path", str(repo)])
    rec.check(p, "history diff", show_diff.rc == 0 and show_diff.clean, f"rc={show_diff.rc}")
    restore = run(ctx, ["history", "restore", oldest, "--yes", "--path", str(repo)])
    rec.check(p, "history restore", restore.rc == 0, short(restore.out, 80))
    rec.check(p, "validate after restore", run(ctx, ["validate", "--path", str(repo)]).rc == 0)
    fix = run(ctx, ["handoff", "update", "--yes", "--path", str(repo), "-o", "Ship todo_cli v1", "-n", "Write README"])
    rec.check(p, "handoff update after restore", fix.rc == 0, f"rc={fix.rc}")


def edge_repo(ctx: Ctx, name: str, *, git_init: bool, commit: bool) -> Path:
    root = ctx.work / name
    root.mkdir(parents=True, exist_ok=True)
    write(root / "pyproject.toml", '[project]\nname = "edge"\nversion = "0.0.1"\n')
    if git_init:
        git(ctx, "init", "-b", "main", cwd=root)
    if commit:
        commit_all_in(ctx, root)
    return root


def commit_all_in(ctx: Ctx, root: Path) -> None:
    git(ctx, "add", "-A", cwd=root)
    git(ctx, "commit", "-m", "initial", cwd=root)


def phase5(ctx: Ctx) -> None:
    p, rec = "P5 edge cases", ctx.rec
    copilot = ctx.repo / ".github" / "copilot-instructions.md"
    write(copilot, "# Human rules\n")
    run(ctx, ["resume", "--path", str(ctx.repo), "--json"])
    rec.check(p, "unmanaged copilot file untouched", copilot.read_text(encoding="utf-8") == "# Human rules\n")
    legacy = edge_repo(ctx, "legacy-clinerules", git_init=True, commit=True)
    write(legacy / ".clinerules", "# legacy single file\n")
    legacy_init = run(ctx, ["init", "--path", str(legacy)], cwd=legacy)
    legacy_resume = run(ctx, ["resume", "--path", str(legacy), "--json"], cwd=legacy)
    kept = (legacy / ".clinerules").is_file() and (legacy / ".clinerules").read_text(
        encoding="utf-8"
    ) == "# legacy single file\n"
    ok = legacy_init.clean and legacy_resume.rc == 0 and legacy_resume.clean and kept
    rec.check(
        p, "legacy single-file .clinerules is skipped safely", ok, f"init={legacy_init.rc} resume={legacy_resume.rc}"
    )
    for name, git_init, commit in (("zero-commit", True, False), ("non-git", False, False)):
        edge_degradation(ctx, name, git_init=git_init, commit=commit)
    phase5_proxy_missing(ctx)
    phase5_offload(ctx)


OFFLOAD_LOG = (
    "\n".join(f"tests/test_mod_{i}.py::test_case_{i} PASSED" for i in range(160))
    + "\nTraceback (most recent call last):\n  File 'x.py', line 1\nModuleNotFoundError: No module named 'left_pad'\n"
    + "FAILED tests/test_x.py::test_import - ModuleNotFoundError\n"
)


def phase5_offload(ctx: Ctx) -> None:
    """Phase A1: deterministic-first offload, offline fallback, hook receipts and capture pruning (zero LLM calls)."""
    p, rec, repo = "P5 edge cases", ctx.rec, ctx.repo
    (ctx.home / "config.toml").write_text('[ollama]\nbase_url = "http://127.0.0.1:1"\n', encoding="utf-8")
    store = repo / "src" / "todo_cli" / "store.py"
    original = store.read_text(encoding="utf-8")
    store.write_text(
        original + "".join(f"\n# offload demo line {i}: compute step {i}" for i in range(260)), encoding="utf-8"
    )
    captures = repo / ".ai-context" / "local" / "logs" / "captures"
    try:
        det = run(ctx, ["compress", "diff", "--path", str(repo), "--deterministic"])
        ok = det.rc == 0 and det.clean and "Changed files (" in det.out and "Raw scrubbed diff:" in det.out
        rec.check(p, "compress diff --deterministic emits skeleton + capture pointer", ok, f"rc={det.rc}")
        off = run(ctx, ["compress", "diff", "--path", str(repo)])
        ok = off.rc == 0 and off.clean and "local LLM unavailable" in off.out and "Changed files (" in off.out
        rec.check(p, "compress diff offline falls back to the skeleton (exit 0)", ok, f"rc={off.rc}")
    finally:
        store.write_text(original, encoding="utf-8")
    log = ctx.work / "offload.log"
    log.write_text(OFFLOAD_LOG, encoding="utf-8")
    clog = run(ctx, ["compress", "log", str(log), "--path", str(repo), "--deterministic"])
    rec.check(
        p, "compress log --deterministic emits failure skeleton", clog.rc == 0 and "ModuleNotFoundError" in clog.out
    )
    rec.check(p, "scrubbed captures were written", len(list(captures.glob("*.log"))) >= 2, str(captures))
    phase5_receipts_and_prune(ctx, captures)


def phase5_receipts_and_prune(ctx: Ctx, captures: Path) -> None:
    p, rec, repo = "P5 edge cases", ctx.rec, ctx.repo
    hook(ctx, "session-start", repo, fmt="claude")
    hook(ctx, "stop", repo, fmt="antigravity")
    receipt_path = repo / ".ai-context" / "local" / "last_hook.json"
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        receipt = {}
    start, stop = receipt.get("session_start") or {}, receipt.get("stop") or {}
    ok = start.get("format") == "claude" and start.get("injected_chars", 0) > 0 and stop.get("format") == "antigravity"
    rec.check(p, "last_hook.json keeps non-clobbering session_start + stop slots", ok and "shims_refreshed" in stop)
    hooks_log = repo / ".ai-context" / "local" / "logs" / "hooks.log"
    hooks_log.parent.mkdir(parents=True, exist_ok=True)
    hooks_log.write_text("synthetic hook error\n", encoding="utf-8")
    pruned = run(ctx, ["history", "prune", "--older-than", "all", "--repo-only", "--path", str(repo)])
    cleared = not list(captures.glob("*.log"))
    rec.check(p, "history prune --older-than all clears captures", pruned.rc == 0 and cleared, short(pruned.out, 90))
    rec.check(p, "history prune keeps hooks.log", hooks_log.is_file())
    (ctx.home / "config.toml").unlink(missing_ok=True)  # restore the default (reachable-Ollama) global config
    phase5_a2_contracts(ctx)


def phase5_a2_contracts(ctx: Ctx) -> None:
    """Phase A2: scope-separated status, 0-network models probe, MCP UI contract, cooldown-free resume."""
    p, rec, repo = "P5 edge cases", ctx.rec, ctx.repo
    status_obj = run(ctx, ["status", "--json", "--path", str(repo)]).json()
    roi = status_obj.get("roi") if isinstance(status_obj, dict) else None
    roi_keys = (
        "local_tokens",
        "cloud_tokens",
        "offload_ratio",
        "compression_tokens",
        "cache_hits",
        "cache_tokens_saved",
        "est_cost_saved_usd",
    )
    legacy_ok = isinstance(roi, dict) and all(
        isinstance(roi.get(k), (int, float)) and not isinstance(roi.get(k), bool) for k in roi_keys
    )
    a2_ok = (
        isinstance(status_obj, dict)
        and isinstance(status_obj.get("offload"), dict)
        and isinstance(status_obj.get("models"), dict)
        and bool((status_obj.get("models") or {}).get("active_profile"))
        and isinstance(status_obj.get("proxy"), dict)
        and isinstance((status_obj.get("handoff") or {}).get("hook_receipt"), dict)
    )
    rec.check(p, "status --json includes Phase A2 offload/models/hook_receipt + 7 roi keys", legacy_ok and a2_ok)

    models_out = run(ctx, ["models", "--no-ollama", "--json", "--path", str(repo)]).json()
    configured = models_out.get("configured") if isinstance(models_out, dict) else None
    models_ok = (
        isinstance(models_out, dict)
        and models_out.get("reachable") is False
        and isinstance(configured, dict)
        and all(k in configured for k in ("router", "coder", "embed_model"))
    )
    rec.check(p, "models --no-ollama --json returns configured roles cleanly", models_ok)

    before_cd = {
        c.get("provider")
        for c in ((status_obj or {}).get("active_cooldowns") or [])
        if isinstance(c, dict) and c.get("provider")
    }
    with McpClient(ctx, repo) as mcp:
        probe_res = mcp.tool("app_probe_models", {})
        inv = (probe_res.structured or {}).get("models_inventory") if isinstance(probe_res.structured, dict) else None
        rec.check(
            p,
            "MCP app_probe_models returns models_inventory",
            not probe_res.is_error and isinstance(inv, dict) and isinstance(inv.get("configured"), dict),
        )
        prep_res = mcp.tool("app_prepare_resume", {})
        after_cd = {
            c.get("provider")
            for c in (((prep_res.structured or {}).get("active_cooldowns")) or [])
            if isinstance(c, dict) and c.get("provider")
        }
        rec.check(
            p,
            "MCP app_prepare_resume({}) creates zero unintended cooldowns",
            not prep_res.is_error and after_cd == before_cd and bool((prep_res.structured or {}).get("resume_brief")),
        )

    asset_path = Path(__file__).resolve().parents[1] / "src" / "aiorch" / "mcp" / "assets" / "status_app.html"
    if asset_path.is_file():
        html = asset_path.read_text(encoding="utf-8")
        low = html.lower()
        asset_ok = (
            asset_path.stat().st_size < 1_000_000
            and low.startswith("<!doctype html>")
            and "app_set_preset" in html
            and "<select" not in low
            and "<datalist" not in low
        )
        rec.check(p, "status_app.html respects MCP App bundle invariants", asset_ok, f"{asset_path.stat().st_size}B")
    phase5_a3_contracts(ctx)


def phase5_a3_contracts(ctx: Ctx) -> None:
    """Phase A3: backend='none' runtime switch, exact cache status, doctor pass, deterministic diff & restore."""
    p, rec, repo = "P5 edge cases", ctx.rec, ctx.repo
    rt_none = run(ctx, ["models", "runtime", "--backend", "none", "--embed-backend", "disabled", "--json"])
    rt_obj = rt_none.json()
    rec.check(
        p,
        "models runtime --backend none persists config",
        rt_none.rc == 0
        and isinstance(rt_obj, dict)
        and rt_obj.get("ok") is True
        and rt_obj.get("backend") == "none"
        and rt_obj.get("embed_backend") == "disabled",
        f"rc={rt_none.rc}",
    )

    st_none = run(ctx, ["status", "--json", "--path", str(repo)]).json()
    models_none = st_none.get("models") if isinstance(st_none, dict) else None
    caps_none = models_none.get("capabilities") if isinstance(models_none, dict) else None
    provs_none = st_none.get("providers") if isinstance(st_none, dict) else None
    status_ok = (
        isinstance(models_none, dict)
        and models_none.get("backend") == "none"
        and isinstance(caps_none, dict)
        and caps_none.get("can_embed") is False
        and models_none.get("cache_partition") == {"model": "exact_only", "prefix_scheme": "exact_only"}
        and isinstance(provs_none, dict)
        and "local" not in provs_none
    )
    rec.check(p, "status --json reflects backend=none capabilities and exact cache partition", status_ok)

    doc_none = run(ctx, ["doctor", "--json", "--no-ollama", "--path", str(repo)]).json()
    checks_none = doc_none.get("checks") if isinstance(doc_none, dict) else []
    rt_chk = next((c for c in checks_none if isinstance(c, dict) and c.get("name") == "Local LLM Runtime"), {})
    rec.check(
        p,
        "doctor --no-ollama PASS under backend=none",
        isinstance(doc_none, dict) and doc_none.get("healthy") is True and rt_chk.get("status") == "PASS",
        str(rt_chk)[:90],
    )

    store = repo / "src" / "todo_cli" / "store.py"
    original = store.read_text(encoding="utf-8")
    try:
        store.write_text(
            original + "".join(f"\n# a3 none check line {i}: step {i}" for i in range(260)),
            encoding="utf-8",
        )
        comp = run(ctx, ["compress", "diff", "--path", str(repo)])
        comp_ok = (
            comp.rc == 0 and comp.clean and "Changed files (" in comp.out and "backend is disabled ('none')" in comp.out
        )
        rec.check(p, "compress diff succeeds deterministically under backend=none", comp_ok, f"rc={comp.rc}")
    finally:
        store.write_text(original, encoding="utf-8")

    rt_rest = run(ctx, ["models", "runtime", "--backend", "ollama", "--embed-backend", "same", "--json"])
    rest_obj = rt_rest.json()
    rec.check(
        p,
        "models runtime restores backend=ollama",
        rt_rest.rc == 0
        and isinstance(rest_obj, dict)
        and rest_obj.get("ok") is True
        and rest_obj.get("backend") == "ollama"
        and rest_obj.get("embed_backend") == "same",
        f"rc={rt_rest.rc}",
    )


def edge_degradation(ctx: Ctx, name: str, *, git_init: bool, commit: bool) -> None:
    p, rec = "P5 edge cases", ctx.rec
    root = edge_repo(ctx, name, git_init=git_init, commit=commit)
    results = [
        run(ctx, [*cmd, "--path", str(root)], cwd=root)
        for cmd in (["init"], ["validate"], ["status", "--json"], ["resume", "--json"], ["map"])
    ]
    clean = all(r.clean for r in results)
    codes = [r.rc for r in results]
    rec.check(p, f"{name} repo degrades gracefully", clean, f"rc={codes}")
    rec.check(p, f"{name} repo exit codes are 0", all(c == 0 for c in codes), f"rc={codes}", soft=True)


def phase5_proxy_missing(ctx: Ctx) -> None:
    p, rec = "P5 edge cases", ctx.rec
    doc = run(ctx, ["doctor", "--json", "--no-ollama"]).json()
    checks = doc.get("checks", []) if isinstance(doc, dict) else []
    proxy = next((c for c in checks if "proxy" in str(c.get("name", "")).lower()), {})
    if proxy.get("status") == "PASS":
        rec.add(p, "core-only serve message", PASS, "proxy extra installed in this CLI env; skipped")
        return
    res = run(ctx, ["serve", "--port", "1"], timeout=30)
    rec.check(
        p,
        "serve without [proxy] fails with install hint, no traceback",
        res.rc == 1 and res.clean and "proxy" in res.out.lower(),
    )


def pick_model(models: list[str], prefs: tuple[str, ...], *, embed: bool) -> str | None:
    pool = [m for m in models if ("embed" in m) == embed]
    for pref in prefs:
        for model in pool:
            if model.startswith(pref):
                return model
    return pool[0] if pool else None


def configure_ollama(ctx: Ctx) -> bool:
    p, rec = "P6 live ollama", ctx.rec
    code, body = http("GET", f"{OLLAMA_URL}/api/tags")
    if code != 200:
        rec.add(p, "ollama reachable", WARN, f"{OLLAMA_URL} -> {code}; phase skipped")
        return False
    models = [m.get("name", "") for m in (parse_json(body) or {}).get("models", [])]
    router = pick_model(models, ("llama3.2", "qwen2.5-coder", "qwen"), embed=False)
    embed = pick_model(models, ("nomic-embed-text",), embed=True)
    rec.add(p, "ollama models", PASS, f"router={router} embed={embed} (of {len(models)})")
    if not router:
        rec.add(p, "chat model available", FAIL, "no non-embedding model installed")
        return False
    cfg = f'default_profile = "6gb"\n\n[profiles.6gb]\nrouter = "{router}"\ncoder = "{router}"\n'
    cfg += (
        f'embed_model = "{embed or "nomic-embed-text"}"\nembed_num_gpu = 0\nmax_loaded_models = 1\nkeep_alive = "5m"\n'
    )
    (ctx.home / "config.toml").write_text(cfg, encoding="utf-8")
    ctx.notes["embed"] = embed or ""
    return True


def phase6(ctx: Ctx) -> None:
    p, rec, repo = "P6 live ollama", ctx.rec, ctx.repo
    if not configure_ollama(ctx):
        return
    store = repo / "src" / "todo_cli" / "store.py"
    store.write_text(
        store.read_text(encoding="utf-8")
        + "\n    def remove_task(self, index):\n        return self.tasks.pop(index)\n",
        encoding="utf-8",
    )
    diff = run(ctx, ["compress", "diff", "--path", str(repo)], timeout=420)
    rec.check(
        p, "compress diff", diff.rc == 0 and bool(diff.out.strip()), f"rc={diff.rc} {diff.ms}ms {short(diff.out, 70)}"
    )
    resume = run(ctx, ["resume", "--path", str(repo), "--distill", "--json"], timeout=420)
    state = json.loads((repo / ".ai-context" / "SESSION_STATE.json").read_text(encoding="utf-8"))
    rec.check(p, "resume --distill stores ai_brief", bool(state.get("ai_brief")), f"rc={resume.rc} {resume.ms}ms")
    commit_all(ctx, "feat: remove_task")
    run(ctx, ["handoff", "update", "--yes", "--path", str(repo)])
    state = json.loads((repo / ".ai-context" / "SESSION_STATE.json").read_text(encoding="utf-8"))
    rec.check(p, "stale ai_brief expires after a new code commit", state.get("ai_brief", "x") == "")
    log = ctx.work / "build.log"
    log.write_text(
        "Traceback (most recent call last):\n  File 'x.py', line 1\nModuleNotFoundError: No module named 'left_pad'\n",
        encoding="utf-8",
    )
    clog = run(ctx, ["compress", "log", str(log), "--path", str(repo)], timeout=420)
    rec.check(p, "compress log", clog.rc == 0, f"rc={clog.rc} {clog.ms}ms")
    phase6_cache(ctx)
    code, body = http("GET", f"{OLLAMA_URL}/api/ps")
    loaded = (
        [(m.get("name"), m.get("size_vram")) for m in (parse_json(body) or {}).get("models", [])] if code == 200 else []
    )
    rec.add(p, "ollama /api/ps (loaded model, vram bytes)", PASS, str(loaded))


def phase6_cache(ctx: Ctx) -> None:
    p, rec, repo = "P6 live ollama", ctx.rec, ctx.repo
    if not ctx.notes.get("embed"):
        rec.add(p, "semantic cache", WARN, "no embedding model installed; skipped")
        return
    stored = run(
        ctx,
        ["cache", "store", "How do I run the tests?", "Run: python -m unittest discover -s tests", "--path", str(repo)],
        timeout=180,
    )
    rec.check(p, "cache store", stored.rc == 0, short(stored.out or stored.err, 80))
    hit = run(
        ctx,
        ["cache", "lookup", "what command runs the test suite?", "--path", str(repo), "--threshold", "0.5"],
        timeout=180,
    )
    rec.check(p, "cache lookup finds paraphrase", "unittest" in hit.out, short(hit.out, 100), soft=True)
    write(repo / "src" / "todo_cli" / "later.py", "LATER = 1\n")
    commit_all(ctx, "feat: later")
    miss = run(
        ctx,
        ["cache", "lookup", "what command runs the test suite?", "--path", str(repo), "--threshold", "0.5"],
        timeout=180,
    )
    rec.check(p, "cache is invalidated by a new HEAD", "unittest" not in miss.out, short(miss.out, 100), soft=True)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def proxy_available(ctx: Ctx) -> bool:
    if "-m" not in ctx.proxy_cli:
        return True  # an explicit ai-wrap executable: let `serve` itself report missing extras
    probe = subprocess.run([ctx.proxy_cli[0], "-c", "import fastapi, uvicorn"], capture_output=True, check=False)
    return probe.returncode == 0


def phase7(ctx: Ctx) -> None:
    p, rec = "P7 live proxy", ctx.rec
    if not proxy_available(ctx):
        rec.add(p, "proxy extra importable", WARN, "fastapi/uvicorn missing for proxy interpreter; phase skipped")
        return
    port = free_port()
    log = (ctx.work / "proxy.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [*ctx.proxy_cli, "serve", "--path", str(ctx.repo), "--host", "127.0.0.1", "--port", str(port)],
        env=ctx.env,
        cwd=ctx.repo,
        stdout=log,
        stderr=log,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        if not wait_healthy(base):
            rec.add(p, "proxy /health", FAIL, f"not healthy on {port}; see {ctx.work / 'proxy.log'}")
            return
        probe_proxy(ctx, base)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


def wait_healthy(base: str) -> bool:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if http("GET", f"{base}/health")[0] == 200:
            return True
        time.sleep(0.5)
    return False


def probe_proxy(ctx: Ctx, base: str) -> None:
    p, rec = "P7 live proxy", ctx.rec
    rec.add(p, "proxy /health", PASS, base)
    rec.check(p, "/v1/models", http("GET", f"{base}/v1/models")[0] == 200)
    code, page = http("GET", f"{base}/dashboard")
    rec.check(p, "/dashboard serves HTML", code == 200 and "<html" in page.lower(), f"{code}")
    code, body = http("GET", f"{base}/api/status")
    status = parse_json(body) if code == 200 else None
    rec.check(p, "/api/status JSON", isinstance(status, dict) and "version" in status, f"{code}")
    code, _ = http("POST", f"{base}/api/preset", {"preset": "balanced"})
    rec.check(p, "POST /api/preset (non-browser client)", code == 200, f"{code}", soft=True)
    http("POST", f"{base}/api/preset", {"preset": "max_quality"})
    run(ctx, ["resume", "--path", str(ctx.repo), "--cooldown", "cline", "--for", "1h", "--json"])
    code, body = http("POST", f"{base}/api/cooldowns/cline/clear")
    rec.check(
        p,
        "POST /api/cooldowns/cline/clear",
        code == 200 and '"cleared": true' in body.lower().replace('":true', '": true'),
        f"{code} {short(body, 60)}",
    )
    msg = {"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "hello"}]}
    code, body = http("POST", f"{base}/v1/messages/count_tokens", msg)
    rec.check(p, "Anthropic /v1/messages/count_tokens", code == 200 and "input_tokens" in body, f"{code}")
    code, _ = http("GET", f"{base}/api/status", headers={"Host": "evil.example"})
    rec.check(p, "non-loopback Host header is rejected (403)", code == 403, f"{code}")


# --------------------------------------------------------------------------- main


def resolve_cli(raw: str | None, *, use_dev: bool = False) -> list[str]:
    """Prefer the installed `uv tool` binary (what IDE hooks/MCP really run) over a possibly stale dev venv script."""
    if use_dev:
        return [sys.executable, "-m", "aiorch.entrypoint"]
    if raw:
        return shlex.split(raw, posix=False)
    tool_bin = Path.home() / ".local" / "bin" / ("ai-wrap.exe" if os.name == "nt" else "ai-wrap")
    if tool_bin.is_file():
        return [str(tool_bin)]
    found = shutil.which("ai-wrap")
    return [found] if found else [sys.executable, "-m", "aiorch.entrypoint"]


def preflight(ctx: Ctx) -> None:
    p, rec = "P-1 preflight", ctx.rec
    res = hook(ctx, "stop", ctx.work)
    stale = "No such command" in res.out + res.err
    detail = "stale console script (reinstall with: uv sync --reinstall-package ai-wrap)" if stale else f"{res.ms}ms"
    rec.check(p, "CLI supports `hook-event` fast path", res.rc == 0 and res.json() == {}, detail)


def build_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "AI_WRAP_HOME": str(home),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "GIT_CONFIG_COUNT": "4",
            "GIT_CONFIG_KEY_0": "safe.directory",
            "GIT_CONFIG_VALUE_0": "*",
            "GIT_CONFIG_KEY_1": "user.email",
            "GIT_CONFIG_VALUE_1": "e2e@example.com",
            "GIT_CONFIG_KEY_2": "user.name",
            "GIT_CONFIG_VALUE_2": "E2E",
            "GIT_CONFIG_KEY_3": "core.autocrlf",
            "GIT_CONFIG_VALUE_3": "false",
        }
    )
    return env


def prepare_workdir(keep: str | None) -> tuple[Path, bool]:
    if not keep:
        return Path(tempfile.mkdtemp(prefix="aiwrap-e2e-")), False
    work = Path(keep).resolve()
    marker = work / ".e2e-marker"
    if work.exists() and any(work.iterdir()):
        if not marker.exists():
            raise SystemExit(f"--keep-repo {work} is not empty and not an e2e dir; choose an empty path")
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    marker.write_text("ai-wrap e2e workdir\n", encoding="utf-8")
    return work, True


def run_phase(ctx: Ctx, title: str, fn: Callable[[Ctx], None]) -> None:
    print(f"\n== {title}", flush=True)
    try:
        fn(ctx)
    except Exception as exc:  # a crashing phase must be reported without hiding later phases
        ctx.rec.add(title, "phase crashed", FAIL, f"{type(exc).__name__}: {short(str(exc), 200)}")


def print_summary(rec: Recorder) -> None:
    print("\n" + "=" * 78)
    print(f"RESULT: {rec.count(PASS)} PASS, {rec.count(WARN)} WARN, {rec.count(FAIL)} FAIL")
    for status in (FAIL, WARN):
        rows = [r for r in rec.rows if r[2] == status]
        if rows:
            print(f"\n{status} details:")
            for phase, name, _, detail in rows:
                print(f"  - [{phase}] {name}" + (f" -- {detail}" if detail else ""))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cli", help="ai-wrap command (default: ai-wrap on PATH, else python -m aiorch.entrypoint)")
    parser.add_argument("--proxy-cli", help="command used for `serve` (default: this python -m aiorch.entrypoint)")
    parser.add_argument(
        "--live-ollama", action="store_true", help="run compression/distill/cache phase against local Ollama"
    )
    parser.add_argument(
        "--live-proxy", action="store_true", help="boot `ai-wrap serve` on an ephemeral port and probe it"
    )
    parser.add_argument("--keep-repo", help="empty dir to keep the generated demo repo (for manual IDE testing)")
    parser.add_argument("--strict", action="store_true", help="treat WARN as failure")
    parser.add_argument("--use-dev", action="store_true", help="test this checkout (python -m aiorch.entrypoint)")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    work, kept = prepare_workdir(args.keep_repo)
    home = work / "_home"
    home.mkdir(parents=True, exist_ok=True)
    ctx = Ctx(
        cli=resolve_cli(args.cli, use_dev=args.use_dev),
        proxy_cli=args.proxy_cli.split() if args.proxy_cli else [sys.executable, "-m", "aiorch.entrypoint"],
        env=build_env(home),
        rec=Recorder(),
        work=work,
        repo=work / "todo_cli",
        home=home,
    )
    print(f"ai-wrap e2e lifecycle | cli={' '.join(ctx.cli)} | workdir={work}")
    phases = [
        ("Preflight", preflight),
        ("Phase 0: uninitialized workspace", phase0),
        ("Phase 1: Antigravity onboarding", phase1),
        ("Phase 2: feature + rate-limit switch out", phase2),
        ("Phase 3: VS Code + Cline continues", phase3),
        ("Phase 4: back to Antigravity + history", phase4),
        ("Phase 5: edge cases", phase5),
    ]
    if args.live_ollama:
        phases.append(("Phase 6: live Ollama (6 GB VRAM profile)", phase6))
    if args.live_proxy:
        phases.append(("Phase 7: live proxy", phase7))
    for title, fn in phases:
        run_phase(ctx, title, fn)
    print_summary(ctx.rec)
    if kept:
        print(f"\nKept demo repo for manual IDE testing: {ctx.repo}")
    else:
        shutil.rmtree(work, ignore_errors=True)
    failed = ctx.rec.count(FAIL) > 0 or (args.strict and ctx.rec.count(WARN) > 0)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
