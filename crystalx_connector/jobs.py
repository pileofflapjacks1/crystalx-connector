"""A small on-disk job queue. One job runs at a time."""

from __future__ import annotations

import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

from .config import Settings
from .datasets import CASE, UserError, clean_shelx_text, scan

ACTIVE = ("queued", "running")
JOB_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")
# Newest file wins: which step of run_demo.sh has been reached.
STAGES = (
    (f"{CASE}_AIhydroWeightFinalMetrics.json", "finished"),
    (f"{CASE}_AIhydroWeight.ins", "final refinement and PLATON checks"),
    (f"{CASE}_AIhydro.ins", "refining with hydrogens"),
    (f"{CASE}_AIBond.ins", "predicting hydrogens"),
    (f"{CASE}_AI.ins", "refining non-hydrogen atoms"),
    (f"{CASE}_a.res", "predicting elements"),
    (f"{CASE}.ins", "phasing with SHELXT"),
)


class JobStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.RLock()
        self._queue: queue.Queue[str] = queue.Queue()
        settings.jobs.mkdir(parents=True, exist_ok=True)
        # Jobs cannot survive a restart: say so instead of showing them as running.
        for job in self.all():
            if job["state"] in ACTIVE:
                self._update(job["job_id"], state="failed", error="The connector restarted during this job. Run it again.")
        threading.Thread(target=self._work, daemon=True).start()

    # -- records ---------------------------------------------------------
    def folder(self, job_id: str) -> Path:
        if not JOB_ID.fullmatch(job_id) or not (self.settings.jobs / job_id / "job.json").exists():
            raise UserError(f"No job with id {job_id!r}. Use list_datasets or list_jobs to find it.")
        return self.settings.jobs / job_id

    def get(self, job_id: str) -> dict:
        with self._lock:
            job = json.loads((self.folder(job_id) / "job.json").read_text())
        if job["state"] == "running" and job["kind"] == "full":
            job["stage"] = self._stage(job_id)
        return job

    def all(self) -> list[dict]:
        ids = sorted((p.parent.name for p in self.settings.jobs.glob("*/job.json")), reverse=True)
        return [self.get(job_id) for job_id in ids if JOB_ID.fullmatch(job_id)]

    def _write(self, job: dict) -> None:
        path = self.settings.jobs / job["job_id"] / "job.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(job, indent=2))
        temp.replace(path)

    def _update(self, job_id: str, **changes) -> None:
        with self._lock:
            job = json.loads((self.folder(job_id) / "job.json").read_text())
            job.update(changes)
            self._write(job)

    def work_dir(self, job_id: str) -> Path:
        """Folder with the results. run_demo.sh makes its own dated subfolder."""
        folder = self.folder(job_id)
        dated = sorted(folder.glob(f"*_{CASE}"))
        return dated[-1] if dated else folder

    def _stage(self, job_id: str) -> str:
        work = self.work_dir(job_id)
        return next((label for name, label in STAGES if (work / name).exists()), "starting")

    # -- submitting ------------------------------------------------------
    def submit_dataset(self, dataset_id: str, rerun: bool = False) -> tuple[dict, bool]:
        """Queue a dataset. Returns (job, created); unchanged data is not run twice."""
        dataset = scan(self.settings.inbox).get(dataset_id)
        if dataset is None:
            raise UserError(f"No dataset {dataset_id!r} in the inbox. Use list_datasets for the exact id.")
        if dataset.age_s < self.settings.settle_s:
            raise UserError("This dataset changed moments ago and may still be copying. Try again in a minute.")
        self._require("full")
        text = clean_shelx_text(dataset.ins.read_text(encoding="utf-8", errors="replace"))
        with self._lock:
            digest = dataset.digest()
            for job in self.all():
                if job.get("digest") != digest:
                    continue
                if job["state"] in ACTIVE or (job["state"] == "done" and not rerun):
                    return job, False
            return self._create("full", dataset_id, digest, {f"{CASE}.ins": text}, dataset.hkl), True

    def submit_res(self, res_text: str, label: str) -> dict:
        self._require("heavy_only")
        if len(res_text) > 1_000_000:
            raise UserError("The .res text is over 1 MB.")
        text = clean_shelx_text(res_text)
        with self._lock:
            return self._create("heavy_only", label[:80], None, {f"{CASE}.res": text})

    def _require(self, kind: str) -> None:
        missing = self.settings.missing(kind)
        if missing:
            raise UserError("The lab server is not ready. Missing: " + ", ".join(missing))

    def _create(self, kind, source, digest, files, hkl=None) -> dict:
        if sum(job["state"] in ACTIVE for job in self.all()) >= self.settings.max_queued:
            raise UserError("The queue is full. Wait for a job to finish.")
        job_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(3)
        folder = self.settings.jobs / job_id
        folder.mkdir()
        for name, text in files.items():
            (folder / name).write_text(text)
        if hkl is not None:
            shutil.copyfile(hkl, folder / f"{CASE}.hkl")
        job = {"job_id": job_id, "kind": kind, "source": source, "digest": digest,
               "state": "queued", "created": time.time(), "error": None}
        self._write(job)
        self._queue.put(job_id)
        return job

    # -- running ---------------------------------------------------------
    def _work(self) -> None:
        while True:
            job_id = self._queue.get()
            try:
                self._run(job_id)
            except Exception as exc:  # keep the queue alive whatever one job does
                try:
                    self._update(job_id, state="failed", error=f"Connector error: {exc}")
                except Exception:
                    pass

    def _command(self, kind: str) -> list[str]:
        if kind == "full":
            return ["sh", str(self.settings.script), CASE]
        return [self.settings.python, "-m", "crystalx_infer.pipelines.predict_heavy",
                "--res_path", f"{CASE}.res", "--model_path", "crystalx-heavy.pth"]

    def _run(self, job_id: str) -> None:
        folder, settings = self.folder(job_id), self.settings
        kind = self.get(job_id)["kind"]
        self._update(job_id, state="running", started=time.time())
        env = {k: v for k, v in os.environ.items() if k != "CRYSTALX_CONNECTOR_TOKEN"}
        env.update(PYTHON_BIN=settings.python, PYTHONPATH=str(settings.inference_repo))
        error = None
        with open(folder / "run.log", "wb") as log:
            process = subprocess.Popen(self._command(kind), cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = process.wait(timeout=settings.timeout_s)
                if code:
                    error = f"The pipeline stopped with exit code {code}."
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)  # includes SHELX/PLATON children
                process.wait()
                error = f"Stopped after the {settings.timeout_s} s time limit."
        error = error or self._missing_output(job_id, kind)
        self._update(job_id, state="failed" if error else "done", error=error, finished=time.time(),
                     last_stage=self._stage(job_id) if kind == "full" else None)

    def _missing_output(self, job_id: str, kind: str) -> str | None:
        """run_demo.sh can exit 0 without a structure, so look for the results."""
        work = self.work_dir(job_id)
        if (work / "ERROR.json").exists():
            return "CrystalX reported an error while predicting elements."
        expected = f"{CASE}_AIhydroWeightFinalMetrics.json" if kind == "full" else f"{CASE}_AI_topk.json"
        return None if (work / expected).exists() else f"The run ended without writing {expected}."

    def log_tail(self, job_id: str, lines: int = 25) -> str:
        path = self.folder(job_id) / "run.log"
        if not path.exists():
            return ""
        text = path.read_text(errors="replace").replace("\r", "\n")
        return "\n".join(text.splitlines()[-lines:])[-4000:]
