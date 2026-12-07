from __future__ import annotations

import json
from pathlib import Path

_ALLOWED_MANIFEST_KEYS = {
    "name",
    "displayName",
    "version",
    "description",
    "author",
    "homepage",
    "repository",
    "logo",
    "suggestedPrompts",
    "disabled",
}


def test_antigravity_plugin_bundle_is_valid() -> None:
    root = Path(__file__).resolve().parents[1] / "plugins" / "antigravity"
    manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    assert set(manifest) <= _ALLOWED_MANIFEST_KEYS
    assert manifest["name"] == "ai-wrap"
    assert len(manifest["suggestedPrompts"]) == 3

    mcp = json.loads((root / "mcp_config.json").read_text(encoding="utf-8"))
    assert mcp["mcpServers"]["ai-wrap"]["type"] == "stdio"
    assert mcp["mcpServers"]["ai-wrap"]["command"] == "uvx"

    rules = (root / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert not rules.startswith("---")

    skill = (root / "skills" / "ai-wrap-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: ai-wrap-workflow\n")
