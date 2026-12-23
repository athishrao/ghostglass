# GhostGlass — Local Vision-Redaction Proxy for Computer-Use Agents

> **Name:** `ghostglass` *(avoid `ScreenShield` — collides with `aminwa/screenshield`, an alert-only screen-share secret watcher, and `JayantBadlani/ScreenShield`, an iOS capture-blocking library).*

## One-Line Pitch
A local, zero-cloud HTTP proxy that intercepts outbound screenshots and text sent by computer-use agents (Freefall, Claude Computer Use, custom agents) and paints opaque `[REDACTED]` boxes over secrets and PII before frames ever leave your machine—while preserving exact image dimensions and coordinates so agent clicking still works.

## Why Now / The Gap
- **OpenAI Skydive** streams your full desktop feed with no built-in visual redaction, no blur toggle, and no per-app blocklist.
- **Freefall** (`walidboulanouar/freefall`) offers single-app scoping and basic focused password/OTP masking, plus local models—but doesn't redact arbitrary secrets/PII visible in terminals, browsers, Slack, or `.env` files when using cloud VLMs.
- **Existing OSS landscape:**
  - `aminwa/screenshield` — alert-only during Zoom/Teams calls (no proxy, no redaction).
  - `ygwyg/rescreen` — macOS MCP app allowlisting only (no pixel-level redaction inside allowed apps).
  - `Fanzzzd/agent-screen` — virtual display isolation (doesn't protect your active desktop).
  - `privacy-browser-agent` — browser-only DOM/canvas redaction.
  - `Agent Redactor` / `redactproxy` / `Philterd` — text-only API proxies (don't touch image/screenshot payloads).
- **Open wedge:** No lightweight, drop-in local proxy redacts **both image pixels and text payloads** in-flight for desktop computer-use agents.

## Critical Technical Reality Check
- **Works transparently for API/OSS agents:** Any agent configured with a custom base URL (`OPENAI_BASE_URL=http://localhost:8080` or `ANTHROPIC_BASE_URL=http://localhost:8080`) routes right through the proxy with zero forks.
- **Does NOT intercept OpenAI Skydive directly:** Skydive reads the screen natively via OS APIs (`ScreenCaptureKit` on macOS). An HTTP proxy cannot sit in front of Skydive's capture.
  - *Optional stretch mode (post-MVP):* A macOS helper daemon using `ScreenCaptureKit` + Vision that triggers an instant alert/auto-cover overlay when a blocked app or secret appears while Skydive is running.

## Proposed Architecture (MVP)
```
Agent (Freefall / Claude CUA / custom)
   │  POST /v1/chat/completions, /v1/responses, or /v1/messages (image_url / input_image / base64 + text)
   ▼
Local Proxy (localhost:8080)
   ├── 0. Router & Header Handling
   │       ├── Path-based upstream routing (/v1/messages → Anthropic, /v1/chat/completions & /v1/responses → OpenAI; overridable in config)
   │       ├── Forward auth/version headers (Authorization, x-api-key, anthropic-version, anthropic-beta)
   │       └── Strip Content-Length on mutation; handle compressed bodies; fail-closed on OCR/parse errors
   ├── 1. Text Scrubber (regex + entropy + custom rules → deterministic [REDACTED_KEY_1] via per-session HMAC)
   ├── 2. Image Redactor (scans user messages AND tool / tool_result image blocks; SHA-256 frame cache)
   │       ├── Decode base64 image (normalize EXIF orientation, preserve exact W×H and original format/size budget)
   │       ├── Persistent local OCR worker with sub-string bounding boxes
   │       │     (macOS Vision Swift worker over stdin/stdout JSON, usesLanguageCorrection = false; Tesseract/PaddleOCR fallback)
   │       ├── Map Vision bottom-left normalized coords → top-left pixel coords
   │       ├── Secret/PII detector on OCR text lines, tokens & key=value heuristics
   │       │     (AWS/GCP/OpenAI/GitHub/Stripe keys, JWTs, private keys, .env values,
   │       │      emails, credit cards, SSNs, phone numbers, custom deny-lists,
   │       │      OCR-tolerant prefix/context rules for KEY|SECRET|TOKEN|PASS|AUTH|CREDENTIAL)
   │       └── Draw solid opaque boxes (sub-string range bbox + small padding) + minimal category label (no raw secret leaked)
   ├── 3. Local Audit Log (SQLite/JSONL: timestamp, model, category, count, region bbox — NEVER raw secrets or exception request bodies)
   └── 4. Optional Dry-Run / Preview Mode (`ghostglass test img.png --out redacted.png` or local diff output)
   ▼
Upstream VLM API (OpenAI / Anthropic / Gemini / OpenRouter / etc.)
```

### Key Design Decisions
- **Preserve pixel dimensions, orientation & format** strictly—resizing or cropping breaks agent click coordinates, and converting JPEG → PNG can trip API size limits (e.g., Anthropic's 5 MB image cap).
- **Sub-string bounding-box redaction** via `boundingBox(for: range)` (not whole-line boxes) so adjacent clickable UI remains visible and usable.
- **Disable Vision language correction** (`usesLanguageCorrection = false`) so random tokens and API keys aren't "autocorrected" before matching.
- **Persistent OCR worker + SHA-256 frame cache:** Keep the Swift Vision helper warm over stdin/stdout JSON (avoids 50–150ms subprocess cold starts) and cache redacted frames by hash since agents resend prior screenshots across turns.
- **Fail-closed by default:** Configurable `on_error: block | passthrough` (default `block`, returning 422/502) when OCR fails, times out, or encounters an unreadable/remote `http(s)` image payload.
- **Prefer opaque boxes over blur**—blurring can sometimes be partially reversed and wastes CPU.
- **Latency budget:** Target `< 150ms` per uncached 1080p/1440p frame on Apple Silicon using macOS Vision OCR.
- **Zero-secret logging:** Audit logs record *what class* of secret was caught and *how many*, never the matched string, raw unredacted frame, or request body on errors (unless the user explicitly enables local debug preview).

## 2-Week MVP Scope
### Must Have (v0.1)
- [ ] Drop-in local HTTP proxy supporting OpenAI Chat Completions (`/v1/chat/completions`), OpenAI Responses (`/v1/responses`), and Anthropic Messages (`/v1/messages`)—including images inside `tool` / `tool_result` blocks.
- [ ] Path-based upstream routing, proper auth/version header forwarding, `Content-Length` stripping, and SSE streaming pass-through.
- [ ] Fail-closed error policy (`on_error: block | passthrough`) for OCR timeouts, unreadable images, or remote `http(s)` image URLs.
- [ ] Persistent macOS Vision OCR worker (Swift CLI over stdin/stdout JSON, `usesLanguageCorrection = false`, sub-string `boundingBox(for:)`), plus pluggable fallback interface.
- [ ] SHA-256 image cache so resent conversation screenshots aren't re-OCR'd every turn.
- [ ] Built-in secret + PII rule pack (top 20+ patterns: API keys, tokens, private keys, `.env`, emails, cards, SSNs) + OCR-tolerant key/value heuristics + YAML config for custom regex/keywords/allowlists.
- [ ] Consistent opaque box redaction with preserved image dimensions, EXIF orientation, and original format.
- [ ] Deterministic text placeholders (`[REDACTED_KEY_1]` via per-session HMAC).
- [ ] Local redaction stats/audit log (metadata-only) + CLI summary (`redactions today`, categories, avg latency).
- [ ] CLI verification command (`ghostglass test img.png --out redacted.png`) so users can verify redaction before trusting it.
- [ ] Reproducible test suite of synthetic screenshots (terminal with fake keys, `.env`, browser billing page, Slack DM, dark mode, small monospace fonts).

### Non-Goals (for v0.1)
- Full OS-level screen overlay for Skydive (keep as a stretch experiment only).
- Local web inspector UI (defer until CLI test/diff proves insufficient).
- Reversible pseudonymization for *images* (do it for text only if trivial).
- Face detection or arbitrary visual object detection.
- Enterprise RBAC, SSO, or cloud dashboard.

## Suggested 14-Day Plan
- **Days 1–2:** Project setup, OpenAI (`/v1/chat/completions`, `/v1/responses`) + Anthropic (`/v1/messages`) proxy skeleton, path-based routing, header handling, SSE pass-through, YAML config loader.
- **Days 3–4:** Synthetic screenshot test suite (dark mode, small monospace fonts, 1x vs 2x Retina) + persistent Swift Vision worker spike; benchmark `.fast` vs `.accurate` recall and latency early.
- **Days 5–6:** OCR coordinate mapping (bottom-left → top-left, EXIF normalization), sub-string `boundingBox(for:)` extraction, and SHA-256 frame cache.
- **Days 7–8:** Secret/PII detection engine (regex + entropy + OCR-tolerant key=value heuristics) + bbox padding/merging + opaque box painter + fail-closed policy.
- **Days 9–10:** Wire end-to-end with Freefall or a sample computer-use agent (including `tool_result` image blocks); verify click coordinates and multi-turn consistency.
- **Days 11–12:** Audit log (metadata-only), CLI test command (`ghostglass test img.png --out redacted.png`), and CLI stats view.
- **Day 13:** Full precision/recall + latency benchmark pass, edge-case fixes (wrapped/clipped lines, JPEG size caps), docs & install script.
- **Day 14:** Record a 20-second side-by-side demo GIF (terminal with fake AWS key & `.env` going in → cleanly redacted out while agent still clicks the target button) and publish.

## Stack
- **Chosen for v0.1 (Fastest on macOS):** Python (`FastAPI` + `httpx` + `Pillow`) + small persistent Swift helper binary using native `Vision.framework` (`VNRecognizeTextRequest` with `usesLanguageCorrection = false`) communicating over stdin/stdout JSON for warm ~50–120ms OCR.
- **Post-MVP alternative:** Rust or Go single binary + macOS Vision bridge (via cgo/Swift) or ONNX OCR runtime.

## Risks & Open Questions
- **Small/low-contrast terminal fonts:** Measure OCR recall at 1x vs 2x Retina scaling and downscaled agent screenshots during the Days 3–4 spike.
- **OCR character flips (`O`/`0`, `l`/`1`, `rn`/`m`):** Validate whether prefix/key-name heuristics catch mutated secrets without spiking false positives.
- **Multi-token / wrapped secrets:** Handle secrets split across adjacent bounding boxes or truncated at window edges.
- **Streaming + tool calls:** Ensure SSE chunks pass through untouched when only the outbound request is transformed, and verify both `tool` / `tool_result` image blocks are covered.
