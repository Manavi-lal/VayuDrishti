"""Phase 3e - detection of non-image margins in satellite quicklooks (white/black frames, header text strip, legend
colour bar, axis labels) and application of a crop.

The suggestion is a HEURISTIC proposal the user can accept or edit; nothing is cropped unless a crop is stored in the
image metadata (source: user). The original file is never modified: the crop is applied in memory when analysing.
A crop is [x0, y0, x1, y1] in ORIGINAL pixel coordinates (x1, y1 exclusive). Lat/lon bounds entered for an image
refer to the CROPPED area.
"""
import numpy as np

SEP = 0.5            # a line counts as frame / separator if this share of it is near-white or near-black
MIN_KEEP = 0.4       # never keep less than this share of either dimension


def _as_rgb(arr):
    a = np.asarray(arr)
    if a.ndim == 2:
        a = np.repeat(a[..., None], 3, axis=2)
    a = a[..., :3].astype(np.float32)
    if a.max() > 255:
        a = a * (255.0 / a.max())
    return a


def _trim(sep, band):
    """Within `band` lines of each edge, cut up to and including the innermost separator line."""
    n = len(sep)
    start = 0
    idx = np.where(sep[:band])[0]
    if idx.size:
        start = int(idx.max()) + 1
        while start < n and sep[start]:
            start += 1
    end = n
    idx = np.where(sep[n - band:])[0]
    if idx.size:
        end = int(n - band + idx.min())
        while end > start and sep[end - 1]:
            end -= 1
    return start, end


def suggest(arr):
    """arr: decoded image. Returns {crop:[x0,y0,x1,y1], found:bool, reasons:[...], size:[w,h]}."""
    a = _as_rgb(arr)
    h, w = a.shape[:2]
    white, black = (a.min(axis=2) > 240), (a.max(axis=2) < 15)
    rows = (white.mean(axis=1) > SEP) | (black.mean(axis=1) > SEP)
    cols = (white.mean(axis=0) > SEP) | (black.mean(axis=0) > SEP)
    y0, y1 = _trim(rows, max(2, int(0.15 * h)))
    x0, x1 = _trim(cols, max(2, int(0.05 * w)))
    reasons = []
    if y0:
        reasons.append(f"top {y0}px: frame / header text / margin")
    if h - y1:
        reasons.append(f"bottom {h - y1}px: frame / colour legend / margin")
    if x0:
        reasons.append(f"left {x0}px: frame / margin")
    if w - x1:
        reasons.append(f"right {w - x1}px: frame / margin")
    if (y1 - y0) < MIN_KEEP * h or (x1 - x0) < MIN_KEEP * w:
        return {"crop": [0, 0, w, h], "found": False, "size": [w, h],
                "reasons": ["automatic detection would remove most of the image; set the crop manually"]}
    found = bool(reasons)
    if not found:
        reasons = ["no white/black margins or legend strips detected"]
    reasons.append("map lines, text labels and colour-enhanced pixels inside the picture are NOT removed by this crop")
    return {"crop": [x0, y0, x1, y1], "found": found, "size": [w, h], "reasons": reasons}


def clean(crop, w, h):
    """Validate a user crop. Returns [x0,y0,x1,y1] ints or raises ValueError."""
    try:
        x0, y0, x1, y1 = [int(round(float(v))) for v in crop]
    except (TypeError, ValueError):
        raise ValueError("crop must be four numbers: x0, y0, x1, y1 (pixels)")
    if not (0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h):
        raise ValueError(f"crop must lie inside the image ({w} x {h} px) with x0 < x1 and y0 < y1")
    if (x1 - x0) < 64 or (y1 - y0) < 64:
        raise ValueError("crop is too small (minimum 64 x 64 px)")
    return [x0, y0, x1, y1]


def apply(arr, crop):
    if not crop:
        return arr
    x0, y0, x1, y1 = crop
    return arr[y0:y1, x0:x1]
