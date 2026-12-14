"""Phase 3a - load stored session images, convert to a common 'cloudiness' field, put them on ONE grid.

Key scientific choices (documented, not hidden):
* Images are aligned by GEOGRAPHY (their lat/lon bounds), never by image content. Content-based shifting would
  cancel the real motion of the weather system we want to measure. If bounds are unknown the user must have
  asserted 'same area'; that is recorded and speeds are then reported in pixels only.
* Cloudiness c in [0,1] is built identically for every image of a session (same mapping, pooled statistics), so
  brightness trends between frames are meaningful.
    - calibrated brightness temperature (float, 150-350 K, thermal IR): c = (300 K - T) / 110 K
    - 8/16-bit quicklooks: c = value / max, assumes bright = cold/thick cloud (stated in the result)
    - other float data: pooled 2-98 percentile stretch
  Thresholds for "cloud", "convective" and "deep convective" come from the same basis (see thresholds()).
"""
import io
import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from . import crop, decode

MAX_SIDE = 512                  # working-grid cap: keeps analysis fast and avoids implying detail that is not there
T_REF, T_SPAN = 300.0, 110.0    # K; c = (T_REF - T) / T_SPAN


@dataclass
class Frame:
    image_id: str
    name: str
    time: str | None
    channel: str | None
    c: np.ndarray                       # cloudiness [0,1], float32, on the common grid
    valid: np.ndarray                   # bool, False where there was no data
    bt_k: np.ndarray | None = None      # brightness temperature on the common grid (calibrated IR only)
    notes: list = field(default_factory=list)


@dataclass
class Grid:
    h: int
    w: int
    georeferenced: bool
    bounds: tuple | None                # lat_min, lat_max, lon_min, lon_max of the common ROI
    km_per_px: tuple | None             # (kx, ky)
    basis: str = ""
    calibrated: bool = False
    notes: list = field(default_factory=list)


def _gray(arr, notes):
    if arr.ndim == 3:
        a = arr[..., :3].astype(np.float32)
        notes.append("colour image converted to luminance: if this is a colour-enhanced quicklook, brightness is "
                     "not physical cloud-top temperature")
        if a.shape[2] == 3:
            white = float((a.min(axis=2) > 235).mean())
            chroma = float(((a.max(axis=2) - a.min(axis=2)) > 40).mean())
            if chroma > 0.25:
                notes.append(f"PSEUDOCOLOUR IMAGE: {chroma:.0%} of pixels are coloured. A colour-enhanced palette encodes temperature "
                             "by hue, so luminance is NOT monotonic with cloud-top temperature and the structure indicators are "
                             "not valid. Use a grey-scale IR image or the calibrated data file")
            if white > 0.12 or chroma > 0.01:
                notes.append(f"ANNOTATED IMAGE: {white:.0%} near-white pixels and {chroma:.1%} coloured pixels (margins, text, legend, "
                             "map lines?). They are analysed as if they were cloud, so results are unreliable. Crop to the cloud "
                             "picture only, or upload the original data file")
        return a @ np.array([0.299, 0.587, 0.114], np.float32) if a.shape[2] == 3 else a[..., 0]
    return arr.astype(np.float32)


def read_raw(path, crop_box=None):
    """-> (2-D float32 array, dtype_str, notes). Reuses decode.decode (same safety limits as upload)."""
    content = open(path, "rb").read()
    info, arr, _ = decode.decode(content, str(path))
    notes = []
    if crop_box:                                              # user-confirmed crop of the ORIGINAL; file is untouched
        arr = crop.apply(arr, crop_box)
        notes.append(f"cropped to x {crop_box[0]}-{crop_box[2]}, y {crop_box[1]}-{crop_box[3]} px (user-set); lat/lon bounds refer to this area")
    g = _gray(arr, notes)
    return g, info["dtype"], notes


def _is_kelvin(a):
    f = a[np.isfinite(a)]
    return f.size > 0 and 150 <= float(np.median(f)) <= 350 and float(f.min()) > 100 and float(f.max()) < 400


def to_cloudiness(raws, dtypes, metas):
    """Common mapping for the whole session. Returns (list of (c, valid, bt_or_None), basis, calibrated, notes)."""
    notes = []
    thermal = all(m.get("channel_class") == "thermal_ir" for m in metas)
    float_in = all(d.startswith("float") for d in dtypes)
    if thermal and float_in and all(_is_kelvin(r) for r in raws):
        out = []
        for r in raws:
            valid = np.isfinite(r)
            t = np.where(valid, r, np.nanmedian(r))
            out.append((np.clip((T_REF - t) / T_SPAN, 0, 1).astype(np.float32), valid, t.astype(np.float32)))
        return out, "brightness_temperature_K (c = (300 K - T)/110 K; cold = cloudy)", True, notes
    if all(d == "uint8" for d in dtypes) or all(d in ("uint16",) for d in dtypes):
        mx = 255.0 if dtypes[0] == "uint8" else 65535.0
        out = [(np.clip(r / mx, 0, 1).astype(np.float32), np.isfinite(r), None) for r in raws]
        notes.append("uncalibrated image values: assumed bright = cold / thick cloud (true for standard IR and "
                     "visible quicklooks, not for inverted colour tables); thresholds are RELATIVE, not temperatures")
        return out, "relative_brightness (uncalibrated; bright = cloud assumed)", False, notes
    pooled = np.concatenate([r[np.isfinite(r)].ravel()[::7] for r in raws])
    lo, hi = np.percentile(pooled, [2, 98])
    hi = hi if hi > lo else lo + 1
    out = [(np.clip((np.nan_to_num(r, nan=lo) - lo) / (hi - lo), 0, 1).astype(np.float32), np.isfinite(r), None)
           for r in raws]
    notes.append("values not recognisable as brightness temperature: pooled 2-98 percentile stretch used "
                 "(relative cloudiness; bright = cloud assumed)")
    return out, "relative_brightness (pooled percentile stretch)", False, notes


def thresholds(frames, calibrated):
    """Cloud / convective / deep thresholds on c, identical for every frame."""
    if calibrated:                                          # physical: 260 K cloud top, 235 K convective, 221 K deep
        return {"cloud": (T_REF - 260) / T_SPAN, "conv": (T_REF - 235) / T_SPAN, "deep": (T_REF - 221) / T_SPAN,
                "kind": "physical (260 / 235 / 221 K cloud-top temperature)"}
    pooled = np.concatenate([f.c[f.valid].ravel()[::5] for f in frames])
    from skimage.filters import threshold_otsu
    cloud = float(threshold_otsu(pooled)) if pooled.std() > 1e-3 else 0.5
    cloud = float(np.clip(cloud, 0.15, 0.85))
    conv = float(max(np.percentile(pooled, 85), cloud + 0.15 * (1 - cloud)))
    deep = float(max(np.percentile(pooled, 95), conv + 0.05))
    return {"cloud": cloud, "conv": min(conv, 0.98), "deep": min(deep, 0.99),
            "kind": "relative (Otsu cloud threshold; 85th / 95th percentile of pooled brightness)"}


def _src_window(bounds, roi, h, w):
    """Float pixel window (c0, c1, r0, r1) of ROI inside an image of size (h, w) with north-up geographic bounds."""
    la0, la1, lo0, lo1 = bounds
    r_la0, r_la1, r_lo0, r_lo1 = roi
    c0 = (r_lo0 - lo0) / (lo1 - lo0) * w
    c1 = (r_lo1 - lo0) / (lo1 - lo0) * w
    r0 = (la1 - r_la1) / (la1 - la0) * h
    r1 = (la1 - r_la0) / (la1 - la0) * h
    return c0, c1, r0, r1


def _resample(a, win, gh, gw, fill):
    """Resample window win=(c0,c1,r0,r1) (float source pixels) of `a` onto a gh x gw grid, anti-aliased."""
    c0, c1, r0, r1 = win
    sx, sy = (c1 - c0) / gw, (r1 - r0) / gh
    src = a
    s = max(sx, sy)
    if s > 1.5:                                               # prefilter before decimation
        src = cv2.GaussianBlur(a, (0, 0), 0.45 * s)
    xs = c0 + (np.arange(gw) + 0.5) * sx - 0.5
    ys = r0 + (np.arange(gh) + 0.5) * sy - 0.5
    mx, my = np.meshgrid(xs.astype(np.float32), ys.astype(np.float32))
    return cv2.remap(src.astype(np.float32), mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT,
                     borderValue=float(fill))


def build_frames(items):
    """items: chronological list of dicts {id, name, path, meta}. Returns (frames, grid, thr).
    Raises ValueError if the images cannot be put on a common grid."""
    raws, dtypes, notes_per = [], [], []
    for it in items:
        g, dt, n = read_raw(it["path"], it["meta"].get("crop"))
        raws.append(g)
        dtypes.append(dt)
        notes_per.append(n)
    metas = [it["meta"] for it in items]
    conv, basis, calibrated, gnotes = to_cloudiness(raws, dtypes, metas)

    bounds = [tuple(m.get(k) for k in ("lat_min", "lat_max", "lon_min", "lon_max")) for m in metas]
    georef = all(all(v is not None for v in b) for b in bounds)
    grid_notes = list(gnotes)
    if georef:
        roi = (max(b[0] for b in bounds), min(b[1] for b in bounds), max(b[2] for b in bounds), min(b[3] for b in bounds))
        if roi[0] >= roi[1] or roi[2] >= roi[3]:
            raise ValueError("images have no common geographic area")
        # coarsest source pixel size (deg) sets the working resolution so no detail is invented
        px = []
        for b, g in zip(bounds, raws):
            px.append(((roi[3] - roi[2]) / ((b[3] - b[2]) / g.shape[1]), (roi[1] - roi[0]) / ((b[1] - b[0]) / g.shape[0])))
        gw0 = min(p[0] for p in px)
        gh0 = min(p[1] for p in px)
        scale = min(1.0, MAX_SIDE / max(gw0, gh0))
        gh, gw = max(16, int(round(gh0 * scale))), max(16, int(round(gw0 * scale)))
        wins = [_src_window(b, roi, *g.shape) for b, g in zip(bounds, raws)]
        mlat = math.radians((roi[0] + roi[1]) / 2)
        kpx = ((roi[3] - roi[2]) / gw * 111.32 * math.cos(mlat), (roi[1] - roi[0]) / gh * 110.57)
        grid_notes.append("aligned by geographic coordinates (not by image content) on the common area of all images")
    else:
        shapes = {g.shape for g in raws}
        if len(shapes) > 1:
            raise ValueError("images have no georeferencing and different sizes: cannot be aligned")
        h0, w0 = raws[0].shape
        scale = min(1.0, MAX_SIDE / max(h0, w0))
        gh, gw = max(16, int(round(h0 * scale))), max(16, int(round(w0 * scale)))
        roi, kpx = None, None
        wins = [(0.0, w0, 0.0, h0)] * len(raws)
        grid_notes.append("no georeferencing: same coverage was ASSUMED (user-asserted); distances and speeds are "
                          "reported in pixels, not kilometres")
    frames = []
    for it, (c, valid, bt), win, nn in zip(items, conv, wins, notes_per):
        cc = np.clip(_resample(c, win, gh, gw, 0.0), 0, 1)
        vv = _resample(valid.astype(np.float32), win, gh, gw, 0.0) > 0.99
        tt = _resample(bt, win, gh, gw, T_REF) if bt is not None else None
        frames.append(Frame(it["id"], it["name"], it["meta"].get("timestamp_utc"), it["meta"].get("channel"),
                            cc.astype(np.float32), vv, tt, nn))
    grid = Grid(gh, gw, georef, roi, kpx, basis, calibrated, grid_notes)
    return frames, grid, thresholds(frames, calibrated)


def px_to_latlon(grid, x, y):
    """Working-grid pixel (x=col, y=row, pixel centres) -> (lat, lon) or None when not georeferenced."""
    if not grid.georeferenced:
        return None
    la0, la1, lo0, lo1 = grid.bounds
    return (la1 - (y + 0.5) / grid.h * (la1 - la0), lo0 + (x + 0.5) / grid.w * (lo1 - lo0))
