# GhostGlass v0.1 — Execution & Audit Plan

Companion to [idea.md](file:///Users/athish/Desktop/computer-use/ghostglass/idea.md).  
Each checkpoint is sized so an agent can execute it end-to-end in one focused pass, then stop for human audit before moving to the next.

## How to Use This Plan
1. Ask an agent to execute **one checkpoint** at a time (e.g., `"Execute CP1 from plan.md"`).
2. Agent implements only that checkpoint's scope, runs its verification commands, updates the checkpoint status, and stops.
3. Audit the diff and run the checkpoint's **Audit / Exit Criteria** before approving the next checkpoint.

## Target Repo Layout
```
ghostglass/
├── idea.md
├── plan.md
├── pyproject.toml
├── config.example.yaml
├── src/ghostglass/
│   ├── __init__.py
│   ├── cli.py              # ghostglass serve | test | stats
│   ├── config.py           # YAML loader + validation
│   ├── proxy.py            # FastAPI routes, upstream routing, SSE pass-through
│   ├── payload_walker.py   # OpenAI chat/responses & Anthropic messages traversal
│   ├── detector.py         # Secret/PII rules, entropy, OCR-tolerant heuristics
│   ├── text_scrubber.py    # Deterministic HMAC placeholders for text
│   ├── ocr/
│   │   ├── __init__.py
│   │   ├── base.py         # OCRBackend protocol + dataclasses
│   │   └── vision_client.py# Persistent Swift Vision worker client
│   ├── image_redactor.py   # EXIF norm, coord mapping, bbox merge/paint, SHA-256 cache
│   └── audit.py            # Metadata-only SQLite/JSONL logger
├── swift/
│   └── vision_worker.swift # Persistent stdin/stdout JSON macOS Vision OCR helper
├── scripts/
│   ├── generate_fixtures.py# Synthetic screenshot generator + ground-truth JSON
│   └── bench_ocr.py        # Recall & latency benchmark (.fast vs .accurate)
├── fixtures/               # Generated synthetic images + expected boxes/labels
└── tests/
    ├── test_proxy.py
    ├── test_detector.py
    ├── test_image_redactor.py
    ├── test_payload_walker.py
    ├── test_audit.py
    └── test_e2e.py
```

---

## Checkpoint Overview

| ID | Checkpoint | Status | Depends On |
|----|------------|--------|------------|
| CP1 | Proxy Skeleton & Config | `[x]` | — |
| CP2 | Synthetic Fixtures & Swift Vision Worker | `[x]` | CP1 |
| CP3 | Detection Engine & Text Scrubber | `[x]` | CP1 |
| CP4 | Image Redactor & Frame Cache | `[x]` | CP2, CP3 |
| CP5 | End-to-End Request Wiring | `[x]` | CP1, CP3, CP4 |
| CP6 | Metadata-Only Audit Log & CLI | `[x]` | CP4, CP5 |
| CP7 | Full Benchmark, Edge Cases & Docs | `[x]` | CP1–CP6 |

---

## CP1 — Proxy Skeleton & Config
**Goal:** A runnable local HTTP proxy that routes OpenAI & Anthropic requests transparently with SSE streaming pass-through and a no-op redaction hook.

### Deliverables
- `pyproject.toml` (Python 3.11+, `fastapi`, `uvicorn`, `httpx`, `pillow`, `pyyaml`, `pydantic`, `pytest`, `pytest-asyncio`, `ruff`).
- `config.example.yaml` documenting ports, upstreams, `on_error: block | passthrough`, OCR settings, custom rules/allowlists, and audit log path.
- `src/ghostglass/config.py` — typed Pydantic config loader with defaults and validation.
- `src/ghostglass/proxy.py`:
  - Routes: `POST /v1/chat/completions`, `POST /v1/responses`, `POST /v1/messages`, `GET /health`.
  - Path-based upstream routing (overridable via config).
  - Forwards auth/version headers (`Authorization`, `x-api-key`, `anthropic-version`, `anthropic-beta`).
  - Strips `Content-Length` and `Host` when forwarding mutated bodies; handles compressed responses cleanly.
  - True SSE streaming pass-through when `stream: true`.
  - Clean redaction hook interface (`async def process_request(path, payload) -> payload`) currently returning input unchanged.
- `tests/test_proxy.py` using a mock upstream HTTP server (non-streaming JSON, SSE stream, header forwarding, error pass-through, health check).

### Constraints
- No real network calls in tests.
- Never log request bodies on exceptions.

### Audit / Exit Criteria
- [x] `pytest tests/test_proxy.py` passes.
- [x] `ruff check src tests` passes.
- [x] Starting the proxy against a local mock upstream forwards both normal and SSE requests cleanly with auth headers preserved.

---

## CP2 — Synthetic Fixtures & Swift Vision Worker
**Goal:** Build the OCR test harness early and validate macOS Vision speed & recall on realistic screenshots before writing redaction logic.

### Deliverables
- `scripts/generate_fixtures.py` producing synthetic PNG/JPEG screenshots + ground-truth JSON labels in `fixtures/`:
  - Light & dark mode terminal with fake AWS/OpenAI/GitHub keys and small monospace font.
  - `.env` file view with `KEY=value` secrets.
  - Browser billing page (email, fake credit card, SSN, phone number, plus a nearby clickable button).
  - Slack DM with API token pasted inline.
  - At least one 1x and one 2x Retina-scale image.
- `swift/vision_worker.swift`:
  - Long-running process reading newline-delimited JSON requests from `stdin` and writing JSON responses to `stdout`.
  - Uses `VNRecognizeTextRequest` with `usesLanguageCorrection = false`.
  - Supports configurable `recognition_level: "fast" | "accurate"`.
  - Returns full line text + line bbox + per-range/token bbox via `boundingBox(for: range)`.
  - Graceful error JSON on bad input (never crashes the worker loop).
- `src/ghostglass/ocr/base.py` — `OCRBackend` protocol and typed `OCRLine` / `OCRToken` dataclasses.
- `src/ghostglass/ocr/vision_client.py` — manages persistent Swift subprocess lifecycle (lazy start, request timeout, auto-restart on crash, clean shutdown).
- `scripts/bench_ocr.py` — compares `.fast` vs `.accurate` on `fixtures/` (p50/p95 latency + substring recall) and prints a markdown table.

### Constraints
- All synthetic secrets must be obviously fake/test-formatted so secret scanners don't flag the repo.
- Swift worker compiles with standard macOS `swiftc` (no external Swift packages).

### Audit / Exit Criteria
- [ ] `swiftc swift/vision_worker.swift -O -o bin/vision_worker` compiles cleanly.
- [ ] `python scripts/generate_fixtures.py` populates `fixtures/` deterministically.
- [ ] `python scripts/bench_ocr.py` runs end-to-end and outputs latency + recall table (confirm `.accurate` vs `.fast` recommendation for CP4).

---

## CP3 — Detection Engine & Text Scrubber
**Goal:** High-precision, OCR-tolerant secret & PII detection with deterministic text redaction.

### Deliverables
- `src/ghostglass/detector.py`:
  - 20+ built-in patterns: AWS (`AKIA...` + secret key context), GCP, OpenAI (`sk-...`), Anthropic (`sk-ant-...`), GitHub (`ghp_...`, `github_pat_...`), Stripe (`sk_live_...`, `rk_live_...`), Slack (`xox...`), JWTs, PEM private key headers, generic Bearer tokens, `.env` values, emails, credit cards (with Luhn check), SSNs, phone numbers.
  - Entropy check helper for high-entropy values near sensitive key names.
  - OCR-tolerant `KEY=value` / `KEY: value` heuristic: redact the **value** right of `=` / `:` when key matches `KEY|SECRET|TOKEN|PASS|PASSWORD|AUTH|CREDENTIAL|API_KEY` (configurable).
  - Support for YAML custom deny regexes, keyword lists, and allowlist patterns.
  - Returns typed `Finding(start, end, category, rule_id, confidence)` without logging raw matched text.
- `src/ghostglass/text_scrubber.py`:
  - Replaces matched spans with deterministic `[REDACTED_<CATEGORY>_<N>]` placeholders keyed by per-session HMAC so multi-turn conversations stay consistent.
- `tests/test_detector.py` covering every built-in pattern, Luhn negative cases, OCR character flips (`O`/`0`, `l`/`1`), allowlists, custom YAML rules, and deterministic multi-turn text scrubbing.

### Constraints
- Zero raw secret values in exception messages or logger calls.
- Avoid catastrophic backtracking regexes.

### Audit / Exit Criteria
- [ ] `pytest tests/test_detector.py` passes.
- [ ] False-positive sanity check: ordinary UI text ("Sign In", "Submit Order", timestamps, short IDs) produces zero findings.

---

## CP4 — Image Redactor & Frame Cache
**Goal:** Transform base64 images into coordinate-preserving, opaque-boxed redacted images with caching and fail-closed safety.

### Deliverables
- `src/ghostglass/image_redactor.py`:
  - Decode image bytes / base64 and apply EXIF orientation normalization so pixel space matches Vision output.
  - Map Vision bottom-left normalized coords `(0..1)` → Pillow top-left pixel coords `(x0, y0, x1, y1)`.
  - Match `detector.py` findings against OCR line text and resolve sub-string bboxes via `boundingBox(for: range)` (fallback to proportional character-width estimate within the line bbox only if exact range bbox is unavailable).
  - Configurable padding + merging of overlapping/adjacent boxes on the same line.
  - Paint solid opaque boxes with minimal category label (e.g. `API_KEY`, `EMAIL`) — never raw secrets.
  - Strictly preserve exact pixel dimensions (`W×H`) and original format (JPEG stays JPEG to avoid Anthropic 5 MB bloat).
  - In-memory LRU SHA-256 cache storing redacted image bytes + finding metadata (never raw unredacted frames on disk).
  - Fail-closed policy: raises `RedactionError` when `on_error: block` (OCR timeout, corrupt image, or remote `http(s)` image URL).
- `tests/test_image_redactor.py` verifying:
  - Output `(width, height)` == input `(width, height)` for every fixture.
  - Secret region pixels are solidly overwritten (opaque).
  - Adjacent button/UI region pixels remain untouched (coordinate & clickability check).
  - Second call on identical image hits SHA-256 cache and skips OCR.
  - `on_error: block` vs `passthrough` behavior on simulated OCR failure.

### Constraints
- Never write unredacted images to disk.
- Keep re-encoded JPEG size within reasonable bounds of original.

### Audit / Exit Criteria
- [ ] `pytest tests/test_image_redactor.py` passes.
- [ ] Visually inspect 2–3 redacted fixtures (saved temporarily outside audit log) confirming secrets are covered and nearby UI buttons remain legible and unshifted.

---

## CP5 — End-to-End Request Wiring
**Goal:** Wire text scrubber + image redactor into every supported API payload shape, including nested tool images.

### Deliverables
- `src/ghostglass/payload_walker.py`:
  - OpenAI `/v1/chat/completions`: `messages[].content` (string or list of `text` / `image_url`), including `tool` role messages.
  - OpenAI `/v1/responses`: `input[]` (`input_text` / `input_image`), including `function_call_output`.
  - Anthropic `/v1/messages`: `system`, `messages[].content` (`text` / `image`), and nested `tool_result.content[]`.
  - Handles data URIs (`data:image/png;base64,...`), raw base64 blocks, and enforces policy on remote `http(s)` image URLs.
- Update `src/ghostglass/proxy.py` to invoke `payload_walker` + `text_scrubber` + `image_redactor` before forwarding upstream.
  - Return HTTP `422` (or `502` on OCR failure) with a clean JSON error when `on_error: block` triggers.
- `tests/test_payload_walker.py` and `tests/test_e2e.py`:
  - Full mock-upstream roundtrip tests for all 3 endpoints (non-streaming and SSE streaming).
  - Assert zero fixture secrets appear in the JSON payload received by the mock upstream.
  - Assert image dimensions in the forwarded payload match original dimensions.
  - Assert tool/function call blocks and streaming SSE chunks pass through intact.

### Constraints
- Preserve unknown JSON fields untouched so newer API features don't break.
- Do not modify upstream response bodies.

### Audit / Exit Criteria
- [ ] `pytest tests/test_payload_walker.py tests/test_e2e.py` passes.
- [ ] Full mock-upstream test confirms secrets inside both `user` messages and `tool_result` blocks are redacted while response SSE streams arrive unmodified.

---

## CP6 — Metadata-Only Audit Log & CLI
**Goal:** Give users observability and a simple self-test workflow with zero secret leakage.

### Deliverables
- `src/ghostglass/audit.py`:
  - SQLite (default) or JSONL writer storing only: `timestamp`, `endpoint`, `model`, `media_type` (`text` | `image`), `category`, `count`, `bbox` (optional), `latency_ms`, `cache_hit`.
  - Hard invariant: never accepts or persists raw matched strings, prompts, or full images.
  - Aggregation helper for stats (`total_requests`, `redactions_today`, breakdown by `category`, `avg_latency_ms`, `cache_hit_rate`).
- `src/ghostglass/cli.py` (registered as `ghostglass` script entry point in `pyproject.toml`):
  - `ghostglass serve [--config path]` — starts the proxy server.
  - `ghostglass test <image_path> [--out redacted.png] [--config path]` — runs OCR + detection + redaction locally and prints summary (categories, counts, latency, bbox coords).
  - `ghostglass stats [--config path]` — prints today's redaction summary from the audit log.
- `tests/test_audit.py` verifying schema, aggregation math, and that known secret strings never appear in the DB/JSONL file.

### Constraints
- No web inspector UI in v0.1 (keep deferred per `idea.md`).

### Audit / Exit Criteria
- [ ] `pytest tests/test_audit.py` passes.
- [ ] `ghostglass test fixtures/<sample>.png --out /tmp/out.png` runs cleanly and prints category counts + latency.
- [ ] `ghostglass stats` displays the recorded metadata with zero secret text present in the audit file.

---

## CP7 — Full Benchmark, Edge Cases & Docs
**Goal:** Final validation pass for v0.1 release readiness.

### Deliverables
- Run full synthetic suite benchmark: document precision, recall, p50/p95 latency (cold vs warm cache), and image size delta.
- Fix any discovered edge cases (wrapped/clipped lines, dark-mode contrast, low-res terminal fonts, JPEG size caps).
- `README.md` with:
  - Quickstart (`pip install -e .`, compiling `vision_worker`, running `ghostglass serve`).
  - How to point agents (`OPENAI_BASE_URL`, `ANTHROPIC_BASE_URL`) at `http://localhost:8080`.
  - Known limitations (cannot directly intercept OS-native capture like OpenAI Skydive).
  - Security model (`on_error: block`, zero-secret audit log).
- Script or checklist for recording the 20-second side-by-side demo GIF.

### Audit / Exit Criteria
- [ ] `pytest` passes 100% across all test modules.
- [ ] `ruff check src tests` passes cleanly.
- [ ] Benchmark report meets `< 150ms` p50 uncached target (or documents exact measured number & tuning tradeoff).
- [ ] Fresh-shell install + `ghostglass test` + `ghostglass serve` works following `README.md`.
