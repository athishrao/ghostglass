"""Tests for CP5 payload walker covering OpenAI chat/responses and Anthropic messages."""

from __future__ import annotations

import base64
import io

import pytest
from PIL import Image

from ghostglass.detector import SecretDetector
from ghostglass.image_redactor import ImageRedactor, RedactionError
from ghostglass.ocr.base import NormalizedBBox, OCRLine, OCRResult
from ghostglass.payload_walker import PayloadWalker
from ghostglass.text_scrubber import TextScrubber


class _StubOCR:
    def __init__(self, text: str) -> None:
        self._text = text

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
                    text=self._text,
                    confidence=0.99,
                    bbox=NormalizedBBox(x=0.1, y=0.7, width=0.6, height=0.1),
                )
            ],
            latency_ms=5.0,
        )

    def close(self) -> None:
        pass


def _png_b64(w: int = 320, h: int = 200) -> str:
    img = Image.new("RGB", (w, h), (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _make_walker(ocr_text: str, remote_policy: str = "block") -> PayloadWalker:
    detector = SecretDetector()
    return PayloadWalker(
        text_scrubber=TextScrubber(detector),
        image_redactor=ImageRedactor(_StubOCR(ocr_text), detector),
        remote_image_policy=remote_policy,  # type: ignore[arg-type]
    )


def test_openai_chat_completions_and_tool_image() -> None:
    secret = "AKIA" + "IOSFODNN7EXAMPLE"
    walker = _make_walker(f"AWS={secret}")
    img_b64 = _png_b64()
    payload = {
        "model": "gpt-4o",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"My key is {secret}"},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                    },
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "content": f"stdout: {secret}",
            },
        ],
    }

    res = walker.process("/v1/chat/completions", payload)
    user_text = res.payload["messages"][0]["content"][0]["text"]
    tool_text = res.payload["messages"][1]["content"]
    assert secret not in user_text
    assert secret not in tool_text
    assert res.payload["messages"][0]["content"][1]["image_url"]["url"] != (
        f"data:image/png;base64,{img_b64}"
    )
    assert any(e.media_type == "image" and e.category == "AWS_KEY" for e in res.events)


def test_openai_responses_input_image() -> None:
    secret = "ops@example.com"
    walker = _make_walker(secret)
    img_b64 = _png_b64()
    payload = {
        "model": "computer-use-preview",
        "instructions": f"Contact {secret}",
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Check this"},
                    {"type": "input_image", "image_url": f"data:image/png;base64,{img_b64}"},
                ],
            }
        ],
    }
    res = walker.process("/v1/responses", payload)
    assert secret not in res.payload["instructions"]
    assert res.payload["input"][0]["content"][1]["image_url"] != (
        f"data:image/png;base64,{img_b64}"
    )


def test_anthropic_messages_nested_tool_result_image() -> None:
    secret = "ghp_" + "AbCdEfGhIjKlMnOpQrStUvWxYz1234567890"
    walker = _make_walker(secret)
    img_b64 = _png_b64()
    payload = {
        "model": "claude-sonnet-4-20250514",
        "system": f"Token: {secret}",
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": [
                            {"type": "text", "text": f"Captured {secret}"},
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/png",
                                    "data": img_b64,
                                },
                            },
                        ],
                    }
                ],
            }
        ],
    }
    res = walker.process("/v1/messages", payload)
    assert secret not in res.payload["system"]
    tool_content = res.payload["messages"][0]["content"][0]["content"]
    assert secret not in tool_content[0]["text"]
    assert tool_content[1]["source"]["data"] != img_b64


def test_remote_image_url_blocked_by_default() -> None:
    walker = _make_walker("clean", remote_policy="block")
    payload = {
        "model": "gpt-4o",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": "https://example.com/screen.png"}}
                ],
            }
        ],
    }
    with pytest.raises(RedactionError):
        walker.process("/v1/chat/completions", payload)


def test_responses_computer_call_output_screenshot_is_redacted() -> None:
    walker = _make_walker("AKIA" + "IOSFODNN7EXAMPLE")
    url = f"data:image/png;base64,{_png_b64()}"
    payload = {
        "input": [
            {
                "type": "computer_call_output",
                "call_id": "c1",
                "output": {"type": "computer_screenshot", "image_url": url},
            }
        ]
    }
    res = walker.process("/v1/responses", payload)
    assert res.payload["input"][0]["output"]["image_url"] != url


_AWS = "AKIA" + "IOSFODNN7EXAMPLE"


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/v1/responses", {"input": [{"type": "function_call", "arguments": f'{{"k":"{_AWS}"}}'}]}),
        (
            "/v1/responses",
            {"input": [{"role": "assistant", "content": [{"type": "output_text", "text": _AWS}]}]},
        ),
        (
            "/v1/chat/completions",
            {"messages": [{"tool_calls": [{"function": {"arguments": _AWS}}]}]},
        ),
        (
            "/v1/messages",
            {"messages": [{"content": [{"type": "tool_use", "input": {"cmd": [_AWS]}}]}]},
        ),
        (
            "/v1/messages",
            {
                "messages": [
                    {"content": [{"type": "document", "source": {"type": "text", "data": _AWS}}]}
                ]
            },
        ),
        ("/v1/messages", {"messages": [{"content": [{"type": "future_block", "body": _AWS}]}]}),
    ],
)
def test_secret_is_redacted_from_every_text_field(path: str, payload: dict) -> None:
    res = _make_walker("clean").process(path, payload)
    assert _AWS not in str(res.payload)


def test_opaque_fields_are_left_untouched() -> None:
    thinking = {"type": "thinking", "thinking": f"saw {_AWS}", "signature": "sig"}
    payload = {"messages": [{"role": "assistant", "content": [thinking]}]}
    res = _make_walker("clean").process("/v1/messages", payload)
    assert res.payload == payload


def _image_url_payload(url: str) -> dict:
    return {"messages": [{"content": [{"type": "image_url", "image_url": {"url": url}}]}]}


@pytest.mark.parametrize(
    "prefix", ["data:image/png;name=a.png;base64,", "DATA:image/png;base64,", "data:;base64,"]
)
def test_unusual_data_uris_are_still_redacted(prefix: str) -> None:
    url = prefix + _png_b64()
    res = _make_walker(_AWS).process("/v1/chat/completions", _image_url_payload(url))
    assert res.payload["messages"][0]["content"][0]["image_url"]["url"] != url


@pytest.mark.parametrize(
    "url", ["HTTPS://example.com/a.png", "file:///tmp/a.png", "data:image/png,raw"]
)
def test_image_urls_that_cannot_be_inspected_are_blocked(url: str) -> None:
    with pytest.raises(RedactionError):
        _make_walker("clean").process("/v1/chat/completions", _image_url_payload(url))


@pytest.mark.parametrize(
    "block",
    [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "aGk="}},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,aGk="}},
    ],
)
def test_images_are_blocked_when_there_is_no_ocr_backend(block: dict) -> None:
    walker = PayloadWalker(text_scrubber=TextScrubber(SecretDetector()), image_redactor=None)
    with pytest.raises(RedactionError):
        walker.process("/v1/messages", {"messages": [{"content": [block]}]})


@pytest.mark.parametrize(
    "block",
    [
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                        "data": "aGk="}},
        {"type": "input_file", "file_data": "data:application/pdf;base64,aGk="},
        {"type": "input_audio", "input_audio": {"data": "aGk=", "format": "wav"}},
    ],
)
def test_content_that_cannot_be_inspected_is_blocked(block: dict) -> None:
    with pytest.raises(RedactionError):
        _make_walker("clean").process("/v1/messages", {"messages": [{"content": [block]}]})


def test_sensitive_keys_in_structured_values_are_redacted() -> None:
    block = {"type": "tool_use", "input": {"user": "bo", "password": "hunter2hunter2"}}
    schema = {"input_schema": {"properties": {"password": {"type": "string"}}}}
    res = _make_walker("clean").process(
        "/v1/messages", {"tools": [schema], "messages": [{"content": [block]}]}
    )
    assert "hunter2hunter2" not in str(res.payload)
    assert res.payload["tools"] == [schema]
    assert res.payload["messages"][0]["content"][0]["input"]["user"] == "bo"
