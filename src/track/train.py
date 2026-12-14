"""Train, select and honestly evaluate the North-Indian-Ocean track/intensity model.

    python -m src.track.train [--csv data/raw/ibtracs.NI.list.v04r01.csv] [--test-from 2018]

Protocol (no leakage):
  * dev  = seasons < test_from   -> model selection by season-blocked cross-validation (GroupKFold on season)
  * test = seasons >= test_from  -> touched ONCE, after the model type/hyper-parameters are fixed
  * cone / ensemble spread = out-of-fold residual trajectories from dev CV (empirical, not assumed)
  * a lead time is declared SUPPORTED only if the model beats the best constant-velocity baseline on the test set
    with a storm-cluster bootstrap 95% CI that excludes zero. Intensity likewise vs persistence.
Outputs: data/processed/models/track_model.joblib  and  track_metrics.json  (never hand-edited).
Trusted-artifact note: joblib files are pickles; only load files you produced.
"""
import argparse
import datetime as dt
import hashlib
import json
import time
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.model_selection import GroupKFold

from src.ingest.storms import DEFAULT_IBTRACS, load_ibtracs
from src.track.predict import H, TrackModel, base_pred, build_xy, cv_baseline

MODEL_DIR = Path(__file__).resolve().parents[2] / "data" / "processed" / "models"
ARTIFACT, METRICS = MODEL_DIR / "track_model.joblib", MODEL_DIR / "track_metrics.json"
LEADS_H = [6 * k for k in range(1, H + 1)]
IMD = [(120, 6), (90, 5), (64, 4), (48, 3), (34, 2), (28, 1), (17, 0)]      # wind kt -> ordinal class (0 = below depression)


def imd_class(w):
    w = np.asarray(w)
    out = np.full(w.shape, -1)
    for thr, c in reversed(IMD):
        out = np.where(w >= thr, c, out)
    return out


def radial(pred, true):
    return np.hypot(pred[:, :H] - true[:, :H], pred[:, H:2 * H] - true[:, H:2 * H])         # km, [n, H]


def candidates():
    return {"ridge_a10": lambda: TrackModel("ridge", alpha=10), "ridge_a100": lambda: TrackModel("ridge", alpha=100),
            "ridge_a1000": lambda: TrackModel("ridge", alpha=1000), "hgb": lambda: TrackModel("hgb"),
            "blend": lambda: TrackModel("blend", alpha=100)}


def oof_predict(make, X, Y, seasons, k=5):
    P = np.zeros_like(Y)
    for tr, te in GroupKFold(n_splits=k).split(X, Y, groups=seasons):
        m = make().fit(X=X[tr], Y=Y[tr])
        P[te] = m.predict_delta(X[te])
    return P


def cluster_boot(groups, per_sample, n_boot=2000, seed=0):
    """Storm-cluster bootstrap CI of the mean of `per_sample` [n, L] (resampling whole storms)."""
    ids, inv = np.unique(groups, return_inverse=True)
    S = np.zeros((len(ids), per_sample.shape[1]))
    np.add.at(S, inv, per_sample)
    N = np.bincount(inv).astype(float)
    rng = np.random.default_rng(seed)
    draw = rng.integers(0, len(ids), (n_boot, len(ids)))
    est = S[draw].sum(1) / N[draw].sum(1, keepdims=True)
    return np.percentile(est, [2.5, 97.5], axis=0)


def main(csv=DEFAULT_IBTRACS, test_from=2018, out_dir=MODEL_DIR, seed=0):
    t0 = time.time()
    csv = Path(csv)
    data_sha = hashlib.sha256(csv.read_bytes()).hexdigest()
    storms = load_ibtracs(csv)
    X, Y, meta = build_xy(storms, with_meta=True)
    sid = np.array([m[0] for m in meta])
    season = np.array([m[1] for m in meta])
    dev, test = season < test_from, season >= test_from
    Xd, Yd, Xt, Yt = X[dev], Y[dev], X[test], Y[test]
    print(f"storms {storms.sid.nunique()} | samples dev {dev.sum()} test {test.sum()} "
          f"({len(set(sid[test]))} test storms, seasons >= {test_from})")

    # ---- baselines on dev (for selection context) ----------------------------------------------------
    cv12_dev = radial(np.concatenate([base_pred(Xd), np.zeros((len(Xd), H))], 1), Yd).mean(0)

    # ---- model selection: season-blocked CV on dev ---------------------------------------------------
    scores, oofs = {}, {}
    for name, make in candidates().items():
        P = oof_predict(make, Xd, Yd, season[dev])
        oofs[name] = P
        tr = radial(P, Yd).mean(0)
        wmae = np.abs(P[:, 2 * H:] - Yd[:, 2 * H:]).mean(0)
        scores[name] = {"track_km_by_lead": tr.round(1).tolist(), "mean_track_km": round(float(tr.mean()), 1),
                        "mean_wind_mae_kt": round(float(wmae.mean()), 2)}
        print(f"  CV {name:12s} mean track err {tr.mean():6.1f} km | wind MAE {wmae.mean():5.2f} kt")
    best = min(scores, key=lambda k: scores[k]["mean_track_km"])
    print(f"selected: {best}  (constant-velocity-12h baseline on dev: {cv12_dev.mean():.1f} km)")

    # ---- final model: fit on all dev, residuals = OOF of the chosen type -----------------------------
    resid = (Yd - np.concatenate([base_pred(Xd), np.zeros((len(Xd), H))], 1)) - oofs[best] + \
        np.concatenate([base_pred(Xd), np.zeros((len(Xd), H))], 1) * 0                       # truth - OOF prediction
    resid = Yd - (oofs[best])                                                                # [n, 3H] error trajectories
    model = candidates()[best]()
    model.resid = resid
    model.fit(X=Xd, Y=Yd)
    model.resid = resid                                                                      # keep OOF residuals

    # ---- test (touched once) -------------------------------------------------------------------------
    Pt = model.predict_delta(Xt)
    zero_w = np.zeros((len(Xt), H))
    base12 = np.concatenate([base_pred(Xt), zero_w], 1)
    base6 = np.concatenate([cv_baseline(Xt, which="u1"), zero_w], 1)
    e_m, e_12, e_6 = radial(Pt, Yt), radial(base12, Yt), radial(base6, Yt)
    g = sid[test]
    ci_m, ci_12 = cluster_boot(g, e_m), cluster_boot(g, e_12)
    ci_diff = cluster_boot(g, e_m - e_12)
    cone = {q: np.percentile(np.hypot(resid[:, :H], resid[:, H:2 * H]), q, axis=0) for q in (67, 90)}
    inside = {q: (e_m <= cone[q][None, :]).mean(0) for q in (67, 90)}
    w_true = Yt[:, 2 * H:]
    w_m, w_p = Pt[:, 2 * H:], np.zeros_like(w_true)
    ae_m, ae_p = np.abs(w_m - w_true), np.abs(w_p - w_true)
    ci_w_diff = cluster_boot(g, ae_m - ae_p)
    cur_w = Xt[:, 2]
    cls_true = imd_class(cur_w[:, None] + w_true)
    cls_m, cls_p = imd_class(np.clip(cur_w[:, None] + w_m, 10, 160)), imd_class(cur_w[:, None] + w_p)
    rows, supported, wind_supported = [], [], []
    for i, lead in enumerate(LEADS_H):
        beats = bool(e_m[:, i].mean() < e_12[:, i].mean() and ci_diff[1, i] < 0)
        w_beats = bool(ae_m[:, i].mean() < ae_p[:, i].mean() and ci_w_diff[1, i] < 0)
        if beats:
            supported.append(lead)
        if w_beats:
            wind_supported.append(lead)
        rows.append({
            "lead_h": lead, "n_cases": int(len(e_m)),
            "track_err_km_model": round(float(e_m[:, i].mean()), 1),
            "track_err_km_model_ci95": [round(float(ci_m[0, i]), 1), round(float(ci_m[1, i]), 1)],
            "track_err_km_median": round(float(np.median(e_m[:, i])), 1),
            "track_err_km_const_velocity": round(float(e_12[:, i].mean()), 1),
            "track_err_km_const_velocity_6h": round(float(e_6[:, i].mean()), 1),
            "track_diff_vs_cv_km_ci95": [round(float(ci_diff[0, i]), 1), round(float(ci_diff[1, i]), 1)],
            "track_skill_vs_cv_pct": round(float(100 * (1 - e_m[:, i].mean() / e_12[:, i].mean())), 1),
            "track_skill_validated": beats,
            "cone_p67_km": round(float(cone[67][i])), "cone_p90_km": round(float(cone[90][i])),
            "cone_coverage_p67_test": round(float(inside[67][i]), 2), "cone_coverage_p90_test": round(float(inside[90][i]), 2),
            "wind_mae_kt_model": round(float(ae_m[:, i].mean()), 1), "wind_mae_kt_persistence": round(float(ae_p[:, i].mean()), 1),
            "wind_rmse_kt_model": round(float(np.sqrt((ae_m[:, i] ** 2).mean())), 1),
            "wind_bias_kt_model": round(float((w_m[:, i] - w_true[:, i]).mean()), 1),
            "wind_diff_vs_persistence_ci95": [round(float(ci_w_diff[0, i]), 1), round(float(ci_w_diff[1, i]), 1)],
            "wind_skill_validated": w_beats,
            "imd_class_accuracy_model": round(float((cls_m[:, i] == cls_true[:, i]).mean()), 2),
            "imd_class_accuracy_persistence": round(float((cls_p[:, i] == cls_true[:, i]).mean()), 2),
            "imd_class_within_one_model": round(float((np.abs(cls_m[:, i] - cls_true[:, i]) <= 1).mean()), 2)})
    version = f"track-{dt.date.today():%Y%m%d}-{data_sha[:8]}"
    model.version = version
    metrics = {
        "model_version": version, "model_type": best, "trained_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "training_data": "IBTrACS v04r01 North Indian Ocean (real best-track data)", "data_sha256": data_sha,
        "synthetic": False, "n_storms_total": int(storms.sid.nunique()), "n_storms_test": int(len(set(g))),
        "n_samples_dev": int(dev.sum()), "n_samples_test": int(test.sum()),
        "split": f"dev = seasons 1982-{test_from - 1} (season-blocked 5-fold CV for selection and uncertainty); "
                 f"test = seasons {test_from}+ (held out, evaluated once)",
        "selection_cv": scores, "constant_velocity_12h_dev_mean_km": round(float(cv12_dev.mean()), 1),
        "supported_track_leads_h": supported, "supported_wind_leads_h": wind_supported,
        "results": rows,
        "wind_source_note": "Wind = IMD New Delhi where available, else WMO, else US 1-min x 0.93 (approx.). Inputs are "
                            "post-analysis best-track values; real-time operational inputs are noisier, so live skill "
                            "will likely be lower.",
        "limitations": ["Small sample (about 200 storms): intervals are wide; leads are enabled only when the CI excludes zero.",
                        "Best-track inputs are revised after the season; operational fixes are noisier.",
                        "No NWP, SST, shear or satellite inputs yet (Phases 3-6).",
                        "Not compared with IMD official forecasts: obtain IMD forecast verification before any claim of parity."],
        "runtime_s": round(time.time() - t0, 1)}
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    joblib.dump({"model": model, "version": version, "metrics_path": str(METRICS)}, out_dir / ARTIFACT.name)
    (out_dir / METRICS.name).write_text(json.dumps(metrics, indent=1))
    print(f"\nsupported track leads: {supported}   supported wind leads: {wind_supported}")
    for r in rows:
        print(f"  +{r['lead_h']:2d}h  model {r['track_err_km_model']:6.1f} km {r['track_err_km_model_ci95']}  "
              f"CV12 {r['track_err_km_const_velocity']:6.1f}  skill {r['track_skill_vs_cv_pct']:5.1f}%  "
              f"cone90 {r['cone_p90_km']:4d} (cov {r['cone_coverage_p90_test']:.2f}) | wind MAE {r['wind_mae_kt_model']:4.1f} vs pers {r['wind_mae_kt_persistence']:4.1f}")
    print(f"saved {out_dir / ARTIFACT.name}  ({metrics['runtime_s']} s)")
    return metrics


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(DEFAULT_IBTRACS))
    ap.add_argument("--test-from", type=int, default=2018)
    a = ap.parse_args()
    main(a.csv, a.test_from)
