# Inspector Tutorials

Six short lessons take one recording from the raw file to its HRV values. They
build on each other and take about 15 minutes.

## Practice recording

Save both files in the same folder:

- [2025-03-19_RR_0001DEMO.csv](../assets/tutorial/2025-03-19_RR_0001DEMO.csv){ download="2025-03-19_RR_0001DEMO.csv" } (RR intervals)
- [2025-03-19_Events_0001DEMO.csv](../assets/tutorial/2025-03-19_Events_0001DEMO.csv){ download="2025-03-19_Events_0001DEMO.csv" } (event markers)

The recording is **simulated**: 15 minutes with rest, music and rest. It contains
two missed beats, two extra beats, three premature beats and half a minute of
movement noise. Because the errors were added on purpose, you can compare your
result with the true values at the end.

Start the Inspector ([installation](../getting-started/inspector.md)) and open the
RR file with `File → Open recording…` (`Ctrl+O`). The events file next to it is
loaded with it.

![Inspector window with the practice recording after all lessons](../assets/tutorial/overview.png)

The window after lesson 5. **Left:** recordings and their sections. **Middle:** the
tachogram, one point per RR interval, with the whole recording in the strip above.
**Right:** the preprocessing steps and details of the recording.

---

## 1. Move around in the recording

![Zooming into a missed beat and moving with the arrow keys](../assets/tutorial/1-navigate.gif)

1. Click once into the plot, so that it receives the keys.
2. Turn the mouse wheel to zoom in on the high spike at 10:01:41.
3. Move the pointer onto the spike. The box in the corner shows time, RR interval
   and heart rate. The interval is twice as long as its neighbours: a missed beat.
4. Move on with `←` and `→`. `1` shows the last minute, `3` or `R` the whole
   recording.

---

## 2. Divide the recording into sections

HRV values are calculated per section. A CSV file opens as one single section.

![Splitting the recording at the events and renaming the parts](../assets/tutorial/2-sections.gif)

1. Tick **Section edit mode**.
2. Right-click between `rest_pre_end` and `music_start` and choose **Split here…**.
3. Do the same between `music_end` and `rest_post_start`.
4. Right-click each part, choose **Rename section…** and enter `rest_pre`, `music`
   and `rest_post`.
5. Untick **Section edit mode**.

The dashed lines are the events from the second file. You can also drag the edges of
a section. **Reset sections** brings back the original.

!!! note
    Sections defined in the **Setup** tab are not applied to a CSV file
    automatically. Divide sections **before** you detect artifacts: after a change you
    have to run the detection again to get corrected values.

---

## 3. Exclude a noisy stretch

Correction only makes sense for single beats. Leave out longer noise.

![Marking the movement noise as an exclusion zone](../assets/tutorial/3-exclude.gif)

1. Tick **Exclusion mode (drag-select)** or press `E`.
2. Drag over the noise around 10:08.
3. Untick the mode again.

The zone appears in the table. **Edit** changes its times and reason, **X** removes
it. Beats inside are not used in the analysis.

---

## 4. Detect and correct artifacts

![Detecting artifacts and switching to corrected values](../assets/tutorial/4-artifacts.gif)

1. Click **Detect artifacts**. Red dots mark the beats found, and the panel shows
   their share and a quality grade.
2. Zoom in on a marked beat.
3. Tick **Use corrected RR values**. Marked beats are replaced by values
   interpolated from their neighbours. Untick it to compare.

The analysis uses the corrected values only while the box is ticked.

---

## 5. Check the marked beats

The detection is not perfect: it can mark a normal beat, for example when breathing
changes the heart rate strongly, and it can miss a small error. Look at every mark
before you accept the correction.

![Looking at a mark, removing it and undoing the click](../assets/tutorial/5-review.gif)

1. Zoom in on the marks at 10:00:50. One interval is too short, the next too long:
   a premature beat with its pause. Both marks are right.
2. To practise, tick **Manual mark mode** and click the upper one. The red dot becomes
   a hollow grey ring: the beat would be kept as it is. `Ctrl+Z` brings the mark back.
3. Clicking an unmarked beat marks it as an artifact.
4. Untick **Manual mark mode** and tick **Use corrected RR values**.

In this recording all marks outside the excluded stretch are right. At 10:10:05, where
the heart rate changes after the music, there is no mark: a quick change is no error.

---

## 6. Calculate and save

![Calculating HRV metrics for two sections](../assets/tutorial/6-analysis.gif)

1. Open the **Analysis** tab and click **Compute HRV metrics**.
2. Choose another **Section** and calculate again.
3. **Metrics preset** offers more metrics. **Export analysis report…** saves the
   results.

Compare your values with the truth, calculated from the simulation without the added
errors:

| Section | RMSSD without correction | RMSSD after lessons 3–5 | True RMSSD |
|---|---|---|---|
| `rest_pre` | 89.2 ms | 35.9 ms | 36.1 ms |
| `music` | – | 17.3 ms | 17.4 ms |

Your numbers can differ slightly, depending on where you split. If `music` ends a second
too late, it contains the change of the heart rate and its RMSSD rises to about 19 ms. Three errors in
five minutes were enough to more than double the RMSSD of `rest_pre`. Real recordings do not
come with a true value, which is why lesson 5 matters.

To keep your work, go back to **Browse**, click **Save as .rrational v2…**, enter the
participant ID and choose a file. It holds the sections, the exclusion and the
corrected values, and both the Inspector and the Streamlit app can read it.

---

## Where to next

- [Inspector Workflows](inspector-workflows.md): several recordings, group comparison
- [Keyboard Shortcuts](inspector-keyboard-shortcuts.md)
- [Recommended Workflow](../science/recommended-workflow.md): which settings to report
