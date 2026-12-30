"""Turn CrystalX output files into a short list of things a person should check.

The limits below are starting points chosen for this prototype. They have not been
calibrated against solved structures.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from .datasets import CASE

MIN_PROBABILITY = 0.90
MAX_R1 = 0.10
MAX_WR2 = 0.25
MAX_Q1 = 1.0  # e/A^3
MAX_ATOMS_LISTED = 40
PEAK_TABLE = "Distances to nearest atoms"
# SHELXL .lst: "Q1  1  x y z  sof U  height  0.82 C10  1.04 H10A ..."
PEAK = re.compile(r"^\s*Q\d+\s+\d+(?:\s+-?\d+\.\d+){5}\s+(\d+\.\d+)((?:\s+\d+\.\d+\s+[A-Z]\S*)+)\s*$", re.MULTILINE)
ALERT = re.compile(r"(\S*_ALERT_(\d)_([ABCG]))\s+(.*)")

# In trials with the published weights, most wrong elements scored close to 1.0.
SCORE_WARNING = ("Atoms not listed as uncertain can still be wrong, often with a score near 100%. "
                 "Check every C/N/O/F assignment against geometry and the expected formula.")

FINAL = f"{CASE}_AIhydroWeight"


def _json(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def _has_text(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0


def uncertain_elements(payload: dict) -> list[dict]:
    seen, rows = Counter(), []
    for atom in payload["atoms"]:
        symbol = atom["predicted_symbol"]
        seen[symbol] += 1  # same numbering as update_shelxt, so labels match the .res
        chosen = next((c["probability"] for c in atom["topk"] if c["symbol"] == symbol), None)
        if atom["coverage_adjusted"] or chosen is None or chosen < MIN_PROBABILITY:
            rows.append({
                "atom": f"{symbol}{seen[symbol]}",
                "assigned": symbol,
                "probability": None if chosen is None else round(chosen, 3),
                "candidates": {c["symbol"]: round(c["probability"], 3) for c in atom["topk"][:3]},
                "forced_to_match_formula": atom["coverage_adjusted"],
            })
    return sorted(rows, key=lambda row: row["probability"] or 0)


def uncertain_hydrogens(payload: dict) -> list[dict]:
    rows = []
    for atom in payload["atoms"]:
        count = atom["predicted_hydrogen_count"]
        chosen = next((c["probability"] for c in atom["topk"] if c["hydrogen_count"] == count), 0.0)
        if chosen < MIN_PROBABILITY:
            rows.append({
                "atom": atom["atom_name"], "assigned_h": count, "probability": round(chosen, 3),
                "candidates": {str(c["hydrogen_count"]): round(c["probability"], 3) for c in atom["topk"][:3]},
            })
    return sorted(rows, key=lambda row: row["probability"])


def checkcif_alerts(path: Path) -> dict | None:
    """Alerts by level, or None when PLATON left no report."""
    if not path.exists():
        return None
    alerts = {"A": [], "B": [], "C": [], "G": []}
    for line in path.read_text(errors="replace").splitlines():
        match = ALERT.search(line)
        if match:
            alerts[match[3]].append(f"{match[1]} {match[4].strip()}")
    return alerts


def large_peaks(path: Path) -> list[dict]:
    """Residual peaks above the limit, with the atoms SHELXL lists as nearest."""
    text = path.read_text(errors="replace") if path.exists() else ""
    rows = []
    for height, near in PEAK.findall(text.rpartition(PEAK_TABLE)[2]):
        if float(height) > MAX_Q1:
            words = near.split()
            rows.append({"height": float(height),
                         "nearest": [{"atom": a, "distance": float(d)} for d, a in zip(words[::2], words[1::2])][:3]})
    return rows


def build_review(work: Path, kind: str) -> dict:
    checks: list[str] = [SCORE_WARNING]
    heavy = _json(work / f"{CASE}_AI_topk.json")
    elements = uncertain_elements(heavy)
    review = {
        "atoms_predicted": len(heavy["atoms"]),
        "elements_predicted": dict(Counter(a["predicted_symbol"] for a in heavy["atoms"])),
        "uncertain_elements": elements[:MAX_ATOMS_LISTED],
        "uncertain_elements_total": len(elements),
    }
    if elements:
        checks.append(f"{len(elements)} element assignment(s) are below {MIN_PROBABILITY:.0%} or were forced to match the formula.")

    if kind == "heavy_only":
        checks.append("Elements only: no refinement, hydrogens or CheckCIF were run.")
        return {"needs_checking": checks, **review}

    hydro = _json(work / f"{CASE}_AIhydro_topk.json")
    if hydro is None:
        checks.append("No hydrogen confidence scores were written.")
    else:
        hydrogens = uncertain_hydrogens(hydro)
        review["uncertain_hydrogens"] = hydrogens[:MAX_ATOMS_LISTED]
        review["uncertain_hydrogens_total"] = len(hydrogens)
        if hydrogens:
            checks.append(f"{len(hydrogens)} hydrogen count(s) are below {MIN_PROBABILITY:.0%}.")
    summary = _json(work / f"{CASE}_AI_hydro_pred.json")
    if summary and not summary["pred_vs_hfix_match"]:
        checks.append(f"CrystalX predicted {summary['pred_h_total']} H but only {summary['hfix_total_h']} could be placed.")

    metrics = _json(work / f"{FINAL}FinalMetrics.json")
    review["formula"] = metrics["formula"]
    review["refinement"] = {key: metrics[key] for key in ("r1", "wr2", "goof", "q1")}
    for key, limit, name in (("r1", MAX_R1, "R1"), ("wr2", MAX_WR2, "wR2"), ("q1", MAX_Q1, "Largest residual peak")):
        if metrics[key] > limit:
            checks.append(f"{name} is {metrics[key]}, above {limit}.")

    # The .lst must come from the refinement the metrics describe.
    source = FINAL if _has_text(work / f"{FINAL}.res") else f"{CASE}_AIhydro"
    review["large_residual_peaks"] = large_peaks(work / f"{source}.lst")
    for peak in review["large_residual_peaks"]:
        near = ", ".join(f"{n['atom']} ({n['distance']:.2f} Å)" for n in peak["nearest"])
        checks.append(f"Residual peak of {peak['height']} e/Å³ near {near}. Check these atoms for disorder or a wrong element.")

    # write_final_outputs silently falls back to the earlier refinement.
    if not _has_text(work / f"{FINAL}.res"):
        checks.append("The last refinement failed: these results come from the refinement before it.")

    # prepare_weight_refine does the same when the refinement with hydrogens failed.
    if not _has_text(work / f"{CASE}_AIhydro.res"):
        checks.append("Refinement with hydrogens failed: hydrogens are missing from this structure.")

    alerts = checkcif_alerts(work / f"{FINAL}Final_checkcif.chk")
    review["checkcif"] = alerts
    if alerts is None:
        checks.append("PLATON wrote no CheckCIF report, so the structure has not been validated.")
    elif alerts["A"] or alerts["B"]:
        checks.append(f"CheckCIF: {len(alerts['A'])} level A and {len(alerts['B'])} level B alert(s).")

    # Without a report CrystalX calls every structure invalid, which means nothing.
    if alerts is not None and metrics.get("is_structure_valid") is False:
        checks.append(f"CrystalX's own structure check failed: {metrics.get('structure_mes', 'no reason given')}")

    codes = {alert.split("_ALERT_")[0].removeprefix("PLAT") for level in (alerts or {}).values() for alert in level}
    if codes & {"041", "043"}:
        checks.append("The .cif reports a formula or weight that does not match its atoms. "
                      "Correct UNIT and refine again before using its formula, weight or density.")

    others = sorted(p.name for p in work.glob(f"{CASE}_[b-z].res"))
    if others:
        checks.append(f"SHELXT found {len(others)} other solution(s); CrystalX used only the first. Check the space group.")
    checks.append("CrystalX does not model disorder.")
    return {"needs_checking": checks, **review}
