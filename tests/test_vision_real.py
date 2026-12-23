"""Real macOS Vision OCR end to end; skipped where the worker has not been built."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from ghostglass.image_redactor import ImageRedactor
from ghostglass.ocr.vision_client import VisionOCRClient

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "bin" / "vision_worker"
FONT = Path("/System/Library/Fonts/Menlo.ttc")

pytestmark = pytest.mark.skipif(
    not (WORKER.exists() and FONT.exists()), reason="needs the compiled macOS Vision worker"
)


@pytest.fixture(scope="module")
def redactor() -> Iterator[ImageRedactor]:
    client = VisionOCRClient(WORKER)
    yield ImageRedactor(client, timeout_seconds=30.0)
    client.close()


def _screenshot(lines: list[str]) -> bytes:
    img = Image.new("RGB", (900, 40 + 36 * len(lines)), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(str(FONT), 18)
    for row, text in enumerate(lines):
        draw.text((20, 20 + 36 * row), text, fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _painted_rows(redactor: ImageRedactor, lines: list[str]) -> set[int]:
    boxes = redactor.redact_bytes(_screenshot(lines)).boxes
    return {round((b.bbox[1] + b.bbox[3]) / 2 - 30) // 36 for b in boxes}


@pytest.mark.parametrize(
    ("lines", "secret_rows"),
    [
        (
            [
                "-----BEGIN RSA PRIVATE KEY-----",
                "MIIEowIBAAKCAQEA0Z3VS5JJcds3xfn",
                "kWq8Rk2pLmN9vTzYbQ4cHdEeFfGgHh",
                "-----END RSA PRIVATE KEY-----",
                "Submit Order",
            ],
            {0, 1, 2, 3},
        ),
        (["Password", "correct-horse-battery-9", "Sign In"], {1}),
        (["4111 1111 1111 1111 12/26", "Save Changes"], {0}),
    ],
    ids=["private-key", "label-above-value", "card-with-expiry"],
)
def test_secret_rows_are_painted(
    redactor: ImageRedactor, lines: list[str], secret_rows: set[int]
) -> None:
    assert _painted_rows(redactor, lines) == secret_rows


def test_every_fixture_secret_category_is_found(redactor: ImageRedactor) -> None:
    for entry in json.loads((ROOT / "fixtures" / "manifest.json").read_text()):
        result = redactor.redact_bytes((ROOT / "fixtures" / entry["file"]).read_bytes())
        print(entry["file"], len(result.boxes), len(entry["expected_secrets"]))
        assert len(result.boxes) >= len(entry["expected_secrets"]), entry["file"]


def test_redacted_fixtures_leak_no_secret_fragments(redactor: ImageRedactor) -> None:
    for entry in json.loads((ROOT / "fixtures" / "manifest.json").read_text()):
        raw = (ROOT / "fixtures" / entry["file"]).read_bytes()
        result = redactor.redact_bytes(raw)
        reread = redactor.ocr_backend.recognize(
            result.image_bytes, recognition_level="accurate", timeout_seconds=30.0
        )
        visible = " ".join(line.text for line in reread.lines).lower()
        for secret in entry["expected_secrets"]:
            compact = "".join(secret["value"].split()).lower()
            chunks = {compact[i : i + 8] for i in range(max(1, len(compact) - 7))}
            compact_visible = "".join(visible.split())
            leaked = [c for c in chunks if len(c) >= 8 and c in compact_visible]
            assert not leaked, f"{entry['file']} leaked {secret['category']}: {leaked}"
            if len(compact) < 8:
                assert compact not in compact_visible, (
                    f"{entry['file']} leaked {secret['category']}"
                )
