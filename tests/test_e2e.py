"""End-to-end mock-upstream tests for CP5 wired GhostGlass proxy."""

from __future__ import annotations

import base64
import io
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from ghostglass.audit import AuditLogger
from ghostglass.config import GhostGlassConfig
from ghostglass.ocr.base import NormalizedBBox, OCRLine, OCRResult
from ghostglass.proxy import build_wired_app


class _SSEStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk


class _StubOCR:
    def __init__(self, secret: str) -> None:
        self._secret = secret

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
                    text=self._secret,
                    confidence=0.99,
                    bbox=NormalizedBBox(x=0.1, y=0.7, width=0.5, height=0.1),
                )
            ],
            latency_ms=10.0,
        )

    def close(self) -> None:
        pass


def _png_b64(w: int = 400, h: int = 240) -> str:
    img = Image.new("RGB", (w, h), (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


async def test_e2e_redacts_text_and_tool_image_and_streams_sse(tmp_path: Path) -> None:
    secret = "sk-proj-" + "TestKey0123456789abcdefGH"
    captured: dict[str, Any] = {}
    sse_chunks = [b'data: {"ok": true}\n\n', b"data: [DONE]\n\n"]

    async def mock_upstream(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_SSEStream(sse_chunks),
        )

    audit_path = tmp_path / "audit.db"
    cfg = GhostGlassConfig.model_validate(
        {
            "upstreams": {"anthropic": "https://mock-anthropic.local"},
            "audit": {"path": str(audit_path), "backend": "sqlite"},
        }
    )
    audit = AuditLogger(audit_path, backend="sqlite")
    app = build_wired_app(
        cfg,
        ocr_backend=_StubOCR(secret),
        audit_logger=audit,
        transport=httpx.MockTransport(mock_upstream),
    )

    orig_b64 = _png_b64(400, 240)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            resp = await client.post(
                "/v1/messages",
                headers={"x-api-key": "test", "anthropic-version": "2023-06-01"},
                json={
                    "model": "claude-sonnet-4-20250514",
                    "stream": True,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": "t1",
                                    "content": [
                                        {"type": "text", "text": f"Key={secret}"},
                                        {
                                            "type": "image",
                                            "source": {
                                                "type": "base64",
                                                "media_type": "image/png",
                                                "data": orig_b64,
                                            },
                                        },
                                    ],
                                }
                            ],
                        }
                    ],
                },
            )

    assert resp.status_code == 200
    assert resp.content == b"".join(sse_chunks)

    # Zero secret text forwarded upstream
    assert secret not in json.dumps(captured["body"])

    # Forwarded image preserves exact WxH dimensions
    forwarded_b64 = captured["body"]["messages"][0]["content"][0]["content"][1]["source"]["data"]
    assert forwarded_b64 != orig_b64
    with Image.open(io.BytesIO(base64.b64decode(forwarded_b64))) as out_img:
        assert out_img.size == (400, 240)

    # Audit log recorded metadata with zero secret text
    summary = audit.summarize()
    assert summary["redactions_today"] == 2
    assert secret not in audit_path.read_bytes().decode("latin-1", errors="ignore")


async def test_e2e_remote_url_blocked_returns_422(tmp_path: Path) -> None:
    cfg = GhostGlassConfig.model_validate(
        {
            "upstreams": {"openai": "https://mock-openai.local"},
            "audit": {"path": str(tmp_path / "audit.db"), "enabled": False},
        }
    )
    app = build_wired_app(cfg, ocr_backend=_StubOCR("clean"))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            resp = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "gpt-4o",
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image_url",
                                    "image_url": {"url": "https://example.com/a.png"},
                                }
                            ],
                        }
                    ],
                },
            )
    assert resp.status_code == 422


async def test_audit_failure_never_forwards_the_original_request() -> None:
    class _BrokenAudit:
        def record_events(self, events: object) -> None:
            raise OSError("disk full")

    sent: list[bytes] = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        return httpx.Response(200, json={})

    cfg = GhostGlassConfig.model_validate(
        {"redaction": {"on_error": "passthrough"}, "audit": {"enabled": False}}
    )
    app = build_wired_app(
        cfg,
        ocr_backend=_StubOCR("clean"),
        audit_logger=_BrokenAudit(),  # type: ignore[arg-type]
        transport=httpx.MockTransport(upstream),
    )
    secret = "AKIA" + "IOSFODNN7EXAMPLE"
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            resp = await client.post("/v1/messages", json={"messages": [{"content": secret}]})
    assert resp.status_code == 200
    assert secret.encode() not in sent[0]
