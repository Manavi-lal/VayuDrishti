# VayuDrishti update: automatic image-label metadata

## Preserved
The existing application, dashboard, roles/authentication, upload sessions, comparison, temporal analysis,
cyclone report, alerts, district-risk pages, data, model artifacts, and tests are retained.

## Added
- Per-image **Auto-detect image labels** action in Multi-Satellite Upload.
- Optional OCR of image header/footer labels for timestamp, satellite/platform, sensor, channel, storm ID,
  printed centre coordinates, and displayed wind annotation.
- OCR suggestions are applied only to empty metadata fields and marked with `ocr` provenance.
- Added a small filename-keyed sidecar catalogue for the four selected Tauktae raw images from the supplied INSAT-3D dataset. It restores timestamps, channel/platform and reference-panel centre annotations for the exact filenames (including `53_2.jpg`, `68_1.jpg`, `86_2.jpg`, `82_1.jpg`).
- OCR centre/storm/wind annotations are stored separately as unverified source annotations.
- Analysis result records now carry the available image metadata into the report workflow.
- M15 is recognised as a thermal-IR channel.
- UI exposes sensor metadata and M15.
- README explains Windows Tesseract installation and scientific limits.

## Important limits
This is metadata assistance, not a trained image-to-cyclone forecasting model. OCR works only when readable
labels are visible in the uploaded image and Tesseract is installed. It cannot derive exact geographic bounds
from an unreferenced image, calibrate an 8-bit JPEG, or guarantee storm identity/intensity/landfall time.
If no timestamp can be read from the image or filename, temporal analysis still requires a trustworthy
timestamp. If bounds are missing, same-area alignment remains a user assertion and motion stays in pixels.

## Validation
The existing automated test suite passes: 132 passed. JavaScript syntax and Python compilation checks pass.
