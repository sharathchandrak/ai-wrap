"""IDE hook ownership: per-handler updates, exact first backups and no-op writes (explicit paths under tmp_path)."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aiorch.system import ide_wire
from aiorch.system.ide_wire import (
    resolve_hook_command,
    wire_antigravity_plugin,
    wire_claude_hooks,
    wire_codex_hooks,
    wire_cursor_hooks,
    wire_ide_mcp,
)

LEGACY_FALLBACK = '"C:\\Program Files\\Python312\\python.exe" -m aiorch.hooks session-start --format claude'
POSIX_FALLBACK = "/usr/bin/python3 -m aiorch.hooks stop"
ON_PATH = "ai-wrap hook-event stop"
WITH_OPTIONS = [
    "python3.12 -B -m aiorch.hooks stop",
    '"C:\\Py\\python.exe" -X utf8 -m aiorch.hooks session-start --format claude',
]
OTHER_TOOL = "othertool hook-event stop"
USER_HANDLER = {"type": "command", "command": "my-own-startup-script.sh"}
OTHER_HANDLER = {"type": "command", "command": OTHER_TOOL}

ORIGINAL_BYTES = b"\xef\xbb\xbf" + '{\r\n    "note": "café"\r\n}\r\n'.encode()


def _matcher():
    return ide_wire.is_ai_wrap_handler


def _is_ours(command: object) -> bool:
    """Test-local check that does not depend on the matcher under test."""
    if not isinstance(command, str) or not command.strip():
        return False
    first = command.strip().split()[0].strip('"').replace("\\", "/").rsplit("/", 1)[-1].lower()
    if first in ("ai-wrap", "ai-wrap.exe"):
        return " hook-event" in command
    return "-m aiorch.hooks" in command


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _claude_commands(data: dict, event: str) -> list[str]:
    out: list[str] = []
    for group in data.get("hooks", {}).get(event, []):
        for handler in group.get("hooks", []):
            out.append(handler.get("command", ""))
    return out


def _handler(command: str, timeout: int = 10) -> dict:
    return {"type": "command", "command": command, "timeout": timeout}


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# --- matcher -----------------------------------------------------------------------------------------------------

ACCEPTED = [
    ON_PATH,
    "ai-wrap.exe hook-event stop",
    "AI-WRAP.EXE hook-event stop --format claude",
    '"C:\\Program Files\\ai-wrap\\ai-wrap.exe" hook-event stop',
    "C:\\Tools\\ai-wrap.exe hook-event session-start --format codex",
    "/usr/local/bin/ai-wrap hook-event stop",
    '"/opt/a b/ai-wrap" hook-event stop',
    "'/home/a b/.local/bin/ai-wrap' hook-event stop",
    LEGACY_FALLBACK,
    POSIX_FALLBACK,
    "python -m aiorch.hooks stop",
    "python3 -m aiorch.hooks stop",
    "python3.12 -m aiorch.hooks stop",
    "py -m aiorch.hooks stop",
    "pythonw -m aiorch.hooks stop",
    "pythonw.exe -m aiorch.hooks stop",
    "PYTHON.EXE -m aiorch.hooks stop",
    *WITH_OPTIONS,
    "python -Xutf8 -m aiorch.hooks stop",
    "python -W ignore -m aiorch.hooks stop",
    "python -B -OO -u -m aiorch.hooks stop",
    "python -m aiorch.entrypoint hook-event stop",
    "uv run ai-wrap hook-event stop",
    "uv --project /p run ai-wrap hook-event stop",
    "uvx ai-wrap hook-event stop",
    '& "C:\\x y\\ai-wrap.exe" hook-event stop',
    "ai-wrap\thook-event\tstop",
    "  ai-wrap hook-event stop  ",
    "ai-wrap hook-event pre-tool --format claude",
    "ai-wrap hook-event session-start --format antigravity",
    "python --check-hash-based-pycs never -m aiorch.hooks stop",
    "python -maiorch.hooks stop",
    "py -3.12 -m aiorch.hooks stop",
    "py -V:3.12 -m aiorch.hooks stop",
    "py -V:ContinuumAnalytics/Anaconda39-64 -m aiorch.hooks stop",
    "python -m aiorch.hooks",
    "uv run --no-sync ai-wrap hook-event stop",
    "C:\\Users\\u\\.local\\bin\\uv.exe run ai-wrap hook-event stop",
]

REJECTED = [
    OTHER_TOOL,
    "my-ai-wrap hook-event stop",
    "ai-wrap-helper hook-event stop",
    "echo ai-wrap hook-event stop",
    'bash -c "ai-wrap hook-event stop"',
    "python other.py -m aiorch.hooks stop",
    "python -m aiorch.hooksx stop",
    'python -c "import aiorch.hooks"',
    "notpython -m aiorch.hooks stop",
    "ai-wrap run -- x",
    "ai-wrap hook-eventx stop",
    "uv run othertool hook-event stop",
    "uv pip list",
    "uv ai-wrap hook-event stop",
    "uv run ai-wrap run stop",
    "python -m",
    "uv run ai-wrap run -- x",
    "uv --project /p run ai-wrap other",
    "uv run --project ai-wrap hook-event stop",
    "uvx --from ai-wrap ai-wrap hook-event stop",
    "ai-wrap hook-event stop && notify-send done",
    "ai-wrap hook-event stop; ./backup.sh",
    "ai-wrap hook-event stop | tee -a log.txt",
    "ai-wrap hook-event stop || true",
    "ai-wrap hook-event stop &",
    "ai-wrap hook-event stop >> hook.log 2>&1",
    "ai-wrap hook-event stop > hook.log",
    "ai-wrap hook-event stop < input.txt",
    "ai-wrap hook-event stop>>hook.log",
    "ai-wrap hook-event stop;",
    "ai-wrap hook-event stop --format claude extra",
    "ai-wrap hook-event stop --format",
    "ai-wrap hook-event stop --format other",
    "ai-wrap hook-event stop --verbose",
    "ai-wrap hook-event bogus",
    "ai-wrap hook-event",
    "ai-wrap hook-event stop\n./other.sh",
    "ai-wrap hook-event stop\r\n",
    "ai-wrap hook-event stop\r./other.sh",
    "python -m aiorch.hooks stop && ./mine.sh",
    "python -m aiorch.hooks stop extra",
    '"C:\\Py\\python.exe" -m aiorch.hooks stop > log',
    "ai-wrap\u00a0hook-event stop",
    "ai-wrap\x0bhook-event stop",
    "ai-wrap\x1chook-event stop",
    "ai-wrap hook-event\u00a0stop",
    "a\u0131-wrap hook-event stop",
    "pyth\u0131n -m aiorch.hooks stop",
    "ai-wrap.EXE\u00a0hook-event stop",
    "",
    None,
    42,
    ["ai-wrap"],
]


@pytest.mark.parametrize("command", ACCEPTED)
def test_handler_matcher_recognises_ai_wrap_commands(command: str) -> None:
    assert _matcher()(command) is True


@pytest.mark.parametrize("command", REJECTED, ids=[repr(c) for c in REJECTED])
def test_handler_matcher_ignores_other_commands(command: object) -> None:
    assert _matcher()(command) is False


@pytest.mark.parametrize("variant", ["which", "plain_exe", "spaced_exe", "frozen_windows", "frozen_posix"])
def test_handler_matcher_recognises_every_written_command(variant: str, monkeypatch: pytest.MonkeyPatch) -> None:
    matcher = _matcher()
    if variant == "which":
        monkeypatch.setattr("aiorch.system.ide_wire.shutil.which", lambda _name: "/usr/local/bin/ai-wrap")
    else:
        monkeypatch.setattr("aiorch.system.ide_wire.shutil.which", lambda _name: None)
    if variant == "plain_exe":
        monkeypatch.setattr(sys, "executable", "/usr/bin/python3.12")
    elif variant == "spaced_exe":
        monkeypatch.setattr(sys, "executable", "C:\\Program Files\\Python312\\python.exe")
    elif variant == "frozen_windows":
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", "C:\\Program Files\\ai-wrap\\ai-wrap.exe")
    elif variant == "frozen_posix":
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", "/opt/ai-wrap/ai-wrap")
    for event in ("session-start", "stop", "pre-tool"):
        for fmt in (None, "claude", "cursor", "codex", "antigravity"):
            command = resolve_hook_command(event, fmt=fmt)
            assert matcher(command) is True, command


# --- per-handler ownership ---------------------------------------------------------------------------------------


def _shared_group_settings(path: Path, event: str = "SessionStart") -> None:
    _write_json(path, {"hooks": {event: [{"hooks": [_handler(LEGACY_FALLBACK), USER_HANDLER]}]}})


@pytest.mark.parametrize("flavor", ["claude", "codex"])
@pytest.mark.parametrize("remove", [False, True], ids=["install", "remove"])
def test_user_handler_in_shared_group_is_kept(flavor: str, remove: bool, tmp_path: Path) -> None:
    path = tmp_path / flavor / "hooks.json"
    _shared_group_settings(path)
    wire = wire_claude_hooks if flavor == "claude" else wire_codex_hooks
    wire(path, remove=remove)
    groups = _read_json(path)["hooks"]["SessionStart"]
    if remove:
        assert groups == [{"hooks": [USER_HANDLER]}]
        return
    assert len(groups) == 1
    handlers = groups[0]["hooks"]
    assert [h["command"] for h in handlers if _is_ours(h["command"])] == [handlers[0]["command"]]
    assert handlers[0]["command"] == resolve_hook_command("session-start", fmt=flavor)
    assert handlers[1] == USER_HANDLER


def test_rewire_updates_ai_wrap_handler_in_place(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    _write_json(
        path,
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash|Edit", "hooks": [USER_HANDLER, _handler(WITH_OPTIONS[0], 5)]},
                ],
                "SessionStart": [{"hooks": [_handler(WITH_OPTIONS[1])]}],
            }
        },
    )
    wire_claude_hooks(path, shell_guard=True)
    hooks = _read_json(path)["hooks"]
    assert len(hooks["PreToolUse"]) == 1
    group = hooks["PreToolUse"][0]
    assert group["matcher"] == "Bash|Edit"
    assert group["hooks"][0] == USER_HANDLER
    assert group["hooks"][1] == _handler(resolve_hook_command("pre-tool", fmt="claude"), 5)
    assert len(group["hooks"]) == 2
    assert [g["hooks"] for g in hooks["SessionStart"]] == [
        [_handler(resolve_hook_command("session-start", fmt="claude"))]
    ]
    assert len(hooks["Stop"]) == 1


def test_extra_keys_on_ai_wrap_handler_are_kept(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    handler = {**_handler(LEGACY_FALLBACK), "statusMessage": "mine"}
    _write_json(path, {"hooks": {"SessionStart": [{"hooks": [handler]}]}})
    wire_claude_hooks(path)
    updated = _read_json(path)["hooks"]["SessionStart"][0]["hooks"][0]
    assert updated["statusMessage"] == "mine"
    assert updated["command"] == resolve_hook_command("session-start", fmt="claude")


@pytest.mark.parametrize("flavor", ["claude", "codex", "cursor"])
@pytest.mark.parametrize("remove", [False, True], ids=["install", "remove"])
def test_other_tool_handlers_are_kept(flavor: str, remove: bool, tmp_path: Path) -> None:
    path = tmp_path / flavor / "hooks.json"
    if flavor == "cursor":
        _write_json(path, {"version": 1, "hooks": {"stop": [{"command": OTHER_TOOL}]}})
        wire_cursor_hooks(path, remove=remove)
        commands = [e["command"] for e in _read_json(path)["hooks"]["stop"]]
    else:
        _write_json(path, {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": OTHER_TOOL}]}]}})
        (wire_claude_hooks if flavor == "claude" else wire_codex_hooks)(path, remove=remove)
        commands = _claude_commands(_read_json(path), "Stop")
    assert OTHER_TOOL in commands
    assert len([c for c in commands if _is_ours(c)]) == (0 if remove else 1)


def test_cursor_entries_keep_order_and_user_entries(tmp_path: Path) -> None:
    path = tmp_path / "hooks.json"
    _write_json(
        path, {"version": 1, "hooks": {"sessionStart": [{"command": LEGACY_FALLBACK}, {"command": "echo mine"}]}}
    )
    wire_cursor_hooks(path)
    start = _read_json(path)["hooks"]["sessionStart"]
    assert start == [{"command": resolve_hook_command("session-start", fmt="cursor")}, {"command": "echo mine"}]
    wire_cursor_hooks(path, remove=True)
    data = _read_json(path)
    assert data["hooks"]["sessionStart"] == [{"command": "echo mine"}]
    assert data["version"] == 1


# --- backups -----------------------------------------------------------------------------------------------------


class _Clock:
    """Stands in for `datetime` inside ide_wire; `value` is the time `now()` reports."""

    def __init__(self, value: datetime) -> None:
        self.value = value

    def now(self, tz=None) -> datetime:
        return self.value


def _bak(path: Path) -> Path:
    return path.with_name(path.name + ".ai-wrap.bak")


def _strip_claude(data: dict) -> None:
    data.pop("hooks", None)


def _strip_mcp(data: dict) -> None:
    data.pop("mcpServers", None)


@pytest.mark.parametrize("kind", ["claude_settings", "cursor_hooks", "mcp_config"])
def test_first_backup_is_exact_copy_and_never_replaced(kind: str, tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_bytes(ORIGINAL_BYTES)
    root = tmp_path / "repo"
    root.mkdir()
    strip = _strip_mcp if kind == "mcp_config" else _strip_claude
    install = {
        "claude_settings": lambda: wire_claude_hooks(path),
        "cursor_hooks": lambda: wire_cursor_hooks(path),
        "mcp_config": lambda: wire_ide_mcp("cursor", root, config_path=path),
    }[kind]
    install()
    assert _bak(path).read_bytes() == ORIGINAL_BYTES
    data = json.loads(path.read_text(encoding="utf-8"))
    strip(data)
    path.write_text(json.dumps(data, indent=4), encoding="utf-8")
    install()
    assert _bak(path).read_bytes() == ORIGINAL_BYTES


def test_first_backup_of_antigravity_hooks_is_the_first_install(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    hooks = plugins / "ai-wrap" / "hooks.json"
    wire_antigravity_plugin(plugins)
    first = hooks.read_bytes()
    wire_antigravity_plugin(plugins, shell_guard=True)
    wire_antigravity_plugin(plugins, shell_guard=False)
    assert hooks.read_bytes() == first
    assert _bak(hooks).read_bytes() == first


def test_later_changes_keep_three_timestamped_backups(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b'{"note": "x"}\n')
    clock = _Clock(datetime(2026, 5, 1, tzinfo=UTC))
    monkeypatch.setattr(ide_wire, "datetime", clock)
    mine = tmp_path / "settings.json.ai-wrap.mine.bak"
    plain = tmp_path / "settings.json.bak"
    mine.write_text("mine", encoding="utf-8")
    plain.write_text("plain", encoding="utf-8")
    before: list[bytes] = []
    for guard in (False, True, False, True, False):
        clock.value += timedelta(milliseconds=1)
        before.append(path.read_bytes())
        wire_claude_hooks(path, shell_guard=guard)
    assert _bak(path).read_bytes() == before[0]
    stamped = sorted(
        p for p in tmp_path.glob("settings.json.ai-wrap.*.bak") if p.name not in {_bak(path).name, mine.name}
    )
    assert len(stamped) == 3
    assert [p.read_bytes() for p in stamped] == before[2:5]
    assert mine.read_text(encoding="utf-8") == "mine" and plain.read_text(encoding="utf-8") == "plain"


def test_unchanged_config_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"model": "x"}\n', encoding="utf-8")
    wire_claude_hooks(path)
    state = (path.read_bytes(), path.stat().st_mtime_ns, _snapshot(tmp_path))
    result = wire_claude_hooks(path)
    assert result["changed"] is False
    assert (path.read_bytes(), path.stat().st_mtime_ns, _snapshot(tmp_path)) == state

    empty = tmp_path / "empty" / "settings.json"
    empty.parent.mkdir()
    empty.write_text('{"hooks": {"Stop": []}}\n', encoding="utf-8")
    before = _snapshot(empty.parent)
    result = wire_claude_hooks(empty, remove=True)
    assert result["changed"] is False
    assert _snapshot(empty.parent) == before

    mcp = tmp_path / "mcp" / "mcp.json"
    mcp.parent.mkdir()
    mcp.write_text('{"other": 1}\n', encoding="utf-8")
    assert wire_ide_mcp("cursor", tmp_path, config_path=mcp)["changed"] is True
    before = _snapshot(mcp.parent)
    assert wire_ide_mcp("cursor", tmp_path, config_path=mcp)["changed"] is False
    assert _snapshot(mcp.parent) == before


def test_changed_config_keeps_indent_line_endings_and_text(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes('{\r\n    "name": "Grüße"\r\n}\r\n'.encode())
    wire_claude_hooks(path)
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert "Grüße".encode() in raw
    assert b"\\u00" not in raw
    assert raw.count(b"\n") == raw.count(b"\r\n")
    assert b'\r\n    "name"' in raw


def test_bom_input_is_read_and_not_written(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(ORIGINAL_BYTES)
    wire_claude_hooks(path)
    assert not path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert json.loads(path.read_text(encoding="utf-8"))["note"] == "café"


def test_writers_report_changes_in_dry_run(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    writers = {
        "claude": lambda p, **kw: wire_claude_hooks(p / "claude.json", **kw),
        "codex": lambda p, **kw: wire_codex_hooks(p / "codex.json", **kw),
        "cursor": lambda p, **kw: wire_cursor_hooks(p / "cursor.json", **kw),
        "mcp": lambda p, **kw: wire_ide_mcp("cursor", root, config_path=p / "mcp.json", **kw),
        "antigravity": lambda p, **kw: wire_antigravity_plugin(p / "plugins", **kw),
    }
    for name, write in writers.items():
        base = tmp_path / name
        base.mkdir()
        assert write(base, dry_run=True)["changed"] is True, name
        assert _snapshot(base) == {}, name
        assert write(base)["changed"] is True, name
        before = _snapshot(base)
        assert write(base, dry_run=True)["changed"] is False, name
        assert write(base)["changed"] is False, name
        assert _snapshot(base) == before, name


def test_empty_config_file_counts_as_empty_object(tmp_path: Path) -> None:
    for content in (b"", b"  \r\n"):
        path = tmp_path / "mcp.json"
        path.write_bytes(content)
        wire_ide_mcp("cursor", tmp_path, config_path=path)
        assert "ai-wrap" in json.loads(path.read_text(encoding="utf-8"))["mcpServers"]


# --- unreadable configs ------------------------------------------------------------------------------------------


def test_unreadable_configs_are_left_unchanged_with_one_line_messages(tmp_path: Path) -> None:
    jsonc = tmp_path / "a.json"
    jsonc.write_bytes(b'{\n  // mine\n  "servers": {},\n}\n')
    with pytest.raises(ValueError) as excinfo:
        wire_ide_mcp("cursor", tmp_path, config_path=jsonc)
    message = str(excinfo.value)
    assert message.startswith(f"Left {jsonc} unchanged: it is not plain JSON (")
    assert "line 2" in message and "\n" not in message
    assert message.endswith(
        "Remove comments or trailing commas, or add the ai-wrap entry by hand (`ai-wrap mcp config` prints it)."
    )

    latin = tmp_path / "b.json"
    latin.write_bytes(b'{"name": "caf\xe9"}')
    with pytest.raises(ValueError) as excinfo:
        wire_claude_hooks(latin)
    assert (
        str(excinfo.value)
        == f"Left {latin} unchanged: it is not UTF-8 text. Save it as UTF-8 and run the command again."
    )

    array = tmp_path / "c.json"
    array.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        wire_cursor_hooks(array)
    assert str(excinfo.value) == f"Left {array} unchanged: expected a JSON object at the top level."
    assert (jsonc.read_bytes(), latin.read_bytes(), array.read_text(encoding="utf-8")) == (
        b'{\n  // mine\n  "servers": {},\n}\n',
        b'{"name": "caf\xe9"}',
        "[]",
    )
    assert not list(tmp_path.glob("*.bak"))


def test_remove_ide_hooks_skips_unreadable_file_and_continues(tmp_path: Path) -> None:
    claude = tmp_path / "settings.json"
    claude.write_bytes(b"{ // mine\n}")
    cursor = tmp_path / "cursor-hooks.json"
    wire_cursor_hooks(cursor)
    results = ide_wire.remove_ide_hooks(claude_settings_path=claude, cursor_hooks_path=cursor)
    by_ide = {r["ide"]: r for r in results}
    assert by_ide["claude_code_hooks"]["removed"] is False and by_ide["claude_code_hooks"]["error"]
    assert by_ide["cursor_hooks"]["removed"] is True and "error" not in by_ide["cursor_hooks"]
    assert claude.read_bytes() == b"{ // mine\n}"
    assert "hooks" not in _read_json(cursor)


# --- helpers used by refresh -------------------------------------------------------------------------------------


def test_wired_state_helpers(tmp_path: Path) -> None:
    mcp = tmp_path / "mcp.json"
    assert ide_wire.mcp_entry_present("cursor", mcp) is False
    _write_json(mcp, {"mcpServers": {"other": {}}})
    assert ide_wire.mcp_entry_present("cursor", mcp) is False
    wire_ide_mcp("cursor", tmp_path, config_path=mcp)
    assert ide_wire.mcp_entry_present("cursor", mcp) is True

    claude = tmp_path / "settings.json"
    cursor = tmp_path / "hooks.json"
    _shared_group_settings(claude)
    _write_json(cursor, {"version": 1, "hooks": {"stop": [{"command": OTHER_TOOL}]}})
    assert ide_wire.hooks_present(claude, "claude") is True
    assert ide_wire.hooks_present(cursor, "cursor") is False
    assert ide_wire.hooks_present(tmp_path / "missing.json", "claude") is False


# --- guards: behaviour that holds before and after the change ----------------------------------------------------


@pytest.mark.parametrize("flavor", ["claude", "codex", "cursor"])
def test_fresh_install_and_remove_round_trip(flavor: str, tmp_path: Path) -> None:
    path = tmp_path / "hooks.json"
    wire = {"claude": wire_claude_hooks, "codex": wire_codex_hooks, "cursor": wire_cursor_hooks}[flavor]
    wire(path)
    wire(path)
    data = _read_json(path)
    key = "sessionStart" if flavor == "cursor" else "SessionStart"
    entries = data["hooks"][key]
    commands = [e["command"] for e in entries] if flavor == "cursor" else _claude_commands(data, key)
    assert len([c for c in commands if _is_ours(c)]) == 1
    wire(path, remove=True)
    assert "hooks" not in _read_json(path)


def test_mcp_merge_keeps_other_servers(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    _write_json(path, {"mcpServers": {"mine": {"command": "x"}}, "extra": [1, 2]})
    wire_ide_mcp("cursor", tmp_path, config_path=path)
    data = _read_json(path)
    assert data["mcpServers"]["mine"] == {"command": "x"} and "ai-wrap" in data["mcpServers"]
    assert data["extra"] == [1, 2]


def test_remove_deletes_the_antigravity_plugin_directory(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    wire_antigravity_plugin(plugins)
    results = ide_wire.remove_ide_hooks(antigravity_plugins_dir=plugins)
    assert results[0]["removed"] is True and not (plugins / "ai-wrap").exists()


# --- command shapes: nothing beyond what ai-wrap writes ---------------------------------------------------------


def test_matcher_ignores_words_after_a_quoted_program_name() -> None:
    assert _matcher()('"ai-wrap" hook-event stop && echo hi') is False
    assert _matcher()("'ai-wrap' hook-event stop | cat") is False
    assert _matcher()('"ai-wrap"hook-event stop') is False


def test_matcher_handles_very_long_quoted_commands_quickly() -> None:
    import time

    started = time.monotonic()
    assert _matcher()("'" + "a" * 300_000) is False
    assert _matcher()("'" + "ai-wrap " * 40_000 + "hook-event stop") is False
    assert time.monotonic() - started < 2


# --- groups and entries ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("flavor", ["claude", "codex"])
def test_two_ai_wrap_handlers_in_one_group_leave_one(flavor: str, tmp_path: Path) -> None:
    path = tmp_path / "hooks.json"
    _write_json(
        path,
        {"hooks": {"Stop": [{"hooks": [USER_HANDLER, _handler(POSIX_FALLBACK), OTHER_HANDLER, _handler(ON_PATH)]}]}},
    )
    wire = wire_claude_hooks if flavor == "claude" else wire_codex_hooks
    wire(path)
    (group,) = _read_json(path)["hooks"]["Stop"]
    commands = [h["command"] for h in group["hooks"]]
    assert commands == [USER_HANDLER["command"], resolve_hook_command("stop", fmt=flavor), OTHER_TOOL]
    wire(path, remove=True)
    (group,) = _read_json(path)["hooks"]["Stop"]
    assert [h["command"] for h in group["hooks"]] == [USER_HANDLER["command"], OTHER_TOOL]


@pytest.mark.parametrize("remove", [False, True], ids=["install", "remove"])
def test_group_whose_hooks_are_not_a_list_is_kept(remove: bool, tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    odd = {"matcher": "x", "hooks": "not a list"}
    _write_json(path, {"hooks": {"Stop": [odd, {"hooks": [_handler(POSIX_FALLBACK)]}], "SessionStart": [odd]}})
    wire_claude_hooks(path, remove=remove)
    hooks = _read_json(path)["hooks"]
    assert hooks["Stop"][0] == odd and hooks["SessionStart"][0] == odd


@pytest.mark.parametrize("version", [1, 2, "next"])
def test_cursor_version_is_kept_as_found(version: object, tmp_path: Path) -> None:
    path = tmp_path / "hooks.json"
    _write_json(path, {"version": version, "hooks": {"stop": [{"command": OTHER_TOOL}]}})
    wire_cursor_hooks(path)
    assert _read_json(path)["version"] == version
    wire_cursor_hooks(path, remove=True)
    assert _read_json(path)["version"] == version
    fresh = tmp_path / "fresh.json"
    wire_cursor_hooks(fresh)
    assert _read_json(fresh)["version"] == 1


@pytest.mark.parametrize("flavor", ["claude", "cursor"])
def test_empty_hooks_object_that_was_empty_before_is_kept(flavor: str, tmp_path: Path) -> None:
    path = tmp_path / "hooks.json"
    path.write_text('{\n  "hooks": {}\n}\n', encoding="utf-8")
    result = (wire_claude_hooks if flavor == "claude" else wire_cursor_hooks)(path, remove=True)
    assert result["changed"] is False
    assert _read_json(path) == {"hooks": {}}
    assert not list(tmp_path.glob("*.bak"))


def test_tab_indent_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b'{\n\t"name": "x"\n}\n')
    wire_claude_hooks(path)
    raw = path.read_bytes()
    assert raw.startswith(b'{\n\t"name": "x",\n\t"hooks": {\n\t\t"SessionStart"')
    assert b"  " not in raw


# --- text that JSON allows but UTF-8 cannot hold -----------------------------------------------------------------

LONE_SURROGATE_JSON = b'{"display": "cut \\ud83d", "name": "caf\xc3\xa9", "emoji": "\\ud83d\\ude00"}\n'


@pytest.mark.parametrize("kind", ["claude_json", "cursor_mcp", "claude_hooks"])
def test_lone_surrogate_escape_is_written_as_an_escape(kind: str, tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_bytes(LONE_SURROGATE_JSON)
    if kind == "claude_hooks":
        result = wire_claude_hooks(path)
    else:
        result = wire_ide_mcp("claude_code" if kind == "claude_json" else "cursor", tmp_path, config_path=path)
    assert result["changed"] is True
    raw = path.read_bytes()
    assert b"\\ud83d" in raw and "café".encode() in raw
    data = json.loads(raw.decode("utf-8"))
    assert data["display"] == "cut \ud83d" and data["name"] == "café" and data["emoji"] == "\U0001f600"
    assert _bak(path).read_bytes() == LONE_SURROGATE_JSON
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.json", "config.json.ai-wrap.bak"]


def test_nothing_is_written_when_rendering_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b'{"note": "x"}\n')

    def refuse(*_args, **_kwargs):
        raise ValueError("cannot render")

    monkeypatch.setattr(ide_wire, "_render_like", refuse)
    with pytest.raises(ValueError, match="cannot render"):
        wire_claude_hooks(path)
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]
    assert path.read_bytes() == b'{"note": "x"}\n'


# --- backups: names, pruning, bytes ------------------------------------------------------------------------------


def _timestamped(path: Path) -> list[str]:
    skip = {_bak(path).name}
    return sorted(p.name for p in path.parent.glob(f"{path.name}.ai-wrap.*.bak") if p.name not in skip)


def test_backup_written_by_this_call_survives_a_clock_that_went_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b'{"note": "x"}\n')
    clock = _Clock(datetime(2026, 5, 1, tzinfo=UTC))
    monkeypatch.setattr(ide_wire, "datetime", clock)
    for step in range(5):
        clock.value += timedelta(seconds=1)
        wire_claude_hooks(path, shell_guard=step % 2 == 0)
    clock.value = datetime(2020, 1, 1, tzinfo=UTC)
    before = path.read_bytes()
    result = wire_claude_hooks(path, shell_guard=False)
    assert result["changed"] is True
    written = Path(result["backup"])
    assert written.exists() and written.read_bytes() == before
    assert _bak(path).exists()


def test_same_timestamp_many_times_keeps_each_new_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b'{"note": "x"}\n')
    clock = _Clock(datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC))
    monkeypatch.setattr(ide_wire, "datetime", clock)
    wire_claude_hooks(path)  # the first backup, never pruned
    states: list[bytes] = []
    for step in range(7):
        states.append(path.read_bytes())
        result = wire_claude_hooks(path, shell_guard=step % 2 == 0)
        written = Path(result["backup"])
        assert written.exists() and written.read_bytes() == states[-1], step
    kept = _timestamped(path)
    assert [path.parent.joinpath(name).read_bytes() for name in kept] == states[-3:]
    assert kept == [
        "settings.json.ai-wrap.20260501T120000000000Z-5.bak",
        "settings.json.ai-wrap.20260501T120000000000Z-6.bak",
        "settings.json.ai-wrap.20260501T120000000000Z-7.bak",
    ]


def test_backup_number_is_one_above_the_highest_in_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b'{"note": "x"}\n')
    clock = _Clock(datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC))
    monkeypatch.setattr(ide_wire, "datetime", clock)
    wire_claude_hooks(path)
    stamp = "20260501T120000000000Z"
    for name in (f"{stamp}.bak", f"{stamp}-5.bak"):
        (tmp_path / f"settings.json.ai-wrap.{name}").write_bytes(b"old")
    result = wire_claude_hooks(path, shell_guard=True)
    assert Path(result["backup"]).name == f"settings.json.ai-wrap.{stamp}-6.bak"


def test_backups_keep_the_first_copy_and_the_newest_three(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b'{"note": "x"}\n')
    clock = _Clock(datetime(2026, 5, 1, tzinfo=UTC))
    monkeypatch.setattr(ide_wire, "datetime", clock)
    states: list[bytes] = []
    for step in range(6):
        clock.value += timedelta(milliseconds=1)
        states.append(path.read_bytes())
        wire_claude_hooks(path, shell_guard=step % 2 == 0)
    assert _bak(path).read_bytes() == states[0]
    assert [(tmp_path / name).read_bytes() for name in _timestamped(path)] == states[-3:]


def test_backup_copies_bytes_that_are_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "hooks.json"
    raw = b"\xff\xfe{\x00}\r\n\x80"
    path.write_bytes(b"{}")
    first = ide_wire.backup_once(path, raw)
    assert first.read_bytes() == raw
    second = ide_wire.backup_once(path, b"\xc3\x28")
    assert second.read_bytes() == b"\xc3\x28" and first.read_bytes() == raw
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")) == []


def test_antigravity_hooks_file_that_is_not_utf8_is_backed_up_and_replaced(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    wire_antigravity_plugin(plugins)
    hooks = plugins / "ai-wrap" / "hooks.json"
    hooks.write_bytes(b'\xff\xfe{"x": 1}')
    result = wire_antigravity_plugin(plugins, shell_guard=True)
    assert result["changed"] is True
    assert _bak(hooks).read_bytes() == b'\xff\xfe{"x": 1}'
    assert "PreToolUse" in _read_json(hooks)["ai-wrap-handoff"]


def test_hook_file_message_does_not_point_to_the_mcp_command(tmp_path: Path) -> None:
    jsonc = tmp_path / "hooks.json"
    jsonc.write_bytes(b'{\n  // mine\n  "hooks": {},\n}\n')
    for wire in (wire_claude_hooks, wire_codex_hooks, wire_cursor_hooks):
        with pytest.raises(ValueError) as excinfo:
            wire(jsonc)
        message = str(excinfo.value)
        assert "ai-wrap mcp config" not in message and "\n" not in message
        assert message.endswith("Remove comments or trailing commas, or add ai-wrap's hook entries by hand.")
    with pytest.raises(ValueError, match="ai-wrap mcp config"):
        wire_ide_mcp("cursor", tmp_path, config_path=jsonc)
    with pytest.raises(ValueError, match="hook entries by hand"):
        ide_wire.hooks_present(jsonc, "claude")
