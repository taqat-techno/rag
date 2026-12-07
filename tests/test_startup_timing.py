"""Per-phase cold-start timing (#26). Measurement only."""

from __future__ import annotations

import logging
from pathlib import Path

from ragtools.service import startup_timing as st


def test_phases_are_reported_in_order_and_sum_to_the_total(monkeypatch):
    st.reset()
    clock = iter([10.0, 12.5, 20.0])
    monkeypatch.setattr(st, "_T0", 0.0)
    monkeypatch.setattr(st, "_now", lambda: next(clock))

    st.mark("interpreter")
    st.mark("imports")
    st.mark("engine")

    rows = st.report()
    assert [r["phase"] for r in rows] == ["interpreter", "imports", "engine"]
    assert [r["took_s"] for r in rows] == [10.0, 2.5, 7.5]
    assert sum(r["took_s"] for r in rows) == rows[-1]["at_s"] == 20.0
    st.reset()


def test_the_table_is_logged_as_one_line(monkeypatch, caplog):
    st.reset()
    clock = iter([1.0, 4.0])
    monkeypatch.setattr(st, "_T0", 0.0)
    monkeypatch.setattr(st, "_now", lambda: next(clock))
    st.mark("interpreter")
    st.mark("imports")

    with caplog.at_level(logging.INFO, logger="ragtools.service"):
        st.log()

    assert "Startup timing: interpreter=1.00s imports=3.00s total=4.00s" in caplog.text
    st.reset()


def test_nothing_is_logged_when_nothing_was_marked(caplog):
    st.reset()
    with caplog.at_level(logging.INFO, logger="ragtools.service"):
        st.log()
    assert "Startup timing" not in caplog.text


def test_the_service_marks_every_phase_on_its_way_to_ready():
    """The entry point and the lifespan name the phases the table reports."""
    import ragtools.service.app as app
    import ragtools.service.run as run

    marked = []
    for module in (run, app):
        src = Path(module.__file__).read_text(encoding="utf-8")
        marked += [line.split('"')[1] for line in src.splitlines()
                   if "startup_timing.mark(" in line]
    assert marked == ["interpreter", "config", "imports", "server_start", "engine",
                      "model_and_store", "runtime_and_watcher", "maintenance"]
    assert "startup_timing.log()" in Path(app.__file__).read_text(encoding="utf-8")
