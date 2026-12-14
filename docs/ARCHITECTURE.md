# Architecture

## Why Starlette (not FastAPI)
The brief asked to evaluate FastAPI. FastAPI is a layer on Starlette (adds auto-generated OpenAPI docs and Pydantic request models). This build uses Starlette directly so the entire API could be started and tested end-to-end in the build environment, with fewer dependencies. The routes are plain `async def` handlers returning JSON, so porting to FastAPI later is mechanical. API docs are hand-written in `API.md`.

## Data flow
```
sources (demo | IBTrACS | IMD feed | uploads | Open-Meteo)         ingest.py
   -> observations table (source, time, lat/lon, units, quality, retrieved_at, data_class)
   -> detect_track.py   rule-based detection + IMD classification, tracking metrics,
                        experimental cold-cloud threshold detector for IR arrays
   -> forecast.py       ridge bootstrap ensemble (src/track/predict.py): track + wind to +48 h,
                        90th-percentile spread = uncertainty cone; temporal backtest vs constant-velocity
   -> geo_risk.py       wind-based hazard footprint x districts -> P(hit), ETA window, transparent score,
                        landfall proxy, point/location risk
   -> alerts.py         rules -> alerts (PENDING_APPROVAL) -> approve/cancel/override; escalation,
                        expiry, dedupe, history; OFFICIAL alerts take precedence
   -> notify.py         consent-based registrations, 6-language templates, providers (test/live),
                        UNIQUE(alert,version,recipient,channel) de-duplication, retry, authority recipients
   -> relief.py         priorities, shelter gaps, LP allocation of supplies (scipy HiGHS)
engine.py orchestrates; main.py exposes REST; web/ is a static SPA (no build step).
```

## Safety design
* Every observation carries `data_class` (observed / modelled / forecast / historical / synthetic_demo). Demo data triggers a banner on every page.
* Model alerts are **unofficial** and require human approval before dispatch. Official alerts supersede them.
* Messaging defaults to test mode; live needs env flag + admin flag + credentials + approved alert + consent.
* Location coordinates from the browser are used for one calculation and never stored; registrations store only the district.
* Public users get read-only access and self-registration with role `user`; only admins change settings/roles.
* All state-changing actions are written to `audit_log`; alert changes to `alert_events`.
* Rainfall, surge and landfall are explicit **proxies** (labelled in API output and UI) because no NWP/surge model is integrated.

## Persistence (SQLite)
users, cyclones, observations, forecasts, risk_assessments, alerts, alert_events, registrations, authorities, notifications, shelters, resources, datasets, audit_log, settings. Schema: `backend/db.py`.

## Known limits / extension points
* Forecast model is a statistical baseline (no NWP, no satellite input). Replace `TrackModel` in `src/track/predict.py` (keep `fit` / `predict_ensemble`) with an LSTM or gradient-boosting model once real data is loaded.
* Satellite deep-learning detection is **not** wired in; `src/detect/segment.py` is a training script awaiting labelled imagery.
* Districts are centroids; use polygons + shapely/geopandas for true intersections.
* NetCDF/GRIB/GeoTIFF are accepted for storage only.
