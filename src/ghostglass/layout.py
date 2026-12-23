"""Detection across OCR lines, for secrets no single line reveals."""

from __future__ import annotations

import re

from ghostglass.detector import (
    Finding,
    SecretDetector,
    _merge_findings,
    is_secret_value,
    is_sensitive_key,
)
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
    consumed: set[int] = set()
    for pos, i in enumerate(order):
        if i in consumed:
            continue
        header = next((f for f in found[i] if f.category == "PRIVATE_KEY"), None)
        if header is None or "END " in lines[i].text[header.start :]:
            continue
        for j in order[pos + 1 :]:
            if j in consumed or not _overlaps_horizontally(lines[i], lines[j]):
                continue
            found[j] = [_whole_line(lines[j], "PRIVATE_KEY", "pem_private_key")]
            consumed.add(j)
            if "END " in lines[j].text:
                break


_LABEL_RE = re.compile(r"[A-Za-z][A-Za-z0-9_ .-]{0,30}?\s*[:=]?")
# Too short, too common or too ambiguous to continue onto a second line.
_UNWRAPPABLE = frozenset({"EMAIL", "PHONE", "SSN", "DENY_KEYWORD"})


def _line_below(lines: list[OCRLine], i: int) -> int | None:
    """The nearest line directly under lines[i], if it is close enough to belong to it."""
    top = lines[i]
    below = [
        j
        for j, other in enumerate(lines)
        if 0 < top.bbox.y - other.bbox.y <= 2.5 * top.bbox.height
        and _overlaps_horizontally(top, other)
    ]
    return max(below, key=lambda j: lines[j].bbox.y, default=None)


def _line_beside(lines: list[OCRLine], i: int) -> int | None:
    left = lines[i]
    beside = [
        j
        for j, other in enumerate(lines)
        if abs(other.bbox.y - left.bbox.y) < left.bbox.height / 2
        and other.bbox.x >= left.bbox.x + left.bbox.width
    ]
    return min(beside, key=lambda j: lines[j].bbox.x, default=None)


def _looks_like_value(label: str, text: str) -> bool:
    # One unbroken token with a digit or symbol: rules out "Sign In" and "Forgot password?".
    return (
        not any(c.isspace() for c in text)
        and any(not c.isalpha() for c in text.rstrip("?.!:"))
        and is_secret_value(label, text)
    )


def _labelled_values(lines: list[OCRLine], found: list[list[Finding]]) -> None:
    for i, line in enumerate(lines):
        label = line.text.strip()
        if not _LABEL_RE.fullmatch(label):
            continue
        label = label.rstrip(":= ").replace(" ", "_")
        if not is_sensitive_key(label):
            continue
        for j in (_line_beside(lines, i), _line_below(lines, i)):
            if j is not None and _looks_like_value(label, lines[j].text.strip()):
                found[j].append(_whole_line(lines[j], "GENERIC_SECRET", "labelled_value"))
                break


def _wrapped_secrets(
    lines: list[OCRLine], found: list[list[Finding]], detector: SecretDetector
) -> None:
    for i, line in enumerate(lines):
        j = _line_below(lines, i)
        if j is None:
            continue
        head, tail = line.text.rstrip(), lines[j].text
        for f in detector.detect(head + tail):
            if not f.start < len(head) < f.end or f.category in _UNWRAPPABLE:
                continue
            rest = tail[: f.end - len(head)]
            if any(c.isspace() for c in rest) or not any(c.isdigit() for c in rest):
                continue
            found[i].append(Finding(f.start, len(head), f.category, f.rule_id))
            found[j].append(Finding(0, len(rest), f.category, f.rule_id))


_TOKEN_RE = re.compile(r"\S+")
_MAX_SPLIT_TOKENS = 4
_SKIP_SPLIT_CATEGORIES = _UNWRAPPABLE | {"CREDIT_CARD", "PRIVATE_KEY"}
_SKIP_SPLIT_RULES = frozenset({"kv_sensitive_heuristic", "pem_private_key"})


def _join_tokens_with_map(tokens: list[re.Match[str]]) -> tuple[str, list[int]]:
    parts: list[str] = []
    pos_map: list[int] = []
    for tok in tokens:
        parts.append(tok.group())
        pos_map.extend(range(tok.start(), tok.end()))
    return "".join(parts), pos_map


def _split_tokens(
    lines: list[OCRLine], found: list[list[Finding]], detector: SecretDetector
) -> None:
    """Rejoin tokens on one OCR line when Vision inserts a spurious space."""
    for i, line in enumerate(lines):
        tokens = list(_TOKEN_RE.finditer(line.text))
        if len(tokens) < 2:
            continue
        existing = found[i]
        covered: list[tuple[int, int]] = [
            (f.start, f.end)
            for f in existing
            if f.rule_id not in _SKIP_SPLIT_RULES and f.category not in _SKIP_SPLIT_CATEGORIES
        ]
        added = False
        for start_tok in range(len(tokens) - 1):
            tok_start = tokens[start_tok].start()
            tok_end = tokens[start_tok].end()
            if any(s <= tok_start and tok_end <= e for s, e in covered):
                continue
            max_end = min(len(tokens), start_tok + _MAX_SPLIT_TOKENS)
            for end_tok in range(start_tok + 2, max_end + 1):
                joined, pos_map = _join_tokens_with_map(tokens[start_tok:end_tok])
                matched_here = False
                for f in detector.detect(joined):
                    if f.category in _SKIP_SPLIT_CATEGORIES or f.rule_id in _SKIP_SPLIT_RULES:
                        continue
                    orig_start = pos_map[f.start]
                    orig_end = pos_map[f.end - 1] + 1
                    if not any(c.isspace() for c in line.text[orig_start:orig_end]):
                        continue
                    if any(s <= orig_start and orig_end <= e for s, e in covered):
                        continue
                    existing.append(
                        Finding(orig_start, orig_end, f.category, f.rule_id, f.confidence)
                    )
                    covered.append((orig_start, orig_end))
                    matched_here = True
                    added = True
                if matched_here:
                    break
        if added:
            found[i] = _merge_findings(existing)


def find_in_lines(
    lines: list[OCRLine], detector: SecretDetector
) -> list[tuple[OCRLine, list[Finding]]]:
    """Return each OCR line with its findings, including ones that need neighbouring lines."""
    found = [detector.detect(line.text) for line in lines]
    _private_key_lines(lines, found)
    _labelled_values(lines, found)
    _split_tokens(lines, found, detector)
    _wrapped_secrets(lines, found, detector)
    return list(zip(lines, found, strict=True))
