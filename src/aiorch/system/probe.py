"""Cross-platform hardware, toolchain, Ollama, and IDE probe (zero external deps, D5-safe)."""

from __future__ import annotations

import ctypes
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

from aiorch.compress.ollama_client import OllamaClient, OllamaError, canonical_ollama_tag
from aiorch.config import (
    ConfigError,
    GlobalConfig,
    load_credentials,
    load_global_config,
    resolve_embed_runtime,
    resolve_ollama_url,
    resolve_runtime_url,
)

CommandRunner = Callable[[list[str]], str | None]
WhichFn = Callable[[str], str | None]


@dataclass
class GpuInfo:
    vendor: str
    name: str
    total_vram_gb: float
    usable_vram_gb: float
    unified: bool = False


@dataclass
class OllamaStatus:
    binary_found: bool
    base_url: str
    reachable: bool
    version: str | None = None
    models: list[str] = field(default_factory=list)
    error: str = ""


@dataclass
class DetectedIde:
    id: str
    name: str
    config_path: str
    detected: bool
    reason: str


@dataclass
class MachineReport:
    os_name: str
    arch: str
    python_version: str
    total_ram_gb: float
    gpus: list[GpuInfo]
    recommended_profile: str
    tools: dict[str, bool]
    git_version: str | None
    package_manager: str | None
    proxy_installed: bool
    cloud_keys_present: dict[str, bool]
    ollama: OllamaStatus
    ides: list[DetectedIde]
    install_commands: dict[str, str]
    local_runtime: dict[str, object] | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _default_run(argv: list[str], *, timeout: float = 5.0) -> str | None:
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _read_proc_meminfo_gb(path: Path = Path("/proc/meminfo")) -> float:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0.0
    match = re.search(r"^MemTotal:\s+(\d+)\s+kB", text, flags=re.MULTILINE)
    return round(int(match.group(1)) / (1024 * 1024), 2) if match else 0.0


def _windows_ram_gb() -> float:
    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    kernel32 = getattr(ctypes, "windll", None)
    if kernel32 is None:
        return 0.0
    stat = _MemoryStatusEx()
    stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
    if not kernel32.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        return 0.0
    return round(stat.ullTotalPhys / (1024**3), 2)


def detect_ram_gb(*, system: str | None = None, runner: CommandRunner | None = None) -> float:
    sys_name = system or platform.system()
    run = runner or _default_run
    if sys_name == "Windows":
        return _windows_ram_gb()
    if sys_name == "Darwin":
        out = run(["sysctl", "-n", "hw.memsize"])
        if out and out.strip().isdigit():
            return round(int(out.strip()) / (1024**3), 2)
        return 0.0
    return _read_proc_meminfo_gb()


def _parse_nvidia_smi(output: str | None) -> list[GpuInfo]:
    if not output:
        return []
    gpus: list[GpuInfo] = []
    for line in output.splitlines():
        if "," not in line:
            continue
        name, _, mb_raw = line.rpartition(",")
        try:
            vram_gb = round(float(mb_raw.strip()) / 1024.0, 2)
        except ValueError:
            continue
        gpus.append(GpuInfo(vendor="NVIDIA", name=name.strip(), total_vram_gb=vram_gb, usable_vram_gb=vram_gb))
    return gpus


def _detect_darwin_gpus(arch: str, ram_gb: float, run: CommandRunner) -> list[GpuInfo]:
    if arch.lower() not in ("arm64", "aarch64") or ram_gb <= 0:
        return []
    wired_out = run(["sysctl", "-n", "iogpu.wired_limit_mb"])
    if wired_out and wired_out.strip().isdigit():
        usable = round(int(wired_out.strip()) / 1024.0, 2)
    else:
        usable = round(ram_gb * 0.75, 2)
    return [
        GpuInfo(
            vendor="Apple",
            name="Apple Silicon (Unified Memory)",
            total_vram_gb=ram_gb,
            usable_vram_gb=usable,
            unified=True,
        )
    ]


def _detect_linux_amd_sysfs() -> list[GpuInfo]:
    gpus: list[GpuInfo] = []
    drm_root = Path("/sys/class/drm")
    if not drm_root.is_dir():
        return gpus
    for vram_file in sorted(drm_root.glob("card*/device/mem_info_vram_total")):
        try:
            total_bytes = int(vram_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        vram_gb = round(total_bytes / (1024**3), 2)
        if vram_gb > 0:
            gpus.append(GpuInfo(vendor="AMD", name="AMD GPU (sysfs)", total_vram_gb=vram_gb, usable_vram_gb=vram_gb))
    return gpus


def _detect_linux_rocm(run: CommandRunner) -> list[GpuInfo]:
    out = run(["rocm-smi", "--showmeminfo", "vram"])
    if not out:
        return []
    gpus: list[GpuInfo] = []
    for line in out.splitlines():
        if "VRAM Total Memory" not in line and "Total" not in line:
            continue
        nums = re.findall(r"(\d{7,})", line)
        if nums:
            vram_gb = round(int(nums[-1]) / (1024**3), 2)
            gpus.append(GpuInfo(vendor="AMD", name="AMD ROCm GPU", total_vram_gb=vram_gb, usable_vram_gb=vram_gb))
    return gpus


def _detect_windows_registry_gpus(run: CommandRunner) -> list[GpuInfo]:
    ps = (
        "Get-ItemProperty -Path 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Class\\"
        "{4d36e968-e325-11ce-bfc1-08002be10318}\\0*' -ErrorAction SilentlyContinue | "
        "ForEach-Object { $n = $_.DriverDesc; $q = $_.'HardwareInformation.qwMemorySize'; "
        "$a = $_.'HardwareInformation.MemorySize'; "
        'if ($n -and $q) { "$n|$q" } elseif ($n -and $a) { "$n|$a" } }'
    )
    out = run(["powershell", "-NoProfile", "-Command", ps])
    gpus: list[GpuInfo] = []
    for line in (out or "").splitlines():
        if "|" not in line:
            continue
        name, _, raw_bytes = line.rpartition("|")
        try:
            vram_gb = round(int(raw_bytes.strip()) / (1024**3), 2)
        except ValueError:
            continue
        if vram_gb >= 1.0:
            gpus.append(GpuInfo(vendor="GPU", name=name.strip(), total_vram_gb=vram_gb, usable_vram_gb=vram_gb))
    return gpus


def _detect_windows_gpus(run: CommandRunner, which: WhichFn) -> list[GpuInfo]:
    nvsmi = which("nvidia-smi")
    if not nvsmi:
        candidate = Path(os.path.expandvars(r"%ProgramFiles%\NVIDIA Corporation\NVSMI\nvidia-smi.exe"))
        if candidate.is_file():
            nvsmi = str(candidate)
    if nvsmi:
        gpus = _parse_nvidia_smi(run([nvsmi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]))
        if gpus:
            return gpus
    return _detect_windows_registry_gpus(run)


def detect_gpus(
    *,
    system: str | None = None,
    arch: str | None = None,
    ram_gb: float | None = None,
    runner: CommandRunner | None = None,
    which: WhichFn | None = None,
) -> list[GpuInfo]:
    sys_name = system or platform.system()
    arch_name = arch or platform.machine()
    run = runner or _default_run
    find_bin = which or shutil.which

    if sys_name == "Darwin":
        mem = ram_gb if ram_gb is not None else detect_ram_gb(system=sys_name, runner=run)
        return _detect_darwin_gpus(arch_name, mem, run)
    if sys_name == "Windows":
        return _detect_windows_gpus(run, find_bin)
    if gpus := _parse_nvidia_smi(run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])):
        return gpus
    return _detect_linux_amd_sysfs() or _detect_linux_rocm(run)


def recommend_profile(gpus: list[GpuInfo], ram_gb: float = 0.0) -> str:
    del ram_gb
    usable = max((g.usable_vram_gb for g in gpus), default=0.0)
    if usable >= 20.0:
        return "24gb"
    if usable >= 10.0:
        return "12gb"
    if usable >= 4.0:
        return "6gb"
    return "cpu"


def _package_manager(sys_name: str, find_bin: WhichFn) -> str | None:
    if sys_name == "Windows":
        for pm in ("winget", "scoop", "choco"):
            if find_bin(pm):
                return pm
        return None
    if sys_name == "Darwin":
        return "brew" if find_bin("brew") else None
    for pm in ("apt-get", "dnf", "pacman", "brew", "curl"):
        if find_bin(pm):
            return pm
    return None


def _install_commands(sys_name: str) -> dict[str, str]:
    if sys_name == "Windows":
        return {
            "ollama": "winget install --exact --id Ollama.Ollama",
            "llmfit": "winget install --exact --id AlexsJones.llmfit",
            "uv": 'powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"',
        }
    if sys_name == "Darwin":
        return {
            "ollama": "brew install ollama",
            "llmfit": "brew install llmfit",
            "uv": "curl -LsSf https://astral.sh/uv/install.sh | sh",
        }
    return {
        "ollama": "curl -fsSL https://ollama.com/install.sh | sh",
        "llmfit": "curl -fsSL https://llmfit.axjns.dev/install.sh | sh -s -- --local",
        "uv": "curl -LsSf https://astral.sh/uv/install.sh | sh",
    }


def _cloud_keys_present(env: Mapping[str, str]) -> dict[str, bool]:
    file_creds = load_credentials()
    return {key: bool(env.get(key)) or bool(file_creds.get(key)) for key in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY")}


def _cline_settings_path(home: Path, sys_name: str, *, explicit_home: bool = False) -> Path:
    tail = ("Code", "User", "globalStorage", "saoudrizwan.claude-dev", "settings", "cline_mcp_settings.json")
    if sys_name == "Windows":
        fallback = home / "AppData" / "Roaming"
        base = fallback
        if not explicit_home:
            raw_appdata = os.environ.get("APPDATA", "").strip()
            if raw_appdata:
                appdata = Path(raw_appdata)
                if appdata.resolve().is_relative_to(home.resolve()):
                    base = appdata
    elif sys_name == "Darwin":
        base = home / "Library" / "Application Support"
    else:
        base = home / ".config"
    return base.joinpath(*tail)


def _codex_dir(home: Path, env_map: Mapping[str, str], *, explicit_home: bool = False) -> Path:
    if not explicit_home:
        raw = str(env_map.get("CODEX_HOME") or "").strip()
        if raw:
            return Path(raw).expanduser()
    return home / ".codex"


def detect_ides(
    root: Path,
    *,
    home_dir: Path | None = None,
    system: str | None = None,
    which: WhichFn | None = None,
    env: Mapping[str, str] | None = None,
) -> list[DetectedIde]:
    home = home_dir or Path.home()
    sys_name = system or platform.system()
    find_bin = which or shutil.which
    env_map = env if env is not None else os.environ

    agy_cfg_dir = home / ".gemini" / "config"
    agy_legacy_dir = home / ".gemini" / "antigravity"
    agy_detected = agy_cfg_dir.is_dir() or agy_legacy_dir.is_dir()
    agy_reason = (
        "found ~/.gemini/config"
        if agy_cfg_dir.is_dir()
        else ("found ~/.gemini/antigravity" if agy_legacy_dir.is_dir() else "directory not found")
    )
    vscode_hit = bool(find_bin("code")) or (root / ".vscode").is_dir()
    cursor_dir = home / ".cursor"
    claude_dir = home / ".claude"
    cline_cfg = _cline_settings_path(home, sys_name, explicit_home=home_dir is not None)
    codex_dir = _codex_dir(home, env_map, explicit_home=home_dir is not None)
    codex_hit = codex_dir.is_dir() or bool(find_bin("codex"))

    return [
        DetectedIde(
            id="antigravity",
            name="Antigravity",
            config_path=str(agy_cfg_dir / "mcp_config.json"),
            detected=agy_detected,
            reason=agy_reason,
        ),
        DetectedIde(
            id="vscode",
            name="VS Code (workspace)",
            config_path=str(root.resolve() / ".vscode" / "mcp.json"),
            detected=vscode_hit,
            reason="found `code` CLI or .vscode/" if vscode_hit else "CLI/.vscode not found",
        ),
        DetectedIde(
            id="cursor",
            name="Cursor",
            config_path=str(cursor_dir / "mcp.json"),
            detected=cursor_dir.is_dir() or bool(find_bin("cursor")),
            reason="found ~/.cursor or CLI" if (cursor_dir.is_dir() or find_bin("cursor")) else "not found",
        ),
        DetectedIde(
            id="claude_code",
            name="Claude Code",
            config_path=str(home / ".claude.json"),
            detected=claude_dir.is_dir() or bool(find_bin("claude")),
            reason="found ~/.claude or `claude` CLI" if (claude_dir.is_dir() or find_bin("claude")) else "not found",
        ),
        DetectedIde(
            id="cline",
            name="Cline (VS Code extension)",
            config_path=str(cline_cfg),
            detected=cline_cfg.parent.parent.is_dir(),
            reason="found Cline globalStorage" if cline_cfg.parent.parent.is_dir() else "not found",
        ),
        DetectedIde(
            id="codex",
            name="Codex CLI",
            config_path=str(codex_dir / "hooks.json"),
            detected=codex_hit,
            reason="found ~/.codex or `codex` CLI" if codex_hit else "not found",
        ),
    ]


def _resolve_ollama_url(cfg: GlobalConfig | None = None, env: Mapping[str, str] | None = None) -> str:
    return resolve_ollama_url(cfg, env)


def probe_ollama(
    base_url: str,
    *,
    binary_found: bool,
    check_live: bool = True,
    client_factory: Callable[[str], OllamaClient] | None = None,
) -> OllamaStatus:
    if not check_live:
        return OllamaStatus(binary_found=binary_found, base_url=base_url, reachable=False, error="skipped")
    client = client_factory(base_url) if client_factory else OllamaClient(base_url=base_url, connect_timeout=1.5)
    try:
        with client:
            ver = client.version()
            models = client.list_models()
        return OllamaStatus(binary_found=binary_found, base_url=base_url, reachable=True, version=ver, models=models)
    except OllamaError as exc:
        return OllamaStatus(binary_found=binary_found, base_url=base_url, reachable=False, error=str(exc))


def _populate_ollama_local_runtime(
    lr: dict[str, object], status: OllamaStatus, *, has_embed: bool
) -> dict[str, object]:
    from aiorch.system.models import is_embed_model

    installed = list(status.models)
    installed_canon = {canonical_ollama_tag(t) for t in installed}
    err = None if status.reachable else (status.error or None)
    lr["reachable"] = status.reachable
    lr["error"] = err
    lr["embed_reachable"] = status.reachable if has_embed else None
    lr["embed_error"] = err if has_embed else None
    lr["installed"] = installed
    lr["chat_models"] = [t for t in installed if not is_embed_model(t)]
    lr["embed_models"] = [t for t in installed if is_embed_model(t)] if has_embed else []
    suggestions = lr.get("suggestions")
    if isinstance(suggestions, dict):
        for role_items in suggestions.values():
            if isinstance(role_items, list):
                for item in role_items:
                    if isinstance(item, dict):
                        item["installed"] = canonical_ollama_tag(str(item.get("tag", ""))) in installed_canon
    return lr


def _probe_local_runtime(
    root: Path,
    active_cfg: GlobalConfig,
    ollama_url: str,
    *,
    binary_found: bool,
    check_ollama: bool,
    ollama_client_factory: Callable[[str], OllamaClient] | None,
    runtime_client_factory: Callable[[], object | None] | None,
    env_map: Mapping[str, str],
) -> tuple[OllamaStatus, dict[str, object]]:
    from aiorch.system.models import probe_local_models

    backend = active_cfg.local_runtime.backend
    base_url = resolve_runtime_url(active_cfg, env_map)
    embed_spec = resolve_embed_runtime(active_cfg, env_map)
    is_split = embed_spec is not None and (embed_spec[0] != backend or embed_spec[1] != base_url)

    if not check_ollama:
        ollama_status = probe_ollama(
            ollama_url,
            binary_found=binary_found,
            check_live=False,
            client_factory=ollama_client_factory,
        )
        return ollama_status, probe_local_models(root, check_ollama=False, cfg=active_cfg)

    if backend == "ollama" and not is_split:
        ollama_status = probe_ollama(
            ollama_url,
            binary_found=binary_found,
            check_live=True,
            client_factory=ollama_client_factory,
        )
        base_lr = probe_local_models(root, check_ollama=False, cfg=active_cfg)
        return ollama_status, _populate_ollama_local_runtime(base_lr, ollama_status, has_embed=embed_spec is not None)

    need_ollama_ping = backend == "ollama" or (embed_spec is not None and embed_spec[0] == "ollama")
    ollama_status = probe_ollama(
        ollama_url,
        binary_found=binary_found,
        check_live=need_ollama_ping,
        client_factory=ollama_client_factory,
    )
    rt_client = runtime_client_factory() if runtime_client_factory else None
    try:
        lr = probe_local_models(root, check_ollama=True, client=rt_client, cfg=active_cfg)  # type: ignore[arg-type]
    finally:
        if rt_client is not None and hasattr(rt_client, "close"):
            rt_client.close()
    return ollama_status, lr


def _usable_config(cfg: GlobalConfig | None) -> GlobalConfig:
    """`cfg` (or the global config) when the probe can run with it, else the defaults.

    A file that cannot be read, or a `default_profile` that names no profile, is reported by `doctor` as its own row.
    """
    try:
        active = cfg if cfg is not None else load_global_config()
        active.profile()
    except ConfigError:
        return GlobalConfig()
    return active


def probe_machine(
    root: Path,
    *,
    check_ollama: bool = True,
    cfg: GlobalConfig | None = None,
    system: str | None = None,
    arch: str | None = None,
    runner: CommandRunner | None = None,
    which: WhichFn | None = None,
    env: Mapping[str, str] | None = None,
    home_dir: Path | None = None,
    ollama_client_factory: Callable[[str], OllamaClient] | None = None,
    runtime_client_factory: Callable[[], object | None] | None = None,
) -> MachineReport:
    """Scan local OS, RAM, GPU/VRAM, developer tools, local runtime, and IDEs (read-only)."""
    sys_name = system or platform.system()
    arch_name = arch or platform.machine()
    run = runner or _default_run
    find_bin = which or shutil.which
    env_map = env if env is not None else os.environ
    active_cfg = _usable_config(cfg)

    ram_gb = detect_ram_gb(system=sys_name, runner=run)
    gpus = detect_gpus(system=sys_name, arch=arch_name, ram_gb=ram_gb, runner=run, which=find_bin)
    rec_profile = recommend_profile(gpus, ram_gb)

    tool_names = ("git", "uv", "uvx", "node", "npm", "pnpm", "yarn", "bun", "ollama", "llmfit")
    tools = {t: bool(find_bin(t)) for t in tool_names}
    git_out = run(["git", "--version"]) if tools["git"] else None
    git_ver = git_out.strip() if git_out else None

    proxy_ok = importlib.util.find_spec("fastapi") is not None and importlib.util.find_spec("uvicorn") is not None
    ollama_url = _resolve_ollama_url(active_cfg, env_map)
    ollama_status, local_rt = _probe_local_runtime(
        root,
        active_cfg,
        ollama_url,
        binary_found=tools["ollama"],
        check_ollama=check_ollama,
        ollama_client_factory=ollama_client_factory,
        runtime_client_factory=runtime_client_factory,
        env_map=env_map,
    )

    return MachineReport(
        os_name=sys_name,
        arch=arch_name,
        python_version=f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        total_ram_gb=ram_gb,
        gpus=gpus,
        recommended_profile=rec_profile,
        tools=tools,
        git_version=git_ver,
        package_manager=_package_manager(sys_name, find_bin),
        proxy_installed=proxy_ok,
        cloud_keys_present=_cloud_keys_present(env_map),
        ollama=ollama_status,
        ides=detect_ides(root.resolve(), home_dir=home_dir, system=sys_name, which=find_bin, env=env_map),
        install_commands=_install_commands(sys_name),
        local_runtime=local_rt,
    )
