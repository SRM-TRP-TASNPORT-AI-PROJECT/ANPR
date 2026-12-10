#!/usr/bin/env python
"""Export a trained YOLO plate detector (``best.pt``) to ONNX for the CPU engine.

Run this on a DEV machine or in Google Colab — NOT inside the installed app
(the app deliberately ships without PyTorch/Ultralytics).

    pip install ultralytics onnx onnxslim
    python tools/export_onnx.py best.pt --imgsz 416 --out models/plate_detector.onnx
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("weights", help="path to best.pt")
    ap.add_argument("--imgsz", type=int, default=416, help="static input size (320/416 for weak CPUs)")
    ap.add_argument("--out", default="models/plate_detector.onnx")
    ap.add_argument("--opset", type=int, default=12)
    args = ap.parse_args(argv)
    try:
        from ultralytics import YOLO
    except ImportError:
        print("ultralytics is required for export: pip install ultralytics onnx onnxslim", file=sys.stderr)
        return 2
    exported = YOLO(args.weights).export(format="onnx", imgsz=args.imgsz, opset=args.opset, simplify=True, dynamic=False)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(exported, out)
    print(f"Wrote {out} ({out.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
