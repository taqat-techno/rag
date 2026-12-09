"""One model copy in the bundle, a runtime chosen at build time, signing wired off.

3.5.3 shipped the same 86 MB weights file seven times in a 1.7 GB install. Each
property below was shown to FAIL against the 3.5.3 versions of ``rag.spec``,
``installer.iss`` and ``release.yml`` before it was relied on.

``rag.spec`` is not read as text: it is EXECUTED with PyInstaller's build
objects replaced by recorders, so the assertions are about what the spec hands
PyInstaller, under each ``RAG_BUILD_ENCODER``.
"""

from __future__ import annotations

import re
import shutil
import sys
import types
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import slim_model_cache as slim  # noqa: E402

sys.path.pop(0)

REPO = "models--sentence-transformers--all-MiniLM-L6-v2"
REV_OLD, REV_NEW = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf", "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
BIG = slim.WEIGHTS_MIN_BYTES + 1


# --- rag.spec, executed ------------------------------------------------------


def _run_spec(tmp_path: Path, monkeypatch, encoder: str) -> dict:
    """Execute rag.spec from a copy whose build/model_cache EXISTS."""
    spec = tmp_path / "rag.spec"
    shutil.copy(ROOT / "rag.spec", spec)
    (tmp_path / "build" / "model_cache" / REPO).mkdir(parents=True)

    seen: dict = {"collect_all": [], "collect_submodules": []}

    def collect_all(pkg):
        seen["collect_all"].append(pkg)
        return [], [], []

    def collect_submodules(pkg, *a, **k):
        seen["collect_submodules"].append(pkg)
        return [f"{pkg}.sub"]

    hooks = types.ModuleType("PyInstaller.utils.hooks")
    hooks.collect_all = collect_all
    hooks.collect_submodules = collect_submodules
    for name in ("PyInstaller", "PyInstaller.utils"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    monkeypatch.setenv("RAG_BUILD_ENCODER", encoder)

    def Analysis(scripts, **kwargs):
        seen["analysis"] = kwargs
        return types.SimpleNamespace(pure=[], zipped_data=[], scripts=[], binaries=[],
                                     zipfiles=[], datas=kwargs["datas"])

    namespace = {
        "SPEC": str(spec), "__file__": str(spec),
        "Analysis": Analysis,
        "PYZ": lambda *a, **k: object(),
        "EXE": lambda *a, **k: object(),
        "COLLECT": lambda *a, **k: object(),
    }
    exec(compile(spec.read_text(encoding="utf-8"), str(spec), "exec"), namespace)
    return seen


@pytest.mark.parametrize("encoder", ["torch", "onnx"])
def test_the_model_is_never_pyinstaller_data(tmp_path, monkeypatch, encoder):
    """The loader reads <bundle>/model_cache; a copy in _internal is dead weight.

    NEGATIVE CONTROL: 3.5.3's spec appended (build/model_cache, "model_cache")
    to datas whenever the folder existed, which is what put three extra copies
    of the weights in _internal/model_cache.
    """
    seen = _run_spec(tmp_path, monkeypatch, encoder)
    dests = [dest for _src, dest in seen["analysis"]["datas"]]
    assert not [d for d in dests if "model_cache" in d], dests


def test_an_onnx_build_carries_no_torch_stack(tmp_path, monkeypatch):
    seen = _run_spec(tmp_path, monkeypatch, "onnx")
    excludes = set(seen["analysis"]["excludes"])
    assert {"torch", "transformers", "sentence_transformers"} <= excludes
    assert not {"torch", "transformers", "sentence_transformers"} & set(seen["collect_all"])
    assert "onnxruntime" in seen["collect_all"]
    hidden = set(seen["analysis"]["hiddenimports"])
    assert {"onnxruntime", "tokenizers", "ragtools.embedding.onnx_encoder"} <= hidden
    # The Knowledge Map's PCA needs scikit-learn under either runtime.
    assert "sklearn.decomposition._pca" in hidden
    assert "sklearn" not in excludes


def test_a_torch_build_is_todays_build_minus_onnx_runtime(tmp_path, monkeypatch):
    seen = _run_spec(tmp_path, monkeypatch, "torch")
    assert {"sentence_transformers", "transformers", "torch"} <= set(seen["collect_all"])
    assert {"sentence_transformers", "transformers"} <= set(seen["collect_submodules"])
    assert "onnxruntime" in seen["analysis"]["excludes"]
    assert "torch" not in seen["analysis"]["excludes"]


def test_an_unknown_build_runtime_stops_the_build(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="RAG_BUILD_ENCODER"):
        _run_spec(tmp_path, monkeypatch, "tensorflow")


# --- installer.iss -----------------------------------------------------------


def _iss() -> str:
    return (ROOT / "installer.iss").read_text(encoding="utf-8")


def _section(script: str, name: str) -> str:
    match = re.search(rf"^\[{name}\]$(.*?)(?=^\[|\Z)", script, re.MULTILINE | re.DOTALL)
    body = match.group(1) if match else ""
    return "\n".join(line for line in body.splitlines() if not line.strip().startswith(";"))


def _routine(script: str, header: str) -> str:
    match = re.search(rf"^{header}.*?^end;", script, re.MULTILINE | re.DOTALL)
    assert match, f"{header} is gone"
    return "\n".join(line for line in match.group(0).splitlines()
                     if not line.strip().startswith("//"))


def test_an_upgrade_removes_the_previous_model_cache_by_name():
    """Leftover revisions accumulated because nothing removed {app}\\model_cache.

    NEGATIVE CONTROL: 3.5.3's [InstallDelete] names _internal and root
    manifests only; an upgraded install kept the older revision's snapshot.
    """
    entries = _section(_iss(), "InstallDelete")
    for name in (rf"{{app}}\model_cache\{REPO}", r"{app}\model_cache\blobs",
                 r"{app}\model_cache\.locks", r"{app}\model_cache\CACHEDIR.TAG"):
        assert f'Name: "{name}"' in entries, name


def test_the_model_cache_is_never_removed_wholesale():
    """By name only: a model someone downloaded into the cache is not provably ours."""
    for line in _section(_iss(), "InstallDelete").splitlines():
        name = re.search(r'Name:\s*"([^"]+)"', line)
        if name:
            assert name.group(1).rstrip("\\") not in (r"{app}\model_cache", r"{app}\model_cache\*")


def test_a_rollback_restores_the_model_it_deleted():
    """The previous version, restored without its model, could not load offline."""
    script = _iss()
    backup = _routine(script, "function BackupInstallation")
    restore = _routine(script, "procedure RestoreInstallation")
    assert re.search(r"'model_cache\" \"'\s*\+ AddBackslash\(RollbackDir\) \+ 'model_cache\" /E'",
                     backup), "BackupInstallation does not copy model_cache"
    assert re.search(r"DirExists\(AddBackslash\(RollbackDir\) \+ 'model_cache'\)", backup), (
        "the rollback copy is not verified to include model_cache")
    assert re.search(r"'model_cache\" \"'\s*\+ AddBackslash\(Target\) \+ 'model_cache\" /E'",
                     restore), "RestoreInstallation does not put model_cache back"


# --- release.yml -------------------------------------------------------------


def _release() -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))


def test_every_platform_ships_and_checks_one_model_copy():
    jobs = _release()["jobs"]
    for job in ("build-windows", "build-macos", "build-linux"):
        runs = [s.get("run", "") for s in jobs[job]["steps"]]
        build = next(i for i, r in enumerate(runs) if "scripts/build.py" in r)
        check = next((i for i, r in enumerate(runs)
                      if "slim_model_cache.py --check dist/rag" in r), None)
        assert check is not None and check > build, f"{job} does not check the model copy"


def test_signing_runs_only_when_its_secrets_exist():
    steps = _release()["jobs"]["build-windows"]["steps"]
    gate = next(s for s in steps if s.get("id") == "signing")
    assert "secrets.WINDOWS_SIGNING_CERT_PFX_BASE64" in str(gate["env"])
    assert "secrets.WINDOWS_SIGNING_CERT_PASSWORD" in str(gate["env"])
    assert "::notice" in gate["run"], "an unsigned release must say so visibly"
    signing = [s for s in steps if "signtool" in str(s.get("run", "")).lower()
               or "SIGNTOOL" in str(s.get("run", ""))]
    assert len(signing) >= 3, "certificate prep, executables, installer"
    for step in signing:
        assert "steps.signing.outputs.enabled == 'true'" in step.get("if", ""), step["name"]


def test_the_executables_are_signed_before_the_installer_packs_them():
    names = [s.get("name", "") for s in _release()["jobs"]["build-windows"]["steps"]]
    assert names.index("Sign rag.exe and ragw.exe") < names.index("Build installer")
    assert names.index("Build installer") < names.index("Sign the installer")
    assert names.index("Sign the installer") < names.index("Create GitHub Release")


def test_no_certificate_material_is_in_the_repository():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "BEGIN CERTIFICATE" not in text and "BEGIN PRIVATE KEY" not in text
    assert not re.search(r"/sha1\s+[0-9A-Fa-f]{40}", text), "a thumbprint is pinned in the workflow"
    import subprocess

    listed = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True,
                            text=True, check=True).stdout.splitlines()
    tracked = [p for p in listed if Path(p).suffix.lower() in (".pfx", ".p12", ".cer", ".crt")]
    assert not tracked, tracked


# --- scripts/slim_model_cache.py ---------------------------------------------


def _hf_cache(root: Path, *, ref: str | None = REV_NEW, onnx: bool = False) -> Path:
    """A cache shaped like the one 3.5.3 shipped: two revisions, blobs, shared blobs."""
    repo = root / REPO
    for rev in (REV_OLD, REV_NEW):
        snap = repo / "snapshots" / rev
        (snap / "1_Pooling").mkdir(parents=True)
        (snap / "model.safetensors").write_bytes(b"\0" * BIG)
        for small in ("config.json", "tokenizer.json", "modules.json", "sentence_bert_config.json"):
            (snap / small).write_text("{}", encoding="utf-8")
        (snap / "1_Pooling" / "config.json").write_text("{}", encoding="utf-8")
        if onnx:
            (snap / "onnx").mkdir()
            (snap / "onnx" / "model.onnx").write_bytes(b"\1" * BIG)
            (snap / "onnx" / "model_qint8_avx512.onnx").write_bytes(b"\2" * 10)
        (repo / ".no_exist" / rev).mkdir(parents=True)
        (repo / ".no_exist" / rev / "adapter_config.json").write_bytes(b"")
    (repo / "blobs").mkdir()
    (repo / "blobs" / "53aa").write_bytes(b"\0" * BIG)
    (root / "blobs" / "78").mkdir(parents=True)
    (root / "blobs" / "78" / "789f").write_bytes(b"\0" * BIG)
    (root / "CACHEDIR.TAG").write_text("x", encoding="utf-8")
    if ref is not None:
        (repo / "refs").mkdir()
        (repo / "refs" / "main").write_text(ref, encoding="utf-8")
    return root


def test_the_3_5_3_layout_fails_the_check(tmp_path):
    bundle = tmp_path / "rag"
    _hf_cache(bundle / "model_cache")
    _hf_cache(bundle / "_internal" / "model_cache")
    assert slim.check(bundle) == 1
    assert len(slim.weights_files(bundle)) == 8


def test_a_torch_slim_keeps_one_snapshot_and_its_weights(tmp_path):
    source = _hf_cache(tmp_path / "src", onnx=True)
    dest = tmp_path / "rag" / "model_cache"
    slim.slim(source, dest, "torch")
    assert slim.check(tmp_path / "rag") == 0
    snaps = list((dest / REPO / "snapshots").iterdir())
    assert [s.name for s in snaps] == [REV_NEW]
    assert (snaps[0] / "model.safetensors").is_file()
    assert not (snaps[0] / "onnx").exists()
    assert not (dest / "blobs").exists() and not (dest / REPO / "blobs").exists()
    assert (dest / REPO / "refs" / "main").read_text(encoding="utf-8") == REV_NEW
    assert (dest / REPO / ".no_exist" / REV_NEW / "adapter_config.json").is_file()


def test_an_onnx_slim_ships_the_graph_and_not_the_torch_weights(tmp_path):
    source = _hf_cache(tmp_path / "src", onnx=True)
    dest = tmp_path / "rag" / "model_cache"
    slim.slim(source, dest, "onnx")
    snap = dest / REPO / "snapshots" / REV_NEW
    assert (snap / "onnx" / "model.onnx").is_file()
    assert not (snap / "onnx" / "model_qint8_avx512.onnx").exists()
    assert not (snap / "model.safetensors").exists()
    assert (snap / "tokenizer.json").is_file() and (snap / "1_Pooling" / "config.json").is_file()
    assert slim.check(tmp_path / "rag") == 0


def test_an_onnx_slim_without_the_graph_is_refused(tmp_path):
    source = _hf_cache(tmp_path / "src", onnx=False)
    with pytest.raises(slim.SlimError, match="fetch_onnx_model"):
        slim.slim(source, tmp_path / "rag" / "model_cache", "onnx")
    assert not (tmp_path / "rag" / "model_cache").exists()


def test_two_revisions_and_no_ref_is_not_guessed(tmp_path):
    source = _hf_cache(tmp_path / "src", ref=None)
    with pytest.raises(slim.SlimError, match="refusing to guess"):
        slim.slim(source, tmp_path / "rag" / "model_cache", "torch")


def test_a_destination_that_is_not_a_model_cache_is_not_deleted(tmp_path):
    source = _hf_cache(tmp_path / "src")
    dest = tmp_path / "rag" / "model_cache"
    dest.mkdir(parents=True)
    (dest / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(slim.SlimError, match="refusing to replace"):
        slim.slim(source, dest, "torch")
    assert (dest / "notes.txt").read_text(encoding="utf-8") == "mine"


def test_the_destination_may_not_be_the_source(tmp_path):
    source = _hf_cache(tmp_path / "src")
    with pytest.raises(slim.SlimError, match="would delete"):
        slim.slim(source, source, "torch")
