"""Build, smoke-test, and package standalone PyInstaller `--onedir` ai-wrap binaries."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import zipfile
from pathlib import Path

TARGETS: dict[str, str] = {
    "windows-x64": ".zip",
    "macos-arm64": ".tar.gz",
    "linux-x64": ".tar.gz",
}

_EXCLUDED_TOP_PACKAGES = frozenset({"proxy", "router"})
_DATA_DIRS = (
    ("src/aiorch/templates", "aiorch/templates"),
    ("src/aiorch/mcp/assets", "aiorch/mcp/assets"),
    ("src/aiorch/plugins/antigravity", "aiorch/plugins/antigravity"),
)


def read_pyproject_version(repo_root: Path) -> str:
    """Return `project.version` from `pyproject.toml`."""
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def archive_filename(version: str, target: str) -> str:
    """Return canonical archive filename for `(version, target)`."""
    if target not in TARGETS:
        raise ValueError(f"Unsupported target '{target}'. Expected one of: {', '.join(TARGETS)}")
    return f"ai-wrap-{version}-{target}{TARGETS[target]}"


def discover_core_submodules(src_root: Path) -> list[str]:
    """Walk `src/aiorch` and return dotted module names excluding D5-isolated `proxy`/`router`."""
    pkg_dir = src_root / "aiorch"
    if not pkg_dir.is_dir():
        raise FileNotFoundError(f"Missing package directory: {pkg_dir}")
    modules: set[str] = set()
    for py_file in pkg_dir.rglob("*.py"):
        rel = py_file.relative_to(pkg_dir)
        if "__pycache__" in rel.parts:
            continue
        if rel.parts[0] in _EXCLUDED_TOP_PACKAGES:
            continue
        if py_file.name == "__init__.py":
            mod = "aiorch" if len(rel.parts) == 1 else "aiorch." + ".".join(rel.parts[:-1])
        else:
            mod = "aiorch." + ".".join([*rel.parts[:-1], py_file.stem])
        modules.add(mod)
    return sorted(modules)


def build_pyinstaller_args(
    repo_root: Path,
    *,
    dist_dir: Path,
    work_dir: Path,
    spec_dir: Path,
) -> list[str]:
    """Build PyInstaller CLI arguments for standalone core `ai-wrap` `--onedir` distribution."""
    args = [
        "--onedir",
        "--noconfirm",
        "--clean",
        "--console",
        "--name",
        "ai-wrap",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(spec_dir),
    ]
    for src_rel, dest_rel in _DATA_DIRS:
        args.extend(["--add-data", f"{repo_root / src_rel}{os.pathsep}{dest_rel}"])
    for mod in discover_core_submodules(repo_root / "src"):
        args.extend(["--hidden-import", mod])
    for excluded in ("fastapi", "uvicorn", "starlette"):
        args.extend(["--exclude-module", excluded])
    args.append(str(repo_root / "src" / "aiorch" / "entrypoint.py"))
    return args


def _run_checked(argv: list[str], *, env: dict[str, str], input_text: str | None = None) -> str:
    proc = subprocess.run(argv, input=input_text, text=True, capture_output=True, env=env, check=False)
    if proc.returncode != 0:
        msg = f"Smoke command failed ({proc.returncode}): {argv}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        raise RuntimeError(msg)
    return proc.stdout


def smoke_test_binary(exe_path: Path, expected_version: str) -> None:
    """Smoke-test frozen executable for CLI, hooks, templates (`init`/`validate`), and MCP App HTML."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        repo_dir = tmp_path / "repo"
        repo_dir.mkdir()
        home_dir = tmp_path / "home"
        home_dir.mkdir()
        env = {**os.environ, "AI_WRAP_HOME": str(home_dir), "AI_WRAP_NO_TELEMETRY": "1"}

        ver_out = _run_checked([str(exe_path), "--version"], env=env)
        if expected_version not in ver_out:
            raise RuntimeError(f"Expected version '{expected_version}' in stdout, got: {ver_out!r}")

        _run_checked([str(exe_path), "--help"], env=env)

        hook_out = _run_checked(
            [str(exe_path), "hook-event", "session-start", "--format", "antigravity"],
            env=env,
            input_text="{}",
        )
        json.loads(hook_out)

        _run_checked([str(exe_path), "init", "--path", str(repo_dir)], env=env)
        _run_checked([str(exe_path), "validate", "--path", str(repo_dir)], env=env)

        frames = (
            "\n".join(
                [
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"capabilities": {}}}),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "resources/read",
                            "params": {"uri": "ui://ai-wrap/status.html"},
                        }
                    ),
                ]
            )
            + "\n"
        )
        mcp_out = _run_checked([str(exe_path), "mcp", "--path", str(repo_dir)], env=env, input_text=frames)
        responses = [json.loads(line) for line in mcp_out.splitlines() if line.strip()]
        if len(responses) < 2:
            raise RuntimeError(f"Expected >= 2 MCP responses, got: {mcp_out!r}")
        html_text = responses[1]["result"]["contents"][0]["text"]
        if "<html" not in html_text.lower() or expected_version not in html_text:
            raise RuntimeError("Bundled ui://ai-wrap/status.html smoke check failed")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest().lower()


# 1980-01-01T00:00:00Z: the earliest time a zip entry can hold.
_ZIP_EPOCH_FLOOR = 315532800


def archive_mtime() -> int:
    """Timestamp stored in archives: SOURCE_DATE_EPOCH when set (never before the zip floor), else the floor."""
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    return max(int(raw), _ZIP_EPOCH_FLOOR) if raw.isdigit() else _ZIP_EPOCH_FLOOR


def _normalized(info: tarfile.TarInfo, mtime: int) -> tarfile.TarInfo:
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mtime = mtime
    return info


def package_bundle(bundle_dir: Path, out_archive: Path) -> str:
    """Package `bundle_dir` into `.zip` or `.tar.gz` under top-level `ai-wrap/` and write `.sha256`.

    Entry order, timestamps and owners are fixed, so the same bundle always yields the same archive.
    """
    if not bundle_dir.is_dir():
        raise FileNotFoundError(f"Bundle directory does not exist: {bundle_dir}")
    out_archive.parent.mkdir(parents=True, exist_ok=True)
    mtime = archive_mtime()
    if out_archive.suffix == ".zip":
        with zipfile.ZipFile(out_archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(bundle_dir.rglob("*")):
                if item.is_file():
                    info = zipfile.ZipInfo.from_file(item, f"ai-wrap/{item.relative_to(bundle_dir).as_posix()}")
                    info.date_time = time.gmtime(mtime)[:6]
                    info.compress_type = zipfile.ZIP_DEFLATED
                    with item.open("rb") as src, zf.open(info, "w") as dst:
                        shutil.copyfileobj(src, dst)
    elif out_archive.name.endswith(".tar.gz"):
        with (
            out_archive.open("wb") as raw,
            gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=mtime) as gz,
            tarfile.open(fileobj=gz, mode="w") as tf,
        ):
            tf.add(bundle_dir, arcname="ai-wrap", filter=lambda info: _normalized(info, mtime))
    else:
        raise ValueError(f"Unsupported archive format: {out_archive.name}")

    digest = _sha256_file(out_archive)
    checksum_path = out_archive.with_name(f"{out_archive.name}.sha256")
    checksum_path.write_text(f"{digest}  {out_archive.name}\n", encoding="utf-8")
    return digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build standalone ai-wrap binary archive.")
    parser.add_argument("--target", required=True, choices=sorted(TARGETS))
    parser.add_argument("--output-dir", type=Path, default=Path("dist/binaries"))
    parser.add_argument("--version", default="")
    parser.add_argument("--skip-smoke", action="store_true")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[1]
    version = args.version or read_pyproject_version(repo_root)
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as build_tmp:
        tmp_path = Path(build_tmp)
        dist_dir = tmp_path / "dist"
        work_dir = tmp_path / "work"
        spec_dir = tmp_path / "spec"
        pyinstaller_args = build_pyinstaller_args(
            repo_root,
            dist_dir=dist_dir,
            work_dir=work_dir,
            spec_dir=spec_dir,
        )
        proc = subprocess.run([sys.executable, "-m", "PyInstaller", *pyinstaller_args], check=False)
        if proc.returncode != 0:
            return proc.returncode

        bundle_dir = dist_dir / "ai-wrap"
        exe_name = "ai-wrap.exe" if args.target == "windows-x64" else "ai-wrap"
        exe_path = bundle_dir / exe_name
        if not exe_path.is_file():
            raise FileNotFoundError(f"Expected built executable missing: {exe_path}")
        if not args.skip_smoke:
            smoke_test_binary(exe_path, version)

        out_archive = output_dir / archive_filename(version, args.target)
        if out_archive.exists():
            out_archive.unlink()
        digest = package_bundle(bundle_dir, out_archive)
        print(f"Built {out_archive} (sha256={digest})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
