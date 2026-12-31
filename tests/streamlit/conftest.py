"""Demo recordings for the app tests."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

DEMO = Path(__file__).resolve().parents[2] / "data" / "demo" / "hrv_logger"


@pytest.fixture
def copy_demo():
    """Copy the demo data and add known errors to participant 0001CTRL.

    The simulated recording has none itself. Every 150 beats there is a missed
    beat (one interval 1.9 times as long) or an ectopic beat (a short and a
    long interval).
    """

    def copy(target: Path) -> None:
        shutil.copytree(DEMO, target)
        (path,) = target.glob("*_RR_0001CTRL.csv")
        lines = path.read_text().splitlines()

        def scale(beat: int, factor: float) -> None:
            fields = lines[beat + 1].split(",")
            fields[1] = str(round(int(fields[1]) * factor))
            lines[beat + 1] = ",".join(fields)

        for n, beat in enumerate(range(100, len(lines) - 10, 150)):
            if n % 2:
                scale(beat, 1.9)
            else:
                scale(beat, 0.65)
                scale(beat + 1, 1.35)
        path.write_text("\n".join(lines) + "\n")

    return copy
