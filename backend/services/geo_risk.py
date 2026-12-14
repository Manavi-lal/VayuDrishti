"""Geospatial exposure + transparent district risk scoring.

Hazard footprint = circle around each ensemble position with radius from forecast wind.
District = centroid point (replace districts_sample.csv with polygons + census data for production).

score = 100 * P(footprint covers district) *
        ( w_wind*severity(wind) + w_rain*rain_proxy + w_surge*surge_proxy + w_pop*population_exposure )
Rain and surge are MODELLED PROXIES (no NWP rainfall / surge model is integrated) and are labelled so.
"""
import math

import numpy as np
import pandas as pd

from .. import db
from ..config import ROOT
from src.actions.rules import action_plan
from src.risk.district import damage_radius_km, haversine_km, severity

STEP_H = 6
_districts = None
_ACTION_LEVEL = {"CRITICAL": "EXTREME", "VERY HIGH": "HIGH", "HIGH": "HIGH", "MODERATE": "MODERATE", "LOW": "LOW"}
BASIS = {"wind": "modelled forecast (ensemble)",
         "rainfall": "modelled PROXY from wind/proximity - not an NWP rainfall forecast",
         "surge": "modelled PROXY from wind x coastal x low-lying index (DEMO assumption) - not a surge model",
         "population": "Census-based district total (approximate sample data)"}


def districts():
    global _districts
    if _districts is None:
        _districts = pd.read_csv(ROOT / "data" / "districts_sample.csv")
    return _districts


def reload_districts():
    global _districts
    _districts = None


def locate(lat, lon, max_km=150):
    d = districts()
    km = haversine_km(lat, lon, d["lat"].values, d["lon"].values)
    i = int(np.argmin(km))
    if km[i] > max_km:
        return {"district": None, "distance_km": round(float(km[i])),
                "note": f"No covered district within {max_km} km (sample dataset covers few districts)."}
    return {"district": d["district"][i], "state": d["state"][i], "distance_km": round(float(km[i]))}


def search(qtext):
    t = qtext.strip().lower()
    d = districts()
    m = d[d["district"].str.lower().str.contains(t, regex=False) | d["state"].str.lower().str.contains(t, regex=False)]
    return m[["district", "state", "lat", "lon"]].to_dict("records")


def risk_class(score, thresholds):
    for name in ("CRITICAL", "VERY HIGH", "HIGH", "MODERATE"):
        if score >= thresholds[name]:
            return name
    return "LOW"


def _component_scores(row, wind):
    sev = float(severity(wind))
    rain = min(1.0, 0.3 + wind / 150.0)
    surge = sev * float(row["coastal"]) * float(row["low_lying_index"])
    expo = float(np.clip(math.log10(max(row["population"], 1)) - 5, 0, 2) / 2)
    return sev, rain, surge, expo


def _eval(row, lat, lon, wind, settings):
    """lat/lon/wind: arrays [n, H]. Returns dict for one district."""
    dist = haversine_km(lat, lon, row["lat"], row["lon"])
    hit = dist <= damage_radius_km(wind)
    member_hit = hit.any(axis=1)
    prob = float(member_hit.mean())
    out = {"probability": round(prob, 2), "eta_hours": None, "impact_window_h": None, "wind_kt": None,
           "min_distance_km": round(float(dist.min()))}
    if prob == 0:
        out.update(score=0.0, breakdown={"wind": 0, "rainfall": 0, "surge": 0, "population": 0})
        return out
    first = np.where(hit, np.arange(1, lat.shape[1] + 1)[None], 99).min(axis=1)[member_hit] * STEP_H
    peak = np.where(hit, wind, 0).max(axis=1)[member_hit]
    w = float(np.median(peak))
    sev, rain, surge, expo = _component_scores(row, w)
    wt = settings["risk_weights"]
    parts = {"wind": wt["wind"] * sev, "rainfall": wt["rain"] * rain, "surge": wt["surge"] * surge,
             "population": wt["population"] * expo}
    out.update(eta_hours=float(np.median(first)),
               impact_window_h=[float(np.percentile(first, 10)), float(np.percentile(first, 90))],
               wind_kt=round(w), score=round(100 * prob * sum(parts.values()), 1),
               breakdown={k: round(100 * prob * v, 1) for k, v in parts.items()},
               rainfall_index=round(prob * rain, 2), surge_index=round(prob * surge, 2))
    return out


def district_risk(ens, current, settings):
    """ens=(lat,lon,wind) arrays [n,H]; current = latest observation dict."""
    lat, lon, wind = ens
    cur = (np.array([[current["lat"]]]), np.array([[current["lon"]]]), np.array([[float(current.get("wind_kt") or 0)]]))
    shelters = {r["district"]: r for r in db.q(
        "SELECT district, COUNT(*) n, SUM(capacity) cap, MIN(data_class) dc FROM shelters GROUP BY district")}
    th = settings["risk_class_thresholds"]
    rows = []
    for _, d in districts().iterrows():
        f = _eval(d, lat, lon, wind, settings)
        c = _eval(d, *cur, settings)
        fc, cc = risk_class(f["score"], th), risk_class(c["score"], th)
        sh = shelters.get(d["district"], {})
        rows.append({
            "district": d["district"], "state": d["state"], "lat": float(d["lat"]), "lon": float(d["lon"]),
            "population": int(d["population"]), "coastal": bool(d["coastal"]),
            "current_risk": cc, "current_score": c["score"], "forecast_risk": fc, "score": f["score"],
            "risk_class": fc, "probability": f["probability"], "eta_hours": f["eta_hours"],
            "impact_window_h": f["impact_window_h"], "wind_exposure_kt": f["wind_kt"],
            "rainfall_index": f.get("rainfall_index", 0), "surge_index": f.get("surge_index", 0),
            "proximity_km": round(float(haversine_km(current["lat"], current["lon"], d["lat"], d["lon"]))),
            "min_forecast_distance_km": f["min_distance_km"], "breakdown": f["breakdown"], "basis": BASIS,
            "shelters": int(sh.get("n", 0)), "shelter_capacity": int(sh.get("cap") or 0),
            "shelter_data_class": sh.get("dc"), "critical_infrastructure": None,
            "critical_infrastructure_note": "No infrastructure dataset loaded - upload one in Datasets.",
            "actions": action_plan(f["eta_hours"], _ACTION_LEVEL[fc]),
        })
    rows.sort(key=lambda r: (-r["score"], r["district"]))
    return rows


def landfall_estimate(ens, radius_km=100):
    """PROXY: first time an ensemble member comes within radius_km of a coastal district centroid."""
    lat, lon, _ = ens
    d = districts()
    d = d[d["coastal"] == 1].reset_index(drop=True)
    n, H = lat.shape
    dist = np.stack([haversine_km(lat, lon, r.lat, r.lon) for r in d.itertuples()], axis=-1)   # [n,H,C]
    near = dist.min(axis=2) <= radius_km
    ok = near.any(axis=1)
    if not ok.any():
        return {"p_landfall_within_48h": 0.0, "note": "No ensemble member reaches a covered coastal district."}
    first = near.argmax(axis=1)
    hrs = (first[ok] + 1) * STEP_H
    idx = dist[np.arange(n), first].argmin(axis=1)[ok]
    names = d["district"].values[idx]
    top = pd.Series(names).value_counts().index[0]
    return {"p_landfall_within_48h": round(float(ok.mean()), 2), "region": top,
            "state": d.loc[d["district"] == top, "state"].iloc[0],
            "window_h": [float(np.percentile(hrs, 10)), float(np.percentile(hrs, 90))],
            "method": f"PROXY: member within {radius_km} km of a coastal district centroid (no coastline geometry).",
            "uncertainty": "Window = 10th-90th percentile of ensemble members."}


def location_risk(lat, lon, ens, current, rows, settings):
    """Risk for an arbitrary point. Coordinates are used for this computation only and are not stored."""
    la, lo, w = ens
    dist = haversine_km(la, lo, lat, lon)
    hit = dist <= damage_radius_km(w)
    member_hit = hit.any(axis=1)
    prob = float(member_hit.mean())
    first = np.where(hit, np.arange(1, la.shape[1] + 1)[None], 99).min(axis=1)[member_hit] * STEP_H
    loc = locate(lat, lon)
    drow = next((r for r in rows if r["district"] == loc.get("district")), None)
    now_km = float(haversine_km(lat, lon, current["lat"], current["lon"]))
    return {"location": {"lat": round(lat, 3), "lon": round(lon, 3), **loc},
            "distance_to_centre_km": round(now_km),
            "closest_forecast_approach_km": round(float(dist.min())),
            "probability_in_hazard_footprint": round(prob, 2),
            "impact_window_h": None if not prob else [float(np.percentile(first, 10)), float(np.percentile(first, 90))],
            "district_risk": drow,
            "method": "Share of ensemble members whose wind-based footprint covers this point. "
                      "Distance alone is not used as the risk measure.",
            "disclaimer": "Model-based and unofficial. Follow IMD and local authority instructions."}
