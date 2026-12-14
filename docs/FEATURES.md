# Feature checklist (honest status)

Legend: **Tested** = covered by the automated suite (`python -m pytest tests`, 31 tests) or by the headless UI check run during the build.

## Implemented AND tested
- Backend API starts; SQLite schema; seeding; security headers; JSON error handling
- Auth (PBKDF2 + signed tokens), RBAC (admin / meteorologist / disaster_manager / user), login throttling, audit log
- Observation model with source/time/units/quality/retrieved_at/data_class; labelled synthetic demo storm + banner
- Rule-based detection with confidence, evidence, missing-variable reporting; IMD wind-band classification (unofficial)
- Tracking: origin, current, direction, speed, distance travelled, wind/pressure change, history
- Forecast to +6/12/24/48 h with ensemble uncertainty cone; reproducible; temporal backtest vs constant-velocity baseline (computed, never hard-coded)
- District risk (5 classes), transparent breakdown, configurable weights/thresholds, current vs forecast risk
- Location risk by GPS coordinates or manual district/lat-lon (not stored)
- Alert engine: generate, escalate/de-escalate, expire, de-duplicate, history, approve/cancel/override, OFFICIAL precedence
- Notifications (TEST mode): consent required, 6-language templates, de-duplication, delivery log without PII, retry logic
- Relief planning: priorities, shelter gaps, LP supply allocation, supply limits respected
- Dataset upload: CSV/Excel/JSON/GeoJSON/.npy validation (coordinates, timestamps, missing, duplicates), provenance (SHA-256), import as track
- Experimental cold-cloud detector on IR arrays (unit + endpoint tested)
- All 9 UI pages load without JavaScript errors (headless Chromium); map drawing code exercised with a stubbed Leaflet

## Real-data track & intensity model (implemented AND tested; see docs/REAL_DATA_MODEL.md)
- IBTrACS NI loader (IMD-first winds, North Indian Ocean only, 6-h contiguous tracks); 201 storms; season-blocked CV + held-out 2018+ test
- Ridge/GBM/blend corrections to a constant-velocity baseline, leads 6-72 h; empirical cone from out-of-fold error trajectories
- Leads and intensity shown ONLY when they beat baselines with storm-cluster bootstrap CIs excluding zero; model registry table + `/api/models`
- Honest status: clearly less accurate than official IMD forecasts (about 1.6-2.7x larger track error); labelled EXPERIMENTAL everywhere

## Phase 2 - Multi-image upload (implemented AND tested, 40 new tests + headless-browser check)
- 1-8 images per session (configurable); JPG / PNG / TIFF / GeoTIFF; drag-drop, progress bar, previews, remove
- Magic-byte format detection, size + pixel limits (decompression-bomb guard), corruption/truncation detection, filename sanitising, duplicate (SHA-256) rejection
- Metadata with provenance (file / filename / user): INSAT 3DIMG/3RIMG/3SIMG names, GeoTIFF bounds + CRS (geographic CRS only), channel class; EXIF/TIFF write-time never used as observation time
- Validation report: timestamps (timezone mandatory, future times rejected), chronological order, intervals, channel comparability, coverage overlap, India/North-Indian-Ocean window, uncalibrated-quicklook warning, pairwise comparability; nothing silently assumed
- NOT in Phase 2: any image analysis (alignment, segmentation, motion, AI) - Phases 3-5. NetCDF/HDF5 are recognised but rejected (need xarray/h5py). Projected-CRS GeoTIFFs need user-supplied bounds (no pyproj).

## Implemented but NOT tested end-to-end (need credentials / network / a browser prompt)
- Live SMS/WhatsApp (Twilio) and email (SMTP) sending - needs credentials; failure paths return FAILED with reason
- Open-Meteo local weather (network call; returns null if unreachable)
- IMD/authorised feed adapter (`VD_IMD_FEED_URL`) - schema in API.md
- IBTrACS import button (needs the CSV in `data/raw/`)
- Real Leaflet map rendering and OpenStreetMap tiles (verified only with a stub because the build sandbox is offline)
- Browser geolocation prompt and browser Notification permission (user-gesture browser APIs)
- Authority dispatch live mode

## Requires real datasets before results are meaningful
- Forecast skill (current numbers are on synthetic storms and say nothing about real accuracy)
- District polygons / census populations / vulnerability and low-lying indices (sample values are approximate/DEMO assumptions)
- Shelter registry, medical facilities, critical infrastructure, rescue-team rosters (shelters are DEMO)
- Satellite imagery (INSAT-3D/3DR via Bhoonidhi/MOSDAC - needs your registered access)
- Official forecast comparison

## Experimental / proxy (labelled as such in the UI and API)
- Rainfall exposure and storm-surge exposure (proxies from wind/coastal/low-lying; no NWP or surge model)
- Landfall location/time (proxy: ensemble members within 100 km of a coastal district centroid)
- Cold-cloud threshold satellite detector
- Planning assumptions for evacuation fractions and per-person needs (placeholders - replace with SOP values)
- Translations (machine-drafted; require native-speaker/SDMA review)

## Not implemented in this build
- Trained satellite deep-learning model (`src/detect/segment.py` is an untested training script)
- LSTM / XGBoost / spatiotemporal models (statistical ridge/GBM model only; no NWP, SST, shear or satellite inputs)
- Forecast leads 72-120 h (shown only if an official feed supplies them)
- NetCDF / GRIB / GeoTIFF processing (stored, not parsed)
- Villages / ports / islands / fishing-community layers; infrastructure monitoring
- Direct integrations with government control rooms / emergency APIs (recipient list + test-mode logging only)
- PostgreSQL (SQLite used), Docker/CI files
