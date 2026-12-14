"""Detection (observation-based + experimental satellite threshold), IMD classification, tracking."""
import math

import numpy as np
from scipy import ndimage

from src.risk.district import haversine_km

# IMD scale (3-minute sustained wind, knots). NOTE: IBTrACS USA winds are 1-minute; treat as approximate.
IMD_CLASSES = [(120, "Super Cyclonic Storm"), (90, "Extremely Severe Cyclonic Storm"),
               (64, "Very Severe Cyclonic Storm"), (48, "Severe Cyclonic Storm"),
               (34, "Cyclonic Storm"), (28, "Deep Depression"), (17, "Depression"),
               (0, "Low Pressure Area / Disturbance")]
AMBIENT_HPA = 1010.0


def classify(wind_kt):
    if wind_kt is None:
        return None
    for lo, name in IMD_CLASSES:
        if wind_kt >= lo:
            return name


def bearing_deg(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def compass(b):
    pts = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return pts[int((b + 11.25) // 22.5) % 16]


def detect_from_observations(obs):
    """obs: list of observation dicts (oldest first). Returns an automated detection record.
    This is an AUTOMATED model/rule output - not an official IMD classification."""
    if not obs:
        return {"detected": False, "reason": "no observations"}
    last = obs[-1]
    evidence, missing = [], []
    wind, pres = last.get("wind_kt"), last.get("pressure_hpa")
    if wind is None:
        missing.append("wind_kt")
    else:
        evidence.append(f"max sustained wind {wind:.0f} kt")
    if pres is None:
        missing.append("pressure_hpa")
    else:
        evidence.append(f"central pressure {pres:.0f} hPa ({AMBIENT_HPA - pres:.0f} hPa below ambient {AMBIENT_HPA:.0f})")
    trend = None
    if len(obs) >= 3 and obs[-3].get("wind_kt") is not None and wind is not None:
        d = wind - obs[-3]["wind_kt"]
        trend = "intensifying" if d > 5 else "weakening" if d < -5 else "steady"
        evidence.append(f"12 h wind change {d:+.0f} kt ({trend})")
    cls = classify(wind)
    detected = bool(wind is not None and wind >= 17) or bool(pres is not None and AMBIENT_HPA - pres >= 4)
    quality = last.get("quality", "UNKNOWN")
    conf = 0.35 + 0.25 * (wind is not None) + 0.2 * (pres is not None) + 0.1 * (len(obs) >= 5) \
        + 0.1 * (quality not in ("UNKNOWN", "DEMO", "LOW"))
    return {"detected": detected, "classification": cls, "confidence": round(min(conf, 0.95), 2),
            "trend": trend, "evidence": evidence, "missing_variables": missing,
            "official_classification": False, "data_class": last.get("data_class"),
            "note": "Automated rule-based detection from observations; not an official IMD classification."}


def detect_cloud_mass(bt_kelvin, threshold_k=235.0, deg_per_px=None, origin_lat=None, origin_lon=None):
    """EXPERIMENTAL satellite step: find the largest cold-cloud-top region in an IR brightness-
    temperature array (2-D, Kelvin). Not a trained model; requires a cyclone-centred crop."""
    a = np.asarray(bt_kelvin, dtype=float)
    if a.ndim != 2 or a.size == 0:
        raise ValueError("expected a 2-D brightness temperature array")
    mask = a < threshold_k
    lab, n = ndimage.label(mask)
    if n == 0:
        return {"detected": False, "reason": f"no pixels colder than {threshold_k} K", "experimental": True}
    sizes = ndimage.sum(mask, lab, range(1, n + 1))
    k = int(np.argmax(sizes)) + 1
    comp = lab == k
    cy, cx = ndimage.center_of_mass(comp)
    out = {"detected": True, "experimental": True, "threshold_k": threshold_k,
           "centre_px": [round(cx, 1), round(cy, 1)], "area_px": int(sizes[k - 1]),
           "cold_fraction": round(float(comp.mean()), 3), "min_bt_k": float(a[comp].min()),
           "mean_bt_k": round(float(a[comp].mean()), 1), "n_regions": int(n),
           "note": "Threshold-based; not a trained model."}
    if deg_per_px and origin_lat is not None:   # origin = lat/lon of the top-left pixel
        out["centre_lat"] = round(origin_lat - cy * deg_per_px, 3)
        out["centre_lon"] = round(origin_lon + cx * deg_per_px, 3)
    return out


def track_metrics(obs):
    """History, translation speed/direction, distance travelled, intensity changes."""
    if len(obs) < 2:
        return {"n_fixes": len(obs), "note": "need >= 2 fixes"}
    pts = [(o["lat"], o["lon"]) for o in obs]
    seg_km = [float(haversine_km(a[0], a[1], b[0], b[1])) for a, b in zip(pts[:-1], pts[1:])]
    hrs = 6.0
    last_b = bearing_deg(*pts[-2], *pts[-1])
    w = [o.get("wind_kt") for o in obs]
    p = [o.get("pressure_hpa") for o in obs]
    return {
        "n_fixes": len(obs), "origin": {"lat": pts[0][0], "lon": pts[0][1], "time": obs[0]["obs_time"]},
        "current": {"lat": pts[-1][0], "lon": pts[-1][1], "time": obs[-1]["obs_time"]},
        "speed_kmh": round(seg_km[-1] / hrs, 1), "direction_deg": round(last_b),
        "direction": compass(last_b), "distance_travelled_km": round(sum(seg_km)),
        "wind_change_6h_kt": None if w[-1] is None or w[-2] is None else round(w[-1] - w[-2], 1),
        "pressure_change_6h_hpa": None if p[-1] is None or p[-2] is None else round(p[-1] - p[-2], 1),
        "history": [{"time": o["obs_time"], "lat": o["lat"], "lon": o["lon"], "wind_kt": o.get("wind_kt"),
                     "pressure_hpa": o.get("pressure_hpa"), "data_class": o.get("data_class")} for o in obs],
    }
