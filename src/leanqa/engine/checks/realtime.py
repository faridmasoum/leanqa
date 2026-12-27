"""WebSocket checks on the app's own sockets: the browser's view of a realtime channel, nothing extra is sent.

A socket is a finding when
- it cannot be opened (the browser reports a connection error: refused handshake, wrong address, blocked);
- it closes with an abnormal code (the server crashed, dropped the connection or broke the protocol);
- it receives a frame that reports an error (JSON with ``type: "error"``, or a non-empty ``error``/``errors``).

Only sockets on the app's own host are judged. The close code is not shown by Playwright (neither by the DevTools
protocol), so a small script installed before the page's own scripts records it in the page; if it is missing (a
socket opened by a worker, a page that was already open) the close is not judged and the log says so.
"""

from __future__ import annotations

import asyncio
import json
import weakref
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ...projectfile import host_allowed

if TYPE_CHECKING:
    from playwright.async_api import Page, WebSocket

    from .monitor import PageMonitor

# What the close event of a WebSocket reports. A page closing its own socket (1000), a page being left (1001) and a
# frame with no code (1005) are normal. Codes 4000-4999 are the app's own and mean what the app says: not judged.
ABNORMAL = {
    1002: "protocol error", 1003: "data of a type it cannot accept", 1006: "connection lost without a close frame",
    1007: "data that does not fit the message type", 1008: "policy violation", 1009: "message too big",
    1010: "missing extension", 1011: "internal server error", 1012: "service restarting",
    1013: "try again later", 1014: "bad gateway", 1015: "TLS handshake failed",
}
# Low: a dropped channel is often the network (a laptop that slept) and the page may reconnect. The server saying it
# crashed (1011) is the app's fault. A socket that cannot be opened at all is a feature that does not work.
CLOSE_SEVERITY = {1011: "medium"}
CLOSE_DEFAULT_SEVERITY = "low"
CONNECT_SEVERITY = "medium"
ERROR_FRAME_SEVERITY = "low"  # an error message may be the app's way to say "invalid input" to a user
MAX_SOCKETS = 50  # sockets watched per page; a page that opens more than this is a loop, not a channel
MAX_FRAMES = 300  # frames read per socket
MAX_FRAME_CHARS = 20_000  # a larger frame is data, not a message
CLOSE_WAIT = (0.1, 0.2, 0.4)  # seconds waited, in turn, for the page to report the close code

# Installed in every document before its scripts run. A Proxy keeps WebSocket's name, statics and instanceof.
HOOK = """(() => {
  const Native = window.WebSocket;
  if (!Native || window.__leanqaSockets) return;
  const closed = window.__leanqaSockets = [];
  window.WebSocket = new Proxy(Native, {
    construct(target, args) {
      const socket = new target(...args);
      socket.addEventListener('close', (e) => {
        if (closed.length < 200) closed.push({url: socket.url, code: e.code, clean: e.wasClean});
      });
      return socket;
    },
  });
})();"""
TAKE = """(url) => {
  const list = window.__leanqaSockets || [];
  const same = (a, b) => a.replace(/\\/$/, '') === b.replace(/\\/$/, '');
  const i = list.findIndex((e) => same(e.url, url));
  return i < 0 ? null : list.splice(i, 1)[0];
}"""

_HOOKED: weakref.WeakSet[Any] = weakref.WeakSet()


def error_frame(payload: Any) -> str | None:
    """The message of a frame that reports an error, or None. Only JSON objects are read: a text frame that merely
    contains the word is not an error, and neither is ``"error": null`` or ``"errors": []``."""
    if not isinstance(payload, str) or len(payload) > MAX_FRAME_CHARS or not payload.lstrip().startswith("{"):
        return None
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    kind = str(data.get("type") or data.get("event") or "").lower()
    error, errors = data.get("error"), data.get("errors")
    if kind not in ("error", "err", "exception", "failure") and not error and not (isinstance(errors, list) and errors):
        return None
    detail = data.get("message") or data.get("detail") or error or (errors[0] if isinstance(errors, list) and errors
                                                                       else "")
    if isinstance(detail, dict):
        detail = detail.get("message") or json.dumps(detail)
    return str(detail or payload)[:200]


def socket_key(url: str) -> str:
    """The socket's address without its query: the same channel is the same finding."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/') or '/'}"


class RealtimeWatch:
    """The WebSockets of one page, for one monitor. ``on_websocket`` is the Playwright "websocket" handler."""

    def __init__(self, monitor: PageMonitor):
        self.monitor = monitor
        self.ctx = monitor.ctx
        self.page: Page = monitor.page
        self.watched = 0
        self._install()

    def _install(self) -> None:
        # One script per page: a page serves one monitor after another.
        if self.page in _HOOKED:
            return
        _HOOKED.add(self.page)
        task = asyncio.ensure_future(self._add_hook())
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)

    async def _add_hook(self) -> None:
        try:
            await self.page.add_init_script(HOOK)
        except Exception:
            _HOOKED.discard(self.page)  # a closed page: the next monitor tries again on its own page

    def own(self, url: str) -> bool:
        host = urlsplit(url).hostname or ""
        return bool(host) and host_allowed(host, [urlsplit(self.ctx.base_url).hostname or ""])

    def enabled(self) -> bool:
        from .api import ApiChecks

        return ApiChecks.of(self.ctx).enabled()

    # --- events ------------------------------------------------------------------------------------------------
    def on_websocket(self, socket: WebSocket) -> None:
        try:
            self._watch(socket)
        except Exception as exc:  # never raise into Playwright
            self.ctx.log(f"websocket: {socket.url} could not be watched ({str(exc).splitlines()[0][:120]})",
                         "warning")

    def _watch(self, socket: WebSocket) -> None:
        url = socket.url
        if self.monitor.muted or not self.enabled():
            return
        if not self.own(url):
            self.ctx.log(f"websocket: {socket_key(url)} is not on the app's own host: not judged")
            return
        if self.watched >= MAX_SOCKETS:
            return
        self.watched += 1
        key = socket_key(url)
        state: dict[str, Any] = {"frames": 0, "failed": False, "errors": 0}
        self.ctx.log(f"websocket: watching {key}")
        socket.on("framereceived", lambda payload: self._frame(key, state, payload))
        socket.on("socketerror", lambda error: self._error(key, state, str(error)))
        socket.on("close", lambda _socket: self._closed(socket, key, state))

    def _finding(self, severity: str, title: str, text: str, key: str, rule: str, details: dict[str, Any]) -> None:
        from .monitor import Finding

        page_url = self.page.url
        self.monitor.pending.append(Finding(
            "network", severity, title, text, page_url, {"resource": key, "endpoint": key, **details},
            fingerprint=f"ws|{rule}|{key}",
        ))

    def _frame(self, key: str, state: dict[str, Any], payload: Any) -> None:
        state["frames"] += 1
        if state["frames"] > MAX_FRAMES or self.monitor.muted:
            return
        message = error_frame(payload)
        if message is None:
            return
        state["errors"] += 1
        if state["errors"] > 1:
            return
        self.ctx.log(f"websocket: {key} received an error frame ({message[:80]}): filed")
        self._finding(
            ERROR_FRAME_SEVERITY, f"WebSocket sends an error message: {key[:100]}",
            f"The socket {key} received a frame that reports an error: {message}. The page's code has to handle it "
            "(show it, retry, or stop sending); if nothing on the page changes, the user sees a channel that "
            "silently does not work.",
            key, "frame", {"message": message, "frame_number": state["frames"]},
        )

    def _error(self, key: str, state: dict[str, Any], error: str) -> None:
        state["failed"] = True
        if self.monitor.muted:
            return
        self.ctx.log(f"websocket: {key} could not be opened ({error[:120]}): filed")
        self._finding(
            CONNECT_SEVERITY, f"WebSocket cannot connect: {key[:100]}",
            f"The browser could not open the socket {key}: {error[:300]}. Features that use it (live updates, chat, "
            "notifications) do not work. Check the address, the proxy's upgrade headers and the server's "
            "origin and authentication checks.",
            key, "connect", {"error": error[:300]},
        )

    def _closed(self, socket: WebSocket, key: str, state: dict[str, Any]) -> None:
        if state["failed"] or self.monitor.muted:
            return  # a failed connection reports 1006 as well: it is filed once, as a connection error
        task = asyncio.ensure_future(self._judge_close(socket.url, key, state))
        self.monitor._tasks.add(task)
        task.add_done_callback(lambda t: (self.monitor._tasks.discard(t), t.exception() if not t.cancelled() else None))

    async def _judge_close(self, url: str, key: str, state: dict[str, Any]) -> None:
        info = None
        for wait in (0, *CLOSE_WAIT):
            await asyncio.sleep(wait)
            if self.page.is_closed():
                break
            try:
                info = await self.page.evaluate(TAKE, url)
            except Exception:  # the page navigated away: that closes its sockets, and is not a finding
                break
            if info:
                break
        if not info:
            self.ctx.log(f"websocket: {key} closed; the close code was not reported by the page: not judged")
            return
        code = int(info.get("code") or 0)
        if code not in ABNORMAL:
            self.ctx.log(f"websocket: {key} closed with code {code}: normal")
            return
        severity = CLOSE_SEVERITY.get(code, CLOSE_DEFAULT_SEVERITY)
        self.ctx.log(f"websocket: {key} closed with code {code} ({ABNORMAL[code]}): filed at {severity}")
        self._finding(
            severity, f"WebSocket closes abnormally: {key[:100]}",
            f"The socket {key} was closed with code {code} ({ABNORMAL[code]}) after {state['frames']} frame(s) "
            f"received; {'the connection was closed cleanly' if info.get('clean') else 'no clean close handshake'}. "
            "A realtime feature that depends on it stops updating. Look at the server's log at that moment, "
            "and make sure the page reconnects.",
            key, "close", {"close_code": code, "clean": bool(info.get("clean")), "frames": state["frames"]},
        )
