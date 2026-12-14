"""Cyclone assessment: links an analysed satellite image to an official/best-track record and runs the existing
forecast -> district-risk -> alert-decision chain AS OF the image time (no data after that time is used).

What is official/historical data, what is image analysis and what is the app's own model are kept apart in the output.
Alerts are only DRAFTED here (never stored, never sent): a human must create/approve alerts in the Alerts page.
"""
import functools
import math

from .. import db, engine
from ..config import ALERT_LEVELS
from . import alerts as alert_svc
from . import ingest

MATCH_HOURS = 3.0
MATCH_KM = 400.0


def _hav(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


@functools.lru_cache(maxsize=1)
def _tracks():
    from src.ingest.storms import load_ibtracs
    return load_ibtracs()


def _t(s):
    import pandas as pd
    t = pd.Timestamp(s)
    return t.tz_convert("UTC").tz_localize(None) if t.tzinfo else t


def candidates(time_utc, lat, lon):
    """IBTrACS storms with a record near (time, position). Returns a list, nearest first. Empty = no match (not an error)."""
    import pandas as pd
    df = _tracks()
    t = _t(time_utc)
    near = df[(df["time"] - t).abs() <= pd.Timedelta(hours=MATCH_HOURS)].copy()
    out = []
    for r in near.itertuples():
        d = _hav(lat, lon, r.lat, r.lon)
        if d <= MATCH_KM:
            out.append({"sid": r.sid, "name": str(r.name), "season": int(r.season),
                        "record_time": r.time.strftime("%Y-%m-%dT%H:%M:%SZ"), "lat": float(r.lat), "lon": float(r.lon),
                        "wind_kt": None if pd.isna(r.wind_kt) else float(r.wind_kt), "distance_km": round(d),
                        "time_offset_h": round((r.time - t).total_seconds() / 3600, 1)})
    out.sort(key=lambda c: (c["distance_km"], abs(c["time_offset_h"])))
    seen, res = set(), []
    for c in out:
        if c["sid"] not in seen:
            seen.add(c["sid"]); res.append(c)
    return res


def _ensure_imported(sid):
    if db.one("SELECT 1 FROM cyclones WHERE id=?", (sid,)):
        return
    g = _tracks()
    g = g[g["sid"] == sid]
    if g.empty:
        raise ValueError("unknown storm id")
    ingest.ensure_cyclone(sid, str(g["name"].iloc[0]), "historical", status="historical")
    ingest.store_observations([ingest.make_obs(sid, "ibtracs", "historical", r.time.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                               r.lat, r.lon, r.wind_kt, quality="BEST_TRACK") for r in g.itertuples()])


def category(wind_kt):
    if wind_kt is None:
        return None
    for lim, name in ((34, "Depression / Deep Depression (below 34 kt)"), (48, "Cyclonic Storm (34-47 kt)"),
                      (64, "Severe Cyclonic Storm (48-63 kt)"), (90, "Very Severe Cyclonic Storm (64-89 kt)"),
                      (120, "Extremely Severe Cyclonic Storm (90-119 kt)")):
        if wind_kt < lim:
            return name
    return "Super Cyclonic Storm (120 kt or more)"


def assess(sid, as_of, image=None):
    """Full assessment as of `as_of` (ISO UTC). image = optional dict of image-analysis context."""
    _ensure_imported(sid)
    res = engine.compute(sid, as_of=as_of)
    if res.get("error"):
        return {"error": res["error"], "storm_id": sid}
    settings = db.get_settings()
    cyc, obs_now = res["cyclone"], res["latest_observation"]
    rules = settings["alert_rules"]
    drafts = []
    for r in res["districts"]:
        lvl = alert_svc.decide_level(r, rules)
        if lvl:
            drafts.append({"district": r["district"], "state": r["state"], "level": lvl, "eta_hours": r["eta_hours"],
                           "probability": r["probability"], "risk_class": r["risk_class"], "score": r["score"],
                           "population": r["population"], "actions": r["actions"],
                           "payload": alert_svc.build_payload(r, lvl, cyc, res["alert_context"])})
    drafts.sort(key=lambda d: (-ALERT_LEVELS.index(d["level"]), d["eta_hours"] if d["eta_hours"] is not None else 1e9))
    truth = [dict(time=o["obs_time"], lat=o["lat"], lon=o["lon"], wind_kt=o["wind_kt"])
             for o in db.q("SELECT obs_time,lat,lon,wind_kt FROM observations WHERE cyclone_id=? AND obs_time>? ORDER BY obs_time",
                           (sid, obs_now["obs_time"]))]
    return {
        "storm_id": sid, "name": cyc["name"], "as_of": res["now"], "data_class": "historical best-track (IBTrACS) - NOT live",
        "official_record": {"time": obs_now["obs_time"], "lat": obs_now["lat"], "lon": obs_now["lon"],
                            "wind_kt": obs_now["wind_kt"], "category_by_wind": category(obs_now["wind_kt"]),
                            "source": "IBTrACS v04r01 (IMD New Delhi winds where available)", "n_history_points": res["n_observations"]},
        "detection": res["detection"], "tracking": res["tracking"], "forecast": res["forecast"], "landfall": res["landfall"],
        "districts": res["districts"][:25], "alert_drafts": drafts[:25],
        "alert_policy": "DRAFTS ONLY. Nothing is stored or sent. A meteorologist must create the alert in Alerts & Notifications, "
                        "an administrator must approve it, and official IMD/SDMA instructions always take precedence. "
                        "This tool never issues evacuation orders.",
        "later_best_track": truth[:14],
        "later_best_track_note": "Shown ONLY for historical evaluation: what actually happened after the as-of time. "
                                 "It was not used by the forecast.",
        "image": image,
        "limitations": ["Wind/category come from the official best-track record, not from the picture.",
                        "The track forecast is the app's EXPERIMENTAL statistical model; its errors on 2018+ storms were larger "
                        "than IMD's official forecasts (see Analytics).",
                        "District risk and landfall are proxy scores from the forecast ensemble, not official warnings.",
                        "Population is the district total (upper bound), not people affected."],
    }
