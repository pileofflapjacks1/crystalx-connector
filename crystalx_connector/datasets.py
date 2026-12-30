"""Find .ins/.hkl pairs in the inbox folder and prepare them for a run."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from pathlib import Path

CASE = "case"
REQUIRED_CARDS = ("CELL", "SFAC", "HKLF")


class UserError(ValueError):
    """A problem the person can fix; its text is safe to show in the chat."""


@dataclass(frozen=True)
class Dataset:
    id: str
    ins: Path
    hkl: Path
    age_s: float

    def digest(self) -> str:
        sha = hashlib.sha256()
        for path in (self.ins, self.hkl):
            sha.update(hashlib.sha256(path.read_bytes()).digest())
        return sha.hexdigest()


def scan(inbox: Path) -> dict[str, Dataset]:
    found = {}
    if not inbox.is_dir():
        return found
    root = inbox.resolve()
    for ins in sorted(inbox.rglob("*.ins")):
        hkl = ins.with_suffix(".hkl")
        if not (ins.is_file() and hkl.is_file()):
            continue
        # A link that leaves the inbox must not expose other files.
        if not all(path.resolve().is_relative_to(root) for path in (ins, hkl)):
            continue
        dataset_id = ins.relative_to(inbox).with_suffix("").as_posix()
        newest = max(ins.stat().st_mtime, hkl.stat().st_mtime)
        found[dataset_id] = Dataset(dataset_id, ins, hkl, time.time() - newest)
    return found


def clean_shelx_text(text: str) -> str:
    """Make a SHELX instruction file safe for the pipeline.

    SHELX reads other files through "+filename" lines, so those are refused.
    CrystalX's parsers look for words such as END or PLAN anywhere in a line, so a
    free-text title can break them: the title is replaced.
    """
    lines = []
    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("+"):
            raise UserError(f"Line {number} includes another file ('+' line), which is not allowed.")
        if line[:4].upper() == "TITL":
            line = f"TITL {CASE}"
        lines.append(line)
    cards = {line[:4].upper().rstrip() for line in lines}
    absent = [card for card in REQUIRED_CARDS if card not in cards]
    if absent:
        raise UserError("Not a usable SHELX file. Missing: " + ", ".join(absent))
    return "\n".join(lines) + "\n"
