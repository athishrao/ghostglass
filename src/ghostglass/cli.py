"""GhostGlass CLI: serve | test | stats."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import uvicorn

from ghostglass.audit import AuditLogger
from ghostglass.config import GhostGlassConfig, load_config
from ghostglass.detector import SecretDetector
from ghostglass.image_redactor import ImageRedactor
from ghostglass.ocr.vision_client import VisionOCRClient
from ghostglass.payload_walker import AuditEvent
from ghostglass.proxy import build_wired_app

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_cli_config(explicit: str | None = None) -> GhostGlassConfig:
    """Load config so that the commands work from any directory."""
    path = Path(explicit).expanduser() if explicit is not None else None
    if path is None:
        candidates = (Path("config.yaml"), _PROJECT_ROOT / "config.yaml")
        path = next((c for c in candidates if c.exists()), None)
    cfg = load_config(path)
    worker = Path(cfg.ocr.worker_path).expanduser()
    if not worker.is_absolute():
        for base in (path.parent if path else Path.cwd(), _PROJECT_ROOT):
            if (base / worker).exists():
                cfg.ocr.worker_path = str((base / worker).resolve())
                break
    return cfg


def _cmd_serve(args: argparse.Namespace) -> int:
    cfg = load_cli_config(args.config)
    app = build_wired_app(cfg)
    token = app.state.runtime_policy.control_token
    base = f"http://{cfg.server.host}:{cfg.server.port}"
    print(f"GhostGlass dashboard: {base}/dashboard", file=sys.stderr)
    print(f"GhostGlass settings:  {base}/settings#{token}", file=sys.stderr)
    print(f"Control token:        {token}", file=sys.stderr)
    uvicorn.run(app, host=cfg.server.host, port=cfg.server.port)
    return 0


def _cmd_test(args: argparse.Namespace) -> int:
    cfg = load_cli_config(args.config)
    image_path = Path(args.image).expanduser()
    if not image_path.exists():
        print(f"Image not found: {image_path}", file=sys.stderr)
        return 1

    raw_bytes = image_path.read_bytes()
    detector = SecretDetector(cfg.rules)
    client = VisionOCRClient(
        worker_path=cfg.ocr.worker_path,
        default_recognition_level=cfg.ocr.recognition_level,
        default_timeout_seconds=cfg.ocr.timeout_seconds,
    )
    try:
        redactor = ImageRedactor(
            client,
            detector,
            box_padding_px=cfg.redaction.box_padding_px,
            cache_max_entries=0,
            on_error=cfg.redaction.on_error,
            recognition_level=cfg.ocr.recognition_level,
            timeout_seconds=cfg.ocr.timeout_seconds,
        )
        result = redactor.redact_bytes(raw_bytes)
    finally:
        client.close()

    if args.out:
        out_path = Path(args.out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(result.image_bytes)

    counts: dict[str, int] = {}
    for box in result.boxes:
        counts[box.category] = counts.get(box.category, 0) + 1

    summary = {
        "image": str(image_path),
        "dimensions": f"{result.width}x{result.height}",
        "media_type": result.media_type,
        "redaction_count": len(result.boxes),
        "categories": dict(sorted(counts.items())),
        "latency_ms": round(result.latency_ms, 2),
        "bboxes": [{"category": b.category, "bbox": list(b.bbox)} for b in result.boxes],
        "output": str(args.out) if args.out else None,
    }
    print(json.dumps(summary, indent=2))

    if args.record_audit and cfg.audit.enabled and result.boxes:
        audit = AuditLogger(
            cfg.audit.path,
            backend=cfg.audit.backend,
            store_bboxes=cfg.audit.store_bboxes,
            enabled=True,
        )
        audit.record_events(
            [
                AuditEvent(
                    endpoint="cli/test",
                    model="local",
                    media_type="image",
                    category=b.category,
                    count=1,
                    latency_ms=result.latency_ms,
                    cache_hit=False,
                    bbox=b.bbox,
                )
                for b in result.boxes
            ]
        )
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    cfg = load_cli_config(args.config)
    audit = AuditLogger(
        cfg.audit.path,
        backend=cfg.audit.backend,
        store_bboxes=cfg.audit.store_bboxes,
        enabled=cfg.audit.enabled,
    )
    print(json.dumps(audit.summarize(), indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghostglass",
        description="Local zero-cloud vision-redaction proxy for computer-use agents.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Start the local redaction proxy server.")
    serve.add_argument("--config", default=None, help="Path to config.yaml")
    serve.set_defaults(func=_cmd_serve)

    test_cmd = sub.add_parser("test", help="Run local OCR + redaction on a single image.")
    test_cmd.add_argument("image", help="Path to input image")
    test_cmd.add_argument("--out", default=None, help="Optional path to write redacted image")
    test_cmd.add_argument("--config", default=None, help="Path to config.yaml")
    test_cmd.add_argument(
        "--record-audit",
        action="store_true",
        help="Also append metadata-only redaction events to the configured audit log",
    )
    test_cmd.set_defaults(func=_cmd_test)

    stats = sub.add_parser("stats", help="Print summary statistics from the local audit log.")
    stats.add_argument("--config", default=None, help="Path to config.yaml")
    stats.set_defaults(func=_cmd_stats)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
