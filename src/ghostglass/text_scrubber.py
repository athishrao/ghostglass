"""Deterministic HMAC-based text scrubber preserving multi-turn consistency."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from dataclasses import dataclass

from ghostglass.detector import Finding, SecretDetector


@dataclass(frozen=True, slots=True)
class ScrubResult:
    """Result of scrubbing a text block."""

    text: str
    findings: list[Finding]
    repeated: list[bool]  # per finding: value already seen, i.e. resent history


class TextScrubber:
    """Replaces detected secrets in text with deterministic [REDACTED_<CATEGORY>_<N>] tokens."""

    def __init__(
        self,
        detector: SecretDetector | None = None,
        *,
        session_key: bytes | None = None,
    ) -> None:
        self.detector = detector or SecretDetector()
        self._session_key = session_key if session_key is not None else secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._category_counters: dict[str, int] = {}
        self._token_map: dict[tuple[str, str], str] = {}

    def _placeholder_for(self, category: str, raw_value: str) -> tuple[str, bool]:
        digest = hmac.new(
            self._session_key,
            f"{category}:{raw_value}".encode(),
            hashlib.sha256,
        ).hexdigest()
        cache_key = (category, digest)
        with self._lock:
            existing = self._token_map.get(cache_key)
            if existing is not None:
                return existing, True
            next_num = self._category_counters.get(category, 0) + 1
            self._category_counters[category] = next_num
            placeholder = f"[REDACTED_{category}_{next_num}]"
            self._token_map[cache_key] = placeholder
            return placeholder, False

    def redact_value(self, value: str, category: str) -> tuple[str, bool]:
        """Replace a whole value already known to be secret; also report if it was seen."""
        return self._placeholder_for(category, value)

    def scrub(self, text: str) -> ScrubResult:
        """Detect and replace secrets inside text."""
        findings = self.detector.detect(text)
        if not findings:
            return ScrubResult(text=text, findings=[], repeated=[])

        parts: list[str] = []
        repeated: list[bool] = []
        cursor = 0
        for finding in findings:
            parts.append(text[cursor : finding.start])
            raw_value = text[finding.start : finding.end]
            placeholder, seen = self._placeholder_for(finding.category, raw_value)
            parts.append(placeholder)
            repeated.append(seen)
            cursor = finding.end
        parts.append(text[cursor:])
        return ScrubResult(text="".join(parts), findings=findings, repeated=repeated)
