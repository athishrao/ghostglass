"""Tests for CP6 metadata-only audit logger (SQLite and JSONL)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ghostglass.audit import AuditLogger
from ghostglass.payload_walker import AuditEvent


@pytest.mark.parametrize("backend", ["sqlite", "jsonl"])
def test_audit_logger_records_and_summarizes_metadata(tmp_path: Path, backend: str) -> None:
    path = tmp_path / f"audit.{'db' if backend == 'sqlite' else 'jsonl'}"
    logger = AuditLogger(path, backend=backend, store_bboxes=True, enabled=True)  # type: ignore[arg-type]
    logger.record_events(
        [
            AuditEvent(
                endpoint="/v1/chat/completions",
                model="gpt-4o",
                media_type="text",
                category="EMAIL",
                count=2,
                latency_ms=0.0,
                cache_hit=False,
            ),
            AuditEvent(
                endpoint="/v1/messages",
                model="claude",
                media_type="image",
                category="AWS_KEY",
                count=1,
                latency_ms=100.0,
                cache_hit=False,
                bbox=(10, 20, 200, 50),
            ),
            AuditEvent(
                endpoint="/v1/messages",
                model="claude",
                media_type="image",
                category="AWS_KEY",
                count=1,
                latency_ms=2.0,
                cache_hit=True,
                bbox=(10, 20, 200, 50),
            ),
        ]
    )

    summary = logger.summarize()
    assert summary["total_events"] == 3
    assert summary["redactions_today"] == 3  # the cached resend is not recounted
    assert summary["by_category"] == {"AWS_KEY": 1, "EMAIL": 2}
    assert summary["avg_latency_ms"] == 100.0  # cache hits are not OCR time
    assert summary["cache_hit_rate"] == 0.5
