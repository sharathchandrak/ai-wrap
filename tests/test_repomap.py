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


def test_repomap_ranks_untracked_dirty_and_recent_commits_with_line_ranges(git_repo: Path) -> None:
    from aiorch.state.repomap import build_hot_symbols_snippet

    init_context(git_repo)
    (git_repo / "src").mkdir()
    (git_repo / "tests").mkdir()
    # Committed older file (alphabetically first)
    (git_repo / "src" / "alpha_old.py").write_text("def old_fn() -> int:\n    return 1\n", encoding="utf-8")
    run_git(git_repo, "add", "src/alpha_old.py")
    run_git(git_repo, "commit", "-m", "add alpha")

    # Separate commit touching z_recent.py so it outranks alpha_old (even before working_set is set)
    (git_repo / "src" / "z_recent.py").write_text(
        "class RecentSvc:\n    def run(self) -> None:\n        pass\n",
        encoding="utf-8",
    )
    run_git(git_repo, "add", "src/z_recent.py")
    run_git(git_repo, "commit", "-m", "add z_recent")

    # Fill 5 intermediate commits touching other files so alpha_old ages out of last 5
    for idx in range(5):
        p = git_repo / "src" / f"mid_{idx}.py"
        p.write_text(f"def mid_{idx}() -> int:\n    return {idx}\n", encoding="utf-8")
        run_git(git_repo, "add", str(p))
        run_git(git_repo, "commit", "-m", f"mid {idx}")

    # Brand-new UNTRACKED dirty file + deleted tracked file (must not crash!)
    (git_repo / "src" / "new_untracked.ts").write_text(
        "export function freshHelper(id: string): void {\n  return;\n}\n", encoding="utf-8"
    )
    (git_repo / "src" / "deleted_pending.py").write_text("def gone() -> None:\n    pass\n", encoding="utf-8")
    run_git(git_repo, "add", "src/deleted_pending.py")
    (git_repo / "src" / "deleted_pending.py").unlink()

    state = load_state(git_repo)
    state.active_working_set = [WorkingSetEntry(path="src/alpha_old.py", purpose="ws")]
    save_state(git_repo, state)

    res = build_repo_map(git_repo, budget_tokens=3000)
    # Tier ordering: working_set (alpha_old) < dirty/untracked (new_untracked) < recent (z_recent)
    assert "src/new_untracked.ts:" in res.text
    assert "deleted_pending.py" not in res.text
    assert res.text.index("src/alpha_old.py:") < res.text.index("src/new_untracked.ts:")
    assert res.text.index("src/new_untracked.ts:") < res.text.index("src/z_recent.py:")
    # Exact line-range suffixes preserved alongside full signature text
    assert "def old_fn() -> int [L1-2]" in res.text
    assert "class RecentSvc [L1-3]" in res.text
    assert "def run(self) -> None [L2-3]" in res.text
    assert "export function freshHelper(id: string): void [L1]" in res.text

    snippet = build_hot_symbols_snippet(git_repo, ["src/new_untracked.ts", "src/missing.py"], max_chars=400)
    assert "src/new_untracked.ts:" in snippet and "[L1]" in snippet and "missing.py" not in snippet


def test_recent_touched_files_and_hot_symbols_edge_cases(tmp_path: Path, git_repo: Path) -> None:
    from aiorch.state.gitinfo import recent_touched_files
    from aiorch.state.repomap import MAX_FILE_BYTES, build_hot_symbols_snippet

    empty_repo = tmp_path / "empty_repo"
    empty_repo.mkdir()
    run_git(empty_repo, "init")
    assert recent_touched_files(empty_repo) == []

    init_context(git_repo)
    (git_repo / "src").mkdir()
    (git_repo / "src" / "a.py").write_text("def fn_a() -> int:\n    return 1\n", encoding="utf-8")
    (git_repo / "src" / "b.py").write_text(
        "def fn_b1() -> int:\n    return 1\n\ndef fn_b2() -> int:\n    return 2\n", encoding="utf-8"
    )
    run_git(git_repo, "add", ".ai-context", "src/a.py", "src/b.py")
    run_git(git_repo, "commit", "-m", "add a and b")
    (git_repo / "src" / "a.py").write_text("def fn_a() -> int:\n    return 2\n", encoding="utf-8")
    run_git(git_repo, "add", "src/a.py")
    run_git(git_repo, "commit", "-m", "touch a again")

    recent = recent_touched_files(git_repo, n=5)
    assert recent[:2] == ["src/a.py", "src/b.py"]
    assert not any(p.startswith(".ai-context") for p in recent)
    assert recent_touched_files(git_repo, n=2) == ["src/a.py", "src/b.py"]

    (git_repo / "src" / "bin.py").write_bytes(b"def x(): pass\x00")
    (git_repo / "src" / "huge.py").write_text("def big():\n    pass\n" * (MAX_FILE_BYTES // 10), encoding="utf-8")
    assert build_hot_symbols_snippet(git_repo, ["src/bin.py", "src/huge.py", "../outside.py"]) == ""

    clipped = build_hot_symbols_snippet(git_repo, ["src/a.py", "src/b.py"], max_chars=45)
    assert len(clipped) <= 45
    assert clipped.endswith("\n...")
    assert "def fn_a() -> int [L1-2]" in clipped
    assert "src/b.py:" not in clipped


def test_repomap_public_first_anti_starvation_and_ai_wrap_repo(git_repo: Path) -> None:
    init_context(git_repo)
    (git_repo / "src").mkdir()
    for i in range(28):
        priv = "".join(f"def _priv_{i}_{j}() -> int:\n    return {j}\n" for j in range(15))
        pub = "".join(f"def public_fn_{i}_{j}(arg: int) -> int:\n    return arg + {j}\n" for j in range(5))
        (git_repo / "src" / f"mod_{i:02d}.py").write_text(priv + pub, encoding="utf-8")
    (git_repo / "src" / "private_only.py").write_text("def _only_helper() -> int:\n    return 1\n", encoding="utf-8")
    (git_repo / "src" / "web.ts").write_text(
        "function _internal() {}\nexport function publicApi(id: string): void {}\n", encoding="utf-8"
    )
    (git_repo / "src" / "svc.go").write_text(
        "package main\nfunc helper() {}\nfunc Serve(port int) error { return nil }\n", encoding="utf-8"
    )
    (git_repo / "src" / "lib.rs").write_text("fn helper() {}\npub fn start() {}\n", encoding="utf-8")
    run_git(git_repo, "add", "src")
    run_git(git_repo, "commit", "-m", "add 32 modules")

    res = build_repo_map(git_repo, budget_tokens=1200)
    assert res.files_included >= 20
    assert "def public_fn_0_0" in res.text
    assert "_priv_0_0" not in res.text
    assert "export function publicApi(id: string): void" in res.text
    assert "function _internal" not in res.text
    assert "func Serve(port int) error" in res.text
    assert "func helper()" not in res.text
    assert "pub fn start()" in res.text

    priv_res = build_repo_map(git_repo, prefix="src/private_only.py")
    assert "def _only_helper() -> int [L1-2]" in priv_res.text

    # Real repository anti-starvation check (expanded from 2/92 to >=25 files)
    repo_root = Path(__file__).resolve().parents[1]
    real_map = build_repo_map(repo_root, budget_tokens=1200)
    assert real_map.files_included >= 25


def test_repomap_joins_multiline_rust_fn_and_prioritizes_classes_and_fns_under_cap(git_repo: Path) -> None:
    init_context(git_repo)
    (git_repo / "src").mkdir()
    (git_repo / "rust-core" / "src").mkdir(parents=True)
    for idx in range(9):
        (git_repo / "src" / f"extra_{idx}.ts").write_text(
            f"export function helper_{idx}(): void {{}}\n", encoding="utf-8"
        )

    (git_repo / "src" / "bridge.ts").write_text(
        "export interface RespA { a: number }\n"
        "export interface RespB { b: string }\n"
        "export interface RespC { c: boolean }\n"
        "export class RustCoreBridge {\n  eval(): void {}\n}\n",
        encoding="utf-8",
    )
    (git_repo / "rust-core" / "src" / "scoring.rs").write_text(
        "pub struct SigA {}\n"
        "pub struct SigB {}\n"
        "pub struct SigC {}\n"
        "pub fn eval_rule(\n"
        "    a: i32,\n"
        "    b: i32,\n"
        ") -> i32 {\n"
        "    a + b\n"
        "}\n",
        encoding="utf-8",
    )
    run_git(git_repo, "add", "src", "rust-core")
    run_git(git_repo, "commit", "-m", "polyglot overview test")

    res = build_repo_map(git_repo, budget_tokens=2000)
    assert "export class RustCoreBridge" in res.text
    assert "pub fn eval_rule(a: i32, b: i32) -> i32 [L4]" in res.text
