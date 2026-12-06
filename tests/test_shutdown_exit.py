"""POST /api/shutdown must stop the service gracefully on Windows (found 2026-12-06).

`os.kill(os.getpid(), SIGINT)` on Windows is TerminateProcess with exit code 2:
an unconditional kill that skips lifespan teardown. Every "graceful" stop
orphaned the managed engine. Measured from source, isolated: before the fix
exit 2 with the engine left running; after, exit 0 and "Managed Qdrant
shutdown: stopped engine".
"""

from __future__ import annotations

import signal

import pytest

from ragtools.service import routes


def test_windows_raises_the_signal_in_process_instead_of_terminating(monkeypatch):
    calls = []
    monkeypatch.setattr("ragtools.platform.current_platform", lambda: "windows")
    monkeypatch.setattr(routes.signal, "raise_signal", lambda s: calls.append(("raise", s)))
    monkeypatch.setattr(routes.os, "kill", lambda pid, s: calls.append(("kill", s)))

    routes._request_exit()

    assert calls == [("raise", signal.SIGINT)]


def test_windows_falls_back_to_terminating_if_raising_fails(monkeypatch):
    calls = []

    def boom(s):
        raise OSError("no handler")

    monkeypatch.setattr("ragtools.platform.current_platform", lambda: "windows")
    monkeypatch.setattr(routes.signal, "raise_signal", boom)
    monkeypatch.setattr(routes.os, "kill", lambda pid, s: calls.append(("kill", s)))

    routes._request_exit()

    assert calls == [("kill", signal.SIGINT)], "the service must never be left running"


def test_posix_keeps_os_kill(monkeypatch):
    calls = []
    monkeypatch.setattr("ragtools.platform.current_platform", lambda: "linux")
    monkeypatch.setattr(routes.signal, "raise_signal", lambda s: calls.append(("raise", s)))
    monkeypatch.setattr(routes.os, "kill", lambda pid, s: calls.append(("kill", s)))

    routes._request_exit()

    assert calls == [("kill", signal.SIGINT)]


def test_the_shutdown_route_is_still_the_route():
    paths = {(r.path, tuple(sorted(r.methods))) for r in routes.router.routes if hasattr(r, "methods")}
    assert ("/api/shutdown", ("POST",)) in paths
    endpoint = next(r.endpoint for r in routes.router.routes
                    if getattr(r, "path", None) == "/api/shutdown")
    assert endpoint is routes.shutdown
