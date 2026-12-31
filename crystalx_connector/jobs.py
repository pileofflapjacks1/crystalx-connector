"""A small on-disk job queue, shared by every connector that uses the same jobs folder.

Each Claude Code session starts its own connector, so several can run at once. File locks
keep them apart, and the system releases a lock when its holders are gone:

- <job>/lock is held by the connector that queued the job and by the pipeline it starts.
  While it is held the job is alive, even if that connector has closed.
- run.lock is held by the running pipeline, so only one job runs at a time.
- submit.lock is held briefly while a job is added.

Only the holder of a job's lock may change its job.json. Locks are released by closing the
file, never with LOCK_UN, which would also release the pipeline's copy.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import queue
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .config import Settings
from .datasets import CASE, UserError, clean_shelx_text, scan
from .review import FINAL, PEAKS, deleted_atoms

ACTIVE = ("queued", "running")
PEAKS_LISTED = 100  # CrystalX asks SHELXL for 20, too few when many atoms are missing
ORPHAN_GRACE_S = 10  # extra time before stopping a pipeline whose connector has closed
KEEP_ATOMS = Path(__file__).with_name("keep_atoms.py")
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


def _try_lock(path: Path) -> int | None:
    """Take a lock and return its file descriptor, or None if someone else holds it."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


class JobStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.RLock()
        self._queue: queue.Queue[str] = queue.Queue()
        self._held: dict[str, int] = {}  # locks of the jobs this connector queued
        settings.jobs.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=self._work, daemon=True).start()

    # -- records ---------------------------------------------------------
    def folder(self, job_id: str) -> Path:
        if not JOB_ID.fullmatch(job_id) or not (self.settings.jobs / job_id / "job.json").exists():
            raise UserError(f"No job with id {job_id!r}. Use list_datasets or list_jobs to find it.")
        return self.settings.jobs / job_id

    def get(self, job_id: str) -> dict:
        with self._lock:
            job = self._read(job_id)
            if job["state"] in ACTIVE:
                job = self._settle(job)
        if job["state"] == "running" and job["kind"] == "full":
            job["stage"] = self._stage(job_id)
        return job

    def all(self) -> list[dict]:
        ids = sorted((p.parent.name for p in self.settings.jobs.glob("*/job.json")), reverse=True)
        return [self.get(job_id) for job_id in ids if JOB_ID.fullmatch(job_id)]

    def _read(self, job_id: str) -> dict:
        return json.loads((self.folder(job_id) / "job.json").read_text())

    def _settle(self, job: dict) -> dict:
        """Finish the record of a job whose connector has closed. Live jobs are left alone."""
        job_id = job["job_id"]
        overdue = time.time() - job.get("started", time.time()) > self.settings.timeout_s
        fd = _try_lock(self.folder(job_id) / "lock")
        if fd is None:
            # A live connector enforces the time limit itself. This is for pipelines left behind.
            if job.get("pid") and time.time() - job["started"] > self.settings.timeout_s + ORPHAN_GRACE_S:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(job["pid"], signal.SIGKILL)
            return job
        try:
            job = self._read(job_id)  # it may have ended just before the lock was taken
            if job["state"] == "queued":
                self._update(job_id, state="failed", error="The connector closed before this job started. Run it again.")
            elif job["state"] == "running":
                error = self._missing_output(job_id, job["kind"])
                if error and overdue:
                    error = f"Stopped after the {self.settings.timeout_s} s time limit."
                elif error:
                    error = f"The connector closed during this job and it did not finish. {error} Run it again."
                self._finish(job_id, job["kind"], error)
            return self._read(job_id)
        finally:
            os.close(fd)

    def _finish(self, job_id: str, kind: str, error: str | None) -> None:
        self._update(job_id, state="failed" if error else "done", error=error, finished=time.time(),
                     last_stage=self._stage(job_id) if kind == "full" else None)

    def _release(self, job_id: str) -> None:
        with self._lock:
            fd = self._held.pop(job_id, None)
        if fd is not None:
            os.close(fd)

    @contextlib.contextmanager
    def _submitting(self):
        """Check for duplicates and add a job as one step, across all connectors."""
        with self._lock, open(self.settings.jobs / "submit.lock", "w") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield

    def _write(self, job: dict) -> None:
        path = self.settings.jobs / job["job_id"] / "job.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(job, indent=2))
        temp.replace(path)

    def _update(self, job_id: str, **changes) -> None:
        with self._lock:
            job = self._read(job_id)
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
    def submit_dataset(self, dataset_id: str, rerun: bool = False, keep_all_atoms: bool = False) -> tuple[dict, bool]:
        """Queue a dataset. Returns (job, created); unchanged data is not run twice in the same way."""
        dataset = scan(self.settings.inbox).get(dataset_id)
        if dataset is None:
            raise UserError(f"No dataset {dataset_id!r} in the inbox. Use list_datasets for the exact id.")
        if dataset.age_s < self.settings.settle_s:
            raise UserError("This dataset changed moments ago and may still be copying. Try again in a minute.")
        self._require("full")
        text = clean_shelx_text(dataset.ins.read_text(encoding="utf-8", errors="replace"))
        with self._submitting():
            digest = dataset.digest()
            for job in self.all():
                if job.get("digest") != digest or job.get("keep_all_atoms", False) != keep_all_atoms:
                    continue
                if job["state"] in ACTIVE or (job["state"] == "done" and not rerun):
                    return job, False
            return self._create("full", dataset_id, digest, {f"{CASE}.ins": text}, dataset.hkl, keep_all_atoms), True

    def other_run(self, job: dict) -> dict | None:
        """The newest finished job on the same data that treated extra atoms the other way."""
        if not job.get("digest"):
            return None
        return next((other for other in self.all() if other["state"] == "done" and other.get("digest") == job["digest"]
                     and other.get("keep_all_atoms", False) != job.get("keep_all_atoms", False)), None)

    def submit_res(self, res_text: str, label: str) -> dict:
        self._require("heavy_only")
        if len(res_text) > 1_000_000:
            raise UserError("The .res text is over 1 MB.")
        text = clean_shelx_text(res_text)
        with self._submitting():
            return self._create("heavy_only", label[:80], None, {f"{CASE}.res": text})

    def _require(self, kind: str) -> None:
        missing = self.settings.missing(kind)
        if missing:
            raise UserError("The lab server is not ready. Missing: " + ", ".join(missing))

    def _create(self, kind, source, digest, files, hkl=None, keep_all_atoms=False) -> dict:
        if sum(job["state"] in ACTIVE for job in self.all()) >= self.settings.max_queued:
            raise UserError("The queue is full. Wait for a job to finish.")
        job_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(3)
        folder = self.settings.jobs / job_id
        folder.mkdir()
        self._held[job_id] = _try_lock(folder / "lock")
        for name, text in files.items():
            (folder / name).write_text(text)
        if hkl is not None:
            shutil.copyfile(hkl, folder / f"{CASE}.hkl")
        job = {"job_id": job_id, "kind": kind, "source": source, "digest": digest,
               "state": "queued", "created": time.time(), "error": None}
        if keep_all_atoms:
            job["keep_all_atoms"] = True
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
            finally:
                self._release(job_id)

    def _wait_for_turn(self) -> int:
        """Wait until no connector is running a job, then return the held lock."""
        while (fd := _try_lock(self.settings.jobs / "run.lock")) is None:
            self.all()  # stops a pipeline that was left behind and is over its time limit
            time.sleep(1)
        return fd

    def _command(self, kind: str) -> list[str]:
        if kind == "full":
            return ["sh", str(self.settings.script), CASE]
        return [self.settings.python, "-m", "crystalx_infer.pipelines.predict_heavy",
                "--res_path", f"{CASE}.res", "--model_path", "crystalx-heavy.pth"]

    def _run(self, job_id: str) -> None:
        turn = self._wait_for_turn()
        try:
            self._run_pipeline(job_id, turn)
        finally:
            os.close(turn)

    def _run_pipeline(self, job_id: str, turn: int) -> None:
        folder, settings = self.folder(job_id), self.settings
        job = self.get(job_id)
        kind = job["kind"]
        self._update(job_id, state="running", started=time.time())
        env = {k: v for k, v in os.environ.items() if k != "CRYSTALX_CONNECTOR_TOKEN"}
        env.update(PYTHON_BIN=settings.python, PYTHONPATH=str(settings.inference_repo))
        if job.get("keep_all_atoms"):
            env["PYTHON_BIN"] = str(self._keeping_python(folder))
        error = None
        with open(folder / "run.log", "wb") as log:
            process = subprocess.Popen(self._command(kind), cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                       pass_fds=(turn, self._held[job_id]))
            self._update(job_id, pid=process.pid)
            try:
                code = process.wait(timeout=settings.timeout_s)
                if code:
                    error = f"The pipeline stopped with exit code {code}."
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)  # includes SHELX/PLATON children
                process.wait()
                error = f"Stopped after the {settings.timeout_s} s time limit."
        error = error or self._missing_output(job_id, kind)
        if kind == "full" and not error:
            try:
                self._list_more_peaks(job_id, env, turn)
            except (OSError, subprocess.SubprocessError):
                pass  # the review then uses CrystalX's own, shorter list
        self._finish(job_id, kind, error)

    def _keeping_python(self, folder: Path) -> Path:
        """A stand-in for Python that run_demo.sh can call, which starts keep_atoms.py for the elements step."""
        python, path = shlex.quote(self.settings.python), folder / "python-keep-atoms"
        path.write_text(f'''#!/bin/sh
if [ "$1 $2" = "-m crystalx_infer.pipelines.predict_heavy" ]; then
    shift 2
    exec {python} {shlex.quote(str(KEEP_ATOMS))} "$@"
fi
exec {python} "$@"
''')
        path.chmod(0o755)
        return path

    def _list_more_peaks(self, job_id: str, env: dict, turn: int) -> None:
        """If CrystalX deleted atoms, repeat its last refinement with a longer list of residual peaks.

        Only the new .res is kept. CrystalX's own files are not changed.
        """
        work, shelxl = self.work_dir(job_id), self.settings.program("shelxl")
        last = next((n for n in (FINAL, f"{CASE}_AIhydro")
                     if (work / f"{n}.res").exists() and (work / f"{n}.res").stat().st_size), None)
        if not deleted_atoms(work) or last is None or shelxl is None:
            return
        text, changed = re.subn(r"^PLAN\b.*$", f"PLAN {PEAKS_LISTED}", (work / f"{last}.ins").read_text(errors="replace"),
                                flags=re.MULTILINE)
        if not changed:
            return
        remaining = self.settings.timeout_s - (time.time() - self._read(job_id)["started"])
        with tempfile.TemporaryDirectory(dir=self.folder(job_id)) as temp:
            stem = Path(PEAKS).stem
            (Path(temp) / f"{stem}.ins").write_text(text)
            shutil.copyfile(work / f"{last}.hkl", Path(temp) / f"{stem}.hkl")
            process = subprocess.Popen([shelxl, stem], cwd=temp, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                                       pass_fds=(turn, self._held[job_id]))
            self._update(job_id, pid=process.pid)
            try:
                process.wait(timeout=max(remaining, 1))
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                return
            result = Path(temp) / PEAKS
            if process.returncode == 0 and result.exists() and result.stat().st_size:
                result.replace(work / PEAKS)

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
