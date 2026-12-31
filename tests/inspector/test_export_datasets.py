"""What the BIDS and PRISM exports from the menu contain, and reading it back."""

from __future__ import annotations

import csv
import gzip
import json
import re

import numpy as np
import pytest

pytest.importorskip("pytestqt")
pytest.importorskip("pyqtgraph")

NAME = "2025-03-15_RR_0001CTRL.csv"
START = 1_742_034_000.0


@pytest.fixture(autouse=True)
def _isolated_settings(qapp, tmp_path, monkeypatch):
    from rrational.gui import persistence as gui_persistence
    from rrational.inspector import settings

    settings.enable_test_mode(tmp_path)
    monkeypatch.setattr(gui_persistence, "CONFIG_DIR", tmp_path / "gui_config")
    monkeypatch.setattr(
        gui_persistence, "SETTINGS_FILE", tmp_path / "gui_config" / "settings.yml"
    )


def _dataset():
    """1000 beats, 60 s of silence after beat 500, sections "Rest" and "Music"."""
    from rrational.inspector.data_loader import Dataset, InspectorData, SectionMeta

    rng = np.random.default_rng(1)
    v = np.round(850 + 40 * np.sin(np.arange(1000) / 3) + rng.normal(0, 15, 1000))
    t = START + np.concatenate([[0.0], np.cumsum(v[:-1])]) / 1000.0
    t[500:] += 60.0
    sections = [
        SectionMeta("Rest", float(t[0]), float(t[499]), 500),
        SectionMeta("Music", float(t[500]), float(t[-1]), 500),
    ]
    data = InspectorData(t=t, v=v, sections=sections, experimenter="Dr X")
    return Dataset(name=NAME, data=data, path=None)


@pytest.fixture
def window(qtbot, tmp_path):
    from rrational.inspector.main_window import MainWindow

    win = MainWindow()
    win.test_mode = True
    win._test_bids_dir = win._test_prism_dir = tmp_path / "study"
    qtbot.addWidget(win)
    win.add_dataset(_dataset())
    win.set_active_dataset(0)
    return win


def _prism_row(window) -> dict:
    window._prism_export_act.trigger()
    with window._latest_prism_paths.tsv.open(encoding="utf-8") as f:
        return next(csv.DictReader(f, delimiter="\t"))


def test_bids_export_is_a_dataset(window, tmp_path):
    window._bids_export_act.trigger()
    root = tmp_path / "study"
    folder = root / "sub-0001CTRL" / "beh"
    assert window._latest_bids_paths.tsv_gz.parent == folder
    description = json.loads((root / "dataset_description.json").read_text())
    assert description["Name"] and description["BIDSVersion"]
    assert (root / "participants.tsv").read_text() == "participant_id\nsub-0001CTRL\n"


def test_bids_export_does_not_reveal_the_date_or_names(window):
    window._bids_export_act.trigger()
    paths = window._latest_bids_paths
    text = paths.json.read_text() + paths.json.name
    assert "2025" not in text and "17420" not in text and "Dr X" not in text
    # Neither does the gzip header: no file name, no time.
    header = paths.tsv_gz.read_bytes()[:10]
    assert header[3] == 0 and header[4:8] == b"\0\0\0\0"


def test_existing_dataset_files_are_kept(tmp_path):
    from rrational.inspector.bids_dataset import ensure_dataset

    (tmp_path / "dataset_description.json").write_text('{"Name": "Mine"}')
    (tmp_path / "participants.tsv").write_text("age\tparticipant_id\n30\tsub-01")
    ensure_dataset(tmp_path, "02", "Other")
    ensure_dataset(tmp_path, "02", "Other")
    assert (tmp_path / "dataset_description.json").read_text() == '{"Name": "Mine"}'
    assert (tmp_path / "participants.tsv").read_text() == (
        "age\tparticipant_id\n30\tsub-01\nn/a\tsub-02\n"
    )


def test_new_participant_list_names_every_subject(tmp_path):
    from rrational.inspector.bids_dataset import ensure_dataset

    (tmp_path / "sub-01").mkdir()
    ensure_dataset(tmp_path, "02", "Study")
    listed = (tmp_path / "participants.tsv").read_text().split()
    assert listed == ["participant_id", "sub-01", "sub-02"]


def test_dataset_is_found_from_a_folder_inside_it(tmp_path):
    from rrational.inspector.bids_dataset import find_dataset_root

    inside = tmp_path / "sub-01" / "beh"
    inside.mkdir(parents=True)
    assert find_dataset_root(inside) == inside
    (tmp_path / "dataset_description.json").write_text("{}")
    assert find_dataset_root(inside) == tmp_path


def test_open_folder_reads_the_export_back(window, tmp_path):
    """Beat times survive, also across a gap in the recording."""
    window._bids_export_act.trigger()
    window.open_folder(tmp_path / "study")
    assert len(window._datasets) == 2
    before, after = (ds.data for ds in window._datasets)
    assert np.allclose(after.t - after.t[0], before.t - before.t[0], atol=2e-3)
    assert np.array_equal(after.v, before.v)


def test_open_folder_leaves_pulse_signals_alone(window, tmp_path):
    """Physio files of other labs hold a sampled signal, not RR intervals."""
    folder = tmp_path / "other" / "sub-01" / "func"
    folder.mkdir(parents=True)
    (tmp_path / "other" / "participants.tsv").write_text("participant_id\nsub-01\n")
    stem = "sub-01_task-rest_recording-cardiac_physio"
    with gzip.open(folder / f"{stem}.tsv.gz", "wt") as f:
        f.write("34\n44\n23\n")
    sidecar = {"SamplingFrequency": 100.0, "StartTime": 0, "Columns": ["cardiac"]}
    (folder / f"{stem}.json").write_text(json.dumps(sidecar))
    window.open_folder(tmp_path / "other")
    assert len(window._datasets) == 1


def test_older_export_still_gets_its_date(tmp_path):
    from rrational.io.generic_rr import load_generic_rr

    path = tmp_path / "sub-01_task-rest_recording-cardiac_physio.tsv.gz"
    with gzip.open(path, "wt") as f:
        f.write("800\n820\n")
    path.with_name(path.name.replace(".tsv.gz", ".json")).write_text(
        json.dumps({"StartTime": START, "Columns": ["cardiac"]})
    )
    beats = load_generic_rr(path).rr_intervals
    assert [b.timestamp.timestamp() - START for b in beats] == pytest.approx([0, 0.8])


def test_prism_metrics_are_those_of_the_analysis_tab(window):
    """One section, without the excluded beats, and all columns filled."""
    from rrational.inspector.tabs.analysis_tab import _slice_section
    from rrational.inspector.plot_widget import ExclusionZone

    data = window._data
    zone = ExclusionZone(start_t=float(data.t[100]), end_t=float(data.t[149]))
    window._browse_tab._plot._exclusion_zones = [zone]
    row = _prism_row(window)
    rr = _slice_section(data, "Rest", exclusions=[zone])
    assert len(rr) == 450
    assert int(row["n_beats"]) == 450
    assert float(row["duration_s"]) == pytest.approx(rr.sum() / 1000)
    assert float(row["mean_nn_ms"]) == pytest.approx(rr.mean(), rel=1e-4)
    assert float(row["rmssd_ms"]) == pytest.approx(
        np.sqrt(np.mean(np.diff(rr) ** 2)), rel=1e-4
    )
    assert "n/a" not in row.values()


def test_prism_metrics_use_corrected_values_when_switched_on(window):
    ds = window._datasets[0]
    ds.corrected_v = ds.data.v + 100
    before = float(_prism_row(window)["mean_nn_ms"])
    ds.use_corrected = True
    assert float(_prism_row(window)["mean_nn_ms"]) == pytest.approx(before + 100)
    sidecar = json.loads(window._latest_prism_paths.json.read_text())
    assert "section 'Rest'" in sidecar["Study"]["Description"]
    assert "correction: on" in sidecar["Study"]["Description"]


def test_prism_sidecar_follows_the_schema(window):
    """The rules of biometrics.schema.json (PRISM 1.1.5) for these fields."""
    window._prism_export_act.trigger()
    paths = window._latest_prism_paths
    sidecar = json.loads(paths.json.read_text())
    assert paths.tsv.parent.name == "biometrics"
    assert re.fullmatch("[a-zA-Z0-9]*", sidecar["Study"]["BiometricName"])
    columns = paths.tsv.read_text().splitlines()[0].split("\t")
    for column in columns:
        assert sidecar[column]["Description"] and sidecar[column]["Units"]
        assert sidecar[column]["DataType"] in ("string", "integer", "float")


def test_dialog_task_follows_the_section_and_checks_labels(qtbot):
    from qtpy.QtWidgets import QDialogButtonBox

    from rrational.inspector.export_dialog import ExportLabelsDialog

    dlg = ExportLabelsDialog("x", "01", sections=["recording", "Music 1"])
    qtbot.addWidget(dlg)
    ok = dlg._buttons.button(QDialogButtonBox.StandardButton.Ok)
    assert dlg.task() == "rest" and ok.isEnabled()
    dlg._section.setCurrentIndex(1)
    assert dlg.task() == "Music1" and dlg.section() == "Music 1"
    dlg._session.setText("pre-1")
    assert not ok.isEnabled()
    dlg._session.setText("pre")
    assert ok.isEnabled() and dlg.session() == "pre"


def test_poincare_metrics_match_neurokit():
    """SD1 and SD2 alone take the short way, with the same result."""
    from rrational.analysis.hrv_compute import calculate_hrv_metrics

    rr = _dataset().data.v[:300].tolist()
    wanted = ["SD1", "SD2", "SD1SD2"]
    short = calculate_hrv_metrics(rr, selected_metrics=wanted, use_windows=False)[0]
    # ApEn makes it go through nk.hrv_nonlinear.
    full = calculate_hrv_metrics(
        rr, selected_metrics=[*wanted, "ApEn"], use_windows=False
    )[0]
    assert full["ApEn"] is not None
    for name in wanted:
        assert short[name] == pytest.approx(full[name], rel=1e-9)
