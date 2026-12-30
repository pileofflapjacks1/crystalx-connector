"""Stand-ins for SHELXT, SHELXL and PLATON, which are licensed separately.

They copy the file formats, not the science. FAKE_MODE picks a failure to imitate.
"""

import os
import sys
import time
from pathlib import Path

ATOMS = [  # name, sfac, x, y, z
    ("O001", 4, 0.10, 0.10, 0.10), ("N002", 3, 0.24, 0.10, 0.10), ("C003", 1, 0.31, 0.22, 0.10),
    ("C004", 1, 0.45, 0.22, 0.12), ("C005", 1, 0.52, 0.34, 0.12), ("C006", 1, 0.45, 0.46, 0.10),
]


def shelxt(prefix):
    if MODE == "hang":
        Path("hang.pid").write_text(str(os.getpid()))
        time.sleep(600)
    head = [line for line in Path(prefix + ".ins").read_text().splitlines()
            if line[:4] in ("TITL", "CELL", "ZERR", "LATT", "SFAC", "UNIT")]
    rows = [f"{n} {s} {x} {y} {z} 11.0 0.05 9.0" for n, s, x, y, z in ATOMS]
    text = "\n".join(head + ["L.S. 4", "BOND", "LIST 6", "FMAP 2", "PLAN 20"] + rows + ["HKLF 4", "END", ""])
    for letter in "ab" if MODE == "two_solutions" else "a":
        Path(f"{prefix}_{letter}.res").write_text(text)
        Path(f"{prefix}_{letter}.hkl").write_text(Path(prefix + ".hkl").read_text())


def shelxl(prefix):
    if (MODE == "final_refine_fails" and prefix.endswith("Weight")) or (
            MODE == "hydro_refine_fails" and prefix.endswith("hydro")):
        Path(prefix + ".res").write_text("")
        return
    head, atoms, hfix = [], [], []
    for line in Path(prefix + ".ins").read_text().split("\nHKLF")[0].splitlines():
        words = line.split()
        if not words or words[0] in ("ANIS", "WGHT", "FVAR", "ACTA", "CONF", "HTAB"):
            continue
        if words[0] == "HFIX":
            hfix += words[2:]
        elif len(words) >= 7 and words[1].isdigit() and words[0] not in ("CELL", "ZERR", "UNIT"):
            atoms.append(line)
        else:
            head.append(line)
    for number, _ in enumerate(hfix, start=1):
        atoms.append(f"H{number} 5 0.{number} 0.5 0.5 11.0 0.05")
    r1 = "0.1534" if MODE == "bad_fit" else "0.0412"
    Path(prefix + ".res").write_text("\n".join(
        head + ["WGHT 0.1", "FVAR 1.0"] + atoms + ["HKLF 4", "REM  case in P-1",
        "REM wR2 = 0.1101, GooF = S = 1.050, Restrained GooF = 1.050 for all data",
        f"REM R1 = {r1} for 900 Fo > 4sig(Fo) and 0.06 for all 1000 data", "END", "WGHT 0.05 0.1",
        "Q1 1 0.1 0.2 0.3 11.0 0.05 0.31", ""]))
    names = [line.split()[0] for line in atoms]
    Path(prefix + ".lst").write_text("connectivity table\n" + "\n".join(
        f"{a} - {b}" for a, b in zip(names, names[1:] + names[:1])) + "\nReflections\n")
    Path(prefix + ".cif").write_text("data_case\n")


def platon(_, cif):
    if MODE != "no_checkcif":
        Path(cif).with_suffix(".chk").write_text(
            "#====\nPLAT029_ALERT_3_B _diffrn_measured_fraction_theta_full value Low . 0.95 Why?\n"
            "PLAT911_ALERT_3_C Missing FCF Refl Between Thmin & STh/L= 0.600 5 Report\n")


MODE = os.environ.get("FAKE_MODE", "")
{"shelxt": shelxt, "shelxl": shelxl, "platon": platon}[Path(sys.argv[0]).name](*sys.argv[1:])
