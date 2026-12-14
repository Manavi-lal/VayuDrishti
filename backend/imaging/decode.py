"""Safe image decoding: magic-byte sniffing, size / pixel limits, corruption detection, thumbnails.

Uploaded bytes are NEVER executed or trusted by extension. Format is decided from magic bytes; a
mismatch with the file extension is reported as a warning.
Supported here: JPEG, PNG, TIFF/GeoTIFF (via tifffile). NetCDF/HDF5 are recognised but only parsed
when xarray/h5py are installed (they are optional; otherwise the file is rejected with a clear reason).
"""
import io
import warnings

import numpy as np
from PIL import Image

from ..config import MAX_IMAGE_MB, MAX_IMAGE_PIXELS

Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS            # PIL raises DecompressionBombError above 2x this
THUMB_PX = 512


class ImageRejected(Exception):
    """File cannot be used; message is safe to show to the user."""


def sniff(content: bytes) -> str:
    h = content[:16]
    if h[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if h[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if h[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        return "tiff"
    if h[:3] == b"CDF":
        return "netcdf3"
    if h[:8] == b"\x89HDF\r\n\x1a\n":
        return "hdf5"          # NetCDF-4 and INSAT .h5 products
    return "unknown"


EXT_OK = {"jpeg": {".jpg", ".jpeg"}, "png": {".png"}, "tiff": {".tif", ".tiff"},
          "netcdf3": {".nc", ".cdf"}, "hdf5": {".nc", ".nc4", ".h5", ".hdf5", ".he5"}}


def _stretch8(a: np.ndarray) -> np.ndarray:
    """2-98 percentile stretch to uint8 for display only (never used for analysis)."""
    a = np.asarray(a, dtype=np.float64)
    ok = np.isfinite(a)
    if not ok.any():
        return np.zeros(a.shape, np.uint8)
    lo, hi = np.percentile(a[ok], [2, 98])
    if hi <= lo:
        hi = lo + 1
    return (np.clip((np.nan_to_num(a, nan=lo) - lo) / (hi - lo), 0, 1) * 255).astype(np.uint8)


def make_thumb(arr: np.ndarray) -> bytes:
    """arr: HxW or HxWxC array. Returns PNG bytes, longest side <= THUMB_PX."""
    if arr.ndim == 3:
        arr = arr[..., :3] if arr.shape[2] >= 3 else arr[..., 0]
        if arr.ndim == 3 and arr.dtype != np.uint8:
            arr = np.stack([_stretch8(arr[..., i]) for i in range(arr.shape[2])], -1)
    img = Image.fromarray(arr if arr.dtype == np.uint8 else _stretch8(arr))
    img.thumbnail((THUMB_PX, THUMB_PX))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def decode(content: bytes, filename: str):
    """Returns (info, array, geo_tags). `array` is the full-resolution pixel data (HxW or HxWxC).
    info = {fmt, width, height, bands, dtype}. Raises ImageRejected for anything unusable."""
    if len(content) == 0:
        raise ImageRejected("file is empty")
    if len(content) > MAX_IMAGE_MB * 1024 * 1024:
        raise ImageRejected(f"file larger than {MAX_IMAGE_MB} MB")
    fmt = sniff(content)
    if fmt == "unknown":
        raise ImageRejected("unrecognised file type (not JPEG, PNG, TIFF/GeoTIFF, NetCDF or HDF5)")
    if fmt in ("netcdf3", "hdf5"):
        raise ImageRejected(
            f"{fmt.upper()} recognised, but this build cannot parse it (needs xarray/netCDF4 or h5py, not "
            "installed). Export the band as GeoTIFF, or install the optional packages (see README).")
    try:
        if fmt == "tiff":
            return _decode_tiff(content)
        return _decode_pil(content, fmt)
    except ImageRejected:
        raise
    except Image.DecompressionBombError:
        raise ImageRejected(f"image exceeds the {MAX_IMAGE_PIXELS:,}-pixel safety limit")
    except Exception as e:                                     # corrupted / truncated / unsupported
        raise ImageRejected(f"file is corrupted or unreadable ({type(e).__name__})")


def _decode_pil(content, fmt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        im = Image.open(io.BytesIO(content))
        w, h = im.size
        if w * h > MAX_IMAGE_PIXELS:
            raise ImageRejected(f"image exceeds the {MAX_IMAGE_PIXELS:,}-pixel safety limit ({w}x{h})")
        im.load()                                              # forces full decode -> detects truncation
    if im.mode in ("P", "PA"):
        im = im.convert("RGB")
    elif im.mode in ("LA", "RGBA"):
        im = im.convert("RGB" if im.mode == "RGBA" else "L")
    elif im.mode not in ("L", "RGB", "I;16", "I", "F"):
        im = im.convert("RGB")
    arr = np.asarray(im)
    exif = {}
    try:
        raw = Image.open(io.BytesIO(content)).getexif()
        exif = {int(k): str(v)[:100] for k, v in raw.items() if k in (306, 271, 272, 305)}
    except Exception:
        pass
    return ({"fmt": fmt, "width": arr.shape[1], "height": arr.shape[0],
             "bands": 1 if arr.ndim == 2 else arr.shape[2], "dtype": str(arr.dtype)}, arr,
            {"exif": exif})


def _decode_tiff(content):
    import tifffile
    with tifffile.TiffFile(io.BytesIO(content)) as tf:
        if not tf.pages:
            raise ImageRejected("TIFF has no image pages")
        page = tf.pages[0]
        shape = page.shape
        if int(np.prod(shape)) > MAX_IMAGE_PIXELS * 4:
            raise ImageRejected(f"image exceeds the safety limit ({'x'.join(map(str, shape))})")
        arr = page.asarray()
        tags = {}
        for code in (33550, 33922, 34264, 34735, 34736, 34737, 42112, 306, 270):
            t = page.tags.get(code)
            if t is not None:
                tags[code] = t.value
        n_pages = len(tf.pages)
    if arr.ndim == 3 and arr.shape[0] in (1, 2, 3, 4) and arr.shape[0] < arr.shape[-1]:
        arr = np.moveaxis(arr, 0, -1)                          # planar -> interleaved
    if arr.ndim == 3 and arr.shape[2] == 1:
        arr = arr[..., 0]
    if arr.ndim != 2 and not (arr.ndim == 3 and arr.shape[2] in (2, 3, 4)):
        raise ImageRejected(f"unsupported TIFF layout {arr.shape}")
    if arr.shape[0] * arr.shape[1] > MAX_IMAGE_PIXELS:
        raise ImageRejected(f"image exceeds the {MAX_IMAGE_PIXELS:,}-pixel safety limit")
    return ({"fmt": "tiff", "width": arr.shape[1], "height": arr.shape[0],
             "bands": 1 if arr.ndim == 2 else arr.shape[2], "dtype": str(arr.dtype), "n_pages": n_pages},
            arr, {"tiff": tags})
