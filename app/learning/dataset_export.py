"""Human-in-the-loop training export.

Builds one zip with everything needed to retrain:

* ``ocr/``      - plate crops + ``labels.csv`` + ``rec_gt.txt`` (PaddleOCR/RapidOCR format)
* ``detector/`` - full frames + YOLO label files + ``data.yaml`` (upload straight to Roboflow/Colab)
* rejected frames become negative samples (empty label file)
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path

import cv2

from ..db import Database

README = """SRM TRP ANPR training export
============================
ocr/crops/*.jpg + ocr/labels.csv   -> corrected plate text per crop (OCR fine-tuning / evaluation)
ocr/rec_gt.txt                     -> same labels in PaddleOCR recognition format (path<TAB>text)
detector/images + detector/labels  -> YOLO format; class 0 = plate (upload the detector/ folder to Roboflow)
Empty label files are negatives (frames a human said contain no readable plate).

Evaluate the current model on these crops:
  python -m tools.benchmark --crops ocr/crops --labels ocr/labels.csv
"""


def build_dataset_zip(db: Database, only_new: bool = False) -> tuple[bytes, dict]:
    """Return (zip bytes, summary). Marks the included events as exported."""
    rows = db.training_candidates(only_new)
    buf = io.BytesIO()
    summary = {"ocr_crops": 0, "detector_images": 0, "negatives": 0, "skipped": 0}
    labels: list[tuple[str, str]] = []
    used: list[int] = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for r in rows:
            uid = r["uuid"]
            crop = Path(r["crop_path"]) if r.get("crop_path") else None
            frame = Path(r["frame_path"]) if r.get("frame_path") else None
            took = False
            if r["rejected"]:
                if frame and frame.is_file():
                    zf.write(frame, f"detector/images/{uid}.jpg")
                    zf.writestr(f"detector/labels/{uid}.txt", "")
                    summary["negatives"] += 1
                    took = True
            else:
                if r["plate"] and crop and crop.is_file():
                    zf.write(crop, f"ocr/crops/{uid}.jpg")
                    labels.append((f"{uid}.jpg", r["plate"]))
                    summary["ocr_crops"] += 1
                    took = True
                if frame and frame.is_file() and r.get("box"):
                    try:
                        x1, y1, x2, y2, w, h = json.loads(r["box"])
                        line = f"0 {(x1 + x2) / 2 / w:.6f} {(y1 + y2) / 2 / h:.6f} {(x2 - x1) / w:.6f} {(y2 - y1) / h:.6f}\n"
                        zf.write(frame, f"detector/images/{uid}.jpg")
                        zf.writestr(f"detector/labels/{uid}.txt", line)
                        summary["detector_images"] += 1
                        took = True
                    except (ValueError, TypeError):
                        pass
            if took:
                used.append(r["id"])
            else:
                summary["skipped"] += 1
        sio = io.StringIO()
        w = csv.writer(sio)
        w.writerow(["filename", "plate"])
        w.writerows(labels)
        zf.writestr("ocr/labels.csv", sio.getvalue())
        zf.writestr("ocr/rec_gt.txt", "".join(f"crops/{f}\t{t}\n" for f, t in labels))
        zf.writestr("detector/data.yaml",
                    "path: .\ntrain: images\nval: images\nnc: 1\nnames: ['plate']\n")
        zf.writestr("README.txt", README)
    db.mark_exported(used)
    summary["events"] = len(used)
    return buf.getvalue(), summary


def dataset_summary(db: Database) -> dict:
    rows = db.training_candidates(False)
    new = [r for r in rows if not r.get("exported_for_training")]
    return {
        "verified": len(rows), "new_since_last_export": len(new),
        "with_frames": sum(1 for r in rows if r.get("frame_path")),
        "rejected": sum(1 for r in rows if r["rejected"]),
    }
