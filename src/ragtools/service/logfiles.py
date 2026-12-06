"""Log files the service writes, and the rule that keeps them rotatable (#20).

**One writer per file.** On Windows a file cannot be renamed while another
handle holds it open, so a ``RotatingFileHandler`` can rotate only a file
nobody else is writing. Through 3.5.2 ``service.log`` had three writers — the
service's own handler, plus the supervisor and the service child, which were
both handed it as stdout/stderr — so every rollover failed with ``WinError 32``
and ``logging`` printed a traceback per record into the same file. One install
reached 304 MB with 131,524 of them.

Now:

* ``service.log`` — written only by the service's :class:`SafeRotatingFileHandler`;
* ``service.stdout.log`` — the raw stdout/stderr of the supervisor and the
  service child: interpreter tracebacks from before logging is configured,
  native-library prints, the supervisor's own messages. Low volume, rotated
  when a process is about to be started (:func:`rotate_child_output`).
"""

from __future__ import annotations

import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

logger = logging.getLogger(__name__)

SERVICE_LOG_NAME = "service.log"
SERVICE_LOG_MAX_BYTES = 10 * 1024 * 1024
SERVICE_LOG_BACKUPS = 3

CHILD_OUTPUT_NAME = "service.stdout.log"
CHILD_OUTPUT_MAX_BYTES = 10 * 1024 * 1024
CHILD_OUTPUT_BACKUPS = 2

#: After a rename fails, wait this long before trying again rather than
#: retrying (and failing) on every record.
ROLLOVER_RETRY_SECONDS = 60.0


def service_log_path(data_dir) -> Path:
    return Path(data_dir) / "logs" / SERVICE_LOG_NAME


def child_output_path(data_dir) -> Path:
    return Path(data_dir) / "logs" / CHILD_OUTPUT_NAME


class SafeRotatingFileHandler(RotatingFileHandler):
    """A rotating handler whose failed rename is a non-event.

    If the rename fails (Windows: another handle holds the file; a log viewer
    can be enough), keep appending to the current file and do not try again
    for :data:`ROLLOVER_RETRY_SECONDS`. The stock handler reports the failure
    through ``handleError`` — a full traceback on stderr — and retries on the
    very next record, which is how one stuck rename became a gigabyte.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._rollover_blocked_until = 0.0

    def shouldRollover(self, record) -> bool:  # noqa: N802 — stdlib name
        if time.monotonic() < self._rollover_blocked_until:
            return False
        return bool(super().shouldRollover(record))

    def doRollover(self) -> None:  # noqa: N802 — stdlib name
        try:
            super().doRollover()
        except OSError as exc:
            self._rollover_blocked_until = time.monotonic() + ROLLOVER_RETRY_SECONDS
            # The stdlib closed the stream before attempting the rename.
            if self.stream is None:
                self.stream = self._open()
            # Said once per back-off window, in this file, not as a traceback.
            self.stream.write(
                f"[log rotation deferred {ROLLOVER_RETRY_SECONDS:.0f}s: {exc}]\n")
            self.stream.flush()


def rotate_child_output(data_dir, *, max_bytes: int = CHILD_OUTPUT_MAX_BYTES,
                        backups: int = CHILD_OUTPUT_BACKUPS) -> None:
    """Roll ``service.stdout.log`` aside if it is large. Never raises.

    Called just before a process that will write it is started, which is the
    only moment nothing is likely to hold it.
    """
    path = child_output_path(data_dir)
    try:
        if not path.is_file() or path.stat().st_size < max_bytes:
            return
        for n in range(backups - 1, 0, -1):
            older = path.with_name(f"{path.name}.{n}")
            if older.is_file():
                older.replace(path.with_name(f"{path.name}.{n + 1}"))
        path.replace(path.with_name(f"{path.name}.1"))
    except OSError as exc:
        logger.warning("could not rotate %s: %s (appending instead)", path, exc)


def open_child_output(data_dir, *, rotate: bool = True):
    """An append handle on ``service.stdout.log`` for a child's stdout/stderr."""
    path = child_output_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if rotate:
        rotate_child_output(data_dir)
    return open(path, "a", encoding="utf-8")
