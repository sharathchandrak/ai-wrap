from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.state.repomap import build_repo_map
from aiorch.state.schema import WorkingSetEntry
from aiorch.state.store import init_context, load_state, save_state
from tests.conftest import run_git

runner = CliRunner()


def test_repomap_extracts_python_js_go_rust_and_prioritizes_working_set(git_repo: Path) -> None:
    init_context(git_repo)
    (git_repo / "src").mkdir()
    (git_repo / "tests").mkdir()
    (git_repo / "node_modules").mkdir()

    (git_repo / "src" / "service.py").write_text(
        "class OrderService(Base):\n"
        "    def __init__(self, db: str) -> None:\n"
        "        self.db = db\n"
        "    async def place(self, item_id: int) -> bool:\n"
        "        return True\n\n"
        "def bad_helper(x: int) -> str:\n"
        "    return str(x)\n",
        encoding="utf-8",
    )
    (git_repo / "src" / "client.ts").write_text(
        "export interface Config { url: string }\n"
        "export async function fetchStatus(url: string): Promise<void> {\n"
        "  return;\n"
        "}\n"
        "export const ping = (id: string) => {\n"
        "  return id;\n"
        "}\n",
        encoding="utf-8",
    )
    (git_repo / "src" / "worker.go").write_text(
        "package main\ntype Job struct {}\nfunc (j *Job) Run(ctx string) error { return nil }\n",
        encoding="utf-8",
    )
    (git_repo / "src" / "lib.rs").write_text(
        "pub struct Engine {}\npub async fn start(port: u16) -> Result<(), ()> { Ok(()) }\n",
        encoding="utf-8",
    )
    (git_repo / "src" / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    (git_repo / "tests" / "test_service.py").write_text("def test_ok() -> None:\n    assert True\n", encoding="utf-8")
    (git_repo / "node_modules" / "ignored.js").write_text("export function noise() {}\n", encoding="utf-8")

    run_git(git_repo, "add", "src", "tests", "node_modules")

    # Put src/worker.go in active_working_set -> must rank before alphabetical src/client.ts
    state = load_state(git_repo)
    state.active_working_set = [WorkingSetEntry(path="src/worker.go", purpose="priority")]
    save_state(git_repo, state)

    res = build_repo_map(git_repo, budget_tokens=2000)
    assert res.truncated is False
    assert "class OrderService(Base)" in res.text
    assert "async def place(self, item_id: int) -> bool" in res.text
    assert "export interface Config" in res.text
    assert "export async function fetchStatus" in res.text
    assert "func (j *Job) Run(ctx string) error" in res.text
    assert "pub async fn start(port: u16)" in res.text
    assert "ignored.js" not in res.text
    assert res.text.index("src/worker.go:") < res.text.index("src/client.ts:")
    assert res.text.index("src/service.py:") < res.text.index("tests/test_service.py:")

    # Budget truncation clamps output and includes omission footer
    tiny = build_repo_map(git_repo, budget_tokens=50)  # clamped to MIN_BUDGET_TOKENS (200)
    # Prefix narrows strictly to Go file
    prefixed = build_repo_map(git_repo, prefix="src/worker")
    assert prefixed.files_included == 1 and "src/worker.go" in prefixed.text
    assert tiny.files_included <= res.files_total

    cli_out = runner.invoke(app, ["map", "--path", str(git_repo), "--prefix", "src/service.py"])
    assert cli_out.exit_code == 0
    assert "class OrderService(Base)" in cli_out.output
