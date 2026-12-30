"""Composition and deleted-atom checks, on small hand-written files."""

import pytest

from crystalx_connector.review import composition_mismatch, deleted_atoms, dropped_elements, unplaced_hydrogens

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
