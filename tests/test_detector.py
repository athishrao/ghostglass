"""Tests for CP3 secret/PII detection engine and deterministic text scrubber."""

from __future__ import annotations

import pytest

from ghostglass.config import RulesConfig
from ghostglass.detector import SecretDetector, shannon_entropy
from ghostglass.layout import find_in_lines
from ghostglass.ocr.base import NormalizedBBox, OCRLine
from ghostglass.text_scrubber import TextScrubber


def test_builtin_secret_patterns() -> None:
    detector = SecretDetector()
    samples = {
        "AWS_KEY": "export AWS_ACCESS_KEY_ID=AKIA" + "IOSFODNN7EXAMPLE",
        "OPENAI_KEY": "key=sk-proj-" + "TestKey0123456789abcdefGH",
        "ANTHROPIC_KEY": "key=sk-ant-" + "api03-FakeAnthropicKey123456",
        "GITHUB_TOKEN": "token=ghp_" + "AbCdEfGhIjKlMnOpQrStUvWxYz1234567890",
        "STRIPE_KEY": "stripe=sk_live_" + "51H8xFakeTestStripeKey99887766",
        "SLACK_TOKEN": "xoxb-" + "123456789012-1234567890123-FakeSlackTokenABCDEFGH",
        "GCP_KEY": "AIza" + "SyFakeGoogleApiKey0123456789abcdefGH",
        "JWT": (
            "eyJhbGciOiJIUzI1NiJ9."
            "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
        ),
        "PRIVATE_KEY": "-----BEGIN RSA PRIVATE KEY-----",
        "EMAIL": "contact ops@example.com for access",
        "CREDIT_CARD": "Card: 4532 0151 1283 0366",
        "SSN": "SSN: 123-45-6789",
        "PHONE": "Call (415) 555-0199 now",
    }

    for expected_category, text in samples.items():
        findings = detector.detect(text)
        categories = {f.category for f in findings}
        assert expected_category in categories, (
            f"Missed {expected_category} in {text!r}: {findings}"
        )


def test_luhn_rejects_invalid_card() -> None:
    detector = SecretDetector()
    findings = detector.detect("Order reference 4532 0151 1283 0367")
    assert all(f.category != "CREDIT_CARD" for f in findings)


def test_ocr_tolerant_aws_prefix_and_kv_heuristic() -> None:
    detector = SecretDetector()
    # OCR flipped 'I' -> 'l' in AKIA
    aws_findings = detector.detect("AKlA" + "IOSFODNN7EXAMPLE")
    assert any(f.category == "AWS_KEY" for f in aws_findings)

    # Generic secret value right of '='
    kv_findings = detector.detect("DATABASE_PASSWORD=SuperSecretPass99")
    assert any(f.category == "GENERIC_SECRET" for f in kv_findings)


def test_safe_ui_text_produces_no_findings() -> None:
    detector = SecretDetector()
    safe_lines = [
        "Sign In",
        "Submit Order",
        "Build completed successfully.",
        "APP_ENV=development",
        "PORT=8080",
        "2026-12-22 18:14:08 UTC",
        "Run Deploy",
    ]
    for line in safe_lines:
        assert detector.detect(line) == [], f"Unexpected finding on {line!r}"


def test_custom_rules_deny_keywords_and_allowlist() -> None:
    rules = RulesConfig.model_validate(
        {
            "custom_patterns": [{"name": "internal_tok", "pattern": r"int_tok_[a-zA-Z0-9]{12}"}],
            "deny_keywords": ["ProjectFalcon"],
            "allowlist": [r"ops@example\.com"],
        }
    )
    detector = SecretDetector(rules)
    text = "tok=int_tok_AbCdEf123456 projectfalcon ops@example.com"
    findings = detector.detect(text)
    categories = [f.category for f in findings]
    assert "INTERNAL_TOK" in categories
    assert "DENY_KEYWORD" in categories
    assert "EMAIL" not in categories


def test_text_scrubber_is_deterministic_across_turns() -> None:
    scrubber = TextScrubber(session_key=b"fixed-test-key-0123456789abcdef")
    email = "alice@example.com"
    first = scrubber.scrub(f"Send to {email}")
    second = scrubber.scrub(f"Confirming {email} and bob@example.com")
    assert email not in first.text
    assert email not in second.text
    assert "[REDACTED_EMAIL_1]" in first.text
    assert "[REDACTED_EMAIL_1]" in second.text
    assert "[REDACTED_EMAIL_2]" in second.text


def test_shannon_entropy_distinguishes_random_vs_plain() -> None:
    assert shannon_entropy("aaaaaaaaaa") == 0.0
    assert shannon_entropy("aB3$xY9!mK2@qW7") > 3.5


_PEM_BODY = "MIIEowIBAAKCAQEA0Z3VS5JJcds3xfn"


@pytest.mark.parametrize(
    "text",
    [
        f"-----BEGIN RSA PRIVATE KEY-----\n{_PEM_BODY}\n-----END RSA PRIVATE KEY-----",
        f"-----BEGIN PRIVATE KEY-----\n{_PEM_BODY}",  # truncated, no END line
        f"---BEGIN RSA PRIVATE KEY———-\n{_PEM_BODY}\n-END RSA PRIVATE KEY-",  # as OCR reads it
    ],
)
def test_private_key_body_is_redacted(text: str) -> None:
    assert _PEM_BODY not in TextScrubber().scrub(text).text


def test_text_after_private_key_block_survives() -> None:
    text = f"-----BEGIN PRIVATE KEY-----\n{_PEM_BODY}\n-----END PRIVATE KEY-----\nSubmit Order"
    assert TextScrubber().scrub(text).text.endswith("\nSubmit Order")


def _scrubbed(text: str) -> str:
    return TextScrubber().scrub(text).text


_KEY = "AKIA" + "IOSFODNN7EXAMPLE"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('{"api_key": "q8Zr2LmN0pXv7TyB"}', "q8Zr2LmN0pXv7TyB"),
        ('{"password": "hunter2hunter2"}', "hunter2hunter2"),
        ('{"apiKey":"q8Zr2LmN0pXv7TyB"}', "q8Zr2LmN0pXv7TyB"),
        ('PASSWORD="correct horse battery staple"', "horse battery staple"),
        ("password: hunter2,correcthorse", "correcthorse"),
        ("AWS_SECRET_ACCESS_KEY wJalrXUtnFEMI/K7MDENG/bPxRfiCY", "wJalrXUtnFEMI"),
        ("postgres://user:p@ssword@host/db", "ssword"),
        ("password: S3cr3tPrefix!bob@corp.com", "S3cr3tPrefix"),
        (f"API_KEY=prefix99-{_KEY}-suffix99", "suffix99"),
        ("4111 1111 1111 1111 12/26", "4111 1111"),
        ("card 4111 1111 1111 1111 123", "4111 1111"),
        ("12 4111-1111-1111-1111", "4111-1111"),
        ("DBPASSWORD=SuperSecret99", "SuperSecret99"),
        (
            "GhostGlass settings:  http://127.0.0.1:8080/settings#aBcDeFgHiJkLmNoPqRsTuVwX",
            "aBcDeFgHiJkLmNoPqRsTuVwX",
        ),
        (
            "Control token:        aBcDeFgHiJkLmNoPqRsTuVwX",
            "aBcDeFgHiJkLmNoPqRsTuVwX",
        ),
    ],
)
def test_secret_in_common_formats_is_fully_redacted(text: str, secret: str) -> None:
    assert secret not in _scrubbed(text)


@pytest.mark.parametrize(
    "text",
    [
        "max_tokens=100000",
        "max_token=100000",
        "tokenizer = AutoTokenizer.load()",
        "token = get_token(request)",
        "Author: jsmith-42",
        "bypass: disabled",
        "Order 1234 5678 9012 3456 7890",
    ],
)
def test_ordinary_code_and_text_is_left_alone(text: str) -> None:
    assert _scrubbed(text) == text


@pytest.mark.parametrize(
    ("text", "expected_cat", "expected_span"),
    [
        (
            "$ export GITHUB_TOKEN=ghp_AbCdEfGhIjK LMnOpQrStUvWxYz1234567890",
            "GITHUB_TOKEN",
            "ghp_AbCdEfGhIjK LMnOpQrStUvWxYz1234567890",
        ),
        ("AKIA IOSF ODNN7EXAMPLE", "AWS_KEY", "AKIA IOSF ODNN7EXAMPLE"),
        (
            "prefix ghp_AbCdEfGhIjK LMnOpQrStUvWxYz1234567890",
            "GITHUB_TOKEN",
            "ghp_AbCdEfGhIjK LMnOpQrStUvWxYz1234567890",
        ),
        (
            "ghp_AbCdEfGhIjK LMnOpQrStUvWxYz1234567890 done",
            "GITHUB_TOKEN",
            "ghp_AbCdEfGhIjK LMnOpQrStUvWxYz1234567890",
        ),
        (
            "ghp_AbCdEfGhIjKLMnOpQrStUvWxYz1234567890 done",
            "GITHUB_TOKEN",
            "ghp_AbCdEfGhIjKLMnOpQrStUvWxYz1234567890",
        ),
    ],
)
def test_split_token_rejoined_on_ocr_line(
    text: str, expected_cat: str, expected_span: str
) -> None:
    line = OCRLine(text=text, confidence=1.0, bbox=NormalizedBBox(0.0, 0.5, 0.8, 0.05))
    [(_, findings)] = find_in_lines([line], SecretDetector())
    assert len(findings) == 1
    assert findings[0].category == expected_cat
    assert text[findings[0].start : findings[0].end] == expected_span


def test_split_token_does_not_expand_generic_kv() -> None:
    text = "PASSWORD=secretvalue trailing"
    line = OCRLine(text=text, confidence=1.0, bbox=NormalizedBBox(0.0, 0.5, 0.8, 0.05))
    [(_, findings)] = find_in_lines([line], SecretDetector())
    assert [text[f.start : f.end] for f in findings] == ["secretvalue"]
