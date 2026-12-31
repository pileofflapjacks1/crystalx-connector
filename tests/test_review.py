"""Composition and deleted-atom checks, on small hand-written files."""

import pytest

from crystalx_connector.review import (compare_runs, composition_mismatch, deleted_atom_peaks, deleted_atoms,
                                       dropped_elements, kept_atoms, peak_list_cut_off, unplaced_hydrogens)

HEAD = "TITL x\nCELL 0.71 10 10 10 90 100 90\nZERR 4 0.001 0.001 0.001 0 0.01 0\nLATT 1\nSYMM -X,0.5+Y,0.5-Z\n"
SUPPLIED = HEAD + "SFAC C H N O\nUNIT 8 12 4 4\nTREF\nHKLF 4\nEND\n"  # C2 H3 N O, Z = 4


def refined(*atoms):
    return (HEAD + "SFAC O N C H\nUNIT 1 1 2 37\nPLAN 20\nFVAR 0.5\n"
            + "".join(f"{e}{i} {'ONCH'.index(e) + 1} 0.1 0.2 0.3 {sof} 0.03 0.04 =\n 0.05 0.0 0.0 0.0\n"
                      for i, (e, sof) in enumerate(atoms, 1))
            + "HKLF 4\nEND\nQ1 1 0.1 0.2 0.3 11.0 0.05 0.9\n")


FULL = "11.00000"
HALF = "10.50000"  # on a symmetry element


@pytest.mark.parametrize("atoms", [
    [("C", FULL), ("C", FULL), ("N", FULL), ("O", FULL), ("H", FULL)],
    [("C", FULL), ("C", HALF), ("C", HALF), ("N", FULL), ("O", FULL)],
    [("C", FULL), ("N", HALF), ("O", HALF)],  # half the contents: only Z differs
])
def test_same_composition(atoms):
    assert composition_mismatch(SUPPLIED, refined(*atoms)) is None


def test_changed_element_is_named():
    message = composition_mismatch(SUPPLIED, refined(("C", FULL), ("C", FULL), ("O", FULL), ("O", FULL)))
    assert message == "supplied C2 N1 O1, found C2 O2 per formula unit, without H"


def test_missing_atom_is_noticed():
    assert composition_mismatch(SUPPLIED, refined(("C", FULL), ("N", FULL), ("O", FULL)))


def test_unusable_unit_is_ignored():
    text = SUPPLIED.replace("UNIT 8 12 4 4", "UNIT 8 12")
    assert composition_mismatch(text, refined(("C", FULL))) is None


def test_refined_occupancies_are_not_guessed():
    assert composition_mismatch(SUPPLIED, refined(("C", "21.00000"), ("O", "-21.00000"))) is None


def test_deleted_atoms_are_read_from_the_log(tmp_path):
    work = tmp_path / "dated_case"
    work.mkdir()
    assert deleted_atoms(work) == 0
    (tmp_path / "run.log").write_text("[WARN] SHELXT pred divisibility adjust: pred_n=22, nonH_unit_total=160, "
                                      "trim_tail=2 -> pred_n=20\n[WARN] update_shelxt: trimmed tail atom rows=2 (pred_n=20)\n")
    assert deleted_atoms(work) == 2


def test_atoms_with_unplaced_hydrogens_are_named():
    hydro = {"atoms": [{"atom_name": name, "predicted_hydrogen_count": n}
                       for name, n in (("BA1", 0), ("O1", 2), ("O2", 1), ("C1", 3), ("C2", 2), ("N1", 1))]}
    lines = "HFIX 137 C1\nHFIX 13 C2\nHFIX 43 N1\nHKLF 4\nHFIX 147 O2\n"  # nothing after HKLF counts
    assert unplaced_hydrogens(hydro, lines) == [
        {"atom": "O1", "predicted_h": 2, "placed_h": 0},
        {"atom": "O2", "predicted_h": 1, "placed_h": 0},
        {"atom": "C2", "predicted_h": 2, "placed_h": 1},
    ]


def test_supplied_elements_that_could_not_be_chosen_are_named():
    text = SUPPLIED.replace("SFAC C H N O", "SFAC C H Cl I").replace("UNIT 8 12 4 4", "UNIT 18 10 4.22 1.78")
    assert dropped_elements(text, ["C", "Cl"]) == ["I"]
    assert dropped_elements(SUPPLIED, ["C", "N", "O"]) == []


def peaks(*rows):
    return "HKLF 4\nEND\n" + "".join(f"Q{i}    1  {x}  {y}  {z}  11.00000  0.05    {h}\n"
                                    for i, (x, y, z, h) in enumerate(rows, 1))


def found(*places, latt=1):
    return (HEAD.replace("LATT 1", f"LATT {latt}") + "SFAC C H N O\nUNIT 8 12 4 4\n"
            + "".join(f"C00{i}  1  {x}  {y}  {z}  11.00000  0.02  5.1\n" for i, (x, y, z) in enumerate(places, 1))
            + "HKLF 4\n")


def test_peaks_left_by_deleted_atoms_are_found():
    text = found(("0.10000", "0.10000", "0.10000"), ("0.30000", "0.20000", "0.40000"), ("0.70000", "0.60000", "0.20000"))
    left = peaks(("0.1000", "0.1000", "0.1000", 4.2),  # at the atom that was kept
                 ("0.3010", "0.2000", "0.4000", 3.5), ("0.7000", "0.6000", "0.2000", 0.9))  # the last is too small
    assert deleted_atom_peaks(text, left, 2) == [{"atom": "C002", "peak": 3.5, "distance": 0.01},
                                                 {"atom": "C003", "peak": None, "distance": None}]
    assert deleted_atom_peaks(text, left, 0) == deleted_atom_peaks(text, left, 3) == []


@pytest.mark.parametrize("latt, peak", [
    (1, ("-0.3000", "0.7000", "0.1000")),   # -X, 0.5+Y, 0.5-Z
    (1, ("0.7000", "-0.2000", "1.6000")),   # inversion and whole cells
    (7, ("0.8000", "0.7000", "0.4000")),    # C centring
])
def test_deleted_atoms_match_symmetry_copies(latt, peak):
    text = found(("0.10000", "0.10000", "0.10000"), ("10.30000", "0.20000", "0.40000"), latt=latt)
    assert deleted_atom_peaks(text, peaks((*peak, 2.0)), 1) == [{"atom": "C002", "peak": 2.0, "distance": 0.0}]


def test_centring_and_inversion_are_not_assumed():
    text = found(("0.10000", "0.10000", "0.10000"), ("0.30000", "0.20000", "0.40000"), latt=-1)
    left = peaks(("0.7000", "0.8000", "0.6000", 2.0), ("0.8000", "0.7000", "0.4000", 2.0))
    assert deleted_atom_peaks(text, left, 1)[0]["peak"] is None


def test_distance_in_a_skewed_cell():
    text = found(("0.10000", "0.10000", "0.10000"), ("0.00000", "0.00000", "0.00000"))
    left = peaks(("0.0200", "0.0000", "0.0200", 2.0))  # 2 * 0.2 * sin(50 deg) = 0.257 A across the 100 degree angle
    assert deleted_atom_peaks(text, left, 1)[0]["distance"] == pytest.approx(0.26)


def test_a_full_peak_list_is_noticed():
    assert peak_list_cut_off(peaks(("0.1000", "0.1000", "0.1000", 4.2), ("0.2000", "0.1000", "0.1000", 1.8)))
    assert not peak_list_cut_off(peaks(("0.1000", "0.1000", "0.1000", 4.2), ("0.2000", "0.1000", "0.1000", 0.8)))
    assert not peak_list_cut_off("HKLF 4\nEND\n")


def test_kept_atoms_are_named_with_their_displacement():
    payload = {"atoms": [{"predicted_symbol": s} for s in ("Cl", "C", "C", "O", "C")]}
    cif = ("CL1 Cl 0.1234(5) 0.2000(3) 0.500000 0.0500(12) Uani 1 1 d . . . . .\nC1 C 0.1 0.2 -0.3 0.0400(2) Uani 1 1 d . . .\n"
           "C2 C 0.1 0.2 0.3 0.05 Uiso 1 1 d . . .\nO1 O 1.1(2) 0.2 0.3 1.2(4) Uani 1 1 d . . .\nH1 H 0.1 0.2 0.3 9.9 Uiso 1 1 calc R . .\n")
    assert kept_atoms(payload, 2, cif) == [{"atom": "O1", "relative_displacement": 24.0},
                                           {"atom": "C3", "relative_displacement": None}]  # not in the .cif
    assert kept_atoms(payload, 0, cif) == []
    assert kept_atoms(payload, 1, "") == [{"atom": "C3", "relative_displacement": None}]


@pytest.mark.parametrize("r1, kept, message", [(0.03, 2, "atoms are real"), (0.32, 2, "may not be real"), (0.30, 0, "should agree")])
def test_the_two_runs_are_compared_the_same_way_round(r1, kept, message):
    second = {"kept_atoms": [], "kept_atoms_total": kept, "refinement": {"r1": r1}}
    standard = {"refinement": {"r1": 0.30}}
    for line in (compare_runs(second, standard, "x"), compare_runs(standard, second, "x")):
        assert line.startswith(f"R1 is {r1} with all atoms kept and 0.3 in the standard run") and message in line
