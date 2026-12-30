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
    """The real inference code, with fake SHELX tools and small untrained weights."""
    source = Settings.from_env().inference_repo
    if not source.is_dir():
        pytest.exit(f"CrystalX not found at {source}. Set CRYSTALX_INFERENCE_REPO.", returncode=1)
    import torch

    root = tmp_path_factory.mktemp("repo") / "inference_repo"
    shutil.copytree(source, root, ignore=shutil.ignore_patterns("weights", "__pycache__"))
    for tool in ("shelxt", "shelxl", "platon"):
        path = root / "scripts" / tool
        path.write_text(f"#!{sys.executable}\n" + (Path(__file__).parent / "fake_tools.py").read_text())
        path.chmod(0o755)
    sys.path.insert(0, str(root))
    from crystalx_infer.common.modeling import build_torchmd_model

    torch.manual_seed(0)
    (root / "weights").mkdir()
    for name, classes in (("crystalx-heavy", 98), ("crystalx-hydro", 8)):
        torch.save(build_torchmd_model(classes, "cpu", 16).state_dict(), root / "weights" / f"{name}.pth")
    return root


@pytest.fixture
def settings(repo, tmp_path):
    (tmp_path / "inbox").mkdir()
    return Settings(inbox=tmp_path / "inbox", jobs=tmp_path / "jobs", inference_repo=repo, timeout_s=120)


@pytest.fixture
def store(settings):
    return JobStore(settings)


@pytest.fixture
def add_dataset(settings):
    def add(name="run1/sample", ins=INS, age=600):
        for suffix, text in ((".ins", ins), (".hkl", f"   1   0   0   10.00    0.10\n{name}\n")):
            path = settings.inbox / (name + suffix)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            os.utime(path, (time.time() - age,) * 2)
        return name
    return add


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
