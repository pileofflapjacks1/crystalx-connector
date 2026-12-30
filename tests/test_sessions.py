"""Several connectors sharing one jobs folder, as separate processes."""

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from crystalx_connector.config import Settings
from crystalx_connector.jobs import JobStore

# A short stand-in pipeline: it notes when it starts and ends, and writes the expected result.
PIPELINE = """
import pathlib, sys, time
log = pathlib.Path.cwd().parent / "order.txt"
with log.open("a") as f: f.write("start\\n")
time.sleep(float(sys.argv[1]))
if sys.argv[2] == "ok": pathlib.Path("case_AIhydroWeightFinalMetrics.json").write_text("{}")
with log.open("a") as f: f.write("end\\n")
"""

# A connector that queues the named datasets, prints their job ids and stays open.
CONNECTOR = """
import json, sys, time
from pathlib import Path
from crystalx_connector.config import Settings
from crystalx_connector.jobs import JobStore
inbox, jobs, repo, timeout, command, *names = json.loads(sys.argv[1])
JobStore._command = lambda self, kind: command
store = JobStore(Settings(inbox=Path(inbox), jobs=Path(jobs), inference_repo=Path(repo), timeout_s=timeout))
print(json.dumps([store.submit_dataset(name)[0]["job_id"] for name in names]), flush=True)
time.sleep(300)
"""


@pytest.fixture
def settings(light_settings):
    """These sessions replace the pipeline with a stand-in, so CrystalX is not needed."""
    return light_settings


@pytest.fixture
def connector(settings):
    started = []

    def start(*names, seconds=3, result="ok", timeout=60):
        command = [sys.executable, "-c", PIPELINE, str(seconds), result]
        arguments = [str(settings.inbox), str(settings.jobs), str(settings.inference_repo), timeout, command, *names]
        process = subprocess.Popen([sys.executable, "-c", CONNECTOR, json.dumps(arguments)],
                                   stdout=subprocess.PIPE, text=True)
        started.append(process)
        process.job_ids = json.loads(process.stdout.readline())
        return process

    yield start
    for process in started:
        process.kill()
        process.wait()
        process.stdout.close()


def until(store, job_id, *states, limit=40):
    end = time.time() + limit
    while time.time() < end:
        job = store.get(job_id)
        if job["state"] in states:
            return job
        time.sleep(0.05)
    raise AssertionError(f"still {job}")


def close(process):
    process.send_signal(signal.SIGKILL)
    process.wait()


def test_another_session_leaves_a_running_job_alone(settings, add_dataset, connector):
    job_id, = connector(add_dataset()).job_ids
    store = JobStore(settings)
    until(store, job_id, "running")
    assert store.submit_dataset("run1/sample")[1] is False  # same data: the same job
    assert until(store, job_id, "done", "failed")["state"] == "done"


def test_closing_the_session_lets_the_running_job_finish(settings, add_dataset, connector):
    first = connector(add_dataset("a"), add_dataset("b"))
    running, queued = first.job_ids
    store = JobStore(settings)
    until(store, running, "running")
    while "pid" not in store.get(running):
        time.sleep(0.02)
    close(first)
    assert store.get(running)["state"] == "running"
    lost = store.get(queued)
    assert lost["state"] == "failed" and "before this job started" in lost["error"]
    assert until(store, running, "done", "failed")["state"] == "done"


def test_a_job_whose_pipeline_also_died_is_failed(settings, add_dataset, connector):
    first = connector(add_dataset(), seconds=30)
    job_id, = first.job_ids
    store = JobStore(settings)
    until(store, job_id, "running")
    while not (pid := store.get(job_id).get("pid")):
        time.sleep(0.02)
    close(first)
    os.killpg(pid, signal.SIGKILL)
    job = until(store, job_id, "failed", "done", limit=5)
    assert job["state"] == "failed" and "Run it again" in job["error"]


def test_only_one_job_runs_at_a_time_across_sessions(settings, add_dataset, connector):
    first = connector(add_dataset("a"), seconds=2)
    second = connector(add_dataset("b"), seconds=1)
    store = JobStore(settings)
    for process in (first, second):
        assert until(store, process.job_ids[0], "done", "failed")["state"] == "done"
    assert (settings.jobs / "order.txt").read_text().split() == ["start", "end"] * 2


def test_a_pipeline_left_behind_is_stopped_after_the_time_limit(settings, add_dataset, connector, monkeypatch):
    monkeypatch.setattr("crystalx_connector.jobs.ORPHAN_GRACE_S", 0)
    first = connector(add_dataset(), seconds=60, timeout=60)
    job_id, = first.job_ids
    store = JobStore(Settings(inbox=settings.inbox, jobs=settings.jobs, inference_repo=settings.inference_repo, timeout_s=2))
    until(store, job_id, "running")
    while "pid" not in store.get(job_id):
        time.sleep(0.02)
    close(first)
    job = until(store, job_id, "failed", "done", limit=10)
    assert job["state"] == "failed" and "time limit" in job["error"]
