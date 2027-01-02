"""Simulate the practice recording for docs/user-guide/inspector-tutorials.md.

15 minutes in HRV Logger format with three sections, two missed beats, two
extra beats, three premature beats and one stretch of movement noise.

Usage: uv run python scripts/make_tutorial_recording.py
"""

from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

OUT = Path(__file__).parents[1] / "docs" / "assets" / "tutorial"
START = datetime(2025, 3, 19, 10, 0, 0)
EVENTS = [
    (5, "rest_pre_start"),
    (300, "rest_pre_end"),
    (310, "music_start"),
    (600, "music_end"),
    (610, "rest_post_start"),
    (895, "rest_post_end"),
]


def simulate():
    rng = np.random.default_rng(5)
    rr, t, slow = [], 0.0, 0.0
    while t < 900:
        slow = 0.97 * slow + rng.normal(0, 4)
        music = 305 < t < 605
        value = (
            (760 if music else 850)
            + (18 if music else 38) * np.sin(2 * np.pi * 0.25 * t)
            + 15 * np.sin(2 * np.pi * 0.1 * t)
            + slow
            + rng.normal(0, 6)
        )
        if 480 < t < 505:  # movement
            value += rng.normal(0, 130)
        rr.append(value)
        t += value / 1000
    for i in (120, 900):  # missed beat: two intervals become one
        rr[i : i + 2] = [rr[i] + rr[i + 1]]
    for i in (220, 1000):  # extra beat: one interval becomes two
        rr[i : i + 1] = [rr[i] * 0.4, rr[i] * 0.6]
    for i in (60, 460, 1060):  # premature beat and compensatory pause
        shift = 0.3 * rr[i]
        rr[i], rr[i + 1] = rr[i] - shift, rr[i + 1] + shift
    return [round(v) for v in rr]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = "%Y-%m-%d %H:%M:%S +0000"
    lines, elapsed = ["date, rr, since start"], 0
    for rr in simulate():
        when = START + timedelta(milliseconds=elapsed)
        lines.append(f"{when.strftime(stamp)}, {rr}, {elapsed}")
        elapsed += rr
    name = "2025-03-19_{}_0001DEMO.csv"
    (OUT / name.format("RR")).write_text("\n".join(lines) + "\n", encoding="utf-8")
    lines = ["date, timestamp, annotation, manual"]
    for seconds, label in EVENTS:
        when = START + timedelta(seconds=seconds)
        lines.append(f"{when.strftime(stamp)}, {seconds:.6f}, {label}, 1")
    (OUT / name.format("Events")).write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
