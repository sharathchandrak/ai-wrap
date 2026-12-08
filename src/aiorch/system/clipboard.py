"""Cross-platform Unicode-safe clipboard copy helper (D5-safe, pure stdlib)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from aiorch.config import atomic_write_text


def _copy_windows(text: str) -> bool:
    import ctypes
    from ctypes import wintypes

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE

    encoded = (text + "\0").encode("utf-16-le")
    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
    if not h_mem:
        return False
    ptr = kernel32.GlobalLock(h_mem)
    if not ptr:
        kernel32.GlobalFree(h_mem)
        return False
    ctypes.memmove(ptr, encoded, len(encoded))
    kernel32.GlobalUnlock(h_mem)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(h_mem)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
            kernel32.GlobalFree(h_mem)
            return False
        return True
    finally:
        user32.CloseClipboard()


def _linux_clipboard_cmd() -> list[str] | None:
    if os.environ.get("WSL_DISTRO_NAME") and shutil.which("powershell.exe"):
        return ["powershell.exe", "-NoProfile", "-Command", "$input | Set-Clipboard"]
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        return ["wl-copy"]
    if os.environ.get("DISPLAY"):
        if shutil.which("xclip"):
            return ["xclip", "-selection", "clipboard"]
        if shutil.which("xsel"):
            return ["xsel", "--clipboard", "--input"]
    return None


def _run_clipboard_cmd(cmd: list[str], text: str) -> bool:
    try:
        proc = subprocess.run(
            cmd,
            input=text.encode("utf-8"),
            stdin=None,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def copy_to_clipboard(text: str, *, fallback_file: Path | None = None) -> tuple[bool, str]:
    """Copy UTF-8 text to OS clipboard; optionally save to fallback_file on headless/failure."""
    copied = False
    try:
        if sys.platform == "win32":
            copied = _copy_windows(text)
        elif sys.platform == "darwin" and shutil.which("pbcopy"):
            copied = _run_clipboard_cmd(["pbcopy"], text)
        elif cmd := _linux_clipboard_cmd():
            copied = _run_clipboard_cmd(cmd, text)
    except Exception:
        copied = False

    if copied:
        return True, "copied to clipboard"
    if fallback_file is not None:
        try:
            atomic_write_text(fallback_file, text + ("\n" if not text.endswith("\n") else ""))
            return False, f"clipboard unavailable; saved to {fallback_file}"
        except OSError:
            pass
    return False, "clipboard unavailable"
