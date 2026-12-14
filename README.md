
# VayuDrishti - Cyclone Detection, Tracking, Early Warning & Disaster-Response Decision Support

An independently developed project focused on cyclone detection, tracking, early warning, and disaster-response decision support.

Satellite/meteorological data -> **detect** -> **track & predict** -> **district risk** -> **alerts** -> **multilingual notifications** -> **relief planning**, in one web platform.

> Decision-support software. It is **not** an official warning system and does not replace IMD / RSMC New Delhi or State/District Disaster Management Authorities. Out of the box it runs on **clearly labelled SYNTHETIC demo data**.

## Run it (5 minutes)
Needs Python 3.10+. From the project root (the folder containing `backend/`, `web/`, `src/`):

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows      |  source .venv/bin/activate   (Mac/Linux)
pip install -r requirements.txt
copy .env.example .env            # Windows      |  cp .env.example .env
python -m uvicorn backend.main:app --reload
```
Open **http://127.0.0.1:8000** . In an IDE terminal (PyCharm / VS Code / Antigravity) the commands are identical; just open the project folder first.

Demo logins (created only when `VD_SEED_DEMO_USERS=1`):

| Role | Email | Password |
|---|---|---|
| Administrator | admin@vayudrishti.local | `VD_ADMIN_PASSWORD` (default `ChangeMe-Admin-123`) |
| Meteorologist | meteorologist@demo.local | `Demo@12345` |
| Disaster manager | manager@demo.local | `Demo@12345` |

**Suggested 3-minute demo:** Overview -> sign in as meteorologist -> move the *Demo replay* slider -> alerts escalate -> sign in as manager -> Alerts page: approve -> register for notifications (Location page) -> dispatch (test mode logs, sends nothing) -> Relief page.

## Troubleshooting
* **"no cyclone available" / "No cyclone data yet"** - the demo storm was not seeded. Check `.env` has `VD_DEMO_MODE=1` (comments must be on their own line), **delete `data/vayudrishti.db`**, restart.
* **Admin password not accepted** - the admin account is created only once; delete `data/vayudrishti.db` after changing `VD_ADMIN_PASSWORD`.
* **Blank map** - the map libraries and tiles load from the internet; tables still work offline.
* **PowerShell blocks `.venv\Scripts\activate`** - run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or use `cmd`.

## Tests
```bash
python -m pytest tests -q          # 84 tests: unit + live-server integration (includes Phase 2 imaging)
```

## Multi-Satellite Upload (Phase 2)
Sign in as the meteorologist -> **Multi-Satellite Upload**. Drop 2-4 images of the same region and channel; fix any missing time/channel/bounds in the metadata editor; read the validation report. Analysis itself arrives in Phase 3. See `docs/PHASE1_AUDIT.md` for the plan.

## Using real data (what to do next)
1. **Real tracks:** place the IBTrACS NI CSV (link in `src/ingest/storms.py`) in `data/raw/` and run `python -m src.track.train` (or Administration -> *Import IBTrACS & retrain*). A trained model and its held-out evaluation are already included; see `docs/REAL_DATA_MODEL.md`. The CSV itself is not bundled.
2. **Your datasets:** Administration -> Datasets -> upload CSV/Excel/GeoJSON/JSON/.npy; review the validation report; *Import as track* (declare the wind unit).
3. **Official feed:** set `VD_IMD_FEED_URL` to a feed you are authorised to use (schema in `docs/API.md`). No endpoint is hard-coded.
4. **Districts:** replace `data/districts_sample.csv` (approximate sample values) with Census 2011 populations and real centroids/polygons. Same column names.
5. **Shelters:** the seeded shelters are **DEMO**. Add real ones on the Relief page or replace the table.
6. **Messaging:** keep `VD_NOTIFY_MODE=test` until your SDMA process, provider credentials and consent flow are ready (see `.env.example`).

## Project layout
```
backend/   main.py (API)  engine.py (pipeline)  auth.py  db.py  config.py
  services/ ingest detect_track forecast geo_risk alerts notify relief datasets
src/       original modules (track model, rules, storm loaders) - reused, not replaced
web/       index.html app.js style.css  (9-page UI, Leaflet maps)
app/       original Streamlit prototype (still runs: streamlit run app/streamlit_app.py)
tests/     unit + integration     docs/  ARCHITECTURE.md  API.md  FEATURES.md
```
See `docs/FEATURES.md` for an honest checklist (implemented / tested / needs credentials / needs real data / experimental).

## Deployment notes
`uvicorn backend.main:app --host 0.0.0.0 --port 8000` behind HTTPS (nginx/Caddy). Set a real `VD_SECRET_KEY`, change the admin password, `VD_SEED_DEMO_USERS=0`, keep `.env` out of git, back up `data/vayudrishti.db` (SQLite; for multi-server scale swap `backend/db.py` for PostgreSQL).


## Automatic image-label reading (new)

On **Multi-Satellite Upload**, use **Auto-detect image labels** on each uploaded image. The optional OCR helper
tries to read only visible header/footer labels: acquisition timestamp, satellite/platform, sensor, channel,
storm identifier, and any printed centre/wind annotation. Recognised values are applied only to empty fields and
are marked as OCR-derived; review them before analysis.

OCR does **not** recover missing georeferencing, radiometric calibration, or a reliable cyclone centre from
cloud pixels. It does not identify a storm event from an unlabelled cloud photograph. If a raw image has no
visible timestamp, the filename or sidecar metadata must provide one. If geographic bounds are absent, the
same-area checkbox is a user assertion; movement remains in pixels and cannot be converted to km/h or placed
on a map. The application must not invent these values.

### OCR installation on Windows

1. Install the Python dependencies with `python -m pip install -r requirements.txt`.
2. Install the Tesseract OCR Windows application (the executable is separate from the Python package).
3. If Tesseract is not on PATH, set `pytesseract.pytesseract.tesseract_cmd` in
   `backend/imaging/auto_metadata.py` to the installed `tesseract.exe` path.
4. Restart VayuDrishti and use **Auto-detect image labels**.

Without Tesseract, the rest of the application works normally; the button reports that OCR is unavailable.

### Bundled INSAT-3D dataset reference matching

For the four raw dataset filenames selected for the Tauktae trial (`53(2).jpg` / `53_2.jpg`,
`68(1).jpg` / `68_1.jpg`, `86(2).jpg` / `86_2.jpg`, `82(1).jpg` / `82_1.jpg`), the update includes a
filename-keyed sidecar catalogue transcribed from their matching reference-panel images and cross-checked
against nearby IBTrACS best-track records. Upload using these filenames, then click **Auto-detect image labels**.
The app will prefill the known timestamp, INSAT-3D/IMAGER/IR1 metadata and annotated centre; the event is shown
as a candidate, not an authoritative identity. The sidecar does not provide full image bounds, so it does not
make these differently sized images geographically alignable by itself.

