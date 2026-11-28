"""The few calls into Windows the monitor needs, in one place so tests can replace them."""

from __future__ import annotations

import subprocess
import sys


def run(cmd: list[str], timeout: float = 30) -> str:
    """A command's output ('' if it can't run). Console code page, like rfmon did, so netsh's text decodes."""
    try:
        r = subprocess.run(cmd, capture_output=True, encoding="mbcs" if sys.platform == "win32" else "utf-8",
                           errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                           timeout=timeout)
        return r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def pid_alive(pid: int) -> bool:
    if not pid or sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = wintypes.DWORD()
    k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return code.value == 259  # STILL_ACTIVE


def open_path(path) -> None:
    """Show a folder in Explorer (or the platform's file manager)."""
    import os
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606 - a fixed folder of ours, not user input
    else:
        subprocess.Popen(["xdg-open", str(path)])
