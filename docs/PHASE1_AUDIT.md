# VayuDrishti 4.0 — Phase 1: Existing Project Audit & Implementation Plan

Audited: `vayudrishti_full_1.zip` (3,726 lines, 40 source files, 352 KB). Test run: **31/31 pass** (Python 3.13, 4.9 s).

## 1. What exists (architecture)

| Layer | Tech | Files |
|---|---|---|
| API | **Starlette** (not FastAPI), ~55 REST routes, hand-written `docs/API.md` | `backend/main.py` (524 lines) |
| Auth | PBKDF2 + signed tokens, 4 roles (admin / meteorologist / disaster_manager / user), login throttling, audit log | `backend/auth.py` |
| DB | **SQLite**, 15 tables, no geospatial indexing | `backend/db.py` |
| Pipeline | observed fixes → detect → forecast → district risk → alerts → notify → relief | `backend/engine.py`, `backend/services/*` |
| Models | Ridge bootstrap ensemble (track + wind, 6–48 h) | `src/track/predict.py` |
| Frontend | Static SPA, vanilla JS + Leaflet, 9 pages, no build step | `web/` |
| Legacy | Streamlit prototype | `app/streamlit_app.py` |

## 2. Feature status against the master prompt

Legend: ✅ real & tested · 🟡 real but baseline/proxy · 🟠 stub/script, untested · ❌ absent

| Master-prompt area | Status | Notes |
|---|---|---|
| Auth, RBAC, audit log | ✅ | Solid base to extend (no rate limiting beyond login). |
| Alert workflow with human approval | ✅ | PENDING_APPROVAL → approve/cancel/override, escalation, dedupe, official precedence. Strong match to §11. |
| Notifications (test mode, consent, 6 languages) | ✅ test / 🟠 live | Twilio/SMTP need credentials. **No CAP / SACHET, no push.** |
| Data-class labelling (observed/modelled/forecast/historical/synthetic) + demo banner | ✅ | Matches §9 requirement; reuse as-is. |
| Track + wind forecast, cone, backtest vs. constant velocity | 🟡 | Ridge ensemble; leads 6/12/24/48 h only; no satellite/NWP input. Backtest ran on **synthetic** storms only, so no real skill is established. |
| District risk (5 classes, transparent score) | 🟡 | **Centroid points, 19 districts, approximate sample values.** Rain and surge are explicit proxies. |
| Relief planning (LP allocation) | ✅ | Beyond the prompt; keep. |
| Dataset upload + validation + provenance | ✅ | CSV/Excel/JSON/GeoJSON/npy. NetCDF/GRIB/GeoTIFF are *stored, not parsed*. |
| **Satellite image detection** | 🟠 | Only (a) a cold-cloud threshold on a 2-D `.npy` array, (b) `segment.py` DeepLabV3 training script that was never run. **No JPG/PNG/TIFF upload, no image pipeline.** |
| **Multi-image upload (headline feature)** | ❌ | Not started. Single `.npy` only. |
| **Temporal comparison / cloud motion** | ❌ | |
| **Image classifier (6 categories) + Grad-CAM** | ❌ | No torch installed; no labelled data. |
| **Temporal fusion model** | ❌ | |
| **Formation assessment (SST, shear, humidity…)** | ❌ | Detection is wind/pressure rules on track fixes, not formation conditions. Open-Meteo gives surface point values only. |
| IMD / INSAT / ERA5 / IMERG adapters | 🟡 | IMD = configurable feed URL; IBTrACS importer exists but **`data/raw/` is empty**. INSAT, ERA5, IMERG, NWP: none. |
| Real district polygons / GIS | ❌ | No shapely/geopandas. |
| Async background jobs / progress | ❌ | Only a refresh scheduler. |
| 14-page dashboard | 🟡 | 9 pages exist; the Upload Center, Comparison, Temporal, Formation, Live Viewer, Model-Evaluation pages are missing. |
| Docker / CI / PostgreSQL | ❌ | |

## 3. Mock / simulated / hard-coded data inventory

1. **Demo storm** `DEMO-2026-01` — `synthetic_storm(seed=7)`; labelled `synthetic_demo`; drives the replay slider.
2. **Forecast training set** — 40 synthetic storms unless IBTrACS CSV is present. Currently the case, so the Analytics page numbers mean nothing.
3. **`districts_sample.csv`** — 19 rows, approximate populations, hand-assigned `low_lying_index` ("DEMO assumption").
4. **Shelters** — seeded DEMO rows.
5. **Pressure in demo obs** — derived from wind (Atkinson-Holliday), flagged "modelled".
6. **Rain/surge exposure, landfall point** — proxies (labelled).
7. **Evacuation fractions, per-person supply needs, 6-language templates** — placeholders / machine drafts.

Positive: all of the above are labelled in code and UI. No hidden fake "AI results" were found, and the new work should keep that discipline.

## 4. Issues found that affect the upgrade

- **Python 3.13 sandbox has numpy, pandas, scipy, sklearn, PIL, OpenCV, scikit-image, tifffile, onnxruntime — but not torch, xarray/netCDF4, rasterio, geopandas, shapely, xgboost or lightgbm, and package installs are disabled here.** So in this environment I can build and test the classical image pipeline (registration, segmentation, optical flow, features), but I cannot train or run any deep-learning model or parse NetCDF/GeoTIFF. Those parts would be written but untested here.
- `forecast.make_forecast` seeds with Python `hash()` of a tuple of floats. This is stable within a process, but `PYTHONHASHSEED` can change it for ints/strings elsewhere, so reproducibility across restarts is not guaranteed. Replace with a hashlib-based seed.
- Track speed assumes a fixed 6 h between fixes (`track_metrics`: `hrs = 6.0`); wrong for irregular fixes.
- `detect_cloud` accepts only `.npy`; upload size/type checks exist in datasets but there is no magic-byte validation, decompression-bomb guard, or filename sanitisation for images.
- Starlette has no auto OpenAPI; prompt asks for "documented REST APIs". Recommend **migrating to FastAPI** (routes are plain async handlers, so the change is mechanical) once pydantic/fastapi are available.
- No background job system; image analysis needs one (see plan).
- SQLite with no spatial index; fine for pilot scale, a PostGIS swap belongs in a later phase.

## 5. Plan — keep, extend, replace

**Keep unchanged:** auth/RBAC, audit log, alert approval workflow, data_class labelling, notifications, relief, dataset provenance, existing 31 tests.
**Extend:** `ingest.py` (new adapters), `detect_track.py` (add image assessment alongside observation rules, never merged silently), `alerts.py` (consume new evidence), `web/` (add pages).
**Add (new package `backend/imaging/` + `backend/jobs.py`):**

| Phase | Deliverable | Verifiable here? |
|---|---|---|
| 2 | `POST /api/sessions`, multi-file upload (JPG/PNG/TIFF; GeoTIFF via tifffile tags; NetCDF adapter written but gated on xarray), magic-byte + size + decompression-bomb checks, metadata extraction (EXIF/GeoTIFF/filename-pattern/user-supplied), duplicate hash, validation report, preview thumbnails, new tables `analysis_sessions`, `session_images`; Upload Center page | ✅ |
| 3 | Preprocess/normalise, ECC/phase-correlation registration with a quality score, cold-cloud segmentation, optical-flow cloud-motion vectors, rotation/organisation/symmetry features (curl/vorticity of flow, spiral-band metric), change maps; Comparison + Temporal pages with playback | ✅ (synthetic images with known motion used as unit tests, labelled as such) |
| 4 | Classifier **interface + training/eval pipeline**; classical baseline (gradient-boosted/RandomForest on handcrafted features) trained only if labelled data exists. Without labelled data the system reports **"model not trained — feature-based indicators only"**, never a made-up category | 🟡 pipeline testable, no real model |
| 5 | Temporal fusion: feature-sequence GRU/attention interface, time-delta aware; honest "insufficient comparability" refusal path | 🟠 needs torch + data |
| 6 | ERA5 (CDS API), IMERG (Earthdata), IBTrACS download, IMD adapter; formation-conditions scorecard with source timestamps and freshness | 🟠 needs your credentials/network |
| 7–8 | Track model upgrade (GBM baseline, real IBTrACS), shapely/geopandas district polygons from official boundaries | 🟠 needs data + packages |
| 9 | CAP 1.2 XML generator, SACHET-compatible draft, push adapter (test mode) | ✅ (CAP generation) |
| 10–11 | Tests, load/security tests, Docker, docs | ✅ |

## 6. What I need from you to do real (not demo) work

1. **IBTrACS NI CSV** (free, public) in `data/raw/` — turns on real track training and the first honest backtest.
2. **Labelled or labellable satellite imagery.** Without it, no cyclone classifier can be honestly trained. Options: INSAT-3D/3DR IR from MOSDAC/Bhoonidhi (needs your registration), or public Himawari/GOES-style IR archives.
3. **ERA5 (CDS) and NASA Earthdata credentials** for Phase 6.
4. **Official district boundary shapefile** (e.g., Survey of India / Census) for Phase 8.
5. Decision: allow a switch from Starlette to FastAPI, and whether you can run on a machine where `pip install` works (torch, geopandas, xarray). This sandbox cannot install packages.

## 7. Phase 1 acceptance

| Item | Result |
|---|---|
| All files inspected | ✅ |
| Completed vs incomplete features | §2 |
| Mock data inventory | §3 |
| Existing models | Ridge bootstrap ensemble (track/wind) and an untrained DeepLabV3 script; no trained image model exists |
| Tests | 31 passed, 0 failed (unmodified project) |
| Code changed | None; only this report was added |
