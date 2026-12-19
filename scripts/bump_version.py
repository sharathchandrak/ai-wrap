"""Set, check or resolve the ai-wrap release version across every lockstep version field (stdlib only).

Usage:
    python scripts/bump_version.py set 1.4.4 [--dry-run]   # rewrite every version field
    python scripts/bump_version.py check [1.4.4]           # verify every field (default: the pyproject.toml version)
    python scripts/bump_version.py resolve                 # release.yml only: print the version this run builds

`Formula/` and `packaging/winget/` are not lockstep files: release.yml generates the package-manager
manifests from the built archives.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
_NUM = r"(?:0|[1-9][0-9]*)"  # ASCII digits only, no leading zeros
_VERSION_RE = re.compile(rf"{_NUM}\.{_NUM}\.{_NUM}")
_TAG_RE = re.compile(rf"v({_NUM}\.{_NUM}\.{_NUM})")
_V = r'(?P<v>[^"\r\n]*)'


class LockstepError(Exception):
    """A version field is missing, ambiguous or inconsistent; the message says which and what to do."""


@dataclass(frozen=True)
class Field:
    path: str
    label: str
    pattern: re.Pattern[str]
    parsed: Callable[[str], str] | None = None

    @property
    def key(self) -> str:
        return f"{self.path} ({self.label})"


def _json_top(text: str) -> str:
    return str(json.loads(text)["version"])


def _json_lock_root(text: str) -> str:
    return str(json.loads(text)["packages"][""]["version"])


def _toml_project(text: str) -> str:
    return str(tomllib.loads(text)["project"]["version"])


def _uv_lock_project(text: str) -> str:
    version = next((str(p["version"]) for p in tomllib.loads(text)["package"] if p["name"] == "ai-wrap"), None)
    if version is None:
        raise KeyError("no ai-wrap package")
    return version


def _m(regex: str) -> re.Pattern[str]:
    return re.compile(regex, re.MULTILINE)


_JSON_TOP = _m(rf'^  "version": "{_V}"')
_LOCK_ROOT = _m(rf'^    "": \{{\r?\n      "name": "[^"\r\n]*",\r?\n      "version": "{_V}"')

FIELDS: tuple[Field, ...] = (
    Field("pyproject.toml", "project.version", _m(rf'^version = "{_V}"'), _toml_project),
    Field("src/aiorch/__init__.py", "__version__", _m(rf'^__version__ = "{_V}"')),
    Field("plugins/antigravity/plugin.json", "version", _JSON_TOP, _json_top),
    Field("src/aiorch/plugins/antigravity/plugin.json", "version", _JSON_TOP, _json_top),
    Field("extensions/vscode/package.json", "version", _JSON_TOP, _json_top),
    Field("ui/mcp-app/package.json", "version", _JSON_TOP, _json_top),
    Field("ui/mcp-app/src/app.ts", "App version", _m(rf'new App\(\{{ name: "ai-wrap-status", version: "{_V}" \}}\)')),
    Field("src/aiorch/mcp/assets/status_app.html", "App version", _m(rf'name:"ai-wrap-status",version:"{_V}"')),
    Field(
        "uv.lock",
        "ai-wrap package",
        _m(rf'^\[\[package\]\]\r?\nname = "ai-wrap"\r?\nversion = "{_V}"'),
        _uv_lock_project,
    ),
    Field("extensions/vscode/package-lock.json", "version", _JSON_TOP, _json_top),
    Field("extensions/vscode/package-lock.json", 'packages[""].version', _LOCK_ROOT, _json_lock_root),
    Field("ui/mcp-app/package-lock.json", "version", _JSON_TOP, _json_top),
    Field("ui/mcp-app/package-lock.json", 'packages[""].version', _LOCK_ROOT, _json_lock_root),
)


def _read(root: Path, rel: str) -> str:
    try:
        data = (root / rel).read_bytes()
    except FileNotFoundError:
        raise LockstepError(f"{rel}: file not found under {root}") from None
    if data.startswith(b"\xef\xbb\xbf"):
        raise LockstepError(f"{rel}: starts with a byte order mark; save it as UTF-8 without one")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise LockstepError(f"{rel}: cannot parse (not valid UTF-8)") from None


def _parse(rel: str, parse: Callable[[str], str], text: str) -> str:
    """Run a parser from this file and turn any failure into a LockstepError that names the file."""
    try:
        return parse(text)
    except KeyError as exc:
        reason = f"missing key {exc}"
    except (ValueError, TypeError, IndexError) as exc:  # includes JSONDecodeError and TOMLDecodeError
        reason = " ".join(str(exc).split()) or type(exc).__name__
    raise LockstepError(f"{rel}: cannot parse ({reason})")


def _one_match(text: str, field: Field) -> re.Match[str]:
    matches = list(field.pattern.finditer(text))
    if len(matches) != 1:
        raise LockstepError(
            f"{field.key}: expected exactly one version field, found {len(matches)}; "
            "update FIELDS in scripts/bump_version.py if the file layout changed"
        )
    return matches[0]


def _value(text: str, field: Field) -> str:
    value = _one_match(text, field).group("v")
    if field.parsed is not None and _parse(field.path, field.parsed, text) != value:
        raise LockstepError(f"{field.key}: the version line and the parsed file disagree; fix the file by hand")
    return value


def read_versions(root: Path = REPO_ROOT) -> dict[str, str]:
    """Return {field key: version} for every lockstep field."""
    texts: dict[str, str] = {}
    return {f.key: _value(texts.setdefault(f.path, _read(root, f.path)), f) for f in FIELDS}


def validate_version(version: str) -> str:
    if not _VERSION_RE.fullmatch(version):
        raise LockstepError(f"version {version!r} is not MAJOR.MINOR.PATCH (for example 1.4.4)")
    return version


def plan_bump(root: Path, new: str) -> dict[str, tuple[bytes, list[str]]]:
    """Compute the new bytes of every lockstep file; raise before anything is written."""
    validate_version(new)
    texts: dict[str, str] = {}
    notes: dict[str, list[str]] = {}
    for field in FIELDS:
        text = texts.setdefault(field.path, _read(root, field.path))
        old = _value(text, field)
        match = _one_match(text, field)
        text = text[: match.start("v")] + new + text[match.end("v") :]
        if _value(text, field) != new:
            raise LockstepError(f"{field.key}: rewrite did not take effect")
        texts[field.path] = text
        notes.setdefault(field.path, []).append(f"{field.key}: {old} -> {new}")
    return {rel: (text.encode("utf-8"), notes[rel]) for rel, text in texts.items()}


def mismatches(root: Path, expected: str) -> list[str]:
    return [f"{key}: {value}" for key, value in read_versions(root).items() if value != expected]


def project_version(root: Path = REPO_ROOT) -> str:
    return validate_version(_parse("pyproject.toml", _toml_project, _read(root, "pyproject.toml")))


def _version_from_tag(tag: str, source: str) -> str:
    match = _TAG_RE.fullmatch(tag)
    if not match:
        raise LockstepError(f"{source} {tag!r} is not of the form vMAJOR.MINOR.PATCH (for example v1.4.4)")
    return match.group(1)


def resolve_version(event: str, release_tag: str, input_tag: str, pyproject_version: str) -> str:
    """Pick the version a release.yml run builds and checks."""
    if event == "release":
        return _version_from_tag(release_tag, "release tag")
    if event == "workflow_dispatch":
        return _version_from_tag(input_tag, "input 'tag'") if input_tag else pyproject_version
    if event == "pull_request":
        return pyproject_version
    raise LockstepError(f"event {event!r} is not supported; publish a GitHub Release or use Run workflow")


def _cmd_set(root: Path, version: str, dry_run: bool) -> int:
    plan = plan_bump(root, version)
    for _data, notes in plan.values():
        print("\n".join(notes))
    if dry_run:
        print("Dry run: no file written.")
        return 0
    for rel, (data, _notes) in plan.items():
        (root / rel).write_bytes(data)
    print(f"Set {len(FIELDS)} version fields in {len(plan)} files to {version}.")
    return 0


def _cmd_check(root: Path, version: str | None) -> int:
    expected = validate_version(version) if version else project_version(root)
    bad = mismatches(root, expected)
    if bad:
        print(f"Version mismatch (expected {expected}):", file=sys.stderr)
        print("\n".join(f"  {line}" for line in bad), file=sys.stderr)
        print(f"Fix: python scripts/bump_version.py set {expected}", file=sys.stderr)
        return 1
    print(f"All {len(FIELDS)} version fields are {expected}.")
    return 0


def _cmd_resolve(root: Path) -> int:
    env = os.environ
    version = resolve_version(
        env.get("EVENT_NAME", ""), env.get("RELEASE_TAG", ""), env.get("INPUT_TAG", ""), project_version(root)
    )
    print(version)
    if out := env.get("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"version={version}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_set = sub.add_parser("set", help="rewrite every version field")
    p_set.add_argument("version")
    p_set.add_argument("--dry-run", action="store_true")
    p_check = sub.add_parser("check", help="verify every version field")
    p_check.add_argument("version", nargs="?")
    sub.add_parser("resolve", help="print the version for this release.yml run")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "set":
            return _cmd_set(args.root, args.version, args.dry_run)
        if args.cmd == "check":
            return _cmd_check(args.root, args.version)
        return _cmd_resolve(args.root)
    except LockstepError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
