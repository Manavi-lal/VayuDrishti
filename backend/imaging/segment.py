"""Phase 3b - cloud-region segmentation and per-image quality assessment (classical, no training needed)."""
import cv2
import numpy as np
from scipy import ndimage as ndi
from skimage.measure import label, regionprops
from skimage.morphology import disk

MIN_AREA_FRAC = 0.0004          # smallest region kept, as a share of the grid


def _remove_small(mask, min_px):
    """Drop connected components smaller than min_px (version-independent; no deprecated skimage arguments)."""
    lab, n = ndi.label(mask, structure=np.ones((3, 3)))
    if n == 0:
        return mask
    sizes = np.bincount(lab.ravel())
    keep = sizes >= min_px
    keep[0] = False
    return keep[lab]


def _clean(mask, min_px, close_r=0):
    m = ndi.binary_opening(mask, structure=np.ones((3, 3)))
    if close_r:
        m = ndi.binary_closing(m, structure=disk(close_r))
    return _remove_small(m, min_px)


def segment(c, valid, thr, grid):
    """Returns dict: masks (cloud, conv, deep), clusters (list of dicts, largest first), cover fractions.
    Convective clusters are formed after a small closing so cells of one organised system merge."""
    c = np.asarray(c, np.float32)
    h, w = c.shape
    min_px = max(8, int(MIN_AREA_FRAC * h * w))
    cloud = _clean((c >= thr["cloud"]) & valid, min_px)
    conv = _clean((c >= thr["conv"]) & valid, min_px, close_r=2)
    deep = _clean((c >= thr["deep"]) & valid, max(4, min_px // 4))
    lab = label(conv, connectivity=2)
    kx, ky = grid.km_per_px if grid.km_per_px else (None, None)
    clusters = []
    for rp in regionprops(lab):
        cy, cx = rp.centroid
        sel = lab == rp.label
        vals = c[sel]
        dm = deep[sel]
        cl = {"label": int(rp.label), "area_px": int(rp.area), "centroid_xy": [float(cx), float(cy)],
              "bbox": [int(v) for v in rp.bbox], "eccentricity": float(rp.eccentricity), "solidity": float(rp.solidity),
              "mean_c": float(vals.mean()), "max_c": float(vals.max()),
              "deep_area_px": int(dm.sum()), "equiv_radius_px": float(np.sqrt(rp.area / np.pi))}
        if kx:
            cl["area_km2"] = float(rp.area * kx * ky)
            cl["deep_area_km2"] = float(dm.sum() * kx * ky)
        clusters.append(cl)
    clusters.sort(key=lambda d: -d["area_px"])
    n = max(1, int(valid.sum()))
    return {"cloud": cloud, "conv": conv, "deep": deep, "labels": lab, "clusters": clusters,
            "cloud_frac": float(cloud.sum() / n), "conv_frac": float(conv.sum() / n), "deep_frac": float(deep.sum() / n)}


def quality(c, valid, seg, calibrated):
    """Per-image quality score in [0,1] from noise, data coverage, saturation, and scene content.
    Heuristic: it flags unsuitable images; it is NOT a measure of meteorological accuracy."""
    f = np.asarray(c, np.float32)
    lap = cv2.Laplacian(f, cv2.CV_32F)
    sigma = float(1.4826 * np.median(np.abs(lap[valid] - np.median(lap[valid]))) / 6.0) if valid.any() else 1.0
    snr = float(f[valid].std() / (sigma + 1e-6)) if valid.any() else 0.0
    sat = float(((f <= 0.003) | (f >= 0.997))[valid].mean()) if valid.any() else 1.0
    cover = float(valid.mean())
    issues = []
    score = 1.0
    if cover < 0.9:
        score *= cover
        issues.append(f"only {cover:.0%} of the common area has data")
    if snr < 8:
        score *= max(0.2, snr / 8)
        issues.append(f"noisy image (signal/noise about {snr:.1f})")
    if sat > 0.5:
        score *= 0.6
        issues.append(f"{sat:.0%} of pixels saturated: contrast is clipped")
    if seg["cloud_frac"] < 0.02:
        score *= 0.5
        issues.append("almost no cloud in the common area")
    if seg["cloud_frac"] > 0.97:
        score *= 0.6
        issues.append("area almost entirely cloud-covered: structure hard to separate")
    if not calibrated:
        issues.append("uncalibrated brightness: thresholds are relative")
    return {"score": round(float(score), 2), "snr": round(snr, 1), "noise_sigma": round(sigma, 4),
            "saturated_frac": round(sat, 3), "valid_frac": round(cover, 3), "issues": issues}
