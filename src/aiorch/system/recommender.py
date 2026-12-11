"""Model recommendation engine combining optional `llmfit` with a zero-dep hardware scorer.

D5-safe: pure hardware/catalog logic; no cloud API calls or proxy imports.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from aiorch.compress.ollama_client import canonical_ollama_tag
from aiorch.system.probe import MachineReport

LlmfitRunner = Callable[[list[str]], str | None]


@dataclass
class ModelChoice:
    ollama_tag: str
    role: str
    fit_level: str  # perfect | good | marginal
    run_mode: str  # GPU | Unified | CPU+GPU | CPU
    est_size_gb: float
    installed: bool
    source: str  # llmfit | builtin
    score: float
    recommended: bool = False
    note: str = ""


# Exact HuggingFace repo -> pullable Ollama library tag overrides
HF_TO_OLLAMA: dict[str, str] = {
    "qwen/qwen2.5-coder-1.5b-instruct": "qwen2.5-coder:1.5b",
    "qwen/qwen2.5-coder-3b-instruct": "qwen2.5-coder:3b",
    "qwen/qwen2.5-coder-7b-instruct": "qwen2.5-coder:latest",
    "qwen/qwen2.5-coder-14b-instruct": "qwen2.5-coder:14b",
    "qwen/qwen2.5-coder-32b-instruct": "qwen2.5-coder:32b",
    "qwen/qwen2.5-1.5b-instruct": "qwen2.5:1.5b",
    "qwen/qwen2.5-3b-instruct": "qwen2.5:3b",
    "qwen/qwen2.5-7b-instruct": "qwen2.5:7b",
    "qwen/qwen3-1.7b": "qwen3:1.7b",
    "qwen/qwen3-4b": "qwen3:4b",
    "qwen/qwen3-8b": "qwen3:8b",
    "qwen/qwen3-14b": "qwen3:14b",
    "meta-llama/llama-3.2-1b-instruct": "llama3.2:1b",
    "meta-llama/llama-3.2-3b-instruct": "llama3.2:latest",
    "google/gemma-3-4b-it": "gemma3:4b",
    "google/gemma-3-12b-it": "gemma3:12b",
    "microsoft/phi-3.5-mini-instruct": "phi3.5:latest",
    "microsoft/phi-4": "phi4:latest",
    "deepseek-ai/deepseek-r1-distill-qwen-7b": "deepseek-r1:7b",
    "mistralai/codestral-22b-v0.1": "codestral:22b",
    "nomic-ai/nomic-embed-text-v1.5": "nomic-embed-text",
}

# Curated fallback catalog when llmfit is absent: (tag, size_gb, base_quality_score, note)
_BUILTIN_CATALOG: dict[str, list[tuple[str, float, float, str]]] = {
    "router": [
        ("llama3.2:latest", 2.0, 90.0, "Fast 3.2B triage + structured diff/log compression"),
        ("qwen2.5-coder:1.5b", 1.0, 82.0, "Ultra-light 1.5B unified router & coder (CPU/low-VRAM friendly)"),
        ("llama3.2:1b", 1.3, 76.0, "Smallest 1B Llama router for tight RAM budgets"),
        ("qwen2.5-coder:3b", 1.9, 86.0, "Strong 3B code-aware router"),
    ],
    "coder": [
        ("qwen2.5-coder:14b", 9.0, 96.0, "High-accuracy local coding (recommended for 20GB+ VRAM / 32GB+ Mac)"),
        ("qwen2.5-coder:latest", 4.7, 92.0, "Balanced 7B local coding (fits 10-16GB VRAM / Mac)"),
        ("qwen2.5-coder:3b", 1.9, 84.0, "Compact 3B coder (fits 6GB VRAM comfortably)"),
        ("qwen2.5-coder:1.5b", 1.0, 78.0, "Fast 1.5B coder (resident alongside tools on 6GB / fast on CPU)"),
    ],
    "embed": [
        ("nomic-embed-text", 0.3, 95.0, "768-dim local semantic Q&A cache (CPU-safe)"),
        ("mxbai-embed-large", 0.7, 90.0, "1024-dim high-recall local embeddings"),
        ("all-minilm", 0.05, 80.0, "Ultra-tiny 46MB embedding model"),
    ],
}

_FIT_RANK = {"perfect": 0, "good": 1, "marginal": 2}
_KNOWN_OLLAMA_FAMILIES = {
    "qwen2.5",
    "qwen2.5-coder",
    "qwen3",
    "llama3",
    "llama3.1",
    "llama3.2",
    "gemma2",
    "gemma3",
    "phi3",
    "phi3.5",
    "phi4",
    "mistral",
    "codestral",
    "deepseek-r1",
    "deepseek-coder",
    "starcoder2",
    "smollm2",
}
_BASE_COMPLETION_PREFIXES = ("starcoder", "santacoder")
_NON_ROUTER_PREFIXES = ("starcoder", "santacoder", "codellama", "codestral")


def _is_base_completion_model(raw_name: str, tag: str) -> bool:
    if tag.lower().startswith(_BASE_COMPLETION_PREFIXES):
        return True
    low = raw_name.lower()
    return "-base" in low and "instruct" not in low and "chat" not in low


def _default_runner(argv: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def map_hf_to_ollama_tag(name: str, explicit_tag: str = "") -> str | None:
    """Map an llmfit HuggingFace repo ID (or Ollama tag) into an Ollama library tag."""
    if explicit_tag.strip():
        return explicit_tag.strip()
    raw = name.strip()
    if not raw:
        return None
    low = raw.lower()
    if low in HF_TO_OLLAMA:
        return HF_TO_OLLAMA[low]
    # Generic fallback for standard repo names like Org/Family-Size-Instruct(-MLX-...)
    slug = low.split("/", 1)[-1]
    slug = re.sub(r"(?:-(?:mlx|gguf|fp16|bf16|\d+bit))+$", "", slug)
    slug = re.sub(r"-(?:instruct|chat|it)$", "", slug)
    match = re.match(r"^([a-z0-9._-]+)-(\d+(?:\.\d+)?b)$", slug)
    if match and match.group(1) in _KNOWN_OLLAMA_FAMILIES:
        return f"{match.group(1)}:{match.group(2)}"
    if ":" in raw and "/" not in raw:
        return raw
    return None


def catalog_suggestions(role: Literal["router", "coder", "embed", "embed_model"]) -> list[dict[str, object]]:
    """Return curated catalog entries for ``router``, ``coder``, or ``embed`` / ``embed_model``."""
    key = "embed" if role == "embed_model" else role
    if key not in _BUILTIN_CATALOG:
        raise ValueError(f"Unsupported model role: {role!r}")
    return [
        {"tag": tag, "est_size_gb": size_gb, "score": score, "note": note}
        for tag, size_gb, score, note in _BUILTIN_CATALOG[key]
    ]


def _is_installed(tag: str, installed_names: set[str]) -> bool:
    canon = canonical_ollama_tag(tag)
    return canon in {canonical_ollama_tag(name) for name in installed_names}


def query_llmfit(role: str, *, binary: list[str], runner: LlmfitRunner | None = None) -> list[dict]:
    """Query `llmfit recommend --json` and return parsed model dicts (empty on error)."""
    if role == "embed":
        return []
    argv = [*binary, "recommend", "--json", "--limit", "6"]
    if role == "coder":
        argv.extend(["--use-case", "coding"])
    run = runner or _default_runner
    raw = run(argv)
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    models = data.get("models") if isinstance(data, dict) else data
    return [m for m in models if isinstance(m, dict)] if isinstance(models, list) else []


def _classify_fit(
    size_gb: float,
    usable_vram_gb: float,
    ram_gb: float,
    *,
    unified: bool,
) -> tuple[str, str] | None:
    if usable_vram_gb >= 1.0:
        if size_gb <= usable_vram_gb * 0.80:
            return "perfect", ("Unified" if unified else "GPU")
        if size_gb <= usable_vram_gb * 0.96:
            return "good", ("Unified" if unified else "GPU")
        if ram_gb >= size_gb * 1.6 and size_gb <= ram_gb * 0.55:
            return "marginal", "CPU+GPU"
        return None
    if ram_gb <= 0 or size_gb <= ram_gb * 0.35:
        return "perfect", "CPU"
    if size_gb <= ram_gb * 0.55:
        return "good", "CPU"
    if size_gb <= ram_gb * 0.72:
        return "marginal", "CPU"
    return None


def _builtin_choices(
    role: str,
    usable_vram_gb: float,
    ram_gb: float,
    unified: bool,
    installed_set: set[str],
) -> list[ModelChoice]:
    choices: list[ModelChoice] = []
    for tag, size_gb, base_score, note in _BUILTIN_CATALOG.get(role, []):
        if role == "embed":
            fit_level, run_mode = "perfect", "CPU"
        else:
            fit = _classify_fit(size_gb, usable_vram_gb, ram_gb, unified=unified)
            if fit is None:
                continue
            fit_level, run_mode = fit
        choices.append(
            ModelChoice(
                ollama_tag=tag,
                role=role,
                fit_level=fit_level,
                run_mode=run_mode,
                est_size_gb=size_gb,
                installed=_is_installed(tag, installed_set),
                source="builtin",
                score=base_score,
                note=note,
            )
        )
    if not choices and role in _BUILTIN_CATALOG:
        tag, size_gb, base_score, note = _BUILTIN_CATALOG[role][-1]
        choices.append(
            ModelChoice(
                ollama_tag=tag,
                role=role,
                fit_level="marginal",
                run_mode="CPU",
                est_size_gb=size_gb,
                installed=_is_installed(tag, installed_set),
                source="builtin",
                score=base_score,
                note=note,
            )
        )
    return choices


def _estimate_llmfit_gb(item: dict) -> float:
    if item.get("disk_size_gb"):
        return round(float(item["disk_size_gb"]), 2)
    if item.get("params_b"):
        return round(float(item["params_b"]) * 0.65, 2)
    if item.get("memory_required_gb"):
        return round(float(item["memory_required_gb"]), 2)
    return 0.0


def _convert_llmfit_items(
    raw_items: list[dict],
    role: str,
    installed_set: set[str],
) -> list[ModelChoice]:
    out: list[ModelChoice] = []
    for item in raw_items:
        fit = str(item.get("fit_level", "good")).lower()
        if fit not in _FIT_RANK:
            continue
        tag = map_hf_to_ollama_tag(str(item.get("name", "")), str(item.get("tag", "")))
        if not tag or _is_base_completion_model(str(item.get("name", "")), tag):
            continue
        est_gb = _estimate_llmfit_gb(item)
        if role == "router" and (est_gb > 3.5 or tag.startswith(_NON_ROUTER_PREFIXES)):
            continue  # routers must stay fast, compact, and instruction-tuned
        out.append(
            ModelChoice(
                ollama_tag=tag,
                role=role,
                fit_level=fit,
                run_mode=str(item.get("run_mode", "GPU")),
                est_size_gb=est_gb,
                installed=bool(item.get("installed")) or _is_installed(tag, installed_set),
                source="llmfit",
                score=float(item.get("score") or 80.0),
                note=f"llmfit ({item.get('best_quant') or 'auto'}, {item.get('run_mode') or 'auto'})",
            )
        )
    return out


def _merge_and_rank(llmfit_items: list[ModelChoice], builtin_items: list[ModelChoice]) -> list[ModelChoice]:
    merged: dict[str, ModelChoice] = {}
    for item in [*builtin_items, *llmfit_items]:
        prev = merged.get(item.ollama_tag)
        if prev is None or item.source == "llmfit":
            if prev is not None and item.est_size_gb <= 0 < prev.est_size_gb:
                item.est_size_gb = prev.est_size_gb
            merged[item.ollama_tag] = item
    ranked = sorted(
        merged.values(),
        key=lambda c: (_FIT_RANK.get(c.fit_level, 9), 0 if c.installed else 1, -c.score, c.est_size_gb),
    )
    if ranked:
        ranked[0].recommended = True
    return ranked


def recommend_models(
    report: MachineReport,
    *,
    use_llmfit: bool | None = None,
    runner: LlmfitRunner | None = None,
) -> dict[str, list[ModelChoice]]:
    """Return ranked Ollama model choices for ``router``, ``coder``, and ``embed`` roles."""
    installed_set = set(report.ollama.models)
    usable_vram = max((g.usable_vram_gb for g in report.gpus), default=0.0)
    unified = any(g.unified for g in report.gpus)

    llmfit_bin: list[str] | None = None
    if report.tools.get("llmfit") and use_llmfit is not False:
        llmfit_bin = ["llmfit"]
    elif use_llmfit is True and report.tools.get("uvx"):
        llmfit_bin = ["uvx", "llmfit"]

    result: dict[str, list[ModelChoice]] = {}
    for role in ("router", "coder", "embed"):
        raw_fit = query_llmfit(role, binary=llmfit_bin, runner=runner) if llmfit_bin else []
        llmfit_choices = _convert_llmfit_items(raw_fit, role, installed_set)
        builtin_choices = _builtin_choices(role, usable_vram, report.total_ram_gb, unified, installed_set)
        result[role] = _merge_and_rank(llmfit_choices, builtin_choices)
    return result
