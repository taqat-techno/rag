"""service.log must rotate on Windows, and a failed rotation must not amplify (#20).

Through 3.5.2 three handles wrote ``service.log``: the service's own
``RotatingFileHandler``, plus the supervisor and the service child, both of
which were handed the same file as stdout/stderr. On Windows a file cannot be
renamed while another handle holds it, so every rollover failed with
``WinError 32``; ``logging`` then printed a ~33-line traceback to stderr — which
was the same file — on every following record. One install reached a 304 MB
``service.log.1`` holding 131,524 such blocks. ``httpx`` logging every tray
health poll at INFO supplied the volume, and the managed engine logged every
request.

Pinned here:

* the service's own handler is the ONLY writer of ``service.log``; child and
  supervisor output goes to ``service.stdout.log``;
* records are not also echoed to stderr when stderr is not a terminal;
* a rollover that cannot rename keeps writing and backs off — no traceback;
* ``httpx``/``httpcore`` request lines are not logged at INFO;
* the engine drops its per-request access log but keeps its startup lines.
"""

from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ragtools.service import logfiles


@pytest.fixture
def root_logging():
    """Restore the root logger after a test that configures it."""
    root = logging.getLogger()
    saved = (root.handlers[:], root.level,
             logging.getLogger("httpx").level, logging.getLogger("httpcore").level)
    yield root
    for h in root.handlers[:]:
        if h not in saved[0]:
            root.removeHandler(h)
            h.close()
    root.setLevel(saved[1])
    logging.getLogger("httpx").setLevel(saved[2])
    logging.getLogger("httpcore").setLevel(saved[3])


def _settings(tmp_path):
    return SimpleNamespace(data_dir=str(tmp_path), log_level="INFO")


# --- one writer ----------------------------------------------------------------


def test_child_output_is_not_service_log(tmp_path):
    out = logfiles.child_output_path(tmp_path)
    assert out.name == "service.stdout.log"
    assert out != tmp_path / "logs" / "service.log"


def test_start_service_hands_the_child_its_own_output_file(tmp_path, monkeypatch):
    from ragtools.service import process

    seen = {}

    class FakePopen:
        pid = 4242

        def __init__(self, cmd, stdout=None, stderr=None, **kw):
            seen["stdout"] = getattr(stdout, "name", None)
            seen["stderr"] = getattr(stderr, "name", None)

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(process, "_clean_stale_pid", lambda s: None)
    monkeypatch.setattr(process, "_read_pid", lambda s: None)
    monkeypatch.setattr(process, "_read_supervisor_pid", lambda s: None)
    settings = SimpleNamespace(data_dir=str(tmp_path), service_host="127.0.0.1",
                               service_port=1)

    process.start_service(settings, supervise=True)

    assert Path(seen["stdout"]).name == "service.stdout.log"
    assert Path(seen["stderr"]).name == "service.stdout.log"


def test_supervisor_streams_the_child_into_the_output_file_not_service_log(tmp_path):
    """A real child process, a real supervisor loop: where do its bytes land?"""
    from ragtools.service.supervisor import run_supervisor

    marker = "hello-from-the-supervised-child"
    code = run_supervisor(
        host="127.0.0.1", port=1, data_dir=tmp_path,
        child_command=[sys.executable, "-c", f"print({marker!r})"],
        max_failures=1, window_seconds=60.0,
    )

    assert code == 0
    out = (tmp_path / "logs" / "service.stdout.log").read_text(encoding="utf-8", errors="replace")
    assert marker in out
    service_log = tmp_path / "logs" / "service.log"
    assert not service_log.exists() or marker not in service_log.read_text(errors="replace")


# --- what the service process logs ---------------------------------------------


def test_records_are_not_echoed_to_a_redirected_stderr(tmp_path, monkeypatch, root_logging):
    from ragtools.service.run import setup_logging

    monkeypatch.setattr(sys, "stderr", io.StringIO())  # not a terminal
    before = set(root_logging.handlers)
    setup_logging(_settings(tmp_path))
    added = [h for h in root_logging.handlers if h not in before]

    assert any(isinstance(h, logging.FileHandler) for h in added)
    assert not any(type(h) is logging.StreamHandler for h in added), \
        "with stderr redirected to a file, a stream handler is a second writer"


def test_httpx_request_lines_are_not_logged_at_info(tmp_path, root_logging):
    from ragtools.service.run import setup_logging

    setup_logging(_settings(tmp_path))
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert not logging.getLogger("httpcore").isEnabledFor(logging.INFO)
    assert logging.getLogger("httpx").isEnabledFor(logging.WARNING)


# --- rollover under a held handle ----------------------------------------------


@pytest.mark.skipif(os.name != "nt", reason="the rename-while-open failure is Windows behaviour")
def test_blocked_rollover_keeps_logging_without_a_traceback(tmp_path, monkeypatch):
    log = tmp_path / "service.log"
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)  # where logging prints its own errors

    handler = logfiles.SafeRotatingFileHandler(log, maxBytes=200, backupCount=2)
    handler.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.blocked.rollover")
    lg.propagate = False
    lg.addHandler(handler)
    lg.setLevel(logging.INFO)
    try:
        holder = open(log, "a")  # another process's handle, as the supervisor's was
        try:
            for i in range(40):
                lg.info("record %03d %s", i, "x" * 40)
        finally:
            holder.close()

        assert "Logging error" not in err.getvalue()
        assert "WinError 32" not in err.getvalue()
        text = log.read_text()
        assert "record 039" in text, "records after the failed rename were lost"

        # Once nothing else holds the file and the back-off has passed,
        # rotation works again.
        handler._rollover_blocked_until = 0.0
        for i in range(40, 60):
            lg.info("record %03d %s", i, "x" * 40)
        assert (tmp_path / "service.log.1").exists()
    finally:
        lg.removeHandler(handler)
        handler.close()


@pytest.mark.skipif(os.name != "nt", reason="the rename-while-open failure is Windows behaviour")
def test_the_stock_handler_is_what_amplified(tmp_path, monkeypatch):
    """Negative control on the platform itself: the stdlib handler does fail here."""
    from logging.handlers import RotatingFileHandler

    log = tmp_path / "service.log"
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    handler = RotatingFileHandler(log, maxBytes=200, backupCount=2)
    lg = logging.getLogger("test.stock.rollover")
    lg.propagate = False
    lg.addHandler(handler)
    try:
        holder = open(log, "a")
        try:
            for i in range(20):
                lg.warning("record %03d %s", i, "x" * 40)
        finally:
            holder.close()
    finally:
        lg.removeHandler(handler)
        handler.close()
    assert err.getvalue().count("Logging error") > 1


def test_output_file_is_rotated_at_start_when_large(tmp_path):
    out = logfiles.child_output_path(tmp_path)
    out.parent.mkdir(parents=True)
    out.write_bytes(b"x" * 64)
    logfiles.rotate_child_output(tmp_path, max_bytes=32)
    assert not out.exists() or out.stat().st_size == 0
    assert out.with_name(out.name + ".1").exists()


def test_output_file_rotation_never_raises(tmp_path, monkeypatch):
    out = logfiles.child_output_path(tmp_path)
    out.parent.mkdir(parents=True)
    out.write_bytes(b"x" * 64)

    def boom(*a, **k):
        raise PermissionError("held by another process")

    monkeypatch.setattr(Path, "replace", boom)
    logfiles.rotate_child_output(tmp_path, max_bytes=32)  # must not raise


# --- the engine ------------------------------------------------------------------


def test_engine_config_drops_the_per_request_access_log():
    from ragtools.storage_managed import generate_qdrant_config

    cfg = generate_qdrant_config(storage_path="s", http_port=1, grpc_port=2,
                                 snapshots_path="p", api_key=None)
    level = cfg["log_level"]
    assert level.split(",")[0].strip().upper() == "INFO", "startup lines must stay"
    assert "actix_web::middleware::logger=warn" in level.replace(" ", "")


def test_log_sources_expose_the_output_file():
    from ragtools.service.logs import available_sources, _LOG_FILES

    assert "service-output" in available_sources()
    assert _LOG_FILES["service-output"] == "service.stdout.log"
    assert _LOG_FILES["supervisor"] == "service.stdout.log"
