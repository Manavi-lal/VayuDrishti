# Real-data track & intensity model (IBTrACS North Indian Ocean)

Data: IBTrACS v04r01 NI CSV (sha256 `34b6a7ead2fb30c2...`). 201 usable storms (seasons 1982-2025, 6-hourly, North Indian Ocean only).
Wind priority: IMD New Delhi -> WMO -> US 1-min x 0.93 (flagged). Gaps > 12 h split storms; the longest unbroken run is used.

## Protocol (no leakage)
- Development = seasons 1982-2017: model type chosen by **season-blocked 5-fold CV** (selected: `ridge_a10`).
- Test = seasons 2018-2025 (43 storms, 557 forecast cases): evaluated **once**.
- Uncertainty cone / ensemble = out-of-fold residual trajectories (empirical).
- A lead is displayed only if it beats the best constant-velocity baseline with a storm-cluster bootstrap 95% CI excluding zero. Intensity likewise vs persistence.

## Held-out results (test seasons)
| Lead | Track error km (95% CI) | Const.-velocity km | Skill | 90% cone / share of test cases inside | Wind MAE kt: model vs persistence |
|---|---|---|---|---|---|
| +6 h | 28 (26-31) | 31 | 9.6% | 55 km / 91% | 3.3 vs 3.4 |
| +12 h | 56 (51-62) | 64 | 12.0% | 113 km / 94% | 5.5 vs 6.5 |
| +24 h | 119 (107-133) | 143 | 16.5% | 240 km / 94% | 9.9 vs 12.7 |
| +48 h | 258 (231-287) | 332 | 22.4% | 546 km / 96% | 16.3 vs 22.0 |
| +72 h | 414 (371-464) | 560 | 26.1% | 910 km / 96% | 19.2 vs 26.3 |

Validated track leads: [6, 12, 18, 24, 30, 36, 42, 48, 54, 60, 66, 72]. Validated intensity leads: [12, 18, 24, 30, 36, 42, 48, 54, 60, 66, 72] (no skill at +6 h).

## Reality check
IMD RSMC New Delhi verification (2019-23 average): track 72 / 112 / 156 km and wind error 7 / 10 / 14 kt at 24 / 48 / 72 h
([Annual Verification 2024](https://rsmcnewdelhi.imd.gov.in/uploads/Annual_Veri_2024.pdf); values read via an automated summary - confirm against the PDF).
The statistical model beats naive extrapolation but is **about 1.6-2.7x less accurate than the official forecast**; samples are not like-for-like
(IMD verifies named storms with NWP; this test mixes depressions and uses revised best-track inputs). It is therefore an
independent *experimental* estimate, never a replacement. Closing the gap needs NWP/ERA5 inputs and satellite features (Phases 3-6).

## Reproduce
`python -m src.track.train` (needs `data/raw/ibtracs.NI.list.v04r01.csv`; ~30 s). Writes `data/processed/models/track_model.joblib`
(trusted local pickle - never load files you did not create) and `track_metrics.json`. Admin -> *Import IBTrACS & retrain* does the same from the UI.

## Known limitations
- Small sample (about 200 storms): intervals are wide; leads are enabled only when the CI excludes zero.
- Best-track inputs are revised after the season; operational fixes are noisier.
- No NWP, SST, shear or satellite inputs yet (Phases 3-6).
- Not compared with IMD official forecasts: obtain IMD forecast verification before any claim of parity.
- Risk, landfall and alerts still use the first 48 h of the ensemble; 72 h is shown as a forecast only.
- District risk is still centroid-based on 19 sample districts (needs official boundaries).
