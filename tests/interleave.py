"""Deterministic two-writer interleaving for `.ai-context` state tests.

`run_writer_during` starts a second writer in another thread the first time one of the target functions runs, and
lets the first writer go on once the second one has finished or is waiting for the state lock (plus a short settle
time). Without the lock the second writer finishes first and the first writer saves over it; with the lock it waits
and applies its change afterwards. `finish` joins the second writer and re-raises its error.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from types import ModuleType
from typing import Any

import pytest

import aiorch.cli
import aiorch.cli_monitors
import aiorch.mcp.tools
import aiorch.state.archive
import aiorch.state.store

SETTLE_S = 0.3
WRITER_TIMEOUT_S = 30.0

# Modules whose `file_lock` takes the state lock; the spy notes when the second writer asks for it.
_LOCK_USERS = (aiorch.state.store, aiorch.state.archive, aiorch.mcp.tools)

# `refresh_git_facts` as each writer calls it (the store's own name, or a name imported into a caller module).
GIT_REFRESH: list[tuple[ModuleType, str]] = [
    (aiorch.state.store, "refresh_git_facts"),
    (aiorch.cli, "refresh_git_facts"),
    (aiorch.cli_monitors, "refresh_git_facts"),
    (aiorch.mcp.tools, "refresh_git_facts"),
]


class SecondWriter:
    """The second writer's thread and what happened to it."""

    def __init__(self, writer: Callable[[], object]) -> None:
        self.writer = writer
        self.thread: threading.Thread | None = None
        self.error: BaseException | None = None
        self.asked_for_lock = threading.Event()
        self.done = threading.Event()
        self.waited_s: float | None = None
        self._start_lock = threading.Lock()

    def _run(self) -> None:
        try:
            self.writer()
        except BaseException as exc:  # re-raised by finish()
            self.error = exc
        finally:
            self.done.set()

    def start_once(self) -> None:
        with self._start_lock:
            if self.thread is not None:
                return
            self.thread = threading.Thread(target=self._run, name="second-writer", daemon=True)
        started = time.monotonic()
        self.thread.start()
        deadline = started + WRITER_TIMEOUT_S
        while time.monotonic() < deadline and not (self.done.is_set() or self.asked_for_lock.is_set()):
            time.sleep(0.01)
        self.done.wait(timeout=SETTLE_S)
        self.waited_s = round(time.monotonic() - started, 2)


def run_writer_during(
    monkeypatch: pytest.MonkeyPatch,
    writer: Callable[[], object],
    targets: Iterable[tuple[ModuleType, str]],
) -> SecondWriter:
    """Run `writer` in another thread the first time any target runs; each target is patched where it exists."""
    second = SecondWriter(writer)

    for module in _LOCK_USERS:
        real_lock = getattr(module, "file_lock", None)
        if real_lock is not None:
            monkeypatch.setattr(module, "file_lock", _lock_spy(real_lock, second))

    for module, name in targets:
        real = getattr(module, name, None)
        if real is not None:
            monkeypatch.setattr(module, name, _start_second_writer_first(real, second))
    return second


def finish(second: SecondWriter) -> None:
    """Wait for the second writer and re-raise its error."""
    assert second.thread is not None, "the second writer never started (no target function ran)"
    second.thread.join(timeout=WRITER_TIMEOUT_S)
    assert not second.thread.is_alive(), f"the second writer did not finish within {WRITER_TIMEOUT_S}s"
    if second.error is not None:
        raise second.error


def _lock_spy(real_lock: Callable[..., Any], second: SecondWriter) -> Callable[..., Any]:
    def spy(path: object, **kwargs: Any) -> Any:
        if threading.current_thread() is second.thread:
            second.asked_for_lock.set()
        return real_lock(path, **kwargs)

    return spy


def _start_second_writer_first(real: Callable[..., Any], second: SecondWriter) -> Callable[..., Any]:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if threading.current_thread() is not second.thread:
            second.start_once()
        return real(*args, **kwargs)

    return wrapper
