"""Secret and PII detection engine with OCR-tolerant heuristics."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from ghostglass.config import RulesConfig


@dataclass(frozen=True, slots=True)
class Finding:
    """Span finding inside text. Intentionally does NOT store raw matched secret text."""

    start: int
    end: int
    category: str
    rule_id: str
    confidence: float = 1.0


@dataclass(frozen=True, slots=True)
class _PatternRule:
    rule_id: str
    category: str
    regex: re.Pattern[str]
    group: int = 0
    confidence: float = 1.0
    validator: Callable[[str], bool] | None = None


def shannon_entropy(value: str) -> float:
    """Compute Shannon entropy in bits per character."""
    if not value:
        return 0.0
    counts = Counter(value)
    length = len(value)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def _luhn_check(candidate: str) -> bool:
    digits = [int(ch) for ch in candidate if ch.isdigit()]
    if len(digits) < 13 or len(digits) > 19:
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, digit in enumerate(reverse_digits):
        if idx % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _valid_ssn(candidate: str) -> bool:
    parts = re.split(r"[\s-]", candidate)
    if len(parts) != 3:
        return False
    area, group, serial = parts
    if area in {"000", "666"} or area.startswith("9"):
        return False
    if group == "00" or serial == "0000":
        return False
    return True


def _valid_phone(candidate: str) -> bool:
    digits = [ch for ch in candidate if ch.isdigit()]
    return len(digits) in {10, 11}


# Built-in rule pack (20+ patterns covering cloud/AI/SaaS keys, tokens, and PII).
# Note: AWS/OpenAI/etc. prefixes allow minimal OCR-flip tolerance (e.g. 'I'/'l'/'1', 'O'/'0').
BUILTIN_RULES: tuple[_PatternRule, ...] = (
    _PatternRule(
        "aws_access_key",
        "AWS_KEY",
        re.compile(r"\bA[K][I1l][A][0-9A-Z]{16}\b"),
    ),
    _PatternRule(
        "aws_temp_key",
        "AWS_KEY",
        re.compile(r"\bAS[I1l]A[0-9A-Z]{16}\b"),
    ),
    _PatternRule(
        "anthropic_key",
        "ANTHROPIC_KEY",
        re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b"),
    ),
    _PatternRule(
        "openai_key",
        "OPENAI_KEY",
        re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b"),
    ),
    _PatternRule(
        "github_classic_token",
        "GITHUB_TOKEN",
        re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    ),
    _PatternRule(
        "github_fine_grained_token",
        "GITHUB_TOKEN",
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"),
    ),
    _PatternRule(
        "stripe_key",
        "STRIPE_KEY",
        re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b"),
    ),
    _PatternRule(
        "slack_token",
        "SLACK_TOKEN",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b"),
    ),
    _PatternRule(
        "gcp_api_key",
        "GCP_KEY",
        re.compile(r"\bAIza[0-9A-Za-z_-]{30,45}\b"),
    ),
    _PatternRule(
        "google_oauth_token",
        "GCP_KEY",
        re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}\b"),
    ),
    _PatternRule(
        "huggingface_token",
        "HF_TOKEN",
        re.compile(r"\bhf_[A-Za-z0-9]{20,}\b"),
    ),
    _PatternRule(
        "sendgrid_key",
        "SENDGRID_KEY",
        re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\b"),
    ),
    _PatternRule(
        "npm_token",
        "NPM_TOKEN",
        re.compile(r"\bnpm_[A-Za-z0-9]{20,}\b"),
    ),
    _PatternRule(
        "gitlab_token",
        "GITLAB_TOKEN",
        re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}\b"),
    ),
    _PatternRule(
        "jwt_token",
        "JWT",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    ),
    _PatternRule(
        "pem_private_key",
        "PRIVATE_KEY",
        # Whole block; to end of text if the END line is missing. OCR mangles the dashes.
        re.compile(
            r"[-–—]{2,}\s?BEGIN [A-Z0-9 ]*PRIVATE KEY[-–—]*"
            r"(?:.*?[-–—]+\s?END [A-Z0-9 ]*PRIVATE KEY[-–—]*|.*)",
            re.DOTALL,
        ),
    ),
    _PatternRule(
        "bearer_token",
        "AUTH_TOKEN",
        re.compile(r"(?i)\bBearer\s+([A-Za-z0-9._~+/=-]{20,})"),
        group=1,
    ),
    _PatternRule(
        "basic_auth_header",
        "AUTH_TOKEN",
        re.compile(r"(?i)\bBasic\s+([A-Za-z0-9+/=]{16,})"),
        group=1,
    ),
    _PatternRule(
        "url_credentials",
        "URL_CREDENTIAL",
        re.compile(r"://([^/\s:@]+:[^/\s@]+)@"),
        group=1,
    ),
    _PatternRule(
        "email_address",
        "EMAIL",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    _PatternRule(
        "credit_card",
        "CREDIT_CARD",
        re.compile(r"\b(?:\d[ -]?){13,18}\d\b"),
        validator=_luhn_check,
    ),
    _PatternRule(
        "us_ssn",
        "SSN",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        validator=_valid_ssn,
    ),
    _PatternRule(
        "us_phone",
        "PHONE",
        re.compile(r"(?:\+?1[\s.-]?)?\(\d{3}\)[\s.-]?\d{3}[\s.-]?\d{4}|\b\d{3}[-.]\d{3}[-.]\d{4}\b"),
        validator=_valid_phone,
    ),
)

_SENSITIVE_KEY_NAME = (
    r"(?:API_?KEY|ACCESS_?KEY(?:_?ID)?|SECRET(?:_?KEY)?|TOKEN|PASS(?:WORD|WD)?|"
    r"AUTH(?:_?TOKEN)?|CREDENTIAL|PRIVATE_?KEY|CLIENT_?SECRET)"
)
_KV_ASSIGN_RE = re.compile(
    rf"(?i)\b[A-Z0-9_]*{_SENSITIVE_KEY_NAME}[A-Z0-9_]*\s*[:=]\s*['\"]?([^\s'\",;]+)['\"]?"
)
_PLACEHOLDER_VALUES = frozenset(
    {
        "none",
        "null",
        "true",
        "false",
        "redacted",
        "changeme",
        "todo",
        "example",
        "your_key_here",
        "your_api_key",
    }
)


def _merge_findings(findings: list[Finding]) -> list[Finding]:
    """Resolve overlapping spans, keeping higher-confidence / earlier-priority rules."""
    if not findings:
        return []
    ordered = sorted(findings, key=lambda f: (f.start, -(f.end - f.start), -f.confidence))
    merged: list[Finding] = []
    for item in ordered:
        if not merged or item.start >= merged[-1].end:
            merged.append(item)
            continue
        prev = merged[-1]
        # Prefer the wider span if same priority, otherwise higher confidence.
        if item.confidence > prev.confidence or (
            item.confidence == prev.confidence and (item.end - item.start) > (prev.end - prev.start)
        ):
            merged[-1] = item
    return merged


class SecretDetector:
    """Detects secrets and PII in text strings using built-in + custom YAML rules."""

    def __init__(self, rules: RulesConfig | None = None) -> None:
        cfg = rules or RulesConfig()
        self._rules: list[_PatternRule] = list(BUILTIN_RULES)
        for idx, custom in enumerate(cfg.custom_patterns):
            self._rules.append(
                _PatternRule(
                    rule_id=f"custom_{idx}_{custom.name.lower()}",
                    category=custom.name.upper(),
                    regex=re.compile(custom.pattern),
                )
            )
        self._deny_keywords = [kw for kw in cfg.deny_keywords if kw]
        self._allowlist = [re.compile(pat) for pat in cfg.allowlist if pat]

    def _is_allowlisted(self, text: str) -> bool:
        return any(pattern.search(text) for pattern in self._allowlist)

    def detect(self, text: str) -> list[Finding]:
        """Return non-overlapping Findings sorted by start offset."""
        if not text:
            return []

        raw_findings: list[Finding] = []

        # 1. Built-in & custom regex rules
        for rule in self._rules:
            for match in rule.regex.finditer(text):
                start, end = match.span(rule.group)
                if start < 0 or end <= start:
                    continue
                snippet = text[start:end]
                if self._is_allowlisted(snippet):
                    continue
                if rule.validator is not None and not rule.validator(snippet):
                    continue
                raw_findings.append(
                    Finding(
                        start=start,
                        end=end,
                        category=rule.category,
                        rule_id=rule.rule_id,
                        confidence=rule.confidence,
                    )
                )

        # 2. OCR-tolerant KEY=value / KEY: value heuristic
        for match in _KV_ASSIGN_RE.finditer(text):
            start, end = match.span(1)
            value = text[start:end]
            if len(value) < 6 or value.lower() in _PLACEHOLDER_VALUES:
                continue
            if value.startswith("[REDACTED_") and value.endswith("]"):
                continue
            if self._is_allowlisted(value):
                continue
            ent = shannon_entropy(value)
            confidence = 0.9 if ent >= 2.8 or len(value) >= 12 else 0.75
            raw_findings.append(
                Finding(
                    start=start,
                    end=end,
                    category="GENERIC_SECRET",
                    rule_id="kv_sensitive_heuristic",
                    confidence=confidence,
                )
            )

        # 3. Custom literal deny keywords
        lowered = text.lower()
        for idx, keyword in enumerate(self._deny_keywords):
            kw_lower = keyword.lower()
            pos = 0
            while True:
                found = lowered.find(kw_lower, pos)
                if found == -1:
                    break
                end = found + len(keyword)
                if not self._is_allowlisted(text[found:end]):
                    raw_findings.append(
                        Finding(
                            start=found,
                            end=end,
                            category="DENY_KEYWORD",
                            rule_id=f"deny_keyword_{idx}",
                            confidence=1.0,
                        )
                    )
                pos = end

        return _merge_findings(raw_findings)
