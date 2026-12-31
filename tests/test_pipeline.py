"""Runs the real run_demo.sh and CrystalX code; only SHELX/PLATON are fakes."""

import dataclasses
import json
import subprocess
import time

import pytest

from conftest import INS
from crystalx_connector.jobs import JobStore
from crystalx_connector.review import SCORE_WARNING, build_review


def run(store, wait, dataset):
    job = wait(store, store.submit_dataset(dataset)[0]["job_id"])
    return job, store.work_dir(job["job_id"])


def test_full_run(store, add_dataset, wait):
    job, work = run(store, wait, add_dataset())
    assert job["state"] == "done", store.log_tail(job["job_id"])
    review = build_review(work, "full")
    assert review["atoms_predicted"] == 6
    assert SCORE_WARNING in review["needs_checking"]
    assert review["refinement"]["r1"] == 0.0412
    assert review["large_residual_peaks"] == []
    assert not (work / "case_peaks.res").exists()  # nothing was deleted
    assert len(review["checkcif"]["B"]) == 1 and len(review["checkcif"]["C"]) == 1
    # Labels in the review must exist in the structure that was refined.
    names = {line.split()[0] for line in (work / "case_AI.ins").read_text().splitlines() if line.split()}
    assert review["uncertain_elements"]  # weights are untrained
    assert {row["atom"] for row in review["uncertain_elements"]} <= names


@pytest.mark.parametrize("mode, message", [
    ("two_solutions", "other solution"),
    ("final_refine_fails", "last refinement failed"),
    ("hydro_refine_fails", "hydrogens are missing"),
    ("no_checkcif", "not been validated"),
    ("bad_fit", "R1 is 0.1534"),
    ("large_peak", "Residual peak of 1.31 e/Å³ near C3 (0.82 Å), H1 (1.04 Å), C4 (1.40 Å)."),
    ("wrong_cif_weight", "does not match its atoms"),
    ("large_peak", "own structure check failed"),
])
def test_review_flags_problems(store, add_dataset, wait, monkeypatch, mode, message):
    monkeypatch.setenv("FAKE_MODE", mode)
    job, work = run(store, wait, add_dataset())
    assert job["state"] == "done", store.log_tail(job["job_id"])
    assert any(message in check for check in build_review(work, "full")["needs_checking"])


@pytest.mark.parametrize("mode, peak", [("", 2.5), ("final_refine_fails", 2.5), ("peaks_fail", None)])
def test_more_peaks_are_listed_when_atoms_were_deleted(store, add_dataset, wait, monkeypatch, mode, peak):
    monkeypatch.setenv("FAKE_MODE", mode)
    ins = INS.replace("UNIT 8 14 2 2", "UNIT 6 14 2 2")  # 10 atoms per cell: CrystalX cuts 6 to 5
    job, work = run(store, wait, add_dataset(ins=ins))
    assert job["state"] == "done", store.log_tail(job["job_id"])
    review = build_review(work, "full")
    assert review["atoms_deleted"] == 1
    assert [(p["atom"], p["peak"]) for p in review["deleted_atom_peaks"]] == [("C006", peak)]
    assert (work / "case_peaks.res").exists() == bool(peak)
    assert "PLAN 20" in (work / "case_AIhydroWeight.ins").read_text()  # CrystalX's files are untouched
    assert not list(store.folder(job["job_id"]).glob("tmp*"))


def test_second_run_keeps_the_atoms(store, add_dataset, wait):
    name = add_dataset(ins=INS.replace("UNIT 8 14 2 2", "UNIT 6 14 2 2"))
    standard, _ = run(store, wait, name)
    assert store.other_run(standard) is None
    second, created = store.submit_dataset(name, keep_all_atoms=True)
    assert created and second["job_id"] != standard["job_id"]
    second = wait(store, second["job_id"])
    assert second["state"] == "done", store.log_tail(second["job_id"])
    review = build_review(store.work_dir(second["job_id"]), "full")
    assert (review["atoms_predicted"], review["atoms_deleted"], review["kept_atoms_total"]) == (6, 0, 1)
    assert any("not a standard CrystalX run" in check for check in review["needs_checking"])
    # Each kind of run is found again, and each points to the other.
    assert store.submit_dataset(name)[0]["job_id"] == standard["job_id"]
    assert store.submit_dataset(name, keep_all_atoms=True)[0]["job_id"] == second["job_id"]
    assert store.other_run(standard)["job_id"] == second["job_id"]
    assert store.other_run(second)["job_id"] == standard["job_id"]


def test_second_run_says_when_nothing_was_at_stake(store, add_dataset, wait):
    job = wait(store, store.submit_dataset(add_dataset(), keep_all_atoms=True)[0]["job_id"])
    review = build_review(store.work_dir(job["job_id"]), "full")
    assert review["kept_atoms_total"] == 0
    assert any("makes no difference" in check for check in review["needs_checking"])


def test_no_structure_verdict_without_checkcif(store, add_dataset, wait, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "no_checkcif")
    _, work = run(store, wait, add_dataset())
    assert not any("own structure check" in check for check in build_review(work, "full")["needs_checking"])


def test_timeout_kills_the_whole_run(settings, add_dataset, wait, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "hang")
    store = JobStore(dataclasses.replace(settings, timeout_s=2))
    job, _ = run(store, wait, add_dataset())
    assert job["state"] == "failed" and "time limit" in job["error"]
    time.sleep(0.3)
    pid = (store.folder(job["job_id"]) / "hang.pid").read_text()
    state = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True).stdout.strip()
    assert state == "" or state.startswith("Z")  # gone, or dead and waiting to be reaped


def test_elements_only(store, add_dataset, wait):
    from samples import RES
    job = wait(store, store.submit_res(RES, "x")["job_id"])
    assert job["state"] == "done", store.log_tail(job["job_id"])
    work = store.work_dir(job["job_id"])
    assert build_review(work, "heavy_only")["atoms_predicted"] == 6
    assert len(json.loads((work / "case_AI_topk.json").read_text())["atoms"]) == 6
