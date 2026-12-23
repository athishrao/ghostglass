"""End-to-end tests for /settings, timed pause, auth guardrails, and allow-once."""

from __future__ import annotations

import io
import json
from typing import Any

import httpx
import pytest
from PIL import Image

from ghostglass.image_redactor import ImageRedactor, RedactionError
from ghostglass.ocr.base import NormalizedBBox, OCRLine, OCRResult
from ghostglass.proxy import create_app
from ghostglass.runtime_policy import RuntimePolicy

BASE = "http://127.0.0.1:8080"


class _FakeClock:
    def __init__(self, start: float = 50.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _StaticOCR:
    def __init__(self, text: str) -> None:
        self._text = text

    def recognize(
        self,
        image_bytes: bytes,
        *,
        recognition_level: str = "accurate",
        timeout_seconds: float = 5.0,
    ) -> OCRResult:
        return OCRResult(
            width=120,
            height=40,
            latency_ms=1.0,
            lines=[
                OCRLine(
                    text=self._text,
                    confidence=1.0,
                    bbox=NormalizedBBox(0.05, 0.25, 0.9, 0.5),
                )
            ],
        )


def _make_png() -> bytes:
    img = Image.new("RGB", (120, 40), "white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_settings_auth_rejects_missing_token_and_cross_origin() -> None:
    policy = RuntimePolicy(control_token="secret-token")
    app = create_app(runtime_policy=policy)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            res = await client.post("/api/settings/pause", json={"duration_seconds": 60})
            assert res.status_code == 403
            assert (
                await client.post(
                    "/api/settings/pause",
                    json={"duration_seconds": 60},
                    headers={"X-GhostGlass-Token": "wrong"},
                )
            ).status_code == 403
            assert (
                await client.post(
                    "/api/settings/pause",
                    json={"duration_seconds": 60},
                    headers={"X-GhostGlass-Token": "secret-token", "Origin": "https://evil.example"},
                )
            ).status_code == 403

            page = await client.get("/settings")
            assert page.status_code == 200
            assert "Allow once queue" in page.text
            assert "Unlock controls" in page.text
            # Opening /settings alone must NEVER grant the control cookie.
            assert "ghostglass_control" not in page.cookies
            assert (await client.get("/api/settings")).json()["unlocked"] is False

            # Unlock endpoint rejects wrong token and cross-origin requests.
            assert (
                await client.post("/api/settings/unlock", json={"token": "wrong"})
            ).status_code == 403
            assert (
                await client.post(
                    "/api/settings/unlock",
                    json={"token": "secret-token"},
                    headers={"Origin": "https://evil.example"},
                )
            ).status_code == 403

            # Valid token unlocks and sets the HttpOnly cookie for subsequent requests.
            unlocked = await client.post("/api/settings/unlock", json={"token": "secret-token"})
            assert unlocked.status_code == 200
            assert unlocked.json()["unlocked"] is True
            assert "ghostglass_control" in unlocked.cookies
            assert (await client.get("/api/settings")).json()["unlocked"] is True
            paused = await client.post("/api/settings/pause", json={"duration_seconds": 60})
            assert paused.status_code == 200
            assert paused.json()["mode"] == "paused"


@pytest.mark.asyncio
async def test_timed_pause_and_next_request_only() -> None:
    received: list[dict[str, Any]] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        received.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    async def redact_hook(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {**payload, "redacted": True}

    policy = RuntimePolicy(control_token="tok", clock=_FakeClock())
    app = create_app(
        process_request=redact_hook,
        transport=httpx.MockTransport(upstream),
        runtime_policy=policy,
    )
    headers = {"X-GhostGlass-Token": "tok"}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            # Default: redacted
            await client.post("/v1/messages", json={"msg": "a"})
            assert received[-1]["redacted"] is True

            # Pause for 60s
            resp = await client.post(
                "/api/settings/pause", json={"duration_seconds": 60}, headers=headers
            )
            assert resp.status_code == 200
            assert resp.json()["mode"] == "paused"

            stats = (await client.get("/api/dashboard/stats")).json()
            assert stats["runtime_policy"]["mode"] == "paused"

            await client.post("/v1/messages", json={"msg": "b"})
            assert "redacted" not in received[-1]

            # Resume
            assert (await client.post("/api/settings/resume", headers=headers)).status_code == 200
            await client.post("/v1/messages", json={"msg": "c"})
            assert received[-1]["redacted"] is True

            # Next request only
            resp = await client.post(
                "/api/settings/pause", json={"next_request_only": True}, headers=headers
            )
            assert resp.json()["pause_next_request"] is True

            await client.post("/v1/messages", json={"msg": "d"})
            assert "redacted" not in received[-1]
            await client.post("/v1/messages", json={"msg": "e"})
            assert received[-1]["redacted"] is True


@pytest.mark.asyncio
async def test_blocked_request_allow_once_and_dismiss() -> None:
    def upstream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"forwarded": True})

    async def blocking_hook(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        raise RedactionError("blocked")

    policy = RuntimePolicy(control_token="tok")
    app = create_app(
        process_request=blocking_hook,
        transport=httpx.MockTransport(upstream),
        runtime_policy=policy,
    )
    headers = {"X-GhostGlass-Token": "tok"}
    payload = {"model": "claude", "messages": []}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            r1 = await client.post("/v1/messages", json=payload)
            assert r1.status_code == 422

            items = (await client.get("/api/settings/pending")).json()["items"]
            assert len(items) == 1
            item_id = items[0]["id"]
            assert items[0]["kind"] == "request"
            assert items[0]["route"] == "/v1/messages"

            allow = await client.post(f"/api/settings/allow-once/{item_id}", headers=headers)
            assert allow.status_code == 200

            # First retry passes through; second retry is blocked again
            assert (await client.post("/v1/messages", json=payload)).status_code == 200
            assert (await client.post("/v1/messages", json=payload)).status_code == 422

            # Dismiss works
            new_id = (await client.get("/api/settings/pending")).json()["items"][0]["id"]
            assert (
                await client.delete(f"/api/settings/pending/{new_id}", headers=headers)
            ).status_code == 200
            assert (await client.get("/api/settings/pending")).json()["items"] == []


def test_image_redactor_allow_once_bypasses_cache() -> None:
    policy = RuntimePolicy()
    redactor = ImageRedactor(
        _StaticOCR("AKIAIOSFODNN7EXAMPLE"),
        runtime_policy=policy,
    )
    raw = _make_png()

    first = redactor.redact_bytes(raw)
    assert len(first.boxes) == 1
    assert first.image_bytes != raw

    pending = policy.list_pending()
    assert len(pending) == 1
    assert pending[0]["categories"] == ["AWS_KEY"]
    assert policy.allow_once(pending[0]["id"]) is not None

    # Bypassed even though the redacted result is cached
    second = redactor.redact_bytes(raw)
    assert second.boxes == []
    assert second.image_bytes == raw

    # Next call enforces again
    third = redactor.redact_bytes(raw)
    assert len(third.boxes) == 1
    assert third.image_bytes != raw
