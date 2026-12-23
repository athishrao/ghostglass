"""Tests for CP4 image redactor: coordinate preservation, opaque painting, cache, fail-closed."""

from __future__ import annotations

import io

import pytest
from PIL import Image, ImageDraw

from ghostglass.image_redactor import ImageRedactor, RedactionError
from ghostglass.ocr.base import NormalizedBBox, OCRError, OCRLine, OCRRangeBox, OCRResult


class _FakeOCRBackend:
    def __init__(self, lines: list[OCRLine], *, fail: bool = False) -> None:
        self.lines = lines
        self.fail = fail
        self.calls = 0

    def recognize(
        self,
        image_bytes: bytes,
        *,
        recognition_level: str = "accurate",
        timeout_seconds: float | None = None,
    ) -> OCRResult:
        self.calls += 1
        if self.fail:
            raise OCRError("simulated OCR timeout")
        with Image.open(io.BytesIO(image_bytes)) as img:
            w, h = img.size
        return OCRResult(width=w, height=h, lines=self.lines, latency_ms=12.5)

    def close(self) -> None:
        pass


def _make_sample_png(width: int = 800, height: int = 400) -> bytes:
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Bright green safe button in bottom-left area (y in top-left pixels: 280..340)
    draw.rectangle((40, 280, 200, 340), fill=(16, 185, 129))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_preserves_dimensions_paints_secret_keeps_button_untouched() -> None:
    aws_key = "AKIA" + "IOSFODNN7EXAMPLE"
    line_text = f"KEY={aws_key}"
    # Vision bottom-left coords: near top of image (y=0.75..0.85 -> top-left y=60..100)
    fake_ocr = _FakeOCRBackend(
        lines=[
            OCRLine(
                text=line_text,
                confidence=0.99,
                bbox=NormalizedBBox(x=0.05, y=0.75, width=0.5, height=0.1),
                token_boxes=[
                    OCRRangeBox(
                        start=0,
                        end=3,
                        bbox=NormalizedBBox(x=0.05, y=0.75, width=0.08, height=0.1),
                    ),
                    OCRRangeBox(
                        start=4,
                        end=len(line_text),
                        bbox=NormalizedBBox(x=0.15, y=0.75, width=0.40, height=0.1),
                    ),
                ],
            )
        ]
    )
    redactor = ImageRedactor(fake_ocr, box_padding_px=2)
    raw = _make_sample_png(800, 400)
    result = redactor.redact_bytes(raw)

    assert (result.width, result.height) == (800, 400)
    assert result.cache_hit is False
    assert len(result.boxes) == 1
    assert result.boxes[0].category == "AWS_KEY"

    with Image.open(io.BytesIO(result.image_bytes)) as out_img:
        assert out_img.size == (800, 400)
        # Inside secret box (around x=200, y=80) must be solidly dark
        r, g, b = out_img.getpixel((200, 80))
        assert (r, g, b) == (18, 18, 22)
        # Safe green button at (100, 310) must be untouched
        assert out_img.getpixel((100, 310)) == (16, 185, 129)


def test_preserves_jpeg_format() -> None:
    img = Image.new("RGB", (640, 360), (240, 240, 240))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    raw_jpg = buf.getvalue()

    fake_ocr = _FakeOCRBackend(
        lines=[
            OCRLine(
                text="ops@example.com",
                confidence=0.99,
                bbox=NormalizedBBox(x=0.1, y=0.8, width=0.3, height=0.08),
            )
        ]
    )
    redactor = ImageRedactor(fake_ocr)
    result = redactor.redact_bytes(raw_jpg)

    assert result.media_type == "image/jpeg"
    with Image.open(io.BytesIO(result.image_bytes)) as out_img:
        assert out_img.format == "JPEG"
        assert out_img.size == (640, 360)


def test_sha256_cache_skips_ocr_on_repeat_frame() -> None:
    fake_ocr = _FakeOCRBackend(lines=[])
    redactor = ImageRedactor(fake_ocr, cache_max_entries=8)
    raw = _make_sample_png()

    first = redactor.redact_bytes(raw)
    second = redactor.redact_bytes(raw)

    assert first.cache_hit is False
    assert second.cache_hit is True
    assert fake_ocr.calls == 1


def test_fail_closed_vs_passthrough_on_ocr_error() -> None:
    failing_ocr = _FakeOCRBackend(lines=[], fail=True)
    raw = _make_sample_png()

    blocking = ImageRedactor(failing_ocr, on_error="block")
    with pytest.raises(RedactionError):
        blocking.redact_bytes(raw)

    permissive = ImageRedactor(failing_ocr, on_error="passthrough")
    res = permissive.redact_bytes(raw)
    assert res.image_bytes == raw
    assert res.boxes == []


def _line(text: str, row: int, x: float = 0.05, width: float = 0.5) -> OCRLine:
    """A line at `row` (0 = top) on an 800x400 image."""
    return OCRLine(
        text=text,
        confidence=0.99,
        bbox=NormalizedBBox(x=x, y=0.85 - row * 0.1, width=width, height=0.08),
    )


def _boxed_rows(lines: list[OCRLine]) -> set[int]:
    """Rows of `lines` whose centre pixel was painted over."""
    result = ImageRedactor(_FakeOCRBackend(lines)).redact_bytes(_make_sample_png(800, 400))
    rows = set()
    for row, line in enumerate(lines):
        x0, y0, x1, y1 = line.bbox.to_pixel_bbox(800, 400)
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        if any(b.bbox[0] <= cx <= b.bbox[2] and b.bbox[1] <= cy <= b.bbox[3] for b in result.boxes):
            rows.add(row)
    return rows


def test_private_key_block_is_painted_across_lines() -> None:
    lines = [
        _line("---BEGIN RSA PRIVATE KEY———-", 0),
        _line("MIIEowIBAAKCAQEA0Z3VS5JJcds3xfn", 1),
        _line("kWq8Rk2pLmN9vTzYbQ4cHdEeFfGgHh", 2),
        _line("-END RSA PRIVATE KEY-", 3),
        _line("Submit Order", 4),
    ]
    assert _boxed_rows(lines) == {0, 1, 2, 3}


def test_private_key_body_does_not_cascade_into_wider_column() -> None:
    lines = [
        _line("-----BEGIN RSA PRIVATE KEY-----", 0, x=0.05, width=0.3),
        _line("MIIEowIBAAKCAQEA0Z3VS5JJcds3xfn", 1, x=0.05, width=0.5),
        _line("-----END RSA PRIVATE KEY-----", 2, x=0.05, width=0.3),
        _line("Unrelated sidebar text", 3, x=0.45, width=0.3),
    ]
    assert _boxed_rows(lines) == {0, 1, 2}


def _encoded(mode: str, fmt: str, **save: object) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, (800, 400)).save(buf, fmt, **save)
    return buf.getvalue()


def _full_palette_png() -> bytes:
    img = Image.new("P", (800, 400))
    img.putpalette([v for i in range(256) for v in (i, i, i)])
    img.putdata([i % 256 for i in range(800 * 400)])
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


@pytest.mark.parametrize(
    "raw",
    [
        _full_palette_png(),
        _encoded("LA", "PNG"),
        _encoded("I;16", "PNG"),
        _encoded("1", "PNG"),
        _encoded("CMYK", "JPEG"),
        _encoded("P", "GIF"),
    ],
    ids=["palette", "la", "i16", "bilevel", "cmyk", "gif"],
)
def test_every_image_mode_can_be_redacted_and_is_labelled_correctly(raw: bytes) -> None:
    ocr = _FakeOCRBackend([_line("ops@example.com", 0)])
    hint = Image.MIME[Image.open(io.BytesIO(raw)).format]
    result = ImageRedactor(ocr).redact_bytes(raw, media_type_hint=hint)
    with Image.open(io.BytesIO(result.image_bytes)) as out:
        assert Image.MIME[out.format] == result.media_type
    assert result.boxes


def test_animated_image_is_blocked() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (80, 40), "white").save(
        buf, "GIF", save_all=True, append_images=[Image.new("RGB", (80, 40), "red")]
    )
    with pytest.raises(RedactionError):
        ImageRedactor(_FakeOCRBackend([])).redact_bytes(buf.getvalue())


def test_rotated_png_is_ocred_in_the_same_orientation_it_is_painted() -> None:
    seen: list[tuple[int, int]] = []

    class _SizeSpy(_FakeOCRBackend):
        def recognize(self, image_bytes: bytes, **kwargs: object) -> OCRResult:
            with Image.open(io.BytesIO(image_bytes)) as img:
                seen.append(img.size)
            return OCRResult(width=1, height=1, lines=[], latency_ms=1.0)

    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees to display
    ImageRedactor(_SizeSpy([])).redact_bytes(_encoded("RGB", "PNG", exif=exif.tobytes()))
    assert seen == [(400, 800)]


@pytest.mark.parametrize(
    ("label", "value"),
    [("Password", "correct-horse-battery-9"), ("api key", "Zx81kQpLm22VbNc77aaQ")],
)
def test_value_below_a_sensitive_label_is_painted(label: str, value: str) -> None:
    lines = [_line(label, 0, width=0.2), _line(value, 1)]
    assert _boxed_rows(lines) == {1}


def test_value_beside_a_sensitive_label_is_painted() -> None:
    lines = [_line("Password:", 0, width=0.2), _line("hunter2hunter2", 0, x=0.4, width=0.3)]
    assert len(ImageRedactor(_FakeOCRBackend(lines)).redact_bytes(_make_sample_png()).boxes) == 1


def test_ui_text_after_a_sensitive_label_is_left_alone() -> None:
    lines = [_line("Password", 0), _line("Forgot password?", 1), _line("Sign In", 2)]
    assert _boxed_rows(lines) == set()


def test_secret_wrapped_onto_a_second_line_is_painted() -> None:
    lines = [_line("export KEY sk-proj-Ab12Cd34Ef", 0), _line("56Gh78Ij90Kl12Mn34", 1)]
    assert _boxed_rows(lines) == {0, 1}


def test_button_under_a_complete_secret_is_left_alone() -> None:
    lines = [_line("AKIA" + "IOSFODNN7EXAMPLE", 0), _line("Submit", 1)]
    assert _boxed_rows(lines) == {0}
