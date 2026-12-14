"""Tests for the real-data track/intensity model: data hygiene, leakage guards, evaluation integrity."""
import json

import joblib
import numpy as np
import pandas as pd
import pytest

from src.ingest.storms import DEFAULT_IBTRACS, load_ibtracs
from src.track import train as T
from src.track.predict import H, TrackModel, build_xy, features, from_km, to_km

needs_csv = pytest.mark.skipif(not DEFAULT_IBTRACS.exists(), reason="IBTrACS CSV not present")
needs_model = pytest.mark.skipif(not T.ARTIFACT.exists(), reason="trained artifact not present")


def storm(n=30, sid="S1", season=2020):
    t = pd.date_range("2020-05-10", periods=n, freq="6h")
    return pd.DataFrame({"sid": sid, "season": season, "time": t, "lat": 12 + 0.3 * np.arange(n),
                         "lon": 88 - 0.1 * np.arange(n), "wind_kt": 30 + np.arange(n) % 7})


@needs_csv
def test_loader_hygiene():
    s = load_ibtracs(DEFAULT_IBTRACS)
    assert s.lon.max() <= 110 and s.lon.min() >= 40 and s.season.min() >= 1982
    assert s.groupby("sid").wind_kt.max().min() >= 28 and s.groupby("sid").size().min() >= 15
    assert set(s.wind_src) <= {"IMD", "WMO", "USA_converted", "interpolated"}
    steps = s.groupby("sid").time.diff().dropna().dt.total_seconds() / 3600
    assert (steps == 6).all()                                  # no gaps: contiguous 6-hourly tracks
    assert s.wind_kt.between(5, 180).all() and s.lat.between(-5, 40).all()
    assert s.interpolated.mean() < 0.05                        # interpolation is rare and flagged


def test_km_roundtrip():
    dx, dy = to_km(15.0, 85.0, 17.2, 83.1)
    la, lo = from_km(15.0, 85.0, dx, dy)
    assert abs(la - 17.2) < 1e-6 and abs(lo - 83.1) < 1e-6


def test_features_use_only_history():
    s = storm()
    X, Y, meta = build_xy(s, with_meta=True)
    s2 = s.copy()
    s2.loc[s2.index[10]:, ["lat", "lon", "wind_kt"]] += 5          # corrupt the future after fix 9
    X2, _, meta2 = build_xy(s2, with_meta=True)
    i = [m[2] for m in meta].index(9)
    assert np.allclose(X[i], X2[i])                                 # features at t=9 unchanged by later fixes
    assert Y.shape[1] == 3 * H and len(X) == len(s) - H - 2


def test_targets_are_relative_displacements():
    s = storm()
    X, Y, meta = build_xy(s, with_meta=True)
    t = meta[0][2]
    dx, dy = to_km(s.lat[t], s.lon[t], s.lat[t + 1], s.lon[t + 1])
    assert Y[0, 0] == pytest.approx(dx) and Y[0, H] == pytest.approx(dy)
    assert Y[0, 2 * H] == pytest.approx(s.wind_kt[t + 1] - s.wind_kt[t])


def test_cluster_bootstrap_ci_contains_mean_and_shrinks():
    rng = np.random.default_rng(0)
    small_g, big_g = np.repeat(np.arange(10), 5), np.repeat(np.arange(200), 5)
    for g in (small_g, big_g):
        x = rng.normal(100, 20, (len(g), 1))
        lo, hi = T.cluster_boot(g, x, n_boot=500)
        assert lo[0] < x.mean() < hi[0]
    w_small = np.subtract(*T.cluster_boot(small_g, rng.normal(0, 20, (50, 1)), 500)[::-1])
    w_big = np.subtract(*T.cluster_boot(big_g, rng.normal(0, 20, (1000, 1)), 500)[::-1])
    assert w_big[0] < w_small[0]


def test_imd_class_bins():
    assert T.imd_class(np.array([10, 17, 28, 34, 48, 64, 90, 120])).tolist() == [-1, 0, 1, 2, 3, 4, 5, 6]


@needs_model
def test_artifact_and_metrics_consistent():
    art = joblib.load(T.ARTIFACT)
    m = json.loads(T.METRICS.read_text())
    assert art["version"] == m["model_version"] and m["synthetic"] is False
    assert len(m["results"]) == H and m["n_storms_test"] > 20
    assert "held out" in m["split"] and m["data_sha256"]


@needs_model
def test_supported_leads_follow_the_evidence_rule():
    m = json.loads(T.METRICS.read_text())
    for r in m["results"]:
        beats = r["track_err_km_model"] < r["track_err_km_const_velocity"] and r["track_diff_vs_cv_km_ci95"][1] < 0
        assert r["track_skill_validated"] == beats and (r["lead_h"] in m["supported_track_leads_h"]) == beats
        wbeats = r["wind_mae_kt_model"] < r["wind_mae_kt_persistence"] and r["wind_diff_vs_persistence_ci95"][1] < 0
        assert (r["lead_h"] in m["supported_wind_leads_h"]) == wbeats


@needs_model
def test_cone_is_empirically_calibrated_on_test_period():
    m = json.loads(T.METRICS.read_text())
    cov90 = [r["cone_coverage_p90_test"] for r in m["results"]]
    cov67 = [r["cone_coverage_p67_test"] for r in m["results"]]
    assert all(0.80 <= c <= 1.0 for c in cov90) and all(0.55 <= c <= 0.90 for c in cov67)
    errs = [r["track_err_km_model"] for r in m["results"]]
    assert errs == sorted(errs)                                   # error grows with lead time


@needs_model
def test_selected_on_dev_cv_not_test():
    m = json.loads(T.METRICS.read_text())
    best = min(m["selection_cv"], key=lambda k: m["selection_cv"][k]["mean_track_km"])
    assert m["model_type"] == best                                # choice made from dev CV scores only


@needs_model
def test_ensemble_shape_reproducible_and_seed_sensitive():
    model = joblib.load(T.ARTIFACT)["model"]
    obs = storm(8)
    a, b = model.predict_ensemble(obs, seed=1), model.predict_ensemble(obs, seed=1)
    c = model.predict_ensemble(obs, seed=2)
    assert a[0].shape == (model.n_members, H) and all(np.array_equal(x, y) for x, y in zip(a, b))
    assert not np.array_equal(a[0], c[0])
    assert np.isfinite(a[0]).all() and (a[2] >= 10).all() and (a[2] <= 160).all()


def test_model_needs_enough_samples():
    with pytest.raises(ValueError):
        TrackModel("ridge").fit(X=np.zeros((10, 14)), Y=np.zeros((10, 3 * H)))


def test_model_registry_endpoint(anon, met):
    assert anon.get("/api/models").status_code == 401
    rows = met.get("/api/models").json()
    assert rows and rows[0]["name"] == "track_intensity" and rows[0]["held_out"]["supported_track_leads_h"]
