"""SYNTHETIC cloud-field generator with known ground truth, used ONLY by tests (never presented as satellite data)."""
import numpy as np
from scipy.ndimage import gaussian_filter, shift as ndshift


def smooth_noise(size, seed, sigma=14, amp=0.25):
    r = np.random.default_rng(seed).normal(size=(size, size))
    r = gaussian_filter(r, sigma)
    return amp * (r - r.min()) / (r.max() - r.min())


def vortex(size=256, centre=(128, 128), kappa=-1.5, arm_amp=0.45, core_amp=0.35, extent=70, core_r=22, arms=2,
           phase=0.0, bg=None, noise=0.0, seed=0):
    """Spiral cloud system. kappa = d(theta)/d(ln r) in a north-up frame: kappa<0 -> arms wind inward counter-clockwise."""
    ys, xs = np.mgrid[0:size, 0:size].astype(np.float64)
    dx, dy = xs - centre[0], -(ys - centre[1])
    r = np.hypot(dx, dy) + 1e-6
    th = np.arctan2(dy, dx)
    env = np.exp(-(r / extent) ** 2)
    spiral = 0.5 + 0.5 * np.cos(arms * (th - kappa * np.log(r / 20.0) + phase))
    c = (bg if bg is not None else 0.0) + core_amp * np.exp(-(r / core_r) ** 2) + arm_amp * env * spiral * (r > 6)
    if noise:
        c = c + np.random.default_rng(seed).normal(0, noise, c.shape)
    return np.clip(c, 0, 1).astype(np.float32)


def squall_line(size=256, centre=(128, 128), length=120, width=10, angle_deg=30, amp=0.8, bg=None):
    ys, xs = np.mgrid[0:size, 0:size].astype(np.float64)
    a = np.deg2rad(angle_deg)
    u = (xs - centre[0]) * np.cos(a) + (ys - centre[1]) * np.sin(a)
    v = -(xs - centre[0]) * np.sin(a) + (ys - centre[1]) * np.cos(a)
    c = (bg if bg is not None else 0.0) + amp * np.exp(-(u / length) ** 4) * np.exp(-(v / width) ** 2)
    return np.clip(c, 0, 1).astype(np.float32)


def translate(img, dx, dy):
    return ndshift(img, (dy, dx), order=1, mode="nearest").astype(np.float32)


def to_png_bytes(c):
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.fromarray((np.clip(c, 0, 1) * 255).astype(np.uint8)).save(b, "PNG")
    return b.getvalue()
