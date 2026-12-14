"""Storm track loading.

Real data : IBTrACS North Indian Ocean CSV (ground-truth best tracks).
Fallback  : synthetic storms so the whole pipeline runs before you have data.

All loaders return a DataFrame with columns:
    sid, name, time, lat, lon, wind_kt     (6-hourly, sorted by time)
"""
from pathlib import Path

import numpy as np
import pandas as pd

IBTRACS_URL = (
    "https://www.ncei.noaa.gov/data/international-best-track-archive-for-climate-"
    "stewardship-ibtracs/v04r01/access/csv/ibtracs.NI.list.v04r01.csv"
)
DEFAULT_IBTRACS = Path(__file__).resolve().parents[2] / "data" / "raw" / "ibtracs.NI.list.v04r01.csv"


# India scope: North Indian Ocean + surrounding land (lat_min, lat_max, lon_min, lon_max)
NIO_WINDOW = (0.0, 35.0, 40.0, 110.0)


USA_TO_10MIN = 0.93     # 1-min -> 10-min sustained wind (WMO guideline factor, approximate)


def load_ibtracs(path=DEFAULT_IBTRACS, min_steps=15, min_peak_kt=28, min_year=1982, max_interp_steps=2):
    """Load IBTrACS North Indian Ocean CSV -> clean 6-hourly storm tracks.

    Wind priority (per fix): IMD New Delhi (NEWDELHI_WIND) -> WMO_WIND -> USA_WIND x 0.93 (converted, flagged).
    Gaps of <= `max_interp_steps` 6-h steps are interpolated (flagged); longer gaps split the storm and only
    the longest unbroken run is kept. Pre-`min_year` data is dropped (sparse winds / weak satellite coverage).
    Columns: sid, name, time, lat, lon, wind_kt, season, wind_src, interpolated.
    """
    cols = ["SID", "SEASON", "NAME", "ISO_TIME", "LAT", "LON", "NEWDELHI_WIND", "WMO_WIND", "USA_WIND"]
    df = pd.read_csv(path, skiprows=[1], usecols=cols, low_memory=False, na_values=[" ", ""])
    df["time"] = pd.to_datetime(df["ISO_TIME"], errors="coerce")
    for c in ["LAT", "LON", "NEWDELHI_WIND", "WMO_WIND", "USA_WIND"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["time", "LAT", "LON"])
    df = df[df["time"].dt.hour.isin([0, 6, 12, 18]) & (df["time"].dt.minute == 0)]
    df = df[df["time"].dt.year >= min_year]
    # keep North Indian Ocean systems only (the file also holds Western Pacific storms that cross over)
    far = df.groupby("SID")["LON"].transform("max") > 110
    df = df[~far]
    w = df["NEWDELHI_WIND"].copy()
    src = pd.Series(np.where(w.notna(), "IMD", ""), index=df.index)
    m = w.isna() & df["WMO_WIND"].notna()
    w[m], src[m] = df.loc[m, "WMO_WIND"], "WMO"
    m = w.isna() & df["USA_WIND"].notna()
    w[m], src[m] = df.loc[m, "USA_WIND"] * USA_TO_10MIN, "USA_converted"
    df = df.assign(wind_kt=w, wind_src=src).drop_duplicates(["SID", "time"])
    out = []
    for sid, g in df.groupby("SID"):
        g = g.sort_values("time").set_index("time")
        grid = g.reindex(pd.date_range(g.index[0], g.index[-1], freq="6h"))
        interp = grid["LAT"].isna() | grid["wind_kt"].isna()
        for c in ("LAT", "LON", "wind_kt"):
            grid[c] = grid[c].interpolate(limit=max_interp_steps, limit_area="inside")
        ok = grid[["LAT", "LON", "wind_kt"]].notna().all(axis=1)
        run = (ok != ok.shift()).cumsum()
        best = max((r for _, r in grid[ok].groupby(run[ok])), key=len, default=None)
        if best is None or len(best) < min_steps or best["wind_kt"].max() < min_peak_kt:
            continue
        best = best.assign(sid=sid, name=g["NAME"].iloc[0], interpolated=interp[best.index].values,
                           season=int(g["SEASON"].iloc[0]),
                           wind_src=best["wind_src"].fillna("interpolated").replace("", "interpolated"))
        out.append(best.rename(columns={"LAT": "lat", "LON": "lon"}).rename_axis("time").reset_index())
    if not out:
        raise ValueError("no usable storms in IBTrACS file")
    res = pd.concat(out, ignore_index=True)[["sid", "name", "time", "lat", "lon", "wind_kt", "season", "wind_src", "interpolated"]]
    return res.sort_values(["sid", "time"]).reset_index(drop=True)


def synthetic_storm(seed, n_steps=24, heading=None, start=None):
    """A fake but plausible Bay-of-Bengal storm: intensifies, curves, decays."""
    rng = np.random.default_rng(seed)
    lat, lon = start or (rng.uniform(9, 14), rng.uniform(84, 92))
    heading = np.deg2rad(rng.uniform(300, 350) if heading is None else heading)  # 0=N,90=E
    rows, wind, hd = [], 25.0, heading
    t0 = pd.Timestamp("2026-05-10 00:00") + pd.Timedelta(days=int(seed))
    for i in range(n_steps):
        rows.append((f"SYN{seed:03d}", f"SYN{seed}", t0 + pd.Timedelta(hours=6 * i), lat, lon, wind))
        speed = 0.45 + 0.08 * np.sin(i / 5) + rng.normal(0, 0.03)  # deg / 6h
        hd += rng.normal(0, 0.03)
        lat += speed * np.cos(hd)
        lon += speed * np.sin(hd)
        peak_at = n_steps * 0.6
        wind += (4.5 if i < peak_at else -5.5) + rng.normal(0, 1.5)
        wind = float(np.clip(wind, 20, 135))
    return pd.DataFrame(rows, columns=["sid", "name", "time", "lat", "lon", "wind_kt"])


def synthetic_dataset(n=40, seed0=100):
    return pd.concat([synthetic_storm(seed0 + i) for i in range(n)], ignore_index=True)


def replay_storm():
    """Deterministic demo storm heading for the Odisha coast."""
    return synthetic_storm(seed=7, n_steps=22, heading=335, start=(11.5, 88.0))


def load_storms():
    """Real IBTrACS if present, else synthetic. Returns (train_df, source_label)."""
    if Path(DEFAULT_IBTRACS).exists():
        return load_ibtracs(), "IBTrACS (real)"
    return synthetic_dataset(), "SYNTHETIC (download IBTrACS to use real data)"
