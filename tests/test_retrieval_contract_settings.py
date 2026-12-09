"""The 3.6.0 retrieval settings are validated where they enter.

`retrieval_mode` and `encoder_backend` are the two switches the 3.6.0 work
hangs on. A typo in either must be refused at config load with the key, the
bad value and the alternatives, never downgraded silently to another ranking
or another runtime.
"""

import pytest

from ragtools.config import Settings


def test_defaults_are_the_safe_ones():
    settings = Settings()
    # "hybrid" only uses a sparse vector where one exists, so it is safe on an
    # index built before 3.6.0. The runtime stays torch until parity is proven.
    assert settings.retrieval_mode == "hybrid"
    assert settings.encoder_backend == "torch"


@pytest.mark.parametrize("mode", ["dense", "hybrid", " Hybrid "])
def test_known_retrieval_modes_load(mode):
    assert Settings(retrieval_mode=mode).retrieval_mode == mode


@pytest.mark.parametrize("runtime", ["torch", "onnx"])
def test_known_encoder_backends_load(runtime):
    assert Settings(encoder_backend=runtime).encoder_backend == runtime


def test_unknown_retrieval_mode_is_refused_by_name():
    with pytest.raises(ValueError) as excinfo:
        Settings(retrieval_mode="hybird")
    message = str(excinfo.value)
    assert "retrieval_mode" in message and "hybird" in message
    assert "dense" in message and "hybrid" in message


def test_unknown_encoder_backend_is_refused_by_name():
    with pytest.raises(ValueError) as excinfo:
        Settings(encoder_backend="tensorflow")
    message = str(excinfo.value)
    assert "encoder_backend" in message and "tensorflow" in message
    assert "onnx" in message and "torch" in message


def test_environment_overrides_are_read(monkeypatch):
    monkeypatch.setenv("RAG_RETRIEVAL_MODE", "dense")
    monkeypatch.setenv("RAG_ENCODER_BACKEND", "onnx")
    settings = Settings()
    assert settings.retrieval_mode == "dense"
    assert settings.encoder_backend == "onnx"


def test_an_explicit_backend_does_not_read_configuration(monkeypatch):
    """``Encoder(..., backend=...)`` must not construct a second ``Settings()``.

    Found by the 3.6.0 gate: an owner built from explicit settings crashed in
    the encoder, because the encoder re-read the config file and the file alone
    did not validate. The settings an owner holds are the settings in force.
    """
    import ragtools.config as config_mod
    from ragtools.embedding.encoder import resolve_encoder_backend

    def boom(*a, **k):  # pragma: no cover - must not be called
        raise AssertionError("Settings() was constructed for an explicit backend")

    monkeypatch.setattr(config_mod, "Settings", boom)
    assert resolve_encoder_backend("onnx") == "onnx"
    assert resolve_encoder_backend("torch") == "torch"


def test_every_encoder_construction_passes_the_settings_it_holds():
    """Each product call site has a settings object; it must hand its
    ``encoder_backend`` over rather than let the encoder re-derive it."""
    import re
    from pathlib import Path

    import ragtools

    root = Path(ragtools.__file__).parent
    sites, missing = 0, []
    for path in root.rglob("*.py"):
        if path.parent.name == "embedding":
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"(?<![A-Za-z_])Encoder\(", line) and "OnnxEncoder(" not in line:
                sites += 1
                if "encoder_backend" not in line:
                    missing.append(f"{path.relative_to(root)}:{n}")
    assert sites >= 7, f"only {sites} construction sites found; the scan has gone blind"
    assert missing == [], f"Encoder(...) without backend=<settings>.encoder_backend: {missing}"
