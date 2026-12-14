# REST API

Base: `http://127.0.0.1:8000`. JSON in/out. Auth: `Authorization: Bearer <token>` from `POST /api/auth/login`.
Errors: `{"error": "..."}` with 400/401/403/404/429/500. Roles: `admin` (all) > `meteorologist`, `disaster_manager`, `user`.

## Public (no login)
| Method | Path | Notes |
|---|---|---|
| GET | `/api/health` | status, demo/notify mode |
| GET | `/api/sources` | data sources, configured?, data class |
| GET | `/api/cyclones` | systems on record |
| GET | `/api/overview?cyclone_id=` | current state, tracking, landfall proxy, top districts, active alerts |
| GET | `/api/cyclone/{id}` | detection, tracking history, forecast (+cone), districts |
| GET | `/api/risk/districts?cyclone_id=` | scored districts with breakdown + basis labels |
| GET | `/api/locations?q=` | district search / list |
| POST | `/api/location/risk` | `{district}` or `{lat,lon}`, optional `include_local_weather`. Coordinates not stored |
| GET | `/api/alerts?status=active|EXPIRED|...&cyclone_id=` | alert list; `GET /api/alerts/{id}` adds history |
| POST | `/api/notifications/register` | `{name,district,language,channels[],email,phone,consent:true}` |
| POST | `/api/notifications/unsubscribe` | `{contact}` |
| GET | `/api/messages/templates?level=&district=&hours=&cyclone=` | the 6 language templates |
| GET | `/api/analytics/backtest` | temporal-split model evaluation (computed live) |
| GET | `/api/analytics/summary` | counts for reports |
| POST | `/api/auth/login` `/api/auth/register` | register always creates role `user` |

## Meteorologist
`POST /api/demo/step {step}` - replay position (re-evaluates alerts). `POST /api/refresh` - fetch live sources + recompute.
`POST /api/datasets/upload` (multipart `file`) - validate + store. `GET /api/datasets`. `POST /api/datasets/{id}/import {cyclone_id,name,data_class:observed|historical,wind_unit:kt|kmh|ms|mph}`.
`POST /api/detect/cloud` (multipart `.npy`, optional `threshold_k`) - experimental cold-cloud detection.
`POST /api/alerts/official` (also disaster_manager) - record an OFFICIAL bulletin `{district,state,level,text,hours}`.

## Disaster manager
`POST /api/alerts/{id}/approve|cancel|override` (`override` needs `{level,reason}`).
`POST /api/notifications/dispatch {alert_id}` (APPROVED alerts only) - returns `{queued,duplicates_skipped,mode}`. `POST /api/notifications/retry`. `GET /api/notifications` (no personal data).
`GET /api/authorities`, `POST /api/authorities/dispatch {alert_id}` (recipients must be `authorized`).
`GET /api/relief/plan`, `POST /api/relief/supplies {name,available}`, `GET|POST /api/relief/shelters`.

## Admin
`GET|PUT /api/admin/settings` (risk weights must sum to 1) - `GET /api/admin/audit|users|registrations|system` - `PUT /api/admin/users/{id}/role {role}` - `POST /api/admin/import-ibtracs`. `POST /api/authorities` (admin) adds a recipient.

## Observation record
`source, data_class (observed|modelled|forecast|historical|synthetic_demo), obs_time, retrieved_at, lat, lon, wind_kt, pressure_hpa, gust_kt, quality, variables{units,...}`.

## Official feed schema (`VD_IMD_FEED_URL`)
Configure only an endpoint you are permitted to use. The adapter expects:
```json
{"cyclones":[{"id":"BOB-2026-01","name":"EXAMPLE","observations":[
  {"time":"2026-11-14T06:00:00Z","lat":14.2,"lon":86.1,"wind_kt":55,"pressure_hpa":985,"quality":"OFFICIAL_FEED"}]}]}
```
If your authorised source differs, adapt `fetch_imd_feed()` in `backend/services/ingest.py`.


## Multi-satellite analysis sessions (Phase 2)
Roles: `meteorologist`/`admin` create, upload, edit, delete; `disaster_manager` read-only. All data is `uploaded_user_data`.

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/sessions` `{title}` | create a session |
| GET | `/api/sessions` | list sessions |
| GET | `/api/sessions/{sid}` | session + images (chronological) + validation report |
| PATCH | `/api/sessions/{sid}` `{assume_same_area, title}` | session flags (user-asserted same area) |
| DELETE | `/api/sessions/{sid}` | delete session and files |
| POST | `/api/sessions/{sid}/images` | multipart field `files` (1..N images); each file accepted/rejected independently; 201 if any accepted, else 422 |
| PATCH | `/api/sessions/{sid}/images/{iid}` | user metadata: `timestamp_utc` (timezone REQUIRED), `channel`, `satellite`, `sensor`, `lat_min/lat_max/lon_min/lon_max` |
| DELETE | `/api/sessions/{sid}/images/{iid}` | remove an image (re-validates) |
| GET | `/api/sessions/{sid}/images/{iid}/thumbnail` | PNG preview (needs auth header) |
| GET | `/api/sessions/{sid}/validation` | validation report only |

Validation `verdict`: `READY`, `READY_WITH_WARNINGS`, `READY_SINGLE`, `NEEDS_INPUT`, `NOT_COMPARABLE`, `NOT_USABLE`, `EMPTY`. `analysis_allowed` is true only for the READY* verdicts.
Every metadata field has a source in `metadata_sources`: `file`, `filename` or `user`.
