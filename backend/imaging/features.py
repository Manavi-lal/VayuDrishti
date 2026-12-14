"""Phase 3d - cloud-pattern organisation features around a system.

HEURISTIC INDICATORS, not a cyclone classifier. They describe how circular / spiral / symmetric the cloud
pattern looks. A convective blob can also score high on symmetry; a cyclone-like appearance is NOT confirmation
of a tropical cyclone (that needs wind/pressure observations and an authorised analysis).

Gradient-orientation analysis (single image):
  for every pixel near the centre, compare the gradient direction of cloudiness with the radial direction.
  Using doubled angles (so that +/- gradient direction is equivalent):
      C = sum g cos(2D) / sum g      S = sum g sin(2D) / sum g      D = theta_grad - theta_radial
  coherence R = sqrt(C^2 + S^2)   (0 = no preferred orientation, 1 = every gradient at the same angle to radial)
  offset   mu = 0.5 atan2(S, C)   (0 = concentric rings; |mu| of 10-50 deg = spiral arms crossing the circles;
                                   90 deg = radial spokes)
  Sign of mu gives spiral handedness. Derivation: an arm with d(theta)/d(ln r) = k has gradient offset
  -sign(k) * (90deg - atan|k|) in a y-up frame; in the Northern Hemisphere cyclonic bands spiral inward
  counter-clockwise (k < 0, so mu > 0); in the Southern Hemisphere clockwise (mu < 0). Verified on synthetic
  spirals of known handedness in tests/test_imaging_engine.py.
"""
import math

import cv2
import numpy as np


def _grads(c):
    b = cv2.GaussianBlur(np.asarray(c, np.float32), (0, 0), 2.0)
    gx = cv2.Sobel(b, cv2.CV_32F, 1, 0, ksize=3)
    gy = -cv2.Sobel(b, cv2.CV_32F, 0, 1, ksize=3)             # flip so angles are in a y-up (north-up) frame
    return gx, gy


def _orientation_stats(gx, gy, cx, cy, rmin, rmax, step=2):
    h, w = gx.shape
    ys, xs = np.mgrid[0:h:step, 0:w:step]
    dx, dy = xs - cx, -(ys - cy)
    r = np.hypot(dx, dy)
    m = (r >= rmin) & (r <= rmax)
    if m.sum() < 30:
        return 0.0, 0.0, 0.0, 0
    g_x, g_y = gx[::step, ::step][m], gy[::step, ::step][m]
    g = np.hypot(g_x, g_y)
    d = np.arctan2(g_y, g_x) - np.arctan2(dy[m], dx[m])
    wsum = g.sum() + 1e-9
    C, S = float((g * np.cos(2 * d)).sum() / wsum), float((g * np.sin(2 * d)).sum() / wsum)
    return C, S, float(wsum), int(m.sum())


def find_centre(c, cluster, thr_cloud):
    """Cloud-pattern centre: the point near the primary cluster that maximises gradient coherence R.
    Returns (cx, cy, info). The centre is a PATTERN centre, not a confirmed circulation centre."""
    gx, gy = _grads(c)
    h, w = c.shape
    ax, ay = cluster["centroid_xy"]
    rad = max(12.0, cluster["equiv_radius_px"])
    rmax = float(np.clip(1.6 * rad, 20, 0.45 * min(h, w)))
    span = 0.5 * rad
    best = (-1, ax, ay)
    scores = []
    for stage, step in ((0, max(3, int(rad / 6))), (1, 1)):
        rng = np.arange(-span, span + 1e-6, step) if stage == 0 else np.arange(-step * 3, step * 3 + 1, 1.0)
        bx0, by0 = (ax, ay) if stage == 0 else (best[1], best[2])
        for oy in rng:
            for ox in rng:
                cx, cy = bx0 + ox, by0 + oy
                C, S, _, n = _orientation_stats(gx, gy, cx, cy, 4.0, rmax, step=3 if stage == 0 else 2)
                R = math.hypot(C, S)
                if stage == 0:
                    scores.append(R)
                if R > best[0]:
                    best = (R, cx, cy)
    sc = np.array(scores) if scores else np.array([0.0])
    contrast = float((best[0] - np.median(sc)) / (best[0] + 1e-9))
    return best[1], best[2], {"search_radius_px": span, "analysis_radius_px": rmax, "peak_R": best[0],
                              "centre_sharpness": contrast}


def circulation_features(c, cx, cy, rmax, hemisphere="N"):
    gx, gy = _grads(c)
    C, S, _, n = _orientation_stats(gx, gy, cx, cy, 4.0, rmax, step=2)
    R = math.hypot(C, S)
    mu = math.degrees(0.5 * math.atan2(S, C))
    cyclonic_sign = 1 if hemisphere == "N" else -1
    if R < 0.2:
        hand = "no coherent pattern"
    elif abs(mu) < 8:
        hand = "concentric (no clear spiral curvature)"
    elif mu * cyclonic_sign > 0:
        hand = "spiral inward in the cyclonic sense for this hemisphere"
    else:
        hand = "spiral inward in the anti-cyclonic sense for this hemisphere"
    return {"concentricity": C, "coherence": R, "offset_deg": mu, "spiral_sense": hand, "n_px": n}


def symmetry(c, cx, cy, rmax):
    """Share of cloudiness variance in the disk explained by its radial profile (1 = perfectly axisymmetric)."""
    h, w = c.shape
    ys, xs = np.mgrid[0:h, 0:w]
    r = np.hypot(xs - cx, ys - cy)
    m = r <= rmax
    v = c[m]
    if v.size < 50 or v.var() < 1e-8:
        return 0.0
    idx = (r[m] / 3.0).astype(int)
    sums, cnt = np.bincount(idx, v), np.bincount(idx)
    prof = (sums / np.maximum(cnt, 1))[idx]
    return float(np.clip(1 - ((v - prof) ** 2).sum() / ((v - v.mean()) ** 2).sum(), 0, 1))


def eye_candidate(c, cx, cy, rmax, thr_conv):
    """Eye-like feature candidate: a clearer centre surrounded by a nearly closed cold ring. Heuristic only."""
    h, w = c.shape
    ys, xs = np.mgrid[0:h, 0:w]
    r = np.hypot(xs - cx, ys - cy)
    core = r <= 0.10 * rmax
    ring = (r > 0.10 * rmax) & (r <= 0.40 * rmax)
    if core.sum() < 5 or ring.sum() < 30:
        return {"candidate": False, "contrast": 0.0, "ring_closure": 0.0}
    contrast = float(c[ring].mean() - c[core].mean())
    ang = (np.degrees(np.arctan2(-(ys - cy), xs - cx))[ring] + 360) % 360
    bins = (ang // 30).astype(int)
    cov = [float((c[ring][bins == b] >= thr_conv).mean()) if (bins == b).any() else 0.0 for b in range(12)]
    closure = float(np.mean([x > 0.5 for x in cov]))
    return {"candidate": bool(contrast >= 0.15 and closure >= 0.75), "contrast": round(contrast, 3),
            "ring_closure": round(closure, 2)}


def flow_circulation(flow, cx, cy, rmax, dt_h):
    """Apparent circulation of the cloud-motion field around (cx, cy), CCW positive in a y-up frame.
    Cloud motion is not wind: treat as supporting evidence only."""
    h, w = flow.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w]
    dx, dy = xs - cx, -(ys - cy)
    r = np.hypot(dx, dy)
    m = (r >= 4) & (r <= rmax)
    if m.sum() < 30:
        return {"tangential_px_per_h": float("nan"), "mean_vorticity_per_h": float("nan")}
    u, v = flow[..., 0], -flow[..., 1]
    et_x, et_y = -dy / (r + 1e-9), dx / (r + 1e-9)                     # CCW tangential unit vector
    tang = float(np.mean((u * et_x + v * et_y)[m])) / dt_h
    sm = cv2.GaussianBlur(flow, (0, 0), 3.0)
    zeta = -np.gradient(sm[..., 1], axis=1) + np.gradient(sm[..., 0], axis=0)
    return {"tangential_px_per_h": tang, "mean_vorticity_per_h": float(np.mean(zeta[r <= 0.5 * rmax])) / dt_h}
