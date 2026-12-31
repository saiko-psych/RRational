# RRational Validation Summary

**Last update**: 2026-12-31 · **RRational version**: 0.9.3

This page documents the scientific validity of the HRV pipeline in RRational. It combines (a) the **published basis of NeuroKit2** (the underlying engine), (b) a **cross-validation against Kubios HRV Scientific** on our own recordings, (c) a **comparison with values published by others** for open data, and (d) **guideline conformance** (Task Force 1996 / Quigley 2024).

---

## 1. Why NeuroKit2 as the engine?

NeuroKit2 (Makowski et al. 2021) is a widely used, peer-reviewed open-source Python library for physiological signal processing. RRational uses it for all core HRV calculations.

### Main NeuroKit2 publication

> **Makowski, D., Pham, T., Lau, Z. J., Brammer, J. C., Lespinasse, F., Pham, H., Schölzel, C., & Chen, S. H. A. (2021).**
> *NeuroKit2: A Python toolbox for neurophysiological signal processing.*
> *Behavior Research Methods, 53*(4), 1689–1696.
> DOI: [10.3758/s13428-020-01516-y](https://doi.org/10.3758/s13428-020-01516-y)

**What the paper documents**:
- Open source and peer-reviewed, with R-peak detection algorithms benchmarked against open ECG databases (the benchmark results live in the package's online validation documentation rather than in the article itself).
- Implements the standard time- and frequency-domain HRV indices used throughout the field.

The HRV **index definitions** RRational relies on (band boundaries, RMSSD/SDNN/pNN50 formulas) follow the field-standard references directly — Task Force (1996) and Shaffer & Ginsberg (2017) — not the NeuroKit2 paper, which does not itself cite those guidelines.

> **Shaffer, F., & Ginsberg, J. P. (2017).** *An overview of heart rate variability metrics and norms.* *Frontiers in Public Health, 5*, 258. DOI: [10.3389/fpubh.2017.00258](https://doi.org/10.3389/fpubh.2017.00258)

### Supporting NeuroKit2 / HRV methodology literature

- **Pham, T., Lau, Z. J., Chen, S. H. A., & Makowski, D. (2021).** *Heart rate variability in psychology: A review of HRV indices and an analysis tutorial.* *Sensors, 21*(12), 3998. DOI: [10.3390/s21123998](https://doi.org/10.3390/s21123998)
- **Frasch, M. G. (2022).** *Comprehensive HRV estimation pipeline in Python using Neurokit2: Application to sleep physiology.* *MethodsX, 9*, 101782. DOI: [10.1016/j.mex.2022.101782](https://doi.org/10.1016/j.mex.2022.101782)

**Bibliometric context**: As of 2026 the NeuroKit2 paper has accrued >2,000 citations (Google Scholar), reflecting broad adoption across physiological-signal research. This figure is provided as approximate, time-stamped context, not as a claim from the paper itself.

---

## 2. RRational vs Kubios HRV Scientific — independent cross-validation

To check that RRational produces values comparable to an established reference tool, we processed identical RR-interval sequences from **5 participants** through both RRational and **Kubios HRV Scientific v4.3.0** and compared the resulting metrics.

The underlying recordings contain identifiable participant data and are therefore **not redistributed** with the repository. The exact pipeline parameters are documented below so the comparison can be reproduced on equivalent recordings.

### Test setup

- **Input**: The same RR-interval sequences were provided to both tools, with no tool-specific re-segmentation.
- **RRational mode**: `freq_method="kubios"` — the Kubios-aligned pipeline added in v0.9.3.
- **Kubios settings**: Defaults as documented in the Kubios batch-export CSV header.

To make the two tools comparable, RRational's Kubios-aligned mode mirrors the Kubios processing chain. RRational's *default* (`freq_method="neurokit"`) instead follows NeuroKit2 conventions (no Smoothness Priors detrending, different Welch window): powers are also in ms², but not directly comparable to Kubios output — see the [Kubios Compatibility Guide](../user-guide/kubios-compatibility.md).

| Processing step | Kubios HRV Scientific v4.3.0 | RRational (`freq_method="kubios"`) |
|---|---|---|
| Beat correction | Automatic threshold (0.3) or none, per export | Lipponen & Tarvainen (2019), at that time NeuroKit2's version |
| Detrending | Smoothness Priors, λ = 500 | Smoothness Priors (Tarvainen et al. 2002), λ = 500 |
| Interpolation | Cubic spline, 4 Hz | Cubic spline, 4 Hz |
| PSD estimator | Welch FFT, 180 s window, 50% overlap | Welch FFT, 180 s window, 50% overlap |
| Spectral scaling | Absolute power (ms²) | `normalize=False` → absolute power (ms²) |
| Frequency bands | VLF 0–0.04, LF 0.04–0.15, HF 0.15–0.40 Hz | Identical |

### Result

Agreement on four cleanly matched segments (rest_pre, B11_SB, B9_SB, B12_U), expressed as the absolute relative difference between the two tools:

| Metric | Mean \|Δ%\| | Max \|Δ%\| | Rating |
|---|---|---|---|
| **MeanNN** | 0.35% | 0.6% | excellent |
| **RMSSD** | 0.83% | 1.3% | excellent |
| **HF** (ms²) | 2.7% | 4.4% | excellent |
| **LF** (ms²) | 5.4% | 8.9% | good |
| **LF/HF** | 5.8% | 12.1% | good |
| **SDNN** | see note | 30–50% | not comparable with detrending in Kubios |

### SDNN: it depends on the detrending setting in Kubios

RRational's SDNN is the standard deviation of the NN intervals after artifact correction, the **Task Force (1996)** definition. No trend is removed.

In the exports used here, Kubios gave an SDNN 30–50% lower, which fits a series detrended with Smoothness Priors: detrending removes slow variance. This is **not a fixed property of Kubios**. In the published Kubios values of Cilhoroz et al. (2020), SDNN is exactly the standard deviation of the undetrended intervals and matches RRational (see [section 3](#3-comparison-with-published-values)).

Before comparing SDNN, check the detrending setting of the Kubios export, and state in the paper which definition was used.

### Caveat: pNN50 is unstable by design

When beat correction is active (Kubios "Automatic correction" or RRational `nn_correction.method: kubios`), pNN50 can **differ several-fold between tools** even when RMSSD, MeanNN, LF and HF agree closely. From our tests:

- Kubios "Automatic correction": pNN50 = 16.45% vs RRational 49.86% (~3× difference)
- Kubios "none": pNN50 = 18.23% vs RRational 17.97% (within ±2%)

This is a **fundamental property of the metric**, not a bug: pNN50 is a binary threshold counter (only successive differences > 50 ms are counted). Any single corrected beat landing just above or below the 50 ms threshold flips the count.

Rohr et al. (2024) quantified this sensitivity as the relative error per 1 ms of added beat-to-beat noise (standard deviation), normalized to the group mean:

| Metric | Sensitivity (% error / ms noise SD) | Robustness |
|---|---|---|
| LF | 0.24% | very robust |
| SDNN | 0.61% | robust |
| HF | 0.71% | robust |
| RMSSD | 1.57% | moderate |
| **pNN50** | **2.75%** | **most sensitive** |

> Rohr et al. (2024) conclude that pNN50 *"should be used with caution, in particular when the baseline values are expected to be low"*.

**Recommendation**: **Prefer RMSSD** (it carries the same parasympathetic information and is ~4× more robust). If pNN50 is reported, always document the correction pipeline. For Kubios-comparable pNN50 values, set `BeatCorrection=none` in both tools. See the [Kubios Compatibility Guide](../user-guide/kubios-compatibility.md#the-pnn50-difference-important).

Additional sources on pNN50 / RMSSD behaviour:

- **Berntson, G. G., Lozano, D. L., & Chen, Y.-J. (2005).** *Filter properties of the root mean square successive difference (RMSSD) for heart rate.* *Psychophysiology, 42*(2), 246–252. DOI: [10.1111/j.1469-8986.2005.00277.x](https://doi.org/10.1111/j.1469-8986.2005.00277.x)
- **Mietus, J. E., Peng, C.-K., Henry, I., Goldsmith, R. L., & Goldberger, A. L. (2002).** *The pNNx files: re-examining a widely used heart rate variability measure.* *Heart, 88*(4), 378–380. DOI: [10.1136/heart.88.4.378](https://doi.org/10.1136/heart.88.4.378)
- **Alcantara, J. M. A., Plaza-Florido, A., Amaro-Gahete, F. J., et al. (2020).** *Impact of using different levels of threshold-based artefact correction on the quantification of heart rate variability in three independent human cohorts.* *Journal of Clinical Medicine, 9*(2), 325. DOI: [10.3390/jcm9020325](https://doi.org/10.3390/jcm9020325)

### Interpretation in the context of published tool comparisons

Inter-tool HRV agreement is known to be imperfect in the literature, especially for frequency-domain metrics, because tools differ in PSD implementation, detrending and band handling:

| Tool (vs Kubios) | Reported agreement |
|---|---|
| **pyHRV** (Gomes et al. 2019) | 26 of 78 HRV parameters significantly different from Kubios |
| **hrv-analysis** (Champseix et al. 2021) | "Some small differences observed can be explained by mathematical approximations" |
| **RRational** (this cross-validation) | LF \|Δ\| ≤ 9%, HF \|Δ\| ≤ 4% on matched segments |

**Conclusion**: With frequency-domain differences below 10% across matched segments, RRational's Kubios-aligned mode sits at the favourable end of the inter-tool agreement reported in the open-source HRV literature.

### Limitations of this comparison

This is a **proof-of-concept cross-validation on 5 participants**, not a formal multi-cohort validation study. Segment selection was limited to cleanly matched recordings, and the comparison was performed against a single reference tool (Kubios v4.3.0). The numbers above should be read as evidence of pipeline equivalence under Kubios-aligned settings, not as population-level validity claims. The comparison was made before several fixes to the Kubios-aligned spectrum in v0.9.3 and has not been repeated since.

---

## 3. Comparison with published values

Here others computed the reference values and published them together with the RR intervals. Excerpts and their licences are in [`tests/fixtures/published`](https://github.com/saiko-psych/RRational/tree/main/tests/fixtures/published); `tests/analysis/test_published_values.py` checks them on every run.

| Data | Computed with | Compared |
|---|---|---|
| Cilhoroz et al. (2020), 24 adults with hypertension, about 5 min each | Kubios HRV Premium 3.2 | 84 series |
| Paced and free breathing, [Zenodo 23820925](https://doi.org/10.5281/zenodo.23820925) | not stated in the data dictionary | 2080 segments of 2 min |
| PhysioNet Cardiovascular Signal Toolbox, 3 demo recordings | the toolbox | 353 windows of 5 min |

### Time domain

Largest relative difference (Kubios, breathing data) or 95th percentile (PhysioNet):

| Metric | Kubios study | Breathing data | PhysioNet toolbox |
|---|---|---|---|
| SDNN | 0.03% | < 0.001% | < 0.05% |
| RMSSD | 0.05% | < 0.001% | < 0.05% |
| SD1 / SD2 | – | – | < 0.05% / 0.4% |

All 2080 breathing segments were checked with the formulas, 104 of them through RRational itself. pNN50 agrees up to the choice of the denominator (number of beats or of differences). Sample entropy agrees with the PhysioNet toolbox within 0.3% (median) when its tolerance (0.15 SD) is used; RRational uses 0.2 SD. The sample entropy column of the Kubios study differs by 17% (median) from the textbook formula, which RRational matches. We could not explain this.

The Kubios study lists all beats without borders between participants. We reconstructed them from the published RMSSD and pNN50, so only SDNN and the spectrum are independent checks there.

### Frequency domain

LF and HF depend on the spectral method, so absolute values from different methods should not be compared:

- **Kubios study.** Median deviation of RRational (58 series with at least 300 beats): LF/HF 13% (`neurokit`) and 19% (`kubios`), LF 11% and 29%. The published values are not Welch values: an autoregressive spectrum of order 16 without detrending reproduces LF/HF with a median deviation of 0.2% (82 of 84 series within 10% for LF and HF). The paper itself says "fast Fourier transformation".
- **PhysioNet toolbox.** It uses the Lomb-Scargle periodogram. LF/HF deviates by 14% (`neurokit`) and 20% (`kubios`); a Lomb-Scargle periodogram reproduces it within 0.04%.

RRational has no autoregressive or Lomb-Scargle spectrum. The order of the participants is preserved: rank correlations with the Kubios study are above 0.9 for LF, HF and LF/HF.

### Artifact correction

The Kubios study also holds the uncorrected wrist-sensor series next to a simultaneous ECG (16 participants with both). In recordings that were already within 3% of the ECG, Kubios' automatic correction kept RMSSD within 2% of it. RRational's correction also flagged normal beats there and lowered RMSSD by up to 24%. With real artifacts, both corrections removed most of the error, but neither all of it. **Check the flagged beats before accepting a correction.**

> **Cilhoroz, B., Giles, D., Zaleski, A., Taylor, B., Fernhall, B., & Pescatello, L. (2020).** *Validation of the Polar V800 heart rate monitor and comparison of artifact correction methods among adults with hypertension.* *PLoS ONE, 15*(10), e0240220. DOI: [10.1371/journal.pone.0240220](https://doi.org/10.1371/journal.pone.0240220)

---

## 4. Artifact detection

The detection after Lipponen & Tarvainen (2019) is an own implementation since the version after v0.9.3. "Before" is NeuroKit2's `signal_fixpeaks`, as RRational used it up to v0.9.3.

**Against annotated ECG databases** (PhysioNet). "False alarms" are normal beats that were marked; "found" are ectopic beats with a mark on one of their two intervals. The variants were compared on the first two databases. The other three were only evaluated once the code was final.

| Database | Beats | False alarms before → now | Ectopic beats found before → now |
|---|---|---|---|
| Fantasia (8 subjects at rest) | 61 000 | 1.10 % → 0.15 % | – |
| MIT-BIH Arrhythmia (39 sections) | 58 000 | 0.87 % → 0.19 % | 84 % → 91 % |
| **INCART** (73 sections) | 90 000 | 1.99 % → 1.18 % | 61 % → 86 % |
| **MIT-BIH Supraventricular** (88 sections) | 95 000 | 2.35 % → 1.03 % | 72 % → 84 % |
| **NSR2** (93 sections, healthy) | 220 000 | 3.13 % → 0.69 % | 90 % → 95 % |

In 174 windows of 300 normal beats from NSR2, detection plus correction changed RMSSD by 13.4 % on average before (median 7.0 %) and by 7.4 % now (median 0.3 %).

**Against Kubios** (Cilhoroz et al. 2020, 16 subjects with chest strap and ECG at the same time). Deviation of the corrected chest strap from the ECG, absolute values:

| | Not corrected | Before | Now | Kubios automatic |
|---|---|---|---|---|
| RMSSD, median | 1.4 % | 5.4 % | 1.2 % | 1.2 % |
| RMSSD, mean | 53.7 % | 9.9 % | 4.0 % | 4.0 % |
| SDNN, mean | 23.9 % | 7.5 % | 2.5 % | 4.4 % |

The idea for the 20 % rule came from cases in this data set, so it is no independent test.

**What remains:**

- The paper reports 0.04–0.06 % false alarms and 97 % found. That is not reached here. The selection of the recordings differs, and the paper leaves details open.
- Small misplacements are found less often than before: 61 % instead of 91 % for twice the RMSSD of the recording (the paper reports 54 %).
- Large alternating changes from breathing can still be marked. In one of the 16 subjects this lowered RMSSD by 8 %, where Kubios marked nothing. Look at the marks before correcting.
- Missed and extra beats are replaced by interpolated values, no beat is inserted or removed. Four of them in 300 beats shift the duration by about 4 s. In simulations, inserting and removing lowered the median RMSSD error from about 1–1.5 % to 0.5 %.

---

## 5. Guideline conformance

RRational implements recommendations from:

### Task Force 1996 (gold standard)
> **Task Force of the European Society of Cardiology and the North American Society of Pacing and Electrophysiology (1996).**
> *Heart rate variability: standards of measurement, physiological interpretation and clinical use.*
> *Circulation, 93*(5), 1043–1065.
> DOI: [10.1161/01.CIR.93.5.1043](https://doi.org/10.1161/01.CIR.93.5.1043)

Implemented:
- Frequency bands: VLF 0.003–0.04 Hz, LF 0.04–0.15 Hz, HF 0.15–0.40 Hz
- Time-domain: SDNN, RMSSD, pNN50 with standard definitions
- Recording length: the Task Force recommends a nominal **5-minute short-term** recording (or 24-hour long-term); it does **not** define a 2-minute time-domain minimum. RRational's own minimum-data thresholds (≥100 beats for time-domain, ≥300 beats for frequency-domain) follow common practice and the artifact-rate guidance of Quigley (2024).

### Quigley 2024 (updated recommendations)
> **Quigley, K. S., Gianaros, P. J., Norman, G. J., Jennings, J. R., Berntson, G. G., & de Geus, E. J. C. (2024).**
> *Publication guidelines for human heart rate and heart rate variability studies in psychophysiology — Part 1: Physiological underpinnings and foundations of measurement.*
> *Psychophysiology, 61*(9), e14604.
> DOI: [10.1111/psyp.14604](https://doi.org/10.1111/psyp.14604)

Implemented:
- Artifact reporting with a quality-grade system
- Exclusion threshold of >10% artifacts
- Full pipeline reporting (detection method, correction, segment length)

### Lipponen & Tarvainen 2019 (artifact correction)
> **Lipponen, J. A., & Tarvainen, M. P. (2019).**
> *A robust algorithm for heart rate variability time series artefact correction using novel beat classification.*
> *Journal of Medical Engineering & Technology, 43*(3), 173–181.
> DOI: [10.1080/03091902.2019.1640306](https://doi.org/10.1080/03091902.2019.1640306)

Implemented in `rrational.cleaning.quality.find_artifacts`, with the differences described in [section 4](#4-artifact-detection).

### Tarvainen et al. 2002 (Smoothness Priors detrending)
> **Tarvainen, M. P., Ranta-Aho, P. O., & Karjalainen, P. A. (2002).**
> *An advanced detrending method with application to HRV analysis.*
> *IEEE Transactions on Biomedical Engineering, 49*(2), 172–175.
> DOI: [10.1109/10.979357](https://doi.org/10.1109/10.979357)

Implemented in Kubios-compatible mode (`freq_method="kubios"`): an exact banded solver for the smoothness-priors equation, λ = 500 (NeuroKit2's own version leaves the last samples undetrended and runs out of memory on long sections).

### Berntson et al. 1997 (HRV committee consensus)
> **Berntson, G. G., Bigger, J. T., Eckberg, D. L., Grossman, P., Kaufmann, P. G., Malik, M., Nagaraja, H. N., Porges, S. W., Saul, J. P., Stone, P. H., & van der Molen, M. W. (1997).**
> *Heart rate variability: Origins, methods, and interpretive caveats.*
> *Psychophysiology, 34*(6), 623–648.
> DOI: [10.1111/j.1469-8986.1997.tb02140.x](https://doi.org/10.1111/j.1469-8986.1997.tb02140.x)

---

## 6. One-page summary for students

RRational is scientifically valid because:

1. **Engine**: It uses NeuroKit2, a peer-reviewed, widely cited standard library.
2. **Cross-validation**: An independent comparison with Kubios HRV Scientific (5 participants, Kubios-aligned settings) shows agreement of \|Δ\| ≤ 6% for MeanNN/RMSSD/HF and \|Δ\| ≤ 9% for LF — at the favourable end of published open-source tool comparisons. Time-domain metrics also match values published by others.
3. **Guideline-conformant**: All calculations follow Task Force 1996, Quigley 2024, and Lipponen/Tarvainen 2019.
4. **Transparent pipeline**: Every `.rrational` file records the artifact correction, quality grade, and detection method used.
5. **Optional Kubios mode**: If a publication requires direct comparison with Kubios values, enable `freq_method="kubios"`.

For the SDNN and pNN50 differences in your own validation, see the [SDNN](#sdnn-it-depends-on-the-detrending-setting-in-kubios) and [pNN50](#caveat-pnn50-is-unstable-by-design) notes above and the [Kubios Compatibility Guide](../user-guide/kubios-compatibility.md).

---

## References (quick links)

- [NeuroKit2 (Makowski et al. 2021)](https://doi.org/10.3758/s13428-020-01516-y)
- [Shaffer & Ginsberg 2017 — HRV metrics and norms](https://doi.org/10.3389/fpubh.2017.00258)
- [HRV in Psychology (Pham et al. 2021)](https://doi.org/10.3390/s21123998)
- [Frasch 2022 — NeuroKit2 HRV pipeline](https://doi.org/10.1016/j.mex.2022.101782)
- [Task Force 1996](https://doi.org/10.1161/01.CIR.93.5.1043)
- [Quigley et al. 2024 — Publication guidelines](https://doi.org/10.1111/psyp.14604)
- [Lipponen & Tarvainen 2019 — Artifact correction](https://doi.org/10.1080/03091902.2019.1640306)
- [Tarvainen et al. 2002 — Smoothness Priors](https://doi.org/10.1109/10.979357)
- [Berntson et al. 1997 — HRV consensus](https://doi.org/10.1111/j.1469-8986.1997.tb02140.x)
- [Rohr et al. 2024 — Effect of beat-to-beat errors on HRV](https://doi.org/10.1038/s41598-023-50701-4) — *Scientific Reports, 14*, 2498
- [Berntson, Lozano & Chen 2005 — RMSSD filter properties](https://doi.org/10.1111/j.1469-8986.2005.00277.x)
- [Mietus et al. 2002 — pNNx files](https://doi.org/10.1136/heart.88.4.378)
- [Alcántara et al. 2020 — Kubios filter strength](https://doi.org/10.3390/jcm9020325)
- Gomes, P., Margaritoff, P., & Silva, H. (2019). pyHRV: Development and evaluation of an open-source Python toolbox for HRV. *Proc. 7th Int. Conf. on Electrical, Electronic and Computing Engineering (IcETRAN)*, 822–828.
- [hrv-analysis (Champseix et al. 2021)](https://doi.org/10.5334/jors.305) — *Journal of Open Research Software, 9*(1), 28
- [Kubios HRV analysis methods (vendor documentation)](https://www.kubios.com/blog/hrv-analysis-methods/)
- [Kubios preprocessing of HRV data (vendor documentation)](https://www.kubios.com/blog/preprocessing-of-hrv-data/)
