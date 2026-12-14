"""Dataset upload: validation, schema detection, quality report, provenance, and import."""
import hashlib
import io
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .. import db
from ..config import MAX_UPLOAD_MB, UPLOAD_DIR
from . import ingest

ALIASES = {
    "time": ["time", "timestamp", "datetime", "iso_time", "date", "obs_time"],
    "lat": ["lat", "latitude", "y"], "lon": ["lon", "lng", "longitude", "x"],
    "wind_kt": ["wind_kt", "wind", "vmax", "max_wind", "usa_wind", "wmo_wind", "wind_speed"],
    "pressure_hpa": ["pressure_hpa", "pressure", "pres", "slp", "mslp", "central_pressure", "usa_pres"],
    "sid": ["sid", "storm_id", "cyclone_id", "id"], "name": ["name", "storm_name", "cyclone_name"],
}
UNPROCESSED = {".nc": "NetCDF", ".grib": "GRIB", ".grib2": "GRIB", ".tif": "GeoTIFF", ".tiff": "GeoTIFF"}
WIND_TO_KT = {"kt": 1.0, "kmh": 0.539957, "ms": 1.943844, "mph": 0.868976}


def _map_columns(df):
    low = {c.lower().strip(): c for c in df.columns}
    return {k: next((low[a] for a in al if a in low), None) for k, al in ALIASES.items()}


def _read_tabular(name, content):
    ext = Path(name).suffix.lower()
    if ext in (".xlsx", ".xls"):
        return pd.read_excel(io.BytesIO(content))
    return pd.read_csv(io.BytesIO(content), na_values=["", " ", "NA", "N/A", "null"])


def inspect(filename, content):
    """Return a validation report. Never executes uploaded content."""
    ext = Path(filename).suffix.lower()
    rep = {"filename": filename, "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(),
           "errors": [], "warnings": [], "kind": "unknown", "status": "INVALID"}
    if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
        rep["errors"].append(f"file larger than {MAX_UPLOAD_MB} MB")
        return rep
    if db.one("SELECT id FROM datasets WHERE sha256=?", (rep["sha256"],)):
        rep["warnings"].append("an identical file was uploaded before (duplicate)")
    try:
        if ext in (".csv", ".xlsx", ".xls"):
            df = _read_tabular(filename, content)
            rep.update(kind="tabular", n_rows=len(df), columns=list(map(str, df.columns)))
            cm = _map_columns(df)
            rep["detected_schema"] = cm
            rep["missing_percent"] = {str(c): round(float(df[c].isna().mean() * 100), 1) for c in df.columns}
            rep["preview"] = json.loads(df.head(10).to_json(orient="records", date_format="iso"))
            rep["duplicate_rows"] = int(df.duplicated().sum())
            if cm["lat"] and cm["lon"]:
                rep["kind"] = "track_or_points"
                la, lo = pd.to_numeric(df[cm["lat"]], errors="coerce"), pd.to_numeric(df[cm["lon"]], errors="coerce")
                bad = int((~la.between(-90, 90) | ~lo.between(-180, 360)).sum())
                rep["invalid_coordinates"] = bad
                if bad:
                    rep["warnings"].append(f"{bad} rows with invalid/missing coordinates")
            else:
                rep["errors"].append("no latitude/longitude columns detected")
            if cm["time"]:
                t = pd.to_datetime(df[cm["time"]], errors="coerce", utc=True)
                rep["invalid_timestamps"] = int(t.isna().sum())
                if rep["invalid_timestamps"]:
                    rep["warnings"].append(f"{rep['invalid_timestamps']} unparseable timestamps")
                key = [c for c in (cm["sid"], cm["time"]) if c]
                rep["duplicate_keys"] = int(df.duplicated(subset=key).sum())
                if rep["duplicate_keys"]:
                    rep["warnings"].append(f"{rep['duplicate_keys']} duplicate (id,time) rows")
            else:
                rep["warnings"].append("no timestamp column detected")
            if cm["wind_kt"]:
                mx = pd.to_numeric(df[cm["wind_kt"]], errors="coerce").max()
                rep["wind_max_raw"] = None if pd.isna(mx) else float(mx)
                rep["unit_hint"] = "Wind unit is NOT auto-detected: declare it on import (kt/kmh/ms/mph)."
                if mx and mx > 220:
                    rep["warnings"].append("max wind > 220: unit is probably not knots")
        elif ext in (".json", ".geojson"):
            obj = json.loads(content.decode("utf-8"))
            rep["kind"] = "geojson" if isinstance(obj, dict) and obj.get("type") in ("FeatureCollection", "Feature") else "json"
            if rep["kind"] == "geojson":
                feats = obj.get("features", [obj])
                rep["n_features"] = len(feats)
                rep["geometry_types"] = sorted({(f.get("geometry") or {}).get("type", "none") for f in feats})
                rep["property_keys"] = sorted({k for f in feats for k in (f.get("properties") or {})})[:40]
            else:
                rep["top_level"] = type(obj).__name__
        elif ext == ".npy":
            a = np.load(io.BytesIO(content), allow_pickle=False)
            rep.update(kind="raster_array", shape=list(a.shape), dtype=str(a.dtype))
            if a.ndim != 2:
                rep["errors"].append("expected a 2-D brightness-temperature array")
        elif ext in UNPROCESSED:
            rep.update(kind=UNPROCESSED[ext].lower())
            rep["warnings"].append(f"{UNPROCESSED[ext]} is stored with provenance but NOT processed in this build "
                                   "(needs xarray/cfgrib/rasterio). Convert to CSV/.npy or extend datasets.py.")
            rep["status"] = "STORED_UNPROCESSED"
            return rep
        else:
            rep["errors"].append(f"unsupported file type {ext}")
    except Exception as e:
        rep["errors"].append(f"could not parse file: {e}")
    rep["status"] = "INVALID" if rep["errors"] else ("VALID_WITH_WARNINGS" if rep["warnings"] else "VALID")
    return rep


def save(filename, content, actor):
    rep = inspect(filename, content)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch for ch in Path(filename).name if ch.isalnum() or ch in "._-")[:100] or "upload"
    path = UPLOAD_DIR / f"{rep['sha256'][:12]}_{safe}"
    if rep["status"] != "INVALID":
        path.write_bytes(content)
    did = db.x("INSERT INTO datasets(filename,sha256,uploaded_by,uploaded_at,kind,status,report,path) VALUES(?,?,?,?,?,?,?,?)",
               (safe, rep["sha256"], actor, db.now_iso(), rep["kind"], rep["status"], json.dumps(rep), str(path)))
    db.audit(actor, "dataset_upload", f"{did} {safe} {rep['status']}")
    return did, rep


def import_track(dataset_id, cyclone_id, name, data_class, wind_unit, actor):
    d = db.one("SELECT * FROM datasets WHERE id=?", (dataset_id,))
    if not d or d["status"] not in ("VALID", "VALID_WITH_WARNINGS") or d["kind"] != "track_or_points":
        raise ValueError("dataset is not a valid track/points table")
    if data_class not in ("observed", "historical"):
        raise ValueError("data_class must be 'observed' or 'historical'")
    if wind_unit not in WIND_TO_KT:
        raise ValueError(f"wind_unit must be one of {list(WIND_TO_KT)}")
    df = _read_tabular(d["filename"], Path(d["path"]).read_bytes())
    cm = _map_columns(df)
    if not cm["time"]:
        raise ValueError("a timestamp column is required for import")
    t = pd.to_datetime(df[cm["time"]], errors="coerce", utc=True)
    ok = t.notna() & pd.to_numeric(df[cm["lat"]], errors="coerce").between(-90, 90) \
        & pd.to_numeric(df[cm["lon"]], errors="coerce").between(-180, 360)
    df, t = df[ok], t[ok]
    ingest.ensure_cyclone(cyclone_id, name or cyclone_id, data_class, status="uploaded")
    rows = []
    for i, r in df.iterrows():
        w = pd.to_numeric(r[cm["wind_kt"]], errors="coerce") if cm["wind_kt"] else np.nan
        p = pd.to_numeric(r[cm["pressure_hpa"]], errors="coerce") if cm["pressure_hpa"] else np.nan
        rows.append(ingest.make_obs(
            cyclone_id, f"upload:{d['id']}", data_class, t[i].strftime("%Y-%m-%dT%H:%M:%SZ"), r[cm["lat"]], r[cm["lon"]],
            None if pd.isna(w) else w * WIND_TO_KT[wind_unit], None if pd.isna(p) else p, None, "USER_UPLOAD",
            {"dataset_id": d["id"], "sha256": d["sha256"], "wind_unit_declared": wind_unit}))
    n = ingest.store_observations(rows)
    db.audit(actor, "dataset_import", f"dataset {dataset_id} -> {cyclone_id}: {n} observations ({len(df)} valid rows)")
    return {"imported": n, "rows_valid": int(len(df)), "rows_skipped": int((~ok).sum())}
