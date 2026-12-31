"""The files around a recording that turn a folder into a BIDS dataset.

A BIDS (and PRISM) dataset needs ``dataset_description.json`` at its top and
lists its subjects in ``participants.tsv``. Files that are already there are
kept; only a missing subject is added.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

BIDS_VERSION = "1.11.1"


def find_dataset_root(folder: Path) -> Path:
    """Return the dataset ``folder`` lies in, or ``folder`` for a new one."""
    folder = Path(folder)
    for candidate in (folder, *folder.parents):
        if (candidate / "dataset_description.json").is_file():
            return candidate
    return folder


def ensure_dataset(root: Path, participant_id: str, name: str) -> None:
    """Write the dataset files that are missing and list the participant."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    description = root / "dataset_description.json"
    if not description.exists():
        from rrational import __version__

        content = {
            "Name": name,
            "BIDSVersion": BIDS_VERSION,
            "DatasetType": "raw",
            "GeneratedBy": [{"Name": "RRational", "Version": __version__}],
        }
        description.write_text(
            json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    _list_participant(root, f"sub-{participant_id}")


def _list_participant(root: Path, subject: str) -> None:
    path = root / "participants.tsv"
    if not path.exists():
        # Every subject folder has to be listed, not only the new one.
        subjects = {p.name for p in root.glob("sub-*") if p.is_dir()} | {subject}
        path.write_text(
            "\n".join(["participant_id", *sorted(subjects)]) + "\n", encoding="utf-8"
        )
        return
    text = path.read_text(encoding="utf-8-sig")
    rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
    if not rows or "participant_id" not in rows[0]:
        raise ValueError(f"{path} has no participant_id column.")
    column = rows[0].index("participant_id")
    if any(len(row) > column and row[column] == subject for row in rows[1:]):
        return
    new = ["n/a"] * len(rows[0])
    new[column] = subject
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write(("" if text.endswith("\n") else "\n") + "\t".join(new) + "\n")


def hide_from_bids_validator(root: Path, pattern: str) -> None:
    """Add ``pattern`` to ``.bidsignore`` (for folders BIDS does not know)."""
    path = Path(root) / ".bidsignore"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if pattern in text.splitlines():
        return
    if text and not text.endswith("\n"):
        text += "\n"
    path.write_text(text + pattern + "\n", encoding="utf-8")
