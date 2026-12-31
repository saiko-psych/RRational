# Inspector BIDS-physio + PRISM Studio Export Workflow

RRational supports two complementary standards for sharing cardiac
recordings beyond the inspector:

- **BIDS-physio** — the Brain Imaging Data Structure specification
  for physiological recordings, the de-facto standard for
  multi-modal (EEG / fMRI + cardiac) study packaging.
- **PRISM Studio biometrics** — a single-row summary-metrics format
  used by the PRISM Studio framework for psychological-research
  workflows.

Both exporters live under the **Tools** menu and operate on the
active recording (the dataset currently shown in the Participant
tab).

---

## Exporting to BIDS-physio

### Step-by-step

1. Load a recording into the inspector (see
   [Inspector Workflows](inspector-workflows.md)).
2. Open the **Tools** menu and choose
   *Export to BIDS-physio…*.
3. In the dialog:
   - **Participant** (`sub-<id>`) — required; suggested from the
     participant ID in the file name.
   - **Session** (`ses-<id>`) — optional, leave empty for
     single-session studies.
   - **Task** (`task-<name>`) — required, defaults to `rest`.
   - **Include recording date, experimenter and notes** — off by
     default, see below.
4. Click **OK** and choose the dataset folder. This can be a new
   folder, an existing BIDS dataset or any folder inside one.

### Output

```text
dataset_description.json      (only if missing)
participants.tsv              (the participant is added if missing)
sub-<pid>/[ses-<ses>/]beh/
    sub-<pid>[_ses-<ses>]_task-<task>_recording-cardiac_physio.tsv.gz
    sub-<pid>[_ses-<ses>]_task-<task>_recording-cardiac_physio.json
```

The `.tsv.gz` has one row per beat and two columns: `timestamp`
(seconds since the first beat) and `cardiac` (RR interval in ms).

The export holds the **RR intervals as recorded**. Exclusion zones,
artifact corrections, sections and events are not part of it; they stay
in your project and in the `.rrational` export.

If you combine the export with EEG or fMRI data, move the two files into
the folder of that data (`eeg/`, `func/`) and set `StartTime` to the
start of the RR recording relative to it, in seconds.

### Sidecar fields

- `SamplingFrequency` — the mean beat rate in Hz. BIDS expects evenly
  sampled signals and requires this field; RR intervals are not evenly
  spaced, so use the `timestamp` column for the beat times.
- `StartTime` — `0`, the start of the recording itself.
- `Columns` — `["timestamp", "cardiac"]`.
- `TaskName`, `PhysioType`, and `Manufacturer` when known.

With *Include recording date, experimenter and notes* switched on, the
sidecar also holds `RecordingStart` (date and time of the first beat,
UTC), `Experimenter` and `TaskDescription`. Leave it off for data you
share with others.

### Re-importing your own BIDS export

Use **File → Open recording…** and pick the `.tsv.gz`, or
**File → Open folder…** and pick the dataset folder. Beat times come from
the `timestamp` column, so gaps in the recording survive. Without
`RecordingStart` the date shown is that of the file.

---

## PRISM Studio biometrics — for psych research

The PRISM Studio framework expects HRV summary metrics rather than
the full time-series. To export:

1. Open **Tools → Export to PRISM biometrics…**.
2. Choose the **section** to analyse, the participant, the session and
   the task (suggested from the section name).
3. Choose the dataset folder. RRational writes into
   `sub-<pid>/[ses-<ses>/]biometrics/`:
   - A single-row `.tsv` with `n_beats`, `duration_s`, `mean_hr_bpm`,
     `mean_nn_ms`, `sdnn_ms`, `rmssd_ms`, `pnn50_pct`, `lf_ms2`,
     `hf_ms2`, `lf_hf_ratio`, `sd1_ms` and `sd2_ms`.
   - A matching `.json` sidecar with the blocks `Technical`, `Study` and
     `Metadata` and a description of every column.

The metrics are those of the Analysis tab for this section: beats in
exclusion zones are left out, corrected values are used if *Use corrected
RR values* is on, and the frequency method and windows are those set in the
Analysis tab. `Study.Description` in the sidecar records these choices.

To export several sections, repeat the export with a different task for
each. The time-series itself is not part of the PRISM export; use the
BIDS-physio export alongside.

---

## See also

- [Inspector Feature Reference](inspector-features.md) — menu
  layout and all available actions.
- [Inspector Workflows](inspector-workflows.md) — end-to-end
  analysis recipes.
- [Inspector Recipe Replay](inspector-recipe-replay.md) — capture
  the export step as a reproducible Python script.
