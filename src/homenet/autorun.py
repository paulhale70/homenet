"""Run `python -m homenet check` automatically with Windows Task Scheduler."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TASK_NAME = "homenet check"
LEGACY_TASK_NAME = "home-presence check"   # the task's name before the rename; removed when homenet's is installed


def command(log_file: Path, python: Path | None = None) -> str:
    """The command the task runs. pythonw.exe means no console window pops up every few minutes."""
    exe = Path(python or sys.executable)
    windowless = exe.with_name("pythonw.exe")
    chosen = windowless if windowless.is_file() else exe
    return f'"{chosen}" -m homenet check --log "{log_file}"'


def install_args(every_minutes: int, log_file: Path, python: Path | None = None) -> list[str]:
    if every_minutes < 1:
        raise ValueError("every_minutes must be at least 1")
    return ["/Create", "/F", "/SC", "MINUTE", "/MO", str(every_minutes),
            "/TN", TASK_NAME, "/TR", command(log_file, python)]


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, text=True)


def install(every_minutes: int, log_file: Path) -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, ("Automatic runs are set up for Windows only. Elsewhere, add a cron entry such as:\n"
                       f"*/{every_minutes} * * * * {sys.executable} -m homenet check --log {log_file}")
    result = _schtasks(*install_args(every_minutes, log_file))
    ok, message = result.returncode == 0, (result.stdout or result.stderr).strip()
    if ok and _remove_legacy():
        message += f"\nRemoved the old '{LEGACY_TASK_NAME}' task, so checks don't run twice."
    return ok, message


def _remove_legacy() -> bool:
    """Delete the pre-rename task if it exists. True when one was removed."""
    if _schtasks("/Query", "/TN", LEGACY_TASK_NAME).returncode != 0:
        return False
    return _schtasks("/Delete", "/F", "/TN", LEGACY_TASK_NAME).returncode == 0


def remove() -> tuple[bool, str]:
    result = _schtasks("/Delete", "/F", "/TN", TASK_NAME)
    _remove_legacy()
    return result.returncode == 0, (result.stdout or result.stderr).strip()


def status() -> tuple[bool, str]:
    result = _schtasks("/Query", "/TN", TASK_NAME, "/V", "/FO", "LIST")
    if result.returncode != 0:
        return False, "Not installed. Run 'python -m homenet autorun install' to check automatically."
    keep = ("TaskName", "Next Run Time", "Last Run Time", "Last Result", "Status", "Repeat: Every")
    lines = [l.strip() for l in result.stdout.splitlines() if l.strip().startswith(keep)]
    return True, "\n".join(lines)
