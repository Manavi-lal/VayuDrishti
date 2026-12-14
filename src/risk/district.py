"""Impact score + district-level risk from the ensemble forecast.

For each district:
  probability  = fraction of ensemble members that pass within `radius_km`
                 (radius grows with wind: stronger storm = wider damaging area)
  severity     = predicted wind at closest approach, scaled by Saffir-Simpson-ish bands
  exposure     = log-scaled population
  score (0-100) = 100 * probability * severity * exposure_weight
Replace data/districts_sample.csv with real census/shapefile centroids.
"""
from pathlib import Path

import numpy as np
import pandas as pd

DISTRICTS = Path(__file__).resolve().parents[2] / "data" / "districts_sample.csv"
STEP_H = 6


def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371 * np.arcsin(np.sqrt(a))


def severity(wind_kt):
    """0..1 from wind speed (kt): TS 34, cyclone 64, severe 90, extreme 115+."""
    return np.interp(wind_kt, [0, 34, 64, 90, 115, 140], [0, 0.15, 0.4, 0.7, 0.9, 1.0])


def damage_radius_km(wind_kt):
    return 60 + 1.4 * wind_kt  # crude: ~110 km at 35 kt, ~215 km at 110 kt


def district_risk(ens_lat, ens_lon, ens_wind, districts=None):
    d = pd.read_csv(DISTRICTS) if districts is None else districts
    n, H = ens_lat.shape
    rows = []
    for _, r in d.iterrows():
        dist = haversine_km(ens_lat, ens_lon, r["lat"], r["lon"])      # [n, H]
        rad = damage_radius_km(ens_wind)
        hit = dist <= rad                                               # [n, H]
        member_hit = hit.any(axis=1)
        prob = member_hit.mean()
        if prob == 0:
            rows.append((r["district"], r["state"], 0.0, 0.0, None, None, int(r["population"])))
            continue
        first = np.where(hit, np.arange(1, H + 1)[None], 99).min(axis=1)  # step index
        eta_h = float(np.median(first[member_hit]) * STEP_H)
        worst_wind = float(np.median(ens_wind[hit]))
        expo = np.clip(np.log10(r["population"]) - 5, 0, 2) / 2          # 100k->0, 10M->1
        score = 100 * prob * severity(worst_wind) * (0.5 + 0.5 * expo)
        rows.append((r["district"], r["state"], round(score, 1), round(prob, 2),
                     eta_h, round(worst_wind), int(r["population"])))
    cols = ["district", "state", "impact_score", "probability", "eta_hours", "wind_kt", "population"]
    return pd.DataFrame(rows, columns=cols).sort_values("impact_score", ascending=False, ignore_index=True)


def level(score):
    return "EXTREME" if score >= 60 else "HIGH" if score >= 35 else "MODERATE" if score >= 15 else "LOW"
