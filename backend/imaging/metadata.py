"""Metadata extraction. Every field records WHERE it came from (file / filename / user) so nothing
inferred is silently treated as measured.

Acquisition time is taken ONLY from (1) satellite-file metadata, (2) a recognised product filename,
or (3) the user. EXIF/TIFF `DateTime` is the time the *file was written*, not the observation time,
so it is reported separately and never used as the acquisition time.
"""
import datetime as dt
import re
import xml.etree.ElementTree as ET

# INSAT imager product prefixes seen in MOSDAC/Bhoonidhi file names (3DIMG_25NOV2026_0800_L1C_...).
INSAT_PREFIX = {"3DIMG": "INSAT-3D", "3RIMG": "INSAT-3DR", "3SIMG": "INSAT-3DS"}
MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT",
                                      "NOV", "DEC"], 1)}
# channel token -> (normalised name, class). Class decides which images are directly comparable.
CHANNELS = {"VIS": ("VIS", "visible"), "VISIBLE": ("VIS", "visible"),
            "SWIR": ("SWIR", "shortwave_ir"), "MIR": ("MIR", "mid_ir"), "WV": ("WV", "water_vapour"),
            "TIR1": ("IR1", "thermal_ir"), "IR1": ("IR1", "thermal_ir"),
            "TIR2": ("IR2", "thermal_ir"), "IR2": ("IR2", "thermal_ir"), "IR": ("IR", "thermal_ir"),
            "BT": ("IR", "thermal_ir"), "M15": ("M15", "thermal_ir")}
EDITABLE = ("timestamp_utc", "satellite", "sensor", "channel", "data_source",
            "lat_min", "lat_max", "lon_min", "lon_max", "crop")


def parse_utc(s):
    """Parse an ISO-like timestamp to an aware UTC datetime. Naive input is rejected: the caller must
    state UTC (trailing Z / +00:00) or IST (+05:30) so timezone is never guessed."""
    if isinstance(s, dt.datetime):
        d = s
    else:
        s = str(s).strip().replace(" ", "T")
        if re.search(r"(Z|[+-]\d{2}:?\d{2})$", s) is None:
            raise ValueError("timestamp needs an explicit timezone (e.g. 2026-11-25T08:00:00Z or +05:30)")
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("timestamp needs an explicit timezone")
    return d.astimezone(dt.timezone.utc)


def _iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def from_filename(name):
    """Returns dict of fields recognised from the file name (all tagged 'filename' by the caller)."""
    out = {}
    base = name.rsplit("/", 1)[-1]
    up = base.upper()
    m = re.search(r"(?<![A-Z0-9])(3DIMG|3RIMG|3SIMG)_(\d{2})([A-Z]{3})(\d{4})_(\d{2})(\d{2})", up)
    if m and m.group(3) in MONTHS:
        try:
            d = dt.datetime(int(m.group(4)), MONTHS[m.group(3)], int(m.group(2)), int(m.group(5)),
                            int(m.group(6)), tzinfo=dt.timezone.utc)
            out.update(timestamp_utc=_iso(d), satellite=INSAT_PREFIX[m.group(1)], sensor="IMAGER",
                       data_source="INSAT product file name (MOSDAC/Bhoonidhi naming)")
        except ValueError:
            pass
    if "timestamp_utc" not in out:
        for pat in (r"(\d{4})-?(\d{2})-?(\d{2})[T_ -]?(\d{2})[-:]?(\d{2})(?:[-:]?(\d{2}))?",
                    r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})?"):
            m = re.search(pat, base)
            if m:
                try:
                    g = [int(x) if x else 0 for x in m.groups()]
                    d = dt.datetime(g[0], g[1], g[2], g[3], g[4], g[5], tzinfo=dt.timezone.utc)
                    if 1990 <= d.year <= 2100:
                        out["timestamp_utc"] = _iso(d)
                        break
                except ValueError:
                    continue
    toks = re.split(r"[^A-Z0-9]+", up.rsplit(".", 1)[0])
    for t in reversed(toks):
        if t in CHANNELS:
            out["channel"] = CHANNELS[t][0]
            break
    return out


def _geokeys(v):
    """Parse GeoKeyDirectoryTag -> {key_id: value} for short-valued keys."""
    try:
        v = list(v)
        n = v[3]
        return {v[4 + 4 * i]: v[7 + 4 * i] for i in range(n) if v[5 + 4 * i] == 0}
    except Exception:
        return {}


def from_geotiff(tags):
    """Geographic bounds and CRS from GeoTIFF tags. Returns (fields, notes). Bounds are produced only for
    geographic (lat/lon) CRS; projected CRSs need pyproj, which is optional, so bounds are then left
    for the user to supply rather than guessed."""
    f, notes = {}, []
    scale, tie, keys = tags.get(33550), tags.get(33922), _geokeys(tags.get(34735, ()))
    epsg = keys.get(2048) or keys.get(3072)
    if epsg:
        f["crs"] = f"EPSG:{epsg}"
    elif scale is not None:
        notes.append("GeoTIFF georeferencing present but CRS code not recognised")
    gdal = tags.get(42112)
    if isinstance(gdal, str):
        try:
            for it in ET.fromstring(gdal).iter("Item"):
                k, val = (it.get("name") or "").lower(), (it.text or "").strip()
                if k in ("acquisition_time", "image_acquisition_time", "observation_time", "start_time") and val:
                    try:
                        f["timestamp_utc"] = _iso(parse_utc(val))
                    except ValueError:
                        notes.append(f"file metadata '{k}' present but not a timezone-explicit timestamp")
                elif k in ("satellite", "platform", "sensor", "channel", "band_name") and val:
                    f["channel" if k in ("channel", "band_name") else k.replace("platform", "satellite")] = val[:60]
        except ET.ParseError:
            pass
    if scale is not None and tie is not None and len(tie) >= 6:
        sx, sy = float(scale[0]), float(scale[1])
        f["_geo"] = {"sx": sx, "sy": sy, "x0": float(tie[3]) - float(tie[0]) * sx,
                     "y0": float(tie[4]) + float(tie[1]) * sy}
        if epsg in (4326, 4269, 4019) or (epsg and 4000 <= int(epsg) < 5000):   # geographic CRS
            f["_geographic"] = True
        else:
            notes.append("projected CRS: lat/lon bounds not computed (needs pyproj); please supply bounds")
    elif tags.get(34264) is not None:
        notes.append("GeoTIFF uses a model-transformation matrix; bounds not parsed, please supply bounds")
    return f, notes


def extract(filename, info, geo):
    """Metadata recoverable from the file itself and its name. Returns (meta, sources, notes).
    User-supplied values are layered on afterwards by apply_overrides()."""
    meta = {k: None for k in ("timestamp_utc", "satellite", "sensor", "channel", "data_source",
                              "lat_min", "lat_max", "lon_min", "lon_max", "crs")}
    src, notes, file_meta = {}, [], {}
    if "tiff" in geo:
        file_meta, n = from_geotiff(geo["tiff"])
        notes += n
        g = file_meta.pop("_geo", None)
        geographic = file_meta.pop("_geographic", False)
        if g and geographic:
            w, h = info["width"], info["height"]
            meta.update(lon_min=g["x0"], lon_max=g["x0"] + g["sx"] * w,
                        lat_max=g["y0"], lat_min=g["y0"] - g["sy"] * h)
            for k in ("lat_min", "lat_max", "lon_min", "lon_max"):
                src[k] = "file"
            meta["pixel_size_deg"] = [round(g["sx"], 6), round(g["sy"], 6)]
    for k, v in file_meta.items():
        meta[k] = v
        src[k] = "file"
    for k, v in from_filename(filename).items():
        if meta.get(k) is None:
            meta[k] = v
            src[k] = "filename"
    ex = geo.get("exif") or {}
    written = ex.get(306) or (geo.get("tiff") or {}).get(306)
    if written:
        meta["file_written_time"] = str(written)[:40]
        notes.append("embedded DateTime is when the file was written, not the satellite observation "
                     "time (not used)")
    meta["resolution_px"] = [info["width"], info["height"]]
    meta["radiometric_calibration"] = (
        "quicklook_8bit_uncalibrated" if info["dtype"] == "uint8" else "unknown_check_units")
    return meta, src, notes


def apply_overrides(base_meta, base_src, overrides):
    """base (file+filename) <- user overrides. Also normalises channel name/class."""
    meta, src = dict(base_meta), dict(base_src)
    for k, v in (overrides or {}).items():
        if k in EDITABLE and v not in (None, ""):
            meta[k] = v
            src[k] = "user"
    if meta.get("channel"):
        key = str(meta["channel"]).upper().replace(" ", "")
        meta["channel"], meta["channel_class"] = CHANNELS.get(key, (str(meta["channel"]), "other"))
    else:
        meta["channel_class"] = None
    return meta, src


def clean_overrides(d):
    """Validate user-supplied metadata. Raises ValueError with a user-readable message."""
    out = {}
    for k, v in (d or {}).items():
        if k not in EDITABLE:
            raise ValueError(f"cannot edit field '{k}'")
        if v in (None, "") or k == "crop":          # crop is validated against the image size in session.update_image
            continue
        if k == "timestamp_utc":
            t = parse_utc(v)
            if t > dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5):
                raise ValueError("timestamp is in the future")
            if t.year < 1990:
                raise ValueError("timestamp before 1990 is not plausible for this system")
            out[k] = _iso(t)
        elif k.startswith(("lat_", "lon_")):
            x = float(v)
            lim = 90 if k.startswith("lat") else 360
            if not -lim <= x <= lim or x != x:
                raise ValueError(f"{k} out of range")
            out[k] = x
        else:
            out[k] = str(v).strip()[:80]
    b = [out.get(k) for k in ("lat_min", "lat_max", "lon_min", "lon_max")]
    if all(x is not None for x in b) and (b[0] >= b[1] or b[2] >= b[3]):
        raise ValueError("bounds must satisfy lat_min < lat_max and lon_min < lon_max")
    return out
