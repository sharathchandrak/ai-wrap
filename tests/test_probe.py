from __future__ import annotations

import json
from pathlib import Path

import httpx

from aiorch.compress.backend import OpenAICompatBackend
from aiorch.compress.ollama_client import OllamaClient
from aiorch.config import GlobalConfig, LocalRuntimeConfig
from aiorch.system.probe import (
    _detect_windows_registry_gpus,
    detect_gpus,
    detect_ides,
    detect_ram_gb,
    probe_machine,
    recommend_profile,
)


def test_gpu_and_ram_detection_cross_platform() -> None:
    # macOS Apple Silicon (Unified Memory 32 GB -> 24 GB usable -> 24gb profile)
    def mac_runner(argv: list[str]) -> str | None:
        if argv == ["sysctl", "-n", "hw.memsize"]:
            return str(32 * 1024**3)
        return None

    ram = detect_ram_gb(system="Darwin", runner=mac_runner)
    assert ram == 32.0
    mac_gpus = detect_gpus(system="Darwin", arch="arm64", ram_gb=ram, runner=mac_runner)
    assert len(mac_gpus) == 1 and mac_gpus[0].unified is True and mac_gpus[0].usable_vram_gb == 24.0
    assert recommend_profile(mac_gpus, ram) == "24gb"

    # macOS with iogpu.wired_limit_mb override (12 GB -> 12gb profile)
    def mac_wired(argv: list[str]) -> str | None:
        if argv == ["sysctl", "-n", "iogpu.wired_limit_mb"]:
            return str(12 * 1024)
        return None

    wired_gpus = detect_gpus(system="Darwin", arch="arm64", ram_gb=16.0, runner=mac_wired)
    assert wired_gpus[0].usable_vram_gb == 12.0
    assert recommend_profile(wired_gpus, 16.0) == "12gb"

    # Linux NVIDIA via nvidia-smi (6 GB -> 6gb profile)
    def linux_nv(argv: list[str]) -> str | None:
        if argv and argv[0] == "nvidia-smi":
            return "NVIDIA GeForce GTX 1060 6GB, 6144\n"
        return None

    nv_gpus = detect_gpus(system="Linux", arch="x86_64", runner=linux_nv, which=lambda _: None)
    assert nv_gpus[0].total_vram_gb == 6.0 and recommend_profile(nv_gpus, 16.0) == "6gb"

    # Windows registry fallback (64-bit qwMemorySize avoids 4GB overflow)
    def win_reg(argv: list[str]) -> str | None:
        if argv and argv[0] == "powershell":
            return f"AMD Radeon RX 7900|{16 * 1024**3}\n"
        return None

    win_gpus = _detect_windows_registry_gpus(win_reg)
    assert win_gpus[0].total_vram_gb == 16.0 and recommend_profile(win_gpus, 32.0) == "12gb"

    # CPU-only fallback
    assert recommend_profile([], 16.0) == "cpu"


def test_probe_machine_ide_detection_and_cloud_key_boolean_safety(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    (home / ".cursor").mkdir(parents=True)
    (tmp_path / ".vscode").mkdir(parents=True)
    ides = {i.id: i for i in detect_ides(tmp_path, home_dir=home, system="Linux", which=lambda _: None)}
    assert ides["antigravity"].detected is True
    assert Path(ides["antigravity"].config_path) == home / ".gemini" / "config" / "mcp_config.json"
    assert ides["cursor"].detected is True
    assert ides["vscode"].detected is True
    assert ides["claude_code"].detected is False

    cfg_home = tmp_path / "cfg_home"
    (cfg_home / ".gemini" / "config").mkdir(parents=True)
    cfg_ides = {i.id: i for i in detect_ides(tmp_path, home_dir=cfg_home, system="Linux", which=lambda _: None)}
    assert cfg_ides["antigravity"].detected is True
    assert Path(cfg_ides["antigravity"].config_path) == cfg_home / ".gemini" / "config" / "mcp_config.json"

    report = probe_machine(
        tmp_path,
        check_ollama=False,
        system="Linux",
        arch="x86_64",
        runner=lambda _: "git version 2.44.0" if _ == ["git", "--version"] else None,
        which=lambda b: f"/usr/bin/{b}" if b in ("git", "uv") else None,
        env={"ANTHROPIC_API_KEY": "sk-ant-super-secret-value-never-leak"},
        home_dir=home,
    )
    dumped = json.dumps(report.to_dict())
    assert report.cloud_keys_present["ANTHROPIC_API_KEY"] is True
    assert report.cloud_keys_present["GEMINI_API_KEY"] is False
    assert "sk-ant-super-secret" not in dumped


def test_detect_ides_windows_respects_explicit_home_over_appdata(tmp_path: Path, monkeypatch) -> None:
    custom_home = tmp_path / "custom_home"
    (custom_home / "AppData" / "Roaming" / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev").mkdir(
        parents=True
    )
    monkeypatch.setenv("APPDATA", str(tmp_path / "other_appdata"))
    ides = {i.id: i for i in detect_ides(tmp_path, home_dir=custom_home, system="Windows", which=lambda _: None)}
    assert ides["cline"].detected is True
    assert Path(ides["cline"].config_path).is_relative_to(custom_home)


def test_ollama_client_version_list_and_pull_stream() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.5.7"})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5-coder:1.5b"}, {"name": "llama3.2:latest"}]})
        if request.url.path == "/api/pull":
            body = (
                json.dumps({"status": "pulling manifest", "completed": 0, "total": 100})
                + "\n"
                + json.dumps({"status": "success", "completed": 100, "total": 100})
                + "\n"
            )
            return httpx.Response(200, content=body.encode())
        return httpx.Response(404)

    events: list[tuple[str, int, int]] = []
    with OllamaClient(transport=httpx.MockTransport(handler)) as client:
        assert client.version() == "0.5.7"
        assert client.list_models() == ["llama3.2:latest", "qwen2.5-coder:1.5b"]
        client.pull_model("nomic-embed-text", on_progress=lambda s, c, t: events.append((s, c, t)))
    assert events[-1] == ("success", 100, 100)


def test_probe_machine_runtime_modes_avoid_double_ollama_probes(tmp_path: Path) -> None:
    ollama_calls = {"n": 0}

    def ollama_factory(_url: str) -> OllamaClient:
        ollama_calls["n"] += 1

        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/api/version":
                return httpx.Response(200, json={"version": "0.6.0"})
            if req.url.path == "/api/tags":
                return httpx.Response(
                    200, json={"models": [{"name": "llama3.2:latest"}, {"name": "nomic-embed-text:latest"}]}
                )
            return httpx.Response(200, json={"models": []})

        return OllamaClient(transport=httpx.MockTransport(handler))

    common = dict(
        system="Linux",
        arch="x86_64",
        runner=lambda argv: "git version 2.44.0" if argv == ["git", "--version"] else None,
        which=lambda b: f"/usr/bin/{b}" if b in ("git", "ollama") else None,
        env={},
        home_dir=tmp_path,
    )

    # 1. check_ollama=False skips both ollama ping and live local_runtime probe
    rep_skip = probe_machine(
        tmp_path, check_ollama=False, cfg=GlobalConfig(), ollama_client_factory=ollama_factory, **common
    )
    assert rep_skip.ollama.error == "skipped"
    assert rep_skip.local_runtime is not None and rep_skip.local_runtime["reachable"] is False
    assert ollama_calls["n"] == 0

    # 2. backend="ollama" (non-split) pings :11434 exactly ONCE (builds local_runtime from probe_ollama result)
    rep_ol = probe_machine(
        tmp_path, check_ollama=True, cfg=GlobalConfig(), ollama_client_factory=ollama_factory, **common
    )
    assert ollama_calls["n"] == 1
    assert rep_ol.local_runtime is not None and rep_ol.local_runtime["reachable"] is True
    assert rep_ol.local_runtime["embed_models"] == ["nomic-embed-text:latest"]

    # 3. backend="openai_compat" skips :11434 completely and uses runtime_client_factory
    def oai_factory() -> OpenAICompatBackend:
        return OpenAICompatBackend(
            "http://127.0.0.1:8080",
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"data": [{"id": "coder.gguf"}]})),
        )

    cfg_oai = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="openai_compat", base_url="http://127.0.0.1:8080"))
    rep_oai = probe_machine(
        tmp_path,
        check_ollama=True,
        cfg=cfg_oai,
        ollama_client_factory=ollama_factory,
        runtime_client_factory=oai_factory,
        **common,
    )
    assert ollama_calls["n"] == 1  # unchanged: :11434 skipped
    assert rep_oai.local_runtime is not None and rep_oai.local_runtime["installed"] == ["coder.gguf"]


def test_detect_ides_codex_dir_cli_and_codex_home(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    custom_codex = tmp_path / "custom_codex"
    custom_codex.mkdir()

    # Absent by default
    absent = {i.id: i for i in detect_ides(tmp_path, home_dir=home, system="Linux", which=lambda _: None, env={})}
    assert absent["codex"].detected is False
    assert Path(absent["codex"].config_path) == home / ".codex" / "hooks.json"

    # Explicit home_dir ignores CODEX_HOME; CLI binary still detects Codex under home/.codex
    by_cli = {
        i.id: i
        for i in detect_ides(
            tmp_path,
            home_dir=home,
            system="Linux",
            which=lambda b: "/usr/bin/codex" if b == "codex" else None,
            env={"CODEX_HOME": str(custom_codex)},
        )
    }
    assert by_cli["codex"].detected is True
    assert Path(by_cli["codex"].config_path) == home / ".codex" / "hooks.json"

    # home_dir=None respects CODEX_HOME
    by_env = {
        i.id: i
        for i in detect_ides(
            tmp_path,
            home_dir=None,
            system="Linux",
            which=lambda _: None,
            env={"CODEX_HOME": str(custom_codex)},
        )
    }
    assert by_env["codex"].detected is True
    assert Path(by_env["codex"].config_path) == custom_codex / "hooks.json"

    # home/.codex directory detected directly
    (home / ".codex").mkdir()
    by_dir = {i.id: i for i in detect_ides(tmp_path, home_dir=home, system="Linux", which=lambda _: None, env={})}
    assert by_dir["codex"].detected is True
