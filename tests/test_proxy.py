"""Tests for CP1 proxy skeleton, routing, headers, SSE streaming, and config."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from ghostglass.config import GhostGlassConfig, load_config
from ghostglass.proxy import create_app


class _SSEStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk


def _make_config(
    *,
    openai: str = "https://mock-openai.local",
    anthropic: str = "https://mock-anthropic.local",
    routes: dict[str, str] | None = None,
    on_error: str = "block",
) -> GhostGlassConfig:
    return GhostGlassConfig.model_validate(
        {
            "upstreams": {
                "openai": openai,
                "anthropic": anthropic,
                "routes": routes or {},
            },
            "redaction": {"on_error": on_error},
        }
    )


async def _client_for_app(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )


def test_load_config_defaults_and_yaml(tmp_path: Path) -> None:
    default_cfg = load_config(None)
    assert default_cfg.server.port == 8080
    assert default_cfg.redaction.on_error == "block"

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
server:
  port: 9090
upstreams:
  openai: "http://127.0.0.1:9999/"
  routes:
    "/v1/chat/completions": "http://127.0.0.1:7777/"
redaction:
  on_error: "passthrough"
""",
        encoding="utf-8",
    )
    loaded = load_config(cfg_file)
    assert loaded.server.port == 9090
    assert loaded.upstreams.openai == "http://127.0.0.1:9999"
    assert loaded.upstreams.resolve_base_url("/v1/responses") == "http://127.0.0.1:9999"
    assert loaded.upstreams.resolve_base_url("/v1/chat/completions") == "http://127.0.0.1:7777"
    assert loaded.redaction.on_error == "passthrough"


async def test_health_endpoint() -> None:
    app = create_app(_make_config())
    async with app.router.lifespan_context(app):
        async with await _client_for_app(app) as client:
            resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


async def test_openai_chat_completions_routing_and_headers() -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "chatcmpl-1", "ok": True})

    async def mutate_hook(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert path == "/v1/chat/completions"
        out = dict(payload)
        out["extra_redacted"] = True
        return out

    app = create_app(
        _make_config(),
        process_request=mutate_hook,
        transport=httpx.MockTransport(handler),
    )
    async with app.router.lifespan_context(app):
        async with await _client_for_app(app) as client:
            resp = await client.post(
                "/v1/chat/completions",
                headers={
                    "Authorization": "Bearer sk-test-123",
                    "OpenAI-Organization": "org-1",
                    "Content-Length": "9999",
                },
                json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            )

    assert resp.status_code == 200
    assert resp.json() == {"id": "chatcmpl-1", "ok": True}
    assert captured["url"] == "https://mock-openai.local/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer sk-test-123"
    assert captured["headers"]["openai-organization"] == "org-1"
    assert captured["body"]["extra_redacted"] is True
    assert captured["headers"]["content-length"] != "9999"


async def test_openai_responses_routing() -> None:
    captured_url = ""

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_url
        captured_url = str(request.url)
        return httpx.Response(200, json={"id": "resp-1"})

    app = create_app(_make_config(), transport=httpx.MockTransport(handler))
    async with app.router.lifespan_context(app):
        async with await _client_for_app(app) as client:
            resp = await client.post(
                "/v1/responses",
                headers={"Authorization": "Bearer sk-test"},
                json={"model": "computer-use-preview", "input": []},
            )

    assert resp.status_code == 200
    assert captured_url == "https://mock-openai.local/v1/responses"


async def test_anthropic_messages_routing_and_headers() -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        return httpx.Response(200, json={"id": "msg-1"})

    app = create_app(_make_config(), transport=httpx.MockTransport(handler))
    async with app.router.lifespan_context(app):
        async with await _client_for_app(app) as client:
            resp = await client.post(
                "/v1/messages",
                headers={
                    "x-api-key": "sk-ant-test",
                    "anthropic-version": "2023-06-01",
                    "anthropic-beta": "computer-use-2025-01-24",
                },
                json={"model": "claude-sonnet-4-20250514", "messages": []},
            )

    assert resp.status_code == 200
    assert captured["url"] == "https://mock-anthropic.local/v1/messages"
    assert captured["headers"]["x-api-key"] == "sk-ant-test"
    assert captured["headers"]["anthropic-version"] == "2023-06-01"
    assert captured["headers"]["anthropic-beta"] == "computer-use-2025-01-24"


async def test_sse_streaming_passthrough() -> None:
    sse_chunks = [
        b'data: {"delta": "hello "}\n\n',
        b'data: {"delta": "world"}\n\n',
        b"data: [DONE]\n\n",
    ]

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_SSEStream(sse_chunks),
        )

    app = create_app(_make_config(), transport=httpx.MockTransport(handler))
    async with app.router.lifespan_context(app):
        async with await _client_for_app(app) as client:
            resp = await client.post(
                "/v1/chat/completions",
                json={"model": "gpt-4o", "stream": True, "messages": []},
            )

    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    assert resp.content == b"".join(sse_chunks)


async def test_upstream_error_status_passthrough() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "rate limited"}})

    app = create_app(_make_config(), transport=httpx.MockTransport(handler))
    async with app.router.lifespan_context(app):
        async with await _client_for_app(app) as client:
            resp = await client.post(
                "/v1/messages",
                json={"model": "claude", "messages": []},
            )

    assert resp.status_code == 429
    assert resp.json()["error"]["message"] == "rate limited"


async def test_invalid_json_returns_400() -> None:
    app = create_app(_make_config())
    async with app.router.lifespan_context(app):
        async with await _client_for_app(app) as client:
            resp = await client.post(
                "/v1/chat/completions",
                content=b"{not-valid-json",
                headers={"content-type": "application/json"},
            )
    assert resp.status_code == 400


@pytest.mark.parametrize("policy,expected_status", [("block", 502), ("passthrough", 200)])
async def test_redaction_hook_error_policy(policy: str, expected_status: int) -> None:
    async def failing_hook(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("sensitive internal error")

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"forwarded": True})

    app = create_app(
        _make_config(on_error=policy),
        process_request=failing_hook,
        transport=httpx.MockTransport(handler),
    )
    async with app.router.lifespan_context(app):
        async with await _client_for_app(app) as client:
            resp = await client.post(
                "/v1/chat/completions",
                json={"model": "gpt-4o", "messages": []},
            )

    assert resp.status_code == expected_status
    if expected_status == 502:
        assert "sensitive" not in resp.text
