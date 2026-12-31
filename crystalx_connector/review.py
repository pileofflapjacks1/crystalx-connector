"""Turn CrystalX output files into a short list of things a person should check.

The limits below are starting points chosen for this prototype. They have not been
calibrated against solved structures.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from itertools import product
from pathlib import Path
from statistics import median

from .datasets import CASE

MIN_PROBABILITY = 0.90
MAX_R1 = 0.10
MAX_WR2 = 0.25
MAX_Q1 = 1.0  # e/A^3
MAX_PEAK_DISTANCE = 0.3  # A, between a deleted atom and a residual peak
MAX_SPREAD = 8  # displacement of a kept atom, in medians of all atoms. Two false atoms had over 20, but a real one had 10.
MAX_ATOMS_LISTED = 40
PEAK_TABLE = "Distances to nearest atoms"
# SHELXL .lst: "Q1  1  x y z  sof U  height  0.82 C10  1.04 H10A ..."
PEAK = re.compile(r"^\s*Q\d+\s+\d+(?:\s+-?\d+\.\d+){5}\s+(\d+\.\d+)((?:\s+\d+\.\d+\s+[A-Z]\S*)+)\s*$", re.MULTILINE)
TRIMMED = re.compile(r"trim_tail=(\d+)")  # CrystalX's log line when it deletes SHELXT atoms
KEPT = re.compile(r"\] kept_atoms=(\d+)")  # logged by keep_atoms.py
# SHELXL .cif: "C1 C 0.1234(5) 0.2 0.3 0.045(2) Uani 1 1 d . . ."
CIF_ATOM = re.compile(r"^(\S+)\s+[A-Z][a-z]?(?:\s+-?[\d.]+(?:\(\d+\))?){3}\s+(-?[\d.]+)(?:\(\d+\))?\s+U(?:ani|iso)\s", re.MULTILINE)
HFIX_H = {"13": 1, "23": 2, "43": 1, "93": 2, "137": 3, "147": 1, "153": 1, "163": 1}  # H per atom for CrystalX's HFIX codes
# SHELX LATT number: lattice points per cell
CENTRING = {1: [(0, 0, 0)], 2: [(0, 0, 0), (.5, .5, .5)], 3: [(0, 0, 0), (2/3, 1/3, 1/3), (1/3, 2/3, 2/3)],
            4: [(0, 0, 0), (0, .5, .5), (.5, 0, .5), (.5, .5, 0)], 5: [(0, 0, 0), (0, .5, .5)],
            6: [(0, 0, 0), (.5, 0, .5)], 7: [(0, 0, 0), (.5, .5, 0)]}
SYMM_TERM = re.compile(r"([+-]?)(?:([XYZ])|(\d*\.?\d+)(?:/(\d+))?)")
RES_PEAK = re.compile(r"^Q\d+\s+\d+((?:\s+-?\d+\.\d+){3})(?:\s+-?\d+\.\d+){2}\s+(\d+\.\d+)", re.MULTILINE)
ALERT = re.compile(r"(\S*_ALERT_(\d)_([ABCG]))\s+(.*)")

# In trials with the published weights, most wrong elements scored close to 1.0.
SCORE_WARNING = ("Atoms not listed as uncertain can still be wrong, often with a score near 100%. "
                 "Check every C/N/O/F assignment against geometry and the expected formula.")

FINAL = f"{CASE}_AIhydroWeight"
PEAKS = f"{CASE}_peaks.res"  # written by jobs.py: the last refinement again, with more residual peaks listed


def _json(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def _has_text(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0


def _labels(payload: dict) -> list[str]:
    """Atom names in the refined structure, numbered the way update_shelxt does it."""
    seen, names = Counter(), []
    for atom in payload["atoms"]:
        seen[atom["predicted_symbol"]] += 1
        names.append(f"{atom['predicted_symbol']}{seen[atom['predicted_symbol']]}")
    return names


def uncertain_elements(payload: dict) -> list[dict]:
    rows = []
    for name, atom in zip(_labels(payload), payload["atoms"]):
        symbol = atom["predicted_symbol"]
        chosen = next((c["probability"] for c in atom["topk"] if c["symbol"] == symbol), None)
        if atom["coverage_adjusted"] or chosen is None or chosen < MIN_PROBABILITY:
            rows.append({
                "atom": name,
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


def _logged(work: Path, pattern: re.Pattern) -> int | None:
    """Sum of the numbers a pattern finds in the job's log, or None if it finds nothing."""
    for log in (work / "run.log", work.parent / "run.log"):
        if log.exists():
            numbers = pattern.findall(log.read_text(errors="replace"))
            return sum(map(int, numbers)) if numbers else None
    return None


def deleted_atoms(work: Path) -> int:
    """How many SHELXT atoms CrystalX dropped to make the count divide the cell contents."""
    return _logged(work, TRIMMED) or 0


def kept_atoms(payload: dict, kept: int, cif: str) -> list[dict]:
    """The atoms a normal run would have deleted, with their displacement relative to the median atom."""
    names = _labels(payload)
    sizes = {name.upper(): float(u) for name, u in CIF_ATOM.findall(cif)}
    known = [sizes[n.upper()] for n in names if n.upper() in sizes]
    typical = median(known) if known else 0
    return [{"atom": n, "relative_displacement": round(sizes[n.upper()] / typical, 1) if typical > 0 and n.upper() in sizes else None}
            for n in names[len(names) - kept:]]


def _cards(text: str) -> dict[str, list[list[str]]]:
    cards: dict[str, list[list[str]]] = {}
    for line in text.splitlines():
        words = line.split("!")[0].split()
        if words:
            cards.setdefault(words[0].upper(), []).append(words[1:])
        if words and words[0].upper() == "HKLF":
            break
    return cards


def _elements(cards: dict) -> list[str]:
    # "SFAC C H N" lists elements; "SFAC C 2.31 20.8 ..." gives one with its scattering factors.
    found = []
    for words in cards.get("SFAC", []):
        found += [w.capitalize() for w in words if w.isalpha()]
    return found


def _atom_rows(cards: dict) -> list[tuple[str, list[str]]]:
    """(name, [sfac, x, y, z, sof, ...]) for each atom, in file order."""
    elements = len(_elements(cards))
    # name sfac x y z sof U: only atoms have a whole number followed by decimal coordinates
    return [(card, row) for card, rows in cards.items() for row in rows
            if (card not in ("ZERR", "PLAN", "SIZE") and len(row) >= 5 and row[0].isdigit()
                and 1 <= int(row[0]) <= elements and all("." in w for w in row[1:5]))]


def supplied_cell(text: str) -> dict[str, float]:
    """Non-hydrogen atoms per unit cell according to SFAC and UNIT."""
    cards = _cards(text)
    counts = [float(w) for words in cards.get("UNIT", []) for w in words]
    names = _elements(cards)
    return {e: n for e, n in zip(names, counts) if e not in ("H", "D") and n} if len(names) == len(counts) else {}


def refined_cell(text: str) -> tuple[dict[str, float], int]:
    """Non-hydrogen atoms per unit cell from the atom list, and the number of general positions."""
    cards = _cards(text)
    lattice = int(cards["LATT"][0][0]) if "LATT" in cards else 1
    positions = (1 + len(cards.get("SYMM", []))) * len(CENTRING[abs(lattice)]) * (2 if lattice > 0 else 1)
    names, cell = _elements(cards), Counter()
    for _, row in _atom_rows(cards):
        if abs(float(row[4])) >= 15:
            return {}, positions  # occupancy tied to a free variable: not worth guessing
        cell[names[int(row[0]) - 1]] += float(row[4]) % 10 * positions  # 10.5 = half, fixed
    return {e: n for e, n in cell.items() if e not in ("H", "D")}, positions


def composition_mismatch(supplied_text: str, refined_text: str) -> str | None:
    """Describe a difference in non-hydrogen composition; a different Z alone is not one."""
    supplied, (refined, positions) = supplied_cell(supplied_text), refined_cell(refined_text)
    if not supplied or not refined:
        return None
    elements = sorted(set(supplied) | set(refined), key=lambda e: (e != "C", e))

    def same(scale: float) -> bool:
        return all(abs(supplied.get(e, 0) * scale - refined.get(e, 0)) <= positions / 4 for e in elements)

    if same(1) or same(sum(refined.values()) / sum(supplied.values())):
        return None
    zerr = _cards(supplied_text).get("ZERR")
    units = float(zerr[0][0]) if zerr and float(zerr[0][0]) > 0 else 1

    def show(cell: dict[str, float]) -> str:
        return " ".join(f"{e}{cell[e] / units:.3g}" for e in elements if cell.get(e))

    return f"supplied {show(supplied)}, found {show(refined)} per {'formula unit' if zerr else 'unit cell'}, without H"


def _images(cards: dict, point: list[float]) -> list[list[float]]:
    """Every symmetry copy of a fractional position, ignoring whole-cell shifts."""
    lattice = int(cards["LATT"][0][0]) if "LATT" in cards else 1
    images = []
    for operation in ["X,Y,Z"] + ["".join(words).upper() for words in cards.get("SYMM", [])]:
        moved = []
        for part in operation.split(","):
            total = 0.0
            for sign, axis, number, divisor in SYMM_TERM.findall(part):
                value = point["XYZ".index(axis)] if axis else float(number) / float(divisor or 1)
                total += -value if sign == "-" else value
            moved.append(total)
        for direction in (1, -1) if lattice > 0 else (1,):
            images += [[direction * m + s for m, s in zip(moved, shift)] for shift in CENTRING[abs(lattice)]]
    return images


def _distance(cards: dict, p: list[float], q: list[float]) -> float:
    """Shortest distance in A between p and any symmetry copy of q."""
    a, b, c, *angles = map(float, cards["CELL"][0][1:7])
    alpha, beta, gamma = (math.cos(math.radians(angle)) for angle in angles)
    shortest = math.inf
    for image in _images(cards, q):
        base = [i - j - round(i - j) for i, j in zip(image, p)]
        for shift in product((-1, 0, 1), repeat=3):
            x, y, z = (a * (base[0] + shift[0]), b * (base[1] + shift[1]), c * (base[2] + shift[2]))
            shortest = min(shortest, x * x + y * y + z * z + 2 * (y * z * alpha + x * z * beta + x * y * gamma))
    return math.sqrt(max(shortest, 0))


def peak_list_cut_off(refined_text: str) -> bool:
    """SHELXL lists a fixed number of peaks, highest first. True if large ones may have been left out."""
    heights = [float(height) for _, height in RES_PEAK.findall(refined_text)]
    return bool(heights) and min(heights) > MAX_Q1


def deleted_atom_peaks(found_text: str, refined_text: str, deleted: int) -> list[dict]:
    """For each atom CrystalX deleted, the large residual peak at its place, or None.

    CrystalX deletes from the end of SHELXT's list, so the last atoms are the deleted ones.
    """
    cards = _cards(found_text)
    atoms = _atom_rows(cards)
    if not 0 < deleted < len(atoms) or "CELL" not in cards:
        return []
    peaks = [([float(w) for w in xyz.split()], float(height)) for xyz, height in RES_PEAK.findall(refined_text)
             if float(height) > MAX_Q1]
    rows = []
    for name, row in atoms[-deleted:]:
        # 10.5 is 0.5 held fixed
        place = [v - math.copysign(10, v) if abs(v) > 5 else v for v in map(float, row[1:4])]
        near = min(((_distance(cards, place, xyz), height) for xyz, height in peaks), default=(math.inf, 0))
        found = near[0] <= MAX_PEAK_DISTANCE
        rows.append({"atom": name, "peak": near[1] if found else None, "distance": round(near[0], 2) if found else None})
    return rows


def dropped_elements(supplied_text: str, choices: list[str]) -> list[str]:
    """Elements in the input that CrystalX left out when it shared the atoms out by formula."""
    return [e for e in _elements(_cards(supplied_text)) if e not in ("H", "D") and e not in choices]


def unplaced_hydrogens(hydro: dict, instructions: str) -> list[dict]:
    """Atoms where the HFIX lines sent to SHELXL give fewer H than CrystalX predicted."""
    placed: Counter = Counter()
    for code, *atoms in _cards(instructions).get("HFIX", []):
        for atom in atoms:
            placed[atom.upper()] += HFIX_H.get(code, 0)
    return [{"atom": a["atom_name"], "predicted_h": a["predicted_hydrogen_count"], "placed_h": placed[a["atom_name"].upper()]}
            for a in hydro["atoms"] if a["predicted_hydrogen_count"] > placed[a["atom_name"].upper()]]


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


def compare_runs(review: dict, other: dict, other_id: str) -> str:
    """One line on how a run that kept all atoms fits next to the standard run on the same data."""
    kept, standard = (review, other) if "kept_atoms" in review else (other, review)
    new, old = kept["refinement"]["r1"], standard["refinement"]["r1"]
    line = f"R1 is {new} with all atoms kept and {old} in the standard run (other job: {other_id}). "
    if not kept["kept_atoms_total"]:
        return line + "No atoms were at stake, so the two runs should agree."
    if new < old:
        return line + "A clearly lower R1 suggests that the kept atoms are real, but any extra atoms lower it a little."
    return line + "Keeping the atoms did not improve the fit, so some of them may not be real."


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

    # The first refinement result that exists, latest first. Elements-only jobs have just the .ins.
    results = (f"{FINAL}.res", f"{CASE}_AIhydro.res", f"{CASE}_AI.ins")
    supplied = work / (f"{CASE}.res" if kind == "heavy_only" else f"{CASE}.ins")
    refined = next(work / name for name in results if _has_text(work / name))

    review["atoms_deleted"] = deleted_atoms(work)
    if review["atoms_deleted"]:
        message = (f"CrystalX deleted {review['atoms_deleted']} atom(s) that SHELXT had found, because the atom count did not "
                   "divide the cell contents. In trials nearly all such atoms were real.")
        solution = work / f"{CASE}_a.res"
        if kind != "heavy_only" and _has_text(solution):
            listed = (work / PEAKS if _has_text(work / PEAKS) else refined).read_text(errors="replace")
            places = deleted_atom_peaks(solution.read_text(errors="replace"), listed, review["atoms_deleted"])
            review["deleted_atom_peaks"] = places[:MAX_ATOMS_LISTED]
            real = [p for p in places if p["peak"]]
            if real:
                names = ", ".join(f"{p['atom']} ({p['peak']} e/Å³)" for p in real[:MAX_ATOMS_LISTED])
                more = f" and {len(real) - MAX_ATOMS_LISTED} more" if len(real) > MAX_ATOMS_LISTED else ""
                message += (f" The structure is probably incomplete. At {len(real)} of the {len(places)} place(s) a large residual "
                            f"peak is left, so these SHELXT atoms are probably real: {names}{more}.")
            elif places:
                message += " But no large residual peak is left at their places, so check whether anything is missing."
            if len(real) < len(places) and peak_list_cut_off(listed):
                message += " SHELXL's list of peaks was full, so there may be peaks at other places too."
        checks.append(message)

    kept = _logged(work, KEPT)
    if kept is not None:
        cif = work / f"{FINAL}.cif"
        atoms = kept_atoms(heavy, kept, cif.read_text(errors="replace") if cif.exists() else "")
        review["kept_atoms_total"], review["kept_atoms"] = kept, atoms[:MAX_ATOMS_LISTED]
        if not kept:
            checks.append("This run was told to keep all SHELXT atoms, but a normal run would not delete any here, so it makes no difference.")
        else:
            more = f" and {kept - MAX_ATOMS_LISTED} more" if kept > MAX_ATOMS_LISTED else ""
            checks.append(f"This is not a standard CrystalX run: it kept {kept} SHELXT atom(s) that CrystalX would delete: "
                          f"{', '.join(a['atom'] for a in atoms[:MAX_ATOMS_LISTED])}{more}. Most such atoms were real in trials, "
                          "but not all. Check that each makes chemical sense.")
            doubtful = [f"{a['atom']} ({a['relative_displacement']:g}x)" for a in atoms
                        if a["relative_displacement"] is not None and not 0 < a["relative_displacement"] <= MAX_SPREAD]
            if doubtful:
                checks.append("These kept atoms have displacement parameters far above the median or below zero: "
                              f"{', '.join(doubtful)}. They may not be real, or may have the wrong element.")

    choices = [e["symbol"] for e in heavy["candidate_elements"]]
    dropped = dropped_elements(supplied.read_text(errors="replace"), choices)
    review["elements_dropped"] = dropped
    if dropped:
        checks.append(f"CrystalX could not choose {', '.join(dropped)}, although the input file lists it: the share in the formula "
                      "was too small for the number of atoms. Any such atom has been given as another element.")
    checks.append(f"CrystalX could only choose from these elements: {', '.join(choices)}. "
                  "If any other element is present, it has been given as one of these.")
    mismatch = composition_mismatch(supplied.read_text(errors="replace"), refined.read_text(errors="replace"))
    if mismatch:
        checks.append(f"The composition differs from the formula in the input file: {mismatch}. "
                      "Either the formula or some elements are wrong, or atoms are missing or disordered.")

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
        instructions = work / f"{CASE}_AIhydro.ins"
        unplaced = unplaced_hydrogens(hydro, instructions.read_text(errors="replace")) if instructions.exists() else []
        review["unplaced_hydrogens"] = unplaced
        if unplaced:
            sites = ", ".join(f"{u['atom']} ({u['placed_h']} of {u['predicted_h']})" for u in unplaced[:MAX_ATOMS_LISTED])
            more = f" and {len(unplaced) - MAX_ATOMS_LISTED} more" if len(unplaced) > MAX_ATOMS_LISTED else ""
            checks.append(f"Hydrogens may be missing. CrystalX predicted H it could not place on: {sites}{more}. "
                          "Look for them in the difference map.")
    summary = _json(work / f"{CASE}_AI_hydro_pred.json")
    if summary and not summary["pred_vs_hfix_match"] and not review.get("unplaced_hydrogens"):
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
