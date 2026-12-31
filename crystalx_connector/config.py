"""Settings, read from environment variables."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

DEFAULT_INFERENCE_REPO = Path.home() / "crystalx" / "CrystalX" / "inference_repo"
CHECKPOINTS = {
    "heavy": ("crystalx-heavy.pth", "final_main_model_add_no_noise_fold_3.pth"),
    "hydro": ("crystalx-hydro.pth", "final_hydro_model_add_no_noise_fold_3.pth"),
}
SHELX_TOOLS = ("shelxt", "shelxl", "platon")
# Arguments that make each program start and exit without a window or any data.
PROBE_ARGS = {"shelxt": (), "shelxl": (), "platon": ("-u", "none.cif")}


@dataclass(frozen=True)
class Settings:
    inbox: Path
    jobs: Path
    inference_repo: Path = DEFAULT_INFERENCE_REPO
    python: str = sys.executable
    timeout_s: int = 3600
    settle_s: int = 60  # a dataset must be unchanged this long before it can run
    max_queued: int = 20

    @classmethod
    def from_env(cls) -> "Settings":
        home = Path.home() / "crystalx"
        env = os.environ.get
        return cls(
            inbox=Path(env("CRYSTALX_INBOX", home / "inbox")).expanduser().resolve(),
            jobs=Path(env("CRYSTALX_JOBS", home / "jobs")).expanduser().resolve(),
            inference_repo=Path(env("CRYSTALX_INFERENCE_REPO", DEFAULT_INFERENCE_REPO)).expanduser().resolve(),
            python=env("CRYSTALX_PYTHON", sys.executable),
            timeout_s=int(env("CRYSTALX_TIMEOUT_S", "3600")),
            settle_s=int(env("CRYSTALX_SETTLE_S", "60")),
        )

    @property
    def script(self) -> Path:
        return self.inference_repo / "scripts" / "run_demo.sh"

    def program(self, tool: str) -> str | None:
        """Path of a SHELX tool, looked up the way run_demo.sh does."""
        local = self.script.parent / tool
        return str(local) if os.access(local, os.X_OK) else shutil.which(tool)

    def missing(self, kind: str) -> list[str]:
        """What still has to be installed before a job of this kind can run."""
        problems = []
        if not self.script.exists():
            problems.append("CrystalX inference_repo")
        needed = ("heavy",) if kind == "heavy_only" else ("heavy", "hydro")
        for name in needed:
            weights = self.inference_repo / "weights"
            if not any((weights / filename).exists() for filename in CHECKPOINTS[name]):
                problems.append(f"{name} checkpoint ({CHECKPOINTS[name][0]})")
        if kind == "full":
            for tool in SHELX_TOOLS:
                if self.program(tool) is None:
                    problems.append(tool)
        return problems

    def cannot_start(self) -> list[str]:
        """Installed programs that the system will not run, e.g. blocked by macOS."""
        problems = []
        for tool in SHELX_TOOLS:
            path = self.program(tool)
            if path is None:
                continue  # missing() reports it
            with tempfile.TemporaryDirectory() as empty:
                try:
                    code = subprocess.run([path, *PROBE_ARGS[tool]], cwd=empty, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20).returncode
                except subprocess.TimeoutExpired:
                    continue  # it did start
                except OSError as exc:
                    problems.append(f"{tool}: {exc.strerror}")
                    continue
            if code < 0:
                problems.append(f"{tool}: killed by signal {-code} at launch (on macOS, often a security block)")
        return problems
