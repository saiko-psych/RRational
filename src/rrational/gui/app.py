"""Streamlit-based GUI for RRational - HRV Analysis Toolkit."""

from __future__ import annotations

import streamlit as st
from pathlib import Path
import time

from rrational import __version__
from rrational.cleaning.rr import CleaningConfig
from rrational.io import DEFAULT_ID_PATTERN
from rrational.gui.persistence import (
    load_groups,
    save_events,
    load_events,
    load_sections,
    load_participants,
    load_event_sequences,
    save_event_sequences,
    load_condition_labels,
    load_settings,
    save_settings,
    DEFAULT_SETTINGS,
    migrate_legacy_config,
)
from rrational.gui.help_text import (
    ARTIFACT_CORRECTION_HELP,
    VNS_DATA_HELP,
)
from rrational.gui.shared import (
    create_gui_normalizer,
    save_participant_data,
    update_normalizer,
    show_toast,
    auto_save_config,
    DEFAULT_CANONICAL_EVENTS,
    get_neurokit,
    cached_load_hrv_logger_preview,
    cached_load_participants,
    cached_discover_recordings,
    cached_load_recording,
    cached_load_vns_recording,
    cached_clean_rr_intervals,
    cached_quality_analysis,
    cached_get_plot_data,
)


# Normalize timestamps for safe comparison (returns None for invalid, unlike
# section_validation._normalize_timestamp which returns datetime.min)
def _normalize_ts(ts):
    """Normalize a timestamp to naive datetime for safe comparison."""
    if ts is None:
        return None
    if isinstance(ts, str):
        from datetime import datetime

        try:
            ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    if hasattr(ts, "tzinfo") and ts.tzinfo is not None:
        ts = ts.replace(tzinfo=None)
    return ts


# Lazy import for pandas (saves startup time)
_pd = None


def get_pandas():
    """Lazily import pandas to speed up app startup."""
    global _pd
    if _pd is None:
        import pandas as pd

        _pd = pd
    return _pd


# Lazy imports for tab modules
_render_setup_tab = None
_render_data_tab = None
_render_analysis_tab = None


def _get_render_setup_tab():
    """Lazily import setup tab."""
    global _render_setup_tab
    if _render_setup_tab is None:
        from rrational.gui.tabs.setup import render_setup_tab

        _render_setup_tab = render_setup_tab
    return _render_setup_tab


def _get_render_data_tab():
    """Lazily import data tab."""
    global _render_data_tab
    if _render_data_tab is None:
        from rrational.gui.tabs.data import render_data_tab

        _render_data_tab = render_data_tab
    return _render_data_tab


def _get_render_analysis_tab():
    """Lazily import analysis tab."""
    global _render_analysis_tab
    if _render_analysis_tab is None:
        from rrational.gui.tabs.analysis import render_analysis_tab

        _render_analysis_tab = render_analysis_tab
    return _render_analysis_tab


# Parse command line arguments (passed via: streamlit run app.py -- --test-mode)
import sys  # noqa: E402

TEST_MODE = "--test-mode" in sys.argv or "--test" in sys.argv

# Lazy import for plotly (get_neurokit/get_matplotlib imported from shared) (saves ~0.12s on startup)
PLOTLY_AVAILABLE = True
_go = None
_plotly_events = None


def get_plotly():
    """Lazily import plotly to speed up app startup."""
    global _go, _plotly_events, PLOTLY_AVAILABLE
    if _go is None:
        try:
            import plotly.graph_objects as go
            from streamlit_plotly_events import plotly_events

            _go = go
            _plotly_events = plotly_events
        except ImportError:
            PLOTLY_AVAILABLE = False
            _go = None
            _plotly_events = None
    return _go, _plotly_events


from rrational.gui.theme import (  # noqa: E402
    get_current_theme_colors,
    get_plot_colors,
    apply_custom_css,
)


# Page configuration - load favicon
_favicon_path = Path(__file__).parent / "assets" / "favicon.svg"
_favicon = _favicon_path.read_text() if _favicon_path.exists() else "R"

st.set_page_config(
    page_title="RRational" + (" [TEST MODE]" if TEST_MODE else ""),
    page_icon=_favicon,
    layout="wide",
)

# Migrate legacy config from ~/.music_hrv to ~/.rrational (v0.7.0 rename)
# This runs once per session and migrates if legacy has more data than current
if "legacy_migration_done" not in st.session_state:
    if migrate_legacy_config():
        # Streamlit 1.51+ rejects the string "info" — emoji shortcodes
        # or :material/info: are the supported icon forms now.
        st.toast("Migrated settings from previous version", icon=":material/info:")
        # Clear session state keys so migrated data will be loaded fresh
        for key in [
            "groups",
            "all_events",
            "sections",
            "event_sequences",
            "playlist_groups",
        ]:
            if key in st.session_state:
                del st.session_state[key]
    st.session_state.legacy_migration_done = True

# Project management session state
if "current_project" not in st.session_state:
    st.session_state.current_project = None  # Path to current project or None
if "project_manager" not in st.session_state:
    st.session_state.project_manager = None  # ProjectManager instance
if "show_welcome" not in st.session_state:
    st.session_state.show_welcome = True  # Show welcome screen on first load


# Apply CSS styling (theme colors handled by Streamlit natively)
apply_custom_css()

# Restore session state from query params (after theme switch)
# Check for restore_participant param and apply it
if "restore_participant" in st.query_params:
    _restore_id = st.query_params["restore_participant"]
    if _restore_id:
        st.session_state["selected_participant"] = _restore_id
    # Clear the query param to clean up the URL
    del st.query_params["restore_participant"]


# Initialize session state with persistent storage
# Load app settings first (used for defaults below)
if "app_settings" not in st.session_state:
    st.session_state.app_settings = load_settings()

# Sync dark/light theme from the URL query param (the JS toggle writes
# it via history.replaceState alongside localStorage). Without this
# bridge get_current_theme_colors() always reads "light" and the
# Plotly plots render with white backgrounds in dark mode.
_url_theme = st.query_params.get("theme")
if _url_theme in ("dark", "light"):
    st.session_state.app_settings["theme"] = _url_theme

if "data_dir" not in st.session_state:
    if TEST_MODE:
        # In test mode, auto-load demo data for faster testing
        demo_path = (
            Path(__file__).parent.parent.parent.parent / "data" / "demo" / "hrv_logger"
        )
        if demo_path.exists():
            st.session_state.data_dir = str(demo_path)
        else:
            st.session_state.data_dir = None
    else:
        # Use saved default folder, or None to use file picker
        saved_folder = st.session_state.app_settings.get("data_folder", "")
        st.session_state.data_dir = saved_folder if saved_folder else None
if "summaries" not in st.session_state:
    st.session_state.summaries = []
    # Auto-load is deferred until after all_events is initialized (see below)
if "participant_events" not in st.session_state:
    st.session_state.participant_events = {}
if "id_pattern" not in st.session_state:
    st.session_state.id_pattern = DEFAULT_ID_PATTERN
if "participant_randomizations" not in st.session_state:
    st.session_state.participant_randomizations = {}
if "randomization_labels" not in st.session_state:
    st.session_state.randomization_labels = {}
# Device/recording metadata
if "participant_devices" not in st.session_state:
    st.session_state.participant_devices = {}  # {pid: {"device": "...", "sampling_rate": N}}
if "default_device_settings" not in st.session_state:
    st.session_state.default_device_settings = {
        "recording_app": "HRV Logger",
        "device": "Polar H10",
        "sampling_rate": 1000,  # Hz - Polar H10 native rate
    }
# Condition labels (e.g., condition_a -> "Treatment Alpha")
# Skip loading in demo mode - use empty defaults
if "condition_labels" not in st.session_state:
    _is_demo = st.session_state.get("demo_mode", False)
    loaded_cond_labels = None if _is_demo else load_condition_labels()
    st.session_state.condition_labels = loaded_cond_labels if loaded_cond_labels else {}
# Migrate legacy session state keys
if "music_labels" in st.session_state and "condition_labels" not in st.session_state:
    st.session_state.condition_labels = st.session_state.music_labels
# Load event sequences at startup (defines valid randomization options)
if "event_sequences" not in st.session_state:
    _is_demo = st.session_state.get("demo_mode", False)
    loaded_sequences = None if _is_demo else load_event_sequences()
    if loaded_sequences:
        st.session_state.event_sequences = loaded_sequences
    else:
        st.session_state.event_sequences = {}
# Migrate legacy session state keys
if "playlist_groups" in st.session_state and "event_sequences" not in st.session_state:
    st.session_state.event_sequences = st.session_state.playlist_groups
# Note: normalizer will be created after all_events is loaded
if "cleaning_config" not in st.session_state:
    st.session_state.cleaning_config = CleaningConfig()

# Load persisted groups and events (use project path if available)
# SKIP loading persisted config in demo mode - use fresh defaults
_project_path = st.session_state.get("current_project")
_is_demo_mode = st.session_state.get("demo_mode", False)

if "groups" not in st.session_state:
    loaded_groups = None if _is_demo_mode else load_groups(_project_path)
    if not loaded_groups:
        # Initialize Default Group with canonical events
        st.session_state.groups = {
            "Default": {
                "label": "Default Group",
                "expected_events": DEFAULT_CANONICAL_EVENTS.copy(),
                "selected_sections": [],  # ISSUE 7: Add sections selection
            }
        }
    else:
        # Ensure all groups have selected_sections field
        for group_name, group_data in loaded_groups.items():
            if "selected_sections" not in group_data:
                group_data["selected_sections"] = []
        st.session_state.groups = loaded_groups

if "all_events" not in st.session_state:
    loaded_events = None if _is_demo_mode else load_events(_project_path)
    if not loaded_events:
        st.session_state.all_events = DEFAULT_CANONICAL_EVENTS.copy()
    else:
        st.session_state.all_events = loaded_events

# Initialize sections at startup (so Analysis tab can use them before Setup is visited)
if "sections" not in st.session_state:
    loaded_sections = None if _is_demo_mode else load_sections(_project_path)
    if not loaded_sections:
        # Default sections - start_events/end_events are lists (any of these events can start/end the section)
        st.session_state.sections = {
            "rest_pre": {
                "label": "Pre-Rest",
                "description": "Baseline rest period",
                "start_events": ["rest_pre_start"],
                "end_events": ["rest_pre_end"],
            },
            "measurement": {
                "label": "Measurement",
                "description": "Main measurement period",
                "start_events": ["measurement_start"],
                "end_events": ["measurement_end"],
            },
            "pause": {
                "label": "Pause",
                "description": "Break between blocks",
                "start_events": ["pause_start"],
                "end_events": ["pause_end"],
            },
            "rest_post": {
                "label": "Post-Rest",
                "description": "Post-measurement rest",
                "start_events": ["rest_post_start"],
                "end_events": ["rest_post_end"],
            },
        }
    else:
        # Migrate old format (start_event/end_event) to new format (start_events/end_events)
        for section_data in loaded_sections.values():
            if "start_event" in section_data and "start_events" not in section_data:
                section_data["start_events"] = [section_data.pop("start_event")]
            if "end_event" in section_data and "end_events" not in section_data:
                section_data["end_events"] = [section_data.pop("end_event")]
        st.session_state.sections = loaded_sections

# Create normalizer from GUI events - only recreate when events change
_events_hash = hash(
    frozenset((k, tuple(v)) for k, v in st.session_state.all_events.items())
)
if (
    "normalizer" not in st.session_state
    or st.session_state.get("_events_hash") != _events_hash
):
    st.session_state.normalizer = create_gui_normalizer(st.session_state.all_events)
    st.session_state._events_hash = _events_hash

# Auto-load data if enabled (AFTER all_events is initialized for proper event normalization)
# This runs only once when summaries list is empty and auto-load is enabled
if not st.session_state.summaries:
    auto_load_enabled = st.session_state.app_settings.get("auto_load", False)
    should_auto_load = (TEST_MODE or auto_load_enabled) and st.session_state.data_dir
    if should_auto_load:
        from rrational.gui.shared import (
            cached_load_hrv_logger_preview,
            cached_load_vns_preview,
        )
        from rrational.gui.tabs.data import RECORDING_APP_DETECTION

        config_dict = {"rr_min_ms": 200, "rr_max_ms": 2000, "sudden_change_pct": 100}
        # Use properly initialized all_events for event normalization
        gui_events_dict = st.session_state.all_events
        summaries = []
        data_path = Path(st.session_state.data_dir)

        # Use same folder detection logic as manual loading (data.py)
        # This ensures consistent behavior across platforms (including Mac)
        folders_to_scan = []

        if data_path.exists():
            # Check for known app-specific subfolders (case-insensitive matching)
            for item in data_path.iterdir():
                if item.is_dir():
                    folder_name = item.name.lower()
                    for pattern, info in RECORDING_APP_DETECTION.items():
                        if folder_name == pattern or folder_name.startswith(pattern):
                            app_type = "vns" if info["name"] == "VNS Analyse" else "hrv"
                            folders_to_scan.append((app_type, str(item)))
                            break

            # If no known subfolders found, scan root directory with both formats
            if not folders_to_scan:
                folders_to_scan.append(("hrv", str(data_path)))
                folders_to_scan.append(("vns", str(data_path)))

        for format_type, folder_path in folders_to_scan:
            try:
                if format_type == "hrv":
                    folder_summaries = cached_load_hrv_logger_preview(
                        folder_path,
                        pattern=st.session_state.get("id_pattern", DEFAULT_ID_PATTERN),
                        config_dict=config_dict,
                        gui_events_dict=gui_events_dict,
                    )
                else:  # vns
                    folder_summaries = cached_load_vns_preview(
                        folder_path,
                        pattern=st.session_state.get("id_pattern", DEFAULT_ID_PATTERN),
                        config_dict=config_dict,
                        gui_events_dict=gui_events_dict,
                        use_corrected=st.session_state.get("vns_use_corrected", False),
                    )
                # Only add summaries that aren't already loaded (by participant_id)
                existing_ids = {s.participant_id for s in summaries}
                for s in folder_summaries:
                    if s.participant_id not in existing_ids:
                        summaries.append(s)
            except Exception as e:
                # Log error but continue - don't let one folder failure stop all loading
                import logging

                logging.warning(f"Auto-load: Failed to load from {folder_path}: {e}")

        if summaries:
            st.session_state.summaries = summaries
            # Auto-assign to Default group
            if "participant_groups" not in st.session_state:
                st.session_state.participant_groups = {}
            for s in summaries:
                if s.participant_id not in st.session_state.participant_groups:
                    st.session_state.participant_groups[s.participant_id] = "Default"

# Load participant-specific data (groups, playlists, labels, event orders, manual events)
# Skip loading in demo mode - use fresh defaults
if (
    "participant_groups" not in st.session_state
    or "event_order" not in st.session_state
):
    loaded_participants = None if _is_demo_mode else load_participants(_project_path)
    if loaded_participants:
        # Extract randomization labels if present
        if "_randomization_labels" in loaded_participants:
            st.session_state.randomization_labels = loaded_participants.pop(
                "_randomization_labels"
            )

        st.session_state.participant_groups = {
            pid: data.get("group", "Default")
            for pid, data in loaded_participants.items()
            if not pid.startswith("_")  # Skip special keys
        }
        st.session_state.participant_randomizations = {
            pid: data.get("randomization", "")
            for pid, data in loaded_participants.items()
            if not pid.startswith("_")
        }
        st.session_state.participant_sequences = {
            pid: data.get("sequence", "") or data.get("playlist", "")
            for pid, data in loaded_participants.items()
            if not pid.startswith("_")
        }
        st.session_state.participant_labels = {
            pid: data.get("label", "")
            for pid, data in loaded_participants.items()
            if not pid.startswith("_")
        }
        st.session_state.event_order = {
            pid: data.get("event_order", [])
            for pid, data in loaded_participants.items()
            if not pid.startswith("_")
        }
        st.session_state.manual_events = {
            pid: data.get("manual_events", [])
            for pid, data in loaded_participants.items()
            if not pid.startswith("_")
        }
        # Note: section_selections are now stored in dedicated {participant_id}_section_validations.yml
        # and loaded via load_and_restore_section_validations() when participant is selected
    else:
        st.session_state.participant_groups = {}
        st.session_state.participant_randomizations = {}
        st.session_state.participant_sequences = {}
        st.session_state.participant_labels = {}
        st.session_state.event_order = {}
        st.session_state.manual_events = {}


def generate_artifact_diagnostic_plots(rr_values: list[float]) -> bytes | None:
    """Generate NeuroKit2 diagnostic plots for artifact detection.

    Uses NeuroKit2's signal_fixpeaks with show=True to generate the full
    6-panel diagnostic view showing subspace classification, dRRs, and mRRs.

    Args:
        rr_values: List of RR intervals in milliseconds

    Returns:
        PNG image bytes, or None if generation fails
    """
    if len(rr_values) < 10:
        raise ValueError(f"Not enough RR values for diagnostic plots: {len(rr_values)}")

    if get_neurokit() is None:
        return None

    import io
    import matplotlib
    import matplotlib.pyplot as plt

    from rrational.cleaning.quality import fixpeaks_input

    # Force Agg backend for figure generation
    original_backend = matplotlib.get_backend()
    matplotlib.use("Agg", force=True)

    try:
        nk = get_neurokit()
        peak_indices = fixpeaks_input(rr_values)

        was_interactive = plt.isinteractive()
        plt.ioff()
        existing_figs = set(plt.get_fignums())
        original_show = plt.show
        plt.show = lambda *args, **kwargs: None

        try:
            # Use iterative=False for comprehensive artifact detection
            info, _ = nk.signal_fixpeaks(
                peak_indices,
                sampling_rate=1000,
                iterative=False,
                method="Kubios",
                show=True,
            )
            new_figs = set(plt.get_fignums()) - existing_figs
            if new_figs:
                fig = plt.figure(min(new_figs))
                fig.set_size_inches(14, 10)
                fig.tight_layout()
                buf = io.BytesIO()
                fig.savefig(
                    buf, format="png", dpi=100, bbox_inches="tight", facecolor="white"
                )
                buf.seek(0)
                img_bytes = buf.getvalue()
                plt.close(fig)
                return img_bytes
        finally:
            plt.show = original_show
            if was_interactive:
                plt.ion()
        return None

    finally:
        try:
            matplotlib.use(original_backend, force=True)
        except Exception:
            pass


def nn_correction_method(detection_method, original_rr, corrected_rr) -> str:
    """Name of the correction for exports, based on what was really done.

    "none" if no interval was changed, "kubios" for Lipponen & Tarvainen (2019)
    detection (same name as in the inspector), "threshold" for the Malik ratio
    check, "manual" for beats marked by hand without a detection, otherwise
    "unknown". Pass ``original_rr=None`` if the uncorrected
    intervals are not available.
    """
    if original_rr is not None and all(
        round(o, 1) == round(c, 1) for o, c in zip(original_rr, corrected_rr)
    ):
        return "none"
    if detection_method == "threshold":
        return "threshold"
    if detection_method == "none":
        return "manual"
    if str(detection_method).startswith(("kubios", "lipponen2019")):
        return "kubios"
    return "unknown"


def slice_nn_to_scope(scope: dict | None, *arrays):
    """Cut full-recording arrays down to the detection scope.

    Scoped detection expands ``corrected_rr`` to the whole recording for the
    plot, while NN files hold only the scope (their beat 0 is the scope's
    ``offset``). Arrays that already have scope length, and ``None``, are
    returned unchanged.
    """
    length = (scope or {}).get("length")
    if length is None:
        return arrays
    start = scope.get("offset", 0)
    return tuple(
        a[start : start + length] if a is not None and len(a) > length else a
        for a in arrays
    )


def final_artifact_indices(detected, manual_artifacts, exclusions) -> set[int]:
    """Detected artifacts plus the user's marks, minus the beats they unmarked."""
    marked = {m.get("plot_idx", -1) for m in manual_artifacts or ()}
    return {i for i in (set(detected or ()) | marked) - set(exclusions or ()) if i >= 0}


def nn_from_final_artifacts(original_rr, corrected_rr, artifacts, segment_starts=()):
    """Correct exactly the final artifacts, so manual edits reach the NN values.

    ``corrected_rr`` comes from the detection and knows nothing about beats
    marked or unmarked by hand. It is only returned as is if the uncorrected
    intervals are missing (files from old versions).
    """
    from rrational.cleaning.quality import interpolate_artifacts

    if not corrected_rr or not original_rr or len(original_rr) != len(corrected_rr):
        return corrected_rr
    return interpolate_artifacts(original_rr, artifacts, segment_starts)


def detection_segment_starts(artifact_data: dict) -> list[int]:
    """Beats (whole-recording index) where the detection started a new segment.

    These are beats after gaps and the edges of the detected section(s).
    """
    starts = list(artifact_data.get("segment_boundaries") or [])
    scope = artifact_data.get("scope") or {}
    if "length" in scope:
        offset = scope.get("offset", 0)
        starts += [offset, offset + scope["length"]]
    for result in (artifact_data.get("sections_results") or {}).values():
        offset = result.get("offset", 0)
        starts += [offset, offset + len(result.get("corrected_rr") or [])]
        starts += [offset + i for i in result.get("segment_boundaries") or []]
    return starts


def section_beat_range(section_data: dict, timestamps) -> tuple[int, int] | None:
    """Beats of a validated section in the recording as (first, end exclusive).

    Validation files store the event times only. Same rule as the detection on
    "all validated sections": every beat from the start to the end event.
    """
    start = _normalize_ts((section_data.get("start_event") or {}).get("timestamp"))
    end = _normalize_ts((section_data.get("end_event") or {}).get("timestamp"))
    if start is None or end is None:
        return None
    inside = [
        i
        for i, ts in enumerate(timestamps)
        if (t := _normalize_ts(ts)) is not None and start <= t <= end
    ]
    return (inside[0], inside[-1] + 1) if inside else None


def section_beat_ranges(validations: dict | None, timestamps) -> dict:
    """``section_beat_range`` of every valid section in a validation file."""
    ranges = {
        name: section_beat_range(data, timestamps)
        for name, data in ((validations or {}).get("sections") or {}).items()
        if data.get("is_valid")
    }
    return {name: beats for name, beats in ranges.items() if beats}


def restore_detection(records: dict, section_beats: dict, timestamps, rr_values):
    """Rebuild a saved detection as if it had just been run.

    ``records`` are the sections of the artifact file. They hold indices only;
    the intervals come from the recording. With them, marks edited in a later
    session reach the NN values, and saving keeps the sections apart.
    Returns None if no record fits the recording.
    """
    from rrational.gui.persistence import recording_artifact_indices

    timestamps, rr_values = list(timestamps), list(rr_values)
    corrected = list(rr_values)
    indices, by_type, sections, boundaries = set(), {}, {}, set()
    first = None
    for name, record in records.items():
        scope = record.get("scope") or {}
        offset, length = scope.get("offset", 0), scope.get("length")
        if record.get("algorithm_method") == "none" and name in section_beats:
            # Only marks from the inspector. It does not know beats of the
            # section that an exclusion zone removed from the export.
            offset, end = section_beats[name]
            length = end - offset
        if name == "_full":
            offset, length = 0, len(rr_values)
        elif length is None:  # files up to v0.9.3
            offset, end = section_beats.get(name, (0, 0))
            length = end - offset
        end = offset + length
        if length <= 0 or end > len(rr_values):
            continue
        first = first or record

        detected, types = recording_artifact_indices(record)
        detected = [i for i in detected if offset <= i < end]
        cuts = [i for i in record.get("segment_boundaries") or [] if offset <= i < end]
        original = rr_values[offset:end]
        section_corrected = nn_from_final_artifacts(
            original,
            original,
            [i - offset for i in detected],
            [i - offset for i in cuts],
        )
        corrected[offset:end] = section_corrected
        indices.update(detected)
        boundaries.update(cuts)
        for kind, found in types.items():
            by_type.setdefault(kind, set()).update(
                i for i in found if offset <= i < end
            )
        sections[name] = {
            "offset": offset,
            "beat_count": length,
            "artifact_indices": [i - offset for i in detected],
            "indices_by_type": {
                k: [i - offset for i in v if offset <= i < end]
                for k, v in types.items()
            },
            "segment_boundaries": [i - offset for i in cuts],
            "corrected_rr": section_corrected,
            "corrected_timestamps": timestamps[offset:end],
            "original_rr": original,
            "saved_method": record.get("algorithm_method"),
            "saved_threshold": record.get("algorithm_threshold"),
        }
    if not sections:
        return None

    full = "_full" in sections
    return {
        "artifact_indices": sorted(indices),
        "indices_by_type": {k: sorted(v) for k, v in by_type.items()},
        "by_type": {k: len(v) for k, v in by_type.items()},
        "method": first.get("algorithm_method"),
        "threshold": first.get("algorithm_threshold"),
        "segment_beats": first.get("segment_beats"),
        "scope": {"type": "full"}
        if full
        else {"type": "all_validated", "sections": list(sections)},
        "section_key": "_full" if full else "_all_validated",
        "sections_results": None if full else sections,
        "segment_boundaries": sorted(boundaries),
        # The saved indices are final, do not filter them for gaps again
        "independent_segment_analysis": True,
        "corrected_rr": corrected,
        "corrected_timestamps": timestamps,
        "original_rr": rr_values,
        "restored_from_save": True,
    }


def found_nothing(artifact_data: dict) -> bool:
    """True for a detection that ran and found no artifacts.

    It must be saved like any other, or the previous detection stays in the
    files and in the export.
    """
    return (
        artifact_data.get("method") not in (None, "none", "loaded")
        and not artifact_data.get("artifact_indices")
        and bool(artifact_data.get("corrected_rr"))
        # A failed detection has no counts by type
        and bool(
            artifact_data.get("by_type") or artifact_data.get("restored_from_save")
        )
    )


def records_matching_recording(records: dict, nn_sections: dict, beats, timestamps):
    """Split saved artifact records into those that fit the recording and names
    of those that do not (see ``nn_matches_recording``)."""
    from rrational.gui.rrational_export import nn_matches_recording

    unusable = [
        name
        for name in records
        if name in nn_sections
        and not nn_matches_recording(name, nn_sections[name], beats, timestamps)
    ]
    return {k: v for k, v in records.items() if k not in unusable}, unusable


def saved_state_is_current(
    participant_id,
    artifact_data,
    manual_artifacts,
    exclusions,
    data_dir,
    project_path,
) -> bool:
    """True if a restored detection has no edits and its NN files exist.

    Then an export has nothing to save, and files from older versions stay as
    they were analysed.
    """
    from rrational.gui.persistence import (
        get_merged_artifacts_for_display,
        load_nn_intervals,
    )

    if not artifact_data.get("restored_from_save"):
        return False
    if not artifact_data.get("corrected_rr"):
        return True  # could not be rebuilt, so there is nothing valid to save
    saved = get_merged_artifacts_for_display(participant_id, data_dir, project_path)
    if not saved["sections_info"]:
        return False  # the file was deleted ("Reset All")
    marks = {m.get("original_idx") for m in manual_artifacts or ()}
    if marks != {m.get("original_idx") for m in saved["manual_artifacts"]}:
        return False
    if any("plot_idx" not in m for m in saved["manual_artifacts"]):
        return False  # set in the inspector up to v0.9.3, never applied
    if set(exclusions or ()) != set(saved["excluded_artifact_indices"]):
        return False
    nn = load_nn_intervals(participant_id, data_dir=data_dir, project_path=project_path)
    nn_sections = (nn or {}).get("sections") or {}
    if any(info.get("marks_changed") for info in saved["sections_info"].values()):
        return False  # marks set in the inspector are not in the NN data yet
    return set(artifact_data.get("sections_results") or {"_full"}) <= set(nn_sections)


def newer_inspector_marks(participant_id, data_dir, project_path) -> bool:
    """True if the inspector changed marks after this session loaded the file.

    Saving would overwrite them with the marks of this session.
    """
    from rrational.gui.persistence import get_merged_artifacts_for_display

    saved = get_merged_artifacts_for_display(participant_id, data_dir, project_path)
    changes = [
        info.get("marks_changed") or "" for info in saved["sections_info"].values()
    ]
    return max(changes, default="") > (
        st.session_state.get(f"marks_loaded_at_{participant_id}") or ""
    )


NEWER_MARKS_MESSAGE = (
    "Not saved: marks were changed in the inspector after you opened this "
    "participant. Reload the page to use them, then save again."
)


def save_section_results(
    participant_id, artifact_data, manual_artifacts, exclusions, data_dir, project_path
) -> int:
    """Save artifacts and NN intervals of an "all validated sections" detection.

    Returns the number of saved sections.
    """
    from datetime import datetime

    from rrational.gui.persistence import save_artifact_corrections, save_nn_intervals

    exclusions = exclusions or set()
    sections_results = artifact_data["sections_results"]
    # One time for all: no section is "newer" than the others
    saved_at = datetime.now().isoformat()
    # Marks outside all sections change no interval here, but must not get lost.
    # They are kept in the first record.
    covered = {
        i
        for r in sections_results.values()
        for i in range(
            r.get("offset", 0), r.get("offset", 0) + len(r.get("corrected_rr", []))
        )
    }
    other_marks = [m for m in manual_artifacts if m.get("plot_idx", -1) not in covered]
    other_excluded = {i for i in exclusions if i not in covered}
    for sec_name, sec_result in sections_results.items():
        offset = sec_result.get("offset", 0)
        sec_original = sec_result.get("original_rr")
        sec_corrected = sec_result.get("corrected_rr", [])
        length = len(sec_corrected)
        # Restored sections can come from detections with different methods
        method = sec_result.get("saved_method", artifact_data.get("method"))
        # Indices are stored relative to the whole recording, like for a
        # detection on a single section.
        sec_algorithm = [i + offset for i in sec_result.get("artifact_indices", [])]
        sec_manual = [
            m
            for m in manual_artifacts
            if offset <= m.get("plot_idx", -1) < offset + length
        ]
        sec_excluded = {i for i in exclusions if offset <= i < offset + length}
        sec_artifact_set = {
            i - offset
            for i in final_artifact_indices(sec_algorithm, sec_manual, sec_excluded)
        }
        sec_corrected = nn_from_final_artifacts(
            sec_original,
            sec_corrected,
            sec_artifact_set,
            sec_result.get("segment_boundaries") or (),
        )

        save_artifact_corrections(
            participant_id,
            manual_artifacts=sec_manual + other_marks,
            artifact_exclusions=sec_excluded | other_excluded,
            data_dir=data_dir,
            project_path=project_path,
            algorithm_artifacts=sec_algorithm,
            algorithm_method=method,
            algorithm_threshold=sec_result.get(
                "saved_threshold", artifact_data.get("threshold")
            ),
            scope={
                "type": "section",
                "name": sec_name,
                "offset": offset,
                "length": length,
            },
            section_key=sec_name,
            segment_beats=artifact_data.get("segment_beats"),
            indices_by_type={
                k: [i + offset for i in v]
                for k, v in (sec_result.get("indices_by_type") or {}).items()
            },
            segment_boundaries=[
                i + offset for i in sec_result.get("segment_boundaries") or []
            ],
        )

        # Save NN intervals for this section
        sec_timestamps = sec_result.get("corrected_timestamps", [])

        if (
            sec_corrected
            and sec_timestamps
            and len(sec_corrected) == len(sec_timestamps)
        ):
            # Build NN data for this section
            nn_intervals = []
            corrections = []

            for i, (ts, rr_orig, rr_corr) in enumerate(
                zip(sec_timestamps, sec_original or sec_corrected, sec_corrected)
            ):
                was_corrected = i in sec_artifact_set and abs(rr_orig - rr_corr) > 1
                ts_ms = 0
                if (
                    hasattr(ts, "timestamp")
                    and sec_timestamps
                    and hasattr(sec_timestamps[0], "timestamp")
                ):
                    ts_ms = int((ts - sec_timestamps[0]).total_seconds() * 1000)
                nn_intervals.append([ts_ms, round(rr_corr, 1), was_corrected])
                if was_corrected:
                    corrections.append(
                        {
                            "nn_idx": i,
                            "original_rr_ms": round(rr_orig, 1),
                            "corrected_nn_ms": round(rr_corr, 1),
                        }
                    )

            nn_data = {
                "correction_method": nn_correction_method(
                    method,
                    sec_original,
                    sec_corrected,
                ),
                "corrected_at": sec_result.get("corrected_at") or saved_at,
                "original_beat_count": len(sec_corrected),
                "scope_offset": offset,
                "artifacts_removed": len(sec_artifact_set),
                "intervals_corrected": len(corrections),
                "final_nn_count": len(nn_intervals),
                "intervals": nn_intervals,
                "corrections": corrections,
            }
            save_nn_intervals(
                participant_id,
                sec_name,
                nn_data,
                data_dir=data_dir,
                project_path=project_path,
            )
    return len(sections_results)


def renew_outdated_sections(
    participant_id, manual_artifacts, exclusions, data_dir, project_path
) -> None:
    """Bring the other saved sections in line with the marks on screen.

    Saving a detection only writes its own sections. Marks and exclusions that
    the user changed in another section, here or in the inspector, would get
    lost, or come back when the participant is opened again.
    """
    from rrational.gui.persistence import (
        drop_removed_marks,
        load_artifact_corrections,
        load_nn_intervals,
        load_section_validations,
    )

    location = {"data_dir": data_dir, "project_path": project_path}
    saved = load_artifact_corrections(participant_id, **location) or {}
    if not saved.get("sections"):
        return
    exclusions = set(exclusions or ())

    def is_outdated(record):
        if record.get("marks_changed"):
            return True
        scope = record.get("scope") or {}
        if scope.get("length") is None:
            return False  # positions unknown (files up to v0.9.3)
        start = scope.get("offset", 0)
        beats = range(start, start + scope["length"])

        def inside(marks):
            return {i for m in marks or () if (i := m.get("original_idx")) in beats}

        return inside(record.get("manual_artifacts")) != inside(manual_artifacts) or {
            i for i in record.get("excluded_artifact_indices") or () if i in beats
        } != {i for i in exclusions if i in beats}

    records = {
        name: record
        for name, record in saved["sections"].items()
        if name != "_full" and is_outdated(record)
    }
    recording = st.session_state.get(f"full_rr_data_{participant_id}") or {}
    if records and recording:
        timestamps = recording["timestamps"]
        section_beats = section_beat_ranges(
            load_section_validations(participant_id, **location), timestamps
        )
        nn = (load_nn_intervals(participant_id, **location) or {}).get("sections") or {}
        records, _ = records_matching_recording(records, nn, section_beats, timestamps)
        outdated = restore_detection(
            records, section_beats, timestamps, recording["rr_values"]
        )
        if outdated and outdated["sections_results"]:
            # The detection is as old as before. A newer one on a wider scope
            # must still win.
            for name, result in outdated["sections_results"].items():
                result["corrected_at"] = (nn.get(name) or {}).get("corrected_at")
            save_section_results(
                participant_id, outdated, manual_artifacts, exclusions, **location
            )
    drop_removed_marks(participant_id, manual_artifacts, **location)


@st.cache_data(show_spinner=False, ttl=300)
def cached_artifact_detection(
    rr_values_tuple,
    timestamps_tuple,
    method: str = "threshold",
    threshold_pct: float = 0.20,
    segment_beats: int = 300,
    window_s: float | None = None,
):
    """Cache artifact detection results with indices AND corrected RR from NeuroKit2.

    Args:
        rr_values_tuple: Tuple of RR interval values in ms
        timestamps_tuple: Tuple of corresponding timestamps
        method: Detection method - "threshold" (simple), "kubios"/"lipponen2019" (single pass),
                or "kubios_segmented"/"lipponen2019_segmented" (segmented for long recordings)
        threshold_pct: For threshold method - max allowed change between beats (0.20 = 20%)
        segment_beats: DEPRECATED - use window_s instead. Kept for backward compatibility.
        window_s: For segmented methods - window duration in seconds (default: 300 = 5 min).
                  If None, falls back to segment_beats converted to approximate time.

    Returns dict with artifact indices mapped to timestamps for plotting.
    Includes 'segments' key with Segment objects for use by analysis.
    """
    rr_list = list(rr_values_tuple)
    timestamps_list = list(timestamps_tuple)

    if len(rr_list) < 10:
        return {
            "artifact_indices": [],
            "artifact_timestamps": [],
            "artifact_rr": [],
            "total_artifacts": 0,
            "artifact_ratio": 0.0,
            "by_type": {},
            "indices_by_type": {},
            "method": method,
            "segment_stats": [],
            "corrected_rr": rr_list,
            "corrected_timestamps": timestamps_list,
            "original_rr": rr_list,
        }

    try:
        import numpy as np

        from rrational.cleaning.quality import (
            fixpeaks_input,
            fixpeaks_to_rr_indices,
            interpolate_artifacts,
        )

        detection_warning = None
        # Initialize diagnostic_bytes for all methods (only kubios/lipponen will populate it)
        diagnostic_bytes = None

        if method == "threshold":
            # Simple threshold-based detection (Malik method)
            # Good for long recordings - detects beats that change > threshold_pct from previous
            rr_array = np.array(rr_list, dtype=float)
            artifact_indices = []

            for i in range(1, len(rr_array)):
                # Check ratio to previous beat
                ratio = rr_array[i] / rr_array[i - 1]
                if ratio < (1 - threshold_pct) or ratio > (1 + threshold_pct):
                    artifact_indices.append(i)

            by_type = {"threshold": len(artifact_indices)}
            indices_by_type = {}  # Threshold method doesn't categorize artifacts
            segment_stats = []  # No segments for threshold method

            # Create corrected RR by interpolating at artifact indices
            # NOTE: We do NOT use NeuroKit2's corrected_peaks because it can
            # change array length. Instead, interpolate in-place.
            corrected_rr = interpolate_artifacts(rr_array, artifact_indices)

        elif method in ("kubios_segmented", "lipponen2019_segmented"):
            # Segmented Lipponen/Kubios - process long recordings in chunks for better sensitivity
            # Lipponen2019 uses NeuroKit2's Kubios method (Lipponen & Tarvainen, 2019)
            if get_neurokit() is None:
                raise RuntimeError("NeuroKit2 is not available")

            from rrational.gui.segmentation import (
                generate_segments,
                assess_segment_quality,
                should_exclude_segment,
            )

            nk = get_neurokit()
            rr_array = np.array(rr_list, dtype=float)

            # Determine window size: prefer window_s, fall back to segment_beats estimate
            effective_window_s = (
                window_s if window_s is not None else segment_beats * 0.8
            )

            # Generate time-based segments (no overlap for artifact detection)
            time_segments = generate_segments(
                rr_array, window_s=effective_window_s, overlap_pct=0.0
            )
            # A rest too short for its own detection belongs to the window before
            if len(time_segments) > 1 and time_segments[-1].n_beats < 10:
                rest = time_segments.pop()
                last = time_segments[-1]
                last.beat_end = rest.beat_end
                last.end_ms = rest.end_ms
                last.n_beats += rest.n_beats
                last.duration_s += rest.duration_s

            # Initialize combined results
            artifact_indices_set = set()
            by_type = {"ectopic": 0, "missed": 0, "extra": 0, "longshort": 0}
            indices_by_type = {
                "ectopic": set(),
                "missed": set(),
                "extra": set(),
                "longshort": set(),
            }
            segment_stats = []  # Track per-segment artifact percentages
            window_errors = []

            for seg in time_segments:
                segment_rr = rr_array[seg.beat_start : seg.beat_end]

                if len(segment_rr) < 10:
                    continue

                peak_indices = fixpeaks_input(
                    segment_rr, following=rr_array[seg.beat_end :]
                )

                segment_artifacts = 0
                try:
                    info, _ = nk.signal_fixpeaks(
                        peak_indices,
                        sampling_rate=1000,
                        iterative=False,
                        method="Kubios",
                        show=False,
                    )

                    # Collect artifacts and adjust indices to global position
                    segment_artifact_indices = set()
                    for artifact_type in ["ectopic", "missed", "extra", "longshort"]:
                        global_indices = [
                            i + seg.beat_start
                            for i in fixpeaks_to_rr_indices(
                                info.get(artifact_type), len(segment_rr)
                            )
                        ]
                        by_type[artifact_type] += len(global_indices)
                        indices_by_type[artifact_type].update(global_indices)
                        artifact_indices_set.update(global_indices)
                        segment_artifact_indices.update(global_indices)

                    segment_artifacts = len(segment_artifact_indices)

                except Exception as e:
                    window_errors.append(e)

                # Update segment with artifact info
                seg.artifact_count = segment_artifacts
                seg.artifact_pct = (
                    round(segment_artifacts / seg.n_beats * 100, 2)
                    if seg.n_beats > 0
                    else 0.0
                )
                seg.quality_grade = assess_segment_quality(seg)
                seg.included = not should_exclude_segment(seg)

                # Backward-compatible segment stats
                segment_stats.append(
                    {
                        "segment": seg.idx + 1,
                        "start_beat": seg.beat_start,
                        "end_beat": seg.beat_end,
                        "n_beats": seg.n_beats,
                        "n_artifacts": segment_artifacts,
                        "artifact_pct": seg.artifact_pct,
                        "start_ms": seg.start_ms,
                        "end_ms": seg.end_ms,
                        "duration_s": seg.duration_s,
                        "quality_grade": seg.quality_grade,
                    }
                )

            if window_errors:
                n_windows = len(segment_stats)
                if len(window_errors) == n_windows:
                    raise window_errors[0]
                detection_warning = (
                    f"{len(window_errors)} of {n_windows} windows could not be "
                    f"checked for artifacts ({window_errors[0]})"
                )

            artifact_indices = sorted(artifact_indices_set)
            # Convert indices_by_type sets to sorted lists
            indices_by_type = {k: sorted(v) for k, v in indices_by_type.items()}

            # Create corrected RR by interpolating at artifact indices
            # NOTE: We do NOT use NeuroKit2's corrected_peaks because it can
            # change array length. Instead, interpolate in-place.
            corrected_rr = interpolate_artifacts(rr_array, artifact_indices)

        elif method in ("kubios", "lipponen2019"):
            # Single-pass Lipponen/Kubios method (Lipponen & Tarvainen, 2019)
            if get_neurokit() is None:
                raise RuntimeError("NeuroKit2 is not available")

            import io
            import matplotlib
            import matplotlib.pyplot as plt

            nk = get_neurokit()
            rr_array = np.array(rr_list, dtype=float)
            peak_indices = fixpeaks_input(rr_array)

            # TWO-PHASE APPROACH:
            # Phase 1: DETECTION with iterative=FALSE and show=TRUE
            #   - Finds ALL potential artifacts (comprehensive)
            #   - Generates diagnostic plot showing these artifacts
            # Phase 2: CORRECTION with iterative=TRUE
            #   - Gets properly corrected RR intervals
            #
            # This ensures diagnostic and Plotly show the SAME artifacts (from Phase 1)

            # Phase 1: Detection with show=True to capture diagnostic
            original_backend = matplotlib.get_backend()
            matplotlib.use("Agg", force=True)
            was_interactive = plt.isinteractive()
            plt.ioff()
            existing_figs = set(plt.get_fignums())
            original_show = plt.show
            plt.show = lambda *args, **kwargs: None
            diagnostic_bytes = None

            try:
                # Detection: iterative=FALSE for comprehensive artifact detection
                info, _ = nk.signal_fixpeaks(
                    peak_indices,
                    sampling_rate=1000,
                    iterative=False,  # Find ALL artifacts
                    method="Kubios",
                    show=True,  # Generate diagnostic plot
                )

                # Capture the generated diagnostic figure
                new_figs = set(plt.get_fignums()) - existing_figs
                if new_figs:
                    fig = plt.figure(min(new_figs))
                    fig.set_size_inches(14, 10)
                    fig.tight_layout()
                    buf = io.BytesIO()
                    fig.savefig(
                        buf,
                        format="png",
                        dpi=100,
                        bbox_inches="tight",
                        facecolor="white",
                    )
                    buf.seek(0)
                    diagnostic_bytes = buf.getvalue()
                    plt.close(fig)
            finally:
                plt.show = original_show
                if was_interactive:
                    plt.ion()
                try:
                    matplotlib.use(original_backend, force=True)
                except Exception:
                    pass

            # Collect all artifact indices by type (from Phase 1 detection)
            artifact_indices_set = set()
            by_type = {}
            indices_by_type = {}

            for artifact_type in ["ectopic", "missed", "extra", "longshort"]:
                indices = fixpeaks_to_rr_indices(info.get(artifact_type), len(rr_array))
                by_type[artifact_type] = len(indices)
                indices_by_type[artifact_type] = indices
                artifact_indices_set.update(indices)

            artifact_indices = sorted(artifact_indices_set)
            segment_stats = []  # No segments for single-pass methods

            # Create corrected RR by interpolating at artifact indices
            # NOTE: We do NOT use NeuroKit2's corrected_peaks because it can
            # add/remove peaks (for missed/extra artifacts), changing the array
            # length and breaking timestamp alignment.
            # Instead, we interpolate in-place to maintain 1:1 correspondence.
            corrected_rr = interpolate_artifacts(rr_array, artifact_indices)

        else:
            # Unknown method, fall back to threshold
            artifact_indices = []
            by_type = {}
            indices_by_type = {}
            segment_stats = []
            corrected_rr = rr_list  # No correction for unknown method

        # Filter to valid range and get timestamps/values
        valid_indices = [i for i in artifact_indices if 0 <= i < len(timestamps_list)]
        artifact_timestamps = [timestamps_list[i] for i in valid_indices]
        artifact_rr = [rr_list[i] for i in valid_indices]

        return {
            "artifact_indices": valid_indices,
            "artifact_timestamps": artifact_timestamps,
            "artifact_rr": artifact_rr,
            "total_artifacts": len(valid_indices),
            "artifact_ratio": len(valid_indices) / len(rr_list) if rr_list else 0.0,
            "by_type": by_type,
            "indices_by_type": indices_by_type,
            "method": method,
            "segment_stats": segment_stats,
            "segments": time_segments
            if method in ("kubios_segmented", "lipponen2019_segmented")
            else [],
            "corrected_rr": corrected_rr,
            "corrected_timestamps": timestamps_list,
            "original_rr": rr_list,
            "diagnostic_bytes": diagnostic_bytes,
            "window_s": window_s,
            "warning": detection_warning,
        }
    except Exception as e:
        return {
            # The caller must not treat this as a recording without artifacts
            "error": f"{type(e).__name__}: {e}",
            "artifact_indices": [],
            "artifact_timestamps": [],
            "artifact_rr": [],
            "total_artifacts": 0,
            "artifact_ratio": 0.0,
            "by_type": {},
            "indices_by_type": {},
            "diagnostic_bytes": None,
            "method": method,
            "segment_stats": [],
            "corrected_rr": rr_list,
            "corrected_timestamps": timestamps_list,
            "original_rr": rr_list,
        }


def run_segmented_artifact_detection_at_gaps(
    rr_values: list,
    timestamps: list,
    gap_adjacent_indices: set,
    method: str = "lipponen2019_segmented",
    threshold_pct: float = 0.20,
    segment_beats: int = 300,
    window_s: float | None = None,
) -> dict:
    """Run artifact detection independently on each gap-separated segment.

    When gaps are treated as segment boundaries, this function:
    1. Splits the RR data at gap positions (gap_adjacent_indices mark the first beat after each gap)
    2. Runs artifact detection on each segment independently
    3. Merges results with correct index mapping back to the original data

    Args:
        rr_values: List of RR intervals in ms
        timestamps: List of corresponding timestamps
        gap_adjacent_indices: Set of indices marking first beat after each gap
        method: Detection method (passed to cached_artifact_detection)
        threshold_pct: Threshold for threshold method
        segment_beats: DEPRECATED - use window_s instead
        window_s: Window duration in seconds for segmented methods

    Returns:
        Merged artifact result dict with all indices in original coordinate system
    """
    if not gap_adjacent_indices or len(rr_values) < 10:
        # No gaps - run normal detection
        return cached_artifact_detection(
            tuple(rr_values),
            tuple(timestamps),
            method=method,
            threshold_pct=threshold_pct,
            segment_beats=segment_beats,
            window_s=window_s,
        )

    # Sort gap boundary indices
    sorted_boundaries = sorted(gap_adjacent_indices)

    # Build segments: each segment is (start_idx, end_idx) in original coordinates
    segments = []
    prev_end = 0
    for boundary_idx in sorted_boundaries:
        if boundary_idx > prev_end:
            segments.append((prev_end, boundary_idx))
        prev_end = boundary_idx
    # Add final segment
    if prev_end < len(rr_values):
        segments.append((prev_end, len(rr_values)))

    # Filter out segments that are too small (< 10 beats)
    segments = [(start, end) for start, end in segments if (end - start) >= 10]

    if not segments:
        # All segments too small. No counts by type: nothing was checked.
        return {
            "artifact_indices": [],
            "artifact_timestamps": [],
            "artifact_rr": [],
            "total_artifacts": 0,
            "artifact_ratio": 0.0,
            "by_type": {},
            "indices_by_type": {},
            "method": method,
            "segment_stats": [],
            "corrected_rr": rr_values,
            "corrected_timestamps": timestamps,
            "gap_segments": segments,
            "segment_boundaries": sorted(gap_adjacent_indices),
        }

    # Run detection on each segment independently
    all_artifact_indices = []
    all_indices_by_type = {"ectopic": [], "missed": [], "extra": [], "longshort": []}
    all_by_type = {"ectopic": 0, "missed": 0, "extra": 0, "longshort": 0}
    all_segment_stats = []  # Lipponen method's internal segment stats
    gap_segment_stats = []  # Per-gap-segment summary stats
    all_corrected_rr = list(rr_values)  # Start with original values
    problems = {"error": None, "warning": None}

    for seg_idx, (seg_start, seg_end) in enumerate(segments):
        # Extract segment data
        seg_rr = rr_values[seg_start:seg_end]
        seg_ts = timestamps[seg_start:seg_end]

        # Run detection on this segment
        seg_result = cached_artifact_detection(
            tuple(seg_rr),
            tuple(seg_ts),
            method=method,
            threshold_pct=threshold_pct,
            segment_beats=segment_beats,
            window_s=window_s,
        )

        for kind in problems:
            problems[kind] = problems[kind] or seg_result.get(kind)

        # Map indices back to original coordinates
        seg_artifact_indices = [
            i + seg_start for i in seg_result.get("artifact_indices", [])
        ]
        all_artifact_indices.extend(seg_artifact_indices)

        # Map indices_by_type back to original coordinates
        for artifact_type, indices in seg_result.get("indices_by_type", {}).items():
            if artifact_type in all_indices_by_type:
                mapped_indices = [i + seg_start for i in indices]
                all_indices_by_type[artifact_type].extend(mapped_indices)

        # Accumulate counts by type
        for artifact_type, count in seg_result.get("by_type", {}).items():
            if artifact_type in all_by_type:
                all_by_type[artifact_type] += count

        # Collect segment stats with offset info
        for stat in seg_result.get("segment_stats", []):
            stat_copy = dict(stat)
            stat_copy["global_offset"] = seg_start
            all_segment_stats.append(stat_copy)

        # Copy corrected RR values for this segment
        seg_corrected = seg_result.get("corrected_rr", seg_rr)
        if seg_corrected and len(seg_corrected) == (seg_end - seg_start):
            all_corrected_rr[seg_start:seg_end] = seg_corrected

        # Track per-gap-segment summary stats
        seg_n_artifacts = len(seg_artifact_indices)
        seg_n_beats = seg_end - seg_start
        seg_artifact_pct = (
            (seg_n_artifacts / seg_n_beats * 100) if seg_n_beats > 0 else 0.0
        )
        gap_segment_stats.append(
            {
                "gap_segment": seg_idx + 1,
                "start_beat": seg_start,
                "end_beat": seg_end,
                "n_beats": seg_n_beats,
                "n_artifacts": seg_n_artifacts,
                "artifact_pct": round(seg_artifact_pct, 2),
                "by_type": dict(seg_result.get("by_type", {})),
            }
        )

    # Build merged result
    total_artifacts = len(all_artifact_indices)
    artifact_ratio = total_artifacts / len(rr_values) if rr_values else 0.0

    return {
        "artifact_indices": sorted(all_artifact_indices),
        "artifact_timestamps": [
            timestamps[i]
            for i in sorted(all_artifact_indices)
            if 0 <= i < len(timestamps)
        ],
        "artifact_rr": [
            rr_values[i]
            for i in sorted(all_artifact_indices)
            if 0 <= i < len(rr_values)
        ],
        "total_artifacts": total_artifacts,
        "artifact_ratio": artifact_ratio,
        "by_type": all_by_type,
        "indices_by_type": all_indices_by_type,
        "method": method,
        "segment_stats": all_segment_stats,  # Lipponen method's internal segments
        "gap_segment_stats": gap_segment_stats,  # Per-gap-segment summary
        "corrected_rr": all_corrected_rr,
        "corrected_timestamps": timestamps,
        "gap_segments": segments,
        "segment_boundaries": sorted(gap_adjacent_indices),
        "independent_segment_analysis": True,  # Flag that this used true segment analysis
        **problems,
    }


@st.cache_data(show_spinner=False, ttl=300)
def _deprecated_cached_artifact_correction(
    rr_values_tuple, timestamps_tuple, artifact_indices_tuple
):
    """Generate corrected NN intervals by interpolating artifacts.

    Uses cubic interpolation to replace artifact values with estimated values
    based on surrounding valid intervals. This gives a preview of what the
    cleaned data would look like.
    """
    import numpy as np
    from scipy.interpolate import interp1d

    rr_list = list(rr_values_tuple)
    timestamps_list = list(timestamps_tuple)
    artifact_indices = set(artifact_indices_tuple)

    if not artifact_indices or len(rr_list) < 4:
        return {
            "corrected_rr": rr_list,
            "corrected_timestamps": timestamps_list,
            "n_corrected": 0,
        }

    try:
        rr_array = np.array(rr_list, dtype=float)

        # Create mask for valid (non-artifact) indices
        valid_mask = np.array([i not in artifact_indices for i in range(len(rr_array))])
        valid_indices = np.where(valid_mask)[0]
        valid_rr = rr_array[valid_mask]

        if len(valid_indices) < 4:
            return {
                "corrected_rr": rr_list,
                "corrected_timestamps": timestamps_list,
                "n_corrected": 0,
            }

        # Cubic interpolation for smoother correction
        f = interp1d(valid_indices, valid_rr, kind="cubic", fill_value="extrapolate")
        corrected_rr = f(np.arange(len(rr_array)))

        # Keep original values for non-artifacts (only interpolate artifacts)
        corrected_rr[valid_mask] = rr_array[valid_mask]

        return {
            "corrected_rr": corrected_rr.tolist(),
            "corrected_timestamps": timestamps_list,
            "n_corrected": len(artifact_indices),
        }
    except Exception:
        return {
            "corrected_rr": rr_list,
            "corrected_timestamps": timestamps_list,
            "n_corrected": 0,
        }


@st.cache_data(show_spinner=False, ttl=300)
def cached_gap_detection(timestamps_tuple, rr_values_tuple, gap_threshold_s: float):
    """Cache gap detection results to avoid recalculation on every slider change."""
    import numpy as np

    timestamps = list(timestamps_tuple)
    rr_values = list(rr_values_tuple) if rr_values_tuple else None

    if len(timestamps) < 2:
        return {
            "gaps": [],
            "total_gaps": 0,
            "total_gap_duration_s": 0.0,
            "gap_ratio": 0.0,
        }

    try:
        valid_mask = np.array([t is not None for t in timestamps])
        if not np.any(valid_mask):
            return {
                "gaps": [],
                "total_gaps": 0,
                "total_gap_duration_s": 0.0,
                "gap_ratio": 0.0,
            }

        ts_seconds = np.array([t.timestamp() if t else np.nan for t in timestamps])
        ts_diff = np.diff(ts_seconds)

        if rr_values is not None and len(rr_values) == len(timestamps):
            rr_array = np.array(rr_values, dtype=float) / 1000.0
            expected_diff = rr_array[1:]
            unexplained_time = ts_diff - expected_diff
            gap_mask = unexplained_time > gap_threshold_s
        else:
            gap_mask = ts_diff > gap_threshold_s
            unexplained_time = ts_diff

        gap_indices = np.where(gap_mask)[0]
        gaps = []
        total_gap_duration = 0.0

        for idx in gap_indices:
            gap_duration = (
                float(unexplained_time[idx]) if rr_values else float(ts_diff[idx])
            )
            if gap_duration > 0:
                gaps.append(
                    {
                        "start_time": timestamps[idx],
                        "end_time": timestamps[idx + 1],
                        "duration_s": gap_duration,
                        "start_idx": int(idx),
                        "end_idx": int(idx + 1),
                    }
                )
                total_gap_duration += gap_duration

        recording_duration = (
            float(ts_seconds[-1] - ts_seconds[0])
            if not np.isnan(ts_seconds[0])
            else 0.0
        )

        return {
            "gaps": gaps,
            "total_gaps": len(gaps),
            "total_gap_duration_s": total_gap_duration,
            "gap_ratio": total_gap_duration / recording_duration
            if recording_duration > 0
            else 0.0,
        }
    except Exception:
        return {
            "gaps": [],
            "total_gaps": 0,
            "total_gap_duration_s": 0.0,
            "gap_ratio": 0.0,
        }


@st.cache_data(show_spinner=False, ttl=600)
def cached_build_participant_table(
    summaries_data: tuple,
    participant_groups: dict,
    participant_randomizations: dict,
    group_labels: dict,
    randomization_labels: dict,
    loaded_participants_keys: tuple,
):
    """Cache the participant table data to avoid rebuilding on every rerun."""
    from rrational.prep.participant_table import build_participant_table

    return build_participant_table(
        summaries_data=[dict(t) for t in summaries_data],
        participant_groups=participant_groups,
        participant_randomizations=participant_randomizations,
        group_labels=group_labels,
        randomization_labels=randomization_labels,
        loaded_participants=set(loaded_participants_keys),
    )


def serialize_summaries_for_cache():
    """Serialize summaries to a hashable tuple for caching (CACHED in session_state)."""
    if not st.session_state.summaries:
        return ()

    # Check if we already have cached serialization
    summaries = st.session_state.summaries
    cache_key = f"{len(summaries)}:{summaries[0].participant_id if summaries else ''}:{summaries[-1].participant_id if summaries else ''}"

    if st.session_state.get("_serialized_summaries_cache_key") == cache_key:
        return st.session_state._serialized_summaries

    # Build serialized data (only when summaries change)
    result = []
    for s in summaries:
        recording_dt_str = ""
        if s.recording_datetime:
            recording_dt_str = s.recording_datetime.strftime("%Y-%m-%d %H:%M")
        result.append(
            {
                "participant_id": s.participant_id,
                "artifact_ratio": s.artifact_ratio,
                "duplicate_rr_intervals": s.duplicate_rr_intervals,
                "rr_file_count": getattr(s, "rr_file_count", 1),
                "events_file_count": getattr(
                    s, "events_file_count", 1 if s.events_detected > 0 else 0
                ),
                "events_detected": s.events_detected,
                "total_beats": s.total_beats,
                "retained_beats": s.retained_beats,
                "duration_s": s.duration_s,
                "duplicate_events": s.duplicate_events,
                "rr_min_ms": s.rr_min_ms,
                "rr_max_ms": s.rr_max_ms,
                "rr_mean_ms": s.rr_mean_ms,
                "recording_datetime_str": recording_dt_str,
            }
        )

    # Cache it
    serialized = tuple(tuple(sorted(d.items())) for d in result)
    st.session_state._serialized_summaries = serialized
    st.session_state._serialized_summaries_cache_key = cache_key
    return serialized


def get_participant_list():
    """Get cached list of participant IDs (O(1) after first call per summaries change)."""
    if not st.session_state.summaries:
        return []
    # Use a simple cache key based on number of summaries and first/last IDs
    summaries = st.session_state.summaries
    cache_key = f"{len(summaries)}:{summaries[0].participant_id if summaries else ''}:{summaries[-1].participant_id if summaries else ''}"
    if st.session_state.get("_participant_list_cache_key") != cache_key:
        st.session_state._participant_list = [s.participant_id for s in summaries]
        st.session_state._participant_list_cache_key = cache_key
    return st.session_state._participant_list


def get_summary_dict():
    """Get cached dict mapping participant_id to summary (O(1) lookup after first call)."""
    if not st.session_state.summaries:
        return {}
    summaries = st.session_state.summaries
    cache_key = f"{len(summaries)}:{summaries[0].participant_id if summaries else ''}:{summaries[-1].participant_id if summaries else ''}"
    if st.session_state.get("_summary_dict_cache_key") != cache_key:
        st.session_state._summary_dict = {s.participant_id: s for s in summaries}
        st.session_state._summary_dict_cache_key = cache_key
    return st.session_state._summary_dict


@st.fragment
def render_participant_table_fragment():
    """Fragment for participant table - prevents re-render when expanders change.

    IMPORTANT: This must be defined at module level for Streamlit to cache it properly.
    """
    if not st.session_state.summaries:
        return

    # Participants overview table
    st.subheader("Participants Overview")

    # Build group labels dict (group_id -> label)
    group_labels = {
        gid: gdata.get("label", gid) for gid, gdata in st.session_state.groups.items()
    }

    # Build randomization labels from event_sequences (primary source)
    # Merge with any custom labels in randomization_labels (fallback for non-sequence values)
    randomization_labels = {}
    for seq_id, seq_data in st.session_state.get("event_sequences", {}).items():
        randomization_labels[seq_id] = seq_data.get("label", seq_id)
    # Add any custom labels not in event_sequences
    for rand_id, label in st.session_state.get("randomization_labels", {}).items():
        if rand_id not in randomization_labels:
            randomization_labels[rand_id] = label

    # Use CACHED participant table building (avoids expensive loops on every rerun)
    loaded_participants = cached_load_participants()
    participants_data, issues = cached_build_participant_table(
        serialize_summaries_for_cache(),
        dict(st.session_state.participant_groups),
        dict(st.session_state.participant_randomizations),
        group_labels,
        randomization_labels,
        tuple(loaded_participants.keys()),
    )

    total_participants = len(st.session_state.summaries)

    # Display status summary (pre-computed in cached function)
    if issues:
        with st.container():
            st.markdown("**Issues Detected:**")
            for issue in issues:
                st.markdown(f"- {issue}")
            st.markdown("---")
    else:
        st.success(
            f"All {total_participants} participants look good! No issues detected."
        )

    # Cache DataFrame creation (avoid rebuilding on every rerun)
    df_cache_key = f"df_{len(participants_data)}_{participants_data[0]['Participant'] if participants_data else ''}"
    if st.session_state.get("_df_participants_cache_key") != df_cache_key:
        st.session_state._df_participants = get_pandas().DataFrame(participants_data)
        st.session_state._df_participants_cache_key = df_cache_key
    df_participants = st.session_state._df_participants

    # Build label -> ID lookup for saving
    label_to_group_id = {
        gdata.get("label", gid): gid for gid, gdata in st.session_state.groups.items()
    }
    group_label_options = list(label_to_group_id.keys())

    # Editable dataframe with better column config
    edited_df = st.data_editor(
        df_participants,
        column_config={
            "Participant": st.column_config.TextColumn(
                "Participant",
                disabled=True,
                width="medium",
            ),
            "Quality": st.column_config.TextColumn(
                "Quality",
                disabled=True,
                width="small",
                help="Good (<5% artifacts), Moderate (5-15%), Poor (>15%)",
            ),
            "Saved": st.column_config.TextColumn(
                "Saved",
                disabled=True,
                width="small",
            ),
            "Files": st.column_config.TextColumn(
                "Files",
                disabled=True,
                width="small",
                help="RR files / Events files. Indicates multiple files (merged from restarts)",
            ),
            "Group": st.column_config.SelectboxColumn(
                "Group",
                options=group_label_options,
                required=True,
                help="Assign participant to a group (changes save automatically)",
                width="medium",
            ),
            "_group_id": None,  # Hide this column
            "Randomization": st.column_config.TextColumn(
                "Randomization",
                help="Randomization group (e.g., R1, R2). Edit labels in 'Manage Labels' below.",
                width="small",
                disabled=True,  # Make read-only since we show labels
            ),
            "_rand_id": None,  # Hide this column
            "Total Beats": st.column_config.NumberColumn(
                "Total Beats",
                disabled=True,
                format="%d",
            ),
            "Retained": st.column_config.NumberColumn(
                "Retained",
                disabled=True,
                format="%d",
            ),
            "Total Events": st.column_config.NumberColumn(
                "Total Events",
                disabled=True,
                format="%d",
                help="Total number of events detected",
            ),
            "Duplicate Events": st.column_config.NumberColumn(
                "Duplicate Events",
                disabled=True,
                format="%d",
                help="Number of duplicate event occurrences",
            ),
        },
        width="stretch",
        hide_index=True,
        key="participants_table",
        disabled=[
            "Participant",
            "Saved",
            "Date/Time",
            "Total Beats",
            "Retained",
            "Duplicates",
            "Duration (min)",
            "Events",
            "Total Events",
            "Duplicate Events",
            "RR Range (ms)",
            "Mean RR (ms)",
        ],
    )

    # Auto-save group assignments when changed (map label back to group ID)
    edited_groups = dict(zip(edited_df["Participant"], edited_df["Group"]))
    groups_changed = False
    for pid, new_group_label in edited_groups.items():
        # Map label back to group ID (fall back to label if not found)
        new_group_id = label_to_group_id.get(new_group_label, new_group_label)
        if st.session_state.participant_groups.get(pid) != new_group_id:
            st.session_state.participant_groups[pid] = new_group_id
            groups_changed = True

    # Auto-save randomization assignments when changed
    edited_randomizations = dict(
        zip(edited_df["Participant"], edited_df["Randomization"])
    )
    randomizations_changed = False
    for pid, new_rand in edited_randomizations.items():
        current_rand = st.session_state.participant_randomizations.get(pid, "")
        if current_rand != new_rand:
            st.session_state.participant_randomizations[pid] = new_rand
            randomizations_changed = True

    # Auto-save if changes detected
    if groups_changed or randomizations_changed:
        save_participant_data()
        cached_load_participants.clear()
        if groups_changed and randomizations_changed:
            show_toast("Group and randomization assignments saved", icon="success")
        elif groups_changed:
            show_toast("Group assignments saved", icon="success")
        else:
            show_toast("Randomization assignments saved", icon="success")
        # Rerun to immediately reflect saved changes (fixes double-click issue)
        st.rerun()

    # Cache duplicate detection (only changes when data is reloaded)
    dup_cache_key = f"dup_{len(participants_data)}"
    if st.session_state.get("_high_duplicates_cache_key") != dup_cache_key:
        st.session_state._high_duplicates = [
            (p["Participant"], p["Duplicates"])
            for p in participants_data
            if p["Duplicates"] > 0
        ]
        st.session_state._high_duplicates_cache_key = dup_cache_key
    high_duplicates = st.session_state._high_duplicates

    if high_duplicates:
        st.warning(
            f"**Duplicate RR intervals detected!** "
            f"{len(high_duplicates)} participant(s) have duplicate RR intervals that were removed. "
            f"Check the 'Duplicates' column for details."
        )
        with st.expander("Show participants with duplicates"):
            for pid, dup_count in high_duplicates:
                st.text(f"• {pid}: {dup_count} duplicates removed")

    # CSV Import Section (recommended for bulk assignments)
    with st.expander("Import Assignments from CSV (Recommended)", expanded=False):
        st.markdown("""
        **Import group and randomization assignments** from your study's master CSV file.

        Default column names: `code` (participant ID), `group`, `sequence` (randomization)
        """)

        uploaded_file = st.file_uploader(
            "Upload CSV file", type=["csv"], key="assignment_csv_upload"
        )

        if uploaded_file is not None:
            try:
                import_df = get_pandas().read_csv(uploaded_file)
                columns = list(import_df.columns)
                st.write(f"Found {len(import_df)} rows. Columns: {columns}")

                # Smart defaults: look for common column names
                def find_default(options, defaults):
                    for d in defaults:
                        for col in options:
                            if col.lower() == d.lower():
                                return col
                    return ""

                default_id = find_default(
                    columns, ["code", "id", "participant", "participant_id", "subject"]
                )
                default_group = find_default(columns, ["group", "condition", "gruppe"])
                default_rand = find_default(
                    columns,
                    ["sequence", "playlist", "randomization", "randomisation", "rand"],
                )

                col1, col2, col3 = st.columns(3)
                with col1:
                    id_options = [""] + columns
                    id_idx = (
                        id_options.index(default_id) if default_id in id_options else 0
                    )
                    id_col = st.selectbox(
                        "Participant ID column",
                        options=id_options,
                        index=id_idx,
                        key="import_id_col",
                    )
                with col2:
                    group_options = ["(skip)"] + columns
                    group_idx = (
                        group_options.index(default_group)
                        if default_group in group_options
                        else 0
                    )
                    group_col = st.selectbox(
                        "Group column",
                        options=group_options,
                        index=group_idx,
                        key="import_group_col",
                    )
                with col3:
                    rand_options = ["(skip)"] + columns
                    rand_idx = (
                        rand_options.index(default_rand)
                        if default_rand in rand_options
                        else 0
                    )
                    rand_col = st.selectbox(
                        "Randomization column",
                        options=rand_options,
                        index=rand_idx,
                        key="import_rand_col",
                    )

                use_group = group_col and group_col != "(skip)"
                use_rand = rand_col and rand_col != "(skip)"

                if id_col and (use_group or use_rand):
                    # Preview matches
                    participant_ids = set(get_participant_list())
                    import_ids = set(import_df[id_col].astype(str))
                    matches = participant_ids & import_ids
                    missing = participant_ids - import_ids

                    st.success(
                        f"Matching participants: **{len(matches)}** / {len(participant_ids)}"
                    )
                    if missing:
                        st.warning(
                            f"Not found in CSV: {', '.join(sorted(missing)[:5])}{'...' if len(missing) > 5 else ''}"
                        )

                    # Show preview
                    if matches:
                        preview_data = []
                        for _, row in import_df.head(5).iterrows():
                            pid = str(row[id_col])
                            if pid in participant_ids:
                                preview_data.append(
                                    {
                                        "ID": pid,
                                        "Group": str(row[group_col])
                                        if use_group
                                        and get_pandas().notna(row[group_col])
                                        else "-",
                                        "Randomization": str(row[rand_col])
                                        if use_rand
                                        and get_pandas().notna(row[rand_col])
                                        else "-",
                                    }
                                )
                        if preview_data:
                            st.write("Preview (first matches):")
                            st.dataframe(
                                get_pandas().DataFrame(preview_data), hide_index=True
                            )

                    if st.button(
                        "Apply Assignments", type="primary", key="apply_csv_import"
                    ):
                        applied_groups = 0
                        applied_rands = 0
                        for _, row in import_df.iterrows():
                            pid = str(row[id_col])
                            if pid in participant_ids:
                                if use_group and get_pandas().notna(row[group_col]):
                                    new_group = str(row[group_col])
                                    # Create group if it doesn't exist
                                    if new_group not in st.session_state.groups:
                                        st.session_state.groups[new_group] = {
                                            "label": new_group,
                                            "expected_events": {},
                                            "selected_sections": [],
                                        }
                                    st.session_state.participant_groups[pid] = new_group
                                    applied_groups += 1
                                if use_rand and get_pandas().notna(row[rand_col]):
                                    new_rand = str(row[rand_col])
                                    # Auto-create event sequence if it doesn't exist
                                    if (
                                        new_rand
                                        and new_rand
                                        not in st.session_state.event_sequences
                                    ):
                                        st.session_state.event_sequences[new_rand] = {
                                            "label": new_rand,
                                            "condition_order": [
                                                "condition_a",
                                                "condition_b",
                                                "condition_c",
                                            ],
                                        }
                                    st.session_state.participant_randomizations[pid] = (
                                        new_rand
                                    )
                                    applied_rands += 1

                        # Save event sequences if new ones were created
                        save_event_sequences(st.session_state.event_sequences)

                        # Save and clear all caches to force table rebuild
                        save_participant_data()
                        cached_load_participants.clear()
                        cached_build_participant_table.clear()
                        # Clear the DataFrame cache too
                        if "_df_participants_cache_key" in st.session_state:
                            del st.session_state._df_participants_cache_key

                        show_toast(
                            f"Applied {applied_groups} group and {applied_rands} randomization assignments",
                            icon="success",
                        )
                        st.rerun()
                elif id_col:
                    st.info(
                        "Select at least one column to import (Group or Randomization)"
                    )
            except Exception as e:
                st.error(f"Error reading CSV: {e}")

    # Manage Labels Section
    with st.expander("Manage Group & Randomization Labels", expanded=False):
        st.markdown("Add display labels for your groups and randomization conditions.")

        col_labels1, col_labels2 = st.columns(2)

        with col_labels1:
            st.markdown("**Group Labels**")
            # Show all groups with their labels
            groups_changed = False
            for group_name in list(st.session_state.groups.keys()):
                group_data = st.session_state.groups[group_name]
                current_label = group_data.get("label", group_name)
                new_label = st.text_input(
                    f"{group_name}",
                    value=current_label,
                    key=f"group_label_{group_name}",
                    label_visibility="visible",
                )
                if new_label != current_label:
                    st.session_state.groups[group_name]["label"] = new_label
                    groups_changed = True

            if groups_changed:
                auto_save_config()
                show_toast("Group labels saved", icon="success")

        with col_labels2:
            st.markdown("**Randomization Labels**")

            # Get all unique randomization values
            unique_randomizations = set(
                st.session_state.participant_randomizations.values()
            )
            unique_randomizations.discard("")  # Remove empty string

            # Get event sequence IDs
            sequence_ids = set(st.session_state.get("event_sequences", {}).keys())

            if unique_randomizations:
                # Show sequence-based randomizations (read-only, from Setup)
                sequence_values = sorted(unique_randomizations & sequence_ids)
                custom_values = sorted(unique_randomizations - sequence_ids)

                if sequence_values:
                    st.caption("From Event Sequences (edit in Setup > Sequences):")
                    for rand_value in sequence_values:
                        seq_label = st.session_state.event_sequences.get(
                            rand_value, {}
                        ).get("label", rand_value)
                        st.text_input(
                            f"{rand_value}",
                            value=seq_label,
                            key=f"rand_label_ro_{rand_value}",
                            disabled=True,
                            label_visibility="visible",
                        )

                if custom_values:
                    st.caption("Custom values (editable):")
                    rand_changed = False
                    for rand_value in custom_values:
                        current_label = st.session_state.get(
                            "randomization_labels", {}
                        ).get(rand_value, rand_value)
                        new_label = st.text_input(
                            f"{rand_value}",
                            value=current_label,
                            key=f"rand_label_{rand_value}",
                            label_visibility="visible",
                        )
                        if new_label != current_label:
                            if "randomization_labels" not in st.session_state:
                                st.session_state.randomization_labels = {}
                            st.session_state.randomization_labels[rand_value] = (
                                new_label
                            )
                            rand_changed = True

                    if rand_changed:
                        save_participant_data()
                        show_toast("Randomization labels saved", icon="success")
            else:
                st.caption("No randomization values assigned yet.")

    # Download button (save is now automatic)
    csv_participants = df_participants.to_csv(index=False)
    st.download_button(
        label="Download Participants CSV",
        data=csv_participants,
        file_name="participants_overview.csv",
        mime="text/csv",
        width="content",
    )
    st.caption(
        "Group and randomization assignments save automatically when changed in the table."
    )


def render_settings_panel():
    """Render the settings panel in the sidebar."""
    # Load current settings
    if "app_settings" not in st.session_state:
        st.session_state.app_settings = load_settings()

    settings = st.session_state.app_settings
    plot_opts = settings.get("plot_options", DEFAULT_SETTINGS["plot_options"])

    # Theme toggle - CSS-only instant switching (no page reload)
    st.caption("**Theme**")
    import streamlit.components.v1 as components

    # CSS-only theme toggle - instant switching via class toggle
    components.html(
        """
        <style>
            .theme-toggle-container {
                display: flex;
                gap: 8px;
            }
            .theme-btn {
                flex: 1;
                padding: 0.4rem 0.8rem;
                border-radius: 6px;
                cursor: pointer;
                font-size: 14px;
                font-family: inherit;
                transition: all 0.2s;
            }
            .light-btn {
                background: #f0f2f6;
                border: 1px solid #ccc;
                color: #31333F;
            }
            .dark-btn {
                background: #262730;
                border: 1px solid #555;
                color: #fafafa;
            }
            .theme-btn:hover { opacity: 0.8; }
            .theme-btn.active {
                outline: 2px solid #2E86AB;
                outline-offset: 1px;
            }
        </style>
        <script>
            (function() {
                // Get the parent document (Streamlit app)
                var parentDoc = window.parent.document;
                var htmlEl = parentDoc.documentElement;

                // Check saved preference and apply immediately
                var savedTheme = window.parent.localStorage.getItem('music-hrv-theme');
                if (savedTheme === 'dark') {
                    htmlEl.classList.add('dark-theme');
                } else {
                    htmlEl.classList.remove('dark-theme');
                }

                // First-load bridge: if dark mode is saved but the URL has
                // no theme param yet, set it so the next Streamlit rerun
                // bakes the right Plotly bg colour in. Without this the
                // user lands in dark mode with WHITE plot canvases until
                // they toggle.
                try {
                    var p0 = new URLSearchParams(window.parent.location.search);
                    if (savedTheme && !p0.get('theme')) {
                        p0.set('theme', savedTheme);
                        window.parent.history.replaceState(
                            null, '',
                            window.parent.location.pathname + '?' + p0.toString()
                        );
                    }
                } catch(e) {}

                // Update button active states
                function updateButtons() {
                    var isDark = htmlEl.classList.contains('dark-theme');
                    var lightBtn = document.querySelector('.light-btn');
                    var darkBtn = document.querySelector('.dark-btn');
                    if (lightBtn && darkBtn) {
                        lightBtn.classList.toggle('active', !isDark);
                        darkBtn.classList.toggle('active', isDark);
                    }
                }

                // Persist the theme choice as a URL query param so the
                // Python side picks it up on the next rerun and the
                // Plotly plots get the right bg colour from the start.
                function _setThemeQueryParam(theme) {
                    try {
                        var p = new URLSearchParams(window.parent.location.search);
                        p.set('theme', theme);
                        window.parent.history.replaceState(
                            null, '',
                            window.parent.location.pathname + '?' + p.toString()
                        );
                    } catch(e) {}
                }

                // Switch to light theme
                window.switchToLightTheme = function() {
                    htmlEl.classList.remove('dark-theme');
                    window.parent.localStorage.setItem('music-hrv-theme', 'light');
                    _setThemeQueryParam('light');
                    // Also set Streamlit's theme for data grids (use 'Custom' to keep using config.toml)
                    var lightTheme = {
                        name: 'Custom',
                        themeInput: {
                            primaryColor: '#2E86AB',
                            backgroundColor: '#FFFFFF',
                            secondaryBackgroundColor: '#F0F2F6',
                            textColor: '#31333F',
                            base: 'light'
                        }
                    };
                    window.parent.localStorage.setItem('stActiveTheme-/-v1', JSON.stringify(lightTheme));
                    updateButtons();
                    updatePlotlyTheme('light');
                };

                // Switch to dark theme
                window.switchToDarkTheme = function() {
                    htmlEl.classList.add('dark-theme');
                    window.parent.localStorage.setItem('music-hrv-theme', 'dark');
                    _setThemeQueryParam('dark');
                    // Also set Streamlit's theme for data grids (use 'Custom' to keep using config.toml)
                    var darkTheme = {
                        name: 'Custom',
                        themeInput: {
                            primaryColor: '#2E86AB',
                            backgroundColor: '#0E1117',
                            secondaryBackgroundColor: '#262730',
                            textColor: '#FAFAFA',
                            base: 'dark'
                        }
                    };
                    window.parent.localStorage.setItem('stActiveTheme-/-v1', JSON.stringify(darkTheme));
                    updateButtons();
                    updatePlotlyTheme('dark');
                };

                // Update Plotly charts to match theme (including those in iframes)
                function updatePlotlyTheme(theme) {
                    var isDark = theme === 'dark';
                    var bgColor = isDark ? '#0E1117' : '#FFFFFF';
                    var gridColor = isDark ? 'rgba(255,255,255,0.1)' : 'rgba(0,0,0,0.1)';
                    var textColor = isDark ? '#FAFAFA' : '#31333F';
                    var lineColor = isDark ? '#3D3D4D' : '#E5E5E5';

                    function updatePlot(plot, Plotly) {
                        if (Plotly && plot.data) {
                            try {
                                Plotly.relayout(plot, {
                                    'paper_bgcolor': bgColor,
                                    'plot_bgcolor': bgColor,
                                    'font.color': textColor,
                                    'title.font.color': textColor,
                                    'xaxis.gridcolor': gridColor,
                                    'xaxis.linecolor': lineColor,
                                    'xaxis.tickfont.color': textColor,
                                    'xaxis.title.font.color': textColor,
                                    'yaxis.gridcolor': gridColor,
                                    'yaxis.linecolor': lineColor,
                                    'yaxis.tickfont.color': textColor,
                                    'yaxis.title.font.color': textColor,
                                    'legend.font.color': textColor
                                });
                            } catch(e) {}
                        }
                    }

                    // Update plots in main document
                    var plots = parentDoc.querySelectorAll('.js-plotly-plot');
                    plots.forEach(function(plot) {
                        updatePlot(plot, window.parent.Plotly);
                    });

                    // Also update plots inside iframes (for plotly_events component)
                    var iframes = parentDoc.querySelectorAll('iframe');
                    iframes.forEach(function(iframe) {
                        try {
                            var iframeDoc = iframe.contentDocument || iframe.contentWindow.document;
                            var iframePlots = iframeDoc.querySelectorAll('.js-plotly-plot');
                            var iframePlotly = iframe.contentWindow.Plotly;
                            iframePlots.forEach(function(plot) {
                                updatePlot(plot, iframePlotly);
                            });
                        } catch(e) {} // Cross-origin iframes will throw
                    });
                }

                // Initialize on load
                setTimeout(function() {
                    updateButtons();
                    // Apply saved theme to any existing Plotly charts
                    var savedTheme = window.parent.localStorage.getItem('music-hrv-theme') || 'light';
                    updatePlotlyTheme(savedTheme);
                }, 100);
                // Note: MutationObserver for Plotly updates is in apply_custom_css() - no need to duplicate
            })();
        </script>
        <div class="theme-toggle-container">
            <button class="theme-btn light-btn" onclick="switchToLightTheme()">Light</button>
            <button class="theme-btn dark-btn" onclick="switchToDarkTheme()">Dark</button>
        </div>
    """,
        height=45,
    )

    # Live accent color picker
    st.caption("**Accent Color**")
    saved_accent = settings.get("accent_color", "#2E86AB")

    # Color picker with live update via JavaScript
    components.html(
        f"""
        <style>
            .color-picker-container {{
                display: flex;
                align-items: center;
                gap: 10px;
            }}
            .color-input {{
                width: 50px;
                height: 32px;
                border: none;
                border-radius: 4px;
                cursor: pointer;
                padding: 0;
            }}
            .color-hex {{
                font-family: monospace;
                font-size: 14px;
                color: inherit;
                background: transparent;
                border: 1px solid #ccc;
                border-radius: 4px;
                padding: 4px 8px;
                width: 80px;
            }}
        </style>
        <script>
            function updateAccentColor(color) {{
                var parentDoc = window.parent.document;
                var root = parentDoc.documentElement;

                // Update CSS custom properties
                root.style.setProperty('--accent-primary', color);

                // Calculate hover color (slightly darker)
                var hoverColor = adjustBrightness(color, -20);
                root.style.setProperty('--accent-hover', hoverColor);

                // Save to localStorage
                window.parent.localStorage.setItem('music-hrv-accent', color);

                // Update hex display
                var hexInput = document.getElementById('color-hex-input');
                if (hexInput) hexInput.value = color;

                // Inject dynamic CSS to override Streamlit's st-* classes
                var styleId = 'music-hrv-accent-override';
                var existingStyle = parentDoc.getElementById(styleId);
                if (existingStyle) existingStyle.remove();

                var styleTag = parentDoc.createElement('style');
                styleTag.id = styleId;
                styleTag.textContent = `
                    /* Dynamic accent color override for Streamlit components */
                    .stCheckbox label > span:first-child,
                    .stCheckbox span[class*="st-ch"],
                    .stCheckbox span[class*="st-c"]:first-child {{
                        background-color: ${{color}} !important;
                        border-color: ${{color}} !important;
                    }}
                    .stCheckbox input:not(:checked) + span,
                    .stCheckbox input[aria-checked="false"] + span {{
                        background-color: var(--input-bg, #fff) !important;
                        border-color: var(--input-border, #ccc) !important;
                    }}
                    .stTabs [data-baseweb="tab"][aria-selected="true"],
                    .stTabs button[role="tab"][aria-selected="true"] {{
                        color: ${{color}} !important;
                        border-bottom-color: ${{color}} !important;
                    }}
                    .stTabs [data-baseweb="tab-highlight"] {{
                        background-color: ${{color}} !important;
                    }}
                    .stButton > button {{
                        background-color: ${{color}} !important;
                    }}
                    .stButton > button:hover {{
                        background-color: ${{hoverColor}} !important;
                    }}
                `;
                parentDoc.head.appendChild(styleTag);

                // Update Plotly charts accent colors if present
                var plots = parentDoc.querySelectorAll('.js-plotly-plot');
                plots.forEach(function(plot) {{
                    if (window.parent.Plotly && plot.data) {{
                        // Update trace colors if they use the accent
                        plot.data.forEach(function(trace, i) {{
                            if (trace.marker && trace.marker.color === '#2E86AB') {{
                                window.parent.Plotly.restyle(plot, {{'marker.color': color}}, [i]);
                            }}
                        }});
                    }}
                }});
            }}

            function adjustBrightness(hex, percent) {{
                var num = parseInt(hex.slice(1), 16);
                var r = Math.min(255, Math.max(0, (num >> 16) + percent));
                var g = Math.min(255, Math.max(0, ((num >> 8) & 0x00FF) + percent));
                var b = Math.min(255, Math.max(0, (num & 0x0000FF) + percent));
                return '#' + (0x1000000 + r * 0x10000 + g * 0x100 + b).toString(16).slice(1);
            }}

            // Load saved accent color on init
            (function() {{
                var savedAccent = window.parent.localStorage.getItem('music-hrv-accent') || '{saved_accent}';
                updateAccentColor(savedAccent);
                document.getElementById('color-picker').value = savedAccent;
                document.getElementById('color-hex-input').value = savedAccent;
            }})();

            function onHexInput(e) {{
                var hex = e.target.value;
                if (/^#[0-9A-Fa-f]{{6}}$/.test(hex)) {{
                    document.getElementById('color-picker').value = hex;
                    updateAccentColor(hex);
                }}
            }}
        </script>
        <div class="color-picker-container">
            <input type="color" id="color-picker" class="color-input"
                   value="{saved_accent}"
                   onchange="updateAccentColor(this.value)"
                   oninput="updateAccentColor(this.value)">
            <input type="text" id="color-hex-input" class="color-hex"
                   value="{saved_accent}"
                   onchange="onHexInput(event)"
                   placeholder="#2E86AB">
        </div>
    """,
        height=45,
    )

    st.caption("**Default Data Folder**")
    new_folder = st.text_input(
        "Data folder path",
        value=settings.get("data_folder", ""),
        key="settings_data_folder",
        placeholder="Leave empty for file picker",
        label_visibility="collapsed",
    )
    new_auto_load = st.checkbox(
        "Auto-load on startup",
        value=settings.get("auto_load", False),
        key="settings_auto_load",
        help="Automatically load data from the default folder when the app starts",
    )

    st.caption("**Plot Defaults**")
    new_resolution = st.slider(
        "Default resolution",
        min_value=1000,
        max_value=100000,
        value=settings.get("plot_resolution", 100000),
        step=1000,
        key="settings_resolution",
        help="Default number of points to show. Defaults to 100k (effectively all data for typical HRV recordings).",
    )

    new_gap_threshold = st.slider(
        "Gap threshold (s)",
        min_value=1.0,
        max_value=60.0,
        value=float(plot_opts.get("gap_threshold", 15.0)),
        step=1.0,
        key="settings_gap_threshold",
    )

    st.caption("**Show by default**")
    col1, col2 = st.columns(2)
    with col1:
        new_show_events = st.checkbox(
            "Events",
            value=plot_opts.get("show_events", True),
            key="settings_show_events",
        )
        new_show_exclusions = st.checkbox(
            "Exclusions",
            value=plot_opts.get("show_exclusions", True),
            key="settings_show_exclusions",
        )
        new_show_gaps = st.checkbox(
            "Gaps", value=plot_opts.get("show_gaps", True), key="settings_show_gaps"
        )
    with col2:
        new_show_music_sec = st.checkbox(
            "Sections",
            value=plot_opts.get(
                "show_condition_sections", plot_opts.get("show_music_sections", True)
            ),
            key="settings_show_music_sec",
        )
        new_show_artifacts = st.checkbox(
            "Artifacts",
            value=plot_opts.get("show_artifacts", False),
            key="settings_show_artifacts",
        )
        new_show_variability = st.checkbox(
            "Variability",
            value=plot_opts.get("show_variability", False),
            key="settings_show_variability",
        )

    st.caption("**Color Theme**")
    from rrational.gui.color_scheme import ColorScheme, PRESET_THEMES, get_preset_names

    preset_names = ["Custom"] + get_preset_names()
    current_preset = plot_opts.get(
        "color_preset", settings.get("color_preset", "Scientific")
    )
    if current_preset not in preset_names:
        current_preset = "Scientific"

    selected_preset = st.selectbox(
        "Preset",
        preset_names,
        index=preset_names.index(current_preset)
        if current_preset in preset_names
        else 1,
        key="settings_color_preset",
        help="Choose a color scheme or select 'Custom' to pick individual colors",
    )

    # Load colors from preset or current config
    if selected_preset != "Custom" and selected_preset in PRESET_THEMES:
        scheme = PRESET_THEMES[selected_preset]
    else:
        scheme = ColorScheme.from_dict(plot_opts.get("colors", {}))

    is_custom = selected_preset == "Custom"

    st.caption("**Plot Colors**")
    col1, col2, col3 = st.columns(3)
    with col1:
        new_rr_line = st.color_picker(
            "RR Line", value=scheme.rr_line, key="sc_rr_line", disabled=not is_custom
        )
        new_nn_line = st.color_picker(
            "NN Line", value=scheme.nn_line, key="sc_nn_line", disabled=not is_custom
        )
    with col2:
        new_artifact = st.color_picker(
            "Artifact",
            value=scheme.artifact,
            key="sc_artifact",
            disabled=not is_custom,
        )
        new_exclusion = st.color_picker(
            "Exclude",
            value=scheme.exclusion,
            key="sc_exclusion",
            disabled=not is_custom,
        )
    with col3:
        new_event = st.color_picker(
            "Event", value=scheme.event_marker, key="sc_event", disabled=not is_custom
        )
        new_section = st.color_picker(
            "Section",
            value=scheme.section_border,
            key="sc_section",
            disabled=not is_custom,
        )

    # Save button
    if st.button("Save Settings", key="save_settings_btn", width="stretch"):
        # Validate auto_load requires folder to be set
        if new_auto_load and not new_folder:
            st.error(
                "Auto-load requires a data folder to be set. Please enter a folder path above."
            )
            st.stop()

        # Validate folder exists if set
        if new_folder:
            folder_path = Path(new_folder)
            if not folder_path.exists():
                st.warning(
                    f"Folder not found: {new_folder}. Auto-load will fail until the folder exists."
                )
            elif not folder_path.is_dir():
                st.error(f"Path is not a folder: {new_folder}")
                st.stop()

        new_settings = {
            "data_folder": new_folder,
            "auto_load": new_auto_load,
            "plot_resolution": new_resolution,
            "plot_options": {
                "show_events": new_show_events,
                "show_exclusions": new_show_exclusions,
                "show_condition_sections": new_show_music_sec,
                "show_condition_events": plot_opts.get(
                    "show_condition_events", plot_opts.get("show_music_events", False)
                ),
                "show_artifacts": new_show_artifacts,
                "show_variability": new_show_variability,
                "show_gaps": new_show_gaps,
                "gap_threshold": new_gap_threshold,
                "colors": (
                    ColorScheme(
                        rr_line=new_rr_line,
                        artifact=new_artifact,
                        nn_line=new_nn_line,
                        exclusion=new_exclusion,
                        event_marker=new_event,
                        section_border=new_section,
                    ).to_dict()
                    if is_custom
                    else scheme.to_dict()
                ),
                "color_preset": selected_preset,
            },
        }
        save_settings(new_settings)
        st.session_state.app_settings = new_settings
        st.toast("Settings saved!")


@st.fragment
def render_rr_plot_fragment(participant_id: str):
    """Render the RR interval plot as a fragment to prevent full page reruns.

    This fragment reads from session state:
    - plot_data_{participant_id}: Plot data (complete, thinned when drawn)
    - participant_events[participant_id]: Events to display
    - gaps_{participant_id}: Gap detection results (optional)

    When plot options change, only this fragment reruns, not the entire page.
    """
    plot_data_key = f"plot_data_{participant_id}"
    if plot_data_key not in st.session_state:
        st.warning("Plot data not loaded yet.")
        return

    plot_data = st.session_state[plot_data_key]
    stored_data = st.session_state.participant_events.get(participant_id, {})

    # Get plotly (lazy import)
    go, plotly_events = get_plotly()
    if go is None:
        st.warning(
            "Plotly is not installed. Please install it with: `pip install plotly streamlit-plotly-events`"
        )
        return

    # Always use Scattergl for performance
    ScatterType = go.Scattergl

    # Determine source_app (check plot_data first, then fall back to summary)
    source_app = plot_data.get("source_app")
    if not source_app:
        # Fall back to checking the summary
        summary = get_summary_dict().get(participant_id)
        source_app = (
            getattr(summary, "source_app", "HRV Logger") if summary else "HRV Logger"
        )
    is_vns_data = source_app == "VNS Analyse"

    # Check interaction mode for timestamp transformation
    plot_mode_key = f"plot_mode_{participant_id}"
    current_mode = st.session_state.get(plot_mode_key, "Add Events")
    use_sequential_timestamps = current_mode == "Signal Inspection" and not is_vns_data

    # Original timestamps are always available for event alignment
    original_timestamps = plot_data["timestamps"]

    # Pre-calculated sequential timestamps from cached_get_plot_data
    # These are calculated from FULL data before downsampling
    sequential_timestamps = plot_data.get("sequential_timestamps", [])

    # Build real-to-sequential mapping for event alignment
    real_to_sequential_map = None
    if use_sequential_timestamps and sequential_timestamps:
        real_to_sequential_map = list(zip(original_timestamps, sequential_timestamps))
        # Use sequential timestamps for plotting
        plot_data = dict(plot_data)  # Make a copy
        plot_data["timestamps"] = sequential_timestamps
        plot_data["original_timestamps"] = original_timestamps

    # Check if VNS data has multiple files (enables gap detection between files)
    vns_has_multiple_files = st.session_state.get(
        f"vns_multiple_files_{participant_id}", False
    )

    # Show source info
    if is_vns_data:
        if vns_has_multiple_files:
            st.info(
                f"**Data source: {source_app}** - Multiple files merged, gap detection enabled between recordings"
            )
        else:
            st.info(
                f"**Data source: {source_app}** - Gap detection disabled (single file, timestamps synthesized)"
            )
            # Force clear any old gap data for single-file VNS
            st.session_state[f"gaps_{participant_id}"] = {
                "gaps": [],
                "total_gaps": 0,
                "total_gap_duration_s": 0.0,
                "gap_ratio": 0.0,
                "vns_note": True,
            }

    # Keyboard shortcuts are registered OUTSIDE this fragment by main() via
    # _setup_inspection_shortcuts(participant_id). Placing them here forced
    # fragment-only reruns and the 'Plot interaction' radio (in main()) never
    # picked up the new mode.

    # Signal Inspection mode UI controls
    if current_mode == "Signal Inspection":
        zoom_key = f"inspection_zoom_{participant_id}"

        # Compact zoom controls
        col_zoom, col_auto, col_info = st.columns([2, 1, 3])
        with col_zoom:
            if st.button(
                "Inspection Zoom",
                key=f"frag_zoom_btn_{participant_id}",
                help="Reset Y-axis to 400-1200ms, X to 60s window (press I)",
            ):
                st.session_state[zoom_key] = {
                    "y_min": 400,
                    "y_max": 1200,
                    "x_window_seconds": 60,
                    "center_on_mean": True,
                }
        with col_auto:
            if zoom_key in st.session_state:
                if st.button(
                    "Auto",
                    key=f"frag_clear_zoom_{participant_id}",
                    help="Return to auto-scaling",
                ):
                    del st.session_state[zoom_key]
        with col_info:
            st.caption("Drag to pan, scroll to zoom, I / arrow keys")

    # Quick Save for Analysis expander (available in all modes)
    with st.expander("Quick Save for Analysis", expanded=False):
        # Check for existing .rrational files
        from rrational.gui.rrational_export import find_rrational_files
        from rrational.gui.persistence import (
            load_artifact_corrections,
            save_artifact_corrections,
        )

        data_dir_save = st.session_state.get("data_dir", "")
        project_path_save = st.session_state.get("current_project")
        existing_ready_files = find_rrational_files(
            participant_id, data_dir_save, project_path_save
        )

        if existing_ready_files:
            st.success(
                f"**{len(existing_ready_files)} .rrational file(s) saved** for this participant"
            )
            with st.expander("View saved files", expanded=False):
                for f in existing_ready_files:
                    segment = f.stem.replace(f"{participant_id}_", "") or "full"
                    mod_time = f.stat().st_mtime
                    from datetime import datetime

                    mod_str = datetime.fromtimestamp(mod_time).strftime(
                        "%Y-%m-%d %H:%M"
                    )
                    st.caption(f"• **{segment}** - {f.name} ({mod_str})")

        # Save Artifact Corrections button (more accessible location)
        st.markdown("---")
        st.markdown("**Save Artifact Markings**")
        st.caption("Save your artifact markings to continue in future sessions")

        manual_artifacts_save = st.session_state.get(
            f"manual_artifacts_{participant_id}", []
        )
        artifact_exclusions_save = st.session_state.get(
            f"artifact_exclusions_{participant_id}", set()
        )
        artifact_data_save = st.session_state.get(f"artifacts_{participant_id}", {})
        algo_indices_save = artifact_data_save.get("artifact_indices", [])

        n_manual_save = len(manual_artifacts_save)
        n_excluded_save = (
            len(artifact_exclusions_save) if artifact_exclusions_save else 0
        )
        n_algo_save = len(algo_indices_save)
        has_corrections_save = (
            n_manual_save > 0
            or n_excluded_save > 0
            or n_algo_save > 0
            or found_nothing(artifact_data_save)
        )

        saved_corrections_check = load_artifact_corrections(
            participant_id, data_dir_save, project_path_save
        )
        has_saved_corrections = saved_corrections_check is not None

        if has_corrections_save:
            # Build summary text
            parts = []
            if n_algo_save > 0:
                parts.append(f"{n_algo_save} algorithm")
            if n_manual_save > 0:
                parts.append(f"{n_manual_save} manual")
            if n_excluded_save > 0:
                parts.append(f"{n_excluded_save} excluded")
            st.write(" + ".join(parts) or "No artifacts detected")

            # Get section_key for display
            section_key_save = artifact_data_save.get("section_key", "_full")
            section_display = (
                "Full recording" if section_key_save == "_full" else section_key_save
            )
            if section_key_save.startswith("custom_"):
                section_display = "Custom range"
            elif section_key_save == "_all_validated":
                sections_list = artifact_data_save.get("scope", {}).get("sections", [])
                section_display = f"All validated ({len(sections_list)} sections)"

            if section_key_save != "_full":
                st.caption(f"Scope: {section_display}")

            if st.button(
                "Save Artifact Corrections",
                key=f"sidebar_save_artifacts_{participant_id}",
                type="primary",
                width="stretch",
            ):
                # Import datetime at the top of the save block for all paths
                from datetime import datetime
                from rrational.gui.persistence import save_nn_intervals

                if newer_inspector_marks(
                    participant_id, data_dir_save, project_path_save
                ):
                    st.error(NEWER_MARKS_MESSAGE)
                    st.stop()

                # Check if we have per-section results from "all_validated" detection
                sections_results = artifact_data_save.get("sections_results")

                if sections_results:
                    sections_saved = save_section_results(
                        participant_id,
                        artifact_data_save,
                        manual_artifacts_save,
                        artifact_exclusions_save,
                        data_dir_save,
                        project_path_save,
                    )
                    renew_outdated_sections(
                        participant_id,
                        manual_artifacts_save,
                        artifact_exclusions_save,
                        data_dir_save,
                        project_path_save,
                    )

                    st.success(f"Saved artifacts and NN for {sections_saved} sections!")
                    st.rerun()

                else:
                    # Standard single-scope save (not all_validated)
                    # Get algorithm method and threshold info
                    algo_method = artifact_data_save.get("method", None)
                    algo_threshold = artifact_data_save.get("threshold", None)
                    # Get scope (v1.2+ feature)
                    scope_save = artifact_data_save.get("scope", None)
                    # Get segment_beats for segmented methods
                    segment_beats_save = artifact_data_save.get("segment_beats", None)
                    # Get indices_by_type for artifact type categorization
                    indices_by_type_save = artifact_data_save.get(
                        "indices_by_type", None
                    )

                    # Get corrected_rr for NN intervals (saved separately)
                    corrected_rr_save = artifact_data_save.get("corrected_rr")

                    # Save artifact info (indices only, no corrected RR data)
                    save_artifact_corrections(
                        participant_id,
                        manual_artifacts=manual_artifacts_save,
                        artifact_exclusions=artifact_exclusions_save,
                        data_dir=data_dir_save,
                        project_path=project_path_save,
                        algorithm_artifacts=algo_indices_save
                        if algo_indices_save
                        else None,
                        algorithm_method=algo_method,
                        algorithm_threshold=algo_threshold,
                        scope=scope_save,
                        section_key=section_key_save,
                        segment_beats=segment_beats_save,
                        indices_by_type=indices_by_type_save,
                        segment_boundaries=artifact_data_save.get("segment_boundaries"),
                    )
                    renew_outdated_sections(
                        participant_id,
                        manual_artifacts_save,
                        artifact_exclusions_save,
                        data_dir_save,
                        project_path_save,
                    )

                    # Also save corrected NN intervals if available
                    from rrational.gui.persistence import save_nn_intervals

                    corrected_rr = corrected_rr_save
                    # Use timestamps from artifact data (scoped), not plot data
                    timestamps_for_nn = artifact_data_save.get(
                        "corrected_timestamps", []
                    )
                    # Get original RR values from artifact data if available
                    rr_values_for_nn = artifact_data_save.get("original_rr")
                    corrected_rr, timestamps_for_nn, rr_values_for_nn = (
                        slice_nn_to_scope(
                            scope_save,
                            corrected_rr,
                            timestamps_for_nn,
                            rr_values_for_nn,
                        )
                    )

                    nn_saved = False
                    nn_save_reason = ""

                    # Debug: Check what data we have
                    has_corrected = corrected_rr is not None
                    len_corrected = len(corrected_rr) if corrected_rr else 0
                    len_timestamps = len(timestamps_for_nn) if timestamps_for_nn else 0

                    if not has_corrected:
                        nn_save_reason = "Re-run detection to generate NN intervals"
                    elif len_corrected == 0:
                        nn_save_reason = "Re-run detection to generate NN intervals"
                    elif len_timestamps == 0:
                        nn_save_reason = "No timestamp data available"
                    elif len_corrected != len_timestamps:
                        nn_save_reason = (
                            "Data changed since detection - re-run detection"
                        )
                    else:
                        # All checks passed - save NN intervals
                        # Get scope offset to convert global indices to local
                        scope_offset = 0
                        scope_info = artifact_data_save.get("scope", {})
                        if scope_info:
                            scope_offset = scope_info.get("offset", 0)

                        # Determine which intervals were corrected (convert to LOCAL indices)
                        global_artifact_indices = (
                            set(algo_indices_save)
                            | set(
                                art.get("plot_idx", -1) for art in manual_artifacts_save
                            )
                        ) - (
                            artifact_exclusions_save
                            if artifact_exclusions_save
                            else set()
                        )
                        # Convert global indices to local indices within the scope
                        local_artifact_indices = {
                            idx - scope_offset
                            for idx in global_artifact_indices
                            if idx >= scope_offset
                            and idx < scope_offset + len(corrected_rr)
                        }

                        # Use original RR if available, otherwise use corrected (can't detect changes)
                        original_known = rr_values_for_nn is not None and len(
                            rr_values_for_nn
                        ) == len(corrected_rr)
                        if not original_known:
                            rr_values_for_nn = corrected_rr  # Fallback

                        if original_known:
                            corrected_rr = nn_from_final_artifacts(
                                rr_values_for_nn,
                                corrected_rr,
                                local_artifact_indices,
                                [
                                    i - scope_offset
                                    for i in detection_segment_starts(
                                        artifact_data_save
                                    )
                                ],
                            )

                        # Build NN intervals data
                        nn_intervals_data = []
                        corrections_list = []
                        for i, (ts, rr_orig, rr_corr) in enumerate(
                            zip(timestamps_for_nn, rr_values_for_nn, corrected_rr)
                        ):
                            was_corrected = (
                                i in local_artifact_indices
                                and abs(rr_orig - rr_corr) > 1
                            )
                            # Compact format: [timestamp_ms, nn_ms, was_corrected]
                            ts_ms = (
                                int((ts - timestamps_for_nn[0]).total_seconds() * 1000)
                                if hasattr(ts, "total_seconds")
                                or hasattr(timestamps_for_nn[0], "total_seconds")
                                else 0
                            )
                            if hasattr(ts, "timestamp") and hasattr(
                                timestamps_for_nn[0], "timestamp"
                            ):
                                ts_ms = int(
                                    (ts - timestamps_for_nn[0]).total_seconds() * 1000
                                )
                            nn_intervals_data.append(
                                [ts_ms, round(rr_corr, 1), was_corrected]
                            )

                            if was_corrected:
                                corrections_list.append(
                                    {
                                        "nn_idx": i,
                                        "original_rr_ms": round(rr_orig, 1),
                                        "corrected_nn_ms": round(rr_corr, 1),
                                    }
                                )

                        nn_data = {
                            "correction_method": nn_correction_method(
                                algo_method,
                                rr_values_for_nn if original_known else None,
                                corrected_rr,
                            ),
                            "corrected_at": datetime.now().isoformat(),
                            "original_beat_count": len(corrected_rr),
                            "scope_offset": scope_offset,
                            "artifacts_removed": len(local_artifact_indices),
                            "intervals_corrected": len(corrections_list),
                            "final_nn_count": len(nn_intervals_data),
                            "intervals": nn_intervals_data,
                            "corrections": corrections_list,
                        }

                        # Check if we should auto-split to validated sections
                        auto_split = artifact_data_save.get(
                            "auto_split_to_sections", False
                        )

                        if auto_split:
                            # Auto-split: create separate NN files for each validated section
                            from rrational.gui.persistence import (
                                load_section_validations as load_vals_auto,
                            )

                            vals_auto = load_vals_auto(
                                participant_id, data_dir_save, project_path_save
                            )
                            valid_sections_auto = []
                            if vals_auto and vals_auto.get("sections"):
                                for sec_name, sec_data in vals_auto["sections"].items():
                                    if sec_data.get("is_valid"):
                                        valid_sections_auto.append((sec_name, sec_data))

                            if valid_sections_auto:
                                sections_saved_auto = 0
                                for sec_name, sec_data in valid_sections_auto:
                                    sec_start = sec_data.get("start_event", {}).get(
                                        "beat_idx", 0
                                    )
                                    sec_end = sec_data.get("end_event", {}).get(
                                        "beat_idx", 0
                                    )

                                    if sec_start < 0 or sec_end > len(corrected_rr):
                                        continue

                                    # Slice data for this section
                                    sec_corrected = corrected_rr[sec_start:sec_end]
                                    sec_timestamps = timestamps_for_nn[
                                        sec_start:sec_end
                                    ]
                                    sec_original = (
                                        rr_values_for_nn[sec_start:sec_end]
                                        if rr_values_for_nn
                                        else sec_corrected
                                    )

                                    # Find artifacts in this section
                                    sec_artifacts_local = {
                                        idx - sec_start
                                        for idx in local_artifact_indices
                                        if sec_start <= idx < sec_end
                                    }

                                    # Build section NN data
                                    sec_nn_intervals = []
                                    sec_corrections = []
                                    for i, (ts, rr_orig, rr_corr) in enumerate(
                                        zip(sec_timestamps, sec_original, sec_corrected)
                                    ):
                                        was_corr = (
                                            i in sec_artifacts_local
                                            and abs(rr_orig - rr_corr) > 1
                                        )
                                        ts_ms = 0
                                        if (
                                            hasattr(ts, "timestamp")
                                            and sec_timestamps
                                            and hasattr(sec_timestamps[0], "timestamp")
                                        ):
                                            ts_ms = int(
                                                (ts - sec_timestamps[0]).total_seconds()
                                                * 1000
                                            )
                                        sec_nn_intervals.append(
                                            [ts_ms, round(rr_corr, 1), was_corr]
                                        )
                                        if was_corr:
                                            sec_corrections.append(
                                                {
                                                    "nn_idx": i,
                                                    "original_rr_ms": round(rr_orig, 1),
                                                    "corrected_nn_ms": round(
                                                        rr_corr, 1
                                                    ),
                                                }
                                            )

                                    sec_nn_data = {
                                        "correction_method": nn_correction_method(
                                            algo_method,
                                            sec_original if original_known else None,
                                            sec_corrected,
                                        ),
                                        "corrected_at": datetime.now().isoformat(),
                                        "source_scope": "_full (auto-split)",
                                        "original_beat_count": len(sec_corrected),
                                        "artifacts_removed": len(sec_artifacts_local),
                                        "intervals_corrected": len(sec_corrections),
                                        "final_nn_count": len(sec_nn_intervals),
                                        "intervals": sec_nn_intervals,
                                        "corrections": sec_corrections,
                                    }
                                    save_nn_intervals(
                                        participant_id,
                                        sec_name,
                                        sec_nn_data,
                                        data_dir=data_dir_save,
                                        project_path=project_path_save,
                                    )
                                    sections_saved_auto += 1

                                nn_saved = True
                                nn_save_reason = (
                                    f"Auto-split to {sections_saved_auto} sections"
                                )
                            else:
                                nn_save_reason = "No validated sections for auto-split"
                        else:
                            # Normal save: single NN file for the scope
                            section_for_nn = (
                                section_key_save
                                if section_key_save != "_full"
                                else "_full"
                            )
                            save_nn_intervals(
                                participant_id,
                                section_for_nn,
                                nn_data,
                                data_dir=data_dir_save,
                                project_path=project_path_save,
                            )
                            nn_saved = True

                    # Update loaded_info to reflect current saved state
                    st.session_state[f"artifacts_loaded_info_{participant_id}"] = {
                        "saved_at": datetime.now().isoformat(),
                        "algorithm_method": algo_method,
                        "algorithm_threshold": algo_threshold,
                        "n_algorithm": n_algo_save,
                        "n_manual": n_manual_save,
                        "n_excluded": n_excluded_save,
                    }

                    if nn_saved:
                        st.success(
                            f"Saved artifacts + NN intervals ({len_corrected} beats)"
                        )
                    else:
                        st.warning(
                            f"Saved artifacts only. NN intervals not saved: {nn_save_reason}"
                        )
        elif has_saved_corrections:
            st.success("Artifact corrections saved")
        else:
            st.caption("No artifact markings yet")

        # "Apply to All Validated Sections" button
        # This creates separate NN files for each validated section from a broader detection scope
        artifact_data_apply = st.session_state.get(f"artifacts_{participant_id}", {})
        corrected_rr_apply = artifact_data_apply.get("corrected_rr")
        timestamps_apply = artifact_data_apply.get("corrected_timestamps", [])
        scope_apply = artifact_data_apply.get("scope", {})

        if corrected_rr_apply and len(corrected_rr_apply) == len(timestamps_apply):
            # Load validated sections
            from rrational.gui.persistence import (
                load_section_validations as load_vals_apply,
            )

            vals_apply = load_vals_apply(
                participant_id,
                st.session_state.get("data_dir"),
                st.session_state.get("current_project"),
            )
            valid_sections_apply = []
            if vals_apply and vals_apply.get("sections"):
                for sec_name, sec_data in vals_apply["sections"].items():
                    if sec_data.get("is_valid"):
                        valid_sections_apply.append((sec_name, sec_data))

            if len(valid_sections_apply) > 1:
                st.markdown("---")
                scope_name = scope_apply.get("name", "detection scope")
                st.caption(
                    f"Create NN files for each validated section from '{scope_name}'"
                )

                if st.button(
                    "Apply to All Sections",
                    key=f"apply_all_sections_{participant_id}",
                    help="Split corrected NN intervals into separate files per validated section",
                ):
                    from datetime import datetime
                    from rrational.gui.persistence import save_nn_intervals

                    scope_offset_apply = scope_apply.get("offset", 0)
                    scope_start_beat = scope_offset_apply

                    # Get artifact indices (local to scope)
                    algo_idx_apply = artifact_data_apply.get("artifact_indices", [])
                    manual_arts_apply = st.session_state.get(
                        f"manual_artifacts_{participant_id}", []
                    )
                    excl_apply = st.session_state.get(
                        f"artifact_exclusions_{participant_id}", set()
                    )

                    global_artifacts_apply = (
                        set(algo_idx_apply)
                        | set(a.get("plot_idx", -1) for a in manual_arts_apply)
                    ) - excl_apply

                    original_rr_apply = artifact_data_apply.get(
                        "original_rr", corrected_rr_apply
                    )
                    corrected_rr_apply, timestamps_apply, original_rr_apply = (
                        slice_nn_to_scope(
                            scope_apply,
                            corrected_rr_apply,
                            timestamps_apply,
                            original_rr_apply,
                        )
                    )
                    corrected_rr_apply = nn_from_final_artifacts(
                        original_rr_apply,
                        corrected_rr_apply,
                        {i - scope_offset_apply for i in global_artifacts_apply},
                        [
                            i - scope_offset_apply
                            for i in detection_segment_starts(artifact_data_apply)
                        ],
                    )
                    scope_end_beat = scope_offset_apply + len(corrected_rr_apply)
                    algo_method_apply = artifact_data_apply.get("method", "unknown")

                    sections_saved = 0
                    sections_skipped = []
                    ranges_apply = section_beat_ranges(vals_apply, original_timestamps)

                    for sec_name, _ in valid_sections_apply:
                        # Get section boundaries (beat indices)
                        if sec_name not in ranges_apply:
                            sections_skipped.append(f"{sec_name} (no beats)")
                            continue
                        sec_start_beat, sec_end_beat = ranges_apply[sec_name]

                        # Check if section is within scope
                        if (
                            sec_start_beat < scope_start_beat
                            or sec_end_beat > scope_end_beat
                        ):
                            sections_skipped.append(f"{sec_name} (outside scope)")
                            continue

                        # Calculate local indices within scope
                        local_start = sec_start_beat - scope_offset_apply
                        local_end = sec_end_beat - scope_offset_apply

                        if local_start < 0 or local_end > len(corrected_rr_apply):
                            sections_skipped.append(f"{sec_name} (boundary error)")
                            continue

                        # Slice the data for this section
                        sec_corrected = corrected_rr_apply[local_start:local_end]
                        sec_timestamps = timestamps_apply[local_start:local_end]
                        sec_original = (
                            original_rr_apply[local_start:local_end]
                            if original_rr_apply
                            else sec_corrected
                        )

                        # Find artifacts within this section (convert to section-local indices)
                        sec_artifacts_local = set()
                        for global_idx in global_artifacts_apply:
                            local_in_scope = global_idx - scope_offset_apply
                            if local_start <= local_in_scope < local_end:
                                sec_artifacts_local.add(local_in_scope - local_start)

                        # Build NN intervals for this section
                        nn_intervals = []
                        corrections = []
                        for i, (ts, rr_orig, rr_corr) in enumerate(
                            zip(sec_timestamps, sec_original, sec_corrected)
                        ):
                            was_corrected = (
                                i in sec_artifacts_local and abs(rr_orig - rr_corr) > 1
                            )
                            ts_ms = 0
                            if (
                                hasattr(ts, "timestamp")
                                and sec_timestamps
                                and hasattr(sec_timestamps[0], "timestamp")
                            ):
                                ts_ms = int(
                                    (ts - sec_timestamps[0]).total_seconds() * 1000
                                )
                            nn_intervals.append(
                                [ts_ms, round(rr_corr, 1), was_corrected]
                            )
                            if was_corrected:
                                corrections.append(
                                    {
                                        "nn_idx": i,
                                        "original_rr_ms": round(rr_orig, 1),
                                        "corrected_nn_ms": round(rr_corr, 1),
                                    }
                                )

                        nn_data = {
                            "correction_method": nn_correction_method(
                                algo_method_apply,
                                sec_original if original_rr_apply else None,
                                sec_corrected,
                            ),
                            "corrected_at": datetime.now().isoformat(),
                            "source_scope": scope_name,
                            "scope_offset": sec_start_beat,
                            "original_beat_count": len(sec_corrected),
                            "artifacts_removed": len(sec_artifacts_local),
                            "intervals_corrected": len(corrections),
                            "final_nn_count": len(nn_intervals),
                            "intervals": nn_intervals,
                            "corrections": corrections,
                        }

                        save_nn_intervals(
                            participant_id,
                            sec_name,
                            nn_data,
                            data_dir=st.session_state.get("data_dir"),
                            project_path=st.session_state.get("current_project"),
                        )
                        sections_saved += 1

                    if sections_saved > 0:
                        st.success(f"Created NN files for {sections_saved} sections")
                    if sections_skipped:
                        st.warning(f"Skipped: {', '.join(sections_skipped)}")
                    st.rerun()

        # Export NN as CSV button (easily accessible)
        st.markdown("---")
        st.markdown("**Export Corrected NN Intervals**")
        st.caption("Download CSV with artifact-corrected (interpolated) NN intervals")

        # Get current plot data
        plot_data_nn = st.session_state.get(f"plot_data_{participant_id}", {})
        artifact_data_nn = st.session_state.get(f"artifacts_{participant_id}", {})

        if plot_data_nn and "timestamps" in plot_data_nn:
            ts_nn = plot_data_nn["timestamps"]
            rr_nn = plot_data_nn["rr_values"]

            # Collect all artifact indices (algorithm + manual + exclusions reversed)
            algo_indices_nn = set(artifact_data_nn.get("artifact_indices", []))
            manual_indices_nn = set(
                art.get("plot_idx", -1) for art in manual_artifacts_save
            )
            # Remove excluded indices (user un-marked them)
            excluded_indices_nn = (
                artifact_exclusions_save if artifact_exclusions_save else set()
            )
            all_artifact_idx_nn = (
                algo_indices_nn | manual_indices_nn
            ) - excluded_indices_nn

            n_artifacts_nn = len(all_artifact_idx_nn)
            st.write(f"{len(ts_nn)} beats | {n_artifacts_nn} artifacts to correct")

            if st.button(
                "Export NN as CSV",
                key=f"sidebar_export_nn_{participant_id}",
                width="stretch",
            ):
                corrected_rr_nn = artifact_data_nn.get("corrected_rr", rr_nn)
                if corrected_rr_nn is None or len(corrected_rr_nn) != len(rr_nn):
                    corrected_rr_nn = rr_nn
                corrected_rr_nn = nn_from_final_artifacts(
                    rr_nn,
                    corrected_rr_nn,
                    all_artifact_idx_nn,
                    detection_segment_starts(artifact_data_nn),
                )

                # Create DataFrame for export
                import io

                export_data_nn = []
                for i, (ts, rr_orig, rr_corr) in enumerate(
                    zip(ts_nn, rr_nn, corrected_rr_nn)
                ):
                    ts_str = (
                        ts.strftime("%Y-%m-%d %H:%M:%S.%f")
                        if hasattr(ts, "strftime")
                        else str(ts)
                    )
                    is_art = i in all_artifact_idx_nn
                    art_source = ""
                    if is_art:
                        if i in manual_indices_nn:
                            art_source = "manual"
                        elif i in algo_indices_nn:
                            art_source = "algorithm"
                    export_data_nn.append(
                        {
                            "timestamp": ts_str,
                            "rr_ms": rr_orig,
                            "nn_ms": round(rr_corr, 1),
                            "is_artifact": is_art,
                            "artifact_source": art_source,
                        }
                    )

                df_nn = get_pandas().DataFrame(export_data_nn)

                # Store in session state for download
                csv_buffer_nn = io.StringIO()
                df_nn.to_csv(csv_buffer_nn, index=False)
                st.session_state[f"nn_csv_data_{participant_id}"] = (
                    csv_buffer_nn.getvalue()
                )
                st.session_state[f"nn_csv_ready_{participant_id}"] = True
                st.rerun()

            # Show download button if CSV is ready
            if st.session_state.get(f"nn_csv_ready_{participant_id}"):
                csv_data_nn = st.session_state.get(f"nn_csv_data_{participant_id}", "")
                st.download_button(
                    "Download NN CSV",
                    data=csv_data_nn,
                    file_name=f"{participant_id}_nn.csv",
                    mime="text/csv",
                    key=f"download_nn_{participant_id}",
                    type="primary",
                    width="stretch",
                )
        else:
            st.caption("Load participant data first")

        # Get validated sections for this participant
        from rrational.gui.persistence import (
            load_section_validations as load_validations_for_export,
        )

        validations_for_export = load_validations_for_export(
            participant_id,
            st.session_state.get("data_dir"),
            st.session_state.get("current_project"),
        )
        validated_section_names = []
        if validations_for_export and validations_for_export.get("sections"):
            for sec_name, sec_data in validations_for_export["sections"].items():
                if sec_data.get("is_valid"):
                    validated_section_names.append(sec_name)

        if not validated_section_names:
            st.warning(
                "No validated sections found. Validate sections in the Sections tab first."
            )
            export_options = []
        else:
            # Options: "All Validated Sections" + individual sections
            export_options = ["All Validated Sections"] + validated_section_names

        save_section = st.selectbox(
            "Sections to export",
            options=export_options if export_options else ["No validated sections"],
            key=f"frag_save_section_{participant_id}",
            help="Select which validated section(s) to export",
            disabled=not export_options,
        )

        _include_corrected = st.checkbox(  # noqa: F841
            "Include corrected NN intervals",
            value=False,
            key=f"frag_include_corrected_{participant_id}",
            help="Include interpolated NN intervals (artifact-corrected)",
        )

        if st.button(
            "Export for Analysis",
            key=f"frag_save_btn_{participant_id}",
            type="primary",
            help="Export v2.0 .rrational file with corrected NN intervals",
        ):
            # Import the v2.0 export module
            from rrational.gui.rrational_export import (
                build_rrational_v2,
                save_rrational_v2,
            )
            from rrational.gui.persistence import (
                load_section_validations,
                get_processed_dir,
                save_artifact_corrections,
                save_nn_intervals,
            )
            from datetime import datetime

            data_dir = st.session_state.get("data_dir")
            project_path = st.session_state.get("current_project")

            if not data_dir and not project_path:
                st.error("No data directory or project set - cannot save")
            else:
                # Determine which sections to export
                sections_to_export = []
                if save_section == "All Validated Sections":
                    # Export all validated sections
                    validations = load_section_validations(
                        participant_id, data_dir, project_path
                    )
                    if validations and validations.get("sections"):
                        for sec_name, sec_data in validations["sections"].items():
                            if sec_data.get("is_valid"):
                                sections_to_export.append(sec_name)
                    if not sections_to_export:
                        st.warning(
                            "No validated sections found. Please validate sections first in the Sections tab."
                        )
                elif save_section and save_section != "No validated sections":
                    # Export the selected section
                    sections_to_export.append(save_section)

                if sections_to_export:
                    # FIRST: Auto-save artifacts and NN intervals from session state if available
                    artifact_data_export = st.session_state.get(
                        f"artifacts_{participant_id}", {}
                    )
                    manual_artifacts_export = st.session_state.get(
                        f"manual_artifacts_{participant_id}", []
                    )
                    artifact_exclusions_export = st.session_state.get(
                        f"artifact_exclusions_{participant_id}", set()
                    )

                    if newer_inspector_marks(participant_id, data_dir, project_path):
                        st.error(NEWER_MARKS_MESSAGE)
                        st.stop()

                    if saved_state_is_current(
                        participant_id,
                        artifact_data_export,
                        manual_artifacts_export,
                        artifact_exclusions_export,
                        data_dir,
                        project_path,
                    ):
                        pass  # reopened without edits, keep the files as they are
                    elif artifact_data_export.get("sections_results"):
                        save_section_results(
                            participant_id,
                            artifact_data_export,
                            manual_artifacts_export,
                            artifact_exclusions_export,
                            data_dir,
                            project_path,
                        )
                    elif (
                        artifact_data_export.get("artifact_indices")
                        or manual_artifacts_export
                        or found_nothing(artifact_data_export)
                    ):
                        section_key_export = artifact_data_export.get(
                            "section_key", "_full"
                        )
                        corrected_rr_export = artifact_data_export.get("corrected_rr")

                        # Save artifact info (indices only, no corrected RR data)
                        save_artifact_corrections(
                            participant_id,
                            manual_artifacts=manual_artifacts_export,
                            artifact_exclusions=artifact_exclusions_export,
                            data_dir=data_dir,
                            project_path=project_path,
                            algorithm_artifacts=artifact_data_export.get(
                                "artifact_indices"
                            ),
                            algorithm_method=artifact_data_export.get("method"),
                            algorithm_threshold=artifact_data_export.get("threshold"),
                            scope=artifact_data_export.get("scope"),
                            section_key=section_key_export,
                            segment_beats=artifact_data_export.get("segment_beats"),
                            indices_by_type=artifact_data_export.get("indices_by_type"),
                            segment_boundaries=artifact_data_export.get(
                                "segment_boundaries"
                            ),
                        )

                        # Save NN intervals if corrected_rr is available
                        timestamps_export = artifact_data_export.get(
                            "corrected_timestamps", []
                        )
                        original_rr_export = artifact_data_export.get(
                            "original_rr", corrected_rr_export
                        )
                        corrected_rr_export, timestamps_export, original_rr_export = (
                            slice_nn_to_scope(
                                artifact_data_export.get("scope"),
                                corrected_rr_export,
                                timestamps_export,
                                original_rr_export,
                            )
                        )

                        if corrected_rr_export and len(corrected_rr_export) == len(
                            timestamps_export
                        ):
                            # Get scope offset to convert global indices to local
                            scope_info_export = artifact_data_export.get("scope", {})
                            scope_offset_export = (
                                scope_info_export.get("offset", 0)
                                if scope_info_export
                                else 0
                            )

                            algo_indices_export = artifact_data_export.get(
                                "artifact_indices", []
                            )
                            global_artifact_idx_export = (
                                set(algo_indices_export)
                                | set(
                                    art.get("plot_idx", -1)
                                    for art in manual_artifacts_export
                                )
                            ) - (
                                artifact_exclusions_export
                                if artifact_exclusions_export
                                else set()
                            )

                            # Convert global indices to local indices within the scope
                            local_artifact_idx_export = {
                                idx - scope_offset_export
                                for idx in global_artifact_idx_export
                                if idx >= scope_offset_export
                                and idx < scope_offset_export + len(corrected_rr_export)
                            }

                            original_known_export = (
                                original_rr_export is not None
                                and len(original_rr_export) == len(corrected_rr_export)
                            )
                            if not original_known_export:
                                original_rr_export = corrected_rr_export

                            if original_known_export:
                                corrected_rr_export = nn_from_final_artifacts(
                                    original_rr_export,
                                    corrected_rr_export,
                                    local_artifact_idx_export,
                                    [
                                        i - scope_offset_export
                                        for i in detection_segment_starts(
                                            artifact_data_export
                                        )
                                    ],
                                )

                            nn_intervals_data_export = []
                            corrections_list_export = []
                            for i, (ts, rr_orig, rr_corr) in enumerate(
                                zip(
                                    timestamps_export,
                                    original_rr_export,
                                    corrected_rr_export,
                                )
                            ):
                                was_corrected = (
                                    i in local_artifact_idx_export
                                    and abs(rr_orig - rr_corr) > 1
                                )
                                ts_ms = 0
                                if hasattr(ts, "timestamp") and hasattr(
                                    timestamps_export[0], "timestamp"
                                ):
                                    ts_ms = int(
                                        (ts - timestamps_export[0]).total_seconds()
                                        * 1000
                                    )
                                nn_intervals_data_export.append(
                                    [ts_ms, round(rr_corr, 1), was_corrected]
                                )
                                if was_corrected:
                                    corrections_list_export.append(
                                        {
                                            "nn_idx": i,
                                            "original_rr_ms": round(rr_orig, 1),
                                            "corrected_nn_ms": round(rr_corr, 1),
                                        }
                                    )

                            nn_data_export = {
                                "correction_method": nn_correction_method(
                                    artifact_data_export.get("method"),
                                    original_rr_export
                                    if original_known_export
                                    else None,
                                    corrected_rr_export,
                                ),
                                "corrected_at": datetime.now().isoformat(),
                                "original_beat_count": len(corrected_rr_export),
                                "scope_offset": scope_offset_export,
                                "artifacts_removed": len(local_artifact_idx_export),
                                "intervals_corrected": len(corrections_list_export),
                                "final_nn_count": len(nn_intervals_data_export),
                                "intervals": nn_intervals_data_export,
                                "corrections": corrections_list_export,
                            }
                            save_nn_intervals(
                                participant_id,
                                section_key_export,
                                nn_data_export,
                                data_dir=data_dir,
                                project_path=project_path,
                            )
                            st.info(
                                f"Auto-saved artifacts and NN intervals for section '{section_key_export}'"
                            )

                    # Validation files hold times only, so locate the sections here
                    full_rr = st.session_state.get(f"full_rr_data_{participant_id}", {})
                    full_timestamps = full_rr.get("timestamps", [])
                    section_beats = section_beat_ranges(
                        load_section_validations(
                            participant_id, data_dir, project_path
                        ),
                        full_timestamps,
                    )
                    renew_outdated_sections(
                        participant_id,
                        manual_artifacts_export,
                        artifact_exclusions_export,
                        data_dir,
                        project_path,
                    )

                    # Raw RR for sections without NN intervals of their own; only
                    # used if no wider detection covers them (see its warnings)
                    raw_rr_fallback = {}
                    for sec_name in sections_to_export:
                        if sec_name not in section_beats:
                            continue
                        first, end = section_beats[sec_name]
                        raw_rr_fallback[sec_name] = [
                            [
                                int(
                                    (ts - full_timestamps[first]).total_seconds() * 1000
                                ),
                                round(rr, 1),
                            ]
                            for ts, rr in zip(
                                full_timestamps[first:end],
                                full_rr["rr_values"][first:end],
                            )
                        ]

                    # Build v2.0 export
                    with st.spinner("Building export..."):
                        export, warnings = build_rrational_v2(
                            participant_id,
                            sections_to_export,
                            data_dir=data_dir,
                            project_path=project_path,
                            raw_rr_fallback=raw_rr_fallback
                            if raw_rr_fallback
                            else None,
                            recording_gaps=st.session_state.get(
                                f"vns_recording_gaps_{participant_id}"
                            ),
                            section_beats=section_beats,
                            recording_timestamps=full_timestamps,
                            # The zones on screen, also if not saved yet
                            exclusion_zones=st.session_state.participant_events.get(
                                participant_id, {}
                            ).get("exclusion_zones"),
                        )

                    # Show warnings
                    for warn in warnings:
                        st.warning(warn)

                    if export.sections:
                        # Save to processed folder
                        processed_dir = get_processed_dir(
                            data_dir=data_dir, project_path=project_path
                        )
                        filename = f"{participant_id}.rrational"
                        filepath = processed_dir / filename

                        # Save with incremental update (preserve existing sections)
                        save_rrational_v2(export, filepath, incremental=True)

                        # Summary
                        total_nn = sum(
                            len(s.nn_intervals.data) for s in export.sections.values()
                        )
                        st.success(
                            f"Exported {len(export.sections)} section(s) with {total_nn} NN intervals to {filename}"
                        )
                    else:
                        st.error(
                            "No sections could be exported. Check that sections are validated and have NN intervals."
                        )

    # Plot display options - use saved defaults
    plot_defaults = st.session_state.get("app_settings", {}).get("plot_options", {})
    st.markdown("**Plot Options:**")
    col_opt1, col_opt2, col_opt3, col_opt4 = st.columns(4)
    with col_opt1:
        show_events = st.checkbox(
            "Show events",
            value=plot_defaults.get("show_events", True),
            key=f"frag_show_events_{participant_id}",
            help="Show boundary events on plot",
        )
        show_exclusions = st.checkbox(
            "Show exclusions",
            value=plot_defaults.get("show_exclusions", True),
            key=f"frag_show_exclusions_{participant_id}",
            help="Show exclusion zones as red rectangles",
        )
    with col_opt2:
        show_condition_sections = st.checkbox(
            "Show condition sections",
            value=plot_defaults.get(
                "show_condition_sections",
                plot_defaults.get("show_music_sections", True),
            ),
            key=f"frag_show_cond_sec_{participant_id}",
        )
        show_condition_events = st.checkbox(
            "Show condition events",
            value=plot_defaults.get(
                "show_condition_events", plot_defaults.get("show_music_events", False)
            ),
            key=f"frag_show_cond_evt_{participant_id}",
        )
    with col_opt3:
        show_artifacts = st.checkbox(
            "Show artifacts",
            value=plot_defaults.get("show_artifacts", True),
            key=f"frag_show_artifacts_{participant_id}",
            help="Show saved artifacts (manual, validated, algorithm)",
        )
        # Artifact detection settings (only when enabled)
        if show_artifacts:
            # Check if we have loaded artifact settings to use as defaults
            loaded_info = st.session_state.get(
                f"artifacts_loaded_info_{participant_id}", {}
            )
            loaded_method = loaded_info.get("algorithm_method")
            loaded_threshold = loaded_info.get("algorithm_threshold")

            # Check if we have saved/loaded artifacts
            saved_artifact_data = st.session_state.get(
                f"artifacts_{participant_id}", {}
            )
            has_saved_artifacts = bool(saved_artifact_data.get("artifact_indices"))

            # Detection mode: saved (default) vs new detection
            detect_new_key = f"detect_new_artifacts_{participant_id}"
            run_new_detection = st.session_state.get(detect_new_key, False)

            # Track expander state separately - keep open while configuring
            expander_open_key = f"artifact_expander_open_{participant_id}"
            # Keep expander open if: explicitly set to open, detection requested, scope is not 'full', or method is segmented
            current_scope = st.session_state.get(
                f"frag_artifact_scope_{participant_id}", "full"
            )
            current_method = st.session_state.get(
                f"frag_artifact_method_{participant_id}", "threshold"
            )
            is_configuring = current_scope != "full" or current_method in (
                "kubios_segmented",
                "lipponen2019_segmented",
            )
            expander_should_open = (
                st.session_state.get(expander_open_key, False)
                or run_new_detection
                or is_configuring
            )

            # Show saved artifact info if available (Clear button moved to results section)
            if has_saved_artifacts:
                n_saved = len(saved_artifact_data.get("artifact_indices", []))
                saved_method = saved_artifact_data.get("method", "unknown")
                st.caption(f"Loaded: {n_saved} artifacts ({saved_method})")

            # New detection settings (in expander to avoid clutter)
            with st.expander("Detect New Artifacts", expanded=expander_should_open):
                # Method display names for dropdown
                method_options = {
                    "threshold": "Threshold (Malik)",
                    "lipponen2019": "Lipponen 2019",
                    "lipponen2019_segmented": "Lipponen 2019 (segmented)",
                }

                # Determine default method index based on loaded settings
                method_keys = list(method_options.keys())
                default_method_idx = 2  # Default to lipponen2019_segmented
                if loaded_method and loaded_method in method_keys:
                    default_method_idx = method_keys.index(loaded_method)

                artifact_method = st.selectbox(
                    "Method",
                    options=method_keys,
                    format_func=lambda x: method_options[x],
                    index=default_method_idx,
                    key=f"frag_artifact_method_{participant_id}",
                    help="**Threshold**: Fast ratio check (>X% change). **Lipponen 2019**: State-of-the-art beat classification (=Kubios). **Segmented**: 5-min chunks for long recordings.",
                )
                if artifact_method == "threshold":
                    # Use loaded threshold if available, convert to percentage (0.20 -> 20)
                    default_thresh_pct = 20
                    if loaded_threshold is not None and loaded_method == "threshold":
                        default_thresh_pct = int(loaded_threshold * 100)
                        # Clamp to valid range
                        default_thresh_pct = max(10, min(50, default_thresh_pct))

                    artifact_threshold = (
                        st.slider(
                            "Threshold %",
                            min_value=10,
                            max_value=50,
                            value=default_thresh_pct,
                            step=5,
                            key=f"frag_artifact_thresh_{participant_id}",
                            help="Max allowed RR change between beats (20% = Malik method)",
                        )
                        / 100.0
                    )
                    segment_beats = 300  # Default, not used for threshold
                    window_s = None  # Not used for threshold
                    is_segmented_method = False
                elif artifact_method in ("kubios_segmented", "lipponen2019_segmented"):
                    artifact_threshold = 0.20  # Not used
                    segment_beats = 300  # Legacy fallback
                    window_s = 300.0  # 5 min default, will be set after scope selection
                    is_segmented_method = True
                else:
                    # kubios or lipponen2019 single-pass methods
                    artifact_threshold = 0.20  # Not used
                    segment_beats = 300  # Not used
                    window_s = None  # Not used
                    is_segmented_method = False

                # Gap-adjacent beat handling (only for HRV Logger data with gaps)
                gap_handling_options = {
                    "include": "Include in artifacts",
                    "exclude": "Exclude gap-adjacent beats",
                    "boundary": "Treat as segment boundaries (recommended)",
                }
                gap_handling = st.selectbox(
                    "Gap-adjacent beats",
                    options=list(gap_handling_options.keys()),
                    format_func=lambda x: gap_handling_options[x],
                    index=2,  # Default to boundary
                    key=f"frag_gap_handling_{participant_id}",
                    help="Beats immediately after signal gaps may show large RR changes.",
                    disabled=is_vns_data,
                )

                # Section-scoped detection
                st.markdown("---")
                st.markdown("**Detection Scope**")
                scope_options = ["full", "section", "custom", "all_validated"]
                scope_labels = {
                    "full": "Full recording",
                    "section": "Selected section",
                    "custom": "Custom time range",
                    "all_validated": "All validated sections",
                }

                # Check if sections are available for THIS participant
                # Filter to only sections where this participant has the required start/end events
                # AND that are selected for the participant's group (same as Section Validation)
                all_sections = st.session_state.get("sections", {})
                participant_events = st.session_state.participant_events.get(
                    participant_id, {}
                )
                event_list = participant_events.get("events", [])

                # Get participant's group and filter by group's selected sections
                participant_group = st.session_state.participant_groups.get(
                    participant_id, "Default"
                )
                group_data = st.session_state.groups.get(participant_group, {})
                group_selected_sections = group_data.get("selected_sections", [])

                # If group has selected sections, use only those; otherwise use all sections
                sections_to_check = all_sections
                if group_selected_sections:
                    sections_to_check = {
                        k: v
                        for k, v in all_sections.items()
                        if k in group_selected_sections
                    }

                # Get canonical event names for this participant
                participant_event_names = set()
                for event in event_list:
                    if isinstance(event, dict):
                        if event.get("canonical"):
                            participant_event_names.add(event["canonical"])
                        if event.get("raw_label"):
                            participant_event_names.add(event["raw_label"])
                    else:
                        if getattr(event, "canonical", None):
                            participant_event_names.add(event.canonical)
                        if getattr(event, "raw_label", None):
                            participant_event_names.add(event.raw_label)

                # Filter sections to only those where participant has both start and end events
                available_sections = []
                for section_name, section_def in sections_to_check.items():
                    start_events = section_def.get("start_events", [])
                    if not start_events and "start_event" in section_def:
                        start_events = [section_def["start_event"]]
                    end_events = section_def.get("end_events", [])
                    if not end_events and "end_event" in section_def:
                        end_events = [section_def["end_event"]]

                    # Check if participant has at least one start and one end event
                    has_start = any(e in participant_event_names for e in start_events)
                    has_end = any(e in participant_event_names for e in end_events)
                    if has_start and has_end:
                        available_sections.append(section_name)

                has_sections = len(available_sections) > 0

                # Default to "section" if sections are available, otherwise "full"
                default_scope_idx = 1 if has_sections else 0  # 1 = section, 0 = full

                artifact_scope = st.radio(
                    "Scope",
                    options=scope_options,
                    format_func=lambda x: scope_labels[x],
                    index=default_scope_idx,
                    key=f"frag_artifact_scope_{participant_id}",
                    help="Choose scope for artifact detection.",
                )

                # Section selector (only shown when scope is "section")
                selected_section = None
                custom_start_time = None
                custom_end_time = None

                if artifact_scope == "section":
                    if has_sections:
                        selected_section = st.selectbox(
                            "Section",
                            options=available_sections,
                            key=f"frag_artifact_section_{participant_id}",
                            help="Select a section for artifact detection.",
                        )
                    else:
                        st.warning(
                            "No sections defined. Go to Setup tab to define sections."
                        )
                        artifact_scope = "full"  # Fall back to full recording
                elif artifact_scope == "custom":
                    col_start, col_end = st.columns(2)
                    with col_start:
                        custom_start_time = st.text_input(
                            "Start (HH:MM:SS)",
                            value="00:00:00",
                            key=f"frag_custom_start_{participant_id}",
                            help="Start time relative to recording start",
                        )
                    with col_end:
                        custom_end_time = st.text_input(
                            "End (HH:MM:SS)",
                            value="00:10:00",
                            key=f"frag_custom_end_{participant_id}",
                            help="End time relative to recording start",
                        )
                elif artifact_scope == "all_validated":
                    # Find validated sections: try live validation first, then persisted file
                    from rrational.gui.shared import (
                        get_validated_sections_for_participant as get_vals_live,
                    )
                    from rrational.gui.persistence import (
                        load_section_validations as load_vals_scope,
                    )

                    validated_sections_scope = []

                    # First: try live validation from current session state
                    all_sections = st.session_state.get("sections", {})
                    if all_sections:
                        live_results = get_vals_live(
                            participant_id=participant_id,
                            sections_config=all_sections,
                            normalizer=st.session_state.get("normalizer"),
                        )
                        for sec_name, result in live_results.items():
                            if result.is_valid:
                                validated_sections_scope.append(sec_name)

                    # Fallback: load from persisted YAML if live validation found nothing
                    if not validated_sections_scope:
                        vals_scope = load_vals_scope(
                            participant_id,
                            st.session_state.get("data_dir"),
                            st.session_state.get("current_project"),
                        )
                        if vals_scope and vals_scope.get("sections"):
                            for sec_name, sec_data in vals_scope["sections"].items():
                                if sec_data.get("is_valid"):
                                    validated_sections_scope.append(sec_name)

                    if validated_sections_scope:
                        st.caption(
                            f"Will process: {', '.join(sorted(validated_sections_scope))}"
                        )
                    else:
                        st.warning(
                            "No validated sections found. Check Section Validation below."
                        )

                # Store scope settings in session state for use later
                st.session_state[f"artifact_scope_settings_{participant_id}"] = {
                    "scope": artifact_scope,
                    "selected_section": selected_section,
                    "custom_start": custom_start_time,
                    "custom_end": custom_end_time,
                    "validated_sections": validated_sections_scope
                    if artifact_scope == "all_validated"
                    else None,
                }

                # Calculate estimated beats for the selected scope (for adaptive sizing)
                plot_data_for_len = st.session_state.get(
                    f"plot_data_{participant_id}", {}
                )
                full_rr_values = plot_data_for_len.get("rr_values", [])
                full_timestamps = plot_data_for_len.get("timestamps", [])
                n_beats_full = len(full_rr_values)

                # Estimate scoped beats
                n_beats_scoped = n_beats_full
                scope_label = "full recording"

                # Track actual duration for accurate display (not just beats/60)
                scoped_duration_min = None

                if artifact_scope == "section" and selected_section:
                    # Use centralized validation to get section boundaries
                    from rrational.gui.shared import get_section_time_range

                    sections = st.session_state.get("sections", {})
                    normalizer = st.session_state.get("normalizer")

                    start_ts, end_ts = get_section_time_range(
                        participant_id=participant_id,
                        section_name=selected_section,
                        sections_config=sections,
                        normalizer=normalizer,
                    )

                    if start_ts and end_ts and full_timestamps:
                        # Count beats in section (normalize timestamps for safe comparison)
                        start_norm = _normalize_ts(start_ts)
                        end_norm = _normalize_ts(end_ts)
                        section_beats = sum(
                            1
                            for ts in full_timestamps
                            if start_norm
                            and end_norm
                            and start_norm <= _normalize_ts(ts) <= end_norm
                        )
                        if section_beats > 0:
                            n_beats_scoped = section_beats
                            # Calculate actual duration from timestamps
                            scoped_duration_min = (
                                (end_norm - start_norm).total_seconds() / 60
                                if start_norm and end_norm
                                else 0
                            )
                            # Show the actual time range being used
                            start_str = (
                                start_ts.strftime("%H:%M:%S") if start_ts else "?"
                            )
                            end_str = end_ts.strftime("%H:%M:%S") if end_ts else "?"
                            scope_label = f"section '{selected_section}'"
                            st.caption(f"Section range: {start_str} - {end_str}")
                    else:
                        st.warning(
                            f"Could not determine time range for section '{selected_section}'"
                        )

                elif (
                    artifact_scope == "custom" and custom_start_time and custom_end_time
                ):
                    # Estimate custom range beats
                    try:
                        from datetime import timedelta

                        def parse_time_offset(time_str):
                            parts = time_str.split(":")
                            if len(parts) == 3:
                                h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
                                return timedelta(hours=h, minutes=m, seconds=s)
                            return timedelta(0)

                        start_offset = parse_time_offset(custom_start_time)
                        end_offset = parse_time_offset(custom_end_time)
                        if full_timestamps:
                            recording_start = full_timestamps[0]
                            start_dt = recording_start + start_offset
                            end_dt = recording_start + end_offset
                            # Normalize for safe comparison (handle timezone-aware/naive mix)
                            start_dt_norm = _normalize_ts(start_dt)
                            end_dt_norm = _normalize_ts(end_dt)
                            custom_beats = sum(
                                1
                                for ts in full_timestamps
                                if start_dt_norm <= _normalize_ts(ts) <= end_dt_norm
                            )
                            if custom_beats > 0:
                                n_beats_scoped = custom_beats
                                scope_label = (
                                    f"range {custom_start_time}-{custom_end_time}"
                                )
                    except Exception:
                        pass  # Keep full recording estimate

                # Segment sizing (only for segmented methods, now with scope-aware adaptive)
                if is_segmented_method:
                    st.markdown("---")
                    st.markdown("**Segment Duration**")

                    segment_mode = st.radio(
                        "Mode",
                        options=["adaptive", "preset", "manual"],
                        format_func=lambda x: {
                            "adaptive": "Adaptive (recommended)",
                            "preset": "Preset",
                            "manual": "Manual",
                        }[x],
                        horizontal=True,
                        key=f"frag_segment_mode_{participant_id}",
                        help="Adaptive adjusts based on data length. Presets offer quick selection. Manual gives full control.",
                    )

                    # Use actual duration if available, otherwise estimate from beats
                    scoped_minutes = (
                        scoped_duration_min
                        if scoped_duration_min
                        else (n_beats_scoped / 60)
                    )

                    if segment_mode == "adaptive":
                        if scoped_minutes < 15:
                            window_s = 120.0  # 2 min
                            adaptive_label = "Fine"
                        elif scoped_minutes < 60:
                            window_s = 300.0  # 5 min
                            adaptive_label = "Standard"
                        else:
                            window_s = 420.0  # 7 min
                            adaptive_label = "Robust"

                        st.info(
                            f"**{adaptive_label}**: {window_s / 60:.0f} min/segment for {scoped_minutes:.0f} min data ({scope_label})"
                        )

                    elif segment_mode == "preset":
                        preset_options = {
                            "fine": (
                                "Fine (2 min)",
                                120.0,
                                "More sensitive, for noisy data or short sections",
                            ),
                            "standard": (
                                "Standard (5 min)",
                                300.0,
                                "Balanced sensitivity, recommended for most data",
                            ),
                            "robust": (
                                "Robust (7 min)",
                                420.0,
                                "Less sensitive, for clean data with stable baseline",
                            ),
                        }
                        preset_choice = st.selectbox(
                            "Preset",
                            options=list(preset_options.keys()),
                            format_func=lambda x: preset_options[x][0],
                            index=1,
                            key=f"frag_segment_preset_{participant_id}",
                            help="\n".join(
                                [f"**{v[0]}**: {v[2]}" for v in preset_options.values()]
                            ),
                        )
                        window_s = preset_options[preset_choice][1]
                        st.caption(
                            f"{preset_options[preset_choice][2]} | {scoped_minutes:.0f} min data in {scope_label}"
                        )

                    else:  # manual
                        window_min = st.slider(
                            "Segment duration (min)",
                            min_value=1.0,
                            max_value=10.0,
                            value=5.0,
                            step=0.5,
                            key=f"frag_segment_duration_{participant_id}",
                            help="Duration per segment in minutes. Lower = more sensitive, Higher = more robust.",
                        )
                        window_s = window_min * 60.0
                        st.caption(
                            f"{window_min:.1f} min per segment | {scoped_minutes:.0f} min data in {scope_label}"
                        )

                # Option to show diagnostic plots (like NeuroKit2's signal_fixpeaks visualization)
                # Use session state to persist checkbox value across reruns
                diag_plots_key = f"show_diagnostic_plots_{participant_id}"
                show_diagnostic_plots = st.checkbox(
                    "Show diagnostic plots",
                    value=st.session_state.get(diag_plots_key, True),  # Default to True
                    key=f"show_artifact_diagnostic_{participant_id}",
                    help="Show NeuroKit2 diagnostic plots: artifact types, criteria thresholds, and subspace classification",
                )
                # Store the checkbox value in session state for detection code to use
                st.session_state[diag_plots_key] = show_diagnostic_plots

                # Check if there are saved artifact corrections
                loaded_info_key = f"artifacts_loaded_info_{participant_id}"
                has_saved_corrections = loaded_info_key in st.session_state
                confirm_key = f"confirm_new_detection_{participant_id}"

                # Run detection button with warning for saved corrections
                if has_saved_corrections and not st.session_state.get(
                    confirm_key, False
                ):
                    # Show warning and require confirmation
                    st.warning(
                        "You have saved artifact corrections. Running new detection will **replace** them."
                    )
                    col_confirm, col_cancel = st.columns(2)
                    with col_confirm:
                        if st.button(
                            "Replace & Detect",
                            key=f"confirm_detection_{participant_id}",
                            type="primary",
                        ):
                            st.session_state[confirm_key] = True
                            st.session_state[detect_new_key] = True
                            # Store diagnostic plot preference for detection code
                            st.session_state[
                                f"show_diagnostic_plots_{participant_id}"
                            ] = show_diagnostic_plots
                            if f"artifacts_{participant_id}" in st.session_state:
                                st.session_state[f"artifacts_{participant_id}"][
                                    "force_redetect"
                                ] = True
                            # Clear saved info since we're replacing
                            if loaded_info_key in st.session_state:
                                del st.session_state[loaded_info_key]
                            st.rerun()
                    with col_cancel:
                        if st.button(
                            "Cancel", key=f"cancel_detection_{participant_id}"
                        ):
                            st.session_state[confirm_key] = False
                else:
                    if st.button(
                        "Run Detection",
                        key=f"run_artifact_detection_{participant_id}",
                        type="primary",
                        width="stretch",
                    ):
                        st.session_state[detect_new_key] = True
                        # Store diagnostic plot preference for detection code
                        st.session_state[f"show_diagnostic_plots_{participant_id}"] = (
                            show_diagnostic_plots
                        )
                        # Clear saved artifacts to force new detection
                        if f"artifacts_{participant_id}" in st.session_state:
                            st.session_state[f"artifacts_{participant_id}"][
                                "force_redetect"
                            ] = True
                        st.rerun()
                    # Reset confirm state when not in confirmation mode
                    if confirm_key in st.session_state:
                        del st.session_state[confirm_key]

            # Show corrected only when artifacts enabled
            show_corrected = st.checkbox(
                "Show corrected (NN)",
                value=plot_defaults.get("show_corrected", False),
                key=f"frag_show_corrected_{participant_id}",
                help="Preview corrected NN intervals (artifacts interpolated)",
            )
        else:
            artifact_method = "threshold"
            artifact_threshold = 0.20
            segment_beats = 300  # Default
            window_s = None
            show_corrected = False  # Not available without artifacts
            gap_handling = "include"  # Default
        show_variability = st.checkbox(
            "Show variability segments",
            value=plot_defaults.get("show_variability", False),
            key=f"frag_show_var_{participant_id}",
            help="Detect variance changepoints",
        )
    with col_opt4:
        # Enable gap detection for HRV Logger OR multi-file VNS data
        vns_has_multiple_files = st.session_state.get(
            f"vns_multiple_files_{participant_id}", False
        )
        disable_gap_controls = is_vns_data and not vns_has_multiple_files

        show_gaps = st.checkbox(
            "Show time gaps",
            value=plot_defaults.get("show_gaps", True),
            key=f"frag_show_gaps_{participant_id}",
            disabled=disable_gap_controls,
        )
        gap_threshold = st.number_input(
            "Gap threshold (s)",
            min_value=1.0,
            max_value=60.0,
            value=float(plot_defaults.get("gap_threshold", 15.0)),
            step=1.0,
            key=f"frag_gap_thresh_{participant_id}",
            help="Threshold for detecting gaps in data",
            disabled=disable_gap_controls,
        )
        # Only show Help button here if NOT in Signal Inspection mode
        # (Signal Inspection has its own dedicated Help section)
        current_mode = st.session_state.get(f"plot_mode_{participant_id}", "Add Events")
        if current_mode != "Signal Inspection":
            with st.popover("Help"):
                if is_vns_data:
                    st.markdown(VNS_DATA_HELP)
                else:
                    st.markdown(ARTIFACT_CORRECTION_HELP)

    # Persistent notification when artifacts are loaded from saved session
    loaded_info_key = f"artifacts_loaded_info_{participant_id}"

    if loaded_info_key in st.session_state and show_artifacts:
        loaded_info = st.session_state[loaded_info_key]

        # Build info message
        info_parts = []
        if loaded_info.get("n_algorithm", 0) > 0:
            method_name = loaded_info.get("algorithm_method", "unknown")
            threshold = loaded_info.get("algorithm_threshold")
            if threshold is not None:
                info_parts.append(
                    f"**{loaded_info['n_algorithm']}** algorithm ({method_name}, {threshold:.0%})"
                )
            else:
                info_parts.append(
                    f"**{loaded_info['n_algorithm']}** algorithm ({method_name})"
                )
        if loaded_info.get("n_manual", 0) > 0:
            info_parts.append(f"**{loaded_info['n_manual']}** manual")
        if loaded_info.get("n_excluded", 0) > 0:
            info_parts.append(f"**{loaded_info['n_excluded']}** excluded")

        if info_parts:
            saved_at = loaded_info.get("saved_at", "")
            if saved_at:
                try:
                    from datetime import datetime

                    dt = datetime.fromisoformat(saved_at)
                    saved_str = dt.strftime("%Y-%m-%d %H:%M")
                except Exception:
                    saved_str = saved_at[:16] if len(saved_at) > 16 else saved_at
            else:
                saved_str = "unknown"

            st.info(
                f"**Loaded artifact corrections** (saved {saved_str}): "
                + " | ".join(info_parts)
            )

    # Show downsampling info
    if plot_data["n_displayed"] < plot_data["n_original"]:
        st.caption(
            f"Showing {plot_data['n_displayed']:,} of {plot_data['n_original']:,} points"
        )

    # Build figure
    fig = go.Figure()
    # Every Nth beat is drawn; all indices refer to the complete data
    step = plot_data.get("display_step", 1)

    # Get custom plot colors from settings
    plot_colors = get_plot_colors()
    line_color = plot_colors["line"]
    artifact_color = plot_colors["artifact"]

    # Check if we have flags (VNS data with flagged intervals)
    flags = plot_data.get("flags")
    if flags:
        # VNS data: Split into valid and flagged intervals
        timestamps = plot_data["timestamps"]
        rr_values = plot_data["rr_values"]

        good_ts, good_rr = [], []
        flagged_ts, flagged_rr = [], []

        for ts, rr, f in zip(timestamps, rr_values, flags):
            if f:
                flagged_ts.append(ts)
                flagged_rr.append(rr)
            else:
                good_ts.append(ts)
                good_rr.append(rr)

        # Count flagged intervals for info display
        n_flagged = len(flagged_ts)
        n_total = len(timestamps)
        if n_flagged > 0:
            flagged_time_ms = sum(flagged_rr)
            st.warning(
                f"**{n_flagged} intervals flagged** ({n_flagged / n_total * 100:.1f}%) - "
                f"shown in artifact color, excluded from HRV analysis. "
                f"Total flagged time: {flagged_time_ms / 1000:.1f}s"
            )

        # Valid intervals (connected with lines)
        if good_ts:
            fig.add_trace(
                ScatterType(
                    x=good_ts[::step],
                    y=good_rr[::step],
                    mode="markers+lines",
                    name="RR Intervals (valid)",
                    marker=dict(size=3, color=line_color),
                    line=dict(width=1, color=line_color),
                    hovertemplate="Time: %{x}<br>RR: %{y} ms<extra></extra>",
                )
            )

        # Flagged intervals (markers only, no lines to show discontinuity)
        if flagged_ts:
            fig.add_trace(
                ScatterType(
                    x=flagged_ts,
                    y=flagged_rr,
                    mode="markers",
                    name="RR Intervals (flagged)",
                    marker=dict(size=5, color=artifact_color, symbol="x"),
                    hovertemplate="Time: %{x}<br>RR: %{y} ms (FLAGGED)<extra></extra>",
                )
            )
    else:
        # HRV Logger: Already cleaned, show all with custom color
        fig.add_trace(
            ScatterType(
                x=plot_data["timestamps"][::step],
                y=plot_data["rr_values"][::step],
                mode="markers+lines",
                name="RR Intervals",
                marker=dict(size=3, color=line_color),
                line=dict(width=1, color=line_color),
                hovertemplate="Time: %{x}<br>RR: %{y} ms<extra></extra>",
            )
        )

    y_min, y_max = plot_data["y_min"], plot_data["y_max"]
    y_range = plot_data["y_range"]

    # Get theme colors for the plot
    theme = get_current_theme_colors()

    # Check if Signal Inspection section filter is active
    inspection_range = st.session_state.get(
        f"inspection_section_range_{participant_id}"
    )

    # Check zoom state early - needed for dynamic uirevision
    zoom_key = f"inspection_zoom_{participant_id}"
    inspection_zoom = st.session_state.get(zoom_key, None)

    # Use dynamic uirevision so zoom state resets properly when toggled
    # When section or zoom changes, use unique revision to force Plotly to update
    if inspection_range:
        # Use unique key for each section to force update when section changes
        section_rev = f"sec_{inspection_range[0]}_{inspection_range[1]}"
    else:
        section_rev = "full"
    zoom_rev = "zoom" if inspection_zoom else "auto"
    zoom_revision = f"{zoom_rev}_{section_rev}_{participant_id}"

    # When a section is selected, force Plotly to NOT preserve user zoom (use our range)
    axis_uirevision = zoom_revision if not inspection_range else False

    # Configure x-axis based on mode
    if use_sequential_timestamps:
        # Signal Inspection mode: x-axis shows sequential beat time (each beat unique position)
        xaxis_config = dict(
            title=dict(
                text="Sequential Beat Time (gaps removed)",
                font=dict(color=theme["text"]),
            ),
            tickformat="%H:%M:%S",
            gridcolor=theme["grid"],
            linecolor=theme["line"],
            tickfont=dict(color=theme["text"]),
            uirevision=axis_uirevision,  # False when section selected to force range update
        )
    else:
        # Normal mode: x-axis shows real clock time (aligned with events)
        xaxis_config = dict(
            title=dict(text="Time", font=dict(color=theme["text"])),
            tickformat="%H:%M:%S",
            gridcolor=theme["grid"],
            linecolor=theme["line"],
            tickfont=dict(color=theme["text"]),
            uirevision=axis_uirevision,  # False when section selected to force range update
        )
    # Check if a section is selected in Signal Inspection mode
    section_selected = inspection_range and len(inspection_range) == 2

    # Convert section range to sequential timestamps if needed
    section_seq_start, section_seq_end = None, None
    if section_selected and use_sequential_timestamps:
        original_ts = plot_data.get("original_timestamps", [])
        sequential_ts = plot_data.get(
            "timestamps", []
        )  # Already replaced with sequential

        if original_ts and sequential_ts and len(original_ts) == len(sequential_ts):
            pd = get_pandas()
            start_time_dt = pd.to_datetime(inspection_range[0])
            end_time_dt = pd.to_datetime(inspection_range[1])

            # Find sequential timestamps for section boundaries
            for orig_ts, seq_ts in zip(original_ts, sequential_ts):
                orig_dt = pd.to_datetime(orig_ts)
                if section_seq_start is None and orig_dt >= start_time_dt:
                    section_seq_start = seq_ts
                if orig_dt <= end_time_dt:
                    section_seq_end = seq_ts

    # Build Y-axis config
    yaxis_config = dict(
        title=dict(text="RR Interval (ms)", font=dict(color=theme["text"])),
        gridcolor=theme["grid"],
        linecolor=theme["line"],
        tickfont=dict(color=theme["text"]),
        uirevision=axis_uirevision,  # False when section selected to force range update
    )

    # Determine X and Y axis ranges based on zoom and section state
    if inspection_zoom:
        # Inspection zoom active: Y = 400-1200ms, X = 60s window (always)
        yaxis_config["range"] = [inspection_zoom["y_min"], inspection_zoom["y_max"]]
        yaxis_config["autorange"] = False

        # X-axis: 60s window with pan offset from arrow keys
        ts_for_zoom = plot_data.get("timestamps", [])
        if inspection_zoom.get("x_window_seconds") and ts_for_zoom:
            pd = get_pandas()
            half_window = pd.Timedelta(seconds=inspection_zoom["x_window_seconds"] / 2)
            pan_offset_s = st.session_state.get(
                f"inspection_pan_offset_{participant_id}", 0
            )
            pan_delta = pd.Timedelta(seconds=pan_offset_s)

            if section_selected and section_seq_start and section_seq_end:
                section_mid = (
                    pd.to_datetime(section_seq_start)
                    + (
                        pd.to_datetime(section_seq_end)
                        - pd.to_datetime(section_seq_start)
                    )
                    / 2
                )
                center = section_mid + pan_delta
                xaxis_config["range"] = [center - half_window, center + half_window]
            else:
                mid_idx = len(ts_for_zoom) // 2
                mid_time = pd.to_datetime(ts_for_zoom[mid_idx])
                center = mid_time + pan_delta
                xaxis_config["range"] = [center - half_window, center + half_window]
            xaxis_config["autorange"] = False
    else:
        # No inspection zoom: Y = auto
        yaxis_config["autorange"] = True

        if section_selected:
            # Section selected, no zoom: X = section range
            if use_sequential_timestamps and section_seq_start and section_seq_end:
                xaxis_config["range"] = [section_seq_start, section_seq_end]
            else:
                xaxis_config["range"] = [inspection_range[0], inspection_range[1]]
            xaxis_config["autorange"] = False
        else:
            # No section, no zoom: X = full recording (auto)
            xaxis_config["autorange"] = True

    # Set dragmode based on interaction mode
    # Signal Inspection: pan mode for instant drag-to-pan (client-side, no server roundtrip)
    # Other modes: zoom mode for selecting regions
    dragmode = "pan" if current_mode == "Signal Inspection" else "zoom"

    fig.update_layout(
        title=f"Tachogram - {participant_id}",
        xaxis=xaxis_config,
        yaxis=yaxis_config,
        hovermode="closest",
        height=600,
        showlegend=True,
        legend=dict(
            x=1.02, y=1, xanchor="left", yanchor="top", font=dict(color=theme["text"])
        ),
        uirevision=zoom_revision,  # Dynamic - resets when zoom toggled
        paper_bgcolor=theme["bg"],
        plot_bgcolor=theme["bg"],
        font=dict(color=theme["text"]),
        dragmode=dragmode,  # Enable instant pan in Signal Inspection mode
    )

    # Add event markers (conditional on show_events)
    if show_events:
        events_list = stored_data.get("events", [])
        manual_list = stored_data.get("manual", [])
        if not isinstance(events_list, list):
            events_list = []
        if not isinstance(manual_list, list):
            manual_list = []
        current_events = events_list + manual_list

        distinct_colors = [
            "#d62728",
            "#2ca02c",
            "#ff7f0e",
            "#9467bd",
            "#8c564b",
            "#e377c2",
            "#7f7f7f",
            "#bcbd22",
            "#17becf",
        ]
        event_by_canonical = {}

        for evt_status in current_events:
            if hasattr(evt_status, "canonical"):
                canonical = evt_status.canonical
                timestamp = evt_status.first_timestamp
            else:
                canonical = (
                    st.session_state.normalizer.normalize(evt_status.label)
                    if hasattr(evt_status, "label")
                    else None
                )
                timestamp = (
                    evt_status.timestamp if hasattr(evt_status, "timestamp") else None
                )

            if canonical and canonical != "unmatched" and timestamp:
                if canonical not in event_by_canonical:
                    event_by_canonical[canonical] = []
                event_by_canonical[canonical].append(timestamp)

        # Helper function to map real timestamp to sequential position
        def map_to_sequential(real_ts, mapping):
            """Find the closest beat in real time and return its sequential position."""
            if not mapping:
                return real_ts
            # Binary search for closest match
            best_idx = 0
            best_diff = abs((mapping[0][0] - real_ts).total_seconds())
            for i, (real, seq) in enumerate(mapping):
                diff = abs((real - real_ts).total_seconds())
                if diff < best_diff:
                    best_diff = diff
                    best_idx = i
            return mapping[best_idx][1]

        for idx, (event_name, event_times) in enumerate(event_by_canonical.items()):
            color = distinct_colors[idx % len(distinct_colors)]
            for event_time in event_times:
                # Map to sequential position if in Signal Inspection mode
                display_time = (
                    map_to_sequential(event_time, real_to_sequential_map)
                    if real_to_sequential_map
                    else event_time
                )
                fig.add_shape(
                    type="line",
                    x0=display_time,
                    x1=display_time,
                    y0=y_min - 0.05 * y_range,
                    y1=y_max + 0.05 * y_range,
                    line=dict(color=color, width=2, dash="dash"),
                    opacity=0.7,
                )
                fig.add_annotation(
                    x=display_time,
                    y=y_max + 0.08 * y_range,
                    text=event_name,
                    showarrow=False,
                    textangle=-90,
                    font=dict(color=color, size=10),
                )

    # Gap detection (CACHED) - ALWAYS detect gaps from original timestamps
    # This provides consistent gap info for both Add Events and Signal Inspection modes
    timestamps_list = plot_data["timestamps"]
    rr_list = plot_data["rr_values"]

    # Enable gap detection for: HRV Logger data, OR VNS data with multiple files
    enable_gap_detection = not is_vns_data or vns_has_multiple_files

    if not enable_gap_detection:
        # Single-file VNS data doesn't have meaningful timestamp gaps
        gap_result = {
            "gaps": [],
            "total_gaps": 0,
            "total_gap_duration_s": 0.0,
            "gap_ratio": 0.0,
            "vns_note": True,
        }
        gap_adjacent_indices = set()
    else:
        # Detect gaps from ORIGINAL timestamps (not sequential), using user's threshold
        gap_result = cached_gap_detection(
            tuple(original_timestamps), tuple(rr_list), gap_threshold
        )
        # Compute gap-adjacent indices (beats immediately after gaps) for artifact handling
        gap_adjacent_indices = set()
        for gap in gap_result.get("gaps", []):
            gap_end_idx = gap.get("end_idx")
            if gap_end_idx is not None and gap_end_idx < len(rr_list):
                gap_adjacent_indices.add(gap_end_idx)
    st.session_state[f"gaps_{participant_id}"] = gap_result
    # Store gap-adjacent indices in plot_data for artifact handling
    plot_data["gap_adjacent_indices"] = gap_adjacent_indices

    # Get manual artifacts (always available, even if show_artifacts is False)
    manual_artifact_key = f"manual_artifacts_{participant_id}"
    manual_artifacts = st.session_state.get(manual_artifact_key, [])

    problem = st.session_state.get(f"artifact_problem_{participant_id}")
    if problem and problem[0] == "error":
        st.error(
            f"**Artifact detection failed**, nothing was changed or saved. {problem[1]}"
        )
    elif problem:
        st.warning(f"**Artifact detection is incomplete:** {problem[1]}")

    # Artifact detection (threshold or Kubios method)
    if show_artifacts:
        # Check if we should use saved artifacts or run new detection
        detect_new_key = f"detect_new_artifacts_{participant_id}"
        run_new_detection = st.session_state.get(detect_new_key, False)
        saved_artifact_data = st.session_state.get(f"artifacts_{participant_id}", {})
        # A detection that found nothing still counts, it must not be forgotten
        has_saved_artifacts = bool(
            saved_artifact_data.get("artifact_indices")
        ) or saved_artifact_data.get("method") not in (None, "none")
        has_saved_artifacts |= bool(saved_artifact_data.get("restored_from_save"))
        force_redetect = saved_artifact_data.get("force_redetect", False)

        # Fast path for marker-only updates (user clicked to mark/unmark)
        # Skip heavy detection processing, just reuse existing artifact data
        marker_only_key = f"artifact_marker_only_{participant_id}"
        is_marker_only_update = st.session_state.pop(marker_only_key, False)

        # Track if we just ran detection (for triggering rerun to update Quick Save expander)
        just_ran_detection = False

        if is_marker_only_update and has_saved_artifacts:
            # Fast path: reuse existing artifact result, only manual markers changed
            artifact_result = saved_artifact_data
        elif run_new_detection or force_redetect:
            # User explicitly requested new detection - run it
            just_ran_detection = True
            st.session_state.pop(f"unusable_records_{participant_id}", None)
            # Get scope settings
            scope_settings = st.session_state.get(
                f"artifact_scope_settings_{participant_id}", {"scope": "full"}
            )
            detection_scope = scope_settings.get("scope", "full")

            # Prepare RR data based on scope
            rr_for_detection = rr_list
            timestamps_for_detection = timestamps_list
            scope_offset = 0  # Index offset for mapping back to full recording
            scope_info = {"type": "full"}

            # CRITICAL: Use ORIGINAL timestamps for section comparison (not sequential)
            # get_section_time_range returns original clock timestamps
            original_timestamps_for_scope = plot_data.get(
                "original_timestamps", timestamps_list
            )

            if detection_scope == "section" and scope_settings.get("selected_section"):
                # Use centralized validation to get section boundaries
                from rrational.gui.shared import get_section_time_range

                section_name = scope_settings["selected_section"]
                sections = st.session_state.get("sections", {})
                normalizer = st.session_state.get("normalizer")

                start_ts, end_ts = get_section_time_range(
                    participant_id=participant_id,
                    section_name=section_name,
                    sections_config=sections,
                    normalizer=normalizer,
                )

                if start_ts and end_ts:
                    # Filter timestamps and RR values to section range (normalize for safe comparison)
                    # Use ORIGINAL timestamps for comparison (section boundaries are in original clock time)
                    start_norm = _normalize_ts(start_ts)
                    end_norm = _normalize_ts(end_ts)
                    filtered_data = []
                    for idx, (ts, rr) in enumerate(
                        zip(original_timestamps_for_scope, rr_list)
                    ):
                        ts_norm = _normalize_ts(ts)
                        if (
                            start_norm
                            and end_norm
                            and ts_norm
                            and start_norm <= ts_norm <= end_norm
                        ):
                            if not filtered_data:
                                scope_offset = idx
                            filtered_data.append((ts, rr))

                    if filtered_data:
                        timestamps_for_detection = [d[0] for d in filtered_data]
                        rr_for_detection = [d[1] for d in filtered_data]
                        scope_info = {
                            "type": "section",
                            "name": section_name,
                            "offset": scope_offset,
                            "length": len(filtered_data),
                        }
                    else:
                        st.warning(
                            f"No data found in section '{section_name}'. Using full recording."
                        )
                else:
                    st.warning(
                        f"Could not find start/end events for section '{section_name}'. Using full recording."
                    )

            elif detection_scope == "custom":
                # Parse custom time range
                custom_start = scope_settings.get("custom_start", "00:00:00")
                custom_end = scope_settings.get("custom_end", "00:10:00")

                try:
                    from datetime import timedelta

                    def parse_time_offset(time_str):
                        """Parse HH:MM:SS to timedelta."""
                        parts = time_str.split(":")
                        if len(parts) == 3:
                            h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
                            return timedelta(hours=h, minutes=m, seconds=s)
                        return timedelta(0)

                    start_offset = parse_time_offset(custom_start)
                    end_offset = parse_time_offset(custom_end)

                    if timestamps_list:
                        recording_start = timestamps_list[0]
                        start_dt = recording_start + start_offset
                        end_dt = recording_start + end_offset
                        # Normalize for safe comparison (handle timezone-aware/naive mix)
                        start_dt_norm = _normalize_ts(start_dt)
                        end_dt_norm = _normalize_ts(end_dt)

                        # Filter timestamps and RR values
                        filtered_data = []
                        for idx, (ts, rr) in enumerate(zip(timestamps_list, rr_list)):
                            ts_norm = _normalize_ts(ts)
                            if ts_norm and start_dt_norm <= ts_norm <= end_dt_norm:
                                if not filtered_data:
                                    scope_offset = idx  # First match is the offset
                                filtered_data.append((ts, rr))

                        if filtered_data:
                            timestamps_for_detection = [d[0] for d in filtered_data]
                            rr_for_detection = [d[1] for d in filtered_data]
                            scope_info = {
                                "type": "custom",
                                "start": custom_start,
                                "end": custom_end,
                                "offset": scope_offset,
                                "length": len(filtered_data),
                            }
                        else:
                            st.warning(
                                f"No data in time range {custom_start} - {custom_end}. Using full recording."
                            )
                except Exception as e:
                    st.warning(
                        f"Could not parse time range: {e}. Using full recording."
                    )
            elif detection_scope == "all_validated":
                # Run SEPARATE artifact detection for each validated section
                from rrational.gui.persistence import (
                    load_section_validations as load_vals_detect,
                )

                vals_detect = load_vals_detect(
                    participant_id,
                    st.session_state.get("data_dir"),
                    st.session_state.get("current_project"),
                )

                validated_sections_to_detect = []
                if vals_detect and vals_detect.get("sections"):
                    for sec_name, sec_data in vals_detect["sections"].items():
                        if sec_data.get("is_valid"):
                            validated_sections_to_detect.append((sec_name, sec_data))

                if validated_sections_to_detect:
                    # Run detection for each section and collect results
                    all_sections_results = {}
                    all_artifact_indices = []  # Merged for display
                    all_artifact_timestamps = []
                    all_artifact_rr = []
                    total_artifacts_all = 0
                    total_beats_all = 0

                    gap_handling_for_detection = st.session_state.get(
                        f"frag_gap_handling_{participant_id}", "include"
                    )
                    all_gap_adjacent = plot_data.get("gap_adjacent_indices", set())

                    # CRITICAL: Use ORIGINAL timestamps for section comparison, not sequential timestamps
                    # (timestamps_list may contain sequential timestamps in Signal Inspection mode)
                    original_ts_for_section = plot_data.get(
                        "original_timestamps", timestamps_list
                    )

                    with st.spinner(
                        f"Running artifact detection on {len(validated_sections_to_detect)} sections..."
                    ):
                        for sec_name, sec_data in sorted(
                            validated_sections_to_detect, key=lambda x: x[0]
                        ):
                            # Get section time range directly from saved validation data
                            # This avoids relying on session state which may be stale
                            start_ts = None
                            end_ts = None

                            start_evt = sec_data.get("start_event", {})
                            end_evt = sec_data.get("end_event", {})

                            # Parse timestamps from saved validation (ISO format strings)
                            if start_evt.get("timestamp"):
                                try:
                                    from datetime import datetime

                                    start_ts = datetime.fromisoformat(
                                        start_evt["timestamp"]
                                    )
                                except (ValueError, TypeError):
                                    pass

                            if end_evt.get("timestamp"):
                                try:
                                    from datetime import datetime

                                    end_ts = datetime.fromisoformat(
                                        end_evt["timestamp"]
                                    )
                                except (ValueError, TypeError):
                                    pass

                            if not start_ts or not end_ts:
                                st.warning(
                                    f"Could not find boundaries for section '{sec_name}', skipping."
                                )
                                continue

                            # Filter data for this section (normalize timestamps for safe comparison)
                            # Use ORIGINAL timestamps for comparison (saved validation uses original clock time)
                            start_norm = _normalize_ts(start_ts)
                            end_norm = _normalize_ts(end_ts)
                            sec_filtered = []
                            sec_offset = 0
                            for idx, (ts, rr) in enumerate(
                                zip(original_ts_for_section, rr_list)
                            ):
                                ts_norm = _normalize_ts(ts)
                                if (
                                    start_norm
                                    and end_norm
                                    and ts_norm
                                    and start_norm <= ts_norm <= end_norm
                                ):
                                    if not sec_filtered:
                                        sec_offset = idx
                                    sec_filtered.append((ts, rr))

                            if not sec_filtered:
                                st.warning(
                                    f"No data in section '{sec_name}', skipping."
                                )
                                continue

                            sec_timestamps = [d[0] for d in sec_filtered]
                            sec_rr = [d[1] for d in sec_filtered]

                            # Get gap-adjacent indices for this section
                            gap_adjacent_for_sec = set()
                            if (
                                gap_handling_for_detection == "boundary"
                                and all_gap_adjacent
                            ):
                                for global_idx in all_gap_adjacent:
                                    local_idx = global_idx - sec_offset
                                    if 0 <= local_idx < len(sec_rr):
                                        gap_adjacent_for_sec.add(local_idx)

                            # Run detection for this section
                            if (
                                gap_handling_for_detection == "boundary"
                                and gap_adjacent_for_sec
                            ):
                                sec_result = run_segmented_artifact_detection_at_gaps(
                                    sec_rr,
                                    sec_timestamps,
                                    gap_adjacent_for_sec,
                                    method=artifact_method,
                                    threshold_pct=artifact_threshold,
                                    segment_beats=segment_beats,
                                    window_s=window_s,
                                )
                            else:
                                sec_result = cached_artifact_detection(
                                    tuple(sec_rr),
                                    tuple(sec_timestamps),
                                    method=artifact_method,
                                    threshold_pct=artifact_threshold,
                                    segment_beats=segment_beats,
                                    window_s=window_s,
                                )
                                if gap_handling_for_detection == "boundary":
                                    sec_result = dict(sec_result)
                                    sec_result["independent_segment_analysis"] = True
                                    sec_result["segment_boundaries"] = []

                            sec_result = dict(sec_result)

                            # Map local indices to global indices
                            sec_global_indices = [
                                i + sec_offset
                                for i in sec_result.get("artifact_indices", [])
                            ]
                            sec_result["artifact_indices_global"] = sec_global_indices
                            sec_result["offset"] = sec_offset
                            sec_result["beat_count"] = len(sec_rr)

                            # Store timestamps and original RR for NN saving
                            sec_result["corrected_timestamps"] = sec_timestamps
                            sec_result["original_rr"] = sec_rr

                            # Generate diagnostic plot for this section if requested
                            if st.session_state.get(
                                f"show_diagnostic_plots_{participant_id}", False
                            ):
                                if artifact_method in (
                                    "kubios",
                                    "lipponen2019",
                                    "kubios_segmented",
                                    "lipponen2019_segmented",
                                ):
                                    try:
                                        # Check if this section has gap-separated segments
                                        sec_gap_segments = sec_result.get(
                                            "gap_segments", []
                                        )
                                        if (
                                            sec_gap_segments
                                            and len(sec_gap_segments) > 1
                                        ):
                                            # For segmented detection, generate diagnostic per segment
                                            sec_diag_plots = []
                                            for seg_idx, (
                                                seg_start,
                                                seg_end,
                                            ) in enumerate(sec_gap_segments):
                                                seg_rr = sec_rr[seg_start:seg_end]
                                                if len(seg_rr) >= 10:
                                                    seg_diag = generate_artifact_diagnostic_plots(
                                                        seg_rr
                                                    )
                                                    if seg_diag:
                                                        sec_diag_plots.append(
                                                            {
                                                                "section": sec_name,
                                                                "segment": seg_idx + 1,
                                                                "start": seg_start,
                                                                "end": seg_end,
                                                                "image": seg_diag,
                                                            }
                                                        )
                                            if sec_diag_plots:
                                                sec_result["diagnostic_plots"] = (
                                                    sec_diag_plots
                                                )
                                        else:
                                            # Use diagnostic captured during detection (ensures consistency)
                                            sec_diag = sec_result.get(
                                                "diagnostic_bytes"
                                            )
                                            if sec_diag:
                                                sec_result["diagnostic_plots"] = [
                                                    {
                                                        "section": sec_name,
                                                        "segment": None,
                                                        "image": sec_diag,
                                                    }
                                                ]
                                    except Exception as e:
                                        st.warning(
                                            f"Could not generate diagnostic plot for {sec_name}: {e}"
                                        )

                            # Store section result
                            all_sections_results[sec_name] = sec_result

                            # Merge for display
                            all_artifact_indices.extend(sec_global_indices)
                            all_artifact_timestamps.extend(
                                [
                                    timestamps_list[i]
                                    for i in sec_global_indices
                                    if 0 <= i < len(timestamps_list)
                                ]
                            )
                            all_artifact_rr.extend(
                                [
                                    rr_list[i]
                                    for i in sec_global_indices
                                    if 0 <= i < len(rr_list)
                                ]
                            )
                            total_artifacts_all += sec_result.get("total_artifacts", 0)
                            total_beats_all += len(sec_rr)

                    # Build full recording corrected_rr and aggregate artifact types by merging sections
                    full_corrected_rr = list(rr_list)  # Start with original
                    all_by_type = {
                        "ectopic": 0,
                        "missed": 0,
                        "extra": 0,
                        "longshort": 0,
                    }
                    all_indices_by_type = {
                        "ectopic": [],
                        "missed": [],
                        "extra": [],
                        "longshort": [],
                    }

                    for sec_name, sec_result in all_sections_results.items():
                        sec_corrected = sec_result.get("corrected_rr")
                        sec_offset = sec_result.get("offset", 0)
                        if sec_corrected:
                            sec_end = sec_offset + len(sec_corrected)
                            if sec_end <= len(full_corrected_rr):
                                full_corrected_rr[sec_offset:sec_end] = sec_corrected

                        # Aggregate artifact types (map local indices to global)
                        sec_by_type = sec_result.get("by_type", {})
                        sec_indices_by_type = sec_result.get("indices_by_type", {})
                        for artifact_type in [
                            "ectopic",
                            "missed",
                            "extra",
                            "longshort",
                        ]:
                            all_by_type[artifact_type] += sec_by_type.get(
                                artifact_type, 0
                            )
                            local_indices = sec_indices_by_type.get(artifact_type, [])
                            # Map local indices to global (add section offset)
                            global_indices = [i + sec_offset for i in local_indices]
                            all_indices_by_type[artifact_type].extend(global_indices)

                    problems = {
                        kind: "; ".join(
                            f"{name}: {result[kind]}"
                            for name, result in all_sections_results.items()
                            if result.get(kind)
                        )
                        for kind in ("error", "warning")
                    }

                    # Build merged artifact_result for display
                    artifact_result = {
                        **problems,
                        "artifact_indices": sorted(set(all_artifact_indices)),
                        "artifact_timestamps": all_artifact_timestamps,
                        "artifact_rr": all_artifact_rr,
                        "total_artifacts": total_artifacts_all,
                        "artifact_ratio": total_artifacts_all / total_beats_all
                        if total_beats_all > 0
                        else 0.0,
                        "method": artifact_method,
                        "threshold": artifact_threshold
                        if artifact_method == "threshold"
                        else None,
                        "scope": {
                            "type": "all_validated",
                            "sections": list(all_sections_results.keys()),
                        },
                        "section_key": "_all_validated",
                        "sections_results": all_sections_results,  # Per-section results for saving
                        "segment_beats": segment_beats,  # legacy
                        "window_s": window_s,
                        "by_type": all_by_type,
                        "indices_by_type": all_indices_by_type,
                        "corrected_rr": full_corrected_rr,  # Merged from all sections
                        "corrected_timestamps": list(original_timestamps),
                        "original_rr": rr_list,  # Full recording original RR for NN save
                    }

                    # Collect all diagnostic plots from all sections
                    if st.session_state.get(
                        f"show_diagnostic_plots_{participant_id}", False
                    ):
                        all_diag_plots = []
                        for sec_name, sec_result in all_sections_results.items():
                            sec_plots = sec_result.get("diagnostic_plots", [])
                            all_diag_plots.extend(sec_plots)
                        if all_diag_plots:
                            st.session_state[
                                f"artifact_diagnostic_fig_{participant_id}"
                            ] = all_diag_plots
                            st.success(
                                f"Diagnostic plots generated for {len(all_diag_plots)} section(s)/segment(s)"
                            )

                    # Store the merged artifact_result in session state for saving
                    # (normal detection path at line 6225 is skipped for all_validated)
                    st.session_state[f"artifacts_{participant_id}"] = artifact_result

                    # Skip the normal detection flow below
                    scope_info = {"type": "all_validated", "offset": 0}
                    # Set flag to skip normal detection
                    st.session_state[f"_all_validated_done_{participant_id}"] = True
                else:
                    st.warning(
                        "No validated sections found. Using full recording instead."
                    )
                    scope_info = {"type": "full"}

            # Run artifact detection (skip if all_validated already handled above)
            all_validated_done = st.session_state.pop(
                f"_all_validated_done_{participant_id}", False
            )

            if not all_validated_done:
                # Normal single-scope detection
                # Get gap handling setting from session state
                gap_handling_for_detection = st.session_state.get(
                    f"frag_gap_handling_{participant_id}", "include"
                )

                # Get gap_adjacent_indices for the detection scope
                gap_adjacent_for_scope = set()
                if gap_handling_for_detection == "boundary":
                    # Get gap adjacent indices from plot_data
                    all_gap_adjacent = plot_data.get("gap_adjacent_indices", set())
                    if all_gap_adjacent:
                        # Filter to only indices within the detection scope
                        scope_offset = scope_info.get("offset", 0)
                        scope_length = len(rr_for_detection)
                        # Map global indices to scope-local indices
                        for global_idx in all_gap_adjacent:
                            local_idx = global_idx - scope_offset
                            if 0 <= local_idx < scope_length:
                                gap_adjacent_for_scope.add(local_idx)

                # Use segmented detection at gaps if boundary mode is selected AND there are gaps in scope
                if gap_handling_for_detection == "boundary" and gap_adjacent_for_scope:
                    artifact_result = run_segmented_artifact_detection_at_gaps(
                        rr_for_detection,
                        timestamps_for_detection,
                        gap_adjacent_for_scope,
                        method=artifact_method,
                        threshold_pct=artifact_threshold,
                        segment_beats=segment_beats,
                        window_s=window_s,
                    )
                else:
                    artifact_result = cached_artifact_detection(
                        tuple(rr_for_detection),
                        tuple(timestamps_for_detection),
                        method=artifact_method,
                        threshold_pct=artifact_threshold,
                        segment_beats=segment_beats,
                        window_s=window_s,
                    )
                    # If boundary mode but no gaps in scope, mark as handled to skip legacy fallback
                    if gap_handling_for_detection == "boundary":
                        artifact_result = dict(artifact_result)
                        artifact_result["independent_segment_analysis"] = True
                        artifact_result[
                            "segment_boundaries"
                        ] = []  # No gaps in this scope

                # Always make a copy before modifying (cached result may be immutable)
                artifact_result = dict(artifact_result)

                # Ensure corrected_timestamps and original_rr are set for NN saving
                # (cached_artifact_detection returns these, but ensure they're set to full recording)
                if (
                    "corrected_timestamps" not in artifact_result
                    or artifact_result.get("corrected_timestamps") is None
                ):
                    artifact_result["corrected_timestamps"] = timestamps_list
                if (
                    "original_rr" not in artifact_result
                    or artifact_result.get("original_rr") is None
                ):
                    artifact_result["original_rr"] = rr_list

                # Map artifact indices back to full recording if scope was not full
                if scope_info["type"] != "full" and scope_info.get("offset", 0) > 0:
                    offset = scope_info["offset"]
                    artifact_result["artifact_indices"] = [
                        i + offset for i in artifact_result.get("artifact_indices", [])
                    ]
                    # Also map indices_by_type to global indices
                    if "indices_by_type" in artifact_result:
                        artifact_result["indices_by_type"] = {
                            k: [i + offset for i in v]
                            for k, v in artifact_result["indices_by_type"].items()
                        }
                    # Also map segment_boundaries to global indices
                    if "segment_boundaries" in artifact_result:
                        artifact_result["segment_boundaries"] = [
                            i + offset for i in artifact_result["segment_boundaries"]
                        ]
                    # Rebuild timestamps and RR from full recording indices
                    artifact_result["artifact_timestamps"] = [
                        timestamps_list[i]
                        for i in artifact_result["artifact_indices"]
                        if 0 <= i < len(timestamps_list)
                    ]
                    artifact_result["artifact_rr"] = [
                        rr_list[i]
                        for i in artifact_result["artifact_indices"]
                        if 0 <= i < len(rr_list)
                    ]

                    # Expand corrected_rr to full recording length for visualization
                    # Start with original RR, replace scope portion with corrected values
                    scope_corrected = artifact_result.get("corrected_rr")
                    if scope_corrected and len(scope_corrected) == len(
                        rr_for_detection
                    ):
                        full_corrected = list(rr_list)  # Start with original
                        scope_end = offset + len(scope_corrected)
                        if scope_end <= len(full_corrected):
                            full_corrected[offset:scope_end] = scope_corrected
                            artifact_result["corrected_rr"] = full_corrected
                            # Also expand corrected_timestamps and original_rr to match
                            artifact_result["corrected_timestamps"] = timestamps_list
                            artifact_result["original_rr"] = rr_list

                # Store scope info and detection parameters in result
                artifact_result["scope"] = scope_info
                artifact_result["threshold"] = (
                    artifact_threshold if artifact_method == "threshold" else None
                )
                artifact_result["segment_beats"] = segment_beats  # legacy
                artifact_result["window_s"] = window_s

                # Derive section_key from scope for section-scoped storage
                if scope_info["type"] == "section":
                    section_key = scope_info.get("name", "_full")
                elif scope_info["type"] == "custom":
                    # Use a unique key for custom time ranges
                    section_key = f"custom_{scope_info.get('start', '0')}-{scope_info.get('end', '0')}".replace(
                        ":", ""
                    )
                else:
                    section_key = "_full"
                artifact_result["section_key"] = section_key

                # Use diagnostic plot captured during detection (ensures consistency)
                if st.session_state.get(
                    f"show_diagnostic_plots_{participant_id}", False
                ):
                    # Use Lipponen methods for diagnostic plots (threshold method doesn't have NK2 diagnostics)
                    if artifact_method in (
                        "kubios",
                        "lipponen2019",
                        "kubios_segmented",
                        "lipponen2019_segmented",
                    ):
                        try:
                            # Check if we have gap-separated segments
                            gap_segments = artifact_result.get("gap_segments", [])
                            if gap_segments and len(gap_segments) > 1:
                                # For segmented detection, generate diagnostic per segment
                                # (each segment needs its own NeuroKit2 diagnostic)
                                with st.spinner(
                                    "Generating diagnostic plots for segments..."
                                ):
                                    diag_plots = []
                                    for seg_idx, (seg_start, seg_end) in enumerate(
                                        gap_segments
                                    ):
                                        seg_rr = rr_for_detection[seg_start:seg_end]
                                        if len(seg_rr) >= 10:
                                            seg_diag = (
                                                generate_artifact_diagnostic_plots(
                                                    seg_rr
                                                )
                                            )
                                            if seg_diag:
                                                diag_plots.append(
                                                    {
                                                        "segment": seg_idx + 1,
                                                        "start": seg_start,
                                                        "end": seg_end,
                                                        "image": seg_diag,
                                                    }
                                                )
                                    if diag_plots:
                                        st.session_state[
                                            f"artifact_diagnostic_fig_{participant_id}"
                                        ] = diag_plots
                                        st.success(
                                            f"Diagnostic plots generated for {len(diag_plots)} gap-segments"
                                        )
                                    else:
                                        st.warning(
                                            "No diagnostic plots could be generated (segments too small)"
                                        )
                            else:
                                # Single-scope detection: use diagnostic captured during detection
                                # This ensures EXACT consistency between diagnostic and Plotly artifacts
                                diag_result = artifact_result.get("diagnostic_bytes")
                                if diag_result is None:
                                    # Fallback: generate diagnostic if not captured (e.g., from cache)
                                    with st.spinner("Generating diagnostic plots..."):
                                        diag_result = (
                                            generate_artifact_diagnostic_plots(
                                                rr_for_detection
                                            )
                                        )
                                if diag_result is not None:
                                    st.session_state[
                                        f"artifact_diagnostic_fig_{participant_id}"
                                    ] = diag_result
                                    st.success(
                                        f"Diagnostic plots generated: {len(diag_result)} bytes"
                                    )
                                else:
                                    st.warning(
                                        "Diagnostic plots could not be generated"
                                    )
                        except Exception as e:
                            st.error(f"Error with diagnostic plots: {e}")
                            import traceback

                            st.code(traceback.format_exc())
                    else:
                        st.info(
                            f"Diagnostic plots not available for method '{artifact_method}' (only Lipponen/Kubios methods)"
                        )

            problem = artifact_result.get("error") or artifact_result.get("warning")
            st.session_state[f"artifact_problem_{participant_id}"] = problem and (
                "error" if artifact_result.get("error") else "warning",
                problem,
            )
            if artifact_result.get("error"):
                # Keep the previous artifacts, a failure is not "0 artifacts"
                saved_artifact_data.pop("force_redetect", None)
                st.session_state[detect_new_key] = False
                st.rerun()

            # Clear the force_redetect flag
            if force_redetect and f"artifacts_{participant_id}" in st.session_state:
                st.session_state[f"artifacts_{participant_id}"].pop(
                    "force_redetect", None
                )
            # Reset detection flag
            st.session_state[detect_new_key] = False
        elif has_saved_artifacts:
            # Use saved/loaded artifacts (no new detection)
            saved_scope = saved_artifact_data.get("scope", {})

            # Determine scoped timestamps based on scope offset and length
            scope_offset = 0
            scope_length = len(timestamps_list)
            if saved_scope:
                scope_offset = saved_scope.get("offset", 0)
                scope_length = saved_scope.get(
                    "length", len(timestamps_list) - scope_offset
                )

            # Check if we have corrected_rr from fresh detection (stored in session state)
            # vs. restored from disk (which doesn't include corrected_rr)
            # Apply scope slicing to timestamps and RR values
            scope_end = min(scope_offset + scope_length, len(timestamps_list))
            scoped_timestamps = timestamps_list[scope_offset:scope_end]
            scoped_rr = rr_list[scope_offset:scope_end]

            # Preserve corrected_rr and corrected_timestamps from session state
            # These were set during detection and should be passed through unchanged
            saved_corrected_rr = saved_artifact_data.get("corrected_rr")
            saved_corrected_timestamps = saved_artifact_data.get("corrected_timestamps")
            saved_original_rr = saved_artifact_data.get("original_rr")

            if saved_corrected_rr is not None:
                corrected_rr_source = "fresh_detection"
                is_restored = saved_artifact_data.get("restored_from_save", False)
                # Use saved timestamps/rr if available, otherwise fall back to scoped
                if saved_corrected_timestamps is None:
                    saved_corrected_timestamps = scoped_timestamps
                if saved_original_rr is None:
                    saved_original_rr = scoped_rr
            else:
                corrected_rr_source = "restored_from_save"
                is_restored = True
                saved_corrected_timestamps = scoped_timestamps
                saved_original_rr = scoped_rr

            artifact_result = {
                "artifact_indices": saved_artifact_data.get("artifact_indices", []),
                "artifact_timestamps": [
                    timestamps_list[i]
                    for i in saved_artifact_data.get("artifact_indices", [])
                    if 0 <= i < len(timestamps_list)
                ],
                "artifact_rr": [
                    rr_list[i]
                    for i in saved_artifact_data.get("artifact_indices", [])
                    if 0 <= i < len(rr_list)
                ],
                "total_artifacts": len(saved_artifact_data.get("artifact_indices", [])),
                "artifact_ratio": len(saved_artifact_data.get("artifact_indices", []))
                / len(rr_list)
                if rr_list
                else 0.0,
                "method": saved_artifact_data.get("method", "loaded"),
                "threshold": saved_artifact_data.get("threshold"),
                "by_type": saved_artifact_data.get("by_type", {}),
                "indices_by_type": saved_artifact_data.get("indices_by_type", {}),
                "scope": saved_scope,
                "section_key": saved_artifact_data.get("section_key", "_full"),
                "auto_split_to_sections": saved_artifact_data.get(
                    "auto_split_to_sections", False
                ),
                "sections_results": saved_artifact_data.get(
                    "sections_results"
                ),  # Per-section results for all_validated
                "segment_beats": saved_artifact_data.get("segment_beats"),
                "corrected_rr": saved_corrected_rr,
                "corrected_rr_source": corrected_rr_source,  # Track where corrected values came from
                "corrected_timestamps": saved_corrected_timestamps,
                "original_rr": saved_original_rr,
                "restored_from_save": is_restored,
                "segment_boundaries": saved_artifact_data.get("segment_boundaries", []),
                "independent_segment_analysis": saved_artifact_data.get(
                    "independent_segment_analysis", False
                ),
            }
        else:
            # No saved artifacts and no detection requested - empty result
            artifact_result = {
                "artifact_indices": [],
                "artifact_timestamps": [],
                "artifact_rr": [],
                "total_artifacts": 0,
                "artifact_ratio": 0.0,
                "method": "none",
                "by_type": {},
                "no_detection_yet": True,
            }
            if manual_artifacts:
                # Marks without a detection: the save step corrects these beats
                artifact_result["corrected_rr"] = rr_list
                artifact_result["corrected_timestamps"] = timestamps_list
                artifact_result["original_rr"] = rr_list

        # Get gap-adjacent indices from plot_data (beats immediately after gaps)
        gap_adjacent_indices = plot_data.get("gap_adjacent_indices", set())

        # Filter out gap-adjacent beats based on gap_handling setting
        # Skip if we already did independent segment analysis (boundary mode with new detection)
        already_segmented = artifact_result.get("independent_segment_analysis", False)
        original_artifact_indices = artifact_result.get("artifact_indices", [])
        gap_adjacent_excluded = []  # Track how many were excluded
        segment_boundaries = artifact_result.get(
            "segment_boundaries", []
        )  # May already be set

        if gap_handling == "exclude" and gap_adjacent_indices and not already_segmented:
            # Remove gap-adjacent beats from artifact detection
            filtered_indices = [
                i for i in original_artifact_indices if i not in gap_adjacent_indices
            ]
            gap_adjacent_excluded = [
                i for i in original_artifact_indices if i in gap_adjacent_indices
            ]

            # Update artifact_result with filtered data
            artifact_result = dict(artifact_result)  # Make a copy
            artifact_result["artifact_indices"] = filtered_indices
            artifact_result["artifact_timestamps"] = [
                timestamps_list[i]
                for i in filtered_indices
                if 0 <= i < len(timestamps_list)
            ]
            artifact_result["artifact_rr"] = [
                rr_list[i] for i in filtered_indices if 0 <= i < len(rr_list)
            ]
            artifact_result["total_artifacts"] = len(filtered_indices)
            artifact_result["artifact_ratio"] = (
                len(filtered_indices) / len(rr_list) if rr_list else 0.0
            )
            artifact_result["gap_adjacent_excluded"] = len(gap_adjacent_excluded)

        elif (
            gap_handling == "boundary"
            and gap_adjacent_indices
            and not already_segmented
        ):
            # Legacy fallback: Remove gap-adjacent beats AND mark as segment boundaries
            # (only used for saved/loaded artifacts that weren't analyzed with independent segments)
            filtered_indices = [
                i for i in original_artifact_indices if i not in gap_adjacent_indices
            ]
            gap_adjacent_excluded = [
                i for i in original_artifact_indices if i in gap_adjacent_indices
            ]
            segment_boundaries = sorted(gap_adjacent_indices)

            # Update artifact_result with filtered data
            artifact_result = dict(artifact_result)  # Make a copy
            artifact_result["artifact_indices"] = filtered_indices
            artifact_result["artifact_timestamps"] = [
                timestamps_list[i]
                for i in filtered_indices
                if 0 <= i < len(timestamps_list)
            ]
            artifact_result["artifact_rr"] = [
                rr_list[i] for i in filtered_indices if 0 <= i < len(rr_list)
            ]
            artifact_result["total_artifacts"] = len(filtered_indices)
            artifact_result["artifact_ratio"] = (
                len(filtered_indices) / len(rr_list) if rr_list else 0.0
            )
            artifact_result["gap_adjacent_excluded"] = len(gap_adjacent_excluded)
            artifact_result["segment_boundaries"] = segment_boundaries

        # Keep every detected artifact, also those the user unmarked. Otherwise an
        # unmarked beat could not be marked again or restored by a reset.
        detected_result = artifact_result

        # Apply user exclusions (manually unmarked detected artifacts), display only
        artifact_exclusions_key = f"artifact_exclusions_{participant_id}"
        user_exclusions = st.session_state.get(artifact_exclusions_key, set())
        if user_exclusions:
            # Store original indices before filtering
            all_detected_indices = artifact_result.get("artifact_indices", [])
            # Filter out user-excluded artifacts
            active_indices = [
                i for i in all_detected_indices if i not in user_exclusions
            ]
            excluded_indices = [i for i in all_detected_indices if i in user_exclusions]

            # Update artifact_result
            artifact_result = dict(artifact_result)  # Make a copy
            artifact_result["artifact_indices"] = active_indices
            artifact_result["artifact_timestamps"] = [
                timestamps_list[i]
                for i in active_indices
                if 0 <= i < len(timestamps_list)
            ]
            artifact_result["artifact_rr"] = [
                rr_list[i] for i in active_indices if 0 <= i < len(rr_list)
            ]
            artifact_result["total_artifacts"] = len(active_indices)
            artifact_result["artifact_ratio"] = (
                len(active_indices) / len(rr_list) if rr_list else 0.0
            )
            # Store excluded info for visualization
            artifact_result["user_excluded_indices"] = excluded_indices
            artifact_result["user_excluded_timestamps"] = [
                timestamps_list[i]
                for i in excluded_indices
                if 0 <= i < len(timestamps_list)
            ]
            artifact_result["user_excluded_rr"] = [
                rr_list[i] for i in excluded_indices if 0 <= i < len(rr_list)
            ]
            artifact_result["user_excluded_count"] = len(excluded_indices)

        # Signal Inspection shows added-up RR intervals without the gaps. Saved
        # intervals need the times of the recording.
        nn_times = detected_result.get("corrected_timestamps")
        if nn_times:
            first = 0
            if len(nn_times) < len(original_timestamps):
                first = (detected_result.get("scope") or {}).get("offset", 0)
            detected_result["corrected_timestamps"] = list(
                original_timestamps[first : first + len(nn_times)]
            )
        st.session_state[f"artifacts_{participant_id}"] = detected_result

        # Rerun after new detection to update Quick Save expander with new artifact data
        if just_ran_detection:
            st.rerun()

        if artifact_result and artifact_result["total_artifacts"] > 0:
            # Show artifact summary based on method
            by_type = artifact_result["by_type"]
            method_used = artifact_result.get("method", "threshold")

            # Build summary message with gap handling and user exclusion info
            gap_excluded_count = artifact_result.get("gap_adjacent_excluded", 0)
            user_excluded_count = artifact_result.get("user_excluded_count", 0)
            gap_suffix = ""
            if gap_excluded_count > 0:
                gap_suffix = f" | {gap_excluded_count} gap-adjacent excluded"
            if user_excluded_count > 0:
                gap_suffix += f" | {user_excluded_count} manually unmarked"
            boundary_count = len(artifact_result.get("segment_boundaries", []))
            if boundary_count > 0:
                gap_suffix += f" | {boundary_count} segment boundaries"

            # Show scope info if not full recording
            scope_info = artifact_result.get("scope") or {"type": "full"}
            scope_prefix = ""
            if scope_info.get("type") == "section":
                scope_prefix = f"[Section: {scope_info.get('name', 'unknown')}] "
            elif scope_info.get("type") == "custom":
                scope_prefix = f"[Range: {scope_info.get('start', '?')}-{scope_info.get('end', '?')}] "

            # Format method display name
            method_display_names = {
                "threshold": f"Threshold ({artifact_threshold * 100:.0f}%)",
                "lipponen2019": "Lipponen 2019",
                "lipponen2019_segmented": "Lipponen 2019 (segmented)",
                "kubios": "Kubios",
                "kubios_segmented": "Kubios (segmented)",
            }
            method_display = method_display_names.get(method_used, method_used)

            # Show artifact summary with Clear button
            col_summary, col_clear_btn = st.columns([5, 1])
            with col_summary:
                if method_used == "threshold":
                    st.info(
                        f"{scope_prefix}**{artifact_result['total_artifacts']} artifacts detected** "
                        f"({artifact_result['artifact_ratio'] * 100:.1f}%) - "
                        f"Method: {method_display}{gap_suffix}"
                    )
                else:
                    st.info(
                        f"{scope_prefix}**{artifact_result['total_artifacts']} artifacts detected** "
                        f"({artifact_result['artifact_ratio'] * 100:.1f}%) - "
                        f"Ectopic: {by_type.get('ectopic', 0)}, "
                        f"Missed: {by_type.get('missed', 0)}, "
                        f"Extra: {by_type.get('extra', 0)}, "
                        f"Long/Short: {by_type.get('longshort', 0)}{gap_suffix}"
                    )
            with col_clear_btn:
                if st.button(
                    "Clear",
                    key=f"clear_artifacts_result_{participant_id}",
                    help="Clear algorithm-detected artifacts",
                ):
                    if f"artifacts_{participant_id}" in st.session_state:
                        del st.session_state[f"artifacts_{participant_id}"]
                    loaded_info_key = f"artifacts_loaded_info_{participant_id}"
                    if loaded_info_key in st.session_state:
                        del st.session_state[loaded_info_key]
                    st.rerun()  # Full rerun to update Signal Inspection section

            # Display per-gap-segment stats (from independent segment analysis)
            gap_segment_stats = artifact_result.get("gap_segment_stats", [])
            if gap_segment_stats and len(gap_segment_stats) > 1:
                with st.expander(
                    f"Gap-Separated Segments ({len(gap_segment_stats)} segments)",
                    expanded=True,
                ):
                    st.caption("Each segment between gaps was analyzed independently:")
                    # Create display DataFrame
                    gap_df_data = []
                    for gs in gap_segment_stats:
                        by_type = gs.get("by_type", {})
                        gap_df_data.append(
                            {
                                "Segment": gs["gap_segment"],
                                "Beats": f"{gs['start_beat']}-{gs['end_beat']}",
                                "N Beats": gs["n_beats"],
                                "Artifacts": gs["n_artifacts"],
                                "Rate %": gs["artifact_pct"],
                                "Ectopic": by_type.get("ectopic", 0),
                                "Missed": by_type.get("missed", 0),
                                "Extra": by_type.get("extra", 0),
                                "Long/Short": by_type.get("longshort", 0),
                            }
                        )
                    gap_df = get_pandas().DataFrame(gap_df_data)

                    def highlight_high_artifacts_gap(row):
                        if row["Rate %"] > 10:
                            return ["background-color: #ffcccc"] * len(row)
                        elif row["Rate %"] > 5:
                            return ["background-color: #fff3cd"] * len(row)
                        return [""] * len(row)

                    st.dataframe(
                        gap_df.style.apply(highlight_high_artifacts_gap, axis=1).format(
                            {"Rate %": "{:.1f}"}
                        ),
                        use_container_width=True,
                        hide_index=True,
                    )

            # Display segment assessment table for segmented methods
            segment_stats = artifact_result.get("segment_stats", [])
            detection_segments = artifact_result.get("segments", [])
            if segment_stats:
                from rrational.gui.segmentation import (
                    format_ms_as_time,
                    should_exclude_segment,
                )

                with st.expander(
                    f"Segment Assessment ({len(segment_stats)} segments)", expanded=True
                ):
                    st.caption(
                        "Assess each segment individually. Excluded segments will be skipped in analysis."
                    )

                    pd_mod = get_pandas()

                    # Build display data with time info
                    seg_df_data = []
                    for s in segment_stats:
                        start_ms = s.get("start_ms", 0)
                        end_ms = s.get("end_ms", 0)
                        duration_s = s.get("duration_s", 0)
                        quality = s.get("quality_grade", "")
                        time_range = (
                            f"{format_ms_as_time(start_ms)} - {format_ms_as_time(end_ms)}"
                            if start_ms or end_ms
                            else f"{s.get('start_beat', 0)}-{s.get('end_beat', 0)}"
                        )

                        seg_df_data.append(
                            {
                                "#": s["segment"],
                                "Time": time_range,
                                "Duration": f"{duration_s:.0f}s" if duration_s else "",
                                "Beats": s["n_beats"],
                                "Artifacts": s["n_artifacts"],
                                "Rate %": s["artifact_pct"],
                                "Quality": quality,
                            }
                        )

                    seg_df = pd_mod.DataFrame(seg_df_data)

                    # Color-coded display
                    quality_colors = {
                        "excellent": "#d4edda",  # green
                        "good": "#e2f0cb",  # light green
                        "moderate": "#fff3cd",  # yellow
                        "poor": "#f8d7da",  # red
                    }

                    def highlight_quality(row):
                        color = quality_colors.get(row.get("Quality", ""), "")
                        return [f"background-color: {color}" if color else ""] * len(
                            row
                        )

                    st.dataframe(
                        seg_df.style.apply(highlight_quality, axis=1).format(
                            {"Rate %": "{:.1f}"}
                        ),
                        use_container_width=True,
                        hide_index=True,
                    )

                    # Include/exclude controls
                    if detection_segments:
                        seg_inclusion_key = f"segment_inclusion_{participant_id}"
                        if seg_inclusion_key not in st.session_state:
                            # Initialize from quality grades
                            st.session_state[seg_inclusion_key] = {
                                seg.idx: seg.included for seg in detection_segments
                            }

                        col_all, col_none, col_auto = st.columns(3)
                        with col_all:
                            if st.button(
                                "Include All", key=f"seg_include_all_{participant_id}"
                            ):
                                st.session_state[seg_inclusion_key] = {
                                    seg.idx: True for seg in detection_segments
                                }
                                st.rerun()
                        with col_none:
                            if st.button(
                                "Exclude All", key=f"seg_exclude_all_{participant_id}"
                            ):
                                st.session_state[seg_inclusion_key] = {
                                    seg.idx: False for seg in detection_segments
                                }
                                st.rerun()
                        with col_auto:
                            if st.button(
                                "Auto (Quigley)",
                                key=f"seg_auto_{participant_id}",
                                help="Exclude segments with >10% artifacts or <50 beats",
                            ):
                                st.session_state[seg_inclusion_key] = {
                                    seg.idx: not should_exclude_segment(seg)
                                    for seg in detection_segments
                                }
                                st.rerun()

                        # Per-segment toggles
                        inclusion = st.session_state[seg_inclusion_key]
                        changed = False
                        for seg in detection_segments:
                            label = f"Seg {seg.idx + 1}: {format_ms_as_time(seg.start_ms)}-{format_ms_as_time(seg.end_ms)} ({seg.quality_grade})"
                            new_val = st.checkbox(
                                label,
                                value=inclusion.get(seg.idx, True),
                                key=f"seg_incl_{participant_id}_{seg.idx}",
                            )
                            if new_val != inclusion.get(seg.idx, True):
                                inclusion[seg.idx] = new_val
                                seg.included = new_val
                                changed = True
                        if changed:
                            st.session_state[seg_inclusion_key] = inclusion

                        # Summary
                        n_included = sum(1 for v in inclusion.values() if v)
                        st.caption(
                            f"{n_included}/{len(detection_segments)} segments included for analysis"
                        )

                    else:
                        # Legacy fallback: no Segment objects, just show summary
                        avg_pct = seg_df["Rate %"].mean()
                        max_pct = seg_df["Rate %"].max()
                        high_segments = len(seg_df[seg_df["Rate %"] > 10])
                        st.caption(
                            f"Avg: {avg_pct:.1f}% | Max: {max_pct:.1f}% | Segments >10%: {high_segments}"
                        )

            # Display NeuroKit2 diagnostic plots if generated
            diag_fig_key = f"artifact_diagnostic_fig_{participant_id}"
            if (
                diag_fig_key in st.session_state
                and st.session_state[diag_fig_key] is not None
            ):
                diag_data = st.session_state[diag_fig_key]

                # Check if it's a list of segment/section plots or a single image
                if isinstance(diag_data, list):
                    # Check if it's section-based (all_validated) or gap-segment-based
                    has_sections = any(p.get("section") for p in diag_data)

                    if has_sections:
                        # Section-based plots (from all_validated detection)
                        with st.expander(
                            f"NeuroKit2 Diagnostic Plots ({len(diag_data)} sections/segments)",
                            expanded=True,
                        ):
                            st.caption(
                                "Each section was analyzed independently. "
                                "**Left column:** Artifact types (top), consecutive-difference criterion (middle), "
                                "difference-from-median criterion (bottom). "
                                "**Right column:** Subspace classification showing ectopic (red) and long/short (yellow/green) regions."
                            )
                            for plot_info in diag_data:
                                section_name = plot_info.get("section", "Unknown")
                                segment_num = plot_info.get("segment")
                                if segment_num:
                                    # Section with gap segments
                                    st.markdown(
                                        f"**{section_name}** - Gap Segment {segment_num} (beats {plot_info.get('start', '?')}-{plot_info.get('end', '?')})"
                                    )
                                else:
                                    # Section without gaps
                                    st.markdown(f"**{section_name}**")
                                st.image(plot_info["image"], use_container_width=True)
                                st.markdown("---")
                            # Add button to close/clear the diagnostic plots
                            if st.button(
                                "Close diagnostic plots",
                                key=f"close_diag_plots_{participant_id}",
                            ):
                                del st.session_state[diag_fig_key]
                                st.rerun()
                    else:
                        # Multiple gap-segment plots (single-scope detection)
                        with st.expander(
                            f"NeuroKit2 Diagnostic Plots ({len(diag_data)} gap-segments)",
                            expanded=True,
                        ):
                            st.caption(
                                "Each gap-separated segment was analyzed independently. "
                                "**Left column:** Artifact types (top), consecutive-difference criterion (middle), "
                                "difference-from-median criterion (bottom). "
                                "**Right column:** Subspace classification showing ectopic (red) and long/short (yellow/green) regions."
                            )
                            for plot_info in diag_data:
                                st.markdown(
                                    f"**Gap Segment {plot_info['segment']}** (beats {plot_info['start']}-{plot_info['end']})"
                                )
                                st.image(plot_info["image"], use_container_width=True)
                                st.markdown("---")
                            # Add button to close/clear the diagnostic plots
                            if st.button(
                                "Close diagnostic plots",
                                key=f"close_diag_plots_{participant_id}",
                            ):
                                del st.session_state[diag_fig_key]
                                st.rerun()
                else:
                    # Single diagnostic plot (bytes)
                    with st.expander("NeuroKit2 Diagnostic Plots", expanded=True):
                        st.image(diag_data, use_container_width=True)
                        st.caption(
                            "**Left column:** Artifact types (top), consecutive-difference criterion (middle), "
                            "difference-from-median criterion (bottom). "
                            "**Right column:** Subspace classification showing ectopic (red) and long/short (yellow/green) regions."
                        )
                        # Add button to close/clear the diagnostic plots
                        if st.button(
                            "Close diagnostic plots",
                            key=f"close_diag_plots_{participant_id}",
                        ):
                            del st.session_state[diag_fig_key]
                            st.rerun()

            # Add artifact markers to plot - show by type if available (like NeuroKit2)
            indices_by_type = artifact_result.get("indices_by_type", {})

            if indices_by_type and any(indices_by_type.values()):
                # Show artifacts by type. All types use the configured artifact
                # colour (Settings / ColorScheme, #25); the type is encoded by the
                # marker symbol, so it is also readable without colour vision.
                artifact_type_styles = {
                    "ectopic": {"symbol": "x", "name": "Ectopic"},
                    "missed": {"symbol": "triangle-down", "name": "Missed (false neg)"},
                    "extra": {"symbol": "triangle-up", "name": "Extra (false pos)"},
                    "longshort": {"symbol": "diamond", "name": "Long/Short"},
                }

                for artifact_type, indices in indices_by_type.items():
                    if not indices:
                        continue
                    style = artifact_type_styles.get(
                        artifact_type, {"symbol": "x", "name": artifact_type}
                    )
                    # Get timestamps and RR values for these indices
                    type_ts = [
                        timestamps_list[i]
                        for i in indices
                        if 0 <= i < len(timestamps_list)
                    ]
                    type_rr = [rr_list[i] for i in indices if 0 <= i < len(rr_list)]
                    if type_ts:
                        fig.add_trace(
                            ScatterType(
                                x=type_ts,
                                y=type_rr,
                                mode="markers",
                                name=f"{style['name']} ({len(type_ts)})",
                                marker=dict(
                                    size=10,
                                    color=artifact_color,
                                    symbol=style["symbol"],
                                    line=dict(width=2),
                                ),
                                hovertemplate=f"Time: %{{x}}<br>RR: %{{y}} ms ({artifact_type.upper()})<extra></extra>",
                            )
                        )
            elif artifact_result["artifact_timestamps"]:
                # Fallback: show all artifacts with single color (threshold method or no type info)
                fig.add_trace(
                    ScatterType(
                        x=artifact_result["artifact_timestamps"],
                        y=artifact_result["artifact_rr"],
                        mode="markers",
                        name=f"Artifacts ({method_used})",
                        marker=dict(
                            # Respect the user's artifact colour (Settings, #25)
                            size=8,
                            color=artifact_color,
                            symbol="x",
                            line=dict(width=2),
                        ),
                        hovertemplate="Time: %{x}<br>RR: %{y} ms (ARTIFACT)<extra></extra>",
                    )
                )

            # Add user-excluded artifact markers (dimmed gray circles with X)
            excluded_ts = artifact_result.get("user_excluded_timestamps", [])
            excluded_rr = artifact_result.get("user_excluded_rr", [])
            if excluded_ts:
                fig.add_trace(
                    ScatterType(
                        x=excluded_ts,
                        y=excluded_rr,
                        mode="markers",
                        name=f"Excluded ({len(excluded_ts)})",
                        marker=dict(
                            size=10,
                            color="gray",
                            symbol="circle-x-open",
                            line=dict(width=1),
                        ),
                        opacity=0.5,
                        hovertemplate="Time: %{x}<br>RR: %{y} ms (EXCLUDED - click to re-enable)<extra></extra>",
                    )
                )

            # Add segment boundary markers (cyan diamonds) when using boundary mode
            segment_boundaries = artifact_result.get("segment_boundaries", [])
            if segment_boundaries:
                boundary_ts = [
                    timestamps_list[i]
                    for i in segment_boundaries
                    if 0 <= i < len(timestamps_list)
                ]
                boundary_rr = [
                    rr_list[i] for i in segment_boundaries if 0 <= i < len(rr_list)
                ]
                if boundary_ts:
                    fig.add_trace(
                        ScatterType(
                            x=boundary_ts,
                            y=boundary_rr,
                            mode="markers",
                            name=f"Segment Boundaries ({len(boundary_ts)})",
                            marker=dict(
                                size=10,
                                color="cyan",
                                symbol="diamond-open",
                                line=dict(width=2),
                            ),
                            hovertemplate="Time: %{x}<br>RR: %{y} ms (SEGMENT BOUNDARY)<extra></extra>",
                        )
                    )

            # Collect manual artifact indices that are valid for current plot data (manual_artifacts already defined above)
            manual_artifact_indices = []
            for art in manual_artifacts:
                plot_idx = art.get("plot_idx", -1)
                if 0 <= plot_idx < len(rr_list):
                    manual_artifact_indices.append(plot_idx)

            # Show corrected NN intervals (only from fresh detection, not saved files)
            # Note: Saved NN files are used for HRV analysis but can't be reliably
            # visualized in the full recording view due to timestamp alignment issues
            algo_count = len(artifact_result["artifact_indices"])
            if show_corrected:
                nn_displayed = False
                # nn_source tracking removed (unused)

                # Show computed corrected_rr if available (from fresh detection)
                corrected_rr = artifact_result.get("corrected_rr")
                is_restored = artifact_result.get("restored_from_save", False)

                if not nn_displayed and corrected_rr is not None:
                    if len(corrected_rr) == len(timestamps_list):
                        corrected_rr = nn_from_final_artifacts(
                            rr_list,
                            corrected_rr,
                            set(artifact_result["artifact_indices"])
                            | set(manual_artifact_indices),
                            detection_segment_starts(artifact_result),
                        )
                        fig.add_trace(
                            ScatterType(
                                x=timestamps_list[::step],
                                y=corrected_rr[::step],
                                mode="lines",
                                name="Corrected (NN)",
                                line=dict(
                                    width=2,
                                    color=plot_colors.get("nn_line", "#28A745"),
                                    dash="dot",
                                ),
                                opacity=0.7,
                                hovertemplate="Time: %{x}<br>NN: %{y:.0f} ms<extra></extra>",
                            )
                        )
                        nn_displayed = True
                        manual_count = len(manual_artifact_indices)
                        if manual_count > 0:
                            st.info(
                                f"Correction preview (not saved): {algo_count} detected and {manual_count} manually marked artifacts corrected"
                            )
                        else:
                            st.info(
                                f"Correction preview (not saved): {algo_count} artifacts corrected"
                            )

                if not nn_displayed and algo_count > 0 and is_restored:
                    # Restored from save - NN data exists but can't be visualized
                    st.info(
                        "NN visualization requires fresh detection. Run **Detect New Artifacts** to see the corrected line. "
                        "(Saved NN data is still used for HRV analysis.)"
                    )

                if not nn_displayed and algo_count == 0:
                    st.info(
                        "No artifacts detected - NN line would be identical to RR line."
                    )
        elif artifact_result.get("no_detection_yet"):
            # No detection has been run yet - show instructions
            st.info(
                "No artifact detection yet. Use **Detect New Artifacts** to run detection."
            )
        elif (
            artifact_result.get("restored_from_save")
            and artifact_result["total_artifacts"] == 0
        ):
            # Loaded from save but had no artifacts
            st.info(
                "No artifacts in saved data. Use **Detect New Artifacts** to run new detection."
            )

    # Display manual artifacts (purple diamond markers) - only when show_artifacts is enabled
    if show_artifacts and manual_artifacts:
        # Get timestamps and RR values for manual artifacts
        manual_ts = []
        manual_rr = []
        timestamps = plot_data["timestamps"]
        rr_values = plot_data["rr_values"]

        for art in manual_artifacts:
            plot_idx = art.get("plot_idx", 0)
            if 0 <= plot_idx < len(timestamps):
                manual_ts.append(timestamps[plot_idx])
                manual_rr.append(rr_values[plot_idx])

        if manual_ts:
            fig.add_trace(
                ScatterType(
                    x=manual_ts,
                    y=manual_rr,
                    mode="markers",
                    name=f"Manual Artifacts ({len(manual_ts)})",
                    marker=dict(
                        size=12,
                        color="purple",
                        symbol="diamond",
                        line=dict(width=2, color="white"),
                    ),
                    hovertemplate="Time: %{x}<br>RR: %{y} ms (MANUAL)<extra></extra>",
                )
            )

    if show_variability:
        changepoint_result = cached_quality_analysis(
            tuple(rr_list), tuple(timestamps_list)
        )
        st.session_state[f"changepoints_{participant_id}"] = changepoint_result

        if changepoint_result and changepoint_result.get("changepoint_indices"):
            n_ts = len(timestamps_list)
            for seg_stats in changepoint_result["segment_stats"]:
                start_idx = seg_stats["start_idx"]
                end_idx = min(seg_stats["end_idx"], n_ts - 1)
                if start_idx < n_ts and end_idx < n_ts:
                    cv = seg_stats.get("cv", 0)
                    if cv > 0.15:
                        fill_color = "rgba(255, 0, 0, 0.1)"
                    elif cv > 0.10:
                        fill_color = "rgba(255, 165, 0, 0.1)"
                    else:
                        fill_color = "rgba(0, 255, 0, 0.05)"
                    fig.add_shape(
                        type="rect",
                        x0=timestamps_list[start_idx],
                        x1=timestamps_list[end_idx],
                        y0=y_min - 0.05 * y_range,
                        y1=y_max + 0.05 * y_range,
                        fillcolor=fill_color,
                        line=dict(width=0),
                        layer="below",
                    )

    # Visualize gaps (skip for single-file VNS and Signal Inspection mode - timestamps are synthesized)
    # Enable for multi-file VNS data where gaps between files are real
    # PERFORMANCE: Limit gaps shown to prevent plot slowdown
    MAX_GAPS_SHOWN = 50
    enable_gap_visualization = not is_vns_data or vns_has_multiple_files
    if (
        show_gaps
        and gap_result.get("gaps")
        and enable_gap_visualization
        and not use_sequential_timestamps
    ):
        gaps_to_show = gap_result["gaps"]
        total_gaps = len(gaps_to_show)
        if total_gaps > MAX_GAPS_SHOWN:
            # Show largest gaps only when there are too many
            gaps_to_show = sorted(
                gaps_to_show, key=lambda g: g["duration_s"], reverse=True
            )[:MAX_GAPS_SHOWN]
            st.caption(
                f"Showing {MAX_GAPS_SHOWN} largest gaps of {total_gaps} total (raise threshold to reduce)"
            )

        for gap in gaps_to_show:
            fig.add_shape(
                type="rect",
                x0=gap["start_time"],
                x1=gap["end_time"],
                y0=y_min - 0.05 * y_range,
                y1=y_max + 0.05 * y_range,
                fillcolor="rgba(128, 128, 128, 0.3)",
                line=dict(color="rgba(128, 128, 128, 0.8)", width=2, dash="dot"),
                layer="below",
            )
            mid_time = gap["start_time"] + (gap["end_time"] - gap["start_time"]) / 2
            fig.add_annotation(
                x=mid_time,
                y=y_min - 0.1 * y_range,
                text=f"GAP: {gap['duration_s']:.1f}s",
                showarrow=False,
                font=dict(color="red", size=9),
                bgcolor="rgba(255,255,255,0.8)",
            )

    # In Signal Inspection mode, show gap markers at sequential positions
    # These mark where signal loss occurred in the original recording
    # Use the same gap_result from cached_gap_detection for consistency
    if use_sequential_timestamps and show_gaps and enable_gap_visualization:
        gaps_from_result = gap_result.get("gaps", [])
        MAX_GAPS_SHOWN = 50
        gaps_to_show = gaps_from_result[:MAX_GAPS_SHOWN]
        if len(gaps_from_result) > MAX_GAPS_SHOWN:
            st.caption(
                f"Showing {MAX_GAPS_SHOWN} of {len(gaps_from_result)} signal loss markers"
            )

        for gap_info in gaps_to_show:
            # Get the end index of the gap (beat after gap)
            gap_end_idx = gap_info.get("end_idx", 0)
            gap_duration = gap_info.get("duration_s", 0)
            # Map to sequential timestamp position
            if gap_end_idx < len(sequential_timestamps):
                gap_ts = sequential_timestamps[gap_end_idx]
                # Add a vertical line at the gap position (dashed gray)
                fig.add_shape(
                    type="line",
                    x0=gap_ts,
                    x1=gap_ts,
                    y0=y_min - 0.05 * y_range,
                    y1=y_max + 0.05 * y_range,
                    line=dict(color="rgba(128, 128, 128, 0.8)", width=2, dash="dot"),
                )
                fig.add_annotation(
                    x=gap_ts,
                    y=y_min - 0.1 * y_range,
                    text=f"GAP: {gap_duration:.1f}s",
                    showarrow=False,
                    font=dict(color="gray", size=8),
                    bgcolor="rgba(255,255,255,0.7)",
                )

    # Condition sections overlay (from generated_events or condition_events)
    condition_events = stored_data.get(
        "condition_events",
        stored_data.get("generated_events", stored_data.get("music_events", [])),
    )
    if show_condition_sections and condition_events:
        # Dynamic color palette for any number of conditions
        _palette = [
            "rgba(65, 105, 225, 0.15)",
            "rgba(50, 205, 50, 0.15)",
            "rgba(255, 140, 0, 0.15)",
            "rgba(220, 20, 60, 0.15)",
            "rgba(148, 103, 189, 0.15)",
            "rgba(0, 191, 255, 0.15)",
            "rgba(255, 215, 0, 0.15)",
            "rgba(127, 255, 0, 0.15)",
        ]
        _line_palette = [
            "#4169E1",
            "#32CD32",
            "#FF8C00",
            "#DC143C",
            "#9467BD",
            "#00BFFF",
            "#FFD700",
            "#7FFF00",
        ]
        condition_sections = {}
        for evt in condition_events:
            if isinstance(evt, dict):
                label = evt.get("raw_label") or str(evt)
                timestamp = evt.get("first_timestamp")
            else:
                label = evt.raw_label if hasattr(evt, "raw_label") else str(evt)
                timestamp = (
                    evt.first_timestamp if hasattr(evt, "first_timestamp") else None
                )
            if not timestamp:
                continue
            if isinstance(timestamp, str):
                from datetime import datetime

                timestamp = datetime.fromisoformat(timestamp)
            if label.endswith("_start"):
                cond_type = label.replace("_start", "")
                if cond_type not in condition_sections:
                    condition_sections[cond_type] = []
                condition_sections[cond_type].append({"start": timestamp, "end": None})
            elif label.endswith("_end"):
                cond_type = label.replace("_end", "")
                if cond_type in condition_sections:
                    for sec in reversed(condition_sections[cond_type]):
                        if sec["end"] is None:
                            sec["end"] = timestamp
                            break

        # Assign colors dynamically based on sorted condition names
        sorted_conditions = sorted(condition_sections.keys())
        cond_color_map = {
            c: _palette[i % len(_palette)] for i, c in enumerate(sorted_conditions)
        }
        # _line_palette available via sorted_conditions index if needed

        for cond_type, sections in condition_sections.items():
            color = cond_color_map.get(cond_type, "rgba(128, 128, 128, 0.1)")
            for sec in sections:
                if sec["start"] and sec["end"]:
                    fig.add_shape(
                        type="rect",
                        x0=sec["start"],
                        x1=sec["end"],
                        y0=y_min - 0.05 * y_range,
                        y1=y_max + 0.05 * y_range,
                        fillcolor=color,
                        line=dict(width=0),
                        layer="below",
                    )
                    mid_time = sec["start"] + (sec["end"] - sec["start"]) / 2
                    fig.add_annotation(
                        x=mid_time,
                        y=y_max + 0.08 * y_range,
                        text=cond_type.replace("_", " ").title(),
                        showarrow=False,
                        font=dict(size=8, color="gray"),
                    )

    # Condition event lines
    if show_condition_events and condition_events:
        # Reuse dynamic color mapping
        _line_palette_evt = [
            "#4169E1",
            "#32CD32",
            "#FF8C00",
            "#DC143C",
            "#9467BD",
            "#00BFFF",
            "#FFD700",
            "#7FFF00",
        ]
        _seen_types = sorted(
            {
                (
                    evt.get("raw_label")
                    if isinstance(evt, dict)
                    else getattr(evt, "raw_label", "")
                )
                .replace("_start", "")
                .replace("_end", "")
                for evt in condition_events
            }
        )
        _evt_color_map = {
            c: _line_palette_evt[i % len(_line_palette_evt)]
            for i, c in enumerate(_seen_types)
        }
        for evt in condition_events:
            if isinstance(evt, dict):
                label = evt.get("raw_label") or str(evt)
                timestamp = evt.get("first_timestamp")
            else:
                label = evt.raw_label if hasattr(evt, "raw_label") else str(evt)
                timestamp = (
                    evt.first_timestamp if hasattr(evt, "first_timestamp") else None
                )
            if timestamp:
                if isinstance(timestamp, str):
                    from datetime import datetime

                    timestamp = datetime.fromisoformat(timestamp)
                cond_type = label.replace("_start", "").replace("_end", "")
                color = _evt_color_map.get(cond_type, "#808080")
                fig.add_shape(
                    type="line",
                    x0=timestamp,
                    x1=timestamp,
                    y0=y_min - 0.05 * y_range,
                    y1=y_max + 0.05 * y_range,
                    line=dict(color=color, width=1, dash="dot"),
                    opacity=0.5,
                )

    # Exclusion zones (red semi-transparent rectangles) - conditional on show_exclusions
    exclusion_zones = stored_data.get("exclusion_zones", [])
    if show_exclusions and exclusion_zones:
        for zone in exclusion_zones:
            zone_start = zone.get("start")
            zone_end = zone.get("end")
            if zone_start and zone_end:
                # Convert ISO strings back to datetime if needed
                if isinstance(zone_start, str):
                    zone_start = get_pandas().to_datetime(zone_start)
                if isinstance(zone_end, str):
                    zone_end = get_pandas().to_datetime(zone_end)

                # Draw exclusion zone as red rectangle
                fig.add_shape(
                    type="rect",
                    x0=zone_start,
                    x1=zone_end,
                    y0=y_min - 0.05 * y_range,
                    y1=y_max + 0.05 * y_range,
                    fillcolor="rgba(255, 0, 0, 0.2)",
                    line=dict(color="rgba(255, 0, 0, 0.8)", width=2),
                    layer="below",
                )
                # Add vertical label at start of exclusion zone (like event labels)
                reason = zone.get("reason", "")[:15]  # Truncate long reasons
                exclude_dur = zone.get("exclude_from_duration", True)
                label_text = reason if reason else "Excluded"
                if exclude_dur:
                    label_text += " [excl]"
                fig.add_annotation(
                    x=zone_start,
                    y=y_max + 0.08 * y_range,  # Position at start
                    text=label_text,
                    showarrow=False,
                    textangle=-90,  # Vertical like events
                    font=dict(color="darkred", size=10),
                )

    # Show pending exclusion click points on the plot (only in Add Exclusions mode)
    # Get current interaction mode to check if we should show exclusion markers
    plot_mode_key = f"plot_mode_{participant_id}"
    current_interaction_mode = st.session_state.get(plot_mode_key, "Add Events")

    exclusion_click_key = f"exclusion_clicks_{participant_id}"
    pending_clicks = st.session_state.get(exclusion_click_key, [])
    # Only show markers if in Add Exclusions mode to avoid visual clutter in other modes
    if pending_clicks and current_interaction_mode == "Add Exclusions":
        # Draw markers for pending exclusion points
        click_times = []
        click_y_values = []
        for click_ts in pending_clicks:
            click_times.append(click_ts)
            # Find closest RR value for y-position
            click_y_values.append(y_max + 0.02 * y_range)

        fig.add_trace(
            ScatterType(
                x=click_times,
                y=click_y_values,
                mode="markers",
                name="Exclusion Points",
                marker=dict(size=15, color="red", symbol="diamond"),
                hovertemplate="Exclusion point: %{x}<extra></extra>",
            )
        )

        # Draw vertical lines and labels
        if len(pending_clicks) == 1:
            # One point - show START label
            fig.add_shape(
                type="line",
                x0=pending_clicks[0],
                x1=pending_clicks[0],
                y0=y_min - 0.05 * y_range,
                y1=y_max + 0.05 * y_range,
                line=dict(color="red", width=2, dash="dash"),
                opacity=0.7,
            )
            fig.add_annotation(
                x=pending_clicks[0],
                y=y_max + 0.12 * y_range,
                text="START",
                showarrow=False,
                font=dict(color="red", size=10, weight="bold"),
                bgcolor="rgba(255,255,255,0.9)",
            )
        elif len(pending_clicks) >= 2:
            # Two points - show START and END labels with shaded region
            sorted_clicks = sorted(pending_clicks[:2])
            for ts, label in zip(sorted_clicks, ["START", "END"]):
                fig.add_shape(
                    type="line",
                    x0=ts,
                    x1=ts,
                    y0=y_min - 0.05 * y_range,
                    y1=y_max + 0.05 * y_range,
                    line=dict(color="red", width=2, dash="dash"),
                    opacity=0.7,
                )
                fig.add_annotation(
                    x=ts,
                    y=y_max + 0.12 * y_range,
                    text=label,
                    showarrow=False,
                    font=dict(color="red", size=10, weight="bold"),
                    bgcolor="rgba(255,255,255,0.9)",
                )
            # Draw shaded region
            fig.add_shape(
                type="rect",
                x0=sorted_clicks[0],
                x1=sorted_clicks[1],
                y0=y_min - 0.05 * y_range,
                y1=y_max + 0.05 * y_range,
                fillcolor="red",
                opacity=0.1,
                line=dict(width=0),
            )

    # Check current interaction mode (needed for conditional display below)
    plot_mode_key = f"plot_mode_{participant_id}"
    current_interaction_mode = st.session_state.get(plot_mode_key, "Add Events")

    # Check if in click-two-points exclusion mode (must also be in Add Exclusions mode)
    exclusion_method_key = f"exclusion_method_{participant_id}"
    is_exclusion_click_mode_check = (
        current_interaction_mode == "Add Exclusions"
        and exclusion_method_key in st.session_state
        and st.session_state[exclusion_method_key] == "Click two points on plot"
    )

    # Display interactive plot with click detection

    col_mode_info, col_refresh = st.columns([5, 1])
    with col_mode_info:
        if is_exclusion_click_mode_check:
            st.info(
                "**Click two points** on the plot to define an exclusion zone (start → end)"
            )
        elif current_interaction_mode == "Signal Inspection":
            st.info(
                "Click on a beat to mark/unmark it as a manual artifact (purple diamonds)"
            )
        elif current_interaction_mode == "Add Events":
            st.info("Click on the plot to add a new event at that timestamp")
    with col_refresh:
        if st.button(
            "Refresh",
            key=f"refresh_plot_{participant_id}",
            help="Refresh plot to show new markers (resets zoom)",
        ):
            st.rerun()

    # Store current zoom range in session state for potential restoration
    zoom_key = f"plot_zoom_{participant_id}"

    # The plot reports the last click again in every rerun, and two clicks on one
    # beat look the same. An empty trace in front, after every other mark, changes
    # the curve number, so that a new click can be told from an old one.
    mark_clicks_key = f"mark_clicks_{participant_id}"
    if st.session_state.get(mark_clicks_key, 0) % 2:
        # With a time, as the first trace decides that x is a time axis
        fig.add_scatter(
            x=plot_data["timestamps"][:1],
            y=[None],
            showlegend=False,
            hoverinfo="skip",
        )
        fig.data = (fig.data[-1], *fig.data[:-1])

    # Use a stable key to help preserve component state
    selected_points = plotly_events(
        fig,
        click_event=True,
        hover_event=False,
        select_event=False,
        override_height=600,
        key=f"plotly_events_{participant_id}",
    )

    # Handle click - check if we're in exclusion click mode
    exclusion_click_key = f"exclusion_clicks_{participant_id}"
    # Must verify BOTH that exclusion method is set AND we're in Add Exclusions mode
    is_exclusion_click_mode = (
        current_interaction_mode == "Add Exclusions"
        and exclusion_method_key in st.session_state
        and st.session_state[exclusion_method_key] == "Click two points on plot"
    )

    # Clear pending exclusion clicks if we switched away from Add Exclusions mode
    # (This prevents old clicks from blocking other modes)
    if (
        current_interaction_mode != "Add Exclusions"
        and exclusion_click_key in st.session_state
    ):
        if st.session_state[
            exclusion_click_key
        ]:  # Only clear if there are pending clicks
            st.session_state[exclusion_click_key] = []

    # Handle click immediately
    # Track the last processed click to avoid reprocessing on rerun
    last_click_key = f"last_click_{participant_id}"

    seen_click_key = f"seen_click_{participant_id}"
    is_repeated_click = st.session_state.get(seen_click_key) == selected_points
    if selected_points:  # empty for a moment when the plot is built again
        st.session_state[seen_click_key] = selected_points

    if selected_points and len(selected_points) > 0:
        clicked_point = selected_points[0]
        if "x" in clicked_point:
            clicked_ts = get_pandas().to_datetime(clicked_point["x"])
            clicked_time_str = clicked_ts.strftime(
                "%H:%M:%S.%f"
            )  # Include microseconds for uniqueness

            # Check if this is a new click (not a re-processed one)
            last_click = st.session_state.get(last_click_key)
            is_new_click = last_click != clicked_time_str

            # Check if we're in exclusion click mode
            if is_exclusion_click_mode:
                # Initialize clicks list if needed
                if exclusion_click_key not in st.session_state:
                    st.session_state[exclusion_click_key] = []

                current_clicks = st.session_state[exclusion_click_key]

                # Only add if this is a genuinely new click AND we have less than 2 points
                if is_new_click and len(current_clicks) < 2:
                    # Store this as the last processed click
                    st.session_state[last_click_key] = clicked_time_str

                    # Add this click to the list
                    st.session_state[exclusion_click_key].append(clicked_ts)
                    display_time = clicked_ts.strftime("%H:%M:%S")
                    st.toast(
                        f"Exclusion point {len(st.session_state[exclusion_click_key])}: {display_time}"
                    )

                    # Full rerun for second point so the confirmation form
                    # and exclusion zones list (outside fragment) update immediately
                    if len(st.session_state[exclusion_click_key]) >= 2:
                        st.rerun()

                # Always return early in exclusion mode (don't show event form)
                return

            # Check current interaction mode - only show event form in "Add Events" mode
            plot_mode_key = f"plot_mode_{participant_id}"
            current_mode = st.session_state.get(plot_mode_key, "Add Events")

            # Handle Signal Inspection mode - manual artifact marking
            if current_mode == "Signal Inspection":
                if is_repeated_click:
                    return  # a rerun, or the mark would be toggled again

                # Find nearest beat index to clicked timestamp
                timestamps = plot_data["timestamps"]
                rr_values = plot_data["rr_values"]

                # Convert clicked timestamp to comparable format
                import numpy as np

                ts_array = get_pandas().to_datetime(timestamps)

                # Ensure both timestamps have matching timezone awareness
                if ts_array.tz is not None and clicked_ts.tzinfo is None:
                    clicked_ts = clicked_ts.tz_localize(ts_array.tz)
                elif ts_array.tz is None and clicked_ts.tzinfo is not None:
                    clicked_ts = clicked_ts.tz_localize(None)

                time_diffs = np.abs((ts_array - clicked_ts).total_seconds())
                nearest_idx = int(np.argmin(time_diffs))

                # Only mark if click is within 2 seconds of a beat
                if time_diffs[nearest_idx] > 2.0:
                    st.info(
                        f"Click closer to a beat to mark it. Nearest beat is {time_diffs[nearest_idx]:.1f}s away."
                    )
                    return

                st.session_state[mark_clicks_key] = (
                    st.session_state.get(mark_clicks_key, 0) + 1
                )
                # Store this click as processed BEFORE modifying state
                st.session_state[last_click_key] = clicked_time_str

                # Get artifact-related session state keys
                manual_artifact_key = f"manual_artifacts_{participant_id}"
                artifact_exclusions_key = f"artifact_exclusions_{participant_id}"

                if manual_artifact_key not in st.session_state:
                    st.session_state[manual_artifact_key] = []
                if artifact_exclusions_key not in st.session_state:
                    st.session_state[artifact_exclusions_key] = set()

                manual_artifacts = st.session_state[manual_artifact_key]
                artifact_exclusions = st.session_state[artifact_exclusions_key]

                original_idx = nearest_idx
                clicked_rr = rr_values[nearest_idx]
                clicked_ts_str = (
                    get_pandas()
                    .to_datetime(timestamps[nearest_idx])
                    .strftime("%H:%M:%S.%f")
                )

                # Check if this beat is a detected artifact (from threshold detection)
                # Artifacts are stored in session state, not plot_data
                artifact_data = st.session_state.get(f"artifacts_{participant_id}", {})
                detected_artifact_indices = artifact_data.get("artifact_indices", [])
                is_detected_artifact = original_idx in detected_artifact_indices

                # Check if this beat is a manual artifact
                existing_manual_entry = None
                for entry in manual_artifacts:
                    if entry.get("original_idx") == original_idx:
                        existing_manual_entry = entry
                        break

                # Check if this detected artifact is currently excluded
                is_excluded = original_idx in artifact_exclusions

                # Toggle logic:
                # 1. If it's a detected artifact that's NOT excluded -> exclude it (unmark)
                # 2. If it's a detected artifact that IS excluded -> re-include it (re-mark)
                # 3. If it's a manual artifact -> remove it
                # 4. If it's a normal beat -> add as manual artifact

                if is_detected_artifact:
                    if is_excluded:
                        # Re-include detected artifact (was excluded, now re-mark it)
                        artifact_exclusions.discard(original_idx)
                        st.toast(
                            f"Re-enabled detected artifact at {clicked_ts_str} (RR={clicked_rr}ms)"
                        )
                    else:
                        # Exclude detected artifact (unmark it)
                        artifact_exclusions.add(original_idx)
                        st.toast(
                            f"Excluded detected artifact at {clicked_ts_str} (RR={clicked_rr}ms)"
                        )
                    st.session_state[artifact_exclusions_key] = artifact_exclusions
                elif existing_manual_entry:
                    # Remove from manual artifacts (toggle off)
                    manual_artifacts.remove(existing_manual_entry)
                    st.toast(
                        f"Removed manual artifact at {clicked_ts_str} (RR={clicked_rr}ms)"
                    )
                    st.session_state[manual_artifact_key] = manual_artifacts
                else:
                    # Add to manual artifacts (toggle on)
                    manual_artifacts.append(
                        {
                            "original_idx": original_idx,
                            "plot_idx": nearest_idx,
                            "timestamp": clicked_ts_str,
                            "rr_value": clicked_rr,
                            "source": "manual",
                        }
                    )
                    st.toast(
                        f"Marked as artifact at {clicked_ts_str} (RR={clicked_rr}ms)"
                    )
                    st.session_state[manual_artifact_key] = manual_artifacts

                # Flag to skip heavy detection on rerun (we're just updating markers)
                st.session_state[f"artifact_marker_only_{participant_id}"] = True
                st.rerun()  # Full rerun to update Signal Inspection section

            # Only show event add form if in "Add Events" mode
            if current_mode != "Add Events":
                return

            # Show quick add form right here in the fragment
            display_time = clicked_ts.strftime("%H:%M:%S")
            st.success(f"**Clicked at {display_time}** - Add event below:")

            col_evt, col_custom, col_add = st.columns([2, 2, 1])
            with col_evt:
                quick_events = [
                    "measurement_start",
                    "measurement_end",
                    "pause_start",
                    "pause_end",
                    "rest_pre_start",
                    "rest_pre_end",
                    "rest_post_start",
                    "rest_post_end",
                    "Custom...",
                ]
                selected_evt = st.selectbox(
                    "Event type",
                    options=quick_events,
                    key=f"quick_evt_{participant_id}_{clicked_time_str}",
                    label_visibility="collapsed",
                )

            with col_custom:
                if selected_evt == "Custom...":
                    custom_evt_label = st.text_input(
                        "Custom label",
                        key=f"custom_evt_{participant_id}_{clicked_time_str}",
                        placeholder="Enter event name...",
                        label_visibility="collapsed",
                    )
                else:
                    custom_evt_label = None

            with col_add:
                if st.button(
                    "+ Add",
                    key=f"add_click_{participant_id}_{clicked_time_str}",
                    type="primary",
                ):
                    from rrational.prep.summaries import EventStatus

                    # Determine label
                    event_label = (
                        custom_evt_label
                        if selected_evt == "Custom..."
                        else selected_evt
                    )
                    if not event_label:
                        st.error("Enter a custom event name")
                    else:
                        # Use clicked timestamp with proper timezone
                        if clicked_ts.tzinfo is None:
                            clicked_ts = clicked_ts.tz_localize("UTC")

                        new_event = EventStatus(
                            raw_label=event_label,
                            canonical=st.session_state.normalizer.normalize(
                                event_label
                            ),
                            count=1,
                            first_timestamp=clicked_ts,
                            last_timestamp=clicked_ts,
                        )

                        if participant_id not in st.session_state.participant_events:
                            st.session_state.participant_events[participant_id] = {
                                "events": [],
                                "manual": [],
                            }
                        st.session_state.participant_events[participant_id][
                            "manual"
                        ].append(new_event)
                        st.toast(
                            f"Added '{event_label}' at {clicked_time_str} - click 'Refresh Plot' or interact with plot to see marker"
                        )


def _load_project(project_path: Path | str | None) -> None:
    """Load project configuration into session state.

    Args:
        project_path: Path to project directory, or None for temporary workspace
    """
    from rrational.gui.persistence import save_last_project

    if project_path is None or project_path == "":
        # Temporary workspace mode - use global config
        st.session_state.current_project = None
        st.session_state.project_manager = None
        save_last_project(None)  # Clear last project
        return

    from rrational.gui.project import ProjectManager, add_recent_project

    project_path = Path(project_path)
    pm = ProjectManager.open_project(project_path)
    st.session_state.current_project = project_path
    st.session_state.project_manager = pm

    # Update recent projects and save as last project for auto-load
    add_recent_project(
        project_path, pm.metadata.name if pm.metadata else project_path.name
    )
    save_last_project(project_path)

    # Clear and reload config from project
    for key in [
        "groups",
        "all_events",
        "sections",
        "event_sequences",
        "participant_groups",
        "participant_randomizations",
        "participant_sequences",
        "participant_labels",
        "event_order",
        "manual_events",
        # Legacy keys
        "playlist_groups",
        "participant_playlists",
        "music_labels",
    ]:
        if key in st.session_state:
            del st.session_state[key]

    # Set data_dir to project's data/raw folder
    st.session_state.data_dir = str(pm.get_data_dir())

    # Clear loaded data - delete key entirely so auto-load can trigger
    if "summaries" in st.session_state:
        del st.session_state["summaries"]


_INSPECTION_DEFAULT_ZOOM = {
    "y_min": 400,
    "y_max": 1200,
    "x_window_seconds": 60,
    "center_on_mean": True,
}


def _setup_inspection_shortcuts(participant_id: str) -> None:
    """Register keyboard shortcuts for the RR plot.

    - I, R: server-side via streamlit_shortcuts (need to update Streamlit
      state). Defined at module level (not inside @st.fragment) so on_click
      triggers a full app rerun and the 'Plot interaction' radio refreshes.
    - Left, Right arrows: also server-side. We tried a client-side
      Plotly.relayout approach for smoother panning, but the components.html
      iframe couldn't reliably register a keydown listener on the parent doc
      (events bypassed it under Streamlit's iframe layout). For smooth
      navigation, the user should use Plotly's native drag-to-pan (already
      enabled — just click and drag) and scroll-to-zoom. Arrows remain as a
      slow-but-precise keyboard fallback.
    """
    from streamlit_shortcuts import shortcut_button, clear_shortcuts

    clear_shortcuts()

    st.session_state["_inspection_participant_id"] = participant_id
    inspection_action_key = f"inspection_action_{participant_id}"
    reset_zoom_key = f"reset_zoom_{participant_id}"
    pan_left_key = f"pan_left_{participant_id}"
    pan_right_key = f"pan_right_{participant_id}"

    def _handle_inspection_shortcut():
        pid = st.session_state.get("_inspection_participant_id", "")
        if not pid:
            return
        plot_mode_key = f"plot_mode_{pid}"
        zoom_key = f"inspection_zoom_{pid}"
        pan_key = f"inspection_pan_offset_{pid}"

        current = st.session_state.get(plot_mode_key, "Add Events")
        if current != "Signal Inspection":
            st.session_state[plot_mode_key] = "Signal Inspection"
            st.session_state[zoom_key] = dict(_INSPECTION_DEFAULT_ZOOM)
            st.session_state[pan_key] = 0
        elif zoom_key in st.session_state:
            del st.session_state[zoom_key]
        else:
            st.session_state[zoom_key] = dict(_INSPECTION_DEFAULT_ZOOM)

    def _handle_reset_zoom():
        pid = st.session_state.get("_inspection_participant_id", "")
        if not pid:
            return
        zoom_key = f"inspection_zoom_{pid}"
        pan_key = f"inspection_pan_offset_{pid}"
        if zoom_key in st.session_state:
            del st.session_state[zoom_key]
        st.session_state[pan_key] = 0

    def _handle_pan_left():
        pid = st.session_state.get("_inspection_participant_id", "")
        if not pid:
            return
        pan_key = f"inspection_pan_offset_{pid}"
        st.session_state[pan_key] = st.session_state.get(pan_key, 0) - 15

    def _handle_pan_right():
        pid = st.session_state.get("_inspection_participant_id", "")
        if not pid:
            return
        pan_key = f"inspection_pan_offset_{pid}"
        st.session_state[pan_key] = st.session_state.get(pan_key, 0) + 15

    shortcut_button(
        "I", "i", key=inspection_action_key, on_click=_handle_inspection_shortcut
    )
    shortcut_button("R", "r", key=reset_zoom_key, on_click=_handle_reset_zoom)
    shortcut_button("Left", "arrowleft", key=pan_left_key, on_click=_handle_pan_left)
    shortcut_button(
        "Right", "arrowright", key=pan_right_key, on_click=_handle_pan_right
    )

    # Client-side smooth pan via Plotly.relayout + hide the helper buttons.
    # The functions are stored ON the parent window (not the iframe's closure)
    # so they survive after Streamlit destroys/recreates the components.html
    # iframe between reruns.
    st.components.v1.html(
        """
    <script>
    (function() {
        var doc = null;
        try { doc = window.parent.document; } catch(e) {}
        if (!doc) try { doc = window.top.document; } catch(e) {}
        if (!doc) return;
        var win = doc.defaultView || window.parent;

        // Define / re-define on parent window every iframe run so logic stays
        // fresh after Streamlit reloads the components iframe.
        win.__rrFindPlot = function() {
            var candidates = [];
            doc.querySelectorAll('.js-plotly-plot').forEach(function(p) { candidates.push(p); });
            doc.querySelectorAll('iframe').forEach(function(ifr) {
                try {
                    var d = ifr.contentDocument;
                    if (!d) return;
                    d.querySelectorAll('.js-plotly-plot').forEach(function(p) { candidates.push(p); });
                } catch (e) {}
            });
            for (var i = 0; i < candidates.length; i++) {
                var p = candidates[i];
                if (p._fullLayout && p._fullLayout.xaxis &&
                    p._fullLayout.xaxis.type === 'date' &&
                    p._fullLayout.xaxis.range) return p;
            }
            return null;
        };

        win.__rrPan = function(direction) {
            if (!win.Plotly) return false;
            var plot = win.__rrFindPlot();
            if (!plot) return false;
            var r = plot._fullLayout.xaxis.range;
            var lo = (typeof r[0] === 'number') ? r[0] : new Date(r[0]).getTime();
            var hi = (typeof r[1] === 'number') ? r[1] : new Date(r[1]).getTime();
            if (!isFinite(lo) || !isFinite(hi) || hi <= lo) return false;
            var shift = (hi - lo) * 0.25 * direction;
            var toRange = function(v) {
                return (typeof r[0] === 'number') ? v : new Date(v).toISOString();
            };
            try {
                win.Plotly.relayout(plot, {
                    'xaxis.range[0]': toRange(lo + shift),
                    'xaxis.range[1]': toRange(hi + shift),
                });
            } catch (e) { /* Plotly version mismatch — relayout still visually applies */ }
            return true;
        };

        win.__rrHideShortcutBtns = function() {
            doc.querySelectorAll('button').forEach(function(btn) {
                var text = btn.textContent.trim();
                if (text === 'I i' || text === 'R r' || text === 'Left arrowleft' || text === 'Right arrowright') {
                    var el = btn;
                    while (el && el.parentElement) {
                        el = el.parentElement;
                        if (el.getAttribute && el.getAttribute('data-testid') === 'stButton') {
                            el.style.cssText = 'position:fixed;top:-100px;left:-100px;width:1px;height:1px;overflow:hidden;opacity:0;pointer-events:none;';
                            btn.style.pointerEvents = 'auto';
                            break;
                        }
                    }
                }
            });
        };

        // Install keydown listener ONCE on the parent window + document, plus
        // on every accessible iframe's document. Streamlit renders the RR
        // plot in a streamlit-plotly-events iframe; keyboard events sometimes
        // fire there and don't bubble to the parent. The listener is a tiny
        // named function that delegates to win.__rrPan, which we redefine on
        // every iframe load.
        win.__rrPanDebug = win.__rrPanDebug || { fired: 0, panned: 0 };
        if (!win.__rrKeyListener) {
            win.__rrKeyListener = function(e) {
                if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
                win.__rrPanDebug.fired++;
                var dir = e.key === 'ArrowRight' ? +1 : -1;
                if (typeof win.__rrPan === 'function' && win.__rrPan(dir)) {
                    win.__rrPanDebug.panned++;
                    e.preventDefault();
                }
            };
        }

        // Attach to wherever keyboard events might fire. Idempotent re-attach
        // is fine because addEventListener with the same handler dedupes.
        function attachKeyListener(targetDoc) {
            if (!targetDoc) return;
            try {
                targetDoc.addEventListener('keydown', win.__rrKeyListener, true);
            } catch (e) {}
        }
        attachKeyListener(doc);
        attachKeyListener(win);
        doc.querySelectorAll('iframe').forEach(function(ifr) {
            try { attachKeyListener(ifr.contentDocument); } catch (e) {}
        });

        // The RR plot iframe loads lazily — re-attach when new iframes appear.
        if (!win.__rrIframeObserver) {
            win.__rrIframeObserver = new MutationObserver(function() {
                doc.querySelectorAll('iframe').forEach(function(ifr) {
                    try { attachKeyListener(ifr.contentDocument); } catch (e) {}
                });
            });
            win.__rrIframeObserver.observe(doc.body, {childList: true, subtree: true});
        }

        win.__rrHideShortcutBtns();
        setTimeout(win.__rrHideShortcutBtns, 100);
        setTimeout(win.__rrHideShortcutBtns, 300);
        setTimeout(win.__rrHideShortcutBtns, 1000);

        if (!win.__rrHideObserver) {
            win.__rrHideObserver = new MutationObserver(win.__rrHideShortcutBtns);
            win.__rrHideObserver.observe(doc.body, {childList: true, subtree: true});
        }
    })();
    </script>
    """,
        height=0,
        scrolling=False,
    )


def main():
    """Main Streamlit app."""
    import time as _time

    _script_start = _time.time()

    # Auto-load last project on startup (only on first run)
    if "startup_complete" not in st.session_state:
        st.session_state.startup_complete = True
        if not TEST_MODE:
            from rrational.gui.persistence import get_last_project

            last_project = get_last_project()
            if last_project:
                # Auto-load the last used project
                _load_project(Path(last_project))
                st.session_state.show_welcome = False
                st.rerun()

    # Project selection gate - show welcome screen if no project selected
    if st.session_state.get("show_welcome", True) and not st.session_state.get(
        "current_project"
    ):
        # Don't show welcome in TEST_MODE
        if not TEST_MODE:
            from rrational.gui.welcome import render_welcome_screen

            result = render_welcome_screen()
            if result is not None:
                if result == "":  # Temporary workspace
                    st.session_state.show_welcome = False
                else:
                    _load_project(Path(result))
                    st.session_state.show_welcome = False
                st.rerun()
            return  # Don't render main app until project selected
        else:
            # In test mode, skip welcome screen
            st.session_state.show_welcome = False

    if TEST_MODE:
        st.title("RRational [TEST MODE]")
        st.info("**Test mode active** - Using demo data from `data/demo/hrv_logger`")
    elif st.session_state.get("demo_mode"):
        st.title("RRational [DEMO]")
        st.info(
            "**Demo mode** - Exploring sample data (12 participants). Changes are not saved."
        )
    else:
        st.title("RRational")

    # Show current project name prominently below title
    _current_project = st.session_state.get("current_project")
    if _current_project:
        _pm = st.session_state.get("project_manager")
        _project_name = (
            _pm.metadata.name if _pm and _pm.metadata else Path(_current_project).name
        )
        st.markdown(f"#### Project: {_project_name}")
    elif st.session_state.get("demo_mode"):
        st.markdown("#### Demo Data")
    else:
        st.markdown("#### Temporary Workspace")

    # Sidebar navigation using buttons (fast - only renders active page)
    # Initialize active page
    if "active_page" not in st.session_state:
        st.session_state.active_page = "Data"

    # CSS for compact sidebar navigation
    st.markdown(
        """
    <style>
    /* Compact sidebar navigation */
    section[data-testid="stSidebar"] .stButton button {
        margin: 0;
        padding: 0.4rem 0.8rem;
    }
    section[data-testid="stSidebar"] > div {
        padding-top: 1rem;
    }
    </style>
    """,
        unsafe_allow_html=True,
    )

    with st.sidebar:
        # Navigation buttons - no emojis
        pages = ["Data", "Participants", "Setup", "Analysis"]

        for page_id in pages:
            # Highlight active page with primary button
            if st.session_state.active_page == page_id:
                st.button(
                    page_id, key=f"nav_{page_id}", width="stretch", type="primary"
                )
            else:
                if st.button(
                    page_id, key=f"nav_{page_id}", width="stretch", type="secondary"
                ):
                    st.session_state.active_page = page_id
                    st.session_state._scroll_to_top = (
                        True  # Scroll to top on tab switch
                    )
                    # Extra scroll trigger for Setup tab (content renders after main scroll)
                    if page_id == "Setup":
                        st.session_state._setup_scroll_to_top = True
                    st.rerun()

        st.markdown("---")

        # Project indicator
        if st.session_state.get("current_project"):
            pm = st.session_state.project_manager
            project_name = pm.metadata.name if pm and pm.metadata else "Project"
            st.caption(f"Project: **{project_name}**")
            if st.button("Switch Project", key="switch_project", width="stretch"):
                # Clear current project to show welcome screen
                st.session_state.current_project = None
                st.session_state.project_manager = None
                st.session_state.show_welcome = True
                st.rerun()
        else:
            st.caption("Temporary Workspace")
            if st.button("Open Project", key="open_project", width="stretch"):
                st.session_state.show_welcome = True
                st.rerun()

        st.markdown("---")

        # Show status in sidebar
        if st.session_state.summaries:
            st.caption(f"{len(st.session_state.summaries)} participants loaded")
        else:
            st.caption("No data loaded")

        # Show last save time if available
        if "last_save_time" in st.session_state:
            elapsed = time.time() - st.session_state.last_save_time
            if elapsed < 3:
                st.success("Saved")

        # Debug: Show script execution time
        if st.session_state.get("last_render_time"):
            st.caption(f"{st.session_state.last_render_time:.0f}ms render")

        # Settings section
        st.markdown("---")
        with st.expander("Settings", expanded=False):
            render_settings_panel()

        # Help links
        st.link_button(
            "Documentation",
            "https://rrational.readthedocs.io",
            use_container_width=True,
        )
        st.link_button(
            "Report a Bug",
            "https://github.com/saiko-psych/rrational/issues/new/choose",
            use_container_width=True,
        )

        # Version & debug info
        from rrational import get_build_info

        _build = get_build_info()
        _version_str = f"v{_build['version']}"
        if _build.get("git_commit"):
            _version_str += f" ({_build['git_commit']})"
        st.caption(_version_str)

        with st.expander("Debug Info", expanded=False):
            st.code(
                f"Version: {_build['version']}\n"
                f"Commit:  {_build.get('git_commit', 'N/A')}\n"
                f"Date:    {_build.get('git_date', 'N/A')}\n"
                f"Python:  {_build['python']}\n"
                f"OS:      {_build['platform']}",
                language=None,
            )

    # Get selected page for content rendering
    selected_page = st.session_state.active_page

    # Scroll to top when switching tabs (applies to all pages)
    if st.session_state.get("_scroll_to_top", False):
        st.session_state._scroll_to_top = False
        st.components.v1.html(
            """
            <script>
                // Delay scroll to ensure page content is rendered
                setTimeout(function() {
                    // Try multiple selectors for different Streamlit versions
                    var mainSection = window.parent.document.querySelector('[data-testid="stMainBlockContainer"]');
                    if (!mainSection) mainSection = window.parent.document.querySelector('section.main');
                    if (!mainSection) mainSection = window.parent.document.querySelector('.main');
                    if (mainSection) {
                        mainSection.scrollTop = 0;
                    }
                    // Also scroll the whole document
                    window.parent.document.documentElement.scrollTop = 0;
                    window.parent.document.body.scrollTop = 0;

                    // Find and scroll the main scrollable container
                    var appViewContainer = window.parent.document.querySelector('[data-testid="stAppViewContainer"]');
                    if (appViewContainer) {
                        appViewContainer.scrollTop = 0;
                    }
                    var stMain = window.parent.document.querySelector('.stMain');
                    if (stMain) {
                        stMain.scrollTop = 0;
                    }
                }, 100);  // 100ms delay for content to render
            </script>
            """,
            height=0,
        )

    # ================== PAGE: DATA ==================
    if selected_page == "Data":
        _get_render_data_tab()()

    # ================== TAB: PARTICIPANTS ==================
    elif selected_page == "Participants":
        st.header("Participant Details")

        if not st.session_state.summaries:
            st.info("Load data in the **Data** tab first to view participant details.")
        else:
            participant_list = get_participant_list()  # Cached for performance

            # Initialize selected participant index
            if "current_participant_idx" not in st.session_state:
                st.session_state.current_participant_idx = 0

            # Ensure index is valid
            if st.session_state.current_participant_idx >= len(participant_list):
                st.session_state.current_participant_idx = len(participant_list) - 1
            if st.session_state.current_participant_idx < 0:
                st.session_state.current_participant_idx = 0

            current_idx = st.session_state.current_participant_idx
            selected_participant = (
                participant_list[current_idx] if participant_list else None
            )

            # Navigation row
            col1, col2, col3 = st.columns([3, 1, 1])

            with col1:

                def on_select_change():
                    # Find index of selected participant
                    selected = st.session_state.participant_selector
                    if selected in participant_list:
                        st.session_state.current_participant_idx = (
                            participant_list.index(selected)
                        )
                        st.session_state.scroll_to_top_trigger = True

                st.selectbox(
                    "Select participant",
                    options=participant_list,
                    index=current_idx,
                    key="participant_selector",
                    label_visibility="collapsed",
                    on_change=on_select_change,
                )

            with col2:

                def go_previous():
                    if st.session_state.current_participant_idx > 0:
                        st.session_state.current_participant_idx -= 1
                        # Sync selectbox key with new index
                        new_participant = participant_list[
                            st.session_state.current_participant_idx
                        ]
                        st.session_state.participant_selector = new_participant
                        st.session_state.scroll_to_top_trigger = True

                st.button(
                    "Previous",
                    disabled=current_idx == 0,
                    key="prev_btn",
                    width="stretch",
                    on_click=go_previous,
                )

            with col3:

                def go_next():
                    if (
                        st.session_state.current_participant_idx
                        < len(participant_list) - 1
                    ):
                        st.session_state.current_participant_idx += 1
                        # Sync selectbox key with new index
                        new_participant = participant_list[
                            st.session_state.current_participant_idx
                        ]
                        st.session_state.participant_selector = new_participant
                        st.session_state.scroll_to_top_trigger = True

                st.button(
                    "Next",
                    disabled=current_idx >= len(participant_list) - 1,
                    key="next_btn",
                    width="stretch",
                    on_click=go_next,
                )

            # Scroll to top when navigating between participants
            if st.session_state.get("scroll_to_top_trigger", False):
                st.session_state.scroll_to_top_trigger = False
                st.components.v1.html(
                    """
                    <script>
                        var streamlitDoc = window.parent.document;
                        var appContainer = streamlitDoc.querySelector('[data-testid="stAppViewContainer"]');
                        if (appContainer) appContainer.scrollTop = 0;
                    </script>
                """,
                    height=0,
                )

            # Update selected_participant from current index
            selected_participant = (
                participant_list[st.session_state.current_participant_idx]
                if participant_list
                else None
            )

            # Participant info header
            if selected_participant:
                summary = get_summary_dict().get(selected_participant)

                # Get group with label
                assigned_group = st.session_state.participant_groups.get(
                    selected_participant, "Default"
                )
                group_label = st.session_state.groups.get(assigned_group, {}).get(
                    "label", assigned_group
                )
                group_display = (
                    f"{group_label}"
                    if group_label != assigned_group
                    else assigned_group
                )

                # Get randomization with label (check event_sequences first, then custom labels)
                assigned_randomization = st.session_state.get(
                    "participant_randomizations", {}
                ).get(selected_participant, "")
                if assigned_randomization:
                    # Try event_sequences first, then custom randomization_labels
                    if assigned_randomization in st.session_state.get(
                        "event_sequences", {}
                    ):
                        rand_label = st.session_state.event_sequences[
                            assigned_randomization
                        ].get("label", assigned_randomization)
                    else:
                        rand_label = st.session_state.get(
                            "randomization_labels", {}
                        ).get(assigned_randomization, assigned_randomization)
                    rand_display = (
                        f"{rand_label}"
                        if rand_label != assigned_randomization
                        else assigned_randomization
                    )
                else:
                    rand_display = "Not assigned"

                st.markdown(
                    f"**{selected_participant}** | Group: {group_display} | Randomization: {rand_display} | ({current_idx + 1} of {len(participant_list)})"
                )

                # Metrics row
                col1, col2, col3, col4 = st.columns(4)
                with col1:
                    st.metric("Total Beats", summary.total_beats)
                with col2:
                    st.metric("Retained", summary.retained_beats)
                with col3:
                    st.metric("Duplicates", summary.duplicate_rr_intervals)
                with col4:
                    st.metric("Duration", f"{summary.duration_s / 60:.1f} min")

                # ISSUE 1 FIX: Show warning and expandable duplicate details if duplicates detected
                if summary.duplicate_rr_intervals > 0:
                    st.error(
                        f"**{summary.duplicate_rr_intervals} duplicate RR intervals** were detected and removed! "
                        f"This participant may have corrupted data."
                    )

                    # ISSUE 1 FIX: Display duplicate details in expandable section
                    if summary.duplicate_details:
                        with st.expander(
                            f"Show Duplicate Details ({len(summary.duplicate_details)} duplicates)"
                        ):
                            # Show first 10 duplicates by default
                            num_to_show = min(10, len(summary.duplicate_details))

                            for i, dup in enumerate(
                                summary.duplicate_details[:num_to_show]
                            ):
                                st.text(
                                    f"Line {dup.original_line} (original) duplicated at Line {dup.duplicate_line}: "
                                    f"date={dup.date_str}, rr={dup.rr_str}, elapsed={dup.elapsed_str}"
                                )

                            # Show remaining duplicates if user wants to see more
                            if len(summary.duplicate_details) > 10:
                                if st.button(
                                    f"Show all {len(summary.duplicate_details)} duplicates",
                                    key=f"show_all_dups_{selected_participant}",
                                ):
                                    st.markdown("**All Duplicates:**")
                                    for dup in summary.duplicate_details:
                                        st.text(
                                            f"Line {dup.original_line} (original) duplicated at Line {dup.duplicate_line}: "
                                            f"date={dup.date_str}, rr={dup.rr_str}, elapsed={dup.elapsed_str}"
                                        )

                # Recording date/time
                if summary.recording_datetime:
                    st.info(
                        f" Recording Date: {summary.recording_datetime.strftime('%Y-%m-%d %H:%M:%S')}"
                    )

                # Show VNS multi-file info (displayed early, before loading full data)
                source_app_check = getattr(summary, "source_app", "HRV Logger")
                if source_app_check == "VNS Analyse":
                    vns_paths_check = getattr(summary, "vns_paths", None) or (
                        [getattr(summary, "vns_path", None)]
                        if getattr(summary, "vns_path", None)
                        else []
                    )
                    if len(vns_paths_check) > 1:
                        st.info(
                            f" Multiple VNS Files: {len(vns_paths_check)} recordings found"
                        )

                # Check for saved .rrational files and artifact corrections
                from rrational.gui.rrational_export import find_rrational_files
                from rrational.gui.persistence import load_artifact_corrections

                data_dir = st.session_state.get("data_dir", "")
                project_path = st.session_state.get("current_project")

                ready_files = find_rrational_files(
                    selected_participant, data_dir, project_path
                )
                saved_artifacts = load_artifact_corrections(
                    selected_participant, data_dir, project_path, section_key=None
                )

                # Show status badges
                status_parts = []
                if ready_files:
                    status_parts.append(f"**{len(ready_files)}** .rrational file(s)")
                if saved_artifacts:
                    # Handle v1.3+ format with sections
                    if "sections" in saved_artifacts:
                        sections = saved_artifacts.get("sections", {})
                        n_sections = len(sections)
                        total_algo = sum(
                            len(s.get("algorithm_artifact_indices", []))
                            for s in sections.values()
                        )
                        total_manual = sum(
                            len(s.get("manual_artifacts", []))
                            for s in sections.values()
                        )
                        total_excluded = sum(
                            len(s.get("excluded_artifact_indices", []))
                            for s in sections.values()
                        )

                        if total_algo or total_manual or total_excluded:
                            art_parts = []
                            if total_algo:
                                art_parts.append(f"**{total_algo}** algorithm")
                            if total_manual:
                                art_parts.append(f"**{total_manual}** manual")
                            if total_excluded:
                                art_parts.append(f"**{total_excluded}** excluded")
                            section_info = (
                                f" ({n_sections} section{'s' if n_sections > 1 else ''})"
                                if n_sections > 1
                                else ""
                            )
                            status_parts.append(
                                " + ".join(art_parts)
                                + f" artifacts saved{section_info}"
                            )
                    else:
                        # Legacy format (v1.2 and earlier)
                        n_algo = len(
                            saved_artifacts.get("algorithm_artifact_indices", [])
                        )
                        n_manual = len(saved_artifacts.get("manual_artifacts", []))
                        n_excluded = len(
                            saved_artifacts.get("excluded_artifact_indices", [])
                        )
                        if n_algo or n_manual or n_excluded:
                            art_parts = []
                            if n_algo:
                                art_parts.append(f"**{n_algo}** algorithm")
                            if n_manual:
                                art_parts.append(f"**{n_manual}** manual")
                            if n_excluded:
                                art_parts.append(f"**{n_excluded}** excluded")
                            status_parts.append(
                                " + ".join(art_parts) + " artifacts saved"
                            )

                if status_parts:
                    st.success(f"Saved data: {' | '.join(status_parts)}")

                # Auto-load saved artifact corrections BEFORE plot is built
                # This ensures saved artifacts appear on the plot immediately
                artifacts_loaded_key = f"artifacts_loaded_{selected_participant}"
                if artifacts_loaded_key not in st.session_state:
                    from datetime import datetime

                    st.session_state[artifacts_loaded_key] = True  # Mark as loaded
                    st.session_state[f"marks_loaded_at_{selected_participant}"] = (
                        datetime.now().isoformat()
                    )

                    from rrational.gui.persistence import (
                        load_artifact_corrections,
                        load_artifact_corrections_from_rrational,
                        get_merged_artifacts_for_display,
                    )
                    from rrational.gui.rrational_export import find_rrational_files

                    data_dir_load = str(st.session_state.get("data_dir", ""))
                    project_path_load = st.session_state.get("current_project")

                    # Try _artifacts.yml first - load all sections data
                    saved = load_artifact_corrections(
                        selected_participant,
                        data_dir=data_dir_load,
                        project_path=project_path_load,
                        section_key=None,  # Get all sections
                    )

                    if saved:
                        manual_artifact_key_load = (
                            f"manual_artifacts_{selected_participant}"
                        )
                        artifact_exclusions_key_load = (
                            f"artifact_exclusions_{selected_participant}"
                        )
                        artifacts_key_load = f"artifacts_{selected_participant}"

                        # Handle v1.3+ format with sections
                        if "sections" in saved:
                            # Get merged artifacts from all sections for display
                            merged = get_merged_artifacts_for_display(
                                selected_participant, data_dir_load, project_path_load
                            )
                            st.session_state[manual_artifact_key_load] = merged.get(
                                "manual_artifacts", []
                            )
                            st.session_state[artifact_exclusions_key_load] = set(
                                merged.get("excluded_artifact_indices", [])
                            )

                            # Rebuilt with the RR data once the recording is loaded
                            st.session_state[artifacts_key_load] = {
                                "artifact_indices": merged.get(
                                    "algorithm_artifact_indices", []
                                ),
                                "restored_from_save": True,
                                "saved_records": saved["sections"],
                            }

                            # Store info for persistent notification
                            total_algo = len(
                                merged.get("algorithm_artifact_indices", [])
                            )
                            total_manual = len(merged.get("manual_artifacts", []))
                            total_excluded = len(
                                merged.get("excluded_artifact_indices", [])
                            )
                            if total_algo or total_manual or total_excluded:
                                n_sections = len(saved.get("sections", {}))
                                st.session_state[
                                    f"artifacts_loaded_info_{selected_participant}"
                                ] = {
                                    "saved_at": saved.get("last_modified"),
                                    "n_algorithm": total_algo,
                                    "n_manual": total_manual,
                                    "n_excluded": total_excluded,
                                    "n_sections": n_sections,
                                }
                                section_label = (
                                    f" from {n_sections} section{'s' if n_sections > 1 else ''}"
                                    if n_sections > 1
                                    else ""
                                )
                                st.toast(f"Loaded artifact corrections{section_label}")
                        else:
                            # Legacy format (v1.2 and earlier)
                            st.session_state[manual_artifact_key_load] = saved.get(
                                "manual_artifacts", []
                            )
                            st.session_state[artifact_exclusions_key_load] = set(
                                saved.get("excluded_artifact_indices", [])
                            )

                            # Restore algorithm artifacts if present
                            if "algorithm_artifact_indices" in saved:
                                loaded_artifact_data = {
                                    "artifact_indices": saved.get(
                                        "algorithm_artifact_indices", []
                                    ),
                                    "method": saved.get("algorithm_method"),
                                    "threshold": saved.get("algorithm_threshold"),
                                    "restored_from_save": True,
                                    "section_key": saved.get("section_key", "_full"),
                                }
                                if not saved.get("corrected_rr"):
                                    loaded_artifact_data["saved_records"] = {
                                        "_full": {**saved, "scope": None}
                                    }
                                # Include scope and corrected_rr if present (v1.2+)
                                if "scope" in saved:
                                    loaded_artifact_data["scope"] = saved["scope"]
                                if "corrected_rr" in saved:
                                    loaded_artifact_data["corrected_rr"] = saved[
                                        "corrected_rr"
                                    ]
                                st.session_state[artifacts_key_load] = (
                                    loaded_artifact_data
                                )

                            # Store info for persistent notification
                            has_any = (
                                saved.get("manual_artifacts")
                                or saved.get("excluded_artifact_indices")
                                or saved.get("algorithm_artifact_indices")
                            )
                            if has_any:
                                st.session_state[
                                    f"artifacts_loaded_info_{selected_participant}"
                                ] = {
                                    "saved_at": saved.get("saved_at"),
                                    "algorithm_method": saved.get("algorithm_method"),
                                    "algorithm_threshold": saved.get(
                                        "algorithm_threshold"
                                    ),
                                    "n_algorithm": len(
                                        saved.get("algorithm_artifact_indices", [])
                                    ),
                                    "n_manual": len(saved.get("manual_artifacts", [])),
                                    "n_excluded": len(
                                        saved.get("excluded_artifact_indices", [])
                                    ),
                                }
                                st.toast(
                                    "Loaded artifact corrections from saved session"
                                )
                    else:
                        # Fallback: try .rrational file
                        ready_files = find_rrational_files(
                            selected_participant, data_dir_load, project_path_load
                        )
                        if ready_files:
                            from_rrational = load_artifact_corrections_from_rrational(
                                ready_files[0]
                            )
                            if from_rrational:
                                manual_artifact_key_load = (
                                    f"manual_artifacts_{selected_participant}"
                                )
                                artifact_exclusions_key_load = (
                                    f"artifact_exclusions_{selected_participant}"
                                )
                                st.session_state[manual_artifact_key_load] = (
                                    from_rrational.get("manual_artifacts", [])
                                )
                                st.session_state[artifact_exclusions_key_load] = set(
                                    from_rrational.get("excluded_artifact_indices", [])
                                )
                                source_name = Path(
                                    from_rrational.get("source_file", "")
                                ).name
                                st.toast(
                                    f"Restored artifact markings from {source_name}"
                                )
                                st.session_state[
                                    f"artifacts_from_rrational_{selected_participant}"
                                ] = source_name

                # RR Interval Plot with Event Markers
                st.markdown("---")
                st.subheader("RR Interval Visualization")

                try:
                    # Initialize interaction_mode with default (used for plot mode selection)
                    # This prevents UnboundLocalError if plot data loading fails or is skipped
                    interaction_mode = "Add Events"

                    # Load recording data based on source app (HRV Logger or VNS)
                    source_app = getattr(summary, "source_app", "HRV Logger")

                    if source_app == "VNS Analyse":
                        # Load VNS recording
                        vns_paths = getattr(summary, "vns_paths", None)
                        if vns_paths:
                            # Use stored paths (supports multiple files)
                            recording_data = cached_load_vns_recording(
                                tuple(str(p) for p in vns_paths),
                                selected_participant,
                                use_corrected=st.session_state.get(
                                    "vns_use_corrected", False
                                ),
                            )
                        elif getattr(summary, "vns_path", None):
                            # Fallback: single path (old cached summary)
                            recording_data = cached_load_vns_recording(
                                (str(summary.vns_path),),
                                selected_participant,
                                use_corrected=st.session_state.get(
                                    "vns_use_corrected", False
                                ),
                            )
                        else:
                            # Re-discover VNS recordings
                            from rrational.io.vns_analyse import discover_vns_recordings

                            vns_bundles = discover_vns_recordings(
                                Path(st.session_state.data_dir),
                                pattern=st.session_state.id_pattern,
                            )
                            vns_bundle = next(
                                (
                                    b
                                    for b in vns_bundles
                                    if b.participant_id == selected_participant
                                ),
                                None,
                            )
                            if vns_bundle:
                                recording_data = cached_load_vns_recording(
                                    tuple(str(p) for p in vns_bundle.file_paths),
                                    selected_participant,
                                    use_corrected=st.session_state.get(
                                        "vns_use_corrected", False
                                    ),
                                )
                            else:
                                st.error(
                                    f"No VNS recording found for {selected_participant}"
                                )
                                recording_data = {
                                    "rr_intervals": [],
                                    "events": [],
                                    "raw_events": [],
                                }
                    elif source_app not in (
                        "HRV Logger",
                        "VNS Analyse",
                        "Unknown",
                    ) and getattr(summary, "rr_paths", None):
                        # Load generic RR format (Polar, Empatica, Elite HRV, Kubios, etc.)
                        from rrational.io.generic_rr import load_generic_rr

                        rr_path = summary.rr_paths[0]
                        rec = load_generic_rr(
                            rr_path, participant_id=selected_participant
                        )
                        recording_data = {
                            "rr_intervals": [
                                (rr.timestamp, rr.rr_ms, rr.elapsed_ms or 0)
                                for rr in rec.rr_intervals
                            ],
                            "events": [],
                            "raw_events": [],
                        }
                    elif getattr(summary, "rr_paths", None):
                        # Load HRV Logger recording using stored paths
                        events_paths = getattr(summary, "events_paths", []) or []
                        recording_data = cached_load_recording(
                            tuple(str(p) for p in summary.rr_paths),
                            tuple(str(p) for p in events_paths),
                            selected_participant,
                        )
                    else:
                        # Fallback: re-discover recordings (for old cached summaries)
                        bundles = cached_discover_recordings(
                            st.session_state.data_dir, st.session_state.id_pattern
                        )
                        bundle = next(
                            b
                            for b in bundles
                            if b.participant_id == selected_participant
                        )
                        recording_data = cached_load_recording(
                            tuple(str(p) for p in bundle.rr_paths),
                            tuple(str(p) for p in bundle.events_paths),
                            selected_participant,
                        )

                    # Display VNS multi-file info (gaps/overlaps) after loading
                    if source_app == "VNS Analyse" and recording_data:
                        file_segments = recording_data.get("file_segments")
                        gaps = recording_data.get("gaps")
                        overlaps = recording_data.get("overlaps")

                        # Store VNS multi-file info for gap detection in plot
                        vns_has_multiple_files = (
                            file_segments and len(file_segments) > 1
                        )
                        st.session_state[
                            f"vns_multiple_files_{selected_participant}"
                        ] = vns_has_multiple_files
                        # Keep file gaps for the v2 export (not persisted elsewhere)
                        st.session_state[
                            f"vns_recording_gaps_{selected_participant}"
                        ] = gaps or []

                        if file_segments and len(file_segments) > 1:
                            with st.expander(
                                f"Recording Segments ({len(file_segments)} files)",
                                expanded=False,
                            ):
                                for i, seg in enumerate(file_segments, 1):
                                    duration_min = seg["duration_ms"] / 60000
                                    start_str = (
                                        seg["start_time"].strftime("%Y-%m-%d %H:%M:%S")
                                        if seg["start_time"]
                                        else "Unknown"
                                    )
                                    end_str = (
                                        seg["end_time"].strftime("%H:%M:%S")
                                        if seg["end_time"]
                                        else "Unknown"
                                    )
                                    st.markdown(
                                        f"**File {i}:** {seg['file_name']}  \n"
                                        f"Start: {start_str} | End: {end_str} | "
                                        f"Duration: {duration_min:.1f} min | Beats: {seg['beat_count']}"
                                    )

                        if gaps:
                            for gap in gaps:
                                gap_min = gap["gap_duration_s"] / 60
                                st.warning(
                                    f"**Gap detected:** {gap_min:.1f} min gap between recordings  \n"
                                    f"From {gap['gap_start'].strftime('%H:%M:%S')} to {gap['gap_end'].strftime('%H:%M:%S')}"
                                )

                        if overlaps:
                            for ov in overlaps:
                                ov_sec = ov["overlap_duration_s"]
                                st.error(
                                    f"**Overlap detected:** {ov_sec:.1f} sec overlap between files  \n"
                                    f"{ov['file1']} and {ov['file2']}  \n"
                                    f"Data integrity may be compromised - review recordings!"
                                )

                    # Initialize session state for event management (needed for plot)
                    if "participant_events" not in st.session_state:
                        st.session_state.participant_events = {}

                    # Store events in session state for this participant if not already there
                    if selected_participant not in st.session_state.participant_events:
                        # First check if we have saved events for this participant
                        from rrational.gui.persistence import load_participant_events
                        from rrational.prep.summaries import EventStatus
                        from datetime import datetime

                        saved_events = load_participant_events(
                            selected_participant, st.session_state.data_dir
                        )
                        if saved_events:
                            # Load from saved YAML - convert dicts back to EventStatus
                            def dict_to_event(d):
                                ts = d.get("first_timestamp")
                                if ts and isinstance(ts, str):
                                    ts = datetime.fromisoformat(ts)
                                last_ts = d.get("last_timestamp")
                                if last_ts and isinstance(last_ts, str):
                                    last_ts = datetime.fromisoformat(last_ts)
                                return EventStatus(
                                    raw_label=d.get("raw_label", ""),
                                    canonical=d.get("canonical"),
                                    first_timestamp=ts,
                                    last_timestamp=last_ts,
                                )

                            # Also load exclusion zones with datetime conversion
                            exclusion_zones = []
                            for zone in saved_events.get("exclusion_zones", []):
                                zone_copy = dict(zone)
                                # Convert ISO strings back to datetime
                                if zone_copy.get("start") and isinstance(
                                    zone_copy["start"], str
                                ):
                                    zone_copy["start"] = datetime.fromisoformat(
                                        zone_copy["start"]
                                    )
                                if zone_copy.get("end") and isinstance(
                                    zone_copy["end"], str
                                ):
                                    zone_copy["end"] = datetime.fromisoformat(
                                        zone_copy["end"]
                                    )
                                exclusion_zones.append(zone_copy)

                            st.session_state.participant_events[
                                selected_participant
                            ] = {
                                "events": [
                                    dict_to_event(e)
                                    for e in saved_events.get("events", [])
                                ],
                                "manual": [
                                    dict_to_event(e)
                                    for e in saved_events.get("manual", [])
                                ],
                                "music_events": [
                                    dict_to_event(e)
                                    for e in saved_events.get("music_events", [])
                                ],
                                "exclusion_zones": exclusion_zones,
                            }
                        else:
                            # Load from original recording - use raw events, not grouped EventStatus
                            # Fix: Events with same label but different timestamps should be kept separate
                            from rrational.prep.summaries import EventStatus

                            raw_events = recording_data.get("events", [])
                            # Deduplicate by (timestamp, label) - keep unique combinations
                            seen = set()
                            unique_events = []
                            for label, ts in raw_events:
                                key = (
                                    ts.isoformat() if ts else "",
                                    label.strip().lower(),
                                )
                                if key not in seen:
                                    seen.add(key)
                                    # Get canonical name from normalizer
                                    canonical = (
                                        st.session_state.normalizer.normalize(label)
                                        if hasattr(st.session_state, "normalizer")
                                        else None
                                    )
                                    unique_events.append(
                                        EventStatus(
                                            raw_label=label,
                                            canonical=canonical,
                                            count=1,
                                            first_timestamp=ts,
                                            last_timestamp=ts,
                                        )
                                    )
                            st.session_state.participant_events[
                                selected_participant
                            ] = {
                                "events": unique_events,
                                "manual": st.session_state.manual_events.get(
                                    selected_participant, []
                                ).copy(),
                                "music_events": [],
                                "exclusion_zones": [],
                            }

                        # Also load saved section validations (disambiguation choices)
                        from rrational.gui.shared import (
                            load_and_restore_section_validations,
                        )

                        load_and_restore_section_validations(selected_participant)

                    # Get cleaned RR intervals using CACHED function
                    config_dict = {
                        "rr_min_ms": st.session_state.cleaning_config.rr_min_ms,
                        "rr_max_ms": st.session_state.cleaning_config.rr_max_ms,
                        "sudden_change_pct": st.session_state.cleaning_config.sudden_change_pct,
                    }
                    is_vns = source_app == "VNS Analyse"
                    rr_with_timestamps, stats, _ = cached_clean_rr_intervals(
                        tuple(recording_data["rr_intervals"]),
                        config_dict,
                        is_vns_data=is_vns,
                    )

                    # Check plotly availability (triggers lazy import)
                    go, _ = get_plotly()
                    if go is None:
                        st.warning(
                            "Plotly is not installed. Please install it with: `pip install plotly streamlit-plotly-events`"
                        )
                    elif not rr_with_timestamps:
                        st.warning(
                            "No RR interval data available for visualization. The data may be empty or all intervals were filtered out."
                        )
                    else:
                        # Unpack cached data - VNS has 3 elements (with flag), HRV Logger has 2
                        if is_vns:
                            timestamps, rr_values, flags = zip(*rr_with_timestamps)
                        else:
                            # Issue #11 fix: Use RAW data for visualization (not cleaned)
                            # Cleaning cascade can remove large portions of data after artifacts,
                            # but users need to see ALL data to understand measurement restarts
                            raw_rr_data = recording_data["rr_intervals"]
                            timestamps = tuple(
                                ts for ts, rr, _ in raw_rr_data if ts is not None
                            )
                            rr_values = tuple(
                                rr for ts, rr, _ in raw_rr_data if ts is not None
                            )
                            flags = None

                        # Get plot resolution from session state. Default: show ALL
                        # points (no downsampling). Users with extremely long recordings
                        # can lower the slider if they hit performance issues.
                        resolution_key = f"plot_resolution_{selected_participant}"
                        n_full = len(timestamps)
                        saved_resolution = st.session_state.get("app_settings", {}).get(
                            "plot_resolution", n_full
                        )
                        plot_resolution = st.session_state.get(
                            resolution_key, saved_resolution
                        )

                        # Get CACHED plot data and store in session state for fragment
                        plot_data = cached_get_plot_data(
                            tuple(timestamps),
                            tuple(rr_values),
                            selected_participant,
                            downsample_threshold=plot_resolution,
                            flags_tuple=tuple(flags) if flags else None,
                        )
                        # Add source_app for gap detection logic
                        plot_data = dict(plot_data)  # Make mutable copy
                        plot_data["source_app"] = source_app
                        st.session_state[f"plot_data_{selected_participant}"] = (
                            plot_data
                        )

                        # Store FULL (non-downsampled) data for section validation
                        st.session_state[f"full_rr_data_{selected_participant}"] = {
                            "timestamps": list(timestamps),
                            "rr_values": list(rr_values),
                        }

                        # Complete a detection loaded from file (indices only)
                        loaded_detection = st.session_state.get(
                            f"artifacts_{selected_participant}", {}
                        )
                        if loaded_detection.get("saved_records"):
                            from rrational.gui.persistence import (
                                load_nn_intervals,
                                load_section_validations,
                            )

                            nn_location = {
                                "data_dir": st.session_state.get("data_dir"),
                                "project_path": st.session_state.get("current_project"),
                            }
                            validated_beats = section_beat_ranges(
                                load_section_validations(
                                    selected_participant, *nn_location.values()
                                ),
                                timestamps,
                            )
                            saved_nn = load_nn_intervals(
                                selected_participant, **nn_location
                            )
                            records, unusable = records_matching_recording(
                                loaded_detection["saved_records"],
                                (saved_nn or {}).get("sections") or {},
                                validated_beats,
                                timestamps,
                            )
                            if unusable:
                                st.session_state[
                                    f"unusable_records_{selected_participant}"
                                ] = unusable
                                st.session_state[
                                    f"artifact_exclusions_{selected_participant}"
                                ] = {
                                    i
                                    for record in records.values()
                                    for i in record.get("excluded_artifact_indices")
                                    or []
                                }
                                st.session_state[
                                    f"artifacts_{selected_participant}"
                                ] = {}
                            # Marks set on a thinned plot have another plot_idx
                            for mark in st.session_state.get(
                                f"manual_artifacts_{selected_participant}", []
                            ):
                                i = mark.get("original_idx")
                                if (
                                    "plot_idx" in mark
                                    and isinstance(i, int)
                                    and 0 <= i < len(rr_values)
                                    and rr_values[i] == mark.get("rr_value")
                                ):
                                    mark["plot_idx"] = i

                            restored = restore_detection(
                                records, validated_beats, timestamps, rr_values
                            )
                            if restored:
                                st.session_state[
                                    f"artifacts_{selected_participant}"
                                ] = restored

                            # Marks set in the inspector up to v0.9.3 have no
                            # plot_idx. Use those whose value fits the beat.
                            misplaced = 0
                            for mark in st.session_state.get(
                                f"manual_artifacts_{selected_participant}", []
                            ):
                                if "plot_idx" in mark:
                                    continue
                                i, rr = mark.get("original_idx"), mark.get("rr_value")
                                if (
                                    isinstance(i, int)
                                    and 0 <= i < len(rr_values)
                                    and rr is not None
                                    and abs(rr_values[i] - rr) < 1
                                ):
                                    mark["plot_idx"] = i
                                else:
                                    misplaced += 1
                            if misplaced:
                                st.warning(
                                    f"{misplaced} mark(s) from the inspector do not "
                                    "fit this recording and are not applied. Please "
                                    "check the plot and mark these beats again."
                                )
                        if unusable := st.session_state.get(
                            f"unusable_records_{selected_participant}"
                        ):
                            st.warning(
                                "The saved artifact detection does not fit this "
                                f"recording ({', '.join(unusable)}) and is not used. "
                                "Up to v0.9.3, recordings from 10,000 beats were "
                                "checked on thinned data. Please run the detection "
                                "again."
                            )

                        # Register I / R / Left / Right keyboard shortcuts. Defined
                        # outside the @st.fragment so on_click triggers a full app
                        # rerun and the radio below picks up the new mode.
                        _setup_inspection_shortcuts(selected_participant)

                        # Mode selector for plot interaction (Events, Exclusions, or Signal Inspection)
                        st.markdown("---")
                        col_mode1, col_mode2, col_mode3 = st.columns([2, 1, 1])
                        with col_mode1:
                            interaction_mode = st.radio(
                                "Plot interaction",
                                ["Add Events", "Add Exclusions", "Signal Inspection"],
                                key=f"plot_mode_{selected_participant}",
                                horizontal=True,
                                label_visibility="collapsed",
                            )
                        with col_mode2:
                            # Signal Inspection mode info (controls moved to fragment for speed)
                            if interaction_mode == "Signal Inspection":
                                st.caption("Use I, ←, → keys")

                        with col_mode3:
                            # Plot resolution slider - allow up to all points
                            n_total = plot_data["n_original"]
                            # Only show slider if dataset is large enough to benefit from downsampling
                            if n_total > 1000:
                                max_points = n_total  # Allow showing all points
                                # Signal Inspection mode: force max resolution for beat-level inspection
                                if interaction_mode == "Signal Inspection":
                                    # Force session state to max resolution
                                    st.session_state[resolution_key] = n_total
                                    default_points = n_total
                                elif n_total <= saved_resolution:
                                    default_points = n_total
                                else:
                                    default_points = saved_resolution
                                st.slider(
                                    "Plot resolution",
                                    min_value=1000,
                                    max_value=max_points,
                                    value=min(default_points, max_points),
                                    step=1000,
                                    key=resolution_key,
                                    help=f"Number of points to display ({n_total:,} total). Higher = more detail but slower.",
                                )
                            else:
                                st.caption(f"Showing all {n_total:,} points")

                        # Render plot using fragment (click handling is inside the fragment)
                        render_rr_plot_fragment(selected_participant)

                except Exception as e:
                    st.warning(f"Could not generate RR plot: {e}")

                # ================== POWER SPECTRUM (available in all modes) ==================
                _psd_key = f"show_psd_{selected_participant}"
                with st.expander(
                    "Power Spectrum (PSD)",
                    expanded=st.session_state.get(_psd_key, False),
                ):
                    st.session_state[_psd_key] = True  # Track expanded state
                    _full_rr = st.session_state.get(
                        f"full_rr_data_{selected_participant}", {}
                    )
                    rr_for_psd = _full_rr.get("rr_values")
                    if rr_for_psd and len(rr_for_psd) >= 100:
                        from rrational.gui.plots.analysis_plots import (
                            create_frequency_domain_plot,
                        )

                        psd_fig, psd_stats = create_frequency_domain_plot(
                            rr_for_psd, selected_participant
                        )
                        if psd_fig is not None:
                            st.plotly_chart(
                                psd_fig,
                                use_container_width=True,
                                key=f"psd_chart_{selected_participant}",
                            )
                            if psd_stats:
                                cols = st.columns(len(psd_stats))
                                for col, (label, value) in zip(cols, psd_stats.items()):
                                    with col:
                                        if isinstance(value, tuple):
                                            st.metric(label, value[0], delta=value[1])
                                        else:
                                            st.metric(label, value)
                        else:
                            st.info(
                                "Could not compute PSD. Ensure NeuroKit2 and SciPy are installed."
                            )
                    elif rr_for_psd:
                        st.info(
                            f"Need at least 100 beats for PSD (have {len(rr_for_psd)}). "
                            "300+ beats recommended for reliable frequency analysis."
                        )
                    else:
                        st.info("Load a participant and generate the tachogram first.")

                # ================== EXCLUSION ZONES (shown when in exclusion mode) ==================
                if interaction_mode == "Add Exclusions":
                    col_excl_title, col_excl_help = st.columns([4, 1])
                    with col_excl_title:
                        st.markdown("### Exclusion Zones")
                    with col_excl_help:
                        with st.popover("Help"):
                            from rrational.gui.help_text import EXCLUSION_ZONES_HELP

                            st.markdown(EXCLUSION_ZONES_HELP)

                    # Set exclusion method (click two points only)
                    st.session_state[f"exclusion_method_{selected_participant}"] = (
                        "Click two points on plot"
                    )

                    # Clear selection button - always visible when there are pending clicks
                    click_key = f"exclusion_clicks_{selected_participant}"
                    pending_clicks = st.session_state.get(click_key, [])

                    col_info, col_clear = st.columns([4, 1])
                    with col_info:
                        if len(pending_clicks) == 0:
                            st.caption(
                                "Click on the plot to set the **start point** of an exclusion zone."
                            )
                        elif len(pending_clicks) == 1:
                            st.caption(
                                f"Start: **{pending_clicks[0].strftime('%H:%M:%S')}** — Click to set **end point**."
                            )
                    with col_clear:
                        if pending_clicks:
                            if st.button(
                                "X Clear",
                                key=f"clear_selection_{selected_participant}",
                                type="secondary",
                            ):
                                # Clear the pending clicks list, but keep last_click_key
                                # so the same click won't be re-added on rerun
                                st.session_state[click_key] = []
                                st.toast("Selection cleared")
                                st.rerun()

                    # Initialize exclusion zones in session state if needed
                    if "exclusion_zones" not in st.session_state.participant_events.get(
                        selected_participant, {}
                    ):
                        if (
                            selected_participant
                            not in st.session_state.participant_events
                        ):
                            st.session_state.participant_events[
                                selected_participant
                            ] = {"events": [], "manual": [], "exclusion_zones": []}
                        else:
                            st.session_state.participant_events[selected_participant][
                                "exclusion_zones"
                            ] = []

                    exclusion_zones = st.session_state.participant_events[
                        selected_participant
                    ].get("exclusion_zones", [])

                    # Check for pending click points (from click-two-points mode)
                    click_key = f"exclusion_clicks_{selected_participant}"
                    if (
                        click_key in st.session_state
                        and len(st.session_state[click_key]) >= 2
                    ):
                        clicks = st.session_state[click_key]
                        start_click, end_click = sorted(clicks[:2])
                        st.success("Selected zone - adjust times below if needed:")

                        # Editable time inputs for the selected zone (HH:MM:SS format)
                        col_start, col_end = st.columns(2)
                        with col_start:
                            edited_start_str = st.text_input(
                                "Start time (HH:MM:SS)",
                                value=start_click.strftime("%H:%M:%S"),
                                key=f"excl_start_time_{selected_participant}",
                                help="Edit the start time in HH:MM:SS format",
                            )
                        with col_end:
                            edited_end_str = st.text_input(
                                "End time (HH:MM:SS)",
                                value=end_click.strftime("%H:%M:%S"),
                                key=f"excl_end_time_{selected_participant}",
                                help="Edit the end time in HH:MM:SS format",
                            )

                        # Parse edited times and combine with original date
                        import datetime

                        try:
                            edited_start_time = datetime.datetime.strptime(
                                edited_start_str, "%H:%M:%S"
                            ).time()
                        except ValueError:
                            st.error("Invalid start time format. Use HH:MM:SS")
                            edited_start_time = start_click.time()
                        try:
                            edited_end_time = datetime.datetime.strptime(
                                edited_end_str, "%H:%M:%S"
                            ).time()
                        except ValueError:
                            st.error("Invalid end time format. Use HH:MM:SS")
                            edited_end_time = end_click.time()

                        final_start = datetime.datetime.combine(
                            start_click.date(), edited_start_time
                        )
                        final_end = datetime.datetime.combine(
                            end_click.date(), edited_end_time
                        )
                        if (
                            final_start.tzinfo is None
                            and start_click.tzinfo is not None
                        ):
                            final_start = final_start.replace(tzinfo=start_click.tzinfo)
                        if final_end.tzinfo is None and end_click.tzinfo is not None:
                            final_end = final_end.replace(tzinfo=end_click.tzinfo)

                        col_form1, col_form2 = st.columns(2)
                        with col_form1:
                            reason_click = st.text_input(
                                "Reason (optional)",
                                key=f"excl_reason_click_{selected_participant}",
                                placeholder="e.g., Bathroom break",
                            )
                        with col_form2:
                            exclude_dur_click = st.checkbox(
                                "Exclude from duration",
                                value=True,
                                key=f"excl_dur_click_{selected_participant}",
                            )

                        col_confirm, col_cancel = st.columns(2)
                        last_click_key = f"last_click_{selected_participant}"
                        with col_confirm:
                            if st.button(
                                "Add Exclusion Zone",
                                key=f"confirm_excl_{selected_participant}",
                                type="primary",
                            ):
                                new_zone = {
                                    "start": final_start,
                                    "end": final_end,
                                    "reason": reason_click,
                                    "exclude_from_duration": exclude_dur_click,
                                }
                                st.session_state.participant_events[
                                    selected_participant
                                ]["exclusion_zones"].append(new_zone)
                                st.session_state[click_key] = []
                                # Clear last click to allow new selections
                                if last_click_key in st.session_state:
                                    del st.session_state[last_click_key]
                                show_toast("Exclusion zone added", icon="success")
                                st.rerun()
                        with col_cancel:
                            if st.button(
                                "Cancel", key=f"cancel_excl_{selected_participant}"
                            ):
                                st.session_state[click_key] = []
                                # Clear last click to allow new selections
                                if last_click_key in st.session_state:
                                    del st.session_state[last_click_key]
                                st.rerun()
                    elif (
                        click_key in st.session_state
                        and len(st.session_state[click_key]) == 1
                    ):
                        st.warning(
                            f"Start point set: **{st.session_state[click_key][0].strftime('%H:%M:%S')}** - Now click on plot to set **end point**"
                        )
                        if st.button(
                            "Cancel", key=f"cancel_click1_{selected_participant}"
                        ):
                            st.session_state[click_key] = []
                            last_click_key = f"last_click_{selected_participant}"
                            if last_click_key in st.session_state:
                                del st.session_state[last_click_key]
                            st.rerun()

                    # Display existing exclusion zones
                    if exclusion_zones:
                        col_zones_header, col_save = st.columns([3, 1])
                        with col_zones_header:
                            st.markdown("**Current Exclusion Zones:**")
                        with col_save:
                            if st.button(
                                "Save",
                                key=f"save_exclusions_{selected_participant}",
                                type="primary",
                                help="Save exclusion zones to disk",
                            ):
                                from rrational.gui.persistence import (
                                    save_participant_events,
                                )

                                save_participant_events(
                                    selected_participant,
                                    st.session_state.participant_events[
                                        selected_participant
                                    ],
                                    st.session_state.data_dir,
                                )
                                show_toast("Exclusion zones saved", icon="success")

                        for idx, zone in enumerate(exclusion_zones):
                            zone_start = zone.get("start", "N/A")
                            zone_end = zone.get("end", "N/A")
                            zone_reason = zone.get("reason", "")
                            exclude_duration = zone.get("exclude_from_duration", True)

                            # Format timestamps for display
                            if hasattr(zone_start, "strftime"):
                                start_str = zone_start.strftime("%H:%M:%S")
                            elif isinstance(zone_start, str):
                                start_str = zone_start[:19]
                            else:
                                start_str = "N/A"

                            if hasattr(zone_end, "strftime"):
                                end_str = zone_end.strftime("%H:%M:%S")
                            elif isinstance(zone_end, str):
                                end_str = zone_end[:19]
                            else:
                                end_str = "N/A"

                            col_zone, col_edit, col_del = st.columns([4, 1, 1])
                            with col_zone:
                                duration_icon = "[excl]" if exclude_duration else ""
                                reason_text = f" - {zone_reason}" if zone_reason else ""
                                st.write(
                                    f"{idx + 1}. **{start_str}** → **{end_str}** {duration_icon}{reason_text}"
                                )
                            with col_edit:
                                edit_key = f"edit_zone_{selected_participant}_{idx}"
                                if st.button("Edit", key=f"btn_{edit_key}"):
                                    st.session_state[
                                        edit_key
                                    ] = not st.session_state.get(edit_key, False)
                                    st.rerun()
                            with col_del:
                                if st.button(
                                    "X", key=f"del_zone_{selected_participant}_{idx}"
                                ):
                                    exclusion_zones.pop(idx)
                                    st.rerun()

                            # Editable form for this zone
                            edit_key = f"edit_zone_{selected_participant}_{idx}"
                            if st.session_state.get(edit_key, False):
                                with st.container():
                                    st.markdown("---")
                                    import datetime

                                    col_e1, col_e2 = st.columns(2)
                                    with col_e1:
                                        new_start = st.text_input(
                                            "Start (HH:MM:SS)",
                                            value=start_str,
                                            key=f"edit_start_{selected_participant}_{idx}",
                                        )
                                    with col_e2:
                                        new_end = st.text_input(
                                            "End (HH:MM:SS)",
                                            value=end_str,
                                            key=f"edit_end_{selected_participant}_{idx}",
                                        )
                                    col_e3, col_e4 = st.columns(2)
                                    with col_e3:
                                        new_reason = st.text_input(
                                            "Reason",
                                            value=zone_reason,
                                            key=f"edit_reason_{selected_participant}_{idx}",
                                        )
                                    with col_e4:
                                        new_exclude_dur = st.checkbox(
                                            "Exclude from duration",
                                            value=exclude_duration,
                                            key=f"edit_excl_dur_{selected_participant}_{idx}",
                                        )
                                    col_save_edit, col_cancel_edit = st.columns(2)
                                    with col_save_edit:
                                        if st.button(
                                            "Save Changes",
                                            key=f"save_edit_{selected_participant}_{idx}",
                                        ):
                                            try:
                                                # Parse new times
                                                new_start_time = (
                                                    datetime.datetime.strptime(
                                                        new_start, "%H:%M:%S"
                                                    ).time()
                                                )
                                                new_end_time = (
                                                    datetime.datetime.strptime(
                                                        new_end, "%H:%M:%S"
                                                    ).time()
                                                )
                                                # Use original date
                                                orig_date = (
                                                    zone_start.date()
                                                    if hasattr(zone_start, "date")
                                                    else datetime.date.today()
                                                )
                                                new_start_dt = (
                                                    datetime.datetime.combine(
                                                        orig_date, new_start_time
                                                    )
                                                )
                                                new_end_dt = datetime.datetime.combine(
                                                    orig_date, new_end_time
                                                )
                                                # Preserve timezone if present
                                                if (
                                                    hasattr(zone_start, "tzinfo")
                                                    and zone_start.tzinfo
                                                ):
                                                    new_start_dt = new_start_dt.replace(
                                                        tzinfo=zone_start.tzinfo
                                                    )
                                                    new_end_dt = new_end_dt.replace(
                                                        tzinfo=zone_start.tzinfo
                                                    )
                                                # Update zone
                                                zone["start"] = new_start_dt
                                                zone["end"] = new_end_dt
                                                zone["reason"] = new_reason
                                                zone["exclude_from_duration"] = (
                                                    new_exclude_dur
                                                )
                                                st.session_state[edit_key] = False
                                                st.toast("Zone updated")
                                                st.rerun()
                                            except ValueError:
                                                st.error(
                                                    "Invalid time format. Use HH:MM:SS"
                                                )
                                    with col_cancel_edit:
                                        if st.button(
                                            "Cancel",
                                            key=f"cancel_edit_{selected_participant}_{idx}",
                                        ):
                                            st.session_state[edit_key] = False
                                            st.rerun()
                                    st.markdown("---")
                    else:
                        st.info("No exclusion zones defined yet.")

                    st.markdown("---")
                    with st.expander("Manual Entry", expanded=False):
                        # Get first RR timestamp as reference
                        first_rr_time = None
                        if (
                            "rr_intervals" in recording_data
                            and recording_data["rr_intervals"]
                        ):
                            first_rr_time = recording_data["rr_intervals"][0][0]

                        col_start, col_end = st.columns(2)
                        with col_start:
                            manual_start = st.text_input(
                                "Start time (HH:MM:SS)",
                                value=first_rr_time.strftime("%H:%M:%S")
                                if first_rr_time and hasattr(first_rr_time, "strftime")
                                else "10:00:00",
                                key=f"manual_excl_start_{selected_participant}",
                                placeholder="HH:MM:SS",
                            )
                        with col_end:
                            manual_end = st.text_input(
                                "End time (HH:MM:SS)",
                                value="",
                                key=f"manual_excl_end_{selected_participant}",
                                placeholder="HH:MM:SS",
                            )

                        col_r, col_d = st.columns(2)
                        with col_r:
                            manual_reason = st.text_input(
                                "Reason (optional)",
                                key=f"manual_excl_reason_{selected_participant}",
                                placeholder="e.g., Extra break",
                            )
                        with col_d:
                            manual_exclude_dur = st.checkbox(
                                "Exclude from duration",
                                value=True,
                                key=f"manual_excl_dur_{selected_participant}",
                            )

                        def add_manual_exclusion():
                            import datetime as dt

                            try:
                                parts = manual_start.strip().split(":")
                                start_time = dt.time(
                                    int(parts[0]),
                                    int(parts[1]),
                                    int(parts[2]) if len(parts) > 2 else 0,
                                )
                                parts = manual_end.strip().split(":")
                                end_time = dt.time(
                                    int(parts[0]),
                                    int(parts[1]),
                                    int(parts[2]) if len(parts) > 2 else 0,
                                )

                                if first_rr_time:
                                    start_dt = first_rr_time.replace(
                                        hour=start_time.hour,
                                        minute=start_time.minute,
                                        second=start_time.second,
                                    )
                                    end_dt = first_rr_time.replace(
                                        hour=end_time.hour,
                                        minute=end_time.minute,
                                        second=end_time.second,
                                    )
                                    new_zone = {
                                        "start": start_dt,
                                        "end": end_dt,
                                        "reason": manual_reason,
                                        "exclude_from_duration": manual_exclude_dur,
                                    }
                                    st.session_state.participant_events[
                                        selected_participant
                                    ]["exclusion_zones"].append(new_zone)
                                    st.toast("Exclusion zone added")
                            except (ValueError, IndexError):
                                st.error("Invalid time format. Use HH:MM:SS")

                        st.button(
                            "+ Add Exclusion Zone",
                            key=f"add_manual_excl_{selected_participant}",
                            on_click=add_manual_exclusion,
                        )

                # ================== SIGNAL INSPECTION (artifact correction mode) ==================
                if interaction_mode == "Signal Inspection":
                    col_sig_title, col_sig_help = st.columns([4, 1])
                    with col_sig_title:
                        st.markdown("### Signal Inspection")
                    with col_sig_help:
                        with st.popover("Help"):
                            st.markdown(ARTIFACT_CORRECTION_HELP)

                    # Section filter - focus on specific defined sections
                    st.markdown("##### Focus on Section")
                    sections = st.session_state.get("sections", {})

                    # Filter sections to only those valid for this participant
                    participant_data = st.session_state.participant_events.get(
                        selected_participant, {}
                    )
                    event_list = participant_data.get(
                        "events", []
                    ) + participant_data.get("manual", [])

                    # Build set of event names this participant has (both canonical and raw)
                    # Handle both dict and object events (same as artifact detection code)
                    participant_event_names = set()
                    for event in event_list:
                        if isinstance(event, dict):
                            if event.get("canonical"):
                                participant_event_names.add(event["canonical"])
                            if event.get("raw_label"):
                                participant_event_names.add(event["raw_label"])
                        else:
                            if getattr(event, "canonical", None):
                                participant_event_names.add(event.canonical)
                            if getattr(event, "raw_label", None):
                                participant_event_names.add(event.raw_label)

                    # Filter to sections where participant has both start and end events
                    valid_sections = []
                    for section_name, section_def in sections.items():
                        # Get start events (handle both old and new format)
                        start_events = section_def.get("start_events", [])
                        if not start_events and "start_event" in section_def:
                            start_events = [section_def["start_event"]]

                        # Get end events (handle both old and new format)
                        end_events = section_def.get("end_events", [])
                        if not end_events and "end_event" in section_def:
                            end_events = [section_def["end_event"]]

                        # Check if participant has at least one start and one end event
                        has_start = any(
                            e in participant_event_names for e in start_events
                        )
                        has_end = any(e in participant_event_names for e in end_events)

                        if has_start and has_end:
                            valid_sections.append(section_name)

                    section_options = ["Full recording"] + valid_sections

                    # Track previous selection to detect changes
                    prev_section_key = f"_prev_section_{selected_participant}"
                    prev_section = st.session_state.get(
                        prev_section_key, "Full recording"
                    )

                    selected_section = st.selectbox(
                        "View section",
                        options=section_options,
                        index=0,
                        key=f"signal_inspection_section_{selected_participant}",
                        help="Focus the plot on a specific section for detailed inspection",
                    )

                    # If section changed, we need to update session state and rerun
                    # so the plot (which rendered earlier) sees the new range
                    section_changed = selected_section != prev_section
                    st.session_state[prev_section_key] = selected_section

                    if not valid_sections and sections:
                        st.caption(
                            "No sections available for this participant (missing events)"
                        )

                    # Show section time range info if a section is selected
                    if (
                        selected_section != "Full recording"
                        and selected_section in sections
                    ):
                        # Use centralized validation to get section boundaries
                        from rrational.gui.shared import get_section_time_range

                        normalizer = st.session_state.get("normalizer")

                        start_time, end_time = get_section_time_range(
                            participant_id=selected_participant,
                            section_name=selected_section,
                            sections_config=sections,
                            normalizer=normalizer,
                        )

                        if start_time and end_time:
                            # Calculate section stats (normalize for safe subtraction)
                            section_start_str = (
                                start_time.strftime("%H:%M:%S")
                                if hasattr(start_time, "strftime")
                                else str(start_time)
                            )
                            section_end_str = (
                                end_time.strftime("%H:%M:%S")
                                if hasattr(end_time, "strftime")
                                else str(end_time)
                            )
                            start_norm = _normalize_ts(start_time)
                            end_norm = _normalize_ts(end_time)
                            section_duration = (
                                (end_norm - start_norm).total_seconds()
                                if start_norm and end_norm
                                else 0
                            )

                            # Store for plot fragment to use
                            st.session_state[
                                f"inspection_section_range_{selected_participant}"
                            ] = (start_time, end_time)

                            col_sec1, col_sec2, col_sec3 = st.columns(3)
                            with col_sec1:
                                st.caption(f"Start: {section_start_str}")
                            with col_sec2:
                                st.caption(f"End: {section_end_str}")
                            with col_sec3:
                                if section_duration:
                                    mins = int(section_duration // 60)
                                    secs = int(section_duration % 60)
                                    st.caption(f"Duration: {mins}:{secs:02d}")
                        else:
                            st.warning(
                                f"Section '{selected_section}' events not found in this participant's data"
                            )
                            st.session_state[
                                f"inspection_section_range_{selected_participant}"
                            ] = None
                    else:
                        # Clear section range when "Full recording" selected
                        st.session_state[
                            f"inspection_section_range_{selected_participant}"
                        ] = None

                    # If section changed, rerun so the plot sees the new range
                    if section_changed:
                        st.rerun()

                    st.markdown("---")

                    # Get artifact detection results from session state (computed in plot fragment)
                    artifact_key = f"artifacts_{selected_participant}"
                    artifact_result = st.session_state.get(artifact_key, {})

                    if artifact_result:
                        total_artifacts = len(
                            final_artifact_indices(
                                artifact_result.get("artifact_indices"),
                                [],
                                st.session_state.get(
                                    f"artifact_exclusions_{selected_participant}"
                                ),
                            )
                        )
                        by_type = artifact_result.get("by_type", {})

                        # Include manual artifacts in total count
                        manual_artifact_key_stats = (
                            f"manual_artifacts_{selected_participant}"
                        )
                        manual_count = len(
                            st.session_state.get(manual_artifact_key_stats, [])
                        )
                        total_with_manual = total_artifacts + manual_count
                        n_beats = len(rr_values) if rr_values else 1
                        artifact_ratio_with_manual = (
                            total_with_manual / n_beats if n_beats > 0 else 0
                        )

                        # Artifact statistics
                        col_a1, col_a2, col_a3 = st.columns(3)
                        with col_a1:
                            # Quality badge based on artifact percentage (including manual)
                            if artifact_ratio_with_manual < 0.02:
                                badge = "[OK]"
                            elif artifact_ratio_with_manual < 0.05:
                                badge = "[!]"
                            elif artifact_ratio_with_manual < 0.10:
                                badge = "[!!]"
                            else:
                                badge = "[X]"
                            display_count = (
                                f"{total_artifacts}"
                                if manual_count == 0
                                else f"{total_artifacts}+{manual_count}"
                            )
                            st.metric("Artifacts Detected", f"{badge} {display_count}")
                        with col_a2:
                            st.metric(
                                "Artifact Rate",
                                f"{artifact_ratio_with_manual * 100:.2f}%",
                            )
                        with col_a3:
                            # Show artifact types breakdown
                            if by_type or manual_count > 0:
                                type_parts = [f"{k}: {v}" for k, v in by_type.items()]
                                if manual_count > 0:
                                    type_parts.append(f"manual: {manual_count}")
                                type_str = ", ".join(type_parts)
                                st.metric(
                                    "Types", type_str[:40]
                                )  # Truncate if too long

                        # Quality recommendations (uses combined artifact ratio)
                        st.markdown("##### Artifact Quality Assessment")
                        if artifact_ratio_with_manual < 0.02:
                            st.success(
                                "**Excellent quality** - Less than 2% artifacts. Data is suitable for all HRV analyses."
                            )
                        elif artifact_ratio_with_manual < 0.05:
                            st.info(
                                "**Good quality** - 2-5% artifacts. Suitable for most HRV analyses with correction."
                            )
                        elif artifact_ratio_with_manual < 0.10:
                            st.warning(
                                "**Acceptable quality** - 5-10% artifacts. Consider excluding high-artifact segments or using robust methods."
                            )
                        else:
                            st.error(
                                "**Poor quality** - >10% artifacts. Consider excluding this recording or identifying problematic sections."
                            )

                        # Artifact details table
                        st.markdown("---")
                        st.markdown("##### Artifact Details")
                        artifact_indices = artifact_result.get("artifact_indices", [])
                        artifact_timestamps = artifact_result.get(
                            "artifact_timestamps", []
                        )
                        artifact_rr = artifact_result.get("artifact_rr", [])
                        detection_method = artifact_result.get("method", "unknown")

                        if artifact_indices and len(artifact_indices) > 0:
                            # Show first 20 artifacts in a table
                            with st.expander(
                                f"View Artifact List ({len(artifact_indices)} artifacts)",
                                expanded=False,
                            ):
                                artifact_data = []
                                for i, (idx, ts, rr) in enumerate(
                                    zip(
                                        artifact_indices[:50],
                                        artifact_timestamps[:50]
                                        if artifact_timestamps
                                        else [None] * 50,
                                        artifact_rr[:50]
                                        if artifact_rr
                                        else [None] * 50,
                                    )
                                ):
                                    ts_str = (
                                        ts.strftime("%H:%M:%S")
                                        if ts and hasattr(ts, "strftime")
                                        else str(ts)[:8]
                                        if ts
                                        else "N/A"
                                    )
                                    artifact_data.append(
                                        {
                                            "#": i + 1,
                                            "Index": idx,
                                            "Time": ts_str,
                                            "RR (ms)": f"{rr:.0f}" if rr else "N/A",
                                            "Method": detection_method,
                                        }
                                    )
                                if artifact_data:
                                    st.dataframe(
                                        get_pandas().DataFrame(artifact_data),
                                        hide_index=True,
                                        width="stretch",
                                    )
                                if len(artifact_indices) > 50:
                                    st.caption(
                                        f"Showing first 50 of {len(artifact_indices)} artifacts"
                                    )

                        # Manual artifact marking section
                        st.markdown("---")
                        st.markdown("##### Manual Artifact Marking")
                        st.caption(
                            "Click on a beat in the plot to toggle manual artifact marking (purple diamonds)"
                        )

                        # Manual artifacts session state keys (loaded automatically before plot)
                        manual_artifact_key = f"manual_artifacts_{selected_participant}"

                        if manual_artifact_key not in st.session_state:
                            st.session_state[manual_artifact_key] = []

                        manual_artifacts = st.session_state[manual_artifact_key]
                        if manual_artifacts:
                            col_man1, col_man2 = st.columns([3, 1])
                            with col_man1:
                                st.write(
                                    f"**{len(manual_artifacts)} manually marked artifacts** (purple diamonds)"
                                )
                            with col_man2:
                                if st.button(
                                    "Clear all",
                                    key=f"clear_manual_art_{selected_participant}",
                                    type="secondary",
                                ):
                                    st.session_state[manual_artifact_key] = []
                                    st.rerun()

                            # Show table of manual artifacts
                            with st.expander(
                                f"View Manual Artifacts ({len(manual_artifacts)})",
                                expanded=False,
                            ):
                                manual_data = []
                                for i, art in enumerate(manual_artifacts):
                                    manual_data.append(
                                        {
                                            "#": i + 1,
                                            "Time": art.get("timestamp", "N/A")[:8],
                                            "RR (ms)": f"{art.get('rr_value', 0):.0f}",
                                            "Index": art.get("original_idx", "N/A"),
                                        }
                                    )
                                st.dataframe(
                                    get_pandas().DataFrame(manual_data),
                                    hide_index=True,
                                    width="stretch",
                                )
                                st.caption(
                                    "Click on marked beats in the plot to remove them"
                                )
                        else:
                            st.info(
                                "Click on beats in the plot to mark them as artifacts"
                            )

                        # Save corrected data section
                        st.markdown("---")
                        st.markdown("##### Export Corrected Data")

                        # Get current plot data and artifact info
                        plot_data_export = st.session_state.get(
                            f"plot_data_{selected_participant}", {}
                        )
                        artifact_result_export = st.session_state.get(
                            f"artifacts_{selected_participant}", {}
                        )

                        if plot_data_export and "timestamps" in plot_data_export:
                            ts_export = plot_data_export["timestamps"]
                            rr_export = plot_data_export["rr_values"]

                            # Collect all artifact indices (algorithm + manual)
                            algo_indices = set(
                                artifact_result_export.get("artifact_indices", [])
                            )
                            all_artifact_idx = final_artifact_indices(
                                algo_indices,
                                manual_artifacts,
                                st.session_state.get(
                                    f"artifact_exclusions_{selected_participant}"
                                ),
                            )

                            corrected_rr = artifact_result_export.get(
                                "corrected_rr", rr_export
                            )
                            if corrected_rr is None or len(corrected_rr) != len(
                                rr_export
                            ):
                                corrected_rr = rr_export
                            corrected_rr = nn_from_final_artifacts(
                                rr_export,
                                corrected_rr,
                                all_artifact_idx,
                                detection_segment_starts(artifact_result_export),
                            )

                            # Create DataFrame for export
                            import io

                            export_data = []
                            for i, (ts, rr_orig, rr_corr) in enumerate(
                                zip(ts_export, rr_export, corrected_rr)
                            ):
                                ts_str = (
                                    ts.strftime("%Y-%m-%d %H:%M:%S.%f")
                                    if hasattr(ts, "strftime")
                                    else str(ts)
                                )
                                is_artifact = i in all_artifact_idx
                                export_data.append(
                                    {
                                        "timestamp": ts_str,
                                        "rr_ms": rr_orig,
                                        "nn_ms": round(rr_corr, 1),
                                        "is_artifact": is_artifact,
                                        "artifact_source": "algorithm"
                                        if is_artifact and i in algo_indices
                                        else ("manual" if is_artifact else ""),
                                    }
                                )

                            df_export = get_pandas().DataFrame(export_data)
                            csv_buffer = io.StringIO()
                            df_export.to_csv(csv_buffer, index=False)
                            csv_data = csv_buffer.getvalue()

                            col_exp1, col_exp2 = st.columns([2, 1])
                            with col_exp1:
                                st.caption(
                                    f"{len(ts_export)} beats | {len(all_artifact_idx)} artifacts corrected"
                                )
                            with col_exp2:
                                st.download_button(
                                    "Download CSV",
                                    data=csv_data,
                                    file_name=f"{selected_participant}_corrected.csv",
                                    mime="text/csv",
                                    key=f"download_corrected_{selected_participant}",
                                    type="primary",
                                )
                        else:
                            st.caption("Load participant data to enable export")

                        # Artifact Corrections status section
                        st.markdown("---")
                        st.markdown("##### Artifact Status")

                        # Get exclusion data
                        artifact_exclusions_key = (
                            f"artifact_exclusions_{selected_participant}"
                        )
                        artifact_exclusions = st.session_state.get(
                            artifact_exclusions_key, set()
                        )

                        # Get algorithm artifact data
                        artifact_data_insp_check = st.session_state.get(
                            f"artifacts_{selected_participant}", {}
                        )
                        n_algo_insp = len(
                            artifact_data_insp_check.get("artifact_indices", [])
                        )

                        # Count corrections
                        n_manual = len(manual_artifacts)
                        n_excluded = (
                            len(artifact_exclusions) if artifact_exclusions else 0
                        )
                        has_corrections = (
                            n_manual > 0 or n_excluded > 0 or n_algo_insp > 0
                        )

                        # Check if saved corrections exist
                        from rrational.gui.persistence import load_artifact_corrections

                        saved_corrections = load_artifact_corrections(
                            selected_participant,
                            data_dir=str(st.session_state.get("data_dir", "")),
                            project_path=st.session_state.get("current_project"),
                        )
                        has_saved = saved_corrections is not None

                        if has_corrections:
                            # Build summary text
                            corr_parts = []
                            if n_algo_insp > 0:
                                corr_parts.append(
                                    f"**{n_algo_insp}** algorithm-detected"
                                )
                            if n_manual > 0:
                                corr_parts.append(f"**{n_manual}** manually marked")
                            if n_excluded > 0:
                                corr_parts.append(f"**{n_excluded}** excluded")
                            st.write(" | ".join(corr_parts))

                            if has_saved:
                                st.success("Saved")
                            else:
                                st.caption(
                                    "Use **Save Artifact Corrections** in sidebar to save"
                                )

                            # Reset buttons
                            col_reset1, col_reset2 = st.columns(2)
                            with col_reset1:
                                # Reset to Original - keeps algorithm artifacts, clears manual changes
                                if n_manual > 0 or n_excluded > 0:
                                    if st.button(
                                        "Reset to Original",
                                        key=f"reset_to_original_{selected_participant}",
                                        help="Clear manual markings and exclusions, keep algorithm detection",
                                    ):
                                        st.session_state[manual_artifact_key] = []
                                        st.session_state[artifact_exclusions_key] = (
                                            set()
                                        )
                                        st.toast(
                                            "Reset to original algorithm detection"
                                        )
                                        st.rerun()
                            with col_reset2:
                                # Reset All - clears everything and deletes saved file
                                if st.button(
                                    "Reset All",
                                    key=f"reset_artifacts_{selected_participant}",
                                    type="secondary",
                                    help="Clear ALL markings and delete saved file",
                                ):
                                    # Clear session state
                                    st.session_state[manual_artifact_key] = []
                                    st.session_state[artifact_exclusions_key] = set()
                                    # Clear loaded flag so fresh load can happen
                                    artifacts_loaded_key = (
                                        f"artifacts_loaded_{selected_participant}"
                                    )
                                    if artifacts_loaded_key in st.session_state:
                                        del st.session_state[artifacts_loaded_key]
                                    # Clear loaded info
                                    loaded_info_key = (
                                        f"artifacts_loaded_info_{selected_participant}"
                                    )
                                    if loaded_info_key in st.session_state:
                                        del st.session_state[loaded_info_key]
                                    # Clear rrational source indicator
                                    if (
                                        f"artifacts_from_rrational_{selected_participant}"
                                        in st.session_state
                                    ):
                                        del st.session_state[
                                            f"artifacts_from_rrational_{selected_participant}"
                                        ]
                                    # Delete saved file
                                    from rrational.gui.persistence import (
                                        delete_artifact_corrections,
                                    )

                                    delete_artifact_corrections(
                                        selected_participant,
                                        data_dir=str(
                                            st.session_state.get("data_dir", "")
                                        ),
                                        project_path=st.session_state.get(
                                            "current_project"
                                        ),
                                    )
                                    st.toast("Reset all artifact corrections")
                                    st.rerun()
                        else:
                            st.caption(
                                "Click on beats in the plot to mark/unmark artifacts"
                            )

                        # Instructions
                        st.markdown("---")
                        st.markdown("##### Tips")
                        st.markdown("""
                        - **Orange X markers** show auto-detected artifacts
                        - **Purple diamonds** show manually marked artifacts
                        - **Green dotted line** shows corrected signal (enable "Show corrected (NN)")
                        - Adjust **threshold %** (higher = less sensitive) if too many false positives
                        - Try **kubios_segmented** method for long recordings
                        - Use **Add Exclusions** mode to exclude problematic regions
                        """)
                    else:
                        st.info(
                            "Enable 'Show artifacts' in plot options to see artifact detection results."
                        )

                # ================== SIGNAL QUALITY & EVENTS (only in events mode) ==================
                if interaction_mode == "Add Events":
                    # Show quality analysis info if available
                    changepoint_key = f"changepoints_{selected_participant}"
                    gap_key = f"gaps_{selected_participant}"

                    # Time Gap Analysis Expander
                    if gap_key in st.session_state:
                        gap_info = st.session_state[gap_key]
                        # Determine badge for expander title
                        if gap_info.get("vns_note"):
                            gap_title = "Time Gap Analysis (N/A for VNS data)"
                        elif gap_info["total_gaps"] == 0:
                            gap_title = "Time Gap Analysis (No gaps)"
                        else:
                            gap_badge = "[!]" if gap_info["total_gaps"] <= 2 else "[X]"
                            gap_title = f"Time Gap Analysis ({gap_badge} {gap_info['total_gaps']} gaps)"

                        with st.expander(gap_title, expanded=False):
                            st.caption(
                                "Identifies time gaps >2 seconds between consecutive beats (recording interruptions, Bluetooth disconnections, device errors)"
                            )

                            # Check if VNS data (gap detection not applicable)
                            if gap_info.get("vns_note"):
                                st.info(
                                    "**Gap detection not applicable for VNS data.** "
                                    "VNS files only contain RR intervals without real timestamps. "
                                    "Timestamps are synthesized from cumulative RR values, so time gaps cannot be detected."
                                )
                            else:
                                col_g1, col_g2, col_g3 = st.columns(3)
                                with col_g1:
                                    gap_badge = (
                                        "[OK]"
                                        if gap_info["total_gaps"] == 0
                                        else (
                                            "[!]"
                                            if gap_info["total_gaps"] <= 2
                                            else "[X]"
                                        )
                                    )
                                    st.metric(
                                        "Gaps Detected",
                                        f"{gap_badge} {gap_info['total_gaps']}",
                                    )
                                with col_g2:
                                    st.metric(
                                        "Total Gap Time",
                                        f"{gap_info['total_gap_duration_s']:.1f}s",
                                    )
                                with col_g3:
                                    st.metric(
                                        "Gap Ratio",
                                        f"{gap_info['gap_ratio'] * 100:.2f}%",
                                    )

                                if gap_info["gaps"]:
                                    st.markdown("**Gap Details:**")
                                    gap_data = []
                                    for i, gap in enumerate(gap_info["gaps"]):
                                        start_str = (
                                            gap["start_time"].strftime("%H:%M:%S")
                                            if gap.get("start_time")
                                            else "?"
                                        )
                                        end_str = (
                                            gap["end_time"].strftime("%H:%M:%S")
                                            if gap.get("end_time")
                                            else "?"
                                        )
                                        gap_data.append(
                                            {
                                                "Gap #": i + 1,
                                                "Start Time": start_str,
                                                "End Time": end_str,
                                                "Duration (s)": f"{gap['duration_s']:.1f}",
                                                "Beat Index": f"{gap['start_idx']} → {gap['end_idx']}",
                                            }
                                        )
                                    st.dataframe(
                                        get_pandas().DataFrame(gap_data),
                                        width="stretch",
                                        hide_index=True,
                                    )

                                    # Recommendations for gaps
                                    st.markdown("##### Recommendations for Gaps:")
                                    st.markdown("""
                                    **What gaps mean:**
                                    - Recording was interrupted (Bluetooth disconnect, device error, or intentional pause)
                                    - Data during the gap is lost and cannot be recovered

                                    **What to do:**
                                    1. **Add boundary events** - Click on the plot at the gap start/end times to mark `gap_start` and `gap_end` events
                                    2. **Define sections around gaps** - In the Sections tab, create sections that exclude gap periods
                                    3. **In Analysis** - Select only valid sections for HRV computation (gaps will be automatically excluded if you use section boundaries)

                                    **When to exclude entire recording:**
                                    - If gaps occur during critical measurement periods (e.g., during music listening)
                                    - If total gap time exceeds 10% of recording duration
                                    """)

                                    # Auto-create gap events button
                                    st.markdown("##### Auto-Create Gap Events")
                                    col_gap_btn1, col_gap_btn2 = st.columns([1, 2])
                                    with col_gap_btn1:
                                        if st.button(
                                            "Create Gap Events",
                                            key=f"auto_gap_{selected_participant}",
                                        ):
                                            from rrational.prep.summaries import (
                                                EventStatus,
                                            )

                                            events_added = 0
                                            for gap in gap_info["gaps"]:
                                                # Create gap_start event
                                                if gap.get("start_time"):
                                                    gap_start_event = EventStatus(
                                                        raw_label="gap_start",
                                                        canonical="gap_start",
                                                        first_timestamp=gap[
                                                            "start_time"
                                                        ],
                                                        last_timestamp=gap[
                                                            "start_time"
                                                        ],
                                                    )
                                                    st.session_state.participant_events[
                                                        selected_participant
                                                    ]["manual"].append(gap_start_event)
                                                    events_added += 1

                                                # Create gap_end event
                                                if gap.get("end_time"):
                                                    gap_end_event = EventStatus(
                                                        raw_label="gap_end",
                                                        canonical="gap_end",
                                                        first_timestamp=gap["end_time"],
                                                        last_timestamp=gap["end_time"],
                                                    )
                                                    st.session_state.participant_events[
                                                        selected_participant
                                                    ]["manual"].append(gap_end_event)
                                                    events_added += 1

                                            show_toast(
                                                f"Created {events_added} gap boundary events",
                                                icon="success",
                                            )
                                            st.rerun()
                                    with col_gap_btn2:
                                        st.caption(
                                            "Creates `gap_start` and `gap_end` events for each detected gap. Use these to exclude gap periods from analysis."
                                        )
                                else:
                                    st.success(
                                        "No time gaps detected - recording appears continuous"
                                    )

                    # Variability Changepoint Analysis Expander
                    if changepoint_key in st.session_state:
                        cp_info = st.session_state[changepoint_key]
                        # Determine badge for expander title
                        high_var_count = sum(
                            1
                            for s in cp_info.get("segment_stats", [])
                            if s["cv"] > 0.15
                        )
                        if high_var_count == 0:
                            var_title = f"Variability Analysis (Score: {cp_info['quality_score']}/100)"
                        else:
                            var_title = f"Variability Analysis ({high_var_count} high-CV segments)"

                        with st.expander(var_title, expanded=False):
                            st.caption(
                                "Uses NeuroKit2's signal_changepoints() with PELT algorithm to detect variance changes (movement artifacts, electrode issues, physiological changes)"
                            )

                            col_q1, col_q2, col_q3 = st.columns(3)
                            with col_q1:
                                st.metric(
                                    "Quality Score", f"{cp_info['quality_score']}/100"
                                )
                            with col_q2:
                                st.metric("Segments Detected", cp_info["n_segments"])
                            with col_q3:
                                st.metric(
                                    "Changepoints", len(cp_info["changepoint_indices"])
                                )

                            if cp_info["segment_stats"]:
                                st.markdown("**Segment Details:**")
                                seg_data = []
                                for i, seg in enumerate(cp_info["segment_stats"]):
                                    cv_pct = seg["cv"] * 100
                                    quality = (
                                        "[OK] Good"
                                        if cv_pct < 10
                                        else ("Moderate" if cv_pct < 15 else "[X] High")
                                    )

                                    # Format timestamps
                                    start_str = (
                                        seg.get("start_time").strftime("%H:%M:%S")
                                        if seg.get("start_time")
                                        else "?"
                                    )
                                    end_str = (
                                        seg.get("end_time").strftime("%H:%M:%S")
                                        if seg.get("end_time")
                                        else "?"
                                    )

                                    seg_data.append(
                                        {
                                            "Segment": i + 1,
                                            "Start Time": start_str,
                                            "End Time": end_str,
                                            "Beats": seg["n_beats"],
                                            "Mean RR (ms)": f"{seg['mean_rr']:.0f}",
                                            "Std (ms)": f"{seg['std_rr']:.1f}",
                                            "CV (%)": f"{cv_pct:.1f}",
                                            "Quality": quality,
                                        }
                                    )
                                st.dataframe(
                                    get_pandas().DataFrame(seg_data),
                                    width="stretch",
                                    hide_index=True,
                                )

                                # Check for high variability segments
                                high_var_segments = [
                                    s
                                    for s in cp_info["segment_stats"]
                                    if s["cv"] > 0.15
                                ]
                                if high_var_segments:
                                    st.markdown(
                                        "##### Recommendations for High Variability:"
                                    )
                                    st.markdown("""
                                    **What high variability (CV > 15%) may indicate:**
                                    - Movement artifacts (participant moved during recording)
                                    - Electrode contact issues (sensor shifted or loose)
                                    - Physiological response (stress, deep breathing, posture change)
                                    - Ectopic beats or arrhythmia

                                    **What to do:**
                                    1. **Check timing** - Does the high variability segment align with an expected event (e.g., task start)?
                                    2. **Add boundary events** - If it's artifact, mark `artifact_start` and `artifact_end` events
                                    3. **Use artifact correction** - In Analysis tab, enable "Apply artifact correction" to use the Kubios algorithm
                                    4. **Exclude if severe** - If CV > 25%, consider excluding that segment from analysis

                                    **When variability is expected:**
                                    - During music listening (emotional response)
                                    - During stress induction tasks
                                    - During breathing exercises
                                    """)

                                    # Auto-create variability boundary events
                                    st.markdown("##### Auto-Create Variability Events")
                                    col_var_thresh, col_var_btn, col_var_desc = (
                                        st.columns([1, 1, 2])
                                    )
                                    with col_var_thresh:
                                        cv_threshold = st.number_input(
                                            "CV threshold (%)",
                                            min_value=5.0,
                                            max_value=50.0,
                                            value=15.0,
                                            step=1.0,
                                            key=f"cv_thresh_{selected_participant}",
                                            help="Create boundary events for segments with CV above this threshold",
                                        )
                                    with col_var_btn:
                                        if st.button(
                                            "Create Variability Events",
                                            key=f"auto_var_{selected_participant}",
                                        ):
                                            from rrational.prep.summaries import (
                                                EventStatus,
                                            )

                                            events_added = 0
                                            cv_thresh_decimal = cv_threshold / 100.0

                                            for seg in cp_info["segment_stats"]:
                                                if seg["cv"] > cv_thresh_decimal:
                                                    # Create high_variability_start event
                                                    if seg.get("start_time"):
                                                        var_start_event = EventStatus(
                                                            raw_label="high_variability_start",
                                                            canonical="high_variability_start",
                                                            first_timestamp=seg[
                                                                "start_time"
                                                            ],
                                                            last_timestamp=seg[
                                                                "start_time"
                                                            ],
                                                        )
                                                        st.session_state.participant_events[
                                                            selected_participant
                                                        ]["manual"].append(
                                                            var_start_event
                                                        )
                                                        events_added += 1

                                                    # Create high_variability_end event
                                                    if seg.get("end_time"):
                                                        var_end_event = EventStatus(
                                                            raw_label="high_variability_end",
                                                            canonical="high_variability_end",
                                                            first_timestamp=seg[
                                                                "end_time"
                                                            ],
                                                            last_timestamp=seg[
                                                                "end_time"
                                                            ],
                                                        )
                                                        st.session_state.participant_events[
                                                            selected_participant
                                                        ]["manual"].append(
                                                            var_end_event
                                                        )
                                                        events_added += 1

                                            if events_added > 0:
                                                show_toast(
                                                    f"Created {events_added} variability boundary events",
                                                    icon="success",
                                                )
                                            else:
                                                show_toast(
                                                    "No segments above threshold",
                                                    icon="info",
                                                )
                                            st.rerun()
                                    with col_var_desc:
                                        st.caption(
                                            f"Creates `high_variability_start` and `high_variability_end` events for segments with CV > {cv_threshold:.0f}%"
                                        )

                            st.caption("""
                            **Legend**:
                            - **CV (Coefficient of Variation)** = Std / Mean × 100. Lower = more stable.
                            - [OK] Good: CV < 10% | Moderate: 10-15% | [X] High: > 15%
                            - **Gray regions** on plot = time gaps (missing data)
                            - **Colored regions** = variability segments (green=stable, orange=moderate, red=high)
                            """)

                    # Repetitive Event Generator (inside events mode)
                    with st.expander("Generate Repetitive Events", expanded=False):
                        st.markdown("""
                        **Auto-generate section events** at fixed time intervals within any time range.

                        Use this to mark repeating conditions, phases, or treatments that cycle at regular intervals
                        (e.g., music changes, stimuli presentations, condition blocks).
                        """)

                        # Ensure participant is initialized in events dict
                        if (
                            selected_participant
                            not in st.session_state.participant_events
                        ):
                            st.session_state.participant_events[
                                selected_participant
                            ] = {"events": [], "manual": []}

                        # Get existing events for boundary selection
                        stored_data = st.session_state.participant_events.get(
                            selected_participant, {"events": [], "manual": []}
                        )
                        raw_events = (
                            stored_data.get("events", [])
                            + stored_data.get("manual", [])
                            + stored_data.get("generated_events", [])
                        )

                        # Helper to handle dicts (defensive for stale session state)
                        def get_event_attr(evt, attr, default=None):
                            """Get attribute from EventStatus or dict."""
                            if isinstance(evt, dict):
                                return evt.get(attr, default)
                            return getattr(evt, attr, default)

                        # Build list of available events with timestamps
                        available_events = {}
                        for evt in raw_events:
                            canonical = get_event_attr(evt, "canonical")
                            first_ts = get_event_attr(evt, "first_timestamp")
                            if canonical and first_ts:
                                available_events[canonical] = first_ts

                        st.markdown("**Time Range:**")

                        # Let user select start and end events OR enter manual times
                        range_mode = st.radio(
                            "Define range using:",
                            options=["Existing events", "Manual times"],
                            horizontal=True,
                            key=f"range_mode_{selected_participant}",
                        )

                        start_time = None
                        end_time = None

                        if range_mode == "Existing events":
                            event_list = list(available_events.keys())
                            if event_list:
                                col_start, col_end = st.columns(2)
                                with col_start:
                                    start_event = st.selectbox(
                                        "Start event",
                                        options=event_list,
                                        key=f"gen_start_event_{selected_participant}",
                                        help="Events will be generated starting from this time",
                                    )
                                    if start_event:
                                        start_time = available_events[start_event]
                                        st.caption(
                                            f"Time: {start_time.strftime('%H:%M:%S') if start_time else 'N/A'}"
                                        )

                                with col_end:
                                    end_event = st.selectbox(
                                        "End event",
                                        options=event_list,
                                        key=f"gen_end_event_{selected_participant}",
                                        help="Events will be generated up to this time",
                                    )
                                    if end_event:
                                        end_time = available_events[end_event]
                                        st.caption(
                                            f"Time: {end_time.strftime('%H:%M:%S') if end_time else 'N/A'}"
                                        )
                            else:
                                st.warning(
                                    "No events detected yet. Add events first or use manual times."
                                )

                        else:  # Manual times
                            col_start, col_end = st.columns(2)
                            with col_start:
                                start_time_str = st.text_input(
                                    "Start time (HH:MM:SS)",
                                    value="00:00:00",
                                    key=f"gen_start_manual_{selected_participant}",
                                )
                            with col_end:
                                end_time_str = st.text_input(
                                    "End time (HH:MM:SS)",
                                    value="01:00:00",
                                    key=f"gen_end_manual_{selected_participant}",
                                )

                            # Parse manual times (use recording start date as base)
                            try:
                                from datetime import datetime, timedelta

                                # Get recording base date from summary
                                summary = get_summary_dict().get(selected_participant)
                                base_date = (
                                    summary.recording_datetime.date()
                                    if summary and summary.recording_datetime
                                    else datetime.now().date()
                                )

                                h, m, s = map(int, start_time_str.split(":"))
                                start_time = datetime.combine(
                                    base_date, datetime.min.time()
                                ) + timedelta(hours=h, minutes=m, seconds=s)

                                h, m, s = map(int, end_time_str.split(":"))
                                end_time = datetime.combine(
                                    base_date, datetime.min.time()
                                ) + timedelta(hours=h, minutes=m, seconds=s)
                            except Exception:
                                st.error("Invalid time format. Use HH:MM:SS")

                        st.markdown("---")
                        st.markdown("**Condition Settings:**")

                        col_interval, col_labels = st.columns(2)
                        with col_interval:
                            event_interval_min = st.number_input(
                                "Interval (minutes)",
                                min_value=1,
                                max_value=60,
                                value=5,
                                step=1,
                                key=f"event_interval_{selected_participant}",
                                help="Duration of each condition/phase",
                            )

                        with col_labels:
                            # Pre-fill from event sequence assignment if available
                            _seq_id = st.session_state.get(
                                "participant_sequences", {}
                            ).get(selected_participant, "") or st.session_state.get(
                                "participant_randomizations", {}
                            ).get(selected_participant, "")
                            _seq_data = st.session_state.get("event_sequences", {}).get(
                                _seq_id, {}
                            )
                            _cond_order = _seq_data.get(
                                "condition_order", _seq_data.get("music_order", [])
                            )
                            _default_labels = (
                                "\n".join(_cond_order)
                                if _cond_order
                                else "condition_1\ncondition_2\ncondition_3"
                            )
                            condition_labels = st.text_area(
                                "Condition labels (one per line)",
                                value=_default_labels,
                                height=100,
                                key=f"condition_labels_{selected_participant}",
                                help="Labels for each condition that cycles. Pre-filled from sequence assignment if available.",
                            )

                        # Parse condition labels
                        condition_label_list = [
                            line.strip()
                            for line in condition_labels.strip().split("\n")
                            if line.strip()
                        ]
                        if not condition_label_list:
                            condition_label_list = [
                                "condition_1",
                                "condition_2",
                                "condition_3",
                            ]

                        # Preview
                        st.markdown("**Preview:**")
                        if start_time and end_time:
                            # Normalize for safe subtraction (handle timezone-aware/naive mix)
                            start_norm = _normalize_ts(start_time)
                            end_norm = _normalize_ts(end_time)
                            duration_min = (
                                (end_norm - start_norm).total_seconds() / 60
                                if start_norm and end_norm
                                else 0
                            )
                            num_segments = int(duration_min / event_interval_min)
                            st.write(
                                f"Cycle: {' → '.join(condition_label_list)} → (repeat)"
                            )
                            st.caption(
                                f"Duration: {duration_min:.1f} min → ~{num_segments} segments of {event_interval_min} min each"
                            )
                        else:
                            st.write(
                                f"Cycle: {' → '.join(condition_label_list)} → (repeat)"
                            )
                            st.caption("Select start and end times above")

                        # Generate button (normalize for safe comparison)
                        start_ts_norm = (
                            _normalize_ts(start_time) if start_time else None
                        )
                        end_ts_norm = _normalize_ts(end_time) if end_time else None
                        can_generate = (
                            start_ts_norm is not None
                            and end_ts_norm is not None
                            and start_ts_norm < end_ts_norm
                        )
                        if st.button(
                            "Generate Events",
                            key=f"gen_events_{selected_participant}",
                            disabled=not can_generate,
                        ):
                            from rrational.prep.summaries import EventStatus
                            from datetime import timedelta

                            events_added = 0
                            interval_seconds = event_interval_min * 60
                            num_conditions = len(condition_label_list)

                            # Initialize generated_events list if not present
                            if (
                                "generated_events"
                                not in st.session_state.participant_events[
                                    selected_participant
                                ]
                            ):
                                st.session_state.participant_events[
                                    selected_participant
                                ]["generated_events"] = []
                            # Clear existing generated events before generating new ones
                            st.session_state.participant_events[selected_participant][
                                "generated_events"
                            ] = []

                            # Generate events for the selected time range
                            current_time = start_time
                            condition_idx = 0

                            while current_time < end_time:
                                # Create condition start event
                                label = condition_label_list[
                                    condition_idx % num_conditions
                                ]
                                event_label = f"{label}_start"

                                new_event = EventStatus(
                                    raw_label=event_label,
                                    canonical=event_label,
                                    first_timestamp=current_time,
                                    last_timestamp=current_time,
                                )
                                st.session_state.participant_events[
                                    selected_participant
                                ]["generated_events"].append(new_event)
                                events_added += 1

                                # Calculate end time for this condition segment
                                segment_end = current_time + timedelta(
                                    seconds=interval_seconds
                                )
                                if segment_end > end_time:
                                    segment_end = end_time

                                # Create condition end event
                                end_event = EventStatus(
                                    raw_label=f"{label}_end",
                                    canonical=f"{label}_end",
                                    first_timestamp=segment_end,
                                    last_timestamp=segment_end,
                                )
                                st.session_state.participant_events[
                                    selected_participant
                                ]["generated_events"].append(end_event)
                                events_added += 1

                                current_time = segment_end
                                condition_idx += 1

                            if events_added > 0:
                                show_toast(
                                    f"Created {events_added} section events",
                                    icon="success",
                                )
                            else:
                                show_toast(
                                    "No events created - check time range",
                                    icon="warning",
                                )
                            st.rerun()

                        if not can_generate and start_time and end_time:
                            st.warning("End time must be after start time")

                        st.caption("""
                        **How it works:**
                        1. Select start/end time using existing events or enter manually
                        2. Set the interval duration (how long each condition lasts)
                        3. Define condition labels that will cycle
                        4. Generated events appear as `label_start` and `label_end` pairs
                        """)

                # ================== EVENTS MANAGEMENT (only in Add Events mode) ==================
                if interaction_mode == "Add Events":
                    st.markdown("---")

                    # Events table with reordering and inline editing
                    st.markdown("**Events Detected:**")

                    # Get events from session state (already initialized above for the plot)
                    stored_data = st.session_state.participant_events[
                        selected_participant
                    ]

                    # Helper to ensure items are EventStatus objects (handles stale session state with dicts)
                    def ensure_event_status(item):
                        """Convert dict to EventStatus if needed."""
                        if isinstance(item, dict):
                            from rrational.prep.summaries import EventStatus
                            from datetime import datetime as dt

                            ts = item.get("first_timestamp")
                            if ts and isinstance(ts, str):
                                ts = dt.fromisoformat(ts)
                            last_ts = item.get("last_timestamp")
                            if last_ts and isinstance(last_ts, str):
                                last_ts = dt.fromisoformat(last_ts)
                            return EventStatus(
                                raw_label=item.get("raw_label", ""),
                                canonical=item.get("canonical"),
                                first_timestamp=ts,
                                last_timestamp=last_ts,
                            )
                        return item

                    # Ensure all events are EventStatus objects, not dicts
                    all_events = [
                        ensure_event_status(e)
                        for e in stored_data["events"] + stored_data["manual"]
                    ]

                    if all_events:
                        # Helper function to safely compare datetimes (handle timezone-aware/naive mix)
                        def safe_compare_timestamps(ts1, ts2):
                            """Compare two timestamps, handling timezone-aware/naive mix."""
                            if ts1 is None or ts2 is None:
                                return 0  # Equal if either is None
                            # Make both timezone-aware or both timezone-naive
                            import datetime

                            if ts1.tzinfo is None and ts2.tzinfo is not None:
                                ts1 = ts1.replace(tzinfo=datetime.timezone.utc)
                            elif ts1.tzinfo is not None and ts2.tzinfo is None:
                                ts2 = ts2.replace(tzinfo=datetime.timezone.utc)
                            return 1 if ts1 > ts2 else (-1 if ts1 < ts2 else 0)

                        # Check timestamp order and display warning if needed
                        is_chronological = True
                        for i in range(len(all_events) - 1):
                            if (
                                all_events[i].first_timestamp
                                and all_events[i + 1].first_timestamp
                            ):
                                if (
                                    safe_compare_timestamps(
                                        all_events[i].first_timestamp,
                                        all_events[i + 1].first_timestamp,
                                    )
                                    > 0
                                ):
                                    is_chronological = False
                                    break

                        if not is_chronological:
                            st.error(
                                "**Events are NOT in chronological order!** Click 'Auto-Sort by Timestamp' to fix."
                            )

                    # Quick Add Event Section
                    st.markdown("### + Add Event")

                    # Get first RR timestamp as reference
                    first_rr_time = None
                    if (
                        "rr_intervals" in recording_data
                        and recording_data["rr_intervals"]
                    ):
                        first_rr_time = recording_data["rr_intervals"][0][
                            0
                        ]  # (timestamp, rr_ms, elapsed)

                    col_add1, col_add2, col_add3 = st.columns([2, 2, 1])

                    with col_add1:
                        # Quick event type selector
                        quick_events = [
                            "measurement_start",
                            "measurement_end",
                            "pause_start",
                            "pause_end",
                            "rest_pre_start",
                            "rest_pre_end",
                            "rest_post_start",
                            "rest_post_end",
                            "Custom...",
                        ]
                        selected_quick_event = st.selectbox(
                            "Event type",
                            options=quick_events,
                            key=f"quick_event_type_{selected_participant}",
                            label_visibility="collapsed",
                            placeholder="Select event type...",
                        )

                        # Custom label input if "Custom..." selected
                        if selected_quick_event == "Custom...":
                            custom_label = st.text_input(
                                "Custom label",
                                key=f"custom_event_label_{selected_participant}",
                                placeholder="Enter event label...",
                            )
                        else:
                            custom_label = None

                    with col_add2:
                        # Time input with second precision using text input
                        import datetime as dt

                        # Default time from first RR timestamp
                        if first_rr_time and hasattr(first_rr_time, "strftime"):
                            default_time_str = first_rr_time.strftime("%H:%M:%S")
                        else:
                            default_time_str = "10:00:00"

                        # Initialize session state key if not exists (don't use value= which resets on every render)
                        time_key = f"event_time_{selected_participant}"
                        if time_key not in st.session_state:
                            st.session_state[time_key] = default_time_str

                        _event_time_str = st.text_input(  # noqa: F841
                            "Time (HH:MM:SS)",
                            key=time_key,
                            placeholder="HH:MM:SS",
                            help="Enter time as HH:MM:SS (e.g., 10:30:45)",
                        )

                        # Parse the time string
                        def parse_time_str(time_str):
                            """Parse HH:MM:SS or HH:MM string to time object."""
                            try:
                                parts = time_str.strip().split(":")
                                if len(parts) == 3:
                                    return dt.time(
                                        int(parts[0]), int(parts[1]), int(parts[2])
                                    )
                                elif len(parts) == 2:
                                    return dt.time(int(parts[0]), int(parts[1]), 0)
                                else:
                                    return None
                            except (ValueError, IndexError):
                                return None

                        # Optional: offset from measurement start
                        use_offset = st.checkbox(
                            "Use offset from start instead",
                            key=f"use_offset_{selected_participant}",
                            help="Enter time as offset (minutes:seconds) from recording start",
                        )

                        # Initialize offset values (prevents UnboundLocalError in callback)
                        _offset_min = 0  # noqa: F841
                        _offset_sec = 0  # noqa: F841
                        if use_offset:
                            col_min, col_sec = st.columns(2)
                            with col_min:
                                _offset_min = st.number_input(  # noqa: F841
                                    "Min",
                                    min_value=0,
                                    max_value=180,
                                    value=0,
                                    key=f"offset_min_{selected_participant}",
                                )
                            with col_sec:
                                _offset_sec = st.number_input(  # noqa: F841
                                    "Sec",
                                    min_value=0,
                                    max_value=59,
                                    value=0,
                                    key=f"offset_sec_{selected_participant}",
                                )

                    with col_add3:

                        def add_quick_event():
                            """Add event with selected type and time."""
                            from rrational.prep.summaries import EventStatus
                            import datetime as dt

                            # Read values from session state (not closure variables!)
                            # This ensures we get the CURRENT input values, not stale ones
                            curr_quick_event = st.session_state.get(
                                f"quick_event_type_{selected_participant}"
                            )
                            curr_custom_label = st.session_state.get(
                                f"custom_event_label_{selected_participant}"
                            )
                            curr_time_str = st.session_state.get(
                                f"event_time_{selected_participant}", ""
                            )
                            curr_use_offset = st.session_state.get(
                                f"use_offset_{selected_participant}", False
                            )
                            curr_offset_min = st.session_state.get(
                                f"offset_min_{selected_participant}", 0
                            )
                            curr_offset_sec = st.session_state.get(
                                f"offset_sec_{selected_participant}", 0
                            )

                            # Determine label
                            label = (
                                curr_custom_label
                                if curr_quick_event == "Custom..."
                                else curr_quick_event
                            )
                            if not label:
                                show_toast("Please enter an event label", icon="error")
                                return

                            # Determine timestamp
                            if curr_use_offset and first_rr_time:
                                # Calculate from offset
                                offset_delta = dt.timedelta(
                                    minutes=curr_offset_min, seconds=curr_offset_sec
                                )
                                event_timestamp = first_rr_time + offset_delta
                            else:
                                # Parse the time string
                                parsed_time = parse_time_str(curr_time_str)
                                if not parsed_time:
                                    show_toast(
                                        "Invalid time format. Use HH:MM:SS",
                                        icon="error",
                                    )
                                    return

                                # Use the parsed time with the recording date
                                if first_rr_time:
                                    event_timestamp = first_rr_time.replace(
                                        hour=parsed_time.hour,
                                        minute=parsed_time.minute,
                                        second=parsed_time.second,
                                        microsecond=0,
                                    )
                                else:
                                    # Fallback to today's date
                                    event_timestamp = dt.datetime.combine(
                                        dt.date.today(),
                                        parsed_time,
                                        tzinfo=dt.timezone.utc,
                                    )

                            # Normalize the label
                            canonical = st.session_state.normalizer.normalize(label)

                            # Check for duplicate events (same label/canonical and close timestamp)
                            if (
                                selected_participant
                                in st.session_state.participant_events
                            ):
                                existing_data = st.session_state.participant_events[
                                    selected_participant
                                ]
                                existing_events = existing_data.get(
                                    "events", []
                                ) + existing_data.get("manual", [])
                                for existing in existing_events:
                                    # Check if same label (raw or canonical)
                                    same_label = (
                                        existing.raw_label.lower() == label.lower()
                                        or (
                                            existing.canonical
                                            and existing.canonical == canonical
                                        )
                                    )
                                    # Check if timestamp within 1 second (normalize to handle timezone mix)
                                    if same_label and existing.first_timestamp:
                                        existing_ts_norm = _normalize_ts(
                                            existing.first_timestamp
                                        )
                                        event_ts_norm = _normalize_ts(event_timestamp)
                                        time_diff = (
                                            abs(
                                                (
                                                    existing_ts_norm - event_ts_norm
                                                ).total_seconds()
                                            )
                                            if existing_ts_norm and event_ts_norm
                                            else float("inf")
                                        )
                                        if time_diff < 1:
                                            show_toast(
                                                f"Event '{label}' already exists at this time",
                                                icon="warning",
                                            )
                                            return

                            new_event = EventStatus(
                                raw_label=label,
                                canonical=canonical,
                                count=1,
                                first_timestamp=event_timestamp,
                                last_timestamp=event_timestamp,
                            )

                            # Add to participant events
                            if (
                                selected_participant
                                not in st.session_state.participant_events
                            ):
                                st.session_state.participant_events[
                                    selected_participant
                                ] = {"events": [], "manual": []}
                            st.session_state.participant_events[selected_participant][
                                "manual"
                            ].append(new_event)
                            show_toast(
                                f"Added '{label}' at {event_timestamp.strftime('%H:%M:%S')}",
                                icon="success",
                            )

                        st.write("")  # Spacer
                        st.button(
                            "+ Add",
                            key=f"add_event_{selected_participant}",
                            on_click=add_quick_event,
                            type="primary",
                            width="stretch",
                        )

                    st.markdown("---")

                    # Section Validation - validates sections defined in Sections tab
                    with st.expander("Section Validation", expanded=True):
                        st.caption(
                            "Validates sections and saves disambiguation choices. "
                            "Data is stored in `{participant}_section_validations.yml`."
                        )

                        # Get participant's events from session state
                        participant_events_data = (
                            st.session_state.participant_events.get(
                                selected_participant, {}
                            )
                        )
                        saved_events = participant_events_data.get(
                            "events", []
                        ) + participant_events_data.get("manual", [])

                        # Get sections from session state
                        sections = st.session_state.get("sections", {})
                        normalizer = st.session_state.get("normalizer")

                        # Get FULL RR data for RR-based duration (HRV Logger only)
                        full_rr_key = f"full_rr_data_{selected_participant}"
                        full_rr_data = st.session_state.get(full_rr_key, {})
                        summary = get_summary_dict().get(selected_participant)
                        is_hrv_logger = (
                            (
                                getattr(summary, "source_app", "HRV Logger")
                                == "HRV Logger"
                            )
                            if summary
                            else True
                        )

                        # Prepare RR data for section calculation if HRV Logger
                        rr_timestamps = []
                        rr_values_ms = []
                        if is_hrv_logger and full_rr_data:
                            rr_timestamps = full_rr_data.get("timestamps", [])
                            rr_values_ms = full_rr_data.get("rr_values", [])

                        if not sections:
                            st.info(
                                "No sections defined. Define sections in the **Sections** tab (under Setup)."
                            )
                        elif not saved_events:
                            st.warning(
                                "No events found. Events are needed for section validation."
                            )
                        else:
                            # Helper to normalize timestamps
                            def normalize_ts(ts):
                                if ts is None:
                                    return None
                                if hasattr(ts, "tzinfo") and ts.tzinfo is not None:
                                    return ts.replace(tzinfo=None)
                                return ts

                            # Get exclusion zones for duration calculation
                            stored_data = st.session_state.participant_events.get(
                                selected_participant, {}
                            )
                            participant_exclusion_zones = stored_data.get(
                                "exclusion_zones", []
                            )

                            def calc_excluded_time(start_ts, end_ts):
                                """Calculate excluded time in seconds."""
                                if (
                                    not participant_exclusion_zones
                                    or not start_ts
                                    or not end_ts
                                ):
                                    return 0.0
                                total = 0.0
                                for zone in participant_exclusion_zones:
                                    if not zone.get("exclude_from_duration", True):
                                        continue
                                    zs, ze = zone.get("start"), zone.get("end")
                                    if not zs or not ze:
                                        continue
                                    zs = normalize_ts(zs)
                                    ze = normalize_ts(ze)
                                    overlap_s = max(zs, normalize_ts(start_ts))
                                    overlap_e = min(ze, normalize_ts(end_ts))
                                    if overlap_s < overlap_e:
                                        total += (overlap_e - overlap_s).total_seconds()
                                return total

                            def calc_rr_duration(start_ts, end_ts):
                                """Calculate duration by summing RR intervals within time range."""
                                if (
                                    not rr_timestamps
                                    or not rr_values_ms
                                    or not start_ts
                                    or not end_ts
                                ):
                                    return None
                                start_ts = normalize_ts(start_ts)
                                end_ts = normalize_ts(end_ts)
                                total_ms = 0
                                for ts, rr in zip(rr_timestamps, rr_values_ms):
                                    ts_norm = (
                                        normalize_ts(ts)
                                        if hasattr(ts, "tzinfo")
                                        else ts
                                    )
                                    if start_ts <= ts_norm < end_ts:
                                        total_ms += rr
                                return total_ms / 1000 / 60  # Convert to minutes

                            # Get participant's group and filter sections by group-specific selections
                            participant_group = st.session_state.participant_groups.get(
                                selected_participant, "Default"
                            )
                            group_data = st.session_state.groups.get(
                                participant_group, {}
                            )
                            selected_sections = group_data.get("selected_sections", [])

                            # Filter sections to validate based on group's selected sections
                            if selected_sections:
                                sections_to_validate = {
                                    k: v
                                    for k, v in sections.items()
                                    if k in selected_sections
                                }
                                st.caption(
                                    f"Showing sections for **{group_data.get('label', participant_group)}** group ({len(sections_to_validate)} of {len(sections)} sections)"
                                )
                            else:
                                sections_to_validate = sections
                                st.caption(
                                    f"No group-specific sections configured - showing all {len(sections)} sections"
                                )

                            # Use centralized validation system
                            from rrational.gui.shared import (
                                get_validated_sections_for_participant,
                                save_section_selection,
                                save_full_section_validations,
                            )

                            validation_results = get_validated_sections_for_participant(
                                participant_id=selected_participant,
                                sections_config=sections_to_validate,
                                normalizer=normalizer,
                            )

                            # Display validation results with disambiguation UI
                            valid_count = 0
                            issue_count = 0
                            needs_save = False

                            for section_code, result in validation_results.items():
                                section_data = sections_to_validate.get(
                                    section_code, {}
                                )
                                label = section_data.get("label", section_code)
                                expected_dur = section_data.get(
                                    "expected_duration_min", 0
                                )
                                tolerance = section_data.get("tolerance_min", 1)

                                # Check if we have candidates for disambiguation
                                has_candidates = (
                                    result.start_candidates and result.end_candidates
                                )

                                # If invalid and no candidates to choose from, show error and skip
                                if not result.is_valid and not has_candidates:
                                    st.write(f"**{label}**: {result.error_message}")
                                    issue_count += 1
                                    continue

                                # Get current timestamps (from validated section if valid, or from first candidates)
                                if result.validated_section:
                                    validated = result.validated_section
                                    current_start_ts = validated.start_event.timestamp
                                    current_end_ts = validated.end_event.timestamp
                                else:
                                    # Fallback to first candidates when validation failed
                                    current_start_ts = (
                                        result.start_candidates[0].timestamp
                                        if result.start_candidates
                                        else None
                                    )
                                    current_end_ts = (
                                        result.end_candidates[0].timestamp
                                        if result.end_candidates
                                        else None
                                    )

                                # Show disambiguation UI if multiple candidates OR if invalid (to let user fix)
                                if result.needs_disambiguation or (
                                    not result.is_valid and has_candidates
                                ):
                                    with st.container():
                                        if not result.is_valid:
                                            st.warning(
                                                f"**{label}**: {result.error_message} - please select correct events:"
                                            )
                                        else:
                                            st.write(
                                                f"**{label}** (multiple events found - please select):"
                                            )
                                        col1, col2 = st.columns(2)

                                        with col1:
                                            start_options = [
                                                c.display_label()
                                                for c in result.start_candidates
                                            ]
                                            current_start_idx = next(
                                                (
                                                    i
                                                    for i, c in enumerate(
                                                        result.start_candidates
                                                    )
                                                    if c.timestamp == current_start_ts
                                                ),
                                                0,
                                            )
                                            new_start_idx = st.selectbox(
                                                "Start event",
                                                options=range(len(start_options)),
                                                format_func=lambda i: start_options[i],
                                                index=current_start_idx,
                                                key=f"section_start_{selected_participant}_{section_code}",
                                                help="Select which event marks the start of this section",
                                            )

                                        with col2:
                                            end_options = [
                                                c.display_label()
                                                for c in result.end_candidates
                                            ]
                                            current_end_idx = next(
                                                (
                                                    i
                                                    for i, c in enumerate(
                                                        result.end_candidates
                                                    )
                                                    if c.timestamp == current_end_ts
                                                ),
                                                0,
                                            )
                                            new_end_idx = st.selectbox(
                                                "End event",
                                                options=range(len(end_options)),
                                                format_func=lambda i: end_options[i],
                                                index=current_end_idx,
                                                key=f"section_end_{selected_participant}_{section_code}",
                                                help="Select which event marks the end of this section",
                                            )

                                        # Update if selection changed
                                        if (
                                            new_start_idx != current_start_idx
                                            or new_end_idx != current_end_idx
                                        ):
                                            save_section_selection(
                                                selected_participant,
                                                section_code,
                                                new_start_idx,
                                                new_end_idx,
                                            )
                                            needs_save = True

                                        # Use selected timestamps
                                        start_ts = result.start_candidates[
                                            new_start_idx
                                        ].timestamp
                                        end_ts = result.end_candidates[
                                            new_end_idx
                                        ].timestamp
                                else:
                                    start_ts = current_start_ts
                                    end_ts = current_end_ts

                                # Validate start < end after user selection (normalize for timezone compatibility)
                                if (
                                    start_ts
                                    and end_ts
                                    and normalize_ts(start_ts) >= normalize_ts(end_ts)
                                ):
                                    st.error(
                                        f"Start event ({start_ts.strftime('%H:%M:%S')}) must be before end event ({end_ts.strftime('%H:%M:%S')})"
                                    )
                                    issue_count += 1
                                    continue

                                # Calculate durations
                                raw_dur = (
                                    normalize_ts(end_ts) - normalize_ts(start_ts)
                                ).total_seconds()
                                excluded = calc_excluded_time(start_ts, end_ts)
                                event_dur = (raw_dur - excluded) / 60

                                # Calculate RR-based duration (HRV Logger only)
                                rr_dur = (
                                    calc_rr_duration(start_ts, end_ts)
                                    if is_hrv_logger
                                    else None
                                )

                                excl_note = (
                                    f" (excl: {excluded / 60:.1f}m)"
                                    if excluded > 0
                                    else ""
                                )

                                # Build display string with both durations
                                if rr_dur is not None:
                                    diff = event_dur - rr_dur
                                    diff_note = (
                                        f" (Δ{diff:+.1f}m)" if abs(diff) > 0.1 else ""
                                    )
                                    dur_display = f"{event_dur:.1f}m | RR: {rr_dur:.1f}m{diff_note}"
                                else:
                                    dur_display = f"{event_dur:.1f}m"

                                # Time range display
                                start_time = (
                                    start_ts.strftime("%H:%M:%S") if start_ts else "?"
                                )
                                end_time = (
                                    end_ts.strftime("%H:%M:%S") if end_ts else "?"
                                )
                                time_range = f"{start_time} - {end_time}"

                                # Check if within tolerance
                                if (
                                    not result.needs_disambiguation
                                ):  # Only show inline for simple cases
                                    if (
                                        expected_dur > 0
                                        and abs(event_dur - expected_dur) > tolerance
                                    ):
                                        st.write(
                                            f"**{label}**: {dur_display}{excl_note} [{time_range}] (expected {expected_dur:.0f}±{tolerance:.0f}m)"
                                        )
                                        issue_count += 1
                                    else:
                                        st.write(
                                            f"**{label}**: {dur_display}{excl_note} [{time_range}]"
                                        )
                                        valid_count += 1
                                else:
                                    # For disambiguation cases, show result after the selectors
                                    if (
                                        expected_dur > 0
                                        and abs(event_dur - expected_dur) > tolerance
                                    ):
                                        st.caption(
                                            f"{dur_display}{excl_note} [{time_range}] (expected {expected_dur:.0f}±{tolerance:.0f}m)"
                                        )
                                        issue_count += 1
                                    else:
                                        st.caption(
                                            f"{dur_display}{excl_note} [{time_range}]"
                                        )
                                        valid_count += 1

                            # Auto-save if selections changed
                            if needs_save:
                                # Save explicit section validations to dedicated file
                                save_full_section_validations(selected_participant)
                                auto_save_config()
                                st.rerun()

                            # Summary and manual save button
                            col_summary, col_save = st.columns([3, 1])
                            with col_summary:
                                if issue_count == 0 and valid_count > 0:
                                    st.success(f"All {valid_count} section(s) valid")
                                elif valid_count == 0 and issue_count > 0:
                                    st.error(
                                        f"All {issue_count} section(s) have issues"
                                    )
                                else:
                                    st.info(
                                        f"{valid_count} valid, {issue_count} with issues"
                                    )

                            with col_save:
                                if st.button(
                                    "Save",
                                    key=f"save_section_validations_{selected_participant}",
                                    help="Save section validations to project folder. "
                                    "Stores: group, events, timestamps, duration, beat count, "
                                    "and disambiguation choices.",
                                ):
                                    save_full_section_validations(selected_participant)
                                    auto_save_config()
                                    show_toast(
                                        "Section validations saved", icon="success"
                                    )

                        # RR+Gap Duration Validation (HRV Logger only)
                        # Compare event-based duration vs sum of RR intervals + gaps
                        plot_data_key = f"plot_data_{selected_participant}"
                        plot_data_for_validation = st.session_state.get(
                            plot_data_key, {}
                        )

                        # Check if this is HRV Logger data (has real timestamps)
                        summary = get_summary_dict().get(selected_participant)
                        is_vns_data = (
                            (
                                getattr(summary, "source_app", "HRV Logger")
                                == "VNS Analyse"
                            )
                            if summary
                            else False
                        )

                        if not is_vns_data and plot_data_for_validation:
                            st.markdown("---")
                            st.markdown("**Data Integrity Check** (HRV Logger)")
                            st.caption(
                                "Compares event-based duration with RR+gap duration from recorded data"
                            )

                            total_rr_ms = plot_data_for_validation.get(
                                "total_rr_time_ms", 0
                            )
                            # Get gap info from session state (computed during plot rendering)
                            gap_result_validation = st.session_state.get(
                                f"gaps_{selected_participant}", {}
                            )
                            total_gap_ms = (
                                gap_result_validation.get("total_gap_duration_s", 0)
                                * 1000
                            )
                            n_gaps = len(gap_result_validation.get("gaps", []))

                            # Convert to minutes for display
                            rr_duration_min = total_rr_ms / 1000 / 60
                            gap_duration_min = total_gap_ms / 1000 / 60
                            total_rr_gap_min = rr_duration_min + gap_duration_min

                            # Build event timestamp lookup for Data Integrity Check
                            integrity_stored_data = (
                                st.session_state.participant_events.get(
                                    selected_participant, {}
                                )
                            )
                            integrity_all_evts = integrity_stored_data.get(
                                "events", []
                            ) + integrity_stored_data.get("manual", [])
                            event_timestamps = {}
                            for evt in integrity_all_evts:
                                if hasattr(evt, "canonical") and hasattr(
                                    evt, "first_timestamp"
                                ):
                                    if evt.canonical and evt.first_timestamp:
                                        event_timestamps[evt.canonical] = (
                                            evt.first_timestamp
                                        )
                                elif isinstance(evt, dict):
                                    canonical = evt.get("canonical")
                                    timestamp = evt.get("first_timestamp")
                                    if canonical and timestamp:
                                        event_timestamps[canonical] = timestamp

                            # Get event-based duration (first to last event)
                            if event_timestamps:
                                # Normalize all timestamps for safe comparison/subtraction
                                all_ts = [
                                    _normalize_ts(ts)
                                    for ts in event_timestamps.values()
                                    if ts
                                ]
                                all_ts = [
                                    ts for ts in all_ts if ts
                                ]  # Filter out None values
                                if len(all_ts) >= 2:
                                    first_event = min(all_ts)
                                    last_event = max(all_ts)
                                    event_duration_sec = (
                                        last_event - first_event
                                    ).total_seconds()
                                    event_duration_min = event_duration_sec / 60

                                    # Compare with RR+gap duration
                                    diff_min = abs(
                                        event_duration_min - total_rr_gap_min
                                    )
                                    diff_pct = (
                                        (diff_min / event_duration_min * 100)
                                        if event_duration_min > 0
                                        else 0
                                    )

                                    col_dur1, col_dur2, col_dur3 = st.columns(3)
                                    with col_dur1:
                                        st.metric(
                                            "Event Duration",
                                            f"{event_duration_min:.1f} min",
                                            help="Time between first and last event",
                                        )
                                    with col_dur2:
                                        st.metric(
                                            "RR + Gap Duration",
                                            f"{total_rr_gap_min:.1f} min",
                                            help=f"Sum of all RR intervals ({rr_duration_min:.1f} min) + gaps ({gap_duration_min:.1f} min)",
                                        )
                                    with col_dur3:
                                        delta_str = (
                                            f"{diff_min:.1f} min ({diff_pct:.1f}%)"
                                        )
                                        if diff_pct < 5:
                                            st.metric(
                                                "Difference",
                                                delta_str,
                                                delta_color="off",
                                                help="Good data integrity",
                                            )
                                        elif diff_pct < 15:
                                            st.metric(
                                                "Difference",
                                                delta_str,
                                                delta_color="normal",
                                                help="Some data may be missing",
                                            )
                                        else:
                                            st.metric(
                                                "Difference",
                                                delta_str,
                                                delta_color="inverse",
                                                help="Significant data mismatch - check for missing data",
                                            )

                                    if n_gaps > 0:
                                        st.caption(
                                            f"Detected {n_gaps} gap(s) totaling {gap_duration_min:.1f} min"
                                        )
                                else:
                                    st.info(
                                        "Need at least 2 events for duration comparison"
                                    )
                            else:
                                st.info("No events to compare with RR duration")

                    st.markdown("---")

                    # Build available canonical events
                    available_canonical_events = list(
                        st.session_state.all_events.keys()
                    )

                    # Section 1: Event Editing - Individual Cards
                    st.markdown("### Event Management")

                    # Initialize undo stack for this participant
                    undo_key = f"event_undo_stack_{selected_participant}"
                    if undo_key not in st.session_state:
                        st.session_state[undo_key] = []

                    def _save_undo_state(participant_id: str, action_desc: str):
                        """Save current state to undo stack before making changes."""
                        import copy

                        stored_data = st.session_state.participant_events.get(
                            participant_id
                        )
                        if stored_data:
                            # Deep copy the events
                            state = {
                                "events": copy.deepcopy(stored_data.get("events", [])),
                                "manual": copy.deepcopy(stored_data.get("manual", [])),
                                "action": action_desc,
                            }
                            undo_stack = st.session_state.get(
                                f"event_undo_stack_{participant_id}", []
                            )
                            undo_stack.append(state)
                            # Keep only last 10 undo states
                            if len(undo_stack) > 10:
                                undo_stack = undo_stack[-10:]
                            st.session_state[f"event_undo_stack_{participant_id}"] = (
                                undo_stack
                            )

                    def _undo_last_action(participant_id: str):
                        """Undo the last event management action."""
                        undo_stack = st.session_state.get(
                            f"event_undo_stack_{participant_id}", []
                        )
                        if undo_stack:
                            prev_state = undo_stack.pop()
                            st.session_state[f"event_undo_stack_{participant_id}"] = (
                                undo_stack
                            )
                            # Restore the previous state
                            st.session_state.participant_events[participant_id][
                                "events"
                            ] = prev_state["events"]
                            st.session_state.participant_events[participant_id][
                                "manual"
                            ] = prev_state["manual"]
                            show_toast(f"Undid: {prev_state['action']}", icon="success")
                        else:
                            show_toast("Nothing to undo", icon="info")

                    # Undo button row
                    col_caption, col_undo = st.columns([4, 1])
                    with col_caption:
                        st.caption(
                            "Edit event details, match to canonical events, or delete events"
                        )
                    with col_undo:
                        undo_stack = st.session_state.get(undo_key, [])
                        st.button(
                            "↩ Undo",
                            key=f"undo_{selected_participant}",
                            on_click=_undo_last_action,
                            args=(selected_participant,),
                            disabled=len(undo_stack) == 0,
                            help=f"Undo last action ({len(undo_stack)} available)"
                            if undo_stack
                            else "No actions to undo",
                        )

                    # Define callbacks outside loop for better performance and to avoid stale closures
                    def _update_raw_label(
                        participant_id: str, event_idx: int, evt_key: str
                    ):
                        """Callback to update raw label."""
                        key = f"raw_{evt_key}"
                        if key in st.session_state:
                            new_val = st.session_state[key]
                            stored_data = st.session_state.participant_events.get(
                                participant_id
                            )
                            if stored_data:
                                all_evts = stored_data["events"] + stored_data["manual"]
                                if event_idx < len(all_evts):
                                    all_evts[event_idx].raw_label = new_val
                                    st.session_state.participant_events[participant_id][
                                        "events"
                                    ] = all_evts
                                    st.session_state.participant_events[participant_id][
                                        "manual"
                                    ] = []

                    if all_events:
                        events_to_delete = []

                        for idx, event in enumerate(all_events):
                            # Hash on event content for stable keys across reruns; append idx
                            # as a tiebreaker so duplicate label+timestamp events don't collide
                            # (raises StreamlitDuplicateElementKey otherwise).
                            import hashlib

                            ts_str = (
                                event.first_timestamp.isoformat()
                                if event.first_timestamp
                                else "none"
                            )
                            event_hash = hashlib.md5(
                                f"{event.raw_label}_{ts_str}".encode()
                            ).hexdigest()[:8]
                            event_key = f"{selected_participant}_{event_hash}_{idx}"

                            with st.container():
                                # Create columns for this event
                                (
                                    col_status,
                                    col_raw,
                                    col_canonical,
                                    col_syn,
                                    col_time,
                                    col_delete,
                                ) = st.columns([0.5, 2.5, 2.5, 1, 1.5, 0.5])

                                with col_status:
                                    # Show mapping status - only green check if canonical is valid
                                    if (
                                        event.canonical
                                        and event.canonical != "unmatched"
                                        and event.canonical
                                        in st.session_state.all_events
                                    ):
                                        st.markdown("*")
                                    else:
                                        st.markdown("[!]")

                                with col_raw:
                                    st.text_input(
                                        "Raw Label",
                                        value=event.raw_label,
                                        key=f"raw_{event_key}",
                                        label_visibility="collapsed",
                                        on_change=_update_raw_label,
                                        args=(selected_participant, idx, event_key),
                                    )

                                with col_canonical:
                                    # Canonical mapping dropdown with callback
                                    canonical_options = [
                                        "unmatched"
                                    ] + available_canonical_events
                                    current_value = (
                                        event.canonical
                                        if event.canonical
                                        else "unmatched"
                                    )
                                    if current_value not in canonical_options:
                                        current_value = "unmatched"

                                    def update_canonical(
                                        participant_id, event_idx, evt_key
                                    ):
                                        """Update canonical mapping and save to persistence."""
                                        key = f"canonical_{evt_key}"
                                        if key in st.session_state:
                                            new_val = st.session_state[key]
                                            stored_data = (
                                                st.session_state.participant_events[
                                                    participant_id
                                                ]
                                            )
                                            all_evts = stored_data[
                                                "events"
                                            ] + stored_data.get("manual", [])
                                            if event_idx < len(all_evts):
                                                all_evts[event_idx].canonical = (
                                                    new_val
                                                    if new_val != "unmatched"
                                                    else None
                                                )
                                                st.session_state.participant_events[
                                                    participant_id
                                                ]["events"] = all_evts
                                                st.session_state.participant_events[
                                                    participant_id
                                                ]["manual"] = []
                                                # Save to persistence so changes persist across reruns
                                                from rrational.gui.persistence import (
                                                    save_participant_events,
                                                )

                                                save_participant_events(
                                                    participant_id,
                                                    st.session_state.participant_events[
                                                        participant_id
                                                    ],
                                                    st.session_state.data_dir,
                                                )

                                    st.selectbox(
                                        "Canonical",
                                        options=canonical_options,
                                        index=canonical_options.index(current_value),
                                        key=f"canonical_{event_key}",
                                        label_visibility="collapsed",
                                        on_change=update_canonical,
                                        args=(selected_participant, idx, event_key),
                                    )

                                with col_syn:
                                    # Add to synonyms button (only if canonical is selected)
                                    if (
                                        event.canonical
                                        and event.canonical != "unmatched"
                                    ):

                                        def add_synonym(
                                            participant_id, event_idx, evt_key
                                        ):
                                            """Add raw label as synonym to canonical event."""
                                            # Get the CURRENT canonical value from the selectbox
                                            canonical_key = f"canonical_{evt_key}"
                                            canonical_name = st.session_state.get(
                                                canonical_key
                                            )

                                            # Get the current event to get the raw label
                                            stored_data = (
                                                st.session_state.participant_events[
                                                    participant_id
                                                ]
                                            )
                                            current_events = (
                                                stored_data["events"]
                                                + stored_data["manual"]
                                            )
                                            if event_idx >= len(current_events):
                                                show_toast(
                                                    "Event not found", icon="error"
                                                )
                                                return

                                            raw_label = current_events[
                                                event_idx
                                            ].raw_label

                                            if (
                                                not canonical_name
                                                or canonical_name == "unmatched"
                                            ):
                                                show_toast(
                                                    "Please select a canonical event first",
                                                    icon="warning",
                                                )
                                                return

                                            if (
                                                canonical_name
                                                not in st.session_state.all_events
                                            ):
                                                # Debug info
                                                available = list(
                                                    st.session_state.all_events.keys()
                                                )
                                                show_toast(
                                                    f"Event '{canonical_name}' not in list. Available: {', '.join(available[:5])}",
                                                    icon="error",
                                                )
                                                return

                                            raw_lower = raw_label.strip().lower()
                                            # Add to all_events synonyms for this canonical event
                                            if (
                                                raw_lower
                                                not in st.session_state.all_events[
                                                    canonical_name
                                                ]
                                            ):
                                                st.session_state.all_events[
                                                    canonical_name
                                                ].append(raw_lower)
                                                # Save to YAML using the save_events function
                                                save_events(
                                                    st.session_state.all_events,
                                                    st.session_state.get(
                                                        "current_project"
                                                    ),
                                                )
                                                # Update normalizer after adding synonym
                                                update_normalizer()
                                                # Update the current event's canonical value in session state
                                                stored_data = (
                                                    st.session_state.participant_events[
                                                        participant_id
                                                    ]
                                                )
                                                current_events = (
                                                    stored_data["events"]
                                                    + stored_data["manual"]
                                                )
                                                if event_idx < len(current_events):
                                                    current_events[
                                                        event_idx
                                                    ].canonical = canonical_name
                                                    st.session_state.participant_events[
                                                        participant_id
                                                    ]["events"] = current_events
                                                    st.session_state.participant_events[
                                                        participant_id
                                                    ]["manual"] = []
                                                show_toast(
                                                    f"Added '{raw_lower}' as synonym for {canonical_name}",
                                                    icon="success",
                                                )
                                            else:
                                                show_toast(
                                                    f"'{raw_lower}' is already a synonym for {canonical_name}",
                                                    icon="info",
                                                )

                                        st.button(
                                            "+Tag",
                                            key=f"syn_{event_key}",
                                            on_click=add_synonym,
                                            args=(selected_participant, idx, event_key),
                                            help="Add raw label as synonym",
                                        )

                                with col_time:
                                    # Editable time input with second precision using text
                                    import datetime as dt

                                    current_time_str = (
                                        event.first_timestamp.strftime("%H:%M:%S")
                                        if event.first_timestamp
                                        else "00:00:00"
                                    )

                                    def update_event_time(
                                        participant_id, event_idx, original_ts, evt_key
                                    ):
                                        """Update event timestamp from time text input."""
                                        key = f"time_{evt_key}"
                                        if key in st.session_state:
                                            time_str = st.session_state[key]
                                            # Parse HH:MM:SS
                                            try:
                                                parts = time_str.strip().split(":")
                                                if len(parts) >= 2:
                                                    h = int(parts[0])
                                                    m = int(parts[1])
                                                    s = (
                                                        int(parts[2])
                                                        if len(parts) > 2
                                                        else 0
                                                    )
                                                    if original_ts:
                                                        new_ts = original_ts.replace(
                                                            hour=h,
                                                            minute=m,
                                                            second=s,
                                                            microsecond=0,
                                                        )
                                                        stored = st.session_state.participant_events[
                                                            participant_id
                                                        ]
                                                        all_evts = (
                                                            stored["events"]
                                                            + stored["manual"]
                                                        )
                                                        if event_idx < len(all_evts):
                                                            all_evts[
                                                                event_idx
                                                            ].first_timestamp = new_ts
                                                            all_evts[
                                                                event_idx
                                                            ].last_timestamp = new_ts
                                                            st.session_state.participant_events[
                                                                participant_id
                                                            ]["events"] = all_evts
                                                            st.session_state.participant_events[
                                                                participant_id
                                                            ]["manual"] = []
                                            except (ValueError, IndexError):
                                                pass  # Invalid format, ignore

                                    st.text_input(
                                        "Time",
                                        value=current_time_str,
                                        key=f"time_{event_key}",
                                        label_visibility="collapsed",
                                        on_change=update_event_time,
                                        args=(
                                            selected_participant,
                                            idx,
                                            event.first_timestamp,
                                            event_key,
                                        ),
                                        help="HH:MM:SS",
                                    )

                                with col_delete:
                                    # Delete button - use return value
                                    if st.button(
                                        "X",
                                        key=f"delete_{event_key}",
                                        help=f"Delete '{event.raw_label}'",
                                    ):
                                        events_to_delete.append(idx)

                                st.divider()

                        # Apply deletions after the loop (reverse order to preserve indices)
                        if events_to_delete:
                            for del_idx in sorted(events_to_delete, reverse=True):
                                _save_undo_state(
                                    selected_participant,
                                    f"Delete '{all_events[del_idx].raw_label}'",
                                )
                                del all_events[del_idx]
                            st.session_state.participant_events[selected_participant][
                                "events"
                            ] = all_events
                            st.session_state.participant_events[selected_participant][
                                "manual"
                            ] = []
                            from rrational.gui.persistence import (
                                save_participant_events,
                            )

                            save_participant_events(
                                selected_participant,
                                st.session_state.participant_events[
                                    selected_participant
                                ],
                                st.session_state.data_dir,
                            )
                            st.rerun()

                    else:
                        st.info("No events found. Click 'Add Event' to create one.")

                    st.markdown("---")

                    # Refresh all_events from session state
                    stored_data = st.session_state.participant_events[
                        selected_participant
                    ]
                    all_events = [
                        ensure_event_status(e)
                        for e in stored_data["events"] + stored_data["manual"]
                    ]

                    # Section 2: Event Order with Move Buttons
                    st.markdown("### Event Order")
                    st.caption(
                        "Use ↑↓ buttons to reorder events - changes reflect immediately in all sections"
                    )

                    # Helper to normalize timestamps for comparison (handle timezone-aware vs naive)
                    def get_sort_key(event):
                        ts = event.first_timestamp
                        if ts is None:
                            return get_pandas().Timestamp.max.tz_localize("UTC")
                        # Ensure all timestamps are timezone-aware for comparison
                        if hasattr(ts, "tzinfo") and ts.tzinfo is None:
                            ts = get_pandas().Timestamp(ts).tz_localize("UTC")
                        return ts

                    # Auto-sort button - use return value instead of on_click for proper rerun
                    if st.button(
                        "Auto-Sort by Timestamp",
                        key=f"auto_sort_{selected_participant}",
                    ):
                        all_events_copy = (
                            st.session_state.participant_events[selected_participant][
                                "events"
                            ]
                            + st.session_state.participant_events[selected_participant][
                                "manual"
                            ]
                        )
                        all_events_copy.sort(key=get_sort_key)
                        st.session_state.participant_events[selected_participant][
                            "events"
                        ] = all_events_copy
                        st.session_state.participant_events[selected_participant][
                            "manual"
                        ] = []
                        st.rerun()

                    if all_events:
                        # Check for pending move actions first
                        move_action = None

                        # Display compact event list
                        for idx, event in enumerate(all_events):
                            col_order, col_status, col_info, col_move = st.columns(
                                [0.5, 0.8, 5, 1.2]
                            )

                            with col_order:
                                st.text(f"{idx + 1}")

                            with col_status:
                                # Check if out of order
                                out_of_order = False
                                if (
                                    idx > 0
                                    and event.first_timestamp
                                    and all_events[idx - 1].first_timestamp
                                ):
                                    if (
                                        safe_compare_timestamps(
                                            all_events[idx - 1].first_timestamp,
                                            event.first_timestamp,
                                        )
                                        > 0
                                    ):
                                        out_of_order = True

                                # Colored status indicators
                                if out_of_order:
                                    status_html = '<span style="color: #FF4B4B; font-weight: bold;">OUT OF ORDER</span>'
                                else:
                                    status_html = (
                                        '<span style="color: #21C354;">OK</span>'
                                    )

                                if not event.canonical:
                                    mapping_html = ' <span style="color: #FFA500; font-weight: bold;">UNMAPPED</span>'
                                else:
                                    mapping_html = ""

                                st.markdown(
                                    f"{status_html}{mapping_html}",
                                    unsafe_allow_html=True,
                                )

                            with col_info:
                                timestamp_str = (
                                    event.first_timestamp.strftime("%H:%M:%S")
                                    if event.first_timestamp
                                    else "—"
                                )
                                canonical_str = (
                                    event.canonical if event.canonical else "unmatched"
                                )
                                st.markdown(
                                    f"`{event.raw_label}` → **{canonical_str}** ({timestamp_str})"
                                )

                            with col_move:
                                m1, m2 = st.columns(2)
                                with m1:
                                    if idx > 0:
                                        if st.button(
                                            "↑", key=f"up_{selected_participant}_{idx}"
                                        ):
                                            move_action = ("up", idx)
                                with m2:
                                    if idx < len(all_events) - 1:
                                        if st.button(
                                            "↓", key=f"dn_{selected_participant}_{idx}"
                                        ):
                                            move_action = ("down", idx)

                        # Process move action after rendering all buttons
                        if move_action:
                            direction, idx = move_action
                            all_evts = (
                                st.session_state.participant_events[
                                    selected_participant
                                ]["events"]
                                + st.session_state.participant_events[
                                    selected_participant
                                ]["manual"]
                            )
                            if direction == "up" and idx > 0:
                                all_evts[idx], all_evts[idx - 1] = (
                                    all_evts[idx - 1],
                                    all_evts[idx],
                                )
                            elif direction == "down" and idx < len(all_evts) - 1:
                                all_evts[idx], all_evts[idx + 1] = (
                                    all_evts[idx + 1],
                                    all_evts[idx],
                                )
                            st.session_state.participant_events[selected_participant][
                                "events"
                            ] = all_evts
                            st.session_state.participant_events[selected_participant][
                                "manual"
                            ] = []
                            st.rerun()
                    else:
                        st.info("No events to reorder.")

                    # Download button
                    events_data = []
                    for idx, event in enumerate(all_events):
                        events_data.append(
                            {
                                "Position": idx + 1,
                                "Raw Label": event.raw_label,
                                "Canonical": event.canonical or "unmatched",
                                "Timestamp": event.first_timestamp.strftime(
                                    "%Y-%m-%d %H:%M:%S"
                                )
                                if event.first_timestamp
                                else "",
                                "Count": event.count,
                            }
                        )

                    # Create download button AFTER the loop (once)
                    if events_data:
                        df_events = get_pandas().DataFrame(events_data)
                        csv_events = df_events.to_csv(index=False)
                        st.download_button(
                            label=" Download Events CSV",
                            data=csv_events,
                            file_name=f"events_{selected_participant}.csv",
                            mime="text/csv",
                            width="stretch",
                            key=f"download_events_{selected_participant}",
                        )

                        # Show unmatched warning
                        unmatched_count = sum(1 for e in all_events if not e.canonical)
                        if unmatched_count > 0:
                            st.warning(
                                f"{unmatched_count} unmatched event(s) - assign canonical mappings above"
                            )
                    else:
                        st.info("No events found for this participant")

                    # ISSUE 4 FIX: Show event mapping status (visible and working)
                    st.markdown("---")
                    st.markdown("**Event Mapping Status:**")

                    # Get expected events for this participant's group
                    participant_group = st.session_state.participant_groups.get(
                        selected_participant, "Default"
                    )
                    expected_events = st.session_state.groups.get(
                        participant_group, {}
                    ).get("expected_events", {})

                    # Get current events with raw labels
                    stored_data = st.session_state.participant_events[
                        selected_participant
                    ]
                    current_events = stored_data["events"] + stored_data["manual"]

                    if expected_events:
                        mapping_data = []
                        for event_name, synonyms in expected_events.items():
                            # Check if this canonical event exists in current session state events
                            matched = any(
                                e.canonical == event_name for e in current_events
                            )
                            # Find raw labels that matched this canonical event
                            matching_raw = [
                                e.raw_label
                                for e in current_events
                                if e.canonical == event_name
                            ]
                            raw_labels_str = (
                                ", ".join(matching_raw) if matching_raw else "—"
                            )

                            mapping_data.append(
                                {
                                    "Expected Event": event_name,
                                    "Status": "Found" if matched else "Missing",
                                    "Raw Labels": raw_labels_str,
                                }
                            )

                        df_mapping = get_pandas().DataFrame(mapping_data)
                        st.dataframe(df_mapping, width="stretch", hide_index=True)
                    else:
                        st.info(
                            f"No expected events defined for group '{participant_group}'. Add them in the Event Mapping tab."
                        )

                    # Save/Reset participant events
                    st.markdown("---")
                    from rrational.gui.persistence import (
                        save_participant_events,
                        load_participant_events,
                        delete_participant_events,
                        list_saved_participant_events,
                    )

                    col_save, col_reset, col_status = st.columns([1, 1, 2])

                    with col_save:

                        def save_events_to_yaml():
                            """Save participant events to YAML persistence."""
                            stored_data = st.session_state.participant_events.get(
                                selected_participant, {}
                            )
                            save_participant_events(
                                selected_participant,
                                stored_data,
                                st.session_state.data_dir,
                            )
                            show_toast(
                                f"Saved events for {selected_participant}",
                                icon="success",
                            )

                        st.button(
                            "Save Events",
                            key=f"save_{selected_participant}",
                            on_click=save_events_to_yaml,
                            help="Save all event changes for this participant",
                            type="primary",
                        )

                    with col_reset:

                        def reset_to_original():
                            """Reset participant events to original (from raw data file)."""
                            # Delete saved events YAML file (from both locations)
                            delete_participant_events(
                                selected_participant, st.session_state.data_dir
                            )
                            # Clear from session state so it reloads from original raw data
                            if (
                                selected_participant
                                in st.session_state.participant_events
                            ):
                                del st.session_state.participant_events[
                                    selected_participant
                                ]
                            # Also clear any manual events
                            if selected_participant in st.session_state.get(
                                "manual_events", {}
                            ):
                                del st.session_state.manual_events[selected_participant]
                            # Clear undo stack for this participant
                            undo_key = f"event_undo_stack_{selected_participant}"
                            if undo_key in st.session_state:
                                st.session_state[undo_key] = []
                            # Drop stale event-row widget values so the dropdowns
                            # re-initialise from the reloaded events (issue #18)
                            from rrational.gui.shared import clear_event_widget_state

                            clear_event_widget_state(selected_participant)
                            show_toast(
                                f"Reset {selected_participant} to original events from raw data",
                                icon="success",
                            )

                        # Get list of saved participants for status display
                        saved_participants = list_saved_participant_events()

                        # Reset button is ALWAYS enabled - user can always reset to original raw data
                        st.button(
                            "Reset to Original",
                            key=f"reset_{selected_participant}",
                            on_click=reset_to_original,
                            help="Discard all changes and reload original events from raw data file",
                        )

                    with col_status:
                        # Check if participant has saved events
                        if selected_participant in saved_participants:
                            st.caption("Has saved event edits")
                        else:
                            st.caption("Not yet saved")

                    # Export for Analysis section
                    st.markdown("---")
                    with st.expander("Export for Analysis", expanded=False):
                        st.caption("Export data with corrections and audit trail")

                        # Export type selection
                        export_type = st.radio(
                            "Export type",
                            [
                                "Full Recording",
                                "Selected Sections",
                                "Custom Time Range",
                            ],
                            key=f"export_type_{selected_participant}",
                            horizontal=True,
                        )

                        # Get sections for selection (must read project-local sections)
                        sections = load_sections(
                            st.session_state.get("current_project")
                        )
                        section_options = {
                            name: s.get("label", name)
                            for name, s in sections.items()
                            if s.get("start_event")
                        }

                        selected_sections = []
                        custom_start = None
                        custom_end = None
                        custom_label = ""

                        if export_type == "Selected Sections":
                            selected_sections = st.multiselect(
                                "Sections to export",
                                options=list(section_options.keys()),
                                format_func=lambda x: section_options.get(x, x),
                                key=f"export_sections_{selected_participant}",
                                help="Select one or more sections to export",
                            )
                        elif export_type == "Custom Time Range":
                            # Get recording time range for defaults
                            summary = get_summary_dict().get(selected_participant)
                            default_start = summary.first_timestamp if summary else None
                            default_end = summary.last_timestamp if summary else None

                            col_start, col_end = st.columns(2)
                            with col_start:
                                custom_start = st.text_input(
                                    "Start time (HH:MM:SS)",
                                    value=default_start.strftime("%H:%M:%S")
                                    if default_start
                                    else "09:00:00",
                                    key=f"export_start_{selected_participant}",
                                )
                            with col_end:
                                custom_end = st.text_input(
                                    "End time (HH:MM:SS)",
                                    value=default_end.strftime("%H:%M:%S")
                                    if default_end
                                    else "12:00:00",
                                    key=f"export_end_{selected_participant}",
                                )
                            custom_label = st.text_input(
                                "Segment label",
                                value="custom_selection",
                                key=f"export_label_{selected_participant}",
                                help="Name for this custom segment",
                            )

                        # Export options
                        st.markdown("**Include in export:**")
                        col_opt1, col_opt2 = st.columns(2)
                        with col_opt1:
                            include_artifacts = st.checkbox(
                                "Artifact detection",
                                value=True,
                                key=f"exp_artifacts_{selected_participant}",
                            )
                            include_manual = st.checkbox(
                                "Manual markings",
                                value=True,
                                key=f"exp_manual_{selected_participant}",
                            )
                        with col_opt2:
                            include_corrected = st.checkbox(
                                "Corrected NN intervals",
                                value=False,
                                key=f"exp_corrected_{selected_participant}",
                            )
                            include_audit = st.checkbox(
                                "Full audit trail",
                                value=True,
                                key=f"exp_audit_{selected_participant}",
                            )

                        # Export button
                        if st.button(
                            "Export (.rrational)",
                            key=f"export_btn_{selected_participant}",
                            type="primary",
                            help="Export to processed folder",
                        ):
                            from rrational.gui.rrational_export import (
                                RRationalExport,
                                RRIntervalExport,
                                SegmentDefinition,
                                ArtifactDetection,
                                ManualArtifact,
                                QualityMetrics,
                                ProcessingStep,
                                save_rrational,
                                build_export_filename,
                                get_quality_grade,
                                get_quigley_recommendation,
                            )
                            from datetime import datetime
                            # Path is already imported at module level

                            # Get data directory
                            data_dir = st.session_state.get("data_dir")
                            if not data_dir:
                                st.error("No data directory set")
                            else:
                                # Get artifact state
                                artifacts_key = f"artifacts_{selected_participant}"
                                manual_artifacts_key = (
                                    f"manual_artifacts_{selected_participant}"
                                )
                                exclusions_key = (
                                    f"artifact_exclusions_{selected_participant}"
                                )

                                artifacts_data = st.session_state.get(artifacts_key, {})
                                manual_artifacts_list = st.session_state.get(
                                    manual_artifacts_key, []
                                )
                                excluded_indices = list(
                                    st.session_state.get(exclusions_key, set())
                                )

                                # Get plot data
                                plot_data_key = f"plot_data_{selected_participant}"
                                plot_data = st.session_state.get(plot_data_key, {})
                                rr_values = plot_data.get("rr_values", [])
                                timestamps = plot_data.get("timestamps", [])

                                if not rr_values:
                                    st.error(
                                        "No RR data loaded - view participant first"
                                    )
                                else:
                                    now = datetime.now().isoformat()
                                    processed_dir = Path(data_dir).parent / "processed"

                                    # Get source info
                                    summary = get_summary_dict().get(
                                        selected_participant
                                    )
                                    source_app = (
                                        getattr(summary, "source_app", "HRV Logger")
                                        if summary
                                        else "HRV Logger"
                                    )
                                    source_paths = (
                                        getattr(summary, "rr_paths", [])
                                        if summary
                                        else []
                                    )
                                    recording_dt = (
                                        getattr(summary, "recording_datetime", None)
                                        if summary
                                        else None
                                    )
                                    if recording_dt and hasattr(
                                        recording_dt, "isoformat"
                                    ):
                                        recording_dt = recording_dt.isoformat()

                                    # Determine what to export
                                    exports_to_make = []
                                    if export_type == "Full Recording":
                                        exports_to_make.append(("full", None, None))
                                    elif export_type == "Selected Sections":
                                        for sec_name in selected_sections:
                                            exports_to_make.append(
                                                ("section", sec_name, None)
                                            )
                                    else:  # Custom Time Range
                                        exports_to_make.append(
                                            (
                                                "custom",
                                                custom_label,
                                                (custom_start, custom_end),
                                            )
                                        )

                                    export_count = 0
                                    for (
                                        exp_type,
                                        exp_name,
                                        exp_range,
                                    ) in exports_to_make:
                                        # Build RR interval exports
                                        rr_exports = []
                                        for i, (ts, rr) in enumerate(
                                            zip(timestamps, rr_values)
                                        ):
                                            ts_str = (
                                                ts.isoformat()
                                                if hasattr(ts, "isoformat")
                                                else str(ts)
                                            )
                                            rr_exports.append(
                                                RRIntervalExport(
                                                    timestamp=ts_str,
                                                    rr_ms=int(rr),
                                                    original_idx=i,
                                                )
                                            )

                                        # Build artifact detection
                                        artifact_detection = None
                                        if include_artifacts and artifacts_data:
                                            artifact_detection = ArtifactDetection(
                                                method=artifacts_data.get(
                                                    "method", "threshold"
                                                ),
                                                threshold_pct=(
                                                    artifacts_data["threshold"] * 100
                                                    if artifacts_data.get("threshold")
                                                    else None
                                                ),
                                                total=artifacts_data.get(
                                                    "total_artifacts", 0
                                                ),
                                                by_type=artifacts_data.get(
                                                    "by_type", {}
                                                ),
                                                indices=artifacts_data.get(
                                                    "artifact_indices", []
                                                ),
                                            )

                                        # Build manual artifacts
                                        manual_exports = []
                                        if include_manual:
                                            for ma in manual_artifacts_list:
                                                ts_str = ma.get("timestamp", "")
                                                if hasattr(ts_str, "isoformat"):
                                                    ts_str = ts_str.isoformat()
                                                manual_exports.append(
                                                    ManualArtifact(
                                                        original_idx=ma.get(
                                                            "original_idx", 0
                                                        ),
                                                        timestamp=ts_str,
                                                        rr_value=ma.get("rr_value", 0),
                                                        marked_at=now,
                                                    )
                                                )

                                        # Calculate final artifacts
                                        detected_indices = (
                                            set(
                                                artifacts_data.get(
                                                    "artifact_indices", []
                                                )
                                            )
                                            if include_artifacts
                                            else set()
                                        )
                                        manual_indices = (
                                            set(
                                                ma.get("original_idx", 0)
                                                for ma in manual_artifacts_list
                                            )
                                            if include_manual
                                            else set()
                                        )
                                        excluded_set = set(excluded_indices)
                                        final_artifacts = list(
                                            (detected_indices | manual_indices)
                                            - excluded_set
                                        )

                                        # Quality metrics
                                        artifact_rate = (
                                            len(final_artifacts) / len(rr_values)
                                            if rr_values
                                            else 0
                                        )
                                        quality = QualityMetrics(
                                            artifact_rate_raw=artifacts_data.get(
                                                "artifact_ratio", 0
                                            )
                                            if include_artifacts
                                            else 0,
                                            artifact_rate_final=artifact_rate,
                                            beats_after_cleaning=len(rr_values),
                                            quality_grade=get_quality_grade(
                                                artifact_rate
                                            ),
                                            quigley_recommendation=get_quigley_recommendation(
                                                artifact_rate, len(rr_values)
                                            ),
                                        )

                                        # Segment definition
                                        segment_def = SegmentDefinition(
                                            type=exp_type
                                            if exp_type != "custom"
                                            else "manual_range",
                                            section_name=exp_name
                                            if exp_type == "section"
                                            else None,
                                            time_range={
                                                "start": exp_range[0],
                                                "end": exp_range[1],
                                                "label": exp_name,
                                            }
                                            if exp_type == "custom"
                                            else None,
                                        )

                                        # Audit trail
                                        steps = []
                                        if include_audit:
                                            steps = [
                                                ProcessingStep(
                                                    step=1,
                                                    action="export_ready_for_analysis",
                                                    timestamp=now,
                                                    details=f"Exported {len(rr_values)} beats ({exp_type})",
                                                )
                                            ]

                                        # Software versions
                                        import neurokit2 as nk
                                        import sys

                                        software_versions = (
                                            {
                                                "rrational": __version__,
                                                "neurokit2": getattr(
                                                    nk, "__version__", "unknown"
                                                ),
                                                "python": sys.version.split()[0],
                                            }
                                            if include_audit
                                            else {}
                                        )

                                        # Create export
                                        export_data = RRationalExport(
                                            participant_id=selected_participant,
                                            export_timestamp=now,
                                            exported_by=f"RRational v{__version__}",
                                            source_app=source_app,
                                            source_file_paths=[
                                                str(p) for p in source_paths
                                            ],
                                            recording_datetime=recording_dt,
                                            segment=segment_def,
                                            n_beats=len(rr_exports),
                                            rr_intervals=rr_exports,
                                            artifact_detection=artifact_detection,
                                            manual_artifacts=manual_exports,
                                            excluded_detected_indices=excluded_indices
                                            if include_manual
                                            else [],
                                            final_artifact_indices=final_artifacts,
                                            include_corrected=include_corrected,
                                            quality=quality,
                                            processing_steps=steps,
                                            software_versions=software_versions,
                                        )

                                        # Save
                                        filename = build_export_filename(
                                            selected_participant, exp_name
                                        )
                                        filepath = processed_dir / filename
                                        save_rrational(export_data, filepath)
                                        export_count += 1

                                    st.success(
                                        f"Exported {export_count} file(s) to {processed_dir}"
                                    )

            # Bottom navigation buttons (duplicate for convenience)
            st.markdown("---")
            col_nav1, col_nav2, col_nav3 = st.columns([3, 1, 1])
            with col_nav1:
                st.caption(
                    f"Participant {st.session_state.current_participant_idx + 1} of {len(participant_list)}"
                )
            with col_nav2:

                def go_previous_bottom():
                    if st.session_state.current_participant_idx > 0:
                        st.session_state.current_participant_idx -= 1
                        new_participant = participant_list[
                            st.session_state.current_participant_idx
                        ]
                        st.session_state.participant_selector = new_participant
                        st.session_state._scroll_to_top = True

                st.button(
                    "Previous",
                    disabled=st.session_state.current_participant_idx == 0,
                    key="prev_btn_bottom",
                    width="stretch",
                    on_click=go_previous_bottom,
                )
            with col_nav3:

                def go_next_bottom():
                    if (
                        st.session_state.current_participant_idx
                        < len(participant_list) - 1
                    ):
                        st.session_state.current_participant_idx += 1
                        new_participant = participant_list[
                            st.session_state.current_participant_idx
                        ]
                        st.session_state.participant_selector = new_participant
                        st.session_state._scroll_to_top = True

                st.button(
                    "Next",
                    disabled=st.session_state.current_participant_idx
                    >= len(participant_list) - 1,
                    key="next_btn_bottom",
                    width="stretch",
                    on_click=go_next_bottom,
                )

    # ================== TAB: SETUP ==================
    elif selected_page == "Setup":
        _get_render_setup_tab()()

    # ================== TAB: ANALYSIS ==================
    elif selected_page == "Analysis":
        _get_render_analysis_tab()()

    # Record render time for debugging
    st.session_state.last_render_time = (_time.time() - _script_start) * 1000


if __name__ == "__main__":
    main()
