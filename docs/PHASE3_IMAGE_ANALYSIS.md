# Phase 3 — Image processing, comparison and temporal analysis

**Status: working, tested on SYNTHETIC images only. Not validated on real cyclone imagery. No trained model.**

## What it does
Upload 1–8 images of the same region (Upload page) -> fix any validation items -> **Run analysis** (background job, progress bar).
Results appear in **Image Comparison** (side-by-side, playback, zoom/pan, layer toggles: image, masks, detected clusters, change vs previous)
and **Temporal Analysis** (area / deep-convection / spiral coherence / axisymmetry charts, indicator table, apparent movement,
rotation evidence, development assessment, findings, missing evidence, next-observation suggestion, limitations).

## Method (classical image analysis)
Common "cloudiness" field (calibrated BT if available, otherwise relative brightness - labelled) -> geographic alignment by coordinates
(never by content) -> threshold segmentation -> connected convective clusters -> Farneback optical flow with measured reliability ->
gradient-orientation spiral analysis (coherence, spiral offset, hemisphere-aware handedness) -> axisymmetry -> eye-like candidate ->
trend regression with standard errors (significance only for n >= 4) -> net-vote development assessment.

## Honest limits
- Thresholds/rules in `analysis.HEUR` are engineering heuristics; **unvalidated on real INSAT data** (MOSDAC access pending).
- No classifier or temporal model is trained (Phases 4/5). No cyclone category, intensity or landfall is output.
- Cloud motion is apparent motion, not wind; flow magnitude (circulation) is not quantitative (aperture problem).
- A round convective blob can score high on symmetry/coherence; "possible rotating pattern" needs spiral structure + cyclonic apparent motion + persistence.
- `evidence_consistency` is the share of agreeing indicators x image quality: NOT a probability.
- Output is decision support for a meteorologist, never an official warning.

## API
`POST /api/sessions/{sid}/analyze` (202; 409 + validation report if images not ready; meteorologist role)
`GET /api/sessions/{sid}/analyses` · `GET .../analyses/{rid}` · `GET .../analyses/{rid}/artifact/{base|mask|marks|change}_{n}.png`
Unfinished jobs are marked FAILED after a server restart. Deleting a session removes its analyses and files.

## Tests
`python3 -m pytest tests -q` -> 124 passed (33 engine tests on synthetic ground truth, 7 live-API tests).

## Crop and unsuitable inputs (added)
- **Crop:** in "Enter / correct metadata" use *Detect margins automatically* (finds black/white frames, header text strip, legend bar),
  check the preview, edit x0/y0/x1/y1 if needed, Save. The crop is applied in memory; the original file is never modified.
  Lat/lon bounds you enter must describe the CROPPED area. Map lines and text inside the picture are not removed.
- **Pseudocolour images** (colour-enhanced palettes, e.g. NOAA-21 M15 quicklooks): luminance is not monotonic with cloud-top
  temperature, so structure indicators are invalid. The analysis flags this (`input_invalid`), withholds interpretation and
  shows a red banner. Use grey-scale IR or calibrated data. Decoding the palette from the colour bar is not implemented yet.

## Cyclone Report (image -> official record -> forecast -> risk -> alert drafts -> PDF)
Page **Cyclone Report**: pick the analysed image, confirm the centre lat/lon (and optionally the wind printed on the image, kept as
"source-provided reference"), find the matching IBTrACS record (within 3 h and 400 km), then *Generate full report*.
- Intensity/category come from the OFFICIAL best-track record, not from the picture.
- The forecast (6-72 h, cone, wind range) is the app's EXPERIMENTAL model, run only on track history up to the image time (no look-ahead).
  "What actually happened next" is displayed separately for evaluation only.
- District risk with the score breakdown, landfall proxy, alert DRAFTS with lead times (never stored or sent), PDF export.
- Needs `data/raw/ibtracs.NI.list.v04r01.csv` (included). Live cyclones are not in a historical file: for a live event the same chain
  needs a live official feed (IMD/JTWC) which is not configured yet.
API: `GET /api/sessions/{sid}/analyses/{rid}/matches`, `POST /api/assessments`, `POST /api/assessments/pdf`.
