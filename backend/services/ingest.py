"""Data ingestion.

Every stored observation carries: source, observation time, coordinates, units, quality status,
retrieval time and a data_class in {observed, modelled, forecast, historical, synthetic_demo}.

SOURCES
  demo        synthetic replay storm - ALWAYS labelled synthetic_demo, never presented as real-time.
  ibtracs     NOAA IBTrACS best tracks (historical) from a downloaded CSV in data/raw/.
  imd_feed    an authorised IMD/RSMC-derived feed YOU configure (VD_IMD_FEED_URL). No endpoint is
              hard-coded: configure only a URL you are permitted to use. Expected schema: see docs/API.md.
  open_meteo  keyless modelled local weather + marine conditions for a point (modelled, not observed).
"""
import json
import math
import time

import requests

from .. import db
from ..config import env, log
from src.ingest.storms import DEFAULT_IBTRACS, load_ibtracs, replay_storm

DEMO_CYCLONE_ID = "DEMO-2026-01"
UNITS = {"lat": "deg_N", "lon": "deg_E", "wind_kt": "knots", "pressure_hpa": "hPa", "gust_kt": "knots"}
_cache: dict = {}


class SourceNotConfigured(Exception):
    pass


def _pressure_from_wind(wind_kt):
    """Atkinson-Holliday relation (modelled, NOT an observation)."""
    return round(1010 - (max(wind_kt, 1) / 6.7) ** (1 / 0.644), 1)


def make_obs(cyclone_id, source, data_class, obs_time, lat, lon, wind_kt=None, pressure_hpa=None,
             gust_kt=None, quality="UNKNOWN", variables=None):
    lat, lon = float(lat), float(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 360):
        raise ValueError(f"invalid coordinates {lat},{lon}")
    return {"cyclone_id": cyclone_id, "source": source, "data_class": data_class,
            "obs_time": str(obs_time), "retrieved_at": db.now_iso(), "lat": lat, "lon": lon,
            "wind_kt": None if wind_kt is None else float(wind_kt),
            "pressure_hpa": None if pressure_hpa is None else float(pressure_hpa),
            "gust_kt": None if gust_kt is None else float(gust_kt),
            "quality": quality, "variables": json.dumps({"units": UNITS, **(variables or {})})}


def store_observations(rows):
    n = 0
    for r in rows:
        n += bool(db.x(
            "INSERT OR IGNORE INTO observations(cyclone_id,source,data_class,obs_time,retrieved_at,lat,lon,"
            "wind_kt,pressure_hpa,gust_kt,quality,variables) VALUES(:cyclone_id,:source,:data_class,:obs_time,"
            ":retrieved_at,:lat,:lon,:wind_kt,:pressure_hpa,:gust_kt,:quality,:variables)", r))
    return n


def ensure_cyclone(cid, name, data_class, basin="NI", status="active"):
    db.x("INSERT OR IGNORE INTO cyclones(id,name,basin,data_class,status,created_at) VALUES(?,?,?,?,?,?)",
         (cid, name, basin, data_class, status, db.now_iso()))


def seed_demo():
    """Create the labelled synthetic demo storm (idempotent)."""
    ensure_cyclone(DEMO_CYCLONE_ID, "DEMO (synthetic)", "synthetic_demo")
    rows = []
    for _, r in replay_storm().iterrows():
        rows.append(make_obs(
            DEMO_CYCLONE_ID, "demo", "synthetic_demo", r["time"].strftime("%Y-%m-%dT%H:%M:%SZ"),
            r["lat"], r["lon"], r["wind_kt"], _pressure_from_wind(r["wind_kt"]), r["wind_kt"] * 1.25,
            quality="DEMO", variables={"pressure_note": "derived from wind (modelled), not observed"}))
    return store_observations(rows)


def import_ibtracs(path=DEFAULT_IBTRACS, limit_storms=None):
    """Load historical storms from a downloaded IBTrACS CSV into the DB (data_class=historical)."""
    df = load_ibtracs(path)
    total = 0
    for sid, g in list(df.groupby("sid"))[:limit_storms]:
        name = str(g["name"].iloc[0])
        ensure_cyclone(sid, name, "historical", status="historical")
        total += store_observations([
            make_obs(sid, "ibtracs", "historical", r.time.strftime("%Y-%m-%dT%H:%M:%SZ"),
                     r.lat, r.lon, r.wind_kt, quality="BEST_TRACK") for r in g.itertuples()])
    return total


def fetch_imd_feed():
    """Pull a JSON feed you are authorised to use. Expected: {"cyclones":[{"id","name","observations":[
    {"time","lat","lon","wind_kt","pressure_hpa"}]}]}  (documented in docs/API.md)."""
    url = env("VD_IMD_FEED_URL")
    if not url:
        raise SourceNotConfigured("VD_IMD_FEED_URL not set (no official feed configured)")
    r = requests.get(url, timeout=20, headers={"User-Agent": "VayuDrishti/1.0"})
    r.raise_for_status()
    n = 0
    for cy in r.json().get("cyclones", []):
        ensure_cyclone(cy["id"], cy.get("name", cy["id"]), "observed")
        n += store_observations([
            make_obs(cy["id"], "imd_feed", "observed", o["time"], o["lat"], o["lon"], o.get("wind_kt"),
                     o.get("pressure_hpa"), o.get("gust_kt"), quality=o.get("quality", "OFFICIAL_FEED"))
            for o in cy.get("observations", [])])
    return n


def fetch_open_meteo(lat, lon):
    """Modelled local conditions (Open-Meteo, keyless). Cached 10 min. Returns None if unreachable."""
    key = ("om", round(lat, 2), round(lon, 2))
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    try:
        w = requests.get("https://api.open-meteo.com/v1/forecast", timeout=10, params={
            "latitude": lat, "longitude": lon, "timezone": "UTC",
            "current": "temperature_2m,relative_humidity_2m,pressure_msl,precipitation,wind_speed_10m,"
                       "wind_direction_10m,wind_gusts_10m,cloud_cover"}).json().get("current", {})
        try:
            m = requests.get("https://marine-api.open-meteo.com/v1/marine", timeout=10, params={
                "latitude": lat, "longitude": lon, "timezone": "UTC",
                "current": "wave_height,sea_surface_temperature"}).json().get("current", {})
        except Exception:
            m = {}
        out = {"source": "open-meteo.com", "data_class": "modelled", "retrieved_at": db.now_iso(),
               "observation_time": w.get("time"), "lat": lat, "lon": lon,
               "variables": {**w, **m}, "quality": "MODELLED_NOT_OFFICIAL"}
    except Exception as e:  # network blocked, API change, etc.
        log.warning("open-meteo unavailable: %s", e)
        out = None
    _cache[key] = (time.time(), out)
    return out


def source_status():
    return [
        {"name": "demo", "data_class": "synthetic_demo", "configured": True,
         "note": "Synthetic replay storm. Never real-time."},
        {"name": "ibtracs", "data_class": "historical", "configured": DEFAULT_IBTRACS.exists(),
         "note": f"Place IBTrACS NI CSV at {DEFAULT_IBTRACS} then POST /api/admin/import-ibtracs"},
        {"name": "imd_feed", "data_class": "observed", "configured": bool(env("VD_IMD_FEED_URL")),
         "note": "Set VD_IMD_FEED_URL to an authorised feed. Not configured = no official live data."},
        {"name": "open_meteo", "data_class": "modelled", "configured": True,
         "note": "Keyless modelled local conditions; may be unreachable offline."},
        {"name": "satellite (INSAT/MOSDAC/Bhoonidhi)", "data_class": "observed", "configured": False,
         "note": "Requires your registered access; upload rasters via Datasets. Not integrated live."},
    ]


def latest_obs_time(cyclone_id):
    r = db.one("SELECT MAX(obs_time) t FROM observations WHERE cyclone_id=?", (cyclone_id,))
    return r["t"] if r else None


def refresh_live_sources():
    """Scheduled job: fetch configured live sources; never raises."""
    out = {}
    try:
        out["imd_feed"] = fetch_imd_feed()
    except SourceNotConfigured as e:
        out["imd_feed"] = f"skipped: {e}"
    except Exception as e:
        log.exception("imd feed failed")
        out["imd_feed"] = f"error: {e}"
    return out
