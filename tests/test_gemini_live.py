"""Tests for Gemini Live WebSocket proxy, default-deny handlers, two-lane flow, and /v1beta."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ghostglass.audit import AuditLogger
from ghostglass.config import GhostGlassConfig, load_config
from ghostglass.gemini_live import (
    GEMINI_LIVE_WS_PATH,
    GeminiLiveProxy,
    build_upstream_ws_url,
)
from ghostglass.image_redactor import ImageRedactor
from ghostglass.ocr.base import NormalizedBBox, OCRError, OCRLine, OCRResult
from ghostglass.proxy import build_wired_app, create_app

PLANTED_KEY = "sk-proj-TestLiveSecretValue1234567890"


def _make_png_b64(
    width: int = 200,
    height: int = 60,
    color: tuple[int, int, int] = (255, 255, 255),
) -> str:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _make_jpeg_b64(
    width: int = 200,
    height: int = 60,
    color: tuple[int, int, int] = (255, 255, 255),
) -> str:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class _FakeOCRBackend:
    """Deterministic OCR backend returning a planted secret line (with optional gate/error)."""

    def __init__(
        self,
        *,
        text: str = f"token={PLANTED_KEY}",
        fail: bool = False,
        gate: threading.Event | None = None,
        started: threading.Event | None = None,
    ) -> None:
        self.text = text
        self.fail = fail
        self.gate = gate
        self.started = started
        self.calls = 0

    def recognize(
        self,
        image_bytes: bytes,
        *,
        recognition_level: str = "accurate",
        timeout_seconds: float | None = None,
    ) -> OCRResult:
        self.calls += 1
        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            self.gate.wait(timeout=5.0)
        if self.fail:
            raise OCRError("simulated OCR failure")
        with Image.open(io.BytesIO(image_bytes)) as img:
            w, h = img.size
        return OCRResult(
            width=w,
            height=h,
            lines=[
                OCRLine(
                    text=self.text,
                    confidence=0.99,
                    bbox=NormalizedBBox(x=0.05, y=0.25, width=0.9, height=0.5),
                )
            ],
            latency_ms=12.5,
        )

    def close(self) -> None:
        return None


class _FakeGeminiServer:
    """In-process fake Gemini BidiGenerateContent upstream recording everything it receives."""

    def __init__(
        self,
        *,
        replies: list[str | bytes] | None = None,
        close_code: int = 1000,
        close_reason: str = "",
    ) -> None:
        self.headers: dict[str, str] = {}
        self.url: str = ""
        self.received: list[tuple[float, dict[str, Any]]] = []
        self.sent_from_proxy: list[str | bytes] = []
        self.close_code = close_code
        self.close_reason = close_reason
        self._replies = list(replies or [])
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[str | bytes] = asyncio.Queue()
        for item in self._replies:
            self._queue.put_nowait(item)

    async def send(self, message: str | bytes) -> None:
        if isinstance(message, str):
            self.received.append((time.monotonic(), json.loads(message)))
        else:
            self.sent_from_proxy.append(message)

    def __aiter__(self) -> AsyncIterator[str | bytes]:
        return self._iter_replies()

    async def _iter_replies(self) -> AsyncIterator[str | bytes]:
        while True:
            item = await self._queue.get()
            if item is _CLOSE_SENTINEL:
                from websockets.exceptions import ConnectionClosedOK
                from websockets.frames import Close

                raise ConnectionClosedOK(Close(self.close_code, self.close_reason), None)
            yield item

    def close_with_replies(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._queue.put_nowait, _CLOSE_SENTINEL)
        else:
            self._queue.put_nowait(_CLOSE_SENTINEL)

    def connector(self) -> Any:
        @asynccontextmanager
        async def _connect(
            url: str,
            *,
            additional_headers: dict[str, str] | None = None,
            max_size: int | None = None,
        ) -> AsyncIterator[_FakeGeminiServer]:
            self._loop = asyncio.get_running_loop()
            self.url = url
            self.headers = dict(additional_headers or {})
            yield self

        return _connect


_CLOSE_SENTINEL: Any = object()


def _make_config(gemini: str = "https://mock-gemini.local") -> GhostGlassConfig:
    return GhostGlassConfig.model_validate(
        {
            "upstreams": {"gemini": gemini},
            "redaction": {"on_error": "block", "text_enabled": True, "image_enabled": True},
            "audit": {"enabled": False},
        }
    )


def _wire_app(
    fake_server: _FakeGeminiServer,
    ocr_backend: _FakeOCRBackend | None = None,
    *,
    gemini_url: str = "https://mock-gemini.local",
    audit_logger: AuditLogger | None = None,
    runtime_policy: Any = None,
) -> tuple[Any, GeminiLiveProxy]:
    from ghostglass.detector import SecretDetector
    from ghostglass.text_scrubber import TextScrubber

    cfg = _make_config(gemini_url)
    detector = SecretDetector(cfg.rules)
    scrubber = TextScrubber(detector)
    backend = ocr_backend or _FakeOCRBackend()
    redactor = ImageRedactor(backend, detector, cache_max_entries=0, runtime_policy=runtime_policy)
    live = GeminiLiveProxy(
        gemini_base_url=cfg.upstreams.gemini,
        text_scrubber=scrubber,
        image_redactor=redactor,
        audit_logger=audit_logger,
        upstream_connector=fake_server.connector(),
        runtime_policy=runtime_policy,
    )
    app = create_app(
        cfg, gemini_live=live, audit_logger=audit_logger, runtime_policy=runtime_policy
    )
    return app, live


def test_build_upstream_ws_url_and_config(tmp_path) -> None:
    assert (
        build_upstream_ws_url("https://generativelanguage.googleapis.com", GEMINI_LIVE_WS_PATH)
        == f"wss://generativelanguage.googleapis.com{GEMINI_LIVE_WS_PATH}"
    )
    assert (
        build_upstream_ws_url("http://127.0.0.1:9000", GEMINI_LIVE_WS_PATH, "alt=json")
        == f"ws://127.0.0.1:9000{GEMINI_LIVE_WS_PATH}?alt=json"
    )
    cfg = load_config(None)
    assert cfg.upstreams.gemini == "https://generativelanguage.googleapis.com"

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text('upstreams:\n  gemini: "http://127.0.0.1:9001/"\n', encoding="utf-8")
    assert load_config(cfg_file).upstreams.gemini == "http://127.0.0.1:9001"


def test_proxy_redacts_text_and_images_and_passes_audio_and_replies(tmp_path) -> None:
    resumption = json.dumps({"sessionResumptionUpdate": {"newHandle": "h-123", "resumable": True}})
    fake = _FakeGeminiServer(replies=[resumption, b"\x01\x02\x03"])
    audit = AuditLogger(tmp_path / "audit.db", backend="sqlite", enabled=True)
    app, live = _wire_app(fake, audit_logger=audit)

    audio_b64 = base64.b64encode(b"PCM-AUDIO-BYTES-EXACT-" + PLANTED_KEY.encode()).decode("ascii")
    frame_b64 = _make_jpeg_b64()
    inline_b64 = _make_png_b64()

    with TestClient(app) as client:
        with client.websocket_connect(
            GEMINI_LIVE_WS_PATH, headers={"x-goog-api-key": "test-gemini-key"}
        ) as ws:
            ws.send_json(
                {
                    "setup": {
                        "model": "models/gemini-live-1",
                        "systemInstruction": {"parts": [{"text": f"Never leak {PLANTED_KEY}"}]},
                        "tools": [{"functionDeclarations": [{"name": "click"}]}],
                    }
                }
            )
            ws.send_json({"realtimeInput": {"text": f"type {PLANTED_KEY}"}})
            ws.send_json(
                {
                    "realtimeInput": {
                        "audio": {"mimeType": "audio/pcm;rate=16000", "data": audio_b64}
                    }
                }
            )
            ws.send_json({"realtimeInput": {"audioStreamEnd": True}})
            ws.send_json({"realtimeInput": {"activityStart": {}}})
            ws.send_json({"realtimeInput": {"activityEnd": {}}})
            ws.send_json(
                {"realtimeInput": {"video": {"mimeType": "image/jpeg", "data": frame_b64}}}
            )
            ws.send_json(
                {
                    "clientContent": {
                        "turns": [
                            {
                                "role": "user",
                                "parts": [
                                    {"text": f"see {PLANTED_KEY}"},
                                    {"inlineData": {"mimeType": "image/png", "data": inline_b64}},
                                ],
                            }
                        ],
                        "turnComplete": True,
                    }
                }
            )
            ws.send_json(
                {
                    "toolResponse": {
                        "functionResponses": [
                            {
                                "id": "call-1",
                                "name": "read_screen",
                                "response": {
                                    "label": f"key is {PLANTED_KEY}",
                                    "password": "demo-pass-4821",
                                    "nested": {"api_key": "demo-api-9988"},
                                },
                            }
                        ]
                    }
                }
            )
            assert ws.receive_text() == resumption
            assert ws.receive_bytes() == b"\x01\x02\x03"
            # Allow background frame lane to finish before closing.
            time.sleep(0.05)
            fake.close_with_replies()

        stats = client.get("/api/dashboard/stats").json()["gemini_live"]

    assert fake.url == f"wss://mock-gemini.local{GEMINI_LIVE_WS_PATH}"
    assert fake.headers["x-goog-api-key"] == "test-gemini-key"

    all_msgs = [msg for _, msg in fake.received]
    # No planted secret appears in any text field sent upstream.
    for msg in all_msgs:
        if "audio" not in msg.get("realtimeInput", {}):
            assert PLANTED_KEY not in json.dumps(msg)

    audio_msg = next(m for m in all_msgs if "audio" in m.get("realtimeInput", {}))
    assert audio_msg["realtimeInput"]["audio"]["data"] == audio_b64

    video_msg = next(m for m in all_msgs if "video" in m.get("realtimeInput", {}))
    video_bytes = base64.b64decode(video_msg["realtimeInput"]["video"]["data"])
    assert video_msg["realtimeInput"]["video"]["data"] != frame_b64
    with Image.open(io.BytesIO(video_bytes)) as im:
        assert im.size == (200, 60)

    cc_msg = next(m for m in all_msgs if "clientContent" in m)
    cc_parts = cc_msg["clientContent"]["turns"][0]["parts"]
    assert "[REDACTED_OPENAI_KEY_" in cc_parts[0]["text"]
    assert cc_parts[1]["inlineData"]["data"] != inline_b64

    tr_msg = next(m for m in all_msgs if "toolResponse" in m)
    tr_resp = tr_msg["toolResponse"]["functionResponses"][0]["response"]
    assert "[REDACTED_OPENAI_KEY_" in tr_resp["label"]
    assert tr_resp["password"].startswith("[REDACTED_GENERIC_SECRET_")
    assert tr_resp["nested"]["api_key"].startswith("[REDACTED_GENERIC_SECRET_")
    assert "demo-pass-4821" not in json.dumps(tr_resp)
    assert "demo-api-9988" not in json.dumps(tr_resp)

    assert stats["last_seen_at"] is not None
    assert stats["frames_forwarded"] == 1
    assert stats["frames_redacted"] == 1
    assert stats["audio_chunks_passed"] == 1
    assert stats["rejected_messages"] == 0
    assert live.stats.snapshot()["active_sessions"] == 0


def test_audio_not_blocked_by_slow_frame_and_keeps_latest_frame() -> None:
    gate = threading.Event()
    started = threading.Event()
    backend = _FakeOCRBackend(gate=gate, started=started)
    fake = _FakeGeminiServer()
    app, live = _wire_app(fake, ocr_backend=backend)

    frame_1 = _make_png_b64(color=(255, 0, 0))
    frame_2 = _make_png_b64(color=(0, 255, 0))
    frame_3 = _make_png_b64(color=(0, 0, 255))
    audio_b64 = base64.b64encode(b"voice-frame").decode("ascii")

    with TestClient(app) as client:
        with client.websocket_connect(GEMINI_LIVE_WS_PATH) as ws:
            ws.send_json({"realtimeInput": {"video": {"mimeType": "image/png", "data": frame_1}}})
            assert started.wait(timeout=2.0)
            # Queue frame_2 and frame_3 while frame_1 is stalled in OCR.
            ws.send_json({"realtimeInput": {"video": {"mimeType": "image/png", "data": frame_2}}})
            ws.send_json({"realtimeInput": {"video": {"mimeType": "image/png", "data": frame_3}}})
            ws.send_json(
                {
                    "realtimeInput": {
                        "audio": {"mimeType": "audio/pcm;rate=16000", "data": audio_b64}
                    }
                }
            )
            # Audio must arrive while OCR is still blocked.
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if any("audio" in m.get("realtimeInput", {}) for _, m in fake.received):
                    break
                time.sleep(0.01)
            assert any("audio" in m.get("realtimeInput", {}) for _, m in fake.received)
            assert not any("video" in m.get("realtimeInput", {}) for _, m in fake.received)

            gate.set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if live.stats.snapshot()["frames_forwarded"] == 2:
                    break
                time.sleep(0.01)
            fake.close_with_replies()

    videos = [m for _, m in fake.received if "video" in m.get("realtimeInput", {})]
    assert len(videos) == 2
    assert live.stats.snapshot()["frames_superseded"] == 1


def test_default_deny_rejects_unknown_messages_and_fields() -> None:
    for bad_msg in (
        {"unknownTopLevel": {"x": 1}},
        {"realtimeInput": {"mediaChunks": []}},
        {"clientContent": {"turns": [{"parts": [{"executableCode": {}}]}]}},
        {"setup": {"unexpectedField": True}},
    ):
        fake = _FakeGeminiServer()
        app, live = _wire_app(fake)
        with TestClient(app) as client:
            with client.websocket_connect(GEMINI_LIVE_WS_PATH) as ws:
                ws.send_json(bad_msg)
                with pytest.raises(WebSocketDisconnect) as exc_info:
                    ws.receive_text()
                assert exc_info.value.code == 1008
        assert fake.received == []
        assert live.stats.snapshot()["rejected_messages"] == 1


def test_failure_rules_drop_live_frame_and_close_on_client_content() -> None:
    fake = _FakeGeminiServer()
    app, live = _wire_app(fake, ocr_backend=_FakeOCRBackend(fail=True))
    img_b64 = _make_png_b64()

    with TestClient(app) as client:
        with client.websocket_connect(GEMINI_LIVE_WS_PATH) as ws:
            ws.send_json({"realtimeInput": {"video": {"mimeType": "image/png", "data": img_b64}}})
            ws.send_json({"realtimeInput": {"text": "still alive"}})
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if live.stats.snapshot()["frames_dropped"] == 1 and any(
                    "text" in m.get("realtimeInput", {}) for _, m in fake.received
                ):
                    break
                time.sleep(0.01)
            assert live.stats.snapshot()["frames_dropped"] == 1
            assert not any("video" in m.get("realtimeInput", {}) for _, m in fake.received)

            ws.send_json(
                {
                    "clientContent": {
                        "turns": [
                            {
                                "parts": [
                                    {
                                        "inlineData": {
                                            "mimeType": "image/png",
                                            "data": img_b64,
                                        }
                                    }
                                ]
                            }
                        ]
                    }
                }
            )
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_text()
            assert exc_info.value.code == 1011
    assert not any("clientContent" in m for _, m in fake.received)


def test_upstream_close_code_is_forwarded() -> None:
    fake = _FakeGeminiServer(close_code=1013, close_reason="try again later")
    fake.close_with_replies()
    app, _ = _wire_app(fake)
    with TestClient(app) as client:
        with client.websocket_connect(GEMINI_LIVE_WS_PATH) as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_text()
            assert exc_info.value.code == 1013
            assert exc_info.value.reason == "try again later"


async def test_v1beta_models_passthrough_and_other_rest_refused() -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["key"] = request.headers.get("x-goog-api-key")
        return httpx.Response(200, json={"models": [{"name": "models/gemini-live-1"}]})

    cfg = _make_config("https://mock-gemini.local")
    app = build_wired_app(
        cfg,
        ocr_backend=_FakeOCRBackend(),
        transport=httpx.MockTransport(handler),
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            ok = await client.get("/v1beta/models", headers={"x-goog-api-key": "k-123"})
            assert ok.status_code == 200
            assert captured["url"] == "https://mock-gemini.local/v1beta/models"
            assert captured["key"] == "k-123"

            refused = await client.post(
                "/v1beta/models/gemini-2.0-flash:generateContent",
                json={"contents": []},
            )
            assert refused.status_code == 501
            assert "refused" in refused.json()["error"]["message"].lower()


def test_runtime_policy_pause_and_allow_once_on_live() -> None:
    from ghostglass.runtime_policy import RuntimePolicy

    policy = RuntimePolicy()
    fake = _FakeGeminiServer()
    secret_text = "key=AKIAIOSFODNN7EXAMPLE"
    img_b64 = _make_png_b64()
    app, live = _wire_app(
        fake,
        ocr_backend=_FakeOCRBackend(text="AKIAIOSFODNN7EXAMPLE"),
        runtime_policy=policy,
    )

    with TestClient(app) as client:
        with client.websocket_connect(GEMINI_LIVE_WS_PATH) as ws:
            # Paused: text and video pass through unredacted
            policy.pause(60)
            ws.send_json({"realtimeInput": {"text": secret_text}})
            ws.send_json({"realtimeInput": {"video": {"mimeType": "image/png", "data": img_b64}}})
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(fake.received) < 2:
                time.sleep(0.01)
            assert len(fake.received) == 2
            texts = [
                m["realtimeInput"]["text"]
                for _, m in fake.received
                if "text" in m.get("realtimeInput", {})
            ]
            videos = [
                m["realtimeInput"]["video"]["data"]
                for _, m in fake.received
                if "video" in m.get("realtimeInput", {})
            ]
            assert texts == [secret_text]
            assert videos == [img_b64]

            # Resumed: text and video are redacted again
            policy.resume()
            ws.send_json({"realtimeInput": {"text": secret_text}})
            ws.send_json({"realtimeInput": {"video": {"mimeType": "image/png", "data": img_b64}}})
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(fake.received) < 4:
                time.sleep(0.01)
            assert len(fake.received) == 4
            assert "AKIAIOSFODNN7EXAMPLE" not in fake.received[2][1]["realtimeInput"]["text"]
            assert fake.received[3][1]["realtimeInput"]["video"]["data"] != img_b64

            # Allow once lets the next matching frame through unmodified
            pending = policy.list_pending()
            assert len(pending) == 1
            assert policy.allow_once(pending[0]["id"]) is not None
            ws.send_json({"realtimeInput": {"video": {"mimeType": "image/png", "data": img_b64}}})
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(fake.received) < 5:
                time.sleep(0.01)
            assert len(fake.received) == 5
            assert fake.received[4][1]["realtimeInput"]["video"]["data"] == img_b64
            fake.close_with_replies()

    assert live.stats.snapshot()["frames_forwarded"] == 3
    assert live.stats.snapshot()["frames_redacted"] == 1


def test_next_request_only_does_not_bypass_or_consume_on_live() -> None:
    from ghostglass.runtime_policy import RuntimePolicy

    policy = RuntimePolicy()
    policy.pause_next_request()
    fake = _FakeGeminiServer()
    secret_text = "key=AKIAIOSFODNN7EXAMPLE"
    img_b64 = _make_png_b64()
    app, _ = _wire_app(
        fake,
        ocr_backend=_FakeOCRBackend(text="AKIAIOSFODNN7EXAMPLE"),
        runtime_policy=policy,
    )

    with TestClient(app) as client:
        with client.websocket_connect(GEMINI_LIVE_WS_PATH) as ws:
            ws.send_json({"realtimeInput": {"text": secret_text}})
            ws.send_json({"realtimeInput": {"video": {"mimeType": "image/png", "data": img_b64}}})
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(fake.received) < 2:
                time.sleep(0.01)
            assert len(fake.received) == 2
            assert "AKIAIOSFODNN7EXAMPLE" not in fake.received[0][1]["realtimeInput"]["text"]
            assert fake.received[1][1]["realtimeInput"]["video"]["data"] != img_b64
            fake.close_with_replies()

    # Still armed for the next ordinary HTTP request
    assert policy.snapshot()["pause_next_request"] is True
    assert policy.should_bypass(consume=True) is True
    assert policy.snapshot()["pause_next_request"] is False
