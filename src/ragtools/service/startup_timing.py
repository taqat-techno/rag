"""Where a cold start spends its time, by phase (#26).

Measurement only. On Windows the service has been seen taking minutes from
process start to ``Service ready``, with about 2.5 minutes of it before the
lifespan even begins — and nothing recorded which part. Each phase calls
:func:`mark`; :func:`report` returns the table and :func:`log` writes it as one
line once the service is ready.

Times are seconds since the PROCESS started (the OS's creation time, so the
interpreter's and the frozen bootloader's own start-up is counted), not since
this module was imported.
"""

from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger("ragtools.service")

_lock = threading.Lock()
_marks: list[tuple[str, float]] = []


def _process_started_at() -> float:
    """Wall-clock time the OS created this process, or "now" if unknown."""
    try:
        import psutil

        return psutil.Process().create_time()
    except Exception:  # noqa: BLE001 — a timing aid must never stop a boot
        return time.time()


def _now() -> float:
    """Wall-clock now. Its own function so a test can replace it alone."""
    return time.time()


_T0 = _process_started_at()


def mark(phase: str) -> float:
    """Record that ``phase`` has just finished. Returns seconds since start."""
    elapsed = max(0.0, _now() - _T0)
    with _lock:
        _marks.append((phase, elapsed))
    return elapsed


def report() -> list[dict]:
    """``[{phase, at_s, took_s}, ...]`` in the order phases finished.

    ``took_s`` is the time since the previous mark (since process start for the
    first), so the column sums to the last ``at_s``.
    """
    with _lock:
        marks = list(_marks)
    rows, previous = [], 0.0
    for phase, at in marks:
        rows.append({"phase": phase, "at_s": round(at, 2),
                     "took_s": round(max(0.0, at - previous), 2)})
        previous = at
    return rows


def log() -> None:
    """One line: ``Startup timing: imports=41.20s engine=3.10s ... total=52.80s``."""
    rows = report()
    if not rows:
        return
    parts = " ".join(f"{r['phase']}={r['took_s']:.2f}s" for r in rows)
    logger.info("Startup timing: %s total=%.2fs", parts, rows[-1]["at_s"])


def reset() -> None:
    """Forget every mark. For tests."""
    with _lock:
        _marks.clear()
