"""Phase 3c - apparent cloud motion between consecutive images.

Dense optical flow (Farneback) on the cloudiness field. This is APPARENT motion of cloud features, not wind:
atmospheric motion vectors would also need a cloud-height assignment. System motion is the median flow inside
the primary convective cluster, cross-checked against centroid displacement of that cluster.
Reliability is measured, not assumed: warping the later image back with the flow must reduce the photometric
error on textured cloud; otherwise the flow is flagged unreliable.
"""
import math

import cv2
import numpy as np


def bearing_deg(east, north):
    return (math.degrees(math.atan2(east, north)) + 360) % 360


def compass16(b):
    names = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return names[int((b + 11.25) // 22.5) % 16]


def _u8(c):
    return np.clip(cv2.GaussianBlur(np.asarray(c, np.float32), (0, 0), 1.5) * 255, 0, 255).astype(np.uint8)


def estimate_flow(c0, c1, cloud_mask0, cloud_mask1):
    """Flow in pixels per frame interval (x right, y down) and measured quality."""
    c0, c1 = np.asarray(c0, np.float32), np.asarray(c1, np.float32)
    h, w = c0.shape
    flow = cv2.calcOpticalFlowFarneback(_u8(c0), _u8(c1), None, 0.5, 5, 31, 4, 7, 1.5, 0)
    flow = cv2.GaussianBlur(flow, (0, 0), 2.0)
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    warped = cv2.remap(c1.astype(np.float32), xs + flow[..., 0], ys + flow[..., 1], cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_REPLICATE)
    gy, gx = np.gradient(cv2.GaussianBlur(c0, (0, 0), 1.5))
    tex = np.hypot(gx, gy)
    region = (cloud_mask0 | cloud_mask1) & (tex > np.percentile(tex[cloud_mask0 | cloud_mask1], 50)
                                              if (cloud_mask0 | cloud_mask1).any() else False)
    if region.sum() < 50:
        return flow, {"reliable": False, "reduction": 0.0, "reason": "too little textured cloud to track", "n_px": int(region.sum())}
    before = float(np.sqrt(np.mean((c1 - c0)[region] ** 2)))
    after = float(np.sqrt(np.mean((warped - c0)[region] ** 2)))
    red = 1 - after / (before + 1e-9)
    mag = np.hypot(flow[..., 0], flow[..., 1])[region]
    big = float(np.percentile(mag, 95))
    reliable = bool(red > 0.15 and big < 0.15 * max(h, w))
    reason = "" if reliable else ("flow does not explain the change between images (clouds change faster than they "
                                  "move: images too far apart in time?)" if red <= 0.15 else
                                  "displacements are very large relative to the image: unreliable")
    return flow, {"reliable": reliable, "reduction": round(float(red), 3), "p95_px": round(big, 2),
                  "reason": reason, "n_px": int(region.sum())}


def global_shift(c0, c1):
    """Whole-field shift by phase correlation (diagnostic ONLY, never applied: it cannot tell system motion from
    mis-registration). Returns (dx, dy) in pixels, positive = later image content moved right/down."""
    from skimage.registration import phase_cross_correlation
    win = np.outer(np.hanning(c0.shape[0]), np.hanning(c0.shape[1])).astype(np.float32)
    sh, err, _ = phase_cross_correlation(c0 * win, c1 * win, upsample_factor=4)
    return float(-sh[1]), float(-sh[0])


def system_motion(flow, mask, cl0, cl1, dt_h, grid):
    """Motion of the primary cluster: median flow inside its mask, and centroid displacement (cross-check)."""
    vx = float(np.median(flow[..., 0][mask])) if mask.any() else float("nan")
    vy = float(np.median(flow[..., 1][mask])) if mask.any() else float("nan")
    out = {"flow_dx_px": vx, "flow_dy_px": vy}
    if cl0 and cl1:
        out["centroid_dx_px"] = cl1["centroid_xy"][0] - cl0["centroid_xy"][0]
        out["centroid_dy_px"] = cl1["centroid_xy"][1] - cl0["centroid_xy"][1]
    d = out
    for tag, (dx, dy) in (("flow", (vx, vy)), ("centroid", (out.get("centroid_dx_px", float("nan")),
                                                              out.get("centroid_dy_px", float("nan"))))):
        if not (np.isfinite(dx) and np.isfinite(dy)):
            continue
        if grid.km_per_px:
            ekm, nkm = dx * grid.km_per_px[0], -dy * grid.km_per_px[1]
            d[f"{tag}_east_km"], d[f"{tag}_north_km"] = ekm, nkm
            d[f"{tag}_speed_kmh"] = math.hypot(ekm, nkm) / dt_h
            d[f"{tag}_bearing_deg"] = bearing_deg(ekm, nkm)
        else:
            d[f"{tag}_speed_px_per_h"] = math.hypot(dx, dy) / dt_h
            d[f"{tag}_bearing_deg"] = bearing_deg(dx, -dy)
    return d
