"""Track + intensity forecaster for the North Indian Ocean (6-hourly, 6..72 h).

Works in kilometres (east/north displacement) so one model serves all latitudes.
Point forecast = constant-velocity baseline + learned correction (ridge, gradient boosting, or their mean).
Uncertainty = out-of-fold residual TRAJECTORIES from season-blocked cross-validation: an ensemble member is the
point forecast plus one real historical error trajectory, so spread is empirical (not assumed) and errors stay
correlated across lead times. Which model type and which leads are shown is decided by src/track/train.py from
held-out results - never hard-coded.

Interface kept from the earlier baseline:  TrackModel.fit(storms_df) ; predict_ensemble(obs_df, seed) ->
(lat[n,H], lon[n,H], wind[n,H]).
"""
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

H = 12                       # 12 x 6 h = 72 h
HORIZONS = H                 # backwards-compatible name
KM_LAT, KM_LON = 110.57, 111.32
FEATURES = ["lat", "lon", "wind", "u1", "v1", "u2", "v2", "u4", "v4", "dw1", "dw2", "dw4", "sin_doy", "cos_doy"]


def to_km(lat0, lon0, lat1, lon1):
    mid = np.deg2rad((lat0 + lat1) / 2)
    return (lon1 - lon0) * KM_LON * np.cos(mid), (lat1 - lat0) * KM_LAT


def from_km(lat0, lon0, dx, dy):
    lat1 = lat0 + dy / KM_LAT
    mid = np.deg2rad((lat0 + lat1) / 2)
    return lat1, lon0 + dx / (KM_LON * np.cos(mid))


def features(lat, lon, w, t, doy):
    """Feature vector at index t from history up to t. Lag motions use min(lag, t) steps so >=2 fixes suffice."""
    f = [lat[t], lon[t], w[t]]
    for lag in (1, 2, 4):
        m = min(lag, t)
        dx, dy = to_km(lat[t - m], lon[t - m], lat[t], lon[t])
        f += [dx / m, dy / m]                                  # km per 6 h
    for lag in (1, 2, 4):
        m = min(lag, t)
        f.append((w[t] - w[t - m]) / m)
    ang = 2 * np.pi * doy / 365.25
    return f + [np.sin(ang), np.cos(ang)]


def build_xy(storms, with_meta=False):
    """X: features; Y: [dx_1..dx_H, dy_1..dy_H, dw_1..dw_H] relative to the fix at t."""
    X, Y, meta = [], [], []
    for sid, g in storms.groupby("sid", sort=False):
        lat, lon, w = g["lat"].values, g["lon"].values, g["wind_kt"].values
        doy = g["time"].dt.dayofyear.values
        season = int(g["season"].iloc[0]) if "season" in g else int(g["time"].dt.year.iloc[0])
        for t in range(2, len(g) - H):
            X.append(features(lat, lon, w, t, doy[t]))
            dx, dy = to_km(lat[t], lon[t], lat[t + 1:t + 1 + H], lon[t + 1:t + 1 + H])
            Y.append(np.concatenate([dx, dy, w[t + 1:t + 1 + H] - w[t]]))
            meta.append((sid, season, t))
    X, Y = np.array(X, float), np.array(Y, float)
    return (X, Y, meta) if with_meta else (X, Y)


def cv_baseline(X, k_steps=1, which="u1"):
    """Constant-velocity displacement baseline (km) for leads 1..H, from the 6 h (u1,v1) or 12 h (u2,v2) motion."""
    i = FEATURES.index(which)
    u, v = X[:, i], X[:, i + 1]
    k = np.arange(1, H + 1)
    return np.concatenate([u[:, None] * k, v[:, None] * k], axis=1)          # [dx_1..dx_H, dy_1..dy_H]


def base_pred(X):
    return cv_baseline(X, which="u2")                                        # smoother 12 h motion


class TrackModel:
    """kind: 'ridge' | 'hgb' | 'blend'. Learns residual relative to the 12 h constant-velocity baseline
    for position, and the change in wind for intensity."""

    def __init__(self, kind="blend", alpha=100.0, n_members=60, seed=0):
        self.kind, self.alpha, self.n_members, self.seed = kind, alpha, n_members, seed
        self.resid = None                   # out-of-fold residual trajectories (n, 3H), set by train.py
        self.version, self.meta = "unfitted", {}

    # ---- fitting ---------------------------------------------------------------
    def _target(self, X, Y):
        return Y - np.concatenate([base_pred(X), np.zeros((len(X), H))], axis=1)

    def fit(self, storms=None, X=None, Y=None):
        if X is None:
            X, Y = build_xy(storms)
        if len(X) < 50:
            raise ValueError(f"only {len(X)} training samples")
        R = self._target(X, Y)
        self.mu, self.sd = X.mean(0), X.std(0) + 1e-6
        Xn = (X - self.mu) / self.sd
        self.ridge = Ridge(alpha=self.alpha).fit(Xn, R) if self.kind in ("ridge", "blend") else None
        self.gbm = None
        if self.kind in ("hgb", "blend"):
            self.gbm = [HistGradientBoostingRegressor(max_depth=3, learning_rate=0.05, max_iter=150,
                                                      min_samples_leaf=30, l2_regularization=1.0, random_state=self.seed
                                                      ).fit(Xn, R[:, j]) for j in range(3 * H)]
        if self.resid is None:              # fallback if train.py did not supply OOF residuals
            self.resid = R - self._raw(Xn)
        return self

    def _raw(self, Xn):
        parts = []
        if self.ridge is not None:
            parts.append(self.ridge.predict(Xn))
        if self.gbm is not None:
            parts.append(np.column_stack([m.predict(Xn) for m in self.gbm]))
        return np.mean(parts, axis=0)

    def predict_delta(self, X):
        """Point forecast displacement [dx(H), dy(H), dw(H)] for feature rows X."""
        Xn = (np.atleast_2d(X) - self.mu) / self.sd
        return np.concatenate([base_pred(np.atleast_2d(X)), np.zeros((len(Xn), H))], axis=1) + self._raw(Xn)

    # ---- ensemble --------------------------------------------------------------
    def predict_ensemble(self, obs, seed=None):
        """obs: DataFrame (lat, lon, wind_kt [, time]) of 6-hourly fixes, oldest first (>=3 rows)."""
        lat, lon, w = obs["lat"].values, obs["lon"].values, obs["wind_kt"].values
        t = len(obs) - 1
        doy = obs["time"].dt.dayofyear.values[t] if "time" in obs else 200
        x = np.array(features(lat, lon, w, t, doy), float)
        d = self.predict_delta(x)[0]
        rng = np.random.default_rng(self.seed if seed is None else seed)
        res = self.resid[rng.integers(0, len(self.resid), self.n_members)]
        d = d[None, :] + res
        la, lo = from_km(lat[t], lon[t], d[:, :H], d[:, H:2 * H])
        return la, lo, np.clip(w[t] + d[:, 2 * H:], 10, 160)
