"""CLI commands that crashed or said something untrue (#52, #53, #55, #56).

Every test here fails on 3.5.3:

* #52 `rag ignore list` / `rag ignore test` raised TypeError from
  `_get_settings(path)`; and the folder-only form never saw a project's own
  ignore patterns, so it called a file the indexer skips "not ignored".
* #53 `rag project remove` promised "Indexed data will be kept" while the
  service's DELETE route deletes it.
* #55 `rag service install` discarded `install_task`'s False and printed
  "installed", plus a task name and command that are not what is registered.
* #56 a packaged service re-registered a removed autostart task on every start,
  so autostart could not be turned off.
"""

from __future__ import annotations

import logging
import subprocess

import pytest
from typer.testing import CliRunner

from ragtools.config import ProjectConfig, Settings
from ragtools.platform.base import KIND_SERVICE, Registration


def _flat(text: str) -> str:
    """Rich wraps long lines at the terminal width; compare word sequences."""
    return " ".join(text.split())


@pytest.fixture
def cli(monkeypatch, tmp_path):
    import ragtools.cli as cli_mod

    project_dir = tmp_path / "proj"
    (project_dir / "drafts").mkdir(parents=True)
    (project_dir / "drafts" / "a.md").write_text("# draft\n", encoding="utf-8")
    (project_dir / "notes.md").write_text("# notes\n", encoding="utf-8")

    settings = Settings(
        state_db=str(tmp_path / "data" / "index_state.db"),
        qdrant_path=str(tmp_path / "data" / "qdrant"),
        data_dir=str(tmp_path / "data"),
        projects=[ProjectConfig(id="p", path=str(project_dir), ignore_patterns=["drafts/"])],
    )
    monkeypatch.setattr(cli_mod, "_get_settings", lambda: settings)
    # Config writes (the autostart choice) go to a scratch file, never the
    # user's real config.
    config_path = tmp_path / "config.toml"
    monkeypatch.setattr("ragtools.config.get_config_write_path", lambda: config_path)
    monkeypatch.setattr(cli_mod, "_test_config_path", config_path, raising=False)
    monkeypatch.setattr(cli_mod, "_test_project_dir", project_dir, raising=False)
    return cli_mod


def _read_toml(path):
    import tomllib
    with open(path, "rb") as f:
        return tomllib.load(f)


# --- #52 rag ignore -----------------------------------------------------------


def test_ignore_list_runs(cli):
    result = CliRunner().invoke(cli.app, ["ignore", "list", str(cli._test_project_dir)])
    assert result.exit_code == 0, result.output
    assert "Built-in defaults" in result.output


def test_ignore_list_with_project_shows_the_project_patterns(cli):
    result = CliRunner().invoke(cli.app, ["ignore", "list", "--project", "p"])
    assert result.exit_code == 0, result.output
    assert "drafts/" in result.output


def test_ignore_test_with_project_applies_project_patterns(cli):
    result = CliRunner().invoke(cli.app, ["ignore", "test", "drafts/a.md", "--project", "p"])
    assert result.exit_code == 0, result.output
    assert "IGNORED" in result.output and "NOT IGNORED" not in result.output
    assert "drafts/" in result.output


def test_ignore_test_without_project_says_it_used_global_rules_only(cli):
    result = CliRunner().invoke(
        cli.app, ["ignore", "test", "drafts/a.md", "--root", str(cli._test_project_dir)])
    assert result.exit_code == 0, result.output
    assert "NOT IGNORED" in result.output
    assert "global rules only" in _flat(result.output)


def test_ignore_test_reports_secret_files(cli):
    result = CliRunner().invoke(cli.app, ["ignore", "test", ".env", "--project", "p"])
    assert result.exit_code == 0, result.output
    assert "secret" in result.output and "NOT IGNORED" not in result.output


def test_ignore_test_unknown_project_exits_nonzero(cli):
    result = CliRunner().invoke(cli.app, ["ignore", "test", "a.md", "--project", "nope"])
    assert result.exit_code == 1
    assert "not found" in result.output


# --- #53 rag project remove ---------------------------------------------------


def test_remove_prompt_says_the_service_deletes_the_data(cli, monkeypatch):
    monkeypatch.setattr(cli, "_probe_service", lambda *a, **k: True)
    result = CliRunner().invoke(cli.app, ["project", "remove", "p"], input="n\n")
    assert "DELETED" in result.output
    assert "will be kept" not in result.output


def test_remove_prompt_offline_does_not_claim_deletion(cli, monkeypatch):
    monkeypatch.setattr(cli, "_probe_service", lambda *a, **k: False)
    result = CliRunner().invoke(cli.app, ["project", "remove", "p"], input="n\n")
    assert "not deleted now" in _flat(result.output)
    assert "will be kept" not in result.output


# --- #55 rag service install --------------------------------------------------


class _Adapter:
    name = "fake"

    def __init__(self, fail=""):
        self.fail = fail
        self.registered = []

    def install_autostart(self, spec):
        if self.fail:
            raise RuntimeError(self.fail)
        reg = Registration(r"\Fake\Service", spec.kind, "fake-scheduler", " ".join(spec.argv))
        self.registered.append(reg)
        return reg

    def find_autostart(self, kind=KIND_SERVICE):
        return [r for r in self.registered if r.kind == kind]

    def remove_autostart(self, name):
        gone = [r for r in self.registered if r.name == name]
        self.registered = [r for r in self.registered if r.name != name]
        return gone


def test_failed_registration_exits_nonzero_without_success_line(cli, monkeypatch):
    import ragtools.service.startup as startup
    monkeypatch.setattr(startup, "adapter", lambda: _Adapter(fail="Access is denied"))

    result = CliRunner().invoke(cli.app, ["service", "install"])

    assert result.exit_code == 1, result.output
    assert "installed" not in result.output.lower()
    assert not cli._test_config_path.exists(), "a failed install must not record autostart=on"


def test_install_prints_the_registered_name_and_command(cli, monkeypatch):
    import ragtools.service.startup as startup
    fake = _Adapter()
    monkeypatch.setattr(startup, "adapter", lambda: fake)

    result = CliRunner().invoke(cli.app, ["service", "install"])

    assert result.exit_code == 0, result.output
    flat = _flat(result.output)
    assert r"\Fake\Service" in flat
    expected = subprocess.list2cmdline(startup.autostart_command(cli._get_settings()))
    assert _flat(expected) in flat
    assert "RAGTools Service" not in flat and "--from-scheduler" not in flat
    assert _read_toml(cli._test_config_path)["startup"]["enabled"] is True


# --- #56 autostart opt-out ----------------------------------------------------


def test_uninstall_records_the_opt_out(cli, monkeypatch):
    import ragtools.service.startup as startup
    monkeypatch.setattr(startup, "adapter", lambda: _Adapter())

    result = CliRunner().invoke(cli.app, ["service", "uninstall"])

    assert result.exit_code == 0, result.output
    assert _read_toml(cli._test_config_path)["startup"]["enabled"] is False


def test_uninstall_keep_config_leaves_the_config_untouched(cli, monkeypatch):
    """The uninstaller removes the task with --keep-config: removing the product
    is not choosing "autostart off", and a silent uninstall must leave
    config.toml byte-for-byte as it was (scripts/verify_real_uninstall.py)."""
    import ragtools.service.startup as startup
    monkeypatch.setattr(startup, "adapter", lambda: _Adapter())
    cli._test_config_path.write_text('version = 3\n\n[startup]\ndelay = 30\n', encoding="utf-8")
    before = cli._test_config_path.read_bytes()

    result = CliRunner().invoke(cli.app, ["service", "uninstall", "--keep-config"])

    assert result.exit_code == 0, result.output
    assert cli._test_config_path.read_bytes() == before


def test_the_uninstaller_does_not_record_an_autostart_choice():
    from pathlib import Path
    iss = (Path(__file__).resolve().parents[1] / "installer.iss").read_text(encoding="utf-8")
    section = iss[iss.index("[UninstallRun]"):]
    section = section[:section.index("\n[", 1)]
    lines = [l for l in section.splitlines() if "service uninstall" in l and not l.lstrip().startswith(";")]
    assert lines, "the uninstaller no longer removes the service task"
    assert all("--keep-config" in l for l in lines), lines


def test_config_maps_startup_enabled_tri_state(tmp_path):
    from ragtools.config import _load_toml

    off = tmp_path / "off.toml"
    off.write_text("[startup]\nenabled = false\n", encoding="utf-8")
    unset = tmp_path / "unset.toml"
    unset.write_text("[startup]\ndelay = 30\n", encoding="utf-8")

    assert _load_toml(off)["startup_enabled"] is False
    assert "startup_enabled" not in _load_toml(unset)
    assert Settings.model_fields["startup_enabled"].default is None


@pytest.fixture
def packaged(monkeypatch):
    import ragtools.service.startup as startup
    calls = []
    monkeypatch.setattr("ragtools.config.is_packaged", lambda: True)
    monkeypatch.setattr(startup, "is_task_installed", lambda: False)
    monkeypatch.setattr(startup, "install_task",
                        lambda settings, delay_seconds=None: calls.append(delay_seconds) or True)
    return calls


def _settings(tmp_path, **kw):
    return Settings(state_db=str(tmp_path / "s.db"), qdrant_path=str(tmp_path / "q"),
                    data_dir=str(tmp_path / "d"), **kw)


def test_packaged_service_respects_the_opt_out(tmp_path, packaged):
    from ragtools.service.run import _ensure_autostart
    _ensure_autostart(_settings(tmp_path, startup_enabled=False), logging.getLogger("t"))
    assert packaged == [], "an opted-out install must not be re-registered"


def test_packaged_service_still_self_registers_when_never_decided(tmp_path, packaged):
    from ragtools.service.run import _ensure_autostart
    _ensure_autostart(_settings(tmp_path), logging.getLogger("t"))
    assert len(packaged) == 1


def test_installer_records_the_opt_out_before_starting_the_service():
    """An unticked autostart box must reach the config before the service's
    first boot, or the service self-registers and overrides the box."""
    from pathlib import Path
    iss = (Path(__file__).resolve().parents[1] / "installer.iss").read_text(encoding="utf-8")
    run = iss[iss.index("[Run]"):]
    opt_out = run.index('Parameters: "service uninstall"; StatusMsg: "Turning off automatic startup..."; Tasks: not startup')
    start = run.index("START THE SERVICE")
    assert opt_out < start
