"""One LeanQA server per data folder.

Two servers on one database undo each other's work: each marks the other's live runs as stopped, and both write
results for the same run. ``leanqa up`` therefore takes ``server.lock`` in the data folder and keeps it while it
runs; a second ``leanqa up`` on the same folder says who holds it and exits. Starts and stops are written to
``server.log`` there, so a server that went away can be explained afterwards.
"""

from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path
from typing import Any

try:  # POSIX: the lock dies with the process, whatever way it ends
    import fcntl
except ImportError:  # pragma: no cover - Windows: fall back to the pid written in the file
    fcntl = None  # type: ignore[assignment]

LOCK_NAME = "server.lock"
LOG_NAME = "server.log"
MAX_LOG_BYTES = 256_000


class ServerRunning(RuntimeError):
    """Another LeanQA server already serves this data folder."""

    def __init__(self, holder: dict[str, Any], home: Path):
        self.holder = holder
        self.home = home
        port = holder.get("port")
        where = f" on port {port}" if port else ""
        since = holder.get("started")
        when = f", started {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(since))}" if since else ""
        super().__init__(
            f"LeanQA is already running for the data folder {home} (pid {holder.get('pid', '?')}{where}{when}). "
            "Use that server, stop it first, or set LEANQA_HOME to another folder.")


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # it exists, it is just someone else's
        return True
    except OSError:
        return False
    return True


def read_holder(home: Path) -> dict[str, Any]:
    try:
        return json.loads((home / LOCK_NAME).read_text() or "{}")
    except (OSError, ValueError):
        return {}


STOPPING_WAIT_S = 15.0  # how long a new server waits for one that is shutting down
SHUTDOWN_LIMIT_S = 30.0  # a stopping server that has not ended by then is ended
_HELD: list[ServerLock] = []  # the lock this process holds (leanqa up), for the shutdown watchdog


class ServerLock:
    """Held for the life of the process (``acquire`` once, ``release`` at exit)."""

    def __init__(self, home: Path):
        self.home = Path(home)
        self.path = self.home / LOCK_NAME
        self._fd: int | None = None

    def acquire(self, *, port: int, host: str, wait_s: float = STOPPING_WAIT_S) -> None:
        """Take the lock. A holder that no longer listens on its port is stopping (a restart right after Ctrl+C or
        a kill): wait up to ``wait_s`` for it to finish instead of refusing. A holder still serving is refused."""
        self.home.mkdir(parents=True, exist_ok=True)
        previous = read_holder(self.home)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        deadline = time.monotonic() + wait_s
        while True:
            holder = read_holder(self.home)
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    held = True
            else:
                held = bool(holder.get("pid") and holder.get("pid") != os.getpid() and pid_alive(int(holder["pid"])))
                if not held:
                    break
            if not (held and _stopping(holder)) or time.monotonic() >= deadline:
                os.close(fd)
                raise ServerRunning(holder, self.home)
            time.sleep(0.2)
        previous = read_holder(self.home)  # as the holder left it: a server that waited for it sees it "stopped"
        self._fd = fd
        _HELD.append(self)
        if previous.get("pid") and not previous.get("stopped") and previous.get("pid") != os.getpid():
            log(self.home, f"the previous server (pid {previous['pid']}, port {previous.get('port')}) ended without "
                           "stopping: it was killed or crashed")
        self._write({"pid": os.getpid(), "port": port, "host": host, "started": time.time(),
                     "hostname": socket.gethostname()})
        log(self.home, f"started: pid {os.getpid()}, {host}:{port}")

    def _write(self, data: dict[str, Any]) -> None:
        if self._fd is None:
            return
        raw = json.dumps(data).encode()
        os.ftruncate(self._fd, 0)
        os.lseek(self._fd, 0, os.SEEK_SET)
        os.write(self._fd, raw)

    def release(self, reason: str = "stopped") -> None:
        if self._fd is None:
            return
        if self in _HELD:
            _HELD.remove(self)
        holder = read_holder(self.home)
        self._write({**holder, "stopped": time.time()})
        log(self.home, f"{reason}: pid {os.getpid()}")
        try:
            if fcntl is not None:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)
            self._fd = None


def release_held(reason: str = "stopped") -> None:
    """Release this process's server lock at the end of the server's shutdown. uvicorn re-raises the stop signal
    once it has shut down, which ends the process before ``leanqa up`` could release the lock itself."""
    for lock in list(_HELD):
        lock.release(reason)


def shutdown_watchdog(home: Path, limit_s: float = SHUTDOWN_LIMIT_S) -> None:
    """Called when the server starts to stop: if the process has not ended ``limit_s`` later (a shutdown step that
    never returns), release the lock and end it. Only in a process that holds the server lock (leanqa up), never in
    an embedding program or a test."""
    if not _HELD:
        return
    import threading

    def end() -> None:
        if not _HELD:
            return  # it stopped cleanly (the lock was released): nothing to end
        log(home, f"stop did not finish in {limit_s:g}s: pid {os.getpid()} ended by the watchdog")
        for lock in list(_HELD):
            try:
                lock.release("ended by the watchdog")
            except OSError:
                pass
        os._exit(0)

    timer = threading.Timer(limit_s, end)
    timer.daemon = True
    timer.start()


def _stopping(holder: dict[str, Any]) -> bool:
    """The holder process is alive but no longer serves its port: it is shutting down."""
    try:
        port = int(holder.get("port") or 0)
    except (TypeError, ValueError):
        return False
    if not port:
        return False
    host = str(holder.get("host") or "127.0.0.1")
    host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return False  # still answering: a running server
    except OSError:
        return True


def port_free(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def log(home: Path, line: str) -> None:
    path = Path(home) / LOG_NAME
    try:
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.replace(path.with_suffix(".log.1"))
        with path.open("a") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except OSError:
        pass
