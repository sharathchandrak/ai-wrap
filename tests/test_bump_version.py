"""scripts/bump_version.py: every lockstep version field is set and checked together, on copies of the real files."""

from __future__ import annotations

import importlib.util
import json
import os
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


@pytest.mark.parametrize(
    "bad", ["1.4", "v1.4.4", "1.4.4rc1", "01.4.4", "1.4.4 ", "", "1.4.4\u0663", "1.4.1\uff10", "1\u0660.4.4"]
)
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


@pytest.mark.parametrize("tag", ["v01.4.4", "V1.4.4", "v1.04.4", "v1.4.4\u0663", "v1.4.4rc1", "1.4.4"])
def test_resolve_refuses_tags_that_are_not_exactly_vmajor_minor_patch(
    tree: Path, tag: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVENT_NAME", "release")
    monkeypatch.setenv("RELEASE_TAG", tag)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert _mod().main(["--root", str(tree), "resolve"]) == 1
    assert "is not of the form vMAJOR.MINOR.PATCH" in capsys.readouterr().err


def _break_json_duplicate(tree: Path) -> str:
    """A second, deeper-indented "version" key: the line pattern still sees one field, the JSON parser the last key."""
    rel = "ui/mcp-app/package.json"
    path = tree / rel
    text = path.read_bytes().decode("utf-8")
    line = next(ln for ln in text.splitlines(keepends=True) if ln.startswith('  "version": '))
    eol = "\r\n" if line.endswith("\r\n") else "\n"
    path.write_bytes(text.replace(line, f'{line}    "version": "7.7.7",{eol}', 1).encode("utf-8"))
    return rel


def _break_lock_root_duplicate(tree: Path) -> str:
    """The lock root block still matches the line pattern once; a deeper-indented duplicate key wins in the parser."""
    rel = "extensions/vscode/package-lock.json"
    path = tree / rel
    text = path.read_bytes().decode("utf-8")
    marker = '      "name": "ai-wrap-vscode",'
    eol = "\r\n" if "\r\n" in text else "\n"
    head, sep, tail = text.partition(marker + eol)
    assert sep and tail.lstrip().startswith('"version"'), "unexpected package-lock layout"
    line_end = tail.index(eol) + len(eol)
    path.write_bytes(
        (head + sep + tail[:line_end] + f'        "version": "7.7.7",{eol}' + tail[line_end:]).encode("utf-8")
    )
    return rel


def _break_toml_other_table(tree: Path) -> str:
    """The project version line no longer matches; another table carries the one `version = "..."` line."""
    rel = "pyproject.toml"
    path = tree / rel
    text = path.read_bytes().decode("utf-8")
    assert text.count('\nversion = "') == 1
    path.write_bytes(
        (text.replace('\nversion = "', '\nversion="', 1) + '\n[tool.zz]\nversion = "7.7.7"\n').encode("utf-8")
    )
    return rel


@pytest.mark.parametrize("break_field", [_break_json_duplicate, _break_lock_root_duplicate, _break_toml_other_table])
@pytest.mark.parametrize("args", [["set", "4.0.0"], ["check", "4.0.0"]])
def test_version_line_and_parsed_value_must_agree(
    tree: Path, break_field, args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    rel = break_field(tree)
    before = _snapshot(tree)
    assert _mod().main(["--root", str(tree), *args]) == 1
    assert _snapshot(tree) == before
    err = capsys.readouterr().err
    assert err.startswith(f"error: {rel} (") and "disagree; fix the file by hand" in err
    assert err.count("\n") == 1


def _mtimes(root: Path) -> dict[str, int]:
    return {rel: (root / rel).stat().st_mtime_ns for rel in {f.path for f in _mod().FIELDS}}


@pytest.mark.parametrize(
    ("rel", "damage", "reason"),
    [
        ("pyproject.toml", "bom", "starts with a byte order mark; save it as UTF-8 without one"),
        ("extensions/vscode/package.json", "bom", "starts with a byte order mark; save it as UTF-8 without one"),
        ("ui/mcp-app/package-lock.json", "json", "cannot parse ("),
        ("uv.lock", "toml", "cannot parse ("),
        ("src/aiorch/__init__.py", "latin1", "cannot parse (not valid UTF-8)"),
        ("extensions/vscode/package-lock.json", "nokey", "cannot parse (missing key"),
    ],
)
@pytest.mark.parametrize("args", [["set", "4.0.0"], ["check"]])
def test_unreadable_files_give_one_error_line_and_change_nothing(
    tree: Path, rel: str, damage: str, reason: str, args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    path = tree / rel
    data = path.read_bytes()
    path.write_bytes(
        {
            "bom": b"\xef\xbb\xbf" + data,
            "json": data + b"\n{ not json",
            "toml": data + b"\n[[ not toml\n",
            "latin1": data + b"# caf\xe9\n",
            "nokey": data.rstrip()[:-1] + b',\n  "packages": {}\n}\n',  # a later "packages" replaces the real one
        }[damage]
    )
    for field_path in {f.path for f in _mod().FIELDS}:  # old stamps, so a rewrite would be visible
        os.utime(tree / field_path, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
    before, stamps = _snapshot(tree), _mtimes(tree)
    assert _mod().main(["--root", str(tree), *args]) == 1
    assert _snapshot(tree) == before and _mtimes(tree) == stamps
    err = capsys.readouterr().err
    assert err.startswith(f"error: {rel}: ") and reason in err
    assert err.count("\n") == 1 and "Traceback" not in err
