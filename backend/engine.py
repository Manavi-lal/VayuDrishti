"""Orchestrates: observations -> detection -> tracking -> forecast -> district risk -> alerts."""
import datetime as dt
import json
import threading

from . import db
from .config import DEMO_MODE
from .services import alerts as alert_svc
from .services import detect_track, forecast, geo_risk, ingest

_lock = threading.RLock()


def active_cyclone_id():
    rows = db.q("SELECT id,data_class FROM cyclones ORDER BY CASE data_class WHEN 'observed' THEN 0 "
                "WHEN 'synthetic_demo' THEN 1 ELSE 2 END, created_at DESC")
    real = [r for r in rows if r["data_class"] == "observed"]
    if real:
        return real[0]["id"]
    demo = [r for r in rows if r["data_class"] == "synthetic_demo"]
    return demo[0]["id"] if demo else (rows[0]["id"] if rows else None)


def observations(cid, as_of=None):
    rows = db.q("SELECT * FROM observations WHERE cyclone_id=? ORDER BY obs_time", (cid,))
    if as_of:                                   # replay: only data available at that time (no look-ahead)
        rows = [r for r in rows if r["obs_time"][:19] <= str(as_of)[:19]]
    if db.one("SELECT 1 FROM cyclones WHERE id=? AND data_class='synthetic_demo'", (cid,)):
        rows = rows[: int(db.get_settings()["demo_step"]) + 1]      # replay position
    return rows


def _now(cyc, obs):
    if cyc["data_class"] in ("synthetic_demo", "historical", "uploaded") and obs:
        return dt.datetime.strptime(obs[-1]["obs_time"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
    return dt.datetime.now(dt.timezone.utc)


def compute(cid=None, as_of=None):
    cid = cid or active_cyclone_id()
    cyc = db.one("SELECT * FROM cyclones WHERE id=?", (cid,)) if cid else None
    if not cyc:
        return {"error": "no cyclone available", "cyclone": None}
    obs = observations(cid, as_of)
    label = {"synthetic_demo": "SYNTHETIC DEMO DATA - not real weather", "historical": "historical best-track data",
             "observed": "observed data"}.get(cyc["data_class"], cyc["data_class"])
    base = {"cyclone": {**cyc, "data_label": label, "is_demo": cyc["data_class"] == "synthetic_demo"},
            "n_observations": len(obs), "as_of": as_of}
    if len(obs) < 3:
        return {**base, "error": "need at least 3 observations to detect and forecast"}
    settings = db.get_settings()
    det = detect_track.detect_from_observations(obs)
    trk = detect_track.track_metrics(obs)
    fc = forecast.make_forecast(obs)
    rows = geo_risk.district_risk(fc["ens"], obs[-1], settings)
    lf = geo_risk.landfall_estimate(fc["ens"])
    pop = sum(r["population"] for r in rows if r["probability"] >= 0.5)
    total_demo = None
    if cyc["data_class"] == "synthetic_demo":
        total_demo = db.one("SELECT COUNT(*) n FROM observations WHERE cyclone_id=?", (cid,))["n"]
    return {
        **base, "now": obs[-1]["obs_time"], "latest_observation": obs[-1], "detection": det, "tracking": trk,
        "forecast": forecast.public(fc), "ens": fc["ens"], "landfall": lf, "districts": rows,
        "population_in_likely_footprint_districts": {
            "value": pop, "definition": "Sum of district TOTAL populations where footprint probability >= 50%. "
                                        "Upper bound, not an estimate of people affected."},
        "official_forecast_comparison": {"available": False,
                                         "note": "No official forecast feed configured (VD_IMD_FEED_URL)."},
        "demo_max_step": None if total_demo is None else total_demo - 1,
        "alert_context": {"current": {"lat": obs[-1]["lat"], "lon": obs[-1]["lon"], "wind_kt": obs[-1].get("wind_kt"),
                                      "class": det.get("classification")},
                          "movement": {"direction": trk.get("direction"), "speed_kmh": trk.get("speed_kmh")},
                          "detection_confidence": det.get("confidence"), "data_label": label},
    }


def refresh(cid=None, actor="system"):
    """Recompute, persist forecast/risk snapshots and (re)evaluate alerts."""
    with _lock:
        res = compute(cid)
        if res.get("error"):
            return res
        cyc = res["cyclone"]
        db.x("INSERT INTO forecasts(cyclone_id,issued_at,basis_obs_time,model,data_class,payload) VALUES(?,?,?,?,?,?)",
             (cyc["id"], db.now_iso(), res["now"], res["forecast"]["model"], "forecast",
              json.dumps(res["forecast"], default=float)))
        db.x("INSERT INTO risk_assessments(cyclone_id,computed_at,payload) VALUES(?,?,?)",
             (cyc["id"], db.now_iso(), json.dumps(res["districts"], default=float)))
        obs = observations(cyc["id"])
        res["alert_changes"] = alert_svc.evaluate(cyc, res["districts"], _now(cyc, obs), res["alert_context"],
                                                  db.get_settings(), actor)
        return res
