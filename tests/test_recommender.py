from __future__ import annotations

import json

from aiorch.system.probe import DetectedIde, GpuInfo, MachineReport, OllamaStatus
from aiorch.system.recommender import map_hf_to_ollama_tag, recommend_models


def _report(
    *, vram_gb: float, ram_gb: float, models: list[str] | None = None, has_llmfit: bool = False
) -> MachineReport:
    gpus = [GpuInfo(vendor="NVIDIA", name="GPU", total_vram_gb=vram_gb, usable_vram_gb=vram_gb)] if vram_gb > 0 else []
    return MachineReport(
        os_name="Linux",
        arch="x86_64",
        python_version="3.12.0",
        total_ram_gb=ram_gb,
        gpus=gpus,
        recommended_profile="6gb" if 4 <= vram_gb < 10 else ("24gb" if vram_gb >= 20 else "cpu"),
        tools={"git": True, "uv": True, "llmfit": has_llmfit},
        git_version="git version 2.44.0",
        package_manager="apt-get",
        proxy_installed=False,
        cloud_keys_present={"ANTHROPIC_API_KEY": False, "GEMINI_API_KEY": False},
        ollama=OllamaStatus(binary_found=True, base_url="http://localhost:11434", reachable=True, models=models or []),
        ides=[DetectedIde(id="vscode", name="VS Code", config_path=".vscode/mcp.json", detected=True, reason="ok")],
        install_commands={"ollama": "curl", "llmfit": "curl", "uv": "curl"},
    )


def test_map_hf_to_ollama_and_llmfit_integration() -> None:
    assert map_hf_to_ollama_tag("Qwen/Qwen2.5-Coder-7B-Instruct") == "qwen2.5-coder:latest"
    assert map_hf_to_ollama_tag("Qwen/Qwen3-4B-MLX-4bit") == "qwen3:4b"

    def fake_llmfit(argv: list[str]) -> str | None:
        if "--use-case" in argv:
            return json.dumps(
                {
                    "models": [
                        {
                            "name": "Qwen/Qwen2.5-Coder-7B-Instruct",
                            "fit_level": "perfect",
                            "run_mode": "GPU",
                            "best_quant": "Q4_K_M",
                            "score": 98.0,
                            "disk_size_gb": 4.7,
                        },
                        {
                            "name": "Qwen/Qwen2.5-Coder-32B-Instruct",
                            "fit_level": "too_tight",
                            "run_mode": "CPU",
                            "score": 40.0,
                            "disk_size_gb": 19.0,
                        },
                    ]
                }
            )
        return json.dumps(
            {
                "models": [
                    {
                        "name": "meta-llama/Llama-3.2-3B-Instruct",
                        "fit_level": "perfect",
                        "run_mode": "GPU",
                        "best_quant": "Q4_K_M",
                        "score": 93.0,
                        "disk_size_gb": 2.0,
                    }
                ]
            }
        )

    recs = recommend_models(_report(vram_gb=12.0, ram_gb=32.0, has_llmfit=True), runner=fake_llmfit)
    coder_tags = [c.ollama_tag for c in recs["coder"]]
    assert coder_tags[0] == "qwen2.5-coder:latest"
    assert "qwen2.5-coder:32b" not in coder_tags  # too_tight excluded
    assert recs["coder"][0].source == "llmfit" and recs["coder"][0].recommended is True
    assert recs["router"][0].ollama_tag == "llama3.2:latest"


def test_builtin_recommender_fallback_across_hardware() -> None:
    cpu_recs = recommend_models(_report(vram_gb=0.0, ram_gb=8.0, has_llmfit=False))
    assert cpu_recs["coder"][0].ollama_tag in {"qwen2.5-coder:1.5b", "qwen2.5-coder:3b"}
    assert cpu_recs["embed"][0].ollama_tag == "nomic-embed-text"

    big_recs = recommend_models(_report(vram_gb=24.0, ram_gb=64.0, has_llmfit=False))
    assert big_recs["coder"][0].ollama_tag == "qwen2.5-coder:14b"

    # Already-installed local model wins within same fit tier
    installed_recs = recommend_models(_report(vram_gb=6.0, ram_gb=16.0, models=["qwen2.5-coder:1.5b"]))
    assert any(c.ollama_tag == "qwen2.5-coder:1.5b" and c.installed for c in installed_recs["coder"])
