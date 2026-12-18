"""scripts/bump_version.py: every lockstep version field is set and checked together, on copies of the real files."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "bump_version.py"
_MODULE = None


def _mod():
    """Load the script once: a second load would create a second LockstepError class."""
    global _MODULE
    assert SCRIPT.is_file(), "scripts/bump_version.py is missing"
    if _MODULE is None:
        spec = importlib.util.spec_from_file_location("_test_script_bump_version", SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _MODULE = module
    return _MODULE


def _snapshot(root: Path) -> dict[str, bytes]:
    return {rel: (root / rel).read_bytes() for rel in {f.path for f in _mod().FIELDS} if (root / rel).exists()}


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for rel in {f.path for f in _mod().FIELDS}:
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / rel, dst)
    return tmp_path


def test_fields_cover_lockstep_files_but_not_package_manager_manifests() -> None:
    paths = {f.path for f in _mod().FIELDS}
    assert paths == {
        "pyproject.toml",
        "src/aiorch/__init__.py",
        "plugins/antigravity/plugin.json",
        "src/aiorch/plugins/antigravity/plugin.json",
        "extensions/vscode/package.json",
        "ui/mcp-app/package.json",
        "ui/mcp-app/src/app.ts",
        "src/aiorch/mcp/assets/status_app.html",
        "uv.lock",
        "extensions/vscode/package-lock.json",
        "ui/mcp-app/package-lock.json",
    }
    assert not any(p.startswith(("Formula/", "packaging/", "tests/")) for p in paths)


def test_set_then_check_round_trip_preserves_everything_else(tree: Path) -> None:
    mod = _mod()
    lf = (tree / "pyproject.toml").read_bytes().replace(b"\r\n", b"\n")
    (tree / "pyproject.toml").write_bytes(lf.replace(b"\n", b"\r\n"))  # a CRLF file must stay CRLF
    before = _snapshot(tree)
    assert mod.main(["--root", str(tree), "set", "9.10.11"]) == 0
    assert mod.main(["--root", str(tree), "check", "9.10.11"]) == 0
    for rel, old in before.items():
        new = (tree / rel).read_bytes()
        assert new.count(b"\r\n") == old.count(b"\r\n"), rel
        assert len(new.splitlines()) == len(old.splitlines()), rel
    assert tomllib.loads((tree / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"] == "9.10.11"
    lock = json.loads((tree / "ui/mcp-app/package-lock.json").read_text(encoding="utf-8"))
    assert lock["version"] == lock["packages"][""]["version"] == "9.10.11"
    uv = tomllib.loads((tree / "uv.lock").read_text(encoding="utf-8"))
    assert [p["version"] for p in uv["package"] if p["name"] == "ai-wrap"] == ["9.10.11"]


def test_check_lists_every_mismatch_and_the_fix(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    mod = _mod()
    assert mod.main(["--root", str(tree), "set", "2.0.0"]) == 0
    app = tree / "ui/mcp-app/src/app.ts"
    app.write_bytes(app.read_bytes().replace(b'version: "2.0.0"', b'version: "1.9.9"'))
    capsys.readouterr()
    assert mod.main(["--root", str(tree), "check"]) == 1
    err = capsys.readouterr().err
    assert "ui/mcp-app/src/app.ts (App version): 1.9.9" in err
    assert "Fix: python scripts/bump_version.py set 2.0.0" in err


def test_dry_run_writes_nothing(tree: Path) -> None:
    before = _snapshot(tree)
    assert _mod().main(["--root", str(tree), "set", "3.0.0", "--dry-run"]) == 0
    assert _snapshot(tree) == before


@pytest.mark.parametrize("damage", ["duplicate", "missing", "disagree"])
def test_set_refuses_before_writing_anything(tree: Path, damage: str, capsys: pytest.CaptureFixture[str]) -> None:
    init = tree / "src/aiorch/__init__.py"
    lock = tree / "extensions/vscode/package-lock.json"
    if damage == "duplicate":
        init.write_bytes(init.read_bytes() + b'__version__ = "0.0.1"\n')
    elif damage == "missing":
        (tree / "uv.lock").unlink()
    else:  # a line that looks like the version field but is not the parsed one
        lock.write_bytes(
            lock.read_bytes().replace(b'"lockfileVersion": 3', b'"version": "7.7.7", "lockfileVersion": 3', 1)
        )
    before = _snapshot(tree)
    assert _mod().main(["--root", str(tree), "set", "4.0.0"]) == 1
    assert _snapshot(tree) == before
    assert capsys.readouterr().err.startswith("error: ")


@pytest.mark.parametrize("bad", ["1.4", "v1.4.4", "1.4.4rc1", "01.4.4", "1.4.4 ", ""])
def test_set_refuses_versions_that_are_not_major_minor_patch(
    tree: Path, bad: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _mod().main(["--root", str(tree), "set", bad]) == 1
    assert "is not MAJOR.MINOR.PATCH" in capsys.readouterr().err


def test_resolve_version_per_event() -> None:
    mod = _mod()
    resolve = mod.resolve_version
    assert resolve("release", "v1.4.4", "", "1.4.3") == "1.4.4"
    assert resolve("workflow_dispatch", "", "v1.4.3", "9.9.9") == "1.4.3"
    assert resolve("workflow_dispatch", "", "", "1.4.3") == "1.4.3"
    assert resolve("pull_request", "", "", "1.4.3") == "1.4.3"
    refused = (
        ("release", "1.4.4", ""),
        ("release", "v1.4", ""),
        ("release", "", ""),
        ("workflow_dispatch", "", "1.4.3"),
        ("workflow_dispatch", "", "v1.4.3\n"),
        ("push", "", ""),
        ("schedule", "", ""),
    )
    for args in refused:
        with pytest.raises(mod.LockstepError):
            resolve(*args, "1.4.3")


def test_resolve_writes_github_output(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("INPUT_TAG", "v7.8.9")
    monkeypatch.delenv("RELEASE_TAG", raising=False)
    assert _mod().main(["--root", str(tree), "resolve"]) == 0
    assert out.read_text(encoding="utf-8") == "version=7.8.9\n"
