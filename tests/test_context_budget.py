from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.state.context_budget import analyze_context_budget
from aiorch.state.ide_sync import sync_ide_shims
from aiorch.state.schema import WorkingSetEntry
from aiorch.state.store import init_context, load_state, save_state


def test_context_budget_measures_artifacts_and_flags_warnings(git_repo: Path) -> None:
    init_context(git_repo)
    (git_repo / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    sync_ide_shims(git_repo, targets=["claude"], git_exclude=False)

    state = load_state(git_repo)
    state.active_working_set = [
        WorkingSetEntry(path="app.py", purpose="main"),
        WorkingSetEntry(path="missing.py", purpose="deleted"),
    ]
    save_state(git_repo, state)

    rep = analyze_context_budget(git_repo, window_tokens=2000)
    assert rep["total_tokens"] > 0
    categories = {i["category"] for i in rep["items"]}
    assert {"ai_context", "working_set", "repo_map", "ide_shim:claude"} <= categories
    assert any("missing.py" in w for w in rep["warnings"])
    assert any("window" in w for w in rep["warnings"])
    assert [d["message"] for d in rep["warning_details"]] == rep["warnings"]
    assert {d["code"]: d["target"] for d in rep["warning_details"]}.items() >= {
        "missing_working_set": "missing.py",
        "high_utilization": "context_window",
    }.items()

    res = CliRunner().invoke(app, ["context", "--path", str(git_repo), "--window", "2000", "--json"])
    assert res.exit_code == 0, res.output
    parsed = json.loads(res.output)
    assert parsed["total_tokens"] == rep["total_tokens"]


def test_context_budget_flags_oversized_ide_shim(git_repo: Path) -> None:
    init_context(git_repo)
    (git_repo / "AGENTS.md").write_text("word " * 2200, encoding="utf-8")
    rep = analyze_context_budget(git_repo)
    shim_warnings = [d for d in rep["warning_details"] if d["code"] == "shim_large"]
    assert len(shim_warnings) == 1
    assert shim_warnings[0]["target"] == "AGENTS.md"
    assert shim_warnings[0]["category"] == "ide_shim:agents"
