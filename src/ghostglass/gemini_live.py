"""Default-deny WebSocket proxy for Gemini Live (BidiGenerateContent)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import websockets
from fastapi import WebSocket, WebSocketDisconnect
from websockets.exceptions import ConnectionClosed

from ghostglass.audit import AuditLogger
from ghostglass.detector import is_secret_value, is_sensitive_key
from ghostglass.image_redactor import ImageRedactor, RedactedBox, RedactionError
from ghostglass.payload_walker import AuditEvent
from ghostglass.runtime_policy import RuntimePolicy
from ghostglass.text_scrubber import TextScrubber

logger = logging.getLogger(__name__)

GEMINI_LIVE_WS_PATH = (
    "/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)

# Policy violation close code (RFC 6455).
_WS_CLOSE_POLICY = 1008
_WS_CLOSE_INTERNAL = 1011
_UPSTREAM_MAX_MESSAGE_BYTES = 16 * 1024 * 1024

_ALLOWED_TOP_LEVEL_KEYS = frozenset({"setup", "realtimeInput", "clientContent", "toolResponse"})
_ALLOWED_SETUP_KEYS = frozenset(
    {
        "model",
        "generationConfig",
        "systemInstruction",
        "tools",
        "toolConfig",
        "realtimeInputConfig",
        "sessionResumption",
        "contextWindowCompression",
        "inputAudioTranscription",
        "outputAudioTranscription",
        "proactivity",
    }
)
_ALLOWED_REALTIME_KEYS = frozenset(
    {"video", "text", "audio", "audioStreamEnd", "activityStart", "activityEnd"}
)
_ALLOWED_BLOB_KEYS = frozenset({"mimeType", "data"})
_ALLOWED_CLIENT_CONTENT_KEYS = frozenset({"turns", "turnComplete"})
_ALLOWED_TURN_KEYS = frozenset({"role", "parts"})
_ALLOWED_PART_KEYS = frozenset({"text", "inlineData"})
_ALLOWED_TOOL_RESPONSE_KEYS = frozenset({"functionResponses"})
_ALLOWED_FUNCTION_RESPONSE_KEYS = frozenset(
    {"id", "name", "response", "willContinue", "scheduling"}
)


class _RejectedMessage(Exception):
    """Raised when an outgoing message violates the default-deny schema."""

    def __init__(self, reason: str, *, code: int = _WS_CLOSE_POLICY) -> None:
        super().__init__(reason)
        self.reason = reason[:120]
        self.code = code


@dataclass(slots=True)
class LiveModeStats:
    """Thread-safe metadata-only counters for Gemini Live traffic."""

    _lock: threading.Lock | None = None
    last_seen_at: str | None = None
    active_sessions: int = 0
    total_sessions: int = 0
    frames_forwarded: int = 0
    frames_redacted: int = 0
    frames_dropped: int = 0
    frames_superseded: int = 0
    audio_chunks_passed: int = 0
    text_messages_scrubbed: int = 0
    rejected_messages: int = 0

    def __post_init__(self) -> None:
        self._lock = threading.Lock()

    def _touch(self) -> None:
        self.last_seen_at = datetime.now(UTC).isoformat()

    def session_started(self) -> None:
        assert self._lock is not None
        with self._lock:
            self.active_sessions += 1
            self.total_sessions += 1
            self._touch()

    def session_ended(self) -> None:
        assert self._lock is not None
        with self._lock:
            self.active_sessions = max(0, self.active_sessions - 1)
            self._touch()

    def record_frame(self, *, redacted: bool) -> None:
        assert self._lock is not None
        with self._lock:
            self.frames_forwarded += 1
            if redacted:
                self.frames_redacted += 1
            self._touch()

    def record_frame_dropped(self) -> None:
        assert self._lock is not None
        with self._lock:
            self.frames_dropped += 1
            self._touch()

    def record_frame_superseded(self) -> None:
        assert self._lock is not None
        with self._lock:
            self.frames_superseded += 1

    def record_audio_chunk(self) -> None:
        assert self._lock is not None
        with self._lock:
            self.audio_chunks_passed += 1
            self._touch()

    def record_text_scrubbed(self) -> None:
        assert self._lock is not None
        with self._lock:
            self.text_messages_scrubbed += 1
            self._touch()

    def record_rejected(self) -> None:
        assert self._lock is not None
        with self._lock:
            self.rejected_messages += 1
            self._touch()

    def snapshot(self) -> dict[str, Any]:
        assert self._lock is not None
        with self._lock:
            return {
                "last_seen_at": self.last_seen_at,
                "active_sessions": self.active_sessions,
                "total_sessions": self.total_sessions,
                "frames_forwarded": self.frames_forwarded,
                "frames_redacted": self.frames_redacted,
                "frames_dropped": self.frames_dropped,
                "frames_superseded": self.frames_superseded,
                "audio_chunks_passed": self.audio_chunks_passed,
                "text_messages_scrubbed": self.text_messages_scrubbed,
                "rejected_messages": self.rejected_messages,
            }


def build_upstream_ws_url(base_url: str, path: str, query: str = "") -> str:
    """Convert an HTTP(S) Gemini base URL into a WS(S) BidiGenerateContent URL."""
    parts = urlsplit(base_url)
    scheme = parts.scheme.lower()
    if scheme == "https":
        ws_scheme = "wss"
    elif scheme == "http":
        ws_scheme = "ws"
    elif scheme in {"ws", "wss"}:
        ws_scheme = scheme
    else:
        raise ValueError(f"Unsupported Gemini upstream scheme: {parts.scheme}")
    return urlunsplit((ws_scheme, parts.netloc, path, query, ""))


def _check_keys(obj: Any, allowed: frozenset[str], label: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise _RejectedMessage(f"{label} must be an object")
    unknown = set(obj.keys()) - allowed
    if unknown:
        first = sorted(unknown)[0]
        raise _RejectedMessage(f"Unsupported {label} field: {first}")
    return obj


def _check_blob(obj: Any, label: str, *, require_prefix: str | None = None) -> dict[str, Any]:
    blob = _check_keys(obj, _ALLOWED_BLOB_KEYS, label)
    mime = blob.get("mimeType")
    data = blob.get("data")
    if not isinstance(mime, str) or not isinstance(data, str):
        raise _RejectedMessage(f"{label} must contain string mimeType and data")
    if require_prefix is not None and not mime.lower().startswith(require_prefix):
        raise _RejectedMessage(f"Unsupported {label} mimeType")
    return blob


def _safe_close_code(code: int | None) -> int:
    """Return a WebSocket close code valid to send on the wire (RFC 6455)."""
    if code is None:
        return 1000
    if code in {1004, 1005, 1006, 1015}:
        return 1000
    if 1000 <= code <= 4999:
        return code
    return 1000


class _LatestFrameSlot:
    """Single-slot mailbox keeping only the newest waiting live video frame."""

    def __init__(self, stats: LiveModeStats) -> None:
        self._stats = stats
        self._item: dict[str, Any] | None = None
        self._ready = asyncio.Event()
        self._closed = False

    def put(self, blob: dict[str, Any]) -> None:
        if self._item is not None:
            self._stats.record_frame_superseded()
        self._item = blob
        self._ready.set()

    def close(self) -> None:
        self._closed = True
        self._ready.set()

    async def get(self) -> dict[str, Any] | None:
        while True:
            await self._ready.wait()
            if self._item is not None:
                item = self._item
                self._item = None
                self._ready.clear()
                return item
            if self._closed:
                return None
            self._ready.clear()


class GeminiLiveProxy:
    """Proxies Gemini Live BidiGenerateContent WebSockets with explicit redaction."""

    def __init__(
        self,
        *,
        gemini_base_url: str,
        text_scrubber: TextScrubber | None = None,
        image_redactor: ImageRedactor | None = None,
        audit_logger: AuditLogger | None = None,
        text_enabled: bool = True,
        image_enabled: bool = True,
        on_error: str = "block",
        stats: LiveModeStats | None = None,
        upstream_connector: Callable[..., Any] | None = None,
        runtime_policy: RuntimePolicy | None = None,
    ) -> None:
        self.gemini_base_url = gemini_base_url
        self.text_scrubber = text_scrubber
        self.image_redactor = image_redactor
        self.audit_logger = audit_logger
        self.text_enabled = text_enabled
        self.image_enabled = image_enabled
        self.on_error = on_error
        self.stats = stats or LiveModeStats()
        self._upstream_connector = upstream_connector or websockets.connect
        self.runtime_policy = runtime_policy

    def _should_bypass(self) -> bool:
        return self.runtime_policy is not None and self.runtime_policy.should_bypass(
            allow_next_request=False
        )

    def _scrub_text(
        self, text: str, *, model: str, events: list[AuditEvent], bypass: bool = False
    ) -> str:
        if bypass or not self.text_enabled or self.text_scrubber is None or not text:
            return text
        res = self.text_scrubber.scrub(text)
        counts: dict[tuple[str, bool], int] = {}
        for finding, seen in zip(res.findings, res.repeated, strict=True):
            key = (finding.category, seen)
            counts[key] = counts.get(key, 0) + 1
        for (category, seen), count in counts.items():
            events.append(
                AuditEvent(GEMINI_LIVE_WS_PATH, model, "text", category, count, 0.0, seen)
            )
        if res.findings:
            self.stats.record_text_scrubbed()
        return res.text

    def _redact_named_value(
        self, value: str, *, model: str, events: list[AuditEvent]
    ) -> str:
        assert self.text_scrubber is not None
        placeholder, seen = self.text_scrubber.redact_value(value, "GENERIC_SECRET")
        events.append(
            AuditEvent(GEMINI_LIVE_WS_PATH, model, "text", "GENERIC_SECRET", 1, 0.0, seen)
        )
        self.stats.record_text_scrubbed()
        return placeholder

    def _scrub_json_strings(
        self, value: Any, *, model: str, events: list[AuditEvent], bypass: bool = False
    ) -> Any:
        if bypass:
            return value
        if isinstance(value, str):
            return self._scrub_text(value, model=model, events=events)
        if isinstance(value, list):
            return [self._scrub_json_strings(item, model=model, events=events) for item in value]
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for k, v in value.items():
                if (
                    isinstance(v, str)
                    and self.text_enabled
                    and self.text_scrubber is not None
                    and is_sensitive_key(k)
                    and is_secret_value(k, v)
                ):
                    out[k] = self._redact_named_value(v, model=model, events=events)
                else:
                    out[k] = self._scrub_json_strings(v, model=model, events=events)
            return out
        return value

    def _record_image_boxes(
        self,
        boxes: list[RedactedBox],
        *,
        model: str,
        latency_ms: float,
        cache_hit: bool,
        events: list[AuditEvent],
    ) -> None:
        for box in boxes:
            events.append(
                AuditEvent(
                    endpoint=GEMINI_LIVE_WS_PATH,
                    model=model,
                    media_type="image",
                    category=box.category,
                    count=1,
                    latency_ms=latency_ms,
                    cache_hit=cache_hit,
                    bbox=box.bbox,
                )
            )

    def _redact_image_blob(
        self,
        blob: dict[str, Any],
        *,
        model: str,
        events: list[AuditEvent],
        bypass: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        if bypass or not self.image_enabled:
            return blob, False
        if self.image_redactor is None:
            if self.on_error == "passthrough":
                return blob, False
            raise RedactionError("No OCR backend available to redact image")
        new_b64, res = self.image_redactor.redact_base64(
            blob["data"], media_type_hint=blob["mimeType"]
        )
        self._record_image_boxes(
            res.boxes,
            model=model,
            latency_ms=res.latency_ms,
            cache_hit=res.cache_hit,
            events=events,
        )
        return {"mimeType": res.media_type, "data": new_b64}, bool(res.boxes)

    async def _flush_audit(self, events: list[AuditEvent]) -> None:
        if self.audit_logger is None or not events:
            return
        try:
            await asyncio.to_thread(self.audit_logger.record_events, events)
        except Exception as exc:
            logger.error("Audit write failed on Gemini Live (%s)", type(exc).__name__)

    def _handle_setup(
        self, raw: Any, *, model: str, events: list[AuditEvent], bypass: bool = False
    ) -> tuple[dict[str, Any], str]:
        setup = _check_keys(raw, _ALLOWED_SETUP_KEYS, "setup")
        out = dict(setup)
        if isinstance(setup.get("model"), str):
            model = setup["model"]
        sys_inst = setup.get("systemInstruction")
        if isinstance(sys_inst, str):
            out["systemInstruction"] = self._scrub_text(
                sys_inst, model=model, events=events, bypass=bypass
            )
        elif isinstance(sys_inst, dict):
            inst = dict(sys_inst)
            parts = inst.get("parts")
            if isinstance(parts, list):
                new_parts = []
                for part in parts:
                    p = _check_keys(part, frozenset({"text"}), "systemInstruction.parts")
                    text = p.get("text")
                    if not isinstance(text, str):
                        raise _RejectedMessage("systemInstruction part text must be a string")
                    new_parts.append(
                        {
                            "text": self._scrub_text(
                                text, model=model, events=events, bypass=bypass
                            )
                        }
                    )
                inst["parts"] = new_parts
            elif parts is not None:
                raise _RejectedMessage("systemInstruction.parts must be a list")
            out["systemInstruction"] = inst
        elif sys_inst is not None:
            raise _RejectedMessage("Unsupported systemInstruction type")
        return {"setup": out}, model

    def _handle_client_content(
        self, raw: Any, *, model: str, events: list[AuditEvent], bypass: bool = False
    ) -> dict[str, Any]:
        content = _check_keys(raw, _ALLOWED_CLIENT_CONTENT_KEYS, "clientContent")
        out: dict[str, Any] = {}
        if "turnComplete" in content:
            if not isinstance(content["turnComplete"], bool):
                raise _RejectedMessage("clientContent.turnComplete must be a bool")
            out["turnComplete"] = content["turnComplete"]
        turns = content.get("turns")
        if turns is not None:
            if not isinstance(turns, list):
                raise _RejectedMessage("clientContent.turns must be a list")
            new_turns = []
            for turn in turns:
                t = _check_keys(turn, _ALLOWED_TURN_KEYS, "clientContent.turn")
                new_turn: dict[str, Any] = {}
                if "role" in t:
                    if not isinstance(t["role"], str):
                        raise _RejectedMessage("clientContent.turn.role must be a string")
                    new_turn["role"] = t["role"]
                parts = t.get("parts")
                if not isinstance(parts, list):
                    raise _RejectedMessage("clientContent.turn.parts must be a list")
                new_parts = []
                for part in parts:
                    p = _check_keys(part, _ALLOWED_PART_KEYS, "clientContent.part")
                    if "text" in p and "inlineData" in p:
                        raise _RejectedMessage(
                            "clientContent.part must not mix text and inlineData"
                        )
                    if "text" in p:
                        if not isinstance(p["text"], str):
                            raise _RejectedMessage("clientContent.part.text must be a string")
                        new_parts.append(
                            {
                                "text": self._scrub_text(
                                    p["text"], model=model, events=events, bypass=bypass
                                )
                            }
                        )
                    elif "inlineData" in p:
                        blob = _check_blob(
                            p["inlineData"],
                            "clientContent.inlineData",
                            require_prefix="image/",
                        )
                        try:
                            redacted_blob, _ = self._redact_image_blob(
                                blob, model=model, events=events, bypass=bypass
                            )
                        except RedactionError as exc:
                            raise _RejectedMessage(
                                "clientContent image redaction failed",
                                code=_WS_CLOSE_INTERNAL,
                            ) from exc
                        new_parts.append({"inlineData": redacted_blob})
                    else:
                        raise _RejectedMessage("Empty clientContent.part")
                new_turn["parts"] = new_parts
                new_turns.append(new_turn)
            out["turns"] = new_turns
        return {"clientContent": out}

    def _handle_tool_response(
        self, raw: Any, *, model: str, events: list[AuditEvent], bypass: bool = False
    ) -> dict[str, Any]:
        tool_resp = _check_keys(raw, _ALLOWED_TOOL_RESPONSE_KEYS, "toolResponse")
        responses = tool_resp.get("functionResponses")
        if not isinstance(responses, list):
            raise _RejectedMessage("toolResponse.functionResponses must be a list")
        new_responses = []
        for item in responses:
            fr = _check_keys(item, _ALLOWED_FUNCTION_RESPONSE_KEYS, "functionResponse")
            new_fr = dict(fr)
            if "response" in fr:
                new_fr["response"] = self._scrub_json_strings(
                    fr["response"], model=model, events=events, bypass=bypass
                )
            new_responses.append(new_fr)
        return {"toolResponse": {"functionResponses": new_responses}}

    async def handle_websocket(self, websocket: WebSocket) -> None:
        """Accept a client Live WebSocket and proxy it to the configured Gemini upstream."""
        await websocket.accept()

        api_key = websocket.headers.get("x-goog-api-key")
        upstream_headers: dict[str, str] = {}
        if api_key:
            upstream_headers["x-goog-api-key"] = api_key

        upstream_url = build_upstream_ws_url(
            self.gemini_base_url,
            websocket.url.path,
            websocket.url.query,
        )

        self.stats.session_started()
        logger.info("Gemini Live session opened")

        try:
            async with self._upstream_connector(
                upstream_url,
                additional_headers=upstream_headers or None,
                max_size=_UPSTREAM_MAX_MESSAGE_BYTES,
            ) as upstream:
                await self._run_bridge(websocket, upstream)
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd is not None else 1000
            reason = exc.rcvd.reason if exc.rcvd is not None else ""
            await self._safe_client_close(websocket, code, reason)
        except _RejectedMessage as exc:
            self.stats.record_rejected()
            logger.warning("Gemini Live closed by policy (%s)", exc.reason)
            await self._safe_client_close(websocket, exc.code, exc.reason)
        except OSError as exc:
            logger.error("Gemini Live upstream connection failed (%s)", type(exc).__name__)
            await self._safe_client_close(websocket, _WS_CLOSE_INTERNAL, "Upstream unavailable")
        except Exception as exc:
            logger.error("Gemini Live proxy error (%s)", type(exc).__name__)
            await self._safe_client_close(websocket, _WS_CLOSE_INTERNAL, "Proxy error")
        finally:
            self.stats.session_ended()
            logger.info("Gemini Live session closed")

    async def _safe_client_close(self, websocket: WebSocket, code: int | None, reason: str) -> None:
        try:
            await websocket.close(code=_safe_close_code(code), reason=reason[:120])
        except Exception:
            pass

    async def _run_bridge(self, client: WebSocket, upstream: Any) -> None:
        send_lock = asyncio.Lock()
        frame_slot = _LatestFrameSlot(self.stats)
        model_ref = ["unknown"]
        fatal: list[_RejectedMessage] = []

        async def _send_upstream(payload: str | bytes) -> None:
            async with send_lock:
                await upstream.send(payload)

        async def _frame_lane() -> None:
            while True:
                blob = await frame_slot.get()
                if blob is None:
                    return
                events: list[AuditEvent] = []
                bypass = self._should_bypass()
                if bypass:
                    logger.warning("Bypassed live video frame (runtime policy paused)")
                    redacted_blob, was_redacted = blob, False
                else:
                    try:
                        redacted_blob, was_redacted = await asyncio.to_thread(
                            self._redact_image_blob,
                            blob,
                            model=model_ref[0],
                            events=events,
                        )
                    except RedactionError as exc:
                        self.stats.record_frame_dropped()
                        logger.warning("Dropped live video frame (%s)", type(exc).__name__)
                        continue
                await _send_upstream(json.dumps({"realtimeInput": {"video": redacted_blob}}))
                self.stats.record_frame(redacted=was_redacted)
                await self._flush_audit(events)

        async def _client_to_upstream() -> None:
            while True:
                try:
                    message = await client.receive()
                except WebSocketDisconnect:
                    return
                if message.get("type") == "websocket.disconnect":
                    return
                raw_text = message.get("text")
                raw_bytes = message.get("bytes")
                if raw_text is None:
                    if raw_bytes is None:
                        continue
                    try:
                        raw_text = raw_bytes.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise _RejectedMessage("Invalid UTF-8 message") from exc
                try:
                    payload = json.loads(raw_text)
                except ValueError as exc:
                    raise _RejectedMessage("Message must be valid JSON") from exc

                if not isinstance(payload, dict) or len(payload) != 1:
                    raise _RejectedMessage("Message must have exactly one top-level field")

                (key, value) = next(iter(payload.items()))
                if key not in _ALLOWED_TOP_LEVEL_KEYS:
                    raise _RejectedMessage(f"Unsupported message type: {key}")

                events: list[AuditEvent] = []
                if key == "setup":
                    bypass = self._should_bypass()
                    processed, new_model = self._handle_setup(
                        value, model=model_ref[0], events=events, bypass=bypass
                    )
                    model_ref[0] = new_model
                    await _send_upstream(json.dumps(processed))
                    await self._flush_audit(events)
                elif key == "realtimeInput":
                    rt = _check_keys(value, _ALLOWED_REALTIME_KEYS, "realtimeInput")
                    if not rt:
                        raise _RejectedMessage("Empty realtimeInput message")
                    for rt_key, rt_val in rt.items():
                        if rt_key == "video":
                            blob = _check_blob(
                                rt_val, "realtimeInput.video", require_prefix="image/"
                            )
                            frame_slot.put(blob)
                        elif rt_key == "text":
                            if not isinstance(rt_val, str):
                                raise _RejectedMessage("realtimeInput.text must be a string")
                            scrubbed = self._scrub_text(
                                rt_val,
                                model=model_ref[0],
                                events=events,
                                bypass=self._should_bypass(),
                            )
                            await _send_upstream(json.dumps({"realtimeInput": {"text": scrubbed}}))
                            await self._flush_audit(events)
                            events = []
                        elif rt_key == "audio":
                            blob = _check_blob(rt_val, "realtimeInput.audio")
                            self.stats.record_audio_chunk()
                            await _send_upstream(json.dumps({"realtimeInput": {"audio": blob}}))
                        elif rt_key == "audioStreamEnd":
                            if not isinstance(rt_val, bool):
                                raise _RejectedMessage(
                                    "realtimeInput.audioStreamEnd must be a bool"
                                )
                            await _send_upstream(
                                json.dumps({"realtimeInput": {"audioStreamEnd": rt_val}})
                            )
                        elif rt_key in {"activityStart", "activityEnd"}:
                            if not isinstance(rt_val, dict):
                                raise _RejectedMessage(
                                    f"realtimeInput.{rt_key} must be an object"
                                )
                            await _send_upstream(json.dumps({"realtimeInput": {rt_key: rt_val}}))
                elif key == "clientContent":
                    # Process whole and in order; image redaction failure raises _RejectedMessage.
                    bypass = self._should_bypass()
                    processed = await asyncio.to_thread(
                        self._handle_client_content,
                        value,
                        model=model_ref[0],
                        events=events,
                        bypass=bypass,
                    )
                    await _send_upstream(json.dumps(processed))
                    await self._flush_audit(events)
                elif key == "toolResponse":
                    bypass = self._should_bypass()
                    processed = self._handle_tool_response(
                        value, model=model_ref[0], events=events, bypass=bypass
                    )
                    await _send_upstream(json.dumps(processed))
                    await self._flush_audit(events)

        async def _upstream_to_client() -> None:
            async for reply in upstream:
                if isinstance(reply, bytes):
                    await client.send_bytes(reply)
                else:
                    await client.send_text(reply)

        tasks = [
            asyncio.create_task(_client_to_upstream(), name="gemini-live-c2u"),
            asyncio.create_task(_upstream_to_client(), name="gemini-live-u2c"),
            asyncio.create_task(_frame_lane(), name="gemini-live-frames"),
        ]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            frame_slot.close()
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if isinstance(exc, _RejectedMessage):
                    fatal.append(exc)
                elif exc is not None:
                    raise exc
            await asyncio.gather(*pending, return_exceptions=True)
        finally:
            frame_slot.close()
            for task in tasks:
                if not task.done():
                    task.cancel()
        if fatal:
            raise fatal[0]
