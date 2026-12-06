"""Service process management — start, stop, status via subprocess + PID file."""

import logging
import os
import sys
import time
from pathlib import Path

from ragtools.config import Settings

logger = logging.getLogger("ragtools.service")


def get_pid_file_path(settings: Settings) -> Path:
    """Get the PID file path based on data directory."""
    return Path(settings.data_dir) / "service.pid"


def get_supervisor_pid_file_path(settings: Settings) -> Path:
    """PID file for the supervisor process (when supervised mode is used)."""
    return Path(settings.data_dir) / "supervisor.pid"


def _read_supervisor_pid(settings: Settings) -> int | None:
    """Same contract as _read_pid() but for the supervisor PID file."""
    path = get_supervisor_pid_file_path(settings)
    if not path.exists():
        return None
    try:
        pid = int(path.read_text().strip())
    except (ValueError, OSError):
        return None
    if _process_alive(pid):
        return pid
    path.unlink(missing_ok=True)
    logger.info("Removed stale supervisor PID file (dead PID %d).", pid)
    return None


def _read_pid_raw(settings: Settings) -> int | None:
    """Read the PID value from the file without checking liveness."""
    pid_path = get_pid_file_path(settings)
    if not pid_path.exists():
        return None
    try:
        return int(pid_path.read_text().strip())
    except (ValueError, OSError):
        return None


def _process_alive(pid: int) -> bool:
    """Check if a process with the given PID is still running.

    Delegates to the platform adapter, which additionally verifies the exit
    code on Windows: `OpenProcess` alone succeeds for an ALREADY-EXITED process
    while any handle to it remains open, so the previous check reported a dead
    service as alive and `_read_pid` therefore kept a stale PID file.
    """
    from ragtools.platform import adapter

    return adapter().pid_alive(pid)


def _read_pid(settings: Settings) -> int | None:
    """Read the PID and verify the process is alive.

    Returns the PID only if the process is actually running. If the file
    exists but points at a dead PID (hard-crash with no cleanup by the
    crashed process), the file is removed and None is returned.
    """
    pid = _read_pid_raw(settings)
    if pid is None:
        return None
    if _process_alive(pid):
        return pid
    # Stale PID — self-heal the file so downstream code (automation,
    # admin panel, other callers) sees an accurate "not running" state.
    get_pid_file_path(settings).unlink(missing_ok=True)
    logger.info("Removed stale PID file (dead PID %d).", pid)
    return None


def _clean_stale_pid(settings: Settings) -> None:
    """Back-compat wrapper. _read_pid now self-cleans."""
    _read_pid(settings)


def _build_service_run_cmd(settings: Settings) -> list[str]:
    """Command line that starts the real service in the foreground."""
    if getattr(sys, "frozen", False):
        return [
            sys.executable, "service", "run",
            "--host", settings.service_host,
            "--port", str(settings.service_port),
        ]
    return [
        sys.executable, "-m", "ragtools.service.run",
        "--host", settings.service_host,
        "--port", str(settings.service_port),
    ]


def _build_service_supervise_cmd(settings: Settings) -> list[str]:
    """Command line that starts the supervisor (which spawns the real service)."""
    if getattr(sys, "frozen", False):
        return [
            sys.executable, "service", "supervise",
            "--host", settings.service_host,
            "--port", str(settings.service_port),
        ]
    return [
        sys.executable, "-m", "ragtools.cli", "service", "supervise",
        "--host", settings.service_host,
        "--port", str(settings.service_port),
    ]


def start_service(settings: Settings, supervise: bool = True) -> int:
    """Launch service as a detached background process. Returns the PID
    of the detached process (supervisor when ``supervise=True``, else the
    real service process).

    Raises RuntimeError if service is already running.

    Args:
        settings: Current Settings.
        supervise: When True (default), the detached process is the
            supervisor, which spawns and respawns the real service on
            crash. When False, the real service is launched directly,
            which matches the pre-v2.4.3 behavior.
    """
    # Clean up any stale state
    _clean_stale_pid(settings)
    pid = _read_pid(settings)
    if pid and _process_alive(pid):
        raise RuntimeError(f"Service already running (PID {pid})")

    if supervise:
        sup_pid = _read_supervisor_pid(settings)
        if sup_pid:
            raise RuntimeError(f"Supervisor already running (PID {sup_pid})")

    import subprocess

    cmd = (
        _build_service_supervise_cmd(settings)
        if supervise
        else _build_service_run_cmd(settings)
    )

    # The detached process's raw stdout/stderr. NOT service.log: that file has
    # exactly one writer, the service's own handler, or Windows cannot rotate
    # it (#20). See ragtools.service.logfiles.
    from ragtools.service.logfiles import open_child_output

    # Detached, console-less child. The flags differ per platform and belong
    # to the adapter; this call site only says "outlive me, show no window".
    from ragtools.platform import current_platform

    kwargs = {}
    if current_platform() == "windows":
        CREATE_NO_WINDOW = 0x08000000
        DETACHED_PROCESS = 0x00000008
        kwargs["creationflags"] = CREATE_NO_WINDOW | DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True

    with open_child_output(settings.data_dir) as lf:
        proc = subprocess.Popen(
            cmd,
            stdout=lf,
            stderr=lf,
            **kwargs,
        )

    # When supervised, the supervisor writes its own supervisor.pid.
    # When not supervised, write service.pid here for parity with legacy behavior.
    if not supervise:
        pid_path = get_pid_file_path(settings)
        pid_path.parent.mkdir(parents=True, exist_ok=True)
        pid_path.write_text(str(proc.pid))

    return proc.pid


_GRACEFUL_SHUTDOWN_WAIT_SECONDS = 6


def stop_service(settings: Settings) -> bool:
    """Stop the running service. Returns True if stopped successfully.

    Flow:
      1. Try graceful HTTP shutdown. When the service is supervised, a
         child-exit with code 0 tells the supervisor to exit cleanly too.
      2. If the process hasn't exited within ``_GRACEFUL_SHUTDOWN_WAIT_SECONDS``
         after the 200 response, fall through to force-kill. This cap exists
         because external callers (tray apps, watchdogs, CI scripts) commonly
         wrap this in a ``subprocess.run(timeout=N)`` and we don't want a
         slow Qdrant close to starve them into timing out before force-kill
         ever gets a chance to fire.
      3. When supervised, kill the supervisor FIRST so it doesn't respawn
         the child we're about to kill.
    """
    import httpx

    url = f"http://{settings.service_host}:{settings.service_port}"

    # Try graceful shutdown via API. `/api/shutdown` requires ``confirm`` to be
    # the running process's own instance id, published by ``/identity`` — so a
    # deliberate stop reads it first and a blind or replayed POST cannot produce
    # it. Failing to read it is not fatal: the force-kill path below is what
    # stops a service too broken to answer.
    confirm = ""
    try:
        ident = httpx.get(f"{url}/identity", timeout=5.0)
        if ident.status_code == 200:
            confirm = str(ident.json().get("instance_id") or "")
    except Exception:  # noqa: BLE001
        pass

    try:
        r = httpx.post(f"{url}/api/shutdown", params={"confirm": confirm},
                       timeout=5.0)
        if r.status_code == 200:
            # Poll once per 500 ms — faster feedback than 1s and still cheap.
            deadline = time.monotonic() + _GRACEFUL_SHUTDOWN_WAIT_SECONDS
            while time.monotonic() < deadline:
                pid = _read_pid(settings)
                sup_pid = _read_supervisor_pid(settings)
                if pid is None and sup_pid is None:
                    get_pid_file_path(settings).unlink(missing_ok=True)
                    get_supervisor_pid_file_path(settings).unlink(missing_ok=True)
                    return True
                time.sleep(0.5)
            logger.warning(
                "Graceful shutdown accepted but process did not exit within %ds; escalating to force-kill.",
                _GRACEFUL_SHUTDOWN_WAIT_SECONDS,
            )
    except Exception:
        pass

    # Force kill — order matters: supervisor first to prevent respawn.
    return _force_kill(settings)


def _terminate_pid(pid: int) -> None:
    """Force-terminate a single PID.

    Only reached from `_force_kill`, so `force=True` on every platform. The
    previous code hard-killed on Windows but sent SIGTERM on POSIX, meaning the
    "force" path could not kill the hung process it exists to kill.
    """
    from ragtools.platform import adapter

    adapter().terminate(pid, force=True)


def _force_kill(settings: Settings) -> bool:
    """Force kill the service (and supervisor if present).

    Order is important: kill supervisor first so it cannot respawn the
    real service while we're in the middle of killing it.
    """
    sup_pid = _read_supervisor_pid(settings)
    svc_pid = _read_pid(settings)

    if sup_pid is None and svc_pid is None:
        return False

    try:
        # 1. Kill supervisor to disarm respawn.
        if sup_pid is not None:
            _terminate_pid(sup_pid)
            for _ in range(5):
                if not _process_alive(sup_pid):
                    break
                time.sleep(1)

        # 2. Kill the real service.
        if svc_pid is not None and _process_alive(svc_pid):
            _terminate_pid(svc_pid)
            for _ in range(5):
                if not _process_alive(svc_pid):
                    break
                time.sleep(1)

        # Clean up both PID files regardless of liveness outcomes.
        get_pid_file_path(settings).unlink(missing_ok=True)
        get_supervisor_pid_file_path(settings).unlink(missing_ok=True)
        return True
    except Exception as e:
        logger.error("Force kill failed: %s", e)
        return False


def _is_ragtools_health(body) -> bool:
    """True only if a /health 200 body carries the ragtools identity markers.

    A genuine ragtools /health 200 always has ``status == "ready"`` plus the
    ``collection`` + ``version`` fields (Decision 16 — these are pinned). A
    foreign server answering on the same port won't, so we must not report it
    as our service (L5).
    """
    return (
        isinstance(body, dict)
        and body.get("status") == "ready"
        and "collection" in body
        and "version" in body
    )


def _port_listener_pid(port: int):
    """Best-effort PID of whatever process is LISTENing on ``port`` (or None).

    Used only to enrich a 'port occupied by a foreign process' message; never
    load-bearing — any failure (psutil missing, permission denied) returns None.
    """
    try:
        import psutil  # type: ignore[import-untyped]

        for c in psutil.net_connections(kind="inet"):
            laddr = getattr(c, "laddr", None)
            if (
                laddr
                and getattr(laddr, "port", None) == port
                and c.status == psutil.CONN_LISTEN
            ):
                return c.pid
    except Exception:
        return None
    return None


def service_status(settings: Settings) -> dict:
    """Check if service is running and get status info.

    Distinguishes a healthy ragtools service from a *foreign* process occupying
    the same port (L5): a 200 on ``/health`` is only trusted as ``ready`` when
    the body carries the ragtools identity markers. When supervised, the returned
    dict includes ``supervisor_pid``.

    ``status`` values: ``ready`` / ``starting`` (``running=True``);
    ``port_occupied_foreign`` or a bare ``{"running": False}`` down
    (``running=False``). The CLI exit-code mapping (0/1/2) is unchanged — a
    foreign occupation maps to 1 (our service is not running) with a clear
    message.
    """
    import httpx

    url = f"http://{settings.service_host}:{settings.service_port}"

    http_responded = False
    # Try health endpoint (authoritative "ready" signal — but only when the body
    # proves it is actually ragtools).
    try:
        r = httpx.get(f"{url}/health", timeout=2.0)
        http_responded = True
        if r.status_code == 200:
            try:
                body = r.json()
            except Exception:
                body = None
            if _is_ragtools_health(body):
                return {
                    "running": True,
                    "status": "ready",
                    "pid": _read_pid(settings),
                    "supervisor_pid": _read_supervisor_pid(settings),
                    "port": settings.service_port,
                    "host": settings.service_host,
                    **body,
                }
            # 200 but not a ragtools body — a foreign server. Fall through.
    except Exception:
        # No HTTP response at all (connection refused / timeout).
        pass

    # Health did not confirm a ready ragtools service. A live ragtools PID means
    # our service is still coming up (the common 503-during-startup case).
    pid = _read_pid(settings)
    sup_pid = _read_supervisor_pid(settings)
    if (pid and _process_alive(pid)) or (sup_pid and _process_alive(sup_pid)):
        return {
            "running": True,
            "status": "starting",
            "pid": pid,
            "supervisor_pid": sup_pid,
            "port": settings.service_port,
        }

    # No live ragtools PID. If *something* answered on the port, it is a foreign
    # process (or an unidentifiable responder) — report it distinctly so the CLI
    # never calls it 'healthy'. running=False keeps the down exit code (1).
    if http_responded:
        return {
            "running": False,
            "status": "port_occupied_foreign",
            "port": settings.service_port,
            "host": settings.service_host,
            "foreign_pid": _port_listener_pid(settings.service_port),
            "detail": (
                f"Port {settings.service_port} is held by a process that is not "
                f"a ragtools service (no ragtools /health identity, no live PID)."
            ),
        }

    # Not running at all; any stale files have already been cleaned by
    # _read_pid / _read_supervisor_pid.
    return {"running": False}
