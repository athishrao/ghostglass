"""Coordinate-preserving opaque-box image redactor with SHA-256 LRU cache."""

from __future__ import annotations

import base64
import hashlib
import io
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal

from PIL import Image, ImageDraw, ImageFont, ImageOps

from ghostglass.detector import Finding, SecretDetector
from ghostglass.layout import find_in_lines
from ghostglass.ocr.base import NormalizedBBox, OCRBackend, OCRError, OCRLine
from ghostglass.runtime_policy import RuntimePolicy


class RedactionError(RuntimeError):
    """Raised when image redaction fails under fail-closed policy."""


@dataclass(frozen=True, slots=True)
class RedactedBox:
    """Metadata for a single painted redaction box. Never holds raw secret text."""

    category: str
    rule_id: str
    bbox: tuple[int, int, int, int]  # (x0, y0, x1, y1) top-left pixel coordinates


@dataclass(frozen=True, slots=True)
class ImageRedactionResult:
    """Result of redacting an image."""

    image_bytes: bytes
    media_type: str
    width: int
    height: int
    boxes: list[RedactedBox]
    latency_ms: float
    cache_hit: bool


def _merge_boxes(boxes: list[RedactedBox], gap_px: int = 2) -> list[RedactedBox]:
    """Merge overlapping or nearly touching boxes on the same horizontal band."""
    if not boxes:
        return []
    ordered = sorted(boxes, key=lambda b: (b.bbox[1], b.bbox[0]))
    merged: list[RedactedBox] = [ordered[0]]
    for item in ordered[1:]:
        prev = merged[-1]
        px0, py0, px1, py1 = prev.bbox
        x0, y0, x1, y1 = item.bbox
        horiz_overlap = x0 <= px1 + gap_px and px0 <= x1 + gap_px
        vert_overlap = y0 <= py1 + gap_px and py0 <= y1 + gap_px
        if horiz_overlap and vert_overlap and prev.category == item.category:
            merged[-1] = RedactedBox(
                category=prev.category,
                rule_id=prev.rule_id,
                bbox=(min(px0, x0), min(py0, y0), max(px1, x1), max(py1, y1)),
            )
        else:
            merged.append(item)
    return merged


def _resolve_finding_bbox(
    line: OCRLine,
    finding: Finding,
    img_width: int,
    img_height: int,
) -> tuple[int, int, int, int]:
    """Resolve a Finding's character span [start, end) to pixel coordinates.

    Prefers union of overlapping sub-string Vision token_boxes, falling back
    to proportional character-width estimation inside the line bbox.
    """
    overlapping: list[NormalizedBBox] = [
        tb.bbox
        for tb in line.token_boxes
        if tb.end > finding.start and tb.start < finding.end
    ]
    if overlapping:
        px_boxes = [b.to_pixel_bbox(img_width, img_height) for b in overlapping]
        return (
            min(b[0] for b in px_boxes),
            min(b[1] for b in px_boxes),
            max(b[2] for b in px_boxes),
            max(b[3] for b in px_boxes),
        )

    # Fallback: proportional span within line bbox
    lx0, ly0, lx1, ly1 = line.bbox.to_pixel_bbox(img_width, img_height)
    line_len = max(1, len(line.text))
    line_w = max(1, lx1 - lx0)
    x0 = lx0 + round((finding.start / line_len) * line_w)
    x1 = lx0 + round((finding.end / line_len) * line_w)
    return (max(0, x0), max(0, ly0), min(img_width, max(x0 + 1, x1)), min(img_height, ly1))


def _pad_bbox(
    bbox: tuple[int, int, int, int],
    padding: int,
    img_width: int,
    img_height: int,
) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = bbox
    return (
        max(0, x0 - padding),
        max(0, y0 - padding),
        min(img_width, x1 + padding),
        min(img_height, y1 + padding),
    )


def _format_to_media_type(fmt: str | None) -> tuple[str, str]:
    normalized = (fmt or "PNG").upper()
    if normalized in {"JPEG", "JPG"}:
        return ("JPEG", "image/jpeg")
    if normalized == "WEBP":
        return ("WEBP", "image/webp")
    return ("PNG", "image/png")


def _encode_image(img: Image.Image, target_format: str) -> bytes:
    buf = io.BytesIO()
    if target_format == "JPEG":
        rgb = img.convert("RGB") if img.mode not in {"RGB", "L"} else img
        rgb.save(buf, format="JPEG", quality=88, optimize=True)
    elif target_format == "WEBP":
        img.save(buf, format="WEBP", quality=88)
    else:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _load_label_font(height_px: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    font_size = max(9, min(14, int(height_px * 0.55)))
    for candidate in (
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ):
        try:
            return ImageFont.truetype(candidate, size=font_size)
        except OSError:
            continue
    return ImageFont.load_default()


def _paintable(img: Image.Image) -> Image.Image:
    """Convert to a mode that can be drawn on, OCR'd as PNG, and saved in any output format."""
    if img.mode in {"RGB", "RGBA", "L"}:
        return img
    if img.mode.startswith("I"):  # 16-bit grayscale
        return img.point(lambda value: value * (1 / 256)).convert("L")
    if img.mode in {"LA", "PA"} or "transparency" in img.info:
        return img.convert("RGBA")
    return img.convert("L" if img.mode == "1" else "RGB")


def _paint_boxes(img: Image.Image, boxes: list[RedactedBox]) -> Image.Image:
    out = img.copy()
    draw = ImageDraw.Draw(out)
    fill_color = (18, 18, 22)
    border_color = (220, 60, 60)
    text_color = (245, 245, 248)
    if out.mode == "L":
        fill_color = 20  # type: ignore[assignment]
        border_color = 180  # type: ignore[assignment]
        text_color = 245  # type: ignore[assignment]
    elif out.mode == "RGBA":
        fill_color = (18, 18, 22, 255)  # type: ignore[assignment]
        border_color = (220, 60, 60, 255)  # type: ignore[assignment]
        text_color = (245, 245, 248, 255)  # type: ignore[assignment]

    for box in boxes:
        x0, y0, x1, y1 = box.bbox
        draw.rectangle((x0, y0, x1, y1), fill=fill_color, outline=border_color, width=1)
        box_h = y1 - y0
        box_w = x1 - x0
        if box_h >= 12 and box_w >= 40:
            label = f"[{box.category}]"
            font = _load_label_font(box_h)
            draw.text((x0 + 4, y0 + max(1, (box_h - 12) // 2)), label, fill=text_color, font=font)
    return out


class ImageRedactor:
    """Redacts secrets/PII from image bytes while strictly preserving W×H and format."""

    def __init__(
        self,
        ocr_backend: OCRBackend,
        detector: SecretDetector | None = None,
        *,
        box_padding_px: int = 4,
        cache_max_entries: int = 128,
        on_error: Literal["block", "passthrough"] = "block",
        recognition_level: str = "accurate",
        timeout_seconds: float = 5.0,
        runtime_policy: RuntimePolicy | None = None,
    ) -> None:
        self.ocr_backend = ocr_backend
        self.detector = detector or SecretDetector()
        self.box_padding_px = box_padding_px
        self.cache_max_entries = cache_max_entries
        self.on_error = on_error
        self.recognition_level = recognition_level
        self.timeout_seconds = timeout_seconds
        self.runtime_policy = runtime_policy
        self._cache: OrderedDict[str, ImageRedactionResult] = OrderedDict()
        self._cache_lock = threading.Lock()

    def _cache_get(self, key: str) -> ImageRedactionResult | None:
        if self.cache_max_entries <= 0:
            return None
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry is not None:
                self._cache.move_to_end(key)
            return entry

    def _cache_put(self, key: str, result: ImageRedactionResult) -> None:
        if self.cache_max_entries <= 0:
            return
        with self._cache_lock:
            self._cache[key] = result
            self._cache.move_to_end(key)
            while len(self._cache) > self.cache_max_entries:
                self._cache.popitem(last=False)

    def redact_bytes(
        self,
        raw_bytes: bytes,
        *,
        media_type_hint: str | None = None,
    ) -> ImageRedactionResult:
        """Redact secrets in raw image bytes and return an ImageRedactionResult."""
        start_ns = time.perf_counter_ns()
        digest = hashlib.sha256(raw_bytes).hexdigest()
        if self.runtime_policy is not None and self.runtime_policy.consume_allow_once(digest):
            elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
            return ImageRedactionResult(
                image_bytes=raw_bytes,
                media_type=media_type_hint or "application/octet-stream",
                width=0,
                height=0,
                boxes=[],
                latency_ms=elapsed_ms,
                cache_hit=False,
            )
        cached = self._cache_get(digest)
        if cached is not None:
            elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
            return ImageRedactionResult(
                image_bytes=cached.image_bytes,
                media_type=cached.media_type,
                width=cached.width,
                height=cached.height,
                boxes=cached.boxes,
                latency_ms=elapsed_ms,
                cache_hit=True,
            )

        try:
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                source_format = opened.format
                if getattr(opened, "n_frames", 1) > 1:
                    raise ValueError("animated images cannot be inspected")
                rotated = opened.getexif().get(0x0112, 1) != 1
                normalized_img = _paintable(ImageOps.exif_transpose(opened))
                normalized_img.load()
        except Exception as exc:
            if self.on_error == "passthrough":
                elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                return ImageRedactionResult(
                    image_bytes=raw_bytes,
                    media_type=media_type_hint or "application/octet-stream",
                    width=0,
                    height=0,
                    boxes=[],
                    latency_ms=elapsed_ms,
                    cache_hit=False,
                )
            if self.runtime_policy is not None:
                self.runtime_policy.record_pending(
                    sha256=digest,
                    kind="image",
                    reason="blocked_decode",
                )
            raise RedactionError(f"Failed to decode image ({type(exc).__name__})") from exc

        target_format, default_media_type = _format_to_media_type(source_format)
        media_type = media_type_hint or default_media_type
        width, height = normalized_img.size

        # Feed EXIF-normalized PNG bytes to OCR so pixel coords align with Pillow.
        reuse_raw = source_format == "PNG" and not rotated
        ocr_input = raw_bytes if reuse_raw else _encode_image(normalized_img, "PNG")
        try:
            ocr_result = self.ocr_backend.recognize(
                ocr_input,
                recognition_level=self.recognition_level,
                timeout_seconds=self.timeout_seconds,
            )
        except OCRError as exc:
            if self.on_error == "passthrough":
                elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                return ImageRedactionResult(
                    image_bytes=raw_bytes,
                    media_type=media_type,
                    width=width,
                    height=height,
                    boxes=[],
                    latency_ms=elapsed_ms,
                    cache_hit=False,
                )
            if self.runtime_policy is not None:
                self.runtime_policy.record_pending(
                    sha256=digest,
                    kind="image",
                    reason="blocked_ocr",
                )
            raise RedactionError(f"OCR backend error: {exc}") from exc

        raw_boxes: list[RedactedBox] = []
        for line, findings in find_in_lines(ocr_result.lines, self.detector):
            for finding in findings:
                px_bbox = _resolve_finding_bbox(line, finding, width, height)
                padded = _pad_bbox(px_bbox, self.box_padding_px, width, height)
                raw_boxes.append(
                    RedactedBox(
                        category=finding.category,
                        rule_id=finding.rule_id,
                        bbox=padded,
                    )
                )

        merged_boxes = _merge_boxes(raw_boxes)
        if merged_boxes:
            if self.runtime_policy is not None:
                self.runtime_policy.record_pending(
                    sha256=digest,
                    kind="image",
                    reason="redacted",
                    categories=[b.category for b in merged_boxes],
                )
            redacted_img = _paint_boxes(normalized_img, merged_boxes)
            output_bytes = _encode_image(redacted_img, target_format)
            # The output format can differ from the input's (GIF becomes PNG).
            media_type = default_media_type
        else:
            output_bytes = raw_bytes

        elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
        result = ImageRedactionResult(
            image_bytes=output_bytes,
            media_type=media_type,
            width=width,
            height=height,
            boxes=merged_boxes,
            latency_ms=elapsed_ms,
            cache_hit=False,
        )
        self._cache_put(digest, result)
        return result

    def redact_base64(
        self,
        b64_data: str,
        *,
        media_type_hint: str | None = None,
    ) -> tuple[str, ImageRedactionResult]:
        """Redact a raw base64 image string and return (redacted_b64, result)."""
        try:
            raw_bytes = base64.b64decode(b64_data, validate=True)
        except Exception as exc:
            if self.on_error == "passthrough":
                return (
                    b64_data,
                    ImageRedactionResult(
                        image_bytes=b"",
                        media_type=media_type_hint or "application/octet-stream",
                        width=0,
                        height=0,
                        boxes=[],
                        latency_ms=0.0,
                        cache_hit=False,
                    ),
                )
            raise RedactionError("Invalid base64 image payload") from exc

        result = self.redact_bytes(raw_bytes, media_type_hint=media_type_hint)
        if not result.boxes and result.image_bytes == raw_bytes:
            return b64_data, result
        return base64.b64encode(result.image_bytes).decode("ascii"), result
