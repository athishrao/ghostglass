"""OCR backend package."""

from ghostglass.ocr.base import (
    NormalizedBBox,
    OCRBackend,
    OCRError,
    OCRLine,
    OCRRangeBox,
    OCRResult,
)
from ghostglass.ocr.vision_client import VisionOCRClient

__all__ = [
    "NormalizedBBox",
    "OCRBackend",
    "OCRError",
    "OCRLine",
    "OCRRangeBox",
    "OCRResult",
    "VisionOCRClient",
]
