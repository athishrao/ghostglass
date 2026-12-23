"""Detection across OCR lines, for secrets no single line reveals."""

from __future__ import annotations

from ghostglass.detector import Finding, SecretDetector
from ghostglass.ocr.base import OCRLine


def _overlaps_horizontally(a: OCRLine, b: OCRLine) -> bool:
    return a.bbox.x < b.bbox.x + b.bbox.width and b.bbox.x < a.bbox.x + a.bbox.width


def _top_down(lines: list[OCRLine]) -> list[int]:
    # Vision's origin is bottom-left, so a larger y is higher on screen.
    return sorted(range(len(lines)), key=lambda i: (-lines[i].bbox.y, lines[i].bbox.x))


def _whole_line(line: OCRLine, category: str, rule_id: str) -> Finding:
    return Finding(start=0, end=len(line.text), category=category, rule_id=rule_id)


def _private_key_lines(lines: list[OCRLine], found: list[list[Finding]]) -> None:
    order = _top_down(lines)
    for pos, i in enumerate(order):
        header = next((f for f in found[i] if f.category == "PRIVATE_KEY"), None)
        if header is None or "END " in lines[i].text[header.start :]:
            continue
        for j in order[pos + 1 :]:
            if not _overlaps_horizontally(lines[i], lines[j]):
                continue
            found[j] = [_whole_line(lines[j], "PRIVATE_KEY", "pem_private_key")]
            if "END " in lines[j].text:
                break


def find_in_lines(
    lines: list[OCRLine], detector: SecretDetector
) -> list[tuple[OCRLine, list[Finding]]]:
    """Return each OCR line with its findings, including ones that need neighbouring lines."""
    found = [detector.detect(line.text) for line in lines]
    _private_key_lines(lines, found)
    return list(zip(lines, found, strict=True))
