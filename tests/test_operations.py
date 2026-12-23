"""Endpoints, headers, concurrency, path resolution and audit metrics."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

from ghostglass.audit import AuditLogger
from ghostglass.cli import load_cli_config
from ghostglass.config import GhostGlassConfig
from ghostglass.ocr.vision_client import VisionOCRClient
from ghostglass.payload_walker import AuditEvent, PayloadWalker
from ghostglass.proxy import build_wired_app
from ghostglass.text_scrubber import TextScrubber

_KEY = "AKIA" + "IOSFODNN7EXAMPLE"


async def _send(method: str, path: str, **kwargs: object) -> tuple[httpx.Response, list]:
    sent: list[httpx.Request] = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    cfg = GhostGlassConfig.model_validate(
        {
            "upstreams": {"openai": "https://o.local", "anthropic": "https://a.local"},
            "ocr": {"backend": "none"},
            "audit": {"enabled": False},
        }
    )
    app = build_wired_app(cfg, transport=httpx.MockTransport(upstream))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.request(method, path, **kwargs), sent


async def test_count_tokens_is_redacted_and_forwarded_to_anthropic() -> None:
    body = {"messages": [{"role": "user", "content": _KEY}]}
    resp, sent = await _send("POST", "/v1/messages/count_tokens", json=body)
    assert resp.status_code == 200
    assert str(sent[0].url) == "https://a.local/v1/messages/count_tokens"
    assert _KEY.encode() not in sent[0].content


async def test_model_listing_goes_to_the_matching_provider() -> None:
    _, sent = await _send("GET", "/v1/models", headers={"authorization": "Bearer x"})
    assert str(sent[0].url) == "https://o.local/v1/models"
    _, sent = await _send("GET", "/v1/models/m1", headers={"anthropic-version": "2023-06-01"})
    assert str(sent[0].url) == "https://a.local/v1/models/m1"


async def test_openai_beta_header_is_forwarded() -> None:
    _, sent = await _send("POST", "/v1/responses", json={}, headers={"openai-beta": "v2"})
    assert sent[0].headers["openai-beta"] == "v2"


async def test_slow_redaction_does_not_block_other_requests(monkeypatch) -> None:
    original = PayloadWalker.process

    def slow(self, path, payload):  # type: ignore[no-untyped-def]
        time.sleep(0.5)
        return original(self, path, payload)

    monkeypatch.setattr(PayloadWalker, "process", slow)
    cfg = GhostGlassConfig.model_validate({"ocr": {"backend": "none"}, "audit": {"enabled": False}})
    app = build_wired_app(cfg, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            start = time.perf_counter()
            post = asyncio.create_task(client.post("/v1/responses", json={}))
            await asyncio.sleep(0.05)
            await client.get("/health")
            health_done = time.perf_counter() - start
            await post
    assert health_done < 0.4


def test_relative_worker_path_resolves_beside_the_config(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "config.yaml").write_text("ocr:\n  worker_path: bin/vision_worker\n")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "vision_worker").write_text("")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    cfg = load_cli_config(str(tmp_path / "config.yaml"))
    assert Path(cfg.ocr.worker_path) == tmp_path / "bin" / "vision_worker"


def test_resent_frames_are_not_counted_again(tmp_path: Path) -> None:
    audit = AuditLogger(tmp_path / "a.jsonl", backend="jsonl")

    def box(latency: float, cached: bool) -> AuditEvent:
        return AuditEvent("/v1/messages", "m", "image", "EMAIL", 1, latency, cached)

    audit.record_events([box(100.0, False), box(100.0, False), box(100.0, False)])
    audit.record_events([box(40.0, False)])
    audit.record_events([box(0.1, True), box(0.1, True)])
    summary = audit.summarize()
    assert summary["redactions_today"] == 4
    assert summary["by_category"] == {"EMAIL": 4}
    assert summary["avg_latency_ms"] == 70.0
    assert summary["cache_hit_rate"] == round(1 / 3, 4)


def test_resent_text_is_not_counted_again(tmp_path: Path) -> None:
    walker = PayloadWalker(text_scrubber=TextScrubber())
    audit = AuditLogger(tmp_path / "a.jsonl", backend="jsonl")
    for _ in range(3):
        res = walker.process("/v1/messages", {"messages": [{"content": _KEY}]})
        audit.record_events(res.events)
    assert audit.summarize()["redactions_today"] == 1
    assert json.loads((tmp_path / "a.jsonl").read_text().splitlines()[-1])["cache_hit"] is True


def test_a_chatty_worker_cannot_stall_on_stderr(tmp_path: Path) -> None:
    reply = '{"ok":true,"width":1,"height":1,"lines":[]}'
    worker = tmp_path / "worker"
    worker.write_text(
        f"#!{sys.executable}\nimport sys\nfor line in sys.stdin:\n"
        f"    sys.stderr.write('x' * 1_000_000)\n    print('{reply}', flush=True)\n"
    )
    worker.chmod(0o755)
    client = VisionOCRClient(worker, default_timeout_seconds=3.0)
    try:
        assert client.recognize(b"img").lines == []
    finally:
        client.close()
