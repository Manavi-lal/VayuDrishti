"""VayuDrishti API (Starlette). Run:  uvicorn backend.main:app --reload   (from the project root)

Public (no login): read-only monitoring, risk, alerts, notification registration (consent), location risk.
Role-gated: alert approval/override, dispatch, relief, dataset upload, administration.
"""
import asyncio
import os
import contextlib
import functools
import io
import math
from pathlib import Path

import numpy as np
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import auth, db, engine
from .config import (DEMO_MODE, MAX_IMAGE_MB, MAX_SESSION_IMAGES, MAX_UPLOAD_MB, NOTIFY_MODE, REFRESH_SECONDS, ROLES, ROOT,
                     SECRET_KEY_EPHEMERAL, log)
from . import jobs
from .imaging import session as imsession
from .services import alerts, datasets, detect_track, forecast, geo_risk, ingest, notify, relief


# ---------- helpers -------------------------------------------------------------------------------
def clean(o):
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items() if k != "ens"}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, np.ndarray):
        return clean(o.tolist())
    return o


def jr(obj, status=200):
    return JSONResponse(clean(obj), status_code=status)


async def body(request):
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError
        return data
    except Exception:
        raise HTTPException(400, "Request body must be a JSON object")


def api(fn):
    @functools.wraps(fn)
    async def wrapper(request):
        try:
            return await fn(request)
        except HTTPException:
            raise
        except ValueError as e:
            return jr({"error": str(e)}, 400)
        except KeyError as e:
            return jr({"error": str(e).strip("'")}, 404)
        except Exception:
            log.exception("unhandled error in %s", fn.__name__)
            return jr({"error": "internal server error"}, 500)
    return wrapper


def cid_of(request):
    return request.query_params.get("cyclone_id") or None


def ens_of(res):
    return res["ens"], res["latest_observation"]


# ---------- public ---------------------------------------------------------------------------------
@api
async def health(request):
    return jr({"status": "ok", "demo_mode": DEMO_MODE, "notify_mode": NOTIFY_MODE,
               "time": db.now_iso(), "db": bool(db.one("SELECT 1 x"))})


@api
async def sources(request):
    return jr(ingest.source_status())


@api
async def cyclones(request):
    return jr(db.q("SELECT c.*, (SELECT COUNT(*) FROM observations o WHERE o.cyclone_id=c.id) n_obs FROM cyclones c"))


@api
async def overview(request):
    res = engine.compute(cid_of(request))
    if res.get("error"):
        return jr(res)
    act = alerts.list_alerts("active", res["cyclone"]["id"])
    top = [r for r in res["districts"] if r["score"] > 0][:6]
    last = res["latest_observation"]
    return jr({"cyclone": res["cyclone"], "now": res["now"], "current": {
        "lat": last["lat"], "lon": last["lon"], "wind_kt": last.get("wind_kt"), "pressure_hpa": last.get("pressure_hpa"),
        "classification": res["detection"].get("classification"), "data_class": last.get("data_class")},
        "tracking": {k: v for k, v in res["tracking"].items() if k != "history"},
        "landfall": res["landfall"], "high_risk_districts": top,
        "population_in_likely_footprint_districts": res["population_in_likely_footprint_districts"],
        "active_alerts": act, "demo_max_step": res["demo_max_step"],
        "demo_step": db.get_settings()["demo_step"], "forecast_summary": res["forecast"]["steps"],
        "disclaimer": "Model-based decision support. Not a replacement for IMD / official disaster-management authorities."})


@api
async def cyclone_detail(request):
    res = engine.compute(request.path_params["cid"])
    return jr(res)


@api
async def risk_districts(request):
    res = engine.compute(cid_of(request))
    return jr(res if res.get("error") else {"cyclone": res["cyclone"], "now": res["now"], "districts": res["districts"],
                                            "method": geo_risk.__doc__})


@api
async def locations_search(request):
    return jr(geo_risk.search(request.query_params.get("q", "")) if request.query_params.get("q") else
              geo_risk.districts()[["district", "state", "lat", "lon"]].to_dict("records"))


@api
async def location_risk(request):
    d = await body(request)
    res = engine.compute(d.get("cyclone_id"))
    if res.get("error"):
        return jr(res, 404)
    if d.get("district") and (d.get("lat") is None):
        m = geo_risk.districts()
        m = m[m["district"].str.lower() == str(d["district"]).lower()]
        if m.empty:
            raise ValueError("unknown district")
        lat, lon = float(m["lat"].iloc[0]), float(m["lon"].iloc[0])
    else:
        lat, lon = float(d.get("lat")), float(d.get("lon"))
    if not (-90 <= lat <= 90 and -180 <= lon <= 360):
        raise ValueError("coordinates out of range")
    out = geo_risk.location_risk(lat, lon, res["ens"], res["latest_observation"], res["districts"], db.get_settings())
    out["cyclone"] = res["cyclone"]
    out["local_conditions"] = ingest.fetch_open_meteo(lat, lon) if d.get("include_local_weather") else None
    return jr(out)      # NOTE: coordinates are never persisted


@api
async def alerts_list(request):
    return jr(alerts.list_alerts(request.query_params.get("status"), cid_of(request)))


@api
async def alert_detail(request):
    a = db.one("SELECT * FROM alerts WHERE id=?", (request.path_params["aid"],))
    if not a:
        raise KeyError("alert not found")
    a["events"] = alerts.events(a["id"])
    import json
    a["payload"] = json.loads(a["payload"])
    return jr(a)


@api
async def register_notifications(request):
    rid = notify.register(await body(request))
    return jr({"registration_id": rid, "consent_text": notify.CONSENT_TEXT,
               "note": "Exact location is not stored; only your district."}, 201)


@api
async def unsubscribe(request):
    n = notify.unsubscribe((await body(request)).get("contact", ""))
    return jr({"unsubscribed": n})


@api
async def templates(request):
    q = request.query_params
    return jr({lang: notify.render(lang, q.get("level", "WARNING"), q.get("cyclone", "Cyclone X"),
                                   q.get("district", "Puri"), float(q.get("hours", 24))) for lang in notify.LANGS})


@api
async def backtest(request):
    return jr(forecast.backtest())


@api
async def analytics_summary(request):
    return jr({
        "alerts_by_status": db.q("SELECT status, COUNT(*) n FROM alerts GROUP BY status"),
        "alerts_by_level": db.q("SELECT level, COUNT(*) n FROM alerts GROUP BY level"),
        "notifications_by_status": db.q("SELECT status, COUNT(*) n FROM notifications GROUP BY status"),
        "observations_by_class": db.q("SELECT data_class, COUNT(*) n FROM observations GROUP BY data_class"),
        "observations_by_quality": db.q("SELECT quality, COUNT(*) n FROM observations GROUP BY quality"),
        "cyclones": db.q("SELECT id,name,data_class,status FROM cyclones"),
        "risk_history": [{"computed_at": r["computed_at"], "cyclone_id": r["cyclone_id"]}
                         for r in db.q("SELECT computed_at,cyclone_id FROM risk_assessments ORDER BY id DESC LIMIT 30")]})


# ---------- auth ------------------------------------------------------------------------------------
@api
async def login(request):
    d = await body(request)
    return jr(auth.login(str(d.get("email", "")), str(d.get("password", ""))))


@api
async def register_user(request):          # public self-registration always yields the 'user' role
    d = await body(request)
    uid = auth.create_user(str(d.get("email", "")), str(d.get("password", "")), str(d.get("name", "")), "user")
    return jr({"id": uid}, 201)


@api
async def me(request):
    return jr(auth.require(request))


# ---------- operations (role-gated) --------------------------------------------------------------------
@api
async def demo_step(request):
    u = auth.require(request, "meteorologist")
    step = int((await body(request)).get("step"))
    res = engine.compute()
    mx = res.get("demo_max_step")
    if mx is None:
        raise ValueError("no demo cyclone active")
    step = max(3, min(step, mx))
    db.set_settings({"demo_step": step})
    db.audit(u["email"], "demo_step", step)
    r = engine.refresh(actor=u["email"])
    return jr({"demo_step": step, "alert_changes": r.get("alert_changes")})


@api
async def refresh_now(request):
    u = auth.require(request, "meteorologist")
    live = ingest.refresh_live_sources()
    r = engine.refresh(cid_of(request), u["email"])
    return jr({"live_sources": live, "alert_changes": r.get("alert_changes"), "error": r.get("error")})


@api
async def alert_action(request):
    action, aid = request.path_params["action"], request.path_params["aid"]
    u = auth.require(request, "disaster_manager")
    d = await body(request) if request.headers.get("content-length", "0") != "0" else {}
    if action == "approve":
        alerts.approve(aid, u["email"])
    elif action == "cancel":
        alerts.cancel(aid, u["email"], str(d.get("reason", "")))
    elif action == "override":
        alerts.override(aid, u["email"], str(d.get("level", "")), str(d.get("reason", "")))
    else:
        raise KeyError("unknown action")
    db.audit(u["email"], f"alert_{action}", aid)
    return jr({"ok": True})


@api
async def alert_official(request):
    u = auth.require(request, "disaster_manager", "meteorologist")
    d = await body(request)
    aid = alerts.create_official(d.get("cyclone_id") or engine.active_cyclone_id(), str(d.get("district", "")),
                                 str(d.get("state", "")), str(d.get("level", "")), str(d.get("text", "")),
                                 u["email"], int(d.get("hours", 24)))
    db.audit(u["email"], "alert_official", aid)
    engine.refresh(actor=u["email"])
    return jr({"alert_id": aid}, 201)


@api
async def notif_dispatch(request):
    u = auth.require(request, "disaster_manager")
    return jr(notify.dispatch(str((await body(request)).get("alert_id", "")), u["email"], db.get_settings()))


@api
async def notif_retry(request):
    u = auth.require(request, "disaster_manager")
    return jr({"retried": notify.retry_failed(db.get_settings(), u["email"])})


@api
async def notif_list(request):
    auth.require(request, "disaster_manager")
    return jr(db.q("SELECT id,alert_id,alert_version,recipient_type,channel,language,status,attempts,provider,detail,"
                   "updated_at FROM notifications ORDER BY id DESC LIMIT 300"))


@api
async def authorities(request):
    u = auth.require(request, "disaster_manager")
    if request.method == "POST":
        auth.require(request, "admin")
        return jr({"id": notify.add_authority(await body(request), u["email"])}, 201)
    return jr(db.q("SELECT id,name,level,district,authorized,verified_by,active FROM authorities"))


@api
async def authorities_dispatch(request):
    u = auth.require(request, "disaster_manager")
    return jr(notify.dispatch_authorities(str((await body(request)).get("alert_id", "")), u["email"], db.get_settings()))


@api
async def relief_plan(request):
    auth.require(request, "disaster_manager", "meteorologist")
    res = engine.compute(cid_of(request))
    if res.get("error"):
        return jr(res, 404)
    return jr({**relief.plan(res["districts"], db.get_settings()), "cyclone": res["cyclone"], "now": res["now"]})


@api
async def relief_supplies(request):
    u = auth.require(request, "disaster_manager")
    d = await body(request)
    relief.set_supply(str(d.get("name")), float(d.get("available")))
    db.audit(u["email"], "relief_supply", d)
    return jr({"ok": True})


@api
async def relief_shelters(request):
    u = auth.require(request, "disaster_manager")
    if request.method == "POST":
        sid = relief.add_shelter(await body(request))
        db.audit(u["email"], "shelter_add", sid)
        return jr({"id": sid}, 201)
    return jr(db.q("SELECT * FROM shelters ORDER BY district,name"))


@api
async def datasets_upload(request):
    u = auth.require(request, "meteorologist")
    form = await request.form()
    f = form.get("file")
    if f is None or not hasattr(f, "read"):
        raise ValueError("multipart field 'file' is required")
    content = await f.read()
    did, rep = datasets.save(f.filename or "upload", content, u["email"])
    return jr({"dataset_id": did, "report": rep}, 201 if rep["status"] != "INVALID" else 422)


@api
async def datasets_list(request):
    auth.require(request, "meteorologist", "disaster_manager")
    import json
    rows = db.q("SELECT id,filename,sha256,uploaded_by,uploaded_at,kind,status,report FROM datasets ORDER BY id DESC")
    for r in rows:
        r["report"] = json.loads(r["report"])
    return jr(rows)


@api
async def datasets_import(request):
    u = auth.require(request, "meteorologist")
    d = await body(request)
    cyc_id = str(d.get("cyclone_id", "")).strip()
    if not cyc_id:
        raise ValueError("cyclone_id required")
    r = datasets.import_track(int(request.path_params["did"]), cyc_id, d.get("name", ""),
                              d.get("data_class", "historical"), d.get("wind_unit", "kt"), u["email"])
    return jr(r)


@api
async def detect_cloud(request):
    auth.require(request, "meteorologist")
    form = await request.form()
    f = form.get("file")
    if f is None or not hasattr(f, "read"):
        raise ValueError("upload a 2-D .npy array of brightness temperature (K) as 'file'")
    a = np.load(io.BytesIO(await f.read()), allow_pickle=False)
    return jr(detect_track.detect_cloud_mass(a, float(form.get("threshold_k", 235))))


# ---------- admin -----------------------------------------------------------------------------------
@api
async def admin_settings(request):
    u = auth.require(request, "admin")
    if request.method == "PUT":
        s = db.set_settings(await body(request))
        db.audit(u["email"], "settings_update", "settings changed")
        return jr(s)
    return jr(db.get_settings())


@api
async def admin_audit(request):
    auth.require(request, "admin")
    return jr(db.q("SELECT * FROM audit_log ORDER BY id DESC LIMIT 500"))


@api
async def admin_users(request):
    auth.require(request, "admin")
    return jr(db.q("SELECT id,email,name,role,created_at FROM users ORDER BY id"))


@api
async def admin_user_role(request):
    u = auth.require(request, "admin")
    role = (await body(request)).get("role")
    if role not in ROLES:
        raise ValueError("invalid role")
    db.x("UPDATE users SET role=? WHERE id=?", (role, int(request.path_params["uid"])))
    db.audit(u["email"], "role_change", f"user {request.path_params['uid']} -> {role}")
    return jr({"ok": True})


@api
async def admin_registrations(request):
    auth.require(request, "admin")
    return jr(db.q("SELECT id,name,email,phone,channels,language,district,state,consent_at,active FROM registrations"))


@api
async def admin_system(request):
    auth.require(request, "admin")
    return jr({"demo_mode": DEMO_MODE, "notify_mode": NOTIFY_MODE, "ephemeral_secret_key": SECRET_KEY_EPHEMERAL,
               "refresh_seconds": REFRESH_SECONDS, "sources": ingest.source_status(),
               "counts": {t: db.one(f"SELECT COUNT(*) n FROM {t}")["n"] for t in
                          ("users", "cyclones", "observations", "alerts", "registrations", "notifications", "datasets")},
               "warnings": (["VD_SECRET_KEY not set: logins reset on restart"] if SECRET_KEY_EPHEMERAL else [])})


@api
async def admin_import_ibtracs(request):
    u = auth.require(request, "admin")
    lim = int((await body(request)).get("limit_storms", 0)) or None
    n = await asyncio.to_thread(ingest.import_ibtracs, limit_storms=lim)
    await asyncio.to_thread(forecast.retrain)                     # ~30 s; keeps the event loop free
    db.audit(u["email"], "import_ibtracs", f"{n} observations")
    return jr({"imported_observations": n, "model_retrained": True, "model_version": forecast.get_model()[0].version})


@api
async def model_registry(request):
    auth.require(request, "meteorologist", "disaster_manager")
    rows = db.q("SELECT id,name,version,created_at,artifact_sha256,training_data,status,metrics FROM model_versions ORDER BY id DESC")
    import json as _j
    for r in rows:
        m = _j.loads(r.pop("metrics") or "{}")
        r["held_out"] = {k: m.get(k) for k in ("model_type", "split", "n_storms_test", "supported_track_leads_h",
                                              "supported_wind_leads_h", "limitations")}
    return jr(rows)



# ---------- multi-satellite analysis sessions (Phase 2) --------------------------------------------
_upload_hits: dict = {}


def _rate_limit(email, limit=30, window=600):
    import time
    now = time.time()
    hits = [t for t in _upload_hits.get(email, []) if now - t < window]
    if len(hits) >= limit:
        raise HTTPException(429, "too many upload requests; try again in a few minutes")
    hits.append(now)
    _upload_hits[email] = hits


READ_ROLES = ("meteorologist", "disaster_manager")


@api
async def sessions_collection(request):
    if request.method == "POST":
        u = auth.require(request, "meteorologist")
        d = await body(request) if request.headers.get("content-length", "0") != "0" else {}
        s = imsession.create(str(d.get("title", "")), u["email"])
        db.audit(u["email"], "session_create", s["id"])
        return jr(s, 201)
    auth.require(request, *READ_ROLES)
    return jr(imsession.list_sessions())


@api
async def session_item(request):
    sid = request.path_params["sid"]
    if request.method == "DELETE":
        u = auth.require(request, "meteorologist")
        imsession.delete(sid)
        db.audit(u["email"], "session_delete", sid)
        return jr({"deleted": sid})
    if request.method == "PATCH":
        u = auth.require(request, "meteorologist")
        rep = imsession.set_flags(sid, await body(request))
        db.audit(u["email"], "session_update", sid)
        return jr({"validation": rep})
    auth.require(request, *READ_ROLES)
    return jr(imsession.get(sid))


@api
async def session_upload(request):
    u = auth.require(request, "meteorologist")
    _rate_limit(u["email"])
    sid = request.path_params["sid"]
    cl = int(request.headers.get("content-length") or 0)
    if cl > (MAX_IMAGE_MB * MAX_SESSION_IMAGES + 2) * 1024 * 1024:
        raise HTTPException(413, "upload too large")
    form = await request.form(max_files=MAX_SESSION_IMAGES + 2, max_fields=20)
    files = []
    for f in form.getlist("files"):
        if hasattr(f, "read"):
            files.append((f.filename or "upload", await f.read()))
    if not files:
        raise ValueError("send one or more images in the multipart field 'files'")
    if len(files) > MAX_SESSION_IMAGES:
        raise ValueError(f"at most {MAX_SESSION_IMAGES} images per request")
    ok, bad = imsession.add_images(sid, files)
    db.audit(u["email"], "session_upload", f"{sid}: {len(ok)} accepted, {len(bad)} rejected")
    s = imsession.get(sid)
    return jr({"accepted": ok, "rejected": bad, "session": s}, 201 if ok else 422)


@api
async def session_auto_metadata(request):
    u = auth.require(request, "meteorologist")
    sid, iid = request.path_params["sid"], request.path_params["iid"]
    result = imsession.auto_metadata(sid, iid)
    db.audit(u["email"], "image_auto_metadata", f"{sid}/{iid}: {','.join(result.get('applied_fields', []))}")
    return jr(result)


@api
async def session_image(request):
    sid, iid = request.path_params["sid"], request.path_params["iid"]
    if request.method == "DELETE":
        u = auth.require(request, "meteorologist")
        imsession.remove_image(sid, iid)
        db.audit(u["email"], "session_image_remove", f"{sid}/{iid}")
        return jr({"removed": iid, "validation": imsession.get(sid)["validation"]})
    u = auth.require(request, "meteorologist")
    img = imsession.update_image(sid, iid, await body(request))
    db.audit(u["email"], "session_image_metadata", f"{sid}/{iid}")
    return jr({"image": img, "validation": imsession.get(sid)["validation"]})


@api
async def session_thumb(request):
    auth.require(request, *READ_ROLES)
    return FileResponse(imsession.thumb_path(request.path_params["sid"], request.path_params["iid"]),
                        media_type="image/png")


@api
async def session_suggest_crop(request):
    auth.require(request, *READ_ROLES)
    return jr(imsession.suggest_crop(request.path_params["sid"], request.path_params["iid"]))


@api
async def session_crop_preview(request):
    auth.require(request, *READ_ROLES)
    q = request.query_params
    box = [q[k] for k in ("x0", "y0", "x1", "y1")] if all(k in q for k in ("x0", "y0", "x1", "y1")) else None
    png = imsession.crop_preview(request.path_params["sid"], request.path_params["iid"], box)
    return Response(png, media_type="image/png")


@api
async def session_validation(request):
    auth.require(request, *READ_ROLES)
    return jr(imsession.get(request.path_params["sid"])["validation"])


@api
async def session_analyze(request):
    u = auth.require(request, "meteorologist")
    _rate_limit(u["email"], limit=int(os.environ.get("VD_ANALYZE_LIMIT", "20")))
    sid = request.path_params["sid"]
    try:
        job = jobs.submit(sid, u["email"])
    except jobs.NotAllowed as e:
        return jr({"error": "images are not ready for analysis; resolve the validation items first",
                   "validation": e.report}, 409)
    db.audit(u["email"], "analysis_start", f"{sid}/{job['id']}")
    return jr(job, 202)


@api
async def session_analyses(request):
    auth.require(request, *READ_ROLES)
    sid = request.path_params["sid"]
    imsession.get(sid)                                   # 404 if the session does not exist
    return jr(jobs.listing(sid))


@api
async def session_analysis(request):
    auth.require(request, *READ_ROLES)
    return jr(jobs.get(request.path_params["sid"], request.path_params["rid"]))


@api
async def session_artifact(request):
    auth.require(request, *READ_ROLES)
    p = jobs.artifact_path(request.path_params["sid"], request.path_params["rid"], request.path_params["name"])
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@api
async def analysis_matches(request):
    auth.require(request, *READ_ROLES)
    sid, rid = request.path_params["sid"], request.path_params["rid"]
    d = jobs.get(sid, rid)
    if d["status"] != "DONE":
        raise ValueError("the analysis has not finished")
    q = request.query_params
    pi = d["result"]["per_image"][int(q.get("index", 0))]
    lat, lon = q.get("lat"), q.get("lon")
    if lat is None or lon is None:
        c = (pi.get("primary") or {}).get("centre_latlon")
        if not c:
            raise ValueError("the image has no coordinates: enter the approximate centre latitude and longitude")
        lat, lon = c
    if not pi.get("time_utc"):
        raise ValueError("the image has no observation time: set it in the upload page first")
    from .services import assess as assess_svc
    return jr({"time_utc": pi["time_utc"], "lat": float(lat), "lon": float(lon),
               "centre_source": "typed by user" if q.get("lat") else "image pattern centre (heuristic)",
               "candidates": assess_svc.candidates(pi["time_utc"], float(lat), float(lon)),
               "note": "Candidates are historical best-track records near that time and place. An empty list means no match in the loaded IBTrACS file."})


def _assessment(d):
    from .services import assess as assess_svc
    sid_ = str(d.get("storm_id", ""))
    image = None
    if d.get("session_id") and d.get("analysis_id"):
        a = jobs.get(str(d["session_id"]), str(d["analysis_id"]))
        if a["status"] == "DONE":
            pi = a["result"]["per_image"][int(d.get("image_index", 0))]
            image = {"time_utc": pi.get("time_utc"), "centre_latlon": ((pi.get("primary") or {}).get("centre_latlon")
                                                                  or (pi.get("metadata") or {}).get("ocr_centre_latlon")),
                     "quality": pi["quality"]["score"], "input_invalid": a["result"].get("input_invalid") or [],
                     "source_reference": d.get("source_reference")}
    as_of = str(d.get("as_of") or (image or {}).get("time_utc") or "")
    if not as_of:
        raise ValueError("as_of time required")
    return assess_svc.assess(sid_, as_of, image)


@api
async def assessment_run(request):
    u = auth.require(request, *READ_ROLES)
    res = await asyncio.to_thread(_assessment, await body(request))
    db.audit(u["email"], "assessment", f"{res.get('storm_id')} as of {res.get('as_of')}")
    return jr(res)


@api
async def assessment_pdf(request):
    auth.require(request, *READ_ROLES)
    from .services import report
    res = await asyncio.to_thread(_assessment, await body(request))
    if res.get("error"):
        raise ValueError(res["error"])
    pdf = report.build(res)
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": 'attachment; filename="vayudrishti_assessment.pdf"'})


async def http_error(request, exc):
    return jr({"error": exc.detail}, exc.status_code)


class Headers(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        r = await call_next(request)
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["X-Frame-Options"] = "DENY"
        r.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        r.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api") else "no-cache"
        return r


async def _scheduler():
    while True:
        await asyncio.sleep(REFRESH_SECONDS)
        try:
            ingest.refresh_live_sources()
            engine.refresh(actor="scheduler")
            notify.retry_failed(db.get_settings(), "scheduler")
        except Exception:
            log.exception("scheduled refresh failed")


@contextlib.asynccontextmanager
async def lifespan(app):
    db.init_db()
    auth.seed_users()
    if DEMO_MODE:
        ingest.seed_demo()
    jobs.recover()
    forecast.get_model()
    engine.refresh(actor="startup")
    task = asyncio.create_task(_scheduler())
    log.info("VayuDrishti ready (demo=%s, notify=%s)", DEMO_MODE, NOTIFY_MODE)
    yield
    task.cancel()


routes = [
    Route("/api/health", health), Route("/api/sources", sources), Route("/api/cyclones", cyclones),
    Route("/api/overview", overview), Route("/api/cyclone/{cid}", cyclone_detail),
    Route("/api/risk/districts", risk_districts), Route("/api/locations", locations_search),
    Route("/api/location/risk", location_risk, methods=["POST"]),
    Route("/api/alerts", alerts_list), Route("/api/alerts/official", alert_official, methods=["POST"]),
    Route("/api/alerts/{aid}", alert_detail), Route("/api/alerts/{aid}/{action}", alert_action, methods=["POST"]),
    Route("/api/notifications/register", register_notifications, methods=["POST"]),
    Route("/api/notifications/unsubscribe", unsubscribe, methods=["POST"]),
    Route("/api/notifications/dispatch", notif_dispatch, methods=["POST"]),
    Route("/api/notifications/retry", notif_retry, methods=["POST"]),
    Route("/api/notifications", notif_list), Route("/api/messages/templates", templates),
    Route("/api/authorities", authorities, methods=["GET", "POST"]),
    Route("/api/authorities/dispatch", authorities_dispatch, methods=["POST"]),
    Route("/api/analytics/backtest", backtest), Route("/api/models", model_registry), Route("/api/analytics/summary", analytics_summary),
    Route("/api/auth/login", login, methods=["POST"]), Route("/api/auth/register", register_user, methods=["POST"]),
    Route("/api/auth/me", me),
    Route("/api/demo/step", demo_step, methods=["POST"]), Route("/api/refresh", refresh_now, methods=["POST"]),
    Route("/api/relief/plan", relief_plan), Route("/api/relief/supplies", relief_supplies, methods=["POST"]),
    Route("/api/relief/shelters", relief_shelters, methods=["GET", "POST"]),
    Route("/api/datasets/upload", datasets_upload, methods=["POST"]), Route("/api/datasets", datasets_list),
    Route("/api/datasets/{did}/import", datasets_import, methods=["POST"]),
    Route("/api/detect/cloud", detect_cloud, methods=["POST"]),
    Route("/api/sessions", sessions_collection, methods=["GET", "POST"]),
    Route("/api/sessions/{sid}", session_item, methods=["GET", "PATCH", "DELETE"]),
    Route("/api/sessions/{sid}/images", session_upload, methods=["POST"]),
    Route("/api/sessions/{sid}/images/{iid}", session_image, methods=["PATCH", "DELETE"]),
    Route("/api/sessions/{sid}/images/{iid}/auto-metadata", session_auto_metadata, methods=["POST"]),
    Route("/api/sessions/{sid}/images/{iid}/thumbnail", session_thumb),
    Route("/api/sessions/{sid}/images/{iid}/suggest-crop", session_suggest_crop),
    Route("/api/sessions/{sid}/images/{iid}/crop-preview", session_crop_preview),
    Route("/api/sessions/{sid}/validation", session_validation),
    Route("/api/sessions/{sid}/analyze", session_analyze, methods=["POST"]),
    Route("/api/sessions/{sid}/analyses", session_analyses),
    Route("/api/sessions/{sid}/analyses/{rid}", session_analysis),
    Route("/api/sessions/{sid}/analyses/{rid}/matches", analysis_matches),
    Route("/api/assessments", assessment_run, methods=["POST"]),
    Route("/api/assessments/pdf", assessment_pdf, methods=["POST"]),
    Route("/api/sessions/{sid}/analyses/{rid}/artifact/{name}", session_artifact),
    Route("/api/admin/settings", admin_settings, methods=["GET", "PUT"]), Route("/api/admin/audit", admin_audit),
    Route("/api/admin/users", admin_users), Route("/api/admin/users/{uid}/role", admin_user_role, methods=["PUT"]),
    Route("/api/admin/registrations", admin_registrations), Route("/api/admin/system", admin_system),
    Route("/api/admin/import-ibtracs", admin_import_ibtracs, methods=["POST"]),
    Mount("/", StaticFiles(directory=str(ROOT / "web"), html=True), name="web"),
]

app = Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(Headers)],
                exception_handlers={HTTPException: http_error})
