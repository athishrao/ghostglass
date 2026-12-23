"""Benchmark macOS Vision OCR worker (.fast vs .accurate) on synthetic fixtures."""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

from ghostglass.ocr.vision_client import VisionOCRClient

ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = ROOT / "fixtures"
WORKER_PATH = ROOT / "bin" / "vision_worker"


def _normalize_for_match(text: str) -> str:
    return "".join(text.split()).lower()


def run_level(client: VisionOCRClient, manifest: list[dict], level: str) -> dict:
    latencies: list[float] = []
    total_expected = 0
    total_found = 0
    per_file: list[tuple[str, float, int, int]] = []

    for entry in manifest:
        img_bytes = (FIXTURES_DIR / entry["file"]).read_bytes()
        result = client.recognize(img_bytes, recognition_level=level, timeout_seconds=15.0)
        latencies.append(result.latency_ms)

        joined = _normalize_for_match(" ".join(line.text for line in result.lines))
        expected = entry["expected_secrets"]
        found = sum(1 for item in expected if _normalize_for_match(item["value"]) in joined)
        total_expected += len(expected)
        total_found += found
        per_file.append((entry["file"], result.latency_ms, found, len(expected)))

    lat_sorted = sorted(latencies)
    p50 = statistics.median(lat_sorted) if lat_sorted else 0.0
    p95 = lat_sorted[int(0.95 * (len(lat_sorted) - 1))] if lat_sorted else 0.0
    recall = (total_found / total_expected * 100.0) if total_expected else 0.0
    return {
        "level": level,
        "p50_ms": p50,
        "p95_ms": p95,
        "found": total_found,
        "expected": total_expected,
        "recall_pct": recall,
        "per_file": per_file,
    }


def main() -> int:
    manifest_path = FIXTURES_DIR / "manifest.json"
    if not manifest_path.exists():
        print("Missing fixtures/manifest.json — run scripts/generate_fixtures.py first.")
        return 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    client = VisionOCRClient(worker_path=WORKER_PATH)
    try:
        # Warm up once
        first_bytes = (FIXTURES_DIR / manifest[0]["file"]).read_bytes()
        client.recognize(first_bytes, recognition_level="fast", timeout_seconds=20.0)

        print("| Level | p50 (ms) | p95 (ms) | Secrets Found | Recall |")
        print("|-------|----------|----------|---------------|--------|")
        for level in ("fast", "accurate"):
            stats = run_level(client, manifest, level)
            print(
                f"| `{level}` | {stats['p50_ms']:.1f} | {stats['p95_ms']:.1f} "
                f"| {stats['found']}/{stats['expected']} | {stats['recall_pct']:.1f}% |"
            )
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
