"""Traverse and redact OpenAI & Anthropic API payloads including nested tool images."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from ghostglass.image_redactor import ImageRedactor, RedactedBox, RedactionError
from ghostglass.text_scrubber import TextScrubber

_DATA_URI_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.DOTALL)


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
    ) -> None:
        self.text_scrubber = text_scrubber
        self.image_redactor = image_redactor
        self.text_enabled = text_enabled
        self.image_enabled = image_enabled
        self.remote_image_policy = remote_image_policy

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
        if not self.image_enabled or self.image_redactor is None:
            return url_value
        match = _DATA_URI_RE.match(url_value)
        if not match:
            if url_value.startswith(("http://", "https://")):
                if self.remote_image_policy == "block":
                    raise RedactionError("Remote image URLs are blocked by policy")
                return url_value
            return url_value
        media_type, b64_data = match.group(1), match.group(2)
        new_b64, res = self.image_redactor.redact_base64(b64_data, media_type_hint=media_type)
        self._record_image_boxes(
            res.boxes,
            endpoint=endpoint,
            model=model,
            latency_ms=res.latency_ms,
            cache_hit=res.cache_hit,
            events=events,
        )
        return f"data:{res.media_type};base64,{new_b64}"

    def _walk_openai_content(
        self,
        content: Any,
        *,
        endpoint: str,
        model: str,
        events: list[AuditEvent],
    ) -> Any:
        if isinstance(content, str):
            return self._scrub_text(content, endpoint=endpoint, model=model, events=events)
        if not isinstance(content, list):
            return content

        out: list[Any] = []
        for part in content:
            if not isinstance(part, dict):
                out.append(part)
                continue
            ptype = part.get("type")
            if ptype in {"text", "input_text"} and isinstance(part.get("text"), str):
                part = dict(part)
                part["text"] = self._scrub_text(
                    part["text"], endpoint=endpoint, model=model, events=events
                )
            elif ptype in {"image_url", "input_image"}:
                part = dict(part)
                img_field = part.get("image_url")
                if isinstance(img_field, str):
                    part["image_url"] = self._redact_image_url_value(
                        img_field, endpoint=endpoint, model=model, events=events
                    )
                elif isinstance(img_field, dict) and isinstance(img_field.get("url"), str):
                    img_dict = dict(img_field)
                    img_dict["url"] = self._redact_image_url_value(
                        img_dict["url"], endpoint=endpoint, model=model, events=events
                    )
                    part["image_url"] = img_dict
            out.append(part)
        return out

    def _walk_anthropic_blocks(
        self,
        content: Any,
        *,
        endpoint: str,
        model: str,
        events: list[AuditEvent],
    ) -> Any:
        if isinstance(content, str):
            return self._scrub_text(content, endpoint=endpoint, model=model, events=events)
        if not isinstance(content, list):
            return content

        out: list[Any] = []
        for block in content:
            if not isinstance(block, dict):
                out.append(block)
                continue
            btype = block.get("type")
            if btype == "text" and isinstance(block.get("text"), str):
                block = dict(block)
                block["text"] = self._scrub_text(
                    block["text"], endpoint=endpoint, model=model, events=events
                )
            elif btype == "image" and isinstance(block.get("source"), dict):
                source = dict(block["source"])
                if source.get("type") == "base64" and isinstance(source.get("data"), str):
                    if self.image_enabled and self.image_redactor is not None:
                        new_b64, res = self.image_redactor.redact_base64(
                            source["data"],
                            media_type_hint=source.get("media_type"),
                        )
                        source["data"] = new_b64
                        source["media_type"] = res.media_type
                        self._record_image_boxes(
                            res.boxes,
                            endpoint=endpoint,
                            model=model,
                            latency_ms=res.latency_ms,
                            cache_hit=res.cache_hit,
                            events=events,
                        )
                elif source.get("type") == "url" and isinstance(source.get("url"), str):
                    source["url"] = self._redact_image_url_value(
                        source["url"], endpoint=endpoint, model=model, events=events
                    )
                block = dict(block)
                block["source"] = source
            elif btype == "tool_result" and "content" in block:
                block = dict(block)
                block["content"] = self._walk_anthropic_blocks(
                    block["content"], endpoint=endpoint, model=model, events=events
                )
            out.append(block)
        return out

    def process(self, path: str, payload: dict[str, Any]) -> WalkResult:
        """Return a redacted deep copy of payload along with metadata-only audit events."""
        out = copy.deepcopy(payload)
        model = str(out.get("model", "unknown"))
        events: list[AuditEvent] = []

        if path == "/v1/chat/completions":
            messages = out.get("messages")
            if isinstance(messages, list):
                for msg in messages:
                    if isinstance(msg, dict) and "content" in msg:
                        msg["content"] = self._walk_openai_content(
                            msg["content"], endpoint=path, model=model, events=events
                        )
        elif path == "/v1/responses":
            if isinstance(out.get("instructions"), str):
                out["instructions"] = self._scrub_text(
                    out["instructions"], endpoint=path, model=model, events=events
                )
            inp = out.get("input")
            if isinstance(inp, str):
                out["input"] = self._scrub_text(inp, endpoint=path, model=model, events=events)
            elif isinstance(inp, list):
                for item in inp:
                    if not isinstance(item, dict):
                        continue
                    if "content" in item:
                        item["content"] = self._walk_openai_content(
                            item["content"], endpoint=path, model=model, events=events
                        )
                    output = item.get("output")
                    if item.get("type") == "computer_call_output" and isinstance(output, dict):
                        if isinstance(output.get("image_url"), str):
                            output["image_url"] = self._redact_image_url_value(
                                output["image_url"], endpoint=path, model=model, events=events
                            )
                    if item.get("type") == "function_call_output" and "output" in item:
                        item["output"] = self._walk_openai_content(
                            item["output"], endpoint=path, model=model, events=events
                        )
        elif path == "/v1/messages":
            if "system" in out:
                out["system"] = self._walk_anthropic_blocks(
                    out["system"], endpoint=path, model=model, events=events
                )
            messages = out.get("messages")
            if isinstance(messages, list):
                for msg in messages:
                    if isinstance(msg, dict) and "content" in msg:
                        msg["content"] = self._walk_anthropic_blocks(
                            msg["content"], endpoint=path, model=model, events=events
                        )

        return WalkResult(payload=out, events=events)
