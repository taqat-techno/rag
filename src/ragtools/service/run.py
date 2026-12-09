"""Service entry point — starts uvicorn with the FastAPI app.

Usage:
  python -m ragtools.service.run [--host HOST] [--port PORT] [--from-scheduler]
  rag service run  (CLI wrapper)
"""

import argparse
import logging
import os
import sys
from pathlib import Path

from ragtools.config import Settings


def setup_logging(settings: Settings) -> None:
    """Configure service logging: one rotating file, written by this process only.

    See :mod:`ragtools.service.logfiles` for why ``service.log`` must have a
    single writer (#20).
    """
    import sys

    from ragtools.service.logfiles import (
        SERVICE_LOG_BACKUPS,
        SERVICE_LOG_MAX_BYTES,
        SafeRotatingFileHandler,
        service_log_path,
    )

    log_file = service_log_path(settings.data_dir)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-8s %(name)s %(message)s")

    handler = SafeRotatingFileHandler(
        log_file, maxBytes=SERVICE_LOG_MAX_BYTES, backupCount=SERVICE_LOG_BACKUPS,
        encoding="utf-8",
    )
    handler.setFormatter(fmt)

    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))

    # Every tray health poll is an httpx request to the engine; at INFO that
    # was ~86,000 lines a day and the volume behind the 304 MB log.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # Echo to stderr only in a terminal. When supervised, stderr IS a file
    # (service.stdout.log), and echoing there would write every record twice.
    stream = getattr(sys, "stderr", None)
    if stream is not None and getattr(stream, "isatty", lambda: False)():
        stderr_handler = logging.StreamHandler()
        stderr_handler.setFormatter(fmt)
        root.addHandler(stderr_handler)


def _ensure_autostart(settings: Settings, logger: logging.Logger) -> None:
    """Self-register the login task on a packaged install, unless opted out."""
    # Idempotent — skips if already installed. Only the packaged/installed app
    # registers: dev/source mode must never overwrite the installed launcher
    # with a venv path.
    try:
        from ragtools.config import is_packaged
        # Self-register autostart on first packaged boot, on every platform.
        if is_packaged():
            from ragtools.service.startup import install_task, is_task_installed

            if settings.startup_enabled is False:
                # An explicit opt-out (`rag service uninstall`, or the
                # installer's autostart box left unticked). Re-registering a
                # missing task on every start is what made autostart
                # impossible to turn off (#56). Unset (None) still
                # self-registers on first boot.
                logger.info("Startup auto-registration skipped: autostart is turned off ([startup] enabled = false)")
            elif not is_task_installed():
                if install_task(settings, delay_seconds=settings.startup_delay):
                    logger.info("Auto-registered login startup task (delay=%ds)", settings.startup_delay)
                    from ragtools.service.activity import log_activity
                    log_activity("success", "startup", "Auto-registered login startup task")
                else:
                    logger.warning("Auto-registration of the login startup task failed; see the error above")
        else:
            logger.info("Startup auto-registration skipped: running from source (dev mode)")
    except Exception as e:
        logger.warning("Failed to auto-register startup task (non-fatal): %s", e)


def _post_startup(settings: Settings, from_scheduler: bool) -> None:
    """Run post-startup tasks: auto-register startup/watchdog, toast, sync, browser.

    The file watcher is NOT started here. As of M3 it is owned by the service
    lifecycle (the FastAPI lifespan calls ``autostart_watcher()``), replacing the
    old delayed HTTP self-POST that could miss the readiness window and leave the
    watcher silently inactive.
    """
    logger = logging.getLogger("ragtools.service")

    _ensure_autostart(settings, logger)

    # The watchdog task is gone: restart-on-failure is a native capability of
    # Task Scheduler, systemd and launchd, so a bespoke polling task was one
    # more thing to install, flash a console, and leave behind on upgrade.

    # Fire a "service is running" desktop toast — once per OS boot, so
    # routine restarts inside the same session don't spam the user.
    # Dedup via psutil.boot_time() + a persistent boot_marker.json in data
    # dir. Any failure is strictly non-fatal.
    try:
        from ragtools.service.notify import notify_service_started
        notify_service_started(settings)
    except Exception as e:
        logger.warning("Failed to send service-started toast (non-fatal): %s", e)

    # Startup sync: check all projects for offline changes (non-blocking)
    import threading
    def _startup_sync():
        try:
            from ragtools.service.app import get_owner, get_settings
            from ragtools.service.activity import log_activity

            s = get_settings()

            # A pending layout migration takes priority over an incremental
            # sync, and completes it before anything else runs.
            #
            # Resumed rather than restarted: `run_pending` asks the plan what is
            # left, so a reboot four hours into an eight-hour rebuild continues
            # from where it stopped. Until it finishes, /health reports
            # `migrating` and searches refuse rather than answering from a
            # half-built index.
            from ragtools.upgrade import relayout

            plan = relayout.active_plan(s)
            if plan is not None:
                log_activity("warning", "indexer",
                             "Layout migration in progress — rebuilding every "
                             "project and framework under the new collection layout")
                logger.warning("Relayout plan %s is active; rebuilding", plan)
                report = relayout.run_pending(get_owner(), s, plan_id=plan)
                if report.complete:
                    log_activity("success", "indexer", report.describe())
                    logger.info("%s", report.describe())
                else:
                    log_activity("error", "indexer",
                                 f"{report.describe()} — retry with `rag upgrade --resume`")
                    for kind, unit_id, error in report.failures:
                        logger.error("relayout failed for %s %s: %s",
                                     kind, unit_id, error)
                return

            # Guard: do not run sync if no projects loaded (may be config load failure)
            if not s.projects:
                log_activity("warning", "indexer", "Startup sync skipped: no projects configured (check config path)")
                logger.warning("Startup sync skipped — no projects in config. Config may not have loaded correctly.")
                return

            owner = get_owner()

            # Anything the watcher captured while an index was being replaced
            # and that was never replayed — a rebuild interrupted by a crash, a
            # restart, or the window being closed. It runs BEFORE the ordinary
            # sync so the replay is not the thing that gets told `busy`, and it
            # is scoped per project, so it costs nothing when there is nothing
            # outstanding (the common case).
            try:
                replay = owner.replay_pending_changes()
                for outcome in replay.get("replayed", []):
                    if outcome.get("ok"):
                        log_activity(
                            "success", "indexer",
                            f"Replayed changes to '{outcome['project']}' captured "
                            f"while its index was being replaced: "
                            f"{outcome['indexed']} indexed, {outcome['deleted']} deleted")
                    else:
                        log_activity(
                            "error", "indexer",
                            f"Changes to '{outcome['project']}' captured during a "
                            f"previous rebuild still could not be replayed: "
                            f"{outcome.get('error')}")
            except Exception as e:
                logger.error("Replay of pending changes failed (non-fatal): %s", e)
                log_activity("error", "indexer",
                             f"Replay of changes captured during a previous "
                             f"rebuild failed: {e}")

            log_activity("info", "indexer", "Startup sync: checking for offline changes...")
            stats = owner.run_incremental_index()
            indexed = stats.get("indexed", 0)
            deleted = stats.get("deleted", 0)
            skipped = stats.get("skipped", 0)
            if indexed > 0 or deleted > 0:
                log_activity("success", "indexer",
                    f"Startup sync: {indexed} indexed, {deleted} deleted, {skipped} unchanged")
            else:
                log_activity("info", "indexer",
                    f"Startup sync: all {skipped} files up to date")
        except Exception as e:
            logger.warning("Startup sync failed (non-fatal): %s", e)
    threading.Timer(5.0, _startup_sync).start()

    # Open browser if configured and launched from scheduler
    if from_scheduler and settings.startup_open_browser:
        try:
            import webbrowser
            url = f"http://{settings.service_host}:{settings.service_port}"
            webbrowser.open(url)
            logger.info("Opened browser to %s", url)
        except Exception as e:
            logger.warning("Failed to open browser: %s", e)


def main():
    """Entry point for the service process."""
    parser = argparse.ArgumentParser(description="RAGTools Service")
    parser.add_argument("--host", default=None, help="Bind host")
    parser.add_argument("--port", type=int, default=None, help="Bind port")
    parser.add_argument("--from-scheduler", action="store_true",
                        help="Indicates launch from Task Scheduler (enables browser-open if configured)")
    args = parser.parse_args()

    # Per-phase cold-start timing (#26). "interpreter" is everything before
    # this line: the frozen bootloader, Python start-up and this module's
    # own imports.
    from ragtools.service import startup_timing
    startup_timing.mark("interpreter")

    # Set model cache path for frozen (PyInstaller) executables
    import sys as _sys
    if getattr(_sys, "frozen", False):
        bundle_dir = os.path.dirname(_sys.executable)
        model_cache = os.path.join(bundle_dir, "model_cache")
        if os.path.exists(model_cache):
            os.environ.setdefault("SENTENCE_TRANSFORMERS_HOME", model_cache)

    # Before Settings() is read: see ragtools.bootstrap for why the seam is
    # here rather than after the owner exists.
    from ragtools.bootstrap import ensure_config_current_once
    ensure_config_current_once()

    settings = Settings()
    host = args.host or settings.service_host
    port = args.port or settings.service_port

    setup_logging(settings)

    # Write PID file
    pid_path = Path(settings.data_dir) / "service.pid"
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()))

    logger = logging.getLogger("ragtools.service")
    from ragtools.config import is_packaged
    mode = "installed" if is_packaged() else "dev (source)"
    logger.info("Starting uvicorn on %s:%d (PID %d) [mode=%s]", host, port, os.getpid(), mode)
    logger.info("Data directory: %s", Path(settings.data_dir).resolve())
    startup_timing.mark("config")

    try:
        import uvicorn
        import threading
        from ragtools.service.app import create_app

        app = create_app()
        # The heavy imports (FastAPI, the Qdrant client, the model stack)
        # happen in the three lines above.
        startup_timing.mark("imports")

        # Record the ACTUAL launched bind so GET /identity reports the real
        # port (§27.1) — the route's fallback only knows the configured value,
        # so a CLI --port override would otherwise be misreported. A `0`
        # (ephemeral) bind needs the uvicorn.Server-object pattern to read the
        # assigned socket port; recorded here for the fixed-port case.
        if port:
            from ragtools.service.routes import set_bound_address
            set_bound_address(host, port)

        from ragtools.service.app import get_shutdown_event
        from ragtools.service.listener import (
            ListenerLost,
            ListenerWatchdog,
            loop_setting,
        )

        # The Server object (what uvicorn.run builds internally) so the
        # listener watchdog can ask it to exit. loop_setting(): on Windows the
        # default Proactor loop closes the listening socket for good on one
        # failed accept — see ragtools.service.listener.
        server = uvicorn.Server(uvicorn.Config(
            app, host=host, port=port, log_level="warning", loop=loop_setting(),
        ))
        listener_lost = threading.Event()
        _exited = threading.Event()

        def _on_listener_lost() -> None:
            logger.error(
                "Nothing is listening on %s:%d any more, although this process "
                "is running. Exiting with a failure so the supervisor restarts "
                "the service.", host, port,
            )
            listener_lost.set()
            server.should_exit = True

            def _force() -> None:
                # A shutdown that cannot finish (a request that never ends)
                # must not leave the deaf process in place.
                if not _exited.wait(60):
                    logger.error("Graceful exit did not finish in 60 s; exiting now")
                    _record_fatal_crash(
                        settings,
                        ListenerLost(f"no listener on {host}:{port}"),
                        host, port,
                    )
                    os._exit(75)

            threading.Thread(target=_force, daemon=True).start()

        # Schedule post-startup tasks after uvicorn is ready
        # (run in a thread that waits for health endpoint)
        def _delayed_post_startup():
            import httpx
            for _ in range(30):  # Wait up to 30s for service to be ready
                # Stop polling once the server has exited: a service that
                # failed or was stopped has no post-startup work left.
                if _exited.wait(1):
                    return
                try:
                    r = httpx.get(f"http://{host}:{port}/health", timeout=2.0)
                    if r.status_code == 200:
                        _post_startup(settings, args.from_scheduler)
                        return
                except Exception:
                    pass
            logger.warning("Post-startup tasks skipped — service did not become ready in time")

        threading.Thread(target=_delayed_post_startup, daemon=True,
                         name="post-startup").start()

        if port:
            # Counts nothing until the port first answers, however long the
            # model takes to load.
            ListenerWatchdog(
                host, port,
                on_lost=_on_listener_lost,
                stopping=lambda: server.should_exit or get_shutdown_event().is_set(),
            ).start()

        try:
            server.run()
        except KeyboardInterrupt:
            pass
        finally:
            _exited.set()
        if listener_lost.is_set():
            # Non-zero, so the supervisor respawns instead of treating this as
            # a requested stop. Recorded as a crash by the handler below.
            raise ListenerLost(f"no listener on {host}:{port}")
        if not server.started:
            # What uvicorn.run does when startup failed (STARTUP_FAILURE).
            sys.exit(3)
    except BaseException as exc:
        # Capture ANYTHING that would kill the process — exceptions, system exits,
        # keyboard interrupts — so the log and crash marker survive a hard death.
        # Rationale: field reports showed the service vanishing with no trace in
        # service.log. The empty log made post-mortem analysis impossible.
        _record_fatal_crash(settings, exc, host, port)
        raise
    finally:
        # Cleanup PID file on exit
        pid_path.unlink(missing_ok=True)
        logger.info("Service process exiting")


#: Which subsystem a failure belongs to, keyed by the module that raised it.
#: A crash banner that says "encoder" sends someone to the model; one that says
#: `SystemExit: 3` sends them to the storage engine, which is where the last
#: three hours of the v3.3.0 investigation went.
_SUBSYSTEM_BY_MODULE = (
    ("ragtools.embedding", "encoder"),
    ("sentence_transformers", "encoder"),
    ("huggingface_hub", "encoder"),
    ("transformers", "encoder"),
    ("ragtools.upgrade", "migration"),
    ("ragtools.service.engine", "storage"),
    ("ragtools.storage", "storage"),
    ("qdrant_client", "storage"),
    ("ragtools.config", "config"),
)


def _causal_chain(exc: BaseException, limit: int = 8) -> list:
    """Every exception behind ``exc``, outermost first.

    ``SystemExit`` is the reason this exists. Uvicorn catches a lifespan failure
    and calls ``sys.exit(3)``, so the exception the operator gets has no
    ``__cause__`` and no ``__context__`` pointing at what actually broke. The
    chain is walked anyway — it is free, and it is correct for every OTHER fatal
    path — while :func:`_startup_cause` supplies the link uvicorn destroys.
    """
    import traceback

    chain: list = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and len(chain) < limit and id(current) not in seen:
        seen.add(id(current))
        frame = ""
        module = ""
        tb = getattr(current, "__traceback__", None)
        if tb is not None:
            try:
                last = traceback.extract_tb(tb)[-1]
                frame = f"{Path(last.filename).name}:{last.lineno}"
                module = last.filename
            except (IndexError, ValueError, OSError):
                pass
        chain.append({
            "type": type(current).__name__,
            "message": str(current)[:500],
            "frame": frame,
            "module": module,
        })
        current = current.__cause__ or current.__context__
    return chain


def _classify(chain: list) -> str:
    """Name the subsystem from the deepest frame that matches a known module."""
    for entry in reversed(chain):
        haystack = f"{entry.get('module', '')}|{entry.get('type', '')}"
        for needle, subsystem in _SUBSYSTEM_BY_MODULE:
            if needle.replace(".", "\\") in haystack or needle in haystack:
                return subsystem
    return "unknown"


def _startup_cause():
    """The exception the lifespan recorded, which uvicorn then flattened."""
    try:
        from ragtools.service.app import startup_failure

        return startup_failure()
    except Exception:  # noqa: BLE001 — the recorder must never be the crash
        return None


def _runtime_context() -> dict:
    """Engine and migration state at the moment of the crash.

    A fatal exit with the engine `restart_exhausted` and one with a healthy
    engine have nothing in common except that the process stopped. Recording
    which it was is the difference between a diagnosis and a guess.
    """
    # PREFER THE SNAPSHOT TAKEN AT THE MOMENT OF FAILURE. The lifespan's
    # `finally` clears `_engine` and `_settings`, and it has already run by the
    # time uvicorn re-raises — so asking now would report "no engine, no
    # migration" about a machine that had both.
    try:
        from ragtools.service.app import startup_context

        captured = startup_context()
        if captured:
            return captured
    except Exception:  # noqa: BLE001
        pass

    context: dict = {}
    try:
        from ragtools.service.app import engine_status

        context["engine"] = engine_status()
    except Exception:  # noqa: BLE001
        context["engine"] = None
    try:
        from ragtools.service.app import get_settings
        from ragtools.upgrade import relayout

        settings = get_settings()
        plan = relayout.active_plan(settings)
        if plan is not None:
            report = relayout.progress(settings, plan)
            context["migration"] = (
                {"plan": plan, "done": report.done, "total": report.total,
                 "blocked": report.blocked, "failed": report.failed}
                if report is not None else {"plan": plan})
        else:
            context["migration"] = None
    except Exception:  # noqa: BLE001
        context["migration"] = None
    return context


def _record_fatal_crash(settings: Settings, exc: BaseException, host: str, port: int) -> None:
    """Persist a structured record of a fatal service exit.

    Writes:
      - full traceback + memory snapshot to service.log at CRITICAL level
      - a small last_crash.json file next to the log for the admin panel to
        surface a "previous session crashed" banner on next startup

    **The record names the cause, not only the exit.** v3.3.0 wrote
    ``{"exception_type": "SystemExit", "message": "3"}`` for a crash whose real
    cause was a DNS failure loading the embedding model, and the only way to find
    that out was to read the four log lines above it by hand.
    """
    import json
    import traceback
    from datetime import datetime, timezone

    logger = logging.getLogger("ragtools.service")
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))

    # The lifespan captured the real exception before uvicorn turned it into an
    # exit code. Prefer it, and keep the outer one so the record still shows how
    # the process actually ended.
    cause = _startup_cause()
    chain = _causal_chain(exc)
    if cause is not None and cause is not exc:
        chain = chain + _causal_chain(cause)
        tb += ("\n--- startup failure that produced this exit ---\n"
               + "".join(traceback.format_exception(
                   type(cause), cause, cause.__traceback__)))
    root = chain[-1] if chain else {"type": type(exc).__name__, "message": str(exc)}

    # Memory snapshot helps correlate crashes with OOM / large indexing batches.
    mem_info: dict = {}
    try:
        import resource  # type: ignore[import-not-found]
        ru = resource.getrusage(resource.RUSAGE_SELF)
        mem_info["max_rss_bytes"] = ru.ru_maxrss
    except Exception:
        pass
    try:
        import psutil  # type: ignore[import-untyped]
        vm = psutil.virtual_memory()
        mem_info.update({
            "system_mem_total": vm.total,
            "system_mem_available": vm.available,
            "system_mem_percent_used": vm.percent,
        })
        proc_mem = psutil.Process().memory_info()
        mem_info["process_rss_bytes"] = proc_mem.rss
    except Exception:
        pass

    logger.critical(
        "Service crashed: %s\nHost: %s  Port: %d\nMemory: %s\n%s",
        exc, host, port, mem_info or "unavailable", tb,
    )

    try:
        log_dir = Path(settings.data_dir) / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        marker = log_dir / "last_crash.json"
        from ragtools import __version__ as _version

        context = _runtime_context()
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "version": _version,
            "process_role": "service",
            "host": host,
            "port": port,
            "pid": os.getpid(),
            # PRESERVED KEYS. The admin panel's crash banner reads these, and
            # `last_crash.json` is a contract with a shipped UI — additions are
            # safe, renames are not.
            "exception_type": type(exc).__name__,
            "message": str(exc),
            "traceback": tb,
            "memory": mem_info,
            # New: the part that makes the record diagnosable on its own.
            "outer": {"type": type(exc).__name__, "message": str(exc)[:500]},
            "cause_chain": chain,
            "root_cause": {"type": root.get("type"), "message": root.get("message")},
            "subsystem": _classify(chain),
            "engine": context.get("engine"),
            "migration": context.get("migration"),
            "logs": {"service": "service.log", "engine": "qdrant.log"},
        }
        marker.write_text(json.dumps(payload, indent=2, default=str))
    except Exception as write_err:
        # Last-resort: never let the crash recorder cause a second crash
        logger.error("Failed to write last_crash.json: %s", write_err)

    try:
        from ragtools.service.notify import notify_service_crashed
        notify_service_crashed(settings, str(exc))
    except Exception as notify_err:
        logger.error("Failed to send crash toast: %s", notify_err)


if __name__ == "__main__":
    main()
