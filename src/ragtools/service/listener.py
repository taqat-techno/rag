"""Keep the service's listening socket alive, and notice if it is lost anyway.

**Why this exists.** On 2026-12-09 the 3.6.0-rc.4 service stopped answering on
127.0.0.1:21420 for good, 14 minutes into a rebuild, while its process kept
running (1.4 GB, rebuild still writing). The log held one line of cause::

    ERROR asyncio Accept failed on a socket ... OSError: [WinError 64]

A client gave up on a connection while the server was slow; Windows reported
that as error 64 when the pending accept completed; and CPython's Proactor event
loop — uvicorn's default on Windows — handles ANY ``OSError`` from accept by
closing the listening socket (``asyncio/proactor_events.py``, the
``'Accept failed on a socket'`` branch, then ``sock.close()``). Nothing reopens
it. The supervisor watches only for the process to exit, so a live process with
no listener stayed that way until someone restarted it by hand.

Two layers, because the second must not depend on the first being complete:

1. **The loop.** On Windows the service runs on ``asyncio.SelectorEventLoop``.
   Its accept path treats an aborted connection as "nothing to accept" and any
   other ``OSError`` as an error to log — the reader stays registered and the
   socket keeps listening. The service starts no asyncio subprocesses, which is
   the one thing the selector loop cannot do on Windows.
2. **The watchdog.** Once the service has answered once, a thread connects to
   its own port every ``interval`` seconds. A REFUSED connection means no
   listener: the kernel completes a TCP handshake into the backlog even while
   the event loop is busy, so a slow service is not mistaken for a deaf one. A
   timeout is treated as unknown, never as a miss. After ``misses`` refusals in
   a row the service is asked to exit with a failure code, so the supervisor
   restarts it instead of leaving it deaf.
"""

from __future__ import annotations

import logging
import socket
import threading
from typing import Callable, Optional

logger = logging.getLogger("ragtools.service")

#: uvicorn ``loop=`` value on Windows: an import string uvicorn resolves to the
#: loop class and uses as the loop factory.
WINDOWS_LOOP = "asyncio:SelectorEventLoop"

OK = "ok"
REFUSED = "refused"
UNKNOWN = "unknown"


class ListenerLost(RuntimeError):
    """The process is alive but nothing is listening on its port any more."""


def loop_setting(platform: Optional[str] = None) -> str:
    """The uvicorn ``loop=`` value for this platform.

    Only Windows changes. Elsewhere uvicorn's own choice ("auto") already uses a
    selector-based loop (or uvloop), which does not close the listener on an
    accept error.
    """
    from ragtools.platform import current_platform

    return WINDOWS_LOOP if current_platform(platform) == "windows" else "auto"


def probe(host: str, port: int, timeout: float = 5.0) -> str:
    """Connect to ``host:port`` once. ``ok`` | ``refused`` | ``unknown``."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return OK
    except ConnectionRefusedError:
        return REFUSED
    except OSError:
        # Timeouts, resets, a network stack in trouble: none of these prove the
        # listener is gone, and restarting on a guess would kill a busy service.
        return UNKNOWN


class ListenerWatchdog(threading.Thread):
    """Call ``on_lost`` once, after ``misses`` refused probes in a row.

    It counts nothing until the port has answered once: before uvicorn binds
    (the lifespan loads the model first, ~25 s) the port is refused by design.
    Arming on the first answer, rather than on a deadline, means a slow start
    can neither trip it nor leave it unarmed.
    """

    def __init__(
        self,
        host: str,
        port: int,
        on_lost: Callable[[], None],
        stopping: Callable[[], bool],
        interval: float = 15.0,
        misses: int = 2,
        probe_fn: Callable[[str, int], str] = probe,
    ) -> None:
        super().__init__(name="listener-watchdog", daemon=True)
        self._host = host
        self._port = port
        self._on_lost = on_lost
        self._stopping = stopping
        self._interval = interval
        self._misses = misses
        self._probe = probe_fn
        self._halt = threading.Event()

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        refused = 0
        armed = False
        while not self._halt.wait(self._interval):
            # A shutdown closes the listener before teardown finishes; that is
            # not a lost listener.
            if self._stopping():
                return
            result = self._probe(self._host, self._port)
            if not armed:
                armed = result == OK
                continue
            if result == REFUSED:
                refused += 1
                logger.warning(
                    "Listener check: %s:%d refused a connection (%d/%d)",
                    self._host, self._port, refused, self._misses,
                )
            elif result == OK:
                refused = 0
            # UNKNOWN leaves the count where it was: neither proof nor disproof.
            if refused >= self._misses:
                if self._stopping():
                    return
                self._on_lost()
                return
