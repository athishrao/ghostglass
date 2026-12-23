"""OCR backend protocol and normalized data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True, slots=True)
class NormalizedBBox:
    """Normalized bounding box in Vision bottom-left origin coordinates (0..1)."""

    x: float
    y: float
    width: float
    height: float

    def to_pixel_bbox(self, img_width: int, img_height: int) -> tuple[int, int, int, int]:
        """Convert bottom-left normalized coords to top-left pixel coords (x0, y0, x1, y1)."""
        x0 = max(0, min(img_width, round(self.x * img_width)))
        x1 = max(0, min(img_width, round((self.x + self.width) * img_width)))
        # Flip Y axis: Vision origin is bottom-left, Pillow origin is top-left.
        y0 = max(0, min(img_height, round((1.0 - (self.y + self.height)) * img_height)))
        y1 = max(0, min(img_height, round((1.0 - self.y) * img_height)))
        return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


@dataclass(frozen=True, slots=True)
class OCRRangeBox:
    """Sub-string bounding box corresponding to [start, end) character offsets in OCRLine.text."""

    start: int
    end: int
    bbox: NormalizedBBox


@dataclass(frozen=True, slots=True)
class OCRLine:
    """Single recognized text line with optional sub-string range bounding boxes."""

    text: str
    confidence: float
    bbox: NormalizedBBox
    token_boxes: list[OCRRangeBox] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class OCRResult:
    """Result from running OCR on a single image."""

    width: int
    height: int
    lines: list[OCRLine]
    latency_ms: float


class OCRError(RuntimeError):
    """Raised when an OCR backend fails or times out."""


class OCRBackend(Protocol):
    """Pluggable OCR backend protocol."""

    def recognize(
        self,
        image_bytes: bytes,
        *,
        recognition_level: str = "accurate",
        timeout_seconds: float | None = None,
    ) -> OCRResult:
        """Run OCR on raw image bytes and return normalized lines with bounding boxes."""
        ...

    def close(self) -> None:
        """Release any worker processes or resources."""
        ...
