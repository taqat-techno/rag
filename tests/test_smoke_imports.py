"""`rag smoke-imports` — the build's frozen-bundle import check (2026-12-06).

Every packaged upgrade leg failed because transformers' `kernels` dependency
was bundled without its data file: the service died importing the model and
never answered. The build's only check was `rag version`, which imports none of
that. These pin the check itself; the frozen run happens in scripts/build.py.
"""

from __future__ import annotations

from typer.testing import CliRunner

from ragtools import cli

runner = CliRunner()


def test_smoke_imports_passes_from_source():
    result = runner.invoke(cli.app, ["smoke-imports"])
    assert result.exit_code == 0, result.output
    assert "imports ok" in result.output


def test_smoke_imports_covers_the_import_that_broke():
    # The failing chain was transformers.modeling_utils -> hub_kernels -> kernels.
    # It belongs to the torch runtime, so it is asked for under torch only.
    assert "transformers.modeling_utils" in cli.smoke_import_names("torch")
    assert "ragtools.service.app" in cli.smoke_import_names("torch")


def test_smoke_imports_follow_the_encoder_runtime():
    """An ONNX-only bundle ships no torch stack; asking it for
    sentence_transformers would fail a correct build."""
    onnx = cli.smoke_import_names("onnx")
    assert "onnxruntime" in onnx and "ragtools.service.app" in onnx
    assert not {"sentence_transformers", "transformers.modeling_utils"} & set(onnx)
    torch = cli.smoke_import_names("torch")
    assert "sentence_transformers" in torch and "onnxruntime" not in torch


def test_smoke_imports_refuse_an_unknown_runtime():
    import pytest

    with pytest.raises(ValueError):
        cli.smoke_import_names("tensorflow")


def test_smoke_imports_fails_loudly_on_a_broken_import(monkeypatch):
    monkeypatch.setattr(cli, "SMOKE_IMPORTS", ("ragtools", "no_such_module_for_the_smoke_test"))
    result = runner.invoke(cli.app, ["smoke-imports"])
    assert result.exit_code == 1
    assert "FAILED" in result.output and "no_such_module_for_the_smoke_test" in result.output


def test_smoke_imports_is_hidden_from_help():
    result = runner.invoke(cli.app, ["--help"])
    assert "smoke-imports" not in result.output
