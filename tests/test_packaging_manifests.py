from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
import tarfile
import time
import zipfile
from pathlib import Path

import pytest

from aiorch import hooks
from aiorch.system import ide_wire

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_script_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_frozen_binary_runtime_guards(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ide_wire.shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(hooks.shutil, "which", lambda _cmd: None)

    cmd, args = ide_wire.resolve_mcp_command(tmp_path)
    assert cmd == str(Path(sys.executable).resolve())
    assert args == ["mcp", "--path", str(tmp_path.resolve())]

    _, args_no_path = ide_wire.resolve_mcp_command(tmp_path, include_path=False)
    assert args_no_path == ["mcp"]

    hook_cmd = ide_wire.resolve_hook_command("session-start", fmt="antigravity")
    assert "hook-event session-start --format antigravity" in hook_cmd
    assert "-m aiorch.hooks" not in hook_cmd

    prefix = hooks._resolve_run_prefix()
    assert "-m aiorch.entrypoint" not in prefix
    assert Path(sys.executable).name in prefix


def test_build_binary_helpers_and_archive_packaging(tmp_path: Path) -> None:
    mod = _load_script("build_binary")

    assert mod.archive_filename("1.4.0", "windows-x64") == "ai-wrap-1.4.0-windows-x64.zip"
    assert mod.archive_filename("1.4.0", "macos-arm64") == "ai-wrap-1.4.0-macos-arm64.tar.gz"
    assert mod.archive_filename("1.4.0", "linux-x64") == "ai-wrap-1.4.0-linux-x64.tar.gz"
    with pytest.raises(ValueError, match="Unsupported target"):
        mod.archive_filename("1.4.0", "solaris-sparc")

    submodules = mod.discover_core_submodules(REPO_ROOT / "src")
    assert "aiorch.state.archive" in submodules
    assert "aiorch.hooks" in submodules
    assert "aiorch.entrypoint" in submodules
    assert not any(m.startswith(("aiorch.proxy", "aiorch.router")) for m in submodules)

    pyi_args = mod.build_pyinstaller_args(
        REPO_ROOT,
        dist_dir=tmp_path / "dist",
        work_dir=tmp_path / "work",
        spec_dir=tmp_path / "spec",
    )
    joined = " ".join(pyi_args)
    assert "aiorch/templates" in joined
    assert "aiorch/mcp/assets" in joined
    assert "aiorch/plugins/antigravity" in joined
    assert "--exclude-module fastapi" in joined
    assert "--exclude-module uvicorn" in joined
    assert pyi_args[-1].endswith("entrypoint.py")

    bundle_dir = tmp_path / "bundle"
    (bundle_dir / "aiorch" / "templates").mkdir(parents=True)
    (bundle_dir / "ai-wrap.exe").write_bytes(b"binary-bytes")
    (bundle_dir / "aiorch" / "templates" / "HANDOFF.md").write_text("tpl", encoding="utf-8")

    out_zip = tmp_path / "out" / "ai-wrap-1.4.0-windows-x64.zip"
    zip_sha = mod.package_bundle(bundle_dir, out_zip)
    assert zip_sha == hashlib.sha256(out_zip.read_bytes()).hexdigest()
    assert (out_zip.with_name(out_zip.name + ".sha256")).read_text(encoding="utf-8") == f"{zip_sha}  {out_zip.name}\n"
    with zipfile.ZipFile(out_zip) as zf:
        assert "ai-wrap/ai-wrap.exe" in zf.namelist()
        assert "ai-wrap/aiorch/templates/HANDOFF.md" in zf.namelist()

    out_tgz = tmp_path / "out" / "ai-wrap-1.4.0-linux-x64.tar.gz"
    tgz_sha = mod.package_bundle(bundle_dir, out_tgz)
    assert tgz_sha == hashlib.sha256(out_tgz.read_bytes()).hexdigest()
    with tarfile.open(out_tgz, "r:gz") as tf:
        names = tf.getnames()
        assert "ai-wrap/ai-wrap.exe" in names


def test_package_bundle_is_reproducible(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_script("build_binary")
    epoch = 1700000000
    bundle = tmp_path / "bundle"
    (bundle / "sub").mkdir(parents=True)
    (bundle / "ai-wrap.exe").write_bytes(b"binary-bytes")
    (bundle / "sub" / "a.txt").write_text("a", encoding="utf-8")

    def package(name: str, suffix: str, mtime: int) -> tuple[str, Path]:
        for item in (bundle, *bundle.rglob("*")):
            os.utime(item, (mtime, mtime))
        out = tmp_path / name / f"ai-wrap-1.4.0-x{suffix}"
        return mod.package_bundle(bundle, out), out

    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(epoch))
    for suffix in (".zip", ".tar.gz"):
        first, out = package("one", suffix, 1_500_000_000)
        time.sleep(1.1)  # the second run starts at a later wall-clock time
        second, _ = package("two", suffix, 1_600_000_000)
        assert first == second, suffix
        assert out.with_name(out.name + ".sha256").read_text(encoding="utf-8") == f"{first}  {out.name}\n"

    with zipfile.ZipFile(tmp_path / "one" / "ai-wrap-1.4.0-x.zip") as zf:
        assert {info.date_time for info in zf.infolist()} == {time.gmtime(epoch)[:6]}
    with tarfile.open(tmp_path / "one" / "ai-wrap-1.4.0-x.tar.gz", "r:gz") as tf:
        members = tf.getmembers()
        assert {m.name for m in members} >= {"ai-wrap", "ai-wrap/ai-wrap.exe", "ai-wrap/sub/a.txt"}
        for member in members:
            assert (member.mtime, member.uid, member.gid, member.uname, member.gname) == (epoch, 0, 0, "", "")

    monkeypatch.delenv("SOURCE_DATE_EPOCH")  # unset: still identical (the zip format's 1980 floor)
    first, _ = package("three", ".tar.gz", 1_500_000_000)
    time.sleep(1.1)
    second, _ = package("four", ".tar.gz", 1_600_000_000)
    assert first == second


def test_gen_manifests_validation_and_generation(tmp_path: Path) -> None:
    mod = _load_script("gen_manifests")

    with pytest.raises(ValueError, match="Invalid SHA-256"):
        mod.validate_sha256("REPLACE_WITH_SHA")
    assert mod.validate_sha256("REPLACE_WITH_SHA", allow_placeholder=True) == "REPLACE_WITH_SHA"

    mac_sha = "a" * 64
    lin_sha = "b" * 64
    win_sha = "c" * 64

    chk_dir = tmp_path / "checksums"
    chk_dir.mkdir()
    (chk_dir / "ai-wrap-1.4.0-macos-arm64.tar.gz.sha256").write_text(
        f"{mac_sha}  ai-wrap-1.4.0-macos-arm64.tar.gz\n", encoding="utf-8"
    )
    (chk_dir / "ai-wrap-1.4.0-linux-x64.tar.gz.sha256").write_text(
        f"{lin_sha}  ai-wrap-1.4.0-linux-x64.tar.gz\n", encoding="utf-8"
    )
    (chk_dir / "ai-wrap-1.4.0-windows-x64.zip.sha256").write_text(
        f"{win_sha}  ai-wrap-1.4.0-windows-x64.zip\n", encoding="utf-8"
    )

    out_formula = tmp_path / "Formula" / "ai-wrap.rb"
    out_winget = tmp_path / "winget"
    rc = mod.main(
        [
            "--version",
            "1.4.0",
            "--release-date",
            "2026-12-12",
            "--checksums-dir",
            str(chk_dir),
            "--out-formula",
            str(out_formula),
            "--out-winget",
            str(out_winget),
        ]
    )
    assert rc == 0

    rb = out_formula.read_text(encoding="utf-8")
    assert 'version "1.4.0"' in rb
    assert "on_macos do" in rb and "on_arm do" in rb
    assert "on_linux do" in rb and "on_intel do" in rb
    assert f'sha256 "{mac_sha}"' in rb
    assert f'sha256 "{lin_sha}"' in rb
    assert 'libexec.install Dir["*"]' in rb
    assert 'bin.install_symlink libexec/"ai-wrap"' in rb

    w_dir = out_winget / "manifests" / "s" / "sharathchandrak" / "ai-wrap" / "1.4.0"
    ver_text = (w_dir / "sharathchandrak.ai-wrap.yaml").read_text(encoding="utf-8")
    inst_text = (w_dir / "sharathchandrak.ai-wrap.installer.yaml").read_text(encoding="utf-8")
    loc_text = (w_dir / "sharathchandrak.ai-wrap.locale.en-US.yaml").read_text(encoding="utf-8")

    assert "PackageVersion: 1.4.0" in ver_text
    assert "ManifestVersion: 1.10.0" in ver_text
    assert "InstallerType: zip" in inst_text
    assert "NestedInstallerType: portable" in inst_text
    assert "ArchiveBinariesDependOnPath: true" in inst_text
    assert "RelativeFilePath: ai-wrap\\ai-wrap.exe" in inst_text
    assert "PortableCommandAlias: ai-wrap" in inst_text
    assert f"InstallerSha256: {win_sha.upper()}" in inst_text
    assert "ReleaseDate: 2026-12-12" in inst_text
    assert "License: MIT" in loc_text


def test_zip_entries_are_sorted_whatever_order_the_directory_walk_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_script("build_binary")
    bundle = tmp_path / "bundle"
    for rel in ("a.txt", "b/c.txt", "b/d.txt", "e.txt"):
        (bundle / rel).parent.mkdir(parents=True, exist_ok=True)
        (bundle / rel).write_text(rel, encoding="utf-8")
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    normal = tmp_path / "normal" / "ai-wrap-1.4.0-x.zip"
    mod.package_bundle(bundle, normal)

    real_rglob = Path.rglob
    monkeypatch.setattr(Path, "rglob", lambda self, pattern: iter(reversed(list(real_rglob(self, pattern)))))
    walked = tmp_path / "reversed" / "ai-wrap-1.4.0-x.zip"
    mod.package_bundle(bundle, walked)

    with zipfile.ZipFile(walked) as zf:
        names = zf.namelist()
    assert names == sorted(names) and len(names) == 4
    assert walked.read_bytes() == normal.read_bytes()
