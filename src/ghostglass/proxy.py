"""FastAPI local HTTP proxy with path-based routing and SSE pass-through."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from ghostglass import __version__
from ghostglass.audit import AuditLogger, empty_summary
from ghostglass.config import GhostGlassConfig
from ghostglass.dashboard import DASHBOARD_HTML, PREVIEW_HTML, SETTINGS_HTML
from ghostglass.detector import SecretDetector
from ghostglass.gemini_live import GEMINI_LIVE_WS_PATH, GeminiLiveProxy
from ghostglass.image_redactor import ImageRedactor, RedactionError
from ghostglass.ocr.base import OCRBackend
from ghostglass.ocr.vision_client import VisionOCRClient
from ghostglass.payload_walker import PayloadWalker
from ghostglass.runtime_policy import RuntimePolicy
from ghostglass.text_scrubber import TextScrubber

_ICON_BYTES = (Path(__file__).resolve().parent / "assets" / "icon.png").read_bytes()

logger = logging.getLogger(__name__)

RedactionHook = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]

SUPPORTED_PATHS = (
    "/v1/chat/completions",
    "/v1/responses",
    "/v1/messages",
    "/v1/messages/count_tokens",
)

# Headers forwarded from client to upstream (lowercased for matching).
FORWARDED_REQUEST_HEADERS = frozenset(
    {
        "authorization",
        "x-api-key",
        "x-goog-api-key",
        "anthropic-version",
        "anthropic-beta",
        "openai-organization",
        "openai-project",
        "openai-beta",
        "accept",
    }
)

# Hop-by-hop or recalculated headers that must NOT be copied from upstream responses.
EXCLUDED_RESPONSE_HEADERS = frozenset(
    {
        "content-length",
        "content-encoding",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "upgrade",
    }
)


async def noop_process_request(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Default CP1 redaction hook returning the request payload unchanged."""
    return payload


def _extract_forward_headers(headers: Any) -> dict[str, str]:
    forwarded: dict[str, str] = {"content-type": "application/json"}
    for key, value in headers.items():
        if key.lower() in FORWARDED_REQUEST_HEADERS:
            forwarded[key] = value
    return forwarded


def _filter_response_headers(headers: httpx.Headers) -> dict[str, str]:
    return {
        key: value
        for key, value in headers.items()
        if key.lower() not in EXCLUDED_RESPONSE_HEADERS
    }


def create_app(
    config: GhostGlassConfig | None = None,
    *,
    process_request: RedactionHook | None = None,
    audit_logger: AuditLogger | None = None,
    image_redactor: ImageRedactor | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    protection: Callable[[], dict[str, Any]] | None = None,
    gemini_live: GeminiLiveProxy | None = None,
    runtime_policy: RuntimePolicy | None = None,
) -> FastAPI:
    """Build the GhostGlass FastAPI application.

    Args:
        config: Optional GhostGlassConfig; defaults to GhostGlassConfig().
        process_request: Async hook invoked on parsed JSON payloads before forwarding.
        transport: Optional httpx transport (used for in-process mock testing).
    """
    cfg = config or GhostGlassConfig()
    hook = process_request or noop_process_request
    policy = runtime_policy or RuntimePolicy()

    def _check_settings_auth(request: Request) -> JSONResponse | None:
        if not _is_origin_allowed(request):
            return JSONResponse(
                status_code=403,
                content={"error": {"message": "Cross-origin settings change rejected"}},
            )
        if not _is_settings_unlocked(request):
            return JSONResponse(
                status_code=403,
                content={"error": {"message": "Missing or invalid GhostGlass control token"}},
            )
        return None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient(
            timeout=cfg.upstreams.timeout_seconds,
            transport=transport,
        ) as client:
            app.state.http_client = client
            yield

    app = FastAPI(
        title="GhostGlass Proxy",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.runtime_policy = policy

    def _is_origin_allowed(request: Request) -> bool:
        origin = request.headers.get("origin")
        if not origin:
            return True
        return urlsplit(origin).hostname in {"127.0.0.1", "localhost", "::1"}

    def _is_settings_unlocked(request: Request) -> bool:
        provided = request.headers.get("x-ghostglass-token") or request.cookies.get(
            "ghostglass_control"
        )
        return bool(provided and secrets.compare_digest(provided, policy.control_token))

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/dashboard/icon.png")
    @app.get("/favicon.ico")
    async def dashboard_icon() -> Response:
        return Response(
            content=_ICON_BYTES,
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard_page() -> HTMLResponse:
        return HTMLResponse(content=DASHBOARD_HTML)

    @app.get("/dashboard/preview", response_class=HTMLResponse)
    async def dashboard_preview_page() -> HTMLResponse:
        return HTMLResponse(content=PREVIEW_HTML)

    @app.get("/settings", response_class=HTMLResponse)
    async def settings_page() -> HTMLResponse:
        return HTMLResponse(content=SETTINGS_HTML)

    @app.post("/api/settings/unlock")
    async def settings_unlock(request: Request) -> JSONResponse:
        if not _is_origin_allowed(request):
            return JSONResponse(
                status_code=403,
                content={"error": {"message": "Cross-origin settings unlock rejected"}},
            )
        try:
            body = await request.json()
        except ValueError:
            body = {}
        token = body.get("token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not secrets.compare_digest(token, policy.control_token):
            return JSONResponse(
                status_code=403,
                content={"error": {"message": "Invalid control token"}},
            )
        resp = JSONResponse({"unlocked": True, **policy.snapshot()})
        resp.set_cookie(
            key="ghostglass_control",
            value=policy.control_token,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return resp

    @app.get("/api/dashboard/stats")
    async def dashboard_stats() -> JSONResponse:
        if audit_logger is None:
            data: dict[str, Any] = {"summary": empty_summary(), "recent_events": []}
        else:
            summary, recent = await asyncio.gather(
                asyncio.to_thread(audit_logger.summarize),
                asyncio.to_thread(audit_logger.recent_events, 25),
            )
            data = {
                "summary": summary,
                "recent_events": recent,
            }
        if protection is not None:
            data["protection"] = protection()
        if gemini_live is not None:
            data["gemini_live"] = gemini_live.stats.snapshot()
        data["runtime_policy"] = policy.snapshot()
        return JSONResponse(data)

    @app.get("/api/settings")
    async def settings_state(request: Request) -> JSONResponse:
        return JSONResponse({"unlocked": _is_settings_unlocked(request), **policy.snapshot()})

    @app.post("/api/settings/pause")
    async def settings_pause(request: Request) -> JSONResponse:
        denied = _check_settings_auth(request)
        if denied is not None:
            return denied
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return JSONResponse(
                status_code=400,
                content={"error": {"message": "Request body must be a JSON object"}},
            )
        if body.get("next_request_only"):
            snap = policy.pause_next_request()
            logger.warning("GhostGlass paused for next request only")
            return JSONResponse(snap)
        duration = body.get("duration_seconds")
        if not isinstance(duration, (int, float)) or duration <= 0:
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "message": "Provide positive duration_seconds or next_request_only"
                    }
                },
            )
        snap = policy.pause(float(duration))
        logger.warning("GhostGlass paused for %ss", snap["remaining_seconds"])
        return JSONResponse(snap)

    @app.post("/api/settings/resume")
    async def settings_resume(request: Request) -> JSONResponse:
        denied = _check_settings_auth(request)
        if denied is not None:
            return denied
        snap = policy.resume()
        logger.info("GhostGlass resumed enforcing")
        return JSONResponse(snap)

    @app.get("/api/settings/pending")
    async def settings_pending() -> JSONResponse:
        return JSONResponse({"items": policy.list_pending()})

    @app.post("/api/settings/allow-once/{item_id}")
    async def settings_allow_once(item_id: str, request: Request) -> JSONResponse:
        denied = _check_settings_auth(request)
        if denied is not None:
            return denied
        allowed = policy.allow_once(item_id)
        if allowed is None:
            return JSONResponse(
                status_code=404,
                content={"error": {"message": "Pending item not found or expired"}},
            )
        logger.warning(
            "GhostGlass allow-once granted for %s (%s)",
            allowed["kind"],
            allowed["sha256_prefix"],
        )
        return JSONResponse(allowed)

    @app.delete("/api/settings/pending/{item_id}")
    async def settings_dismiss_pending(item_id: str, request: Request) -> JSONResponse:
        denied = _check_settings_auth(request)
        if denied is not None:
            return denied
        if not policy.dismiss_pending(item_id):
            return JSONResponse(
                status_code=404,
                content={"error": {"message": "Pending item not found or expired"}},
            )
        return JSONResponse({"dismissed": True})

    @app.post("/api/dashboard/test-image")
    async def dashboard_test_image(request: Request) -> JSONResponse:
        if image_redactor is None:
            return JSONResponse(
                status_code=503,
                content={"error": {"message": "Image redactor is not enabled on this proxy"}},
            )
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse(
                status_code=400,
                content={"error": {"message": "Invalid JSON body"}},
            )
        b64_data = body.get("image_base64")
        media_type = body.get("media_type")
        if not isinstance(b64_data, str) or not b64_data:
            return JSONResponse(
                status_code=400,
                content={"error": {"message": "Missing image_base64 field"}},
            )
        try:
            redacted_b64, result = await asyncio.to_thread(
                image_redactor.redact_base64,
                b64_data,
                media_type_hint=media_type if isinstance(media_type, str) else None,
            )
        except RedactionError as exc:
            logger.warning("Dashboard test-image failed (%s)", type(exc).__name__)
            return JSONResponse(
                status_code=422,
                content={"error": {"message": "Failed to redact image"}},
            )
        return JSONResponse(
            {
                "redacted_base64": redacted_b64,
                "media_type": result.media_type,
                "width": result.width,
                "height": result.height,
                "latency_ms": round(result.latency_ms, 2),
                "cache_hit": result.cache_hit,
                "boxes": [{"category": b.category, "bbox": list(b.bbox)} for b in result.boxes],
            }
        )

    async def _forward(request: Request, route_path: str) -> Response:
        try:
            raw_body = await request.body()
            payload = json.loads(raw_body)
        except (ValueError, UnicodeDecodeError):
            # Never log raw request bodies.
            logger.warning("Rejected non-JSON request body on %s", route_path)
            return JSONResponse(
                status_code=400,
                content={"error": {"message": "Request body must be valid JSON"}},
            )

        if not isinstance(payload, dict):
            return JSONResponse(
                status_code=400,
                content={"error": {"message": "Request JSON root must be an object"}},
            )

        if policy.should_bypass():
            logger.warning("Bypassed redaction on %s (runtime policy paused)", route_path)
            processed_payload = payload
        else:
            body_digest = hashlib.sha256(raw_body).hexdigest()
            if policy.consume_allow_once(body_digest):
                logger.warning("Allowed request once on %s (%s)", route_path, body_digest[:12])
                processed_payload = payload
            else:
                try:
                    processed_payload = await hook(route_path, payload)
                except RedactionError as exc:
                    policy.record_pending(
                        sha256=body_digest,
                        kind="request",
                        reason="blocked_policy",
                        route=route_path,
                    )
                    logger.warning("Blocked request on %s (%s)", route_path, type(exc).__name__)
                    return JSONResponse(
                        status_code=422,
                        content={"error": {"message": "Request blocked by redaction policy"}},
                    )
                except Exception as exc:
                    # Never log request payloads or exception contents that may carry secrets.
                    logger.error("Redaction hook failed on %s (%s)", route_path, type(exc).__name__)
                    if cfg.redaction.on_error == "passthrough":
                        processed_payload = payload
                    else:
                        return JSONResponse(
                            status_code=502,
                            content={"error": {"message": "Redaction processing failed"}},
                        )

        base_url = cfg.upstreams.resolve_base_url(route_path)
        upstream_url = f"{base_url}{route_path}"
        if request.url.query:
            upstream_url = f"{upstream_url}?{request.url.query}"

        headers = _extract_forward_headers(request.headers)
        encoded_body = json.dumps(processed_payload).encode("utf-8")
        client: httpx.AsyncClient = request.app.state.http_client
        is_stream = bool(processed_payload.get("stream", False))

        upstream_request = client.build_request(
            method="POST",
            url=upstream_url,
            headers=headers,
            content=encoded_body,
        )

        try:
            upstream_response = await client.send(upstream_request, stream=is_stream)
        except httpx.HTTPError as exc:
            logger.error("Upstream request failed on %s (%s)", route_path, type(exc).__name__)
            return JSONResponse(
                status_code=502,
                content={"error": {"message": "Upstream request failed"}},
            )

        response_headers = _filter_response_headers(upstream_response.headers)

        if is_stream:
            async def _iter_chunks():
                async for chunk in upstream_response.aiter_bytes():
                    yield chunk

            return StreamingResponse(
                _iter_chunks(),
                status_code=upstream_response.status_code,
                headers=response_headers,
                media_type=upstream_response.headers.get("content-type", "text/event-stream"),
                background=BackgroundTask(upstream_response.aclose),
            )

        content = upstream_response.content
        media_type = upstream_response.headers.get("content-type")
        return Response(
            content=content,
            status_code=upstream_response.status_code,
            headers=response_headers,
            media_type=media_type,
        )

    @app.post("/v1/messages/count_tokens")
    async def count_tokens(request: Request) -> Response:
        return await _forward(request, "/v1/messages/count_tokens")

    @app.get("/v1/models")
    @app.get("/v1/models/{model_id:path}")
    async def models(request: Request) -> Response:
        # Both providers serve this path; only Anthropic clients send anthropic-version.
        anthropic = "anthropic-version" in request.headers
        base_url = cfg.upstreams.anthropic if anthropic else cfg.upstreams.openai
        client: httpx.AsyncClient = request.app.state.http_client
        try:
            upstream = await client.get(
                f"{base_url}{request.url.path}",
                params=request.url.query or None,
                headers=_extract_forward_headers(request.headers),
            )
        except httpx.HTTPError as exc:
            logger.error("Upstream model listing failed (%s)", type(exc).__name__)
            return JSONResponse(
                status_code=502, content={"error": {"message": "Upstream request failed"}}
            )
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            headers=_filter_response_headers(upstream.headers),
        )

    @app.get("/v1beta/models")
    @app.get("/v1beta/models/{model_id:path}")
    async def gemini_models(request: Request) -> Response:
        client: httpx.AsyncClient = request.app.state.http_client
        try:
            upstream = await client.get(
                f"{cfg.upstreams.gemini}{request.url.path}",
                params=request.url.query or None,
                headers=_extract_forward_headers(request.headers),
            )
        except httpx.HTTPError as exc:
            logger.error("Upstream Gemini model listing failed (%s)", type(exc).__name__)
            return JSONResponse(
                status_code=502, content={"error": {"message": "Upstream request failed"}}
            )
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            headers=_filter_response_headers(upstream.headers),
        )

    @app.api_route(
        "/v1beta/{rest:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    )
    async def gemini_rest_refused(request: Request) -> Response:
        logger.warning("Refused unredacted Gemini REST call on %s", request.url.path)
        return JSONResponse(
            status_code=501,
            content={
                "error": {
                    "message": (
                        "Gemini REST calls other than GET /v1beta/models are refused "
                        "until GhostGlass supports redacting them."
                    )
                }
            },
        )

    @app.websocket(GEMINI_LIVE_WS_PATH)
    async def gemini_live_ws(websocket: WebSocket) -> None:
        if gemini_live is None:
            await websocket.close(code=1011, reason="Gemini Live proxy is not enabled")
            return
        await gemini_live.handle_websocket(websocket)

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request) -> Response:
        return await _forward(request, "/v1/chat/completions")

    @app.post("/v1/responses")
    async def responses(request: Request) -> Response:
        return await _forward(request, "/v1/responses")

    @app.post("/v1/messages")
    async def messages(request: Request) -> Response:
        return await _forward(request, "/v1/messages")

    return app


def build_wired_app(
    config: GhostGlassConfig | None = None,
    *,
    ocr_backend: OCRBackend | None = None,
    audit_logger: AuditLogger | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Create a fully wired GhostGlass proxy app with detector, redactor, walker, and audit log."""
    cfg = config or GhostGlassConfig()
    policy = RuntimePolicy()
    detector = SecretDetector(cfg.rules)
    text_scrubber = TextScrubber(detector)

    backend: OCRBackend | None = ocr_backend
    if backend is None and cfg.redaction.image_enabled and cfg.ocr.backend == "vision":
        backend = VisionOCRClient(
            worker_path=cfg.ocr.worker_path,
            default_recognition_level=cfg.ocr.recognition_level,
            default_timeout_seconds=cfg.ocr.timeout_seconds,
        )

    image_redactor = (
        ImageRedactor(
            backend,
            detector,
            box_padding_px=cfg.redaction.box_padding_px,
            cache_max_entries=cfg.redaction.cache_max_entries,
            on_error=cfg.redaction.on_error,
            recognition_level=cfg.ocr.recognition_level,
            timeout_seconds=cfg.ocr.timeout_seconds,
            runtime_policy=policy,
        )
        if backend is not None
        else None
    )

    walker = PayloadWalker(
        text_scrubber=text_scrubber,
        image_redactor=image_redactor,
        text_enabled=cfg.redaction.text_enabled,
        image_enabled=cfg.redaction.image_enabled,
        remote_image_policy=cfg.redaction.remote_image_policy,
        on_error=cfg.redaction.on_error,
    )

    audit = audit_logger or AuditLogger(
        cfg.audit.path,
        backend=cfg.audit.backend,
        store_bboxes=cfg.audit.store_bboxes,
        enabled=cfg.audit.enabled,
    )

    def _protection() -> dict[str, Any]:
        """What the proxy is really doing with screenshots and text, for the dashboard."""
        if not cfg.redaction.image_enabled:
            images = "off"
        elif backend is None:
            images = "blocked" if cfg.redaction.on_error == "block" else "off"
        elif ocr_backend is None and not Path(cfg.ocr.worker_path).exists():
            images = "unavailable"
        else:
            images = "on"
        return {
            "images": images,
            "text": cfg.redaction.text_enabled,
            "on_error": cfg.redaction.on_error,
            "remote_images": cfg.redaction.remote_image_policy,
        }

    async def _hook(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        # OCR takes ~100ms a frame; keep it off the event loop.
        result = await asyncio.to_thread(walker.process, path, payload)
        try:
            await asyncio.to_thread(audit.record_events, result.events)
        except Exception as exc:
            # A logging failure must not discard a successful redaction.
            logger.error("Audit write failed (%s)", type(exc).__name__)
        return result.payload

    gemini_live = GeminiLiveProxy(
        gemini_base_url=cfg.upstreams.gemini,
        text_scrubber=text_scrubber,
        image_redactor=image_redactor,
        audit_logger=audit,
        text_enabled=cfg.redaction.text_enabled,
        image_enabled=cfg.redaction.image_enabled,
        on_error=cfg.redaction.on_error,
        runtime_policy=policy,
    )

    return create_app(
        cfg,
        process_request=_hook,
        audit_logger=audit,
        image_redactor=image_redactor,
        transport=transport,
        protection=_protection,
        gemini_live=gemini_live,
        runtime_policy=policy,
    )
