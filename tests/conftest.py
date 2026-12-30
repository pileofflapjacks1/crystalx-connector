import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from crystalx_connector.config import Settings
from crystalx_connector.jobs import JobStore

INS = """TITL my END PLAN compound
CELL 0.71073 10.0 10.0 10.0 90 90 90
ZERR 2 0.001 0.001 0.001 0 0 0
LATT 1
SFAC C H N O
UNIT 8 14 2 2
TREF
HKLF 4
END
"""


@pytest.fixture(scope="session")
def repo(tmp_path_factory):
    """The real inference code, with fake SHELX tools and small untrained weights.

    CrystalX-dependent tests skip, never exit, when CrystalX is unavailable.
    """
    source = Settings.from_env().inference_repo
    if not source.is_dir():
        pytest.skip(f"CrystalX not found at {source}. Set CRYSTALX_INFERENCE_REPO.")
    try:
        import torch
    except ModuleNotFoundError as exc:
        pytest.skip(f"CrystalX cannot be imported ({exc}). Install CrystalX and its Python dependencies.")

    root = tmp_path_factory.mktemp("repo") / "inference_repo"
    shutil.copytree(source, root, ignore=shutil.ignore_patterns("weights", "__pycache__"))
    for tool in ("shelxt", "shelxl", "platon"):
        path = root / "scripts" / tool
        path.write_text(f"#!{sys.executable}\n" + (Path(__file__).parent / "fake_tools.py").read_text())
        path.chmod(0o755)
    sys.path.insert(0, str(root))
    try:
        from crystalx_infer.common.modeling import build_torchmd_model
    except ModuleNotFoundError as exc:
        pytest.skip(
            f"CrystalX cannot be imported from {source} ({exc}). Install CrystalX and its Python dependencies."
        )

    torch.manual_seed(0)
    (root / "weights").mkdir()
    for name, classes in (("crystalx-heavy", 98), ("crystalx-hydro", 8)):
        torch.save(build_torchmd_model(classes, "cpu", 16).state_dict(), root / "weights" / f"{name}.pth")
    return root


def _make_settings(tmp_path, inference_repo):
    (tmp_path / "inbox").mkdir()
    return Settings(inbox=tmp_path / "inbox", jobs=tmp_path / "jobs", inference_repo=inference_repo, timeout_s=120)


@pytest.fixture
def settings(repo, tmp_path):
    return _make_settings(tmp_path, repo)


@pytest.fixture
def light_repo(tmp_path):
    """Placeholder files that satisfy the setup checks, without CrystalX or PyTorch."""
    root = tmp_path / "placeholder_inference_repo"
    (root / "scripts").mkdir(parents=True)
    (root / "weights").mkdir()
    (root / "scripts" / "run_demo.sh").touch()
    for name in ("crystalx-heavy", "crystalx-hydro"):
        (root / "weights" / f"{name}.pth").touch()
    for tool in ("shelxt", "shelxl", "platon"):
        path = root / "scripts" / tool
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
    return root


@pytest.fixture
def light_settings(light_repo, tmp_path):
    return _make_settings(tmp_path, light_repo)


@pytest.fixture
def store(settings):
    return JobStore(settings)


def _dataset_adder(settings):
    def add(name="run1/sample", ins=INS, age=600):
        for suffix, text in ((".ins", ins), (".hkl", f"   1   0   0   10.00    0.10\n{name}\n")):
            path = settings.inbox / (name + suffix)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            os.utime(path, (time.time() - age,) * 2)
        return name
    return add


@pytest.fixture
def add_dataset(settings):
    return _dataset_adder(settings)


@pytest.fixture
def light_add_dataset(light_settings):
    return _dataset_adder(light_settings)


@pytest.fixture
def wait():
    def wait_for(store, job_id, limit=150):
        end = time.time() + limit
        while time.time() < end:
            job = store.get(job_id)
            if job["state"] in ("done", "failed"):
                return job
            time.sleep(0.1)
        raise AssertionError(f"still {job}")
    return wait_for
