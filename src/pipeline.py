"""End-to-end pipeline: observed fixes -> forecast ensemble -> district risk -> actions.

    python -m src.pipeline          # runs a replay and prints the result + timing
"""
import time

import numpy as np

from src.actions.rules import action_plan
from src.ingest.storms import load_storms, replay_storm
from src.risk.district import district_risk, level
from src.track.predict import TrackModel


def train_model():
    """Saved model artifact if present; else train on IBTrACS if the CSV is present; else a SYNTHETIC fallback
    (labelled as such, with no validated skill)."""
    import joblib
    from src.ingest.storms import DEFAULT_IBTRACS
    from src.track import train as T
    if not T.ARTIFACT.exists() and DEFAULT_IBTRACS.exists():
        T.main()
    if T.ARTIFACT.exists():
        art = joblib.load(T.ARTIFACT)                      # trusted local artifact produced by src.track.train
        return art["model"], f"IBTrACS NI (real best tracks), model {art['version']}"
    storms, source = load_storms()
    m = TrackModel("ridge", alpha=100).fit(storms)
    m.version = "synthetic-fallback"
    return m, source


def run(model, observed):
    """observed: DataFrame of fixes up to 'now'. Returns a result dict."""
    t0 = time.perf_counter()
    lat, lon, wind = (a[:, :8] for a in model.predict_ensemble(observed))     # risk/actions use a 48 h horizon
    risk = district_risk(lat, lon, wind)
    risk["level"] = risk["impact_score"].map(level)
    risk["actions"] = [action_plan(e if e == e else None, l) for e, l in zip(risk["eta_hours"], risk["level"])]
    return {
        "ens_lat": lat, "ens_lon": lon, "ens_wind": wind,
        "median_lat": np.median(lat, 0), "median_lon": np.median(lon, 0),
        "median_wind": np.median(wind, 0),
        "risk": risk, "runtime_s": time.perf_counter() - t0,
    }


if __name__ == "__main__":
    model, source = train_model()
    storm = replay_storm()
    now = 10  # pretend we are at fix #10 of the replay
    res = run(model, storm.iloc[: now + 1])
    print("data:", source, "| forecast+risk runtime: %.3f s" % res["runtime_s"])
    print(res["risk"].head(6)[["district", "level", "impact_score", "probability", "eta_hours", "wind_kt"]])
    top = res["risk"].iloc[0]
    print(f"\nTop district: {top['district']} (ETA {top['eta_hours']} h)")
    for a in top["actions"]:
        print("  -", a)
    truth = storm.iloc[now + 1: now + 9]
    from src.risk.district import haversine_km
    err = haversine_km(res["median_lat"][: len(truth)], res["median_lon"][: len(truth)],
                       truth["lat"].values, truth["lon"].values)
    print("\nTrack error km at +6..+48h:", np.round(err).astype(int))
