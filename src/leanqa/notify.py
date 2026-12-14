"""A desktop notification when a run waits for the person (sign-in details, a permission, a question).

Standard library only: ``osascript`` on macOS, ``notify-send`` on Linux, a PowerShell toast on Windows. A missing
tool, a headless server or Docker simply means no notification; the run never depends on it. Turned off with
``LEANQA_NOTIFY=false``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading


def _clean(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


def _command(title: str, message: str) -> list[str] | None:
    if sys.platform == "darwin" and shutil.which("osascript"):
        def quote(value: str) -> str:
            return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
        script = f"display notification {quote(message)} with title {quote(title)} sound name \"Glass\""
        return ["osascript", "-e", script]
    if sys.platform.startswith("linux") and shutil.which("notify-send") and (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        return ["notify-send", "--urgency=critical", "--app-name=LeanQA", title, message]
    if sys.platform == "win32" and shutil.which("powershell"):
        def ps(value: str) -> str:
            return "'" + value.replace("'", "''") + "'"
        script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]"
            " > $null; $t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
            "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); $x = $t.GetElementsByTagName('text'); "
            f"$x.Item(0).AppendChild($t.CreateTextNode({ps(title)})) > $null; "
            f"$x.Item(1).AppendChild($t.CreateTextNode({ps(message)})) > $null; "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('LeanQA').Show("
            "[Windows.UI.Notifications.ToastNotification]::new($t))"
        )
        return ["powershell", "-NoProfile", "-Command", script]
    return None


def desktop(title: str, message: str, *, enabled: bool = True) -> bool:
    """Show a notification without waiting for it. ``True`` when a notifier was started."""
    if not enabled or os.environ.get("LEANQA_IN_DOCKER"):
        return False
    argv = _command(_clean(title, 80), _clean(message, 240))
    if argv is None:
        return False

    def run() -> None:
        try:
            subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()
    return True


__all__ = ["desktop"]
