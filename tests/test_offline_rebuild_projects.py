"""Offline `rag rebuild` rebuilds the CONFIGURED projects (#51).

Through 3.5.3, `rag rebuild` with the service stopped (embedded backend) deleted
the store and the state DB, then re-indexed through the legacy v1 pipeline,
which treats every immediate subdirectory of `content_root` as a project. The
configured `[[projects]]` were ignored: the real index was destroyed and
replaced by whatever folders sat under the current directory.
"""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from ragtools.config import ProjectConfig, Settings
from ragtools.indexing.state import IndexState


@pytest.fixture
def layout(tmp_path):
    # The configured projects live OUTSIDE content_root.
    real = tmp_path / "work"
    real.mkdir()
    for name, text in (("alpha", "Alpha keeps the quokka notes."),
                       ("beta", "Beta keeps the wombat notes.")):
        (real / name).mkdir()
        (real / name / "notes.md").write_text(f"# {name}\n\n{text}\n", encoding="utf-8")

    # content_root holds unrelated folders the v1 convention would adopt.
    root = tmp_path / "root"
    root.mkdir()
    (root / "stray").mkdir()
    (root / "stray" / "junk.md").write_text("# Stray\n\nNot a project.\n", encoding="utf-8")

    settings = Settings(
        content_root=str(root), state_db=str(tmp_path / "data" / "index_state.db"),
        qdrant_path=str(tmp_path / "data" / "qdrant"), data_dir=str(tmp_path / "data"),
        storage_backend="embedded", collection_strategy="shared",
        projects=[ProjectConfig(id="alpha", path=str(real / "alpha")),
                  ProjectConfig(id="beta", path=str(real / "beta"))])
    return settings


def _project_ids(settings) -> set[str]:
    state = IndexState(settings.state_db)
    try:
        return {r[0] for r in state.conn.execute("SELECT DISTINCT project_id FROM file_state")}
    finally:
        state.close()


def test_offline_rebuild_indexes_the_configured_projects(layout, monkeypatch):
    import ragtools.cli as cli

    monkeypatch.setattr(cli, "_get_settings", lambda: layout)
    monkeypatch.setattr(cli, "_probe_service", lambda *a, **k: False)

    result = CliRunner().invoke(cli.app, ["rebuild"], input="y\n")

    assert result.exit_code == 0, result.output
    assert _project_ids(layout) == {"alpha", "beta"}, result.output
