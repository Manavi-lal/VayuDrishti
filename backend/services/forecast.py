"""Track + intensity forecasting (wraps src.track.predict) with an empirical uncertainty cone.

The model is a STATISTICAL baseline trained on real IBTrACS North-Indian-Ocean tracks. Which lead times are
shown, and whether intensity is shown, is decided from held-out test results stored in track_metrics.json
(see src/track/train.py), never hard-coded. It is an EXPERIMENTAL estimate, clearly less accurate than the
official IMD forecast (see data/reference/imd_verification.json), and must be presented as such.
"""
import hashlib
import json
import threading

import numpy as np
import pandas as pd

from src.pipeline import train_model
from src.risk.district import haversine_km
from src.track import train as T
from .. import db
from ..config import ROOT
from .detect_track import bearing_deg, classify, compass

KEY_LEADS = [6, 12, 24, 48, 72]            # leads listed in the forecast table (if validated)
ALL_LEADS = [6, 12, 24, 48, 72, 96, 120]
RISK_STEPS = 8                              # district risk / landfall / alerts use the first 48 h of the ensemble
FALLBACK_LEADS = [6, 12, 24, 48]            # synthetic fallback model only; no validated skill
_lock = threading.Lock()
_model = None
_source = None


def get_model():
    global _model, _source
    with _lock:
        if _model is None:
            _model, _source = train_model()
            _register(_model)
        return _model, _source


def retrain():
    """Re-train from the IBTrACS CSV (slow, ~30 s). Replaces the saved artifact."""
    global _model, _source
    with _lock:
        T.ARTIFACT.unlink(missing_ok=True)
        _model, _source = train_model()
        _register(_model)


def metrics(model=None):
    """Stored held-out evaluation for the loaded model, or None (synthetic fallback / no artifact)."""
    model = model or get_model()[0]
    if not T.METRICS.exists():
        return None
    m = json.loads(T.METRICS.read_text())
    return m if m.get("model_version") == getattr(model, "version", None) else None


def _register(model):
    """Record the model version and its evaluation in the model registry (best effort)."""
    m = metrics(model)
    if not m:
        return
    try:
        sha = hashlib.sha256(T.ARTIFACT.read_bytes()).hexdigest()
        db.x("INSERT OR IGNORE INTO model_versions(name,version,created_at,artifact_sha256,training_data,metrics,status) "
             "VALUES(?,?,?,?,?,?,?)", ("track_intensity", m["model_version"], m["trained_at"], sha,
                                       m["training_data"], json.dumps(m), "active"))
    except Exception:
        pass


def obs_to_df(obs):
    df = pd.DataFrame(obs)[["lat", "lon", "wind_kt", "obs_time"]].copy()
    df["wind_kt"] = df["wind_kt"].astype(float).ffill().fillna(25.0)
    df["time"] = pd.to_datetime(df.pop("obs_time"), errors="coerce", utc=True).dt.tz_localize(None)
    return df


def official_reference():
    p = ROOT / "data" / "reference" / "imd_verification.json"
    return json.loads(p.read_text()) if p.exists() else None


def make_forecast(obs):
    """obs: observation dicts (oldest first, >=3). Returns dict incl. raw ensemble under key 'ens'."""
    if len(obs) < 3:
        raise ValueError("need at least 3 observations to forecast")
    model, source = get_model()
    m = metrics(model)
    supported = m["supported_track_leads_h"] if m else FALLBACK_LEADS
    wind_ok = set(m["supported_wind_leads_h"]) if m else set()
    last = obs[-1]
    seed = int(hashlib.sha256(f"{last['lat']:.3f},{last['lon']:.3f},{len(obs)}".encode()).hexdigest()[:8], 16)
    lat, lon, wind = model.predict_ensemble(obs_to_df(obs), seed=seed)       # reproducible for same inputs
    mlat, mlon, mw = np.median(lat, 0), np.median(lon, 0), np.median(wind, 0)
    steps = []
    for lead in [x for x in KEY_LEADS if x in supported]:
        i = lead // 6 - 1
        d = haversine_km(lat[:, i], lon[:, i], mlat[i], mlon[i])
        wv = lead in wind_ok
        steps.append({"lead_h": lead, "lat": round(float(mlat[i]), 3), "lon": round(float(mlon[i]), 3),
                      "wind_kt": round(float(mw[i])), "wind_p10": round(float(np.percentile(wind[:, i], 10))),
                      "wind_p90": round(float(np.percentile(wind[:, i], 90))), "wind_validated": wv,
                      "cone_radius_km": round(float(np.percentile(d, 90))),
                      "category": classify(float(mw[i])) if wv else None})
    cur = obs[-1]
    i24 = 3
    brg = bearing_deg(cur["lat"], cur["lon"], float(mlat[i24]), float(mlon[i24]))
    ev = {r["lead_h"]: r for r in (m or {}).get("results", [])}
    return {
        "model": f"{getattr(model, 'kind', 'statistical')} regression on constant-velocity baseline (experimental)",
        "model_version": getattr(model, "version", None), "training_data": source,
        "forecast_class": "EXPERIMENTAL statistical estimate - not an official forecast",
        "data_class": "forecast", "issued_at": cur["obs_time"], "basis_obs_time": cur["obs_time"],
        "steps": steps, "unsupported_leads_h": [h for h in ALL_LEADS if h not in supported],
        "validation": {"evaluated": bool(m), "test_seasons": m["split"] if m else None,
                       "leads": [{"lead_h": h, "test_track_error_km": ev[h]["track_err_km_model"],
                                  "baseline_error_km": ev[h]["track_err_km_const_velocity"],
                                  "skill_pct": ev[h]["track_skill_vs_cv_pct"]} for h in supported if h in ev]},
        "official_reference": official_reference(),
        "movement": {"direction_deg": round(brg), "direction": compass(brg)},
        "intensity_change_24h_kt": round(float(mw[i24]) - float(cur.get("wind_kt") or 0)),
        "cone_note": "Cone radius = 90th percentile of error trajectories from season-blocked cross-validation on "
                     "historical storms (empirical). About 9 in 10 past forecasts fell inside it; it does not "
                     "guarantee any particular storm will.",
        "limitations": (["Statistical model on historical best tracks; no NWP, SST, shear or satellite input yet.",
                         "Track errors on held-out 2018+ storms are roughly 1.6-2.7x those of the official IMD forecast: "
                         "use IMD/RSMC advisories for decisions.",
                         "Intensity is shown only at lead times where it beat persistence on held-out storms.",
                         "Trained on revised best-track data; real-time inputs are noisier, so live skill is lower."]
                        if m else ["SYNTHETIC fallback model: no validated skill. Load IBTrACS and train "
                                   "(python -m src.track.train)."]),
        "ens": tuple(a[:, :RISK_STEPS] for a in (lat, lon, wind)),
    }


def public(fc):
    return {k: v for k, v in fc.items() if k != "ens"}


def backtest():
    """Held-out evaluation written by src/track/train.py (nothing here is hard-coded)."""
    m = metrics()
    if not m:
        return {"error": "No held-out evaluation available. Place the IBTrACS NI CSV in data/raw/ and run "
                         "`python -m src.track.train`.", "synthetic": True,
                "training_data": get_model()[1]}
    return {**m, "n_train_storms": m["n_storms_total"] - m["n_storms_test"], "n_test_storms": m["n_storms_test"], "n_cases": m["n_samples_test"],
            "warning": "Computed on real IBTrACS best tracks with a held-out final test period. Statistical baseline: far "
                       "less accurate than the official IMD forecast (see reference). No satellite/NWP inputs yet.",
            "official_reference": official_reference()}
