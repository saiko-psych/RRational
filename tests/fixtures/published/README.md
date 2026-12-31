# RR intervals with published HRV values

Small excerpts of open data, used by `tests/analysis/test_published_values.py`.
Each entry holds the RR intervals (ms) and the values published for them.

| File | Source | Computed with | Licence |
|------|--------|---------------|---------|
| `cilhoroz2020_kubios.json` | Cilhoroz et al. (2020), PLoS ONE 15(10): e0240220, [doi](https://doi.org/10.1371/journal.pone.0240220), S2 and S5 files; ECG series | Kubios HRV Premium 3.2 | CC BY 4.0 |
| `breathing_zenodo23820925.json` | "A dataset of heart rate variability and respiratory activity during paced and free breathing", [doi](https://doi.org/10.5281/zenodo.23820925); every 52nd of 2080 two-minute segments | not stated in the data dictionary | CC BY 4.0 |
| `physionet_toolbox.json` | [PhysioNet Cardiovascular Signal Toolbox](https://github.com/cliffordlab/PhysioNet-Cardiovascular-Signal-Toolbox), demo recordings nsr001, nsr004, nsr009 and `NSR_HRV_allwindows_allpatients.csv`; 30 five-minute windows | the toolbox itself (LF/HF: Lomb-Scargle) | BSD 3-Clause, Copyright (c) 2021, Clifford Lab, All rights reserved |

Changes made to the data:

- **Cilhoroz**: the file lists the beats of all participants in one column, without
  borders. The borders were reconstructed by searching for the segment whose RMSSD
  and pNN50 match the published ones. SDNN was not used in the search, so its
  agreement is an independent check. 22 of 25 ECG series were identified uniquely.
- **PhysioNet**: only windows without excluded beats, where the mean NN equals the
  published one. The toolbox read the 128 Hz recordings as 125 Hz, so all
  intervals are 2.4 % too long; they are kept that way to match its output.

BSD 3-Clause conditions for `physionet_toolbox.json`: see the
[licence text](https://github.com/cliffordlab/PhysioNet-Cardiovascular-Signal-Toolbox/blob/master/LICENSE),
reproduced in `LICENSE-physionet-toolbox.txt`.
