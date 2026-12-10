#!/usr/bin/env python
"""ANPR benchmark / test mode.

Measures FPS, per-stage latency, detection rate, OCR accuracy and peak RAM on
recorded videos, image folders, plate-crop folders, a webcam or an RTSP/HTTP
stream, and writes JSON + Markdown reports to ``reports/``.

Examples (run from the repository root)::

    # video with known plates -> precision/recall of locked plates
    python -m tools.benchmark --video data/test/gate.mp4 --expect TN09AB1234,KA01MJ4567

    # folder of full photos; ground truth from labels.csv (filename,plate)
    python -m tools.benchmark --images data/test/photos --labels data/test/labels.csv

    # folder of tight plate crops named like TN09AB1234_001.jpg (truth = text before '_')
    python -m tools.benchmark --crops data/test/crops --truth-from-filename

    # phone IP camera, 60 seconds, simulate a slow laptop (every 2nd frame)
    python -m tools.benchmark --stream http://192.168.1.25:8080/video --seconds 60 --every 2

    # webcam 0
    python -m tools.benchmark --camera 0 --seconds 30
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is in requirements
    psutil = None

from app.engine.pipeline import ANPRPipeline, EngineConfig
from app.engine.plates_in import normalize_text

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


# -- helpers -------------------------------------------------------------
def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def char_accuracy(pred: str, truth: str) -> float:
    if not truth:
        return 0.0
    return max(0.0, 1 - levenshtein(pred, truth) / len(truth))


def rss_mb() -> float:
    return psutil.Process().memory_info().rss / 1e6 if psutil else 0.0


class PeakRam:
    def __init__(self):
        self.peak = rss_mb()

    def sample(self):
        self.peak = max(self.peak, rss_mb())


def pctl(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def stage_stats(values: list[float]) -> dict:
    return {
        "mean_ms": round(statistics.fmean(values), 2) if values else 0.0,
        "p95_ms": round(pctl(values, 0.95), 2),
        "max_ms": round(max(values), 2) if values else 0.0,
    }


def load_labels(path: Path) -> dict[str, str]:
    labels: dict[str, str] = {}
    with path.open(newline="", encoding="utf-8-sig") as fh:
        for row in csv.reader(fh):
            if len(row) >= 2 and row[0].strip().lower() not in {"filename", "file", "image"}:
                labels[Path(row[0]).name] = normalize_text(row[1])
    return labels


def list_images(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.suffix.lower() in IMAGE_EXT)


# -- modes ---------------------------------------------------------------
def run_images(pipe: ANPRPipeline, files: list[Path], truth: dict[str, str], is_crop: bool, peak: PeakRam) -> dict:
    t_total = time.perf_counter()
    detect_hits = n_pred = exact = labelled = 0
    char_acc: list[float] = []
    per_image: list[dict] = []
    latencies: list[float] = []
    for f in files:
        img = cv2.imread(str(f))
        if img is None:
            per_image.append({"file": f.name, "error": "unreadable"})
            continue
        t0 = time.perf_counter()
        reads = pipe.read_once(img, is_crop=is_crop)
        latencies.append((time.perf_counter() - t0) * 1000)
        peak.sample()
        best = max(reads, key=lambda r: r[1].confidence, default=None)
        if best is not None:
            detect_hits += 1
        pred = best[1].plate if best and best[1].valid else ""
        raw = best[1].raw_text if best else ""
        if pred:
            n_pred += 1
        row = {"file": f.name, "raw": raw, "plate": pred, "conf": round(best[1].confidence, 3) if best else 0.0}
        t = truth.get(f.name)
        if t:
            labelled += 1
            ok = pred == t
            exact += ok
            ca = char_accuracy(pred or raw, t)
            char_acc.append(ca)
            row.update(truth=t, correct=ok, char_acc=round(ca, 3))
        per_image.append(row)
    wall = time.perf_counter() - t_total
    n = len(files)
    return {
        "mode": "crops" if is_crop else "images",
        "images": n,
        "wall_s": round(wall, 2),
        "throughput_img_per_s": round(n / wall, 2) if wall else 0.0,
        "latency": stage_stats(latencies),
        "plate_found_rate": round(detect_hits / n, 4) if n else 0.0,
        "valid_plate_rate": round(n_pred / n, 4) if n else 0.0,
        "labelled": labelled,
        "exact_match_accuracy": round(exact / labelled, 4) if labelled else None,
        "mean_char_accuracy": round(statistics.fmean(char_acc), 4) if char_acc else None,
        "per_image": per_image,
    }


def open_capture(args) -> tuple[cv2.VideoCapture, str]:
    if args.video:
        return cv2.VideoCapture(args.video), f"video:{args.video}"
    if args.stream:
        return cv2.VideoCapture(args.stream), f"stream:{args.stream.split('@')[-1]}"
    return cv2.VideoCapture(int(args.camera)), f"camera:{args.camera}"


def run_stream(pipe: ANPRPipeline, args, expected: set[str], peak: PeakRam) -> dict:
    cap, label = open_capture(args)
    if not cap.isOpened():
        raise SystemExit(f"Could not open source: {label}")
    source_fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    events, suppressed = [], []
    stage: dict[str, list[float]] = {"detect": [], "ocr": [], "frame": []}
    frames = processed = det_frames = 0
    deadline = time.perf_counter() + args.seconds if args.seconds else None
    t_start = time.perf_counter()
    bad_reads = 0
    while True:
        if deadline and time.perf_counter() > deadline:
            break
        if args.max_frames and processed >= args.max_frames:
            break
        ok, frame = cap.read()
        if not ok or frame is None:
            bad_reads += 1
            if args.video or bad_reads > 30:
                break
            time.sleep(0.05)
            continue
        frames += 1
        if (frames - 1) % max(1, args.every) != 0:
            continue
        t0 = time.perf_counter()
        res = pipe.process(frame)
        stage["frame"].append((time.perf_counter() - t0) * 1000)
        for k in ("detect", "ocr"):
            if k in res.timings_ms:
                stage[k].append(res.timings_ms[k])
        processed += 1
        det_frames += bool(res.detections)
        events += res.events
        suppressed += res.suppressed
        if processed % 25 == 0:
            peak.sample()
    events += pipe.flush()
    cap.release()
    wall = time.perf_counter() - t_start
    peak.sample()
    locked = [e.plate for e in events if e.plate and e.status == "confirmed"]
    review = [e for e in events if e.status == "needs_review"]
    out = {
        "mode": "stream",
        "source": label,
        "source_fps": round(source_fps, 1),
        "frames_read": frames,
        "frames_processed": processed,
        "wall_s": round(wall, 2),
        "processing_fps": round(processed / wall, 2) if wall else 0.0,
        "stage_latency": {k: stage_stats(v) for k, v in stage.items()},
        "detection_rate": round(det_frames / processed, 4) if processed else 0.0,
        "confirmed_plates": sorted(set(locked)),
        "confirmed_events": len(locked),
        "needs_review_events": len(review),
        "suppressed_duplicates": len(suppressed),
        "events": [
            {"plate": e.plate, "raw": e.raw_text, "conf": round(e.confidence, 3),
             "status": e.status, "frames": e.frames, "frame": e.frame_idx} for e in events
        ],
        "engine_stats": pipe.stats,
    }
    if expected:
        got = set(locked)
        tp = len(got & expected)
        out.update(
            expected=sorted(expected),
            precision=round(tp / len(got), 4) if got else None,
            recall=round(tp / len(expected), 4),
            false_plates=sorted(got - expected),
            missed_plates=sorted(expected - got),
        )
    return out


# -- reporting -----------------------------------------------------------
def to_markdown(result: dict, cfg: EngineConfig, ram_mb: float) -> str:
    lines = [f"# ANPR benchmark — {datetime.now():%Y-%m-%d %H:%M}", "", "| Metric | Value |", "|---|---|"]
    skip = {"per_image", "events", "engine_stats", "stage_latency", "latency"}
    for k, v in result.items():
        if k in skip:
            continue
        lines.append(f"| {k} | {v} |")
    lines.append(f"| peak_ram_mb | {ram_mb:.0f} |")
    for key in ("latency", "stage_latency"):
        block = result.get(key)
        if not block:
            continue
        lines += ["", f"## {key}", "", "| stage | mean ms | p95 ms | max ms |", "|---|---|---|---|"]
        items = block.items() if key == "stage_latency" else [("per image", block)]
        for name, st in items:
            lines.append(f"| {name} | {st['mean_ms']} | {st['p95_ms']} | {st['max_ms']} |")
    if result.get("events"):
        lines += ["", "## Events", "", "| plate | raw | conf | status | frames |", "|---|---|---|---|---|"]
        lines += [f"| {e['plate']} | {e['raw']} | {e['conf']} | {e['status']} | {e['frames']} |" for e in result["events"]]
    wrong = [r for r in result.get("per_image", []) if r.get("correct") is False]
    if wrong:
        lines += ["", "## Misreads", "", "| file | raw | read | truth |", "|---|---|---|---|"]
        lines += [f"| {r['file']} | {r['raw']} | {r['plate']} | {r['truth']} |" for r in wrong[:50]]
    lines += ["", "## Engine config", "", "```json", json.dumps(cfg.__dict__, indent=2), "```"]
    return "\n".join(lines) + "\n"


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="ANPR benchmark / test mode", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--video", help="recorded .mp4/.avi file")
    src.add_argument("--images", help="folder of full vehicle photos")
    src.add_argument("--crops", help="folder of tight plate crops (skips detection)")
    src.add_argument("--stream", help="RTSP / HTTP MJPEG URL (e.g. phone IP camera)")
    src.add_argument("--camera", help="webcam index, e.g. 0")
    ap.add_argument("--model", default="models/plate_detector.onnx")
    ap.add_argument("--config", help="JSON file with EngineConfig overrides")
    ap.add_argument("--labels", help="CSV filename,plate for --images/--crops")
    ap.add_argument("--truth-from-filename", action="store_true", help="truth = text before first '_' or '-' in the filename")
    ap.add_argument("--expect", default="", help="comma separated plates expected in a video/stream")
    ap.add_argument("--seconds", type=float, default=0, help="stop live sources after N seconds")
    ap.add_argument("--max-frames", type=int, default=0)
    ap.add_argument("--every", type=int, default=1, help="process every Nth frame (simulate slower hardware)")
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--out", default="reports", help="report folder")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING)
    cfg_data = json.loads(Path(args.config).read_text()) if args.config else {}
    cfg = EngineConfig.from_dict({"model_path": args.model, "threads": args.threads, **cfg_data})
    peak = PeakRam()
    folder = args.images or args.crops
    if folder is None and not Path(cfg.model_path).is_file():
        raise SystemExit(f"Detector model not found: {cfg.model_path}")
    t_load = time.perf_counter()
    if args.crops:
        from app.engine.ocr import RapidOCRBackend

        class _NoDetector:
            def detect(self, frame):
                return []

        pipe = ANPRPipeline(cfg, detector=_NoDetector(), ocr=RapidOCRBackend(cfg.threads))
    else:
        pipe = ANPRPipeline(cfg)
    # warm up OCR so model load time is not counted as latency
    warm = cv2.imread(str(list_images(Path(folder))[0])) if folder and list_images(Path(folder)) else None
    if warm is not None:
        pipe.read_once(warm, is_crop=bool(args.crops))
    load_s = time.perf_counter() - t_load
    peak.sample()

    if folder:
        files = list_images(Path(folder))
        if not files:
            raise SystemExit(f"No images found in {folder}")
        truth = load_labels(Path(args.labels)) if args.labels else {}
        if args.truth_from_filename:
            truth.update({f.name: normalize_text(f.stem.replace("-", "_").split("_")[0]) for f in files})
        result = run_images(pipe, files, truth, bool(args.crops), peak)
    else:
        expected = {normalize_text(p) for p in args.expect.split(",") if p.strip()}
        result = run_stream(pipe, args, expected, peak)
    result["model_load_s"] = round(load_s, 2)
    result["peak_ram_mb"] = round(peak.peak)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (out_dir / f"benchmark-{stamp}.json").write_text(json.dumps({"result": result, "config": cfg.__dict__}, indent=2))
    (out_dir / f"benchmark-{stamp}.md").write_text(to_markdown(result, cfg, peak.peak), encoding="utf-8")

    print(f"\n=== ANPR benchmark ({result['mode']}) ===")
    for k, v in result.items():
        if k not in {"per_image", "events", "engine_stats", "stage_latency", "latency"}:
            print(f"{k:24} {v}")
    for key in ("latency", "stage_latency"):
        blk = result.get(key)
        if blk:
            items = blk.items() if key == "stage_latency" else [("per image", blk)]
            for name, st in items:
                print(f"  {name:12} mean {st['mean_ms']:>8} ms   p95 {st['p95_ms']:>8} ms")
    print(f"\nReports written to {out_dir}/benchmark-{stamp}.(json|md)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
