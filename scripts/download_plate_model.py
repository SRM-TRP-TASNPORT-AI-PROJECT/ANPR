#!/usr/bin/env python3
"""Download a selected YOLOv11 plate model from the upstream Hugging Face repo.

Weights are third-party binaries, are not bundled with this repository, and
are not implicitly fetched by application startup. Review the model card and
AGPL-3.0 terms before use. The upstream publishes the following approximate
sizes: n 5.47 MB, s 19.2 MB, m 40.5 MB, l 51.2 MB, x 114 MB.
"""

from __future__ import annotations

import argparse
import os
import sys
import urllib.request
from pathlib import Path

REPOSITORY = "morsetechlab/yolov11-license-plate-detection"
BASE_URL = f"https://huggingface.co/{REPOSITORY}/resolve/main"
FILENAMES = {variant: f"license-plate-finetune-v1{variant}.pt" for variant in ("n", "s", "m", "l", "x")}


def download(variant: str, output_dir: Path) -> Path:
    filename = FILENAMES[variant]
    destination = output_dir / filename
    output_dir.mkdir(parents=True, exist_ok=True)
    if destination.exists() and destination.stat().st_size > 1024 * 1024:
        print(f"Model already exists: {destination}")
        return destination

    temporary = destination.with_suffix(destination.suffix + ".part")
    request = urllib.request.Request(f"{BASE_URL}/{filename}", headers={"User-Agent": "SRM-TRP-ANPR-model-downloader"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            total = int(response.headers.get("Content-Length", "0"))
            copied = 0
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
                copied += len(chunk)
                if total:
                    print(f"\rDownloaded {copied / 1024**2:.1f}/{total / 1024**2:.1f} MB", end="", flush=True)
        if temporary.stat().st_size < 1024 * 1024:
            raise RuntimeError("download is unexpectedly small; check the URL/model card")
        os.replace(temporary, destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    print(f"\nSaved {destination}")
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=sorted(FILENAMES), default="s")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "data" / "models")
    args = parser.parse_args()
    try:
        path = download(args.variant, args.output)
    except (OSError, RuntimeError) as exc:
        print(f"Download failed: {exc}", file=sys.stderr)
        return 1
    print(f"Downloaded weights: {path}")
    print("Configure ANPR_YOLO_WEIGHTS to this path if it differs from data/models.")
    print("On first API health check, installed Ultralytics will attempt to load and validate the weights.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
