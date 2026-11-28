"""Windows toasts through Windows PowerShell's WinRT access (the same trick rfmon uses). Optional: failures are ignored."""

from __future__ import annotations

import subprocess
import sys
from xml.sax.saxutils import escape

from homenet.presence import Event

PS_TOAST = r"""
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml('<toast><visual><binding template="ToastGeneric"><text>{title}</text><text>{body}</text></binding></visual></toast>')
$app = '{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""

MAX_SEPARATE = 3  # more events than this in one check become a single summary toast


def _quote(text: str) -> str:
    return escape(text).replace("'", "''")


def toast_script(title: str, body: str) -> str:
    return PS_TOAST.format(title=_quote(title), body=_quote(body))


def toast(title: str, body: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", toast_script(title, body)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except OSError:
        return False


def messages(events: list[Event]) -> list[tuple[str, str]]:
    """(title, body) pairs to show for one check's events."""
    if not events:
        return []
    if len(events) > MAX_SEPARATE:
        return [("homenet", "; ".join(e.text for e in events[:6]) + (" ..." if len(events) > 6 else ""))]
    titles = {"arrived": "Arrived home", "left": "Left home", "new_unknown": "New device", "flagged": "Unknown device"}
    return [(titles.get(e.kind, "homenet"), e.text) for e in events]


def send(events: list[Event], enabled: bool = True, show=None) -> int:
    if not enabled:
        return 0
    show = show or toast
    return sum(1 for title, body in messages(events) if show(title, body))
