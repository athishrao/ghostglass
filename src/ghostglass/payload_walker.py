"""Traverse and redact OpenAI & Anthropic API payloads including nested tool images."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

from ghostglass.detector import is_secret_value, is_sensitive_key
from ghostglass.image_redactor import ImageRedactor, RedactedBox, RedactionError
from ghostglass.text_scrubber import TextScrubber

# Protocol identifiers and provider-signed blobs, never user content.
_OPAQUE_KEYS = frozenset(
    {"type", "role", "id", "call_id", "tool_use_id", "tool_call_id", "model", "signature",
     "encrypted_content"}
)


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """Metadata-only redaction event. Never contains raw secrets or image bytes."""

    endpoint: str
    model: str
    media_type: Literal["text", "image"]
    category: str
    count: int
    latency_ms: float
    cache_hit: bool = False
    bbox: tuple[int, int, int, int] | None = None


@dataclass(slots=True)
class WalkResult:
    """Transformed payload paired with metadata-only audit events."""

    payload: dict[str, Any]
    events: list[AuditEvent] = field(default_factory=list)


class PayloadWalker:
    """Redacts text and base64 images across OpenAI chat/responses & Anthropic messages."""

    def __init__(
        self,
        *,
        text_scrubber: TextScrubber | None = None,
        image_redactor: ImageRedactor | None = None,
        text_enabled: bool = True,
        image_enabled: bool = True,
        remote_image_policy: Literal["block", "passthrough"] = "block",
        on_error: Literal["block", "passthrough"] = "block",
    ) -> None:
        self.text_scrubber = text_scrubber
        self.image_redactor = image_redactor
        self.text_enabled = text_enabled
        self.image_enabled = image_enabled
        self.remote_image_policy = remote_image_policy
        self.on_error = on_error

    def _uninspectable(self, reason: str) -> None:
        """Apply the fail-closed policy to content that cannot be scanned."""
        if self.on_error == "block":
            raise RedactionError(reason)

    def _scrub_text(
        self,
        text: str,
        *,
        endpoint: str,
        model: str,
        events: list[AuditEvent],
    ) -> str:
        if not self.text_enabled or self.text_scrubber is None or not text:
            return text
        res = self.text_scrubber.scrub(text)
        if res.findings:
            counts: dict[str, int] = {}
            for finding in res.findings:
                counts[finding.category] = counts.get(finding.category, 0) + 1
            for category, count in counts.items():
                events.append(
                    AuditEvent(
                        endpoint=endpoint,
                        model=model,
                        media_type="text",
                        category=category,
                        count=count,
                        latency_ms=0.0,
                        cache_hit=False,
                    )
                )
        return res.text

    def _record_image_boxes(
        self,
        boxes: list[RedactedBox],
        *,
        endpoint: str,
        model: str,
        latency_ms: float,
        cache_hit: bool,
        events: list[AuditEvent],
    ) -> None:
        for box in boxes:
            events.append(
                AuditEvent(
                    endpoint=endpoint,
                    model=model,
                    media_type="image",
                    category=box.category,
                    count=1,
                    latency_ms=latency_ms,
                    cache_hit=cache_hit,
                    bbox=box.bbox,
                )
            )

    def _redact_image_url_value(
        self,
        url_value: str,
        *,
        endpoint: str,
        model: str,
        events: list[AuditEvent],
    ) -> str:
        if not self.image_enabled:
            return url_value
        scheme = url_value.partition(":")[0].lower()
        if scheme in ("http", "https"):
            if self.remote_image_policy == "block":
                raise RedactionError("Remote image URLs are blocked by policy")
            return url_value
        header, comma, b64_data = url_value.partition(",")
        params = header.partition(":")[2].split(";")
        if scheme != "data" or not comma or params[-1].strip().lower() != "base64":
            self._uninspectable("Unsupported image URL")
            return url_value
        if self.image_redactor is None:
            self._uninspectable("No OCR backend to inspect the image")
            return url_value
        media_type = params[0].strip().lower() if len(params) > 1 else ""
        new_b64, res = self.image_redactor.redact_base64(
            b64_data, media_type_hint=media_type or None
        )
        self._record_image_boxes(
            res.boxes,
            endpoint=endpoint,
            model=model,
            latency_ms=res.latency_ms,
            cache_hit=res.cache_hit,
            events=events,
        )
        return f"data:{res.media_type};base64,{new_b64}"

    def _redact_base64_source(
        self,
        source: dict[str, Any],
        *,
        endpoint: str,
        model: str,
        events: list[AuditEvent],
    ) -> dict[str, Any]:
        if not self.image_enabled:
            return source
        if self.image_redactor is None:
            self._uninspectable("No OCR backend to inspect the image")
            return source
        new_b64, res = self.image_redactor.redact_base64(
            source["data"], media_type_hint=source.get("media_type")
        )
        self._record_image_boxes(
            res.boxes,
            endpoint=endpoint,
            model=model,
            latency_ms=res.latency_ms,
            cache_hit=res.cache_hit,
            events=events,
        )
        return {**source, "data": new_b64, "media_type": res.media_type}

    def _redact_named_value(
        self, value: str, *, endpoint: str, model: str, events: list[AuditEvent]
    ) -> str:
        assert self.text_scrubber is not None
        events.append(AuditEvent(endpoint, model, "text", "GENERIC_SECRET", 1, 0.0))
        return self.text_scrubber.redact_value(value, "GENERIC_SECRET")

    def _walk_json_string(self, value: str, **ctx: Any) -> str:
        """Scrub a JSON-encoded argument string without breaking its syntax."""
        try:
            parsed = json.loads(value)
        except ValueError:
            return self._scrub_text(value, **ctx)
        if not isinstance(parsed, (dict, list)):
            return self._scrub_text(value, **ctx)
        walked = self._walk(parsed, **ctx)
        return value if walked == parsed else json.dumps(walked)

    def _walk(self, node: Any, **ctx: Any) -> Any:
        """Recursively redact every string and image, including in unknown block types."""
        if isinstance(node, str):
            if node[:11].lower() == "data:image/":
                return self._redact_image_url_value(node, **ctx)
            return self._scrub_text(node, **ctx)
        if isinstance(node, list):
            return [self._walk(item, **ctx) for item in node]
        if not isinstance(node, dict):
            return node

        kind = node.get("type")
        # Signed by the model provider: editing them makes the upstream reject the request.
        if kind in ("thinking", "redacted_thinking"):
            return node

        if "file_data" in node or "file_url" in node or "input_audio" in node:
            self._uninspectable("File and audio attachments cannot be inspected")

        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in _OPAQUE_KEYS and isinstance(value, str):
                out[key] = value
            elif key == "image_url" and isinstance(value, str):
                out[key] = self._redact_image_url_value(value, **ctx)
            elif key == "image_url" and isinstance(value, dict) and "url" in value:
                url = value["url"]
                if isinstance(url, str):
                    url = self._redact_image_url_value(url, **ctx)
                out[key] = {**value, "url": url}
            elif key == "source" and isinstance(value, dict) and value.get("type") == "base64":
                if kind == "image" and isinstance(value.get("data"), str):
                    out[key] = self._redact_base64_source(value, **ctx)
                else:
                    self._uninspectable("Only base64 images can be inspected")
                    out[key] = value
            elif key in ("file_data", "input_audio"):
                out[key] = value
            elif key == "source" and isinstance(value, dict) and value.get("type") == "url":
                url = value.get("url")
                if isinstance(url, str):
                    url = self._redact_image_url_value(url, **ctx)
                out[key] = {**value, "url": url}
            elif (
                isinstance(value, str)
                and self.text_enabled
                and self.text_scrubber is not None
                and is_sensitive_key(key)
                and is_secret_value(key, value)
            ):
                out[key] = self._redact_named_value(value, **ctx)
            elif key == "arguments" and isinstance(value, str):
                out[key] = self._walk_json_string(value, **ctx)
            else:
                out[key] = self._walk(value, **ctx)
        return out

    def process(self, path: str, payload: dict[str, Any]) -> WalkResult:
        """Return a redacted copy of payload along with metadata-only audit events."""
        events: list[AuditEvent] = []
        model = str(payload.get("model", "unknown"))
        out = self._walk(payload, endpoint=path, model=model, events=events)
        return WalkResult(payload=out, events=events)
