#!/usr/bin/env python
"""Download the bootstrap plate detector so the engine runs before you train your own.

Uses the ``open-image-models`` package (dev-time only) to fetch a small
YOLOv9-tiny end-to-end ONNX plate detector and copies it to
``models/plate_detector.onnx``.

IMPORTANT: confirm the model/dataset licence at
https://github.com/ankandrew/open-image-models before distributing an installer
that bundles it. Phase 5 replaces it with a detector trained on Indian plates.

    pip install open-image-models
    python tools/fetch_bootstrap_model.py
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

NAME = "yolo-v9-t-384-license-plate-end2end"


def main() -> int:
    try:
        from open_image_models import LicensePlateDetector
    except ImportError:
        print("pip install open-image-models first", file=sys.stderr)
        return 2
    LicensePlateDetector(detection_model=NAME)  # triggers the download
    cache = Path.home() / ".cache" / "open-image-models" / NAME
    found = sorted(cache.glob("*.onnx"))
    if not found:
        print(f"Model not found in {cache}", file=sys.stderr)
        return 1
    out = Path("models/plate_detector.onnx")
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(found[0], out)
    print(f"Wrote {out} ({out.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
