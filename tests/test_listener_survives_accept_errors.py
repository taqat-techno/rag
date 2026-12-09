"""A failed accept must not leave the service deaf (3.6.0-rc.4 field incident).

On Windows the default Proactor loop closes the listening socket on ANY OSError
from accept. One client giving up during a slow moment of a rebuild produced
``[WinError 64]`` and the service never answered again, while its process ran
on. See ``ragtools.service.listener``.
"""

from __future__ import annotations

import asyncio
import socket
import sys
import threading
import time

from ragtools.service import listener
from ragtools.service.listener import (
    OK,
    REFUSED,
    UNKNOWN,
    ListenerWatchdog,
    loop_setting,
    probe,
)

_WINERROR_64 = OSError(22, "The specified network name is no longer available", None, 64)


def _loop_class_for(setting: str):
    """What uvicorn would build from a ``loop=`` setting on this platform."""
    import uvicorn

    factory = uvicorn.Config(app=lambda *a: None, loop=setting).get_loop_factory()
    return factory


async def _serve_then_inject_accept_error(loop_cls_name: str) -> bool:
    """Serve, make ONE accept fail with WinError 64, then try to connect again.

    Returns True when the second client is answered.
    """
    loop = asyncio.get_running_loop()

    async def handle(reader, writer):
        writer.write(b"ok")
        await writer.drain()
        writer.close()

    if loop_cls_name == "proactor":
        # The proactor accepts through IOCP: fail the next overlapped accept.
        proactor = loop._proactor
        real_accept = proactor.accept
        state = {"failed": False}

        def accept(sock):
            if not state["failed"]:
                state["failed"] = True
                fut = loop.create_future()
                fut.set_exception(_WINERROR_64)
                return fut
            return real_accept(sock)

        proactor.accept = accept
    else:
        # The selector accepts with sock.accept(): fail the next one.
        real_accept = socket.socket.accept
        state = {"failed": False}

        def accept(self):
            if not state["failed"]:
                state["failed"] = True
                raise _WINERROR_64
            return real_accept(self)

        socket.socket.accept = accept

    try:
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        # First client: its accept is the one that fails.
        try:
            r, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 2)
            w.close()
        except (OSError, asyncio.TimeoutError):
            pass
        await asyncio.sleep(0.3)
        try:
            r, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 2)
            data = await asyncio.wait_for(r.read(2), 2)
            w.close()
            return data == b"ok"
        except (OSError, asyncio.TimeoutError):
            return False
        finally:
            server.close()
    finally:
        if loop_cls_name != "proactor":
            socket.socket.accept = real_accept


def _run_on(loop_cls, name: str) -> bool:
    loop = loop_cls()
    loop.set_exception_handler(lambda l, ctx: None)  # the error is the point
    try:
        return loop.run_until_complete(_serve_then_inject_accept_error(name))
    finally:
        loop.close()


def test_the_service_loop_keeps_listening_after_a_failed_accept():
    if sys.platform == "win32":
        assert _loop_class_for(loop_setting()) is asyncio.SelectorEventLoop
    # Runs everywhere: the selector loop is what Windows now uses, and what
    # uvicorn's "auto" falls back to elsewhere.
    assert _run_on(asyncio.SelectorEventLoop, "selector") is True


def test_the_default_windows_loop_stops_listening_after_a_failed_accept():
    """Negative control: proves the injection reproduces the field incident.

    If this starts failing on a future Python, the Proactor loop has been fixed
    and the selector choice can be revisited — it is not evidence of a bug here.
    Off Windows there is no Proactor loop; the check is that it is not chosen.
    """
    if sys.platform != "win32":
        assert loop_setting() == "auto"
        assert not hasattr(asyncio, "ProactorEventLoop")
        return
    loop_cls = _loop_class_for("asyncio")
    assert loop_cls is asyncio.ProactorEventLoop
    assert _run_on(loop_cls, "proactor") is False


def test_loop_setting_only_changes_windows():
    assert loop_setting("win32") == listener.WINDOWS_LOOP
    assert loop_setting("linux") == "auto"
    assert loop_setting("darwin") == "auto"


# --- the watchdog ----------------------------------------------------------


def _watchdog(results, stopping=lambda: False, misses=2):
    calls = []
    lost = threading.Event()
    seq = iter(results)

    def fake_probe(host, port):
        try:
            r = next(seq)
        except StopIteration:
            r = OK
        calls.append(r)
        return r

    wd = ListenerWatchdog("127.0.0.1", 1, on_lost=lost.set, stopping=stopping,
                          interval=0.01, misses=misses, probe_fn=fake_probe)
    return wd, lost, calls


def _run(wd, seconds=1.0):
    wd.start()
    wd.join(seconds)
    wd.stop()
    wd.join(1)


def test_watchdog_reports_a_lost_listener_after_consecutive_refusals():
    wd, lost, _ = _watchdog([OK, REFUSED, REFUSED])
    _run(wd)
    assert lost.is_set()


def test_watchdog_counts_nothing_before_the_port_first_answers():
    """Startup: the lifespan loads the model before uvicorn binds the port."""
    wd, lost, _ = _watchdog([REFUSED] * 10 + [OK] * 50)
    _run(wd, 0.5)
    assert not lost.is_set()


def test_watchdog_arms_however_late_the_first_answer_comes():
    wd, lost, _ = _watchdog([REFUSED] * 10 + [OK, REFUSED, REFUSED])
    _run(wd)
    assert lost.is_set()


def test_watchdog_does_not_act_on_a_single_refusal():
    wd, lost, calls = _watchdog([REFUSED, OK, REFUSED, OK] + [OK] * 20)
    _run(wd, 0.5)
    assert not lost.is_set()
    assert calls.count(REFUSED) == 2


def test_watchdog_never_counts_a_timeout_as_a_lost_listener():
    """A busy service times out; only a refusal proves there is no listener."""
    wd, lost, _ = _watchdog([UNKNOWN] * 50)
    _run(wd, 0.5)
    assert not lost.is_set()


def test_watchdog_stands_down_during_a_shutdown():
    wd, lost, _ = _watchdog([REFUSED] * 50, stopping=lambda: True)
    _run(wd, 0.5)
    assert not lost.is_set()


def test_probe_tells_refused_from_listening():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        assert probe("127.0.0.1", port) == OK
    finally:
        srv.close()
    # Nothing on it now. Windows retries a refused loopback connect for ~2 s
    # before reporting it, so the probe's timeout must stay well above that
    # (the 2 s client timeouts in the field read as 'unknown', not 'refused').
    assert probe("127.0.0.1", port) == REFUSED


def test_probe_answers_ok_while_the_server_is_not_accepting():
    """A listener whose owner is stuck (no accept() calls) is still a listener.

    The kernel completes the handshake into the backlog — this is why a slow,
    busy service is never mistaken for a deaf one.
    """
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]
    try:
        t0 = time.time()
        assert probe("127.0.0.1", port) == OK
        assert time.time() - t0 < 2
    finally:
        srv.close()


# --- the wiring in ragtools.service.run -------------------------------------


def test_a_service_that_loses_its_listener_exits_with_a_failure(tmp_path, monkeypatch):
    """End to end through run.main(): listener gone -> non-zero exit, recorded.

    Exiting with a failure is what makes the supervisor respawn. Exit 0 would
    read as a requested stop and the supervisor would exit with it.
    """
    import types

    import uvicorn
    from fastapi import FastAPI

    from ragtools.service import run

    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "ready"}

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    settings = types.SimpleNamespace(
        data_dir=str(tmp_path), service_host="127.0.0.1", service_port=port,
        log_dir=str(tmp_path / "logs"),
    )
    monkeypatch.setattr(run, "Settings", lambda: settings)
    monkeypatch.setattr(run, "setup_logging", lambda s: None, raising=False)
    monkeypatch.setattr(run, "_post_startup", lambda *a: None)
    monkeypatch.setattr("ragtools.bootstrap.ensure_config_current_once", lambda: None)
    monkeypatch.setattr("ragtools.service.app.create_app", lambda: app)
    monkeypatch.setattr(sys, "argv", ["rag-service", "--port", str(port)])
    # A fresh process starts with the shutdown flag clear; an earlier test in
    # this process may have set it, which would (correctly) stand the watchdog
    # down.
    monkeypatch.setattr("ragtools.service.app._shutdown_event", threading.Event())

    class FastWatchdog(listener.ListenerWatchdog):
        def __init__(self, *a, **kw):
            kw["interval"] = 0.2
            super().__init__(*a, **kw)

    monkeypatch.setattr(listener, "ListenerWatchdog", FastWatchdog)

    servers = []
    real_server = uvicorn.Server

    def capture(config):
        srv = real_server(config)
        servers.append(srv)
        return srv

    monkeypatch.setattr(uvicorn, "Server", capture)

    outcome = {}

    def target():
        try:
            run.main()
            outcome["exit"] = "returned"
        except BaseException as exc:  # noqa: BLE001 — the exit IS the result
            outcome["exit"] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()

    deadline = time.time() + 20
    while time.time() < deadline and probe("127.0.0.1", port, timeout=1) != OK:
        time.sleep(0.2)
    assert probe("127.0.0.1", port) == OK, "service never started listening"
    time.sleep(0.5)  # let the watchdog see the port answer once

    # Take the listener away while the process keeps running — the incident.
    srv = servers[0]
    loop = srv.servers[0].get_loop()
    if sys.platform == "win32":
        assert isinstance(loop, asyncio.SelectorEventLoop)
    for s in srv.servers:
        loop.call_soon_threadsafe(s.close)

    t.join(30)
    assert not t.is_alive(), "the deaf service kept running"
    # Nothing the service started may outlive it: a leftover health poller
    # once leaked into a later test's patched httpx.get.
    for th in threading.enumerate():
        if th.name in ("post-startup", "listener-watchdog"):
            th.join(5)
            assert not th.is_alive(), f"{th.name} outlived the service"
    exc = outcome["exit"]
    assert isinstance(exc, listener.ListenerLost), exc
    assert (tmp_path / "logs" / "last_crash.json").exists() or any(
        p.name == "last_crash.json" for p in tmp_path.rglob("last_crash.json"))
