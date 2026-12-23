"""Tests for the zero-dependency local GhostGlass dashboard."""

from __future__ import annotations

import base64
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from PIL import Image

from ghostglass.audit import AuditLogger
from ghostglass.config import GhostGlassConfig
from ghostglass.ocr.base import NormalizedBBox, OCRLine, OCRResult
from ghostglass.payload_walker import AuditEvent
from ghostglass.proxy import build_wired_app


class _StubOCR:
    def recognize(
        self,
        image_bytes: bytes,
        *,
        recognition_level: str = "accurate",
        timeout_seconds: float | None = None,
    ) -> OCRResult:
        with Image.open(io.BytesIO(image_bytes)) as img:
            w, h = img.size
        return OCRResult(
            width=w,
            height=h,
            lines=[
                OCRLine(
                    text="ops@example.com",
                    confidence=0.99,
                    bbox=NormalizedBBox(x=0.1, y=0.7, width=0.4, height=0.1),
                )
            ],
            latency_ms=8.0,
        )

    def close(self) -> None:
        pass


def _png_b64(w: int = 320, h: int = 200) -> str:
    img = Image.new("RGB", (w, h), (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


async def test_dashboard_html_and_stats_and_test_image(tmp_path: Path) -> None:
    audit_path = tmp_path / "audit.db"
    audit = AuditLogger(audit_path, backend="sqlite")
    audit.record_events(
        [
            AuditEvent(
                endpoint="/v1/messages",
                model="claude",
                media_type="image",
                category="EMAIL",
                count=1,
                latency_ms=82.5,
                cache_hit=False,
                bbox=(10, 20, 120, 44),
            )
        ]
    )

    cfg = GhostGlassConfig.model_validate({"audit": {"path": str(audit_path), "backend": "sqlite"}})
    app = build_wired_app(cfg, ocr_backend=_StubOCR(), audit_logger=audit)

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            html_resp = await client.get("/dashboard")
            assert html_resp.status_code == 200
            assert "text/html" in html_resp.headers["content-type"]
            assert "GhostGlass" in html_resp.text
            assert "Gemini Live" in html_resp.text
            assert 'id="liveLastSeen"' in html_resp.text
            assert 'href="/dashboard/preview"' in html_resp.text
            assert "dropzone" not in html_resp.text
            assert "https://" not in html_resp.text  # Strictly zero external deps/CDNs

            preview_resp = await client.get("/dashboard/preview")
            assert preview_resp.status_code == 200
            assert "text/html" in preview_resp.headers["content-type"]
            assert 'href="/dashboard"' in preview_resp.text
            assert "dropzone" in preview_resp.text
            assert "https://" not in preview_resp.text  # Strictly zero external deps/CDNs

            stats_resp = await client.get("/api/dashboard/stats")
            assert stats_resp.status_code == 200
            data = stats_resp.json()
            assert data["summary"]["redactions_today"] == 1
            assert len(data["recent_events"]) == 1
            assert data["recent_events"][0]["category"] == "EMAIL"
            assert data["recent_events"][0]["bbox"] == [10, 20, 120, 44]
            assert data["gemini_live"]["last_seen_at"] is None
            assert data["gemini_live"]["frames_forwarded"] == 0
            assert data["gemini_live"]["audio_chunks_passed"] == 0

            raw_b64 = _png_b64()
            lab_resp = await client.post(
                "/api/dashboard/test-image",
                json={"image_base64": raw_b64, "media_type": "image/png"},
            )
            assert lab_resp.status_code == 200
            lab = lab_resp.json()
            assert (lab["width"], lab["height"]) == (320, 200)
            assert lab["redacted_base64"] != raw_b64
            assert lab["boxes"][0]["category"] == "EMAIL"


async def _stats(cfg: dict, **kwargs: object) -> dict:
    app = build_wired_app(GhostGlassConfig.model_validate(cfg), **kwargs)  # type: ignore[arg-type]
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return (await client.get("/api/dashboard/stats")).json()


@pytest.mark.parametrize(
    ("cfg", "images"),
    [
        ({"ocr": {"worker_path": "/nonexistent/worker"}}, "unavailable"),
        ({"ocr": {"backend": "none"}}, "blocked"),
        ({"ocr": {"backend": "none"}, "redaction": {"on_error": "passthrough"}}, "off"),
        ({"redaction": {"image_enabled": False}}, "off"),
    ],
)
async def test_stats_report_whether_screenshots_are_protected(cfg: dict, images: str) -> None:
    data = await _stats({**cfg, "audit": {"enabled": False}})
    assert data["protection"]["images"] == images


async def test_stats_report_protection_on_with_a_working_backend() -> None:
    data = await _stats({"audit": {"enabled": False}}, ocr_backend=_StubOCR())
    assert data["protection"] == {
        "images": "on",
        "text": True,
        "on_error": "block",
        "remote_images": "block",
    }


def test_summary_has_fourteen_days_of_counts(tmp_path: Path) -> None:
    audit = AuditLogger(tmp_path / "a.db")
    audit.record_events([AuditEvent("/v1/messages", "m", "text", "EMAIL", 3, 0.0)])
    by_day = audit.summarize()["by_day"]
    today = datetime.now(UTC).date()
    assert list(by_day) == [(today - timedelta(days=n)).isoformat() for n in range(13, -1, -1)]
    assert by_day[today.isoformat()] == 3
    assert sum(by_day.values()) == 3
