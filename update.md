# GhostGlass — Progress & Handoff Log (`update.md`)

This file is the live trail of work done so any agent (or future session) can pick up cleanly without losing context.

## Current State
- **Status:** **v0.1 complete (CP1–CP7 implemented & verified)**
- **Companions:** [idea.md](file:///Users/athish/Desktop/computer-use/ghostglass/idea.md) (design brief), [plan.md](file:///Users/athish/Desktop/computer-use/ghostglass/plan.md) (checkpoint plan), [README.md](file:///Users/athish/Desktop/computer-use/ghostglass/README.md) (quickstart & usage)

## Environment Notes
- Workspace: `/Users/athish/Desktop/computer-use/ghostglass`
- Virtualenv: `.venv/` (Python 3.12.11 via `uv`, dev deps installed)
- Swift compiler: Apple Swift 6.3.3 (`arm64-apple-macosx26.0`)
- Compiled Vision worker binary: `bin/vision_worker` (built with `swiftc -module-cache-path /tmp/ghostglass-swift-cache swift/vision_worker.swift -O -o bin/vision_worker`)
- Sandbox note: macOS Vision allocates an `IOSurface`/`CVPixelBuffer` that is blocked inside the standard terminal sandbox; run live OCR commands (`bench_ocr.py`, `ghostglass test`) outside the sandbox. All unit/mock tests and ruff run sandboxed.

## Trail of Updates

### 2026-12-22 — Planning & Setup
- Refined [idea.md](file:///Users/athish/Desktop/computer-use/ghostglass/idea.md) with API routing, `/v1/responses`, `tool`/`tool_result` image scanning, persistent Swift Vision worker, sub-string `boundingBox(for:)`, `usesLanguageCorrection = false`, EXIF/format preservation, SHA-256 cache, fail-closed policy, OCR-tolerant heuristics, and HMAC text placeholders.
- Created [plan.md](file:///Users/athish/Desktop/computer-use/ghostglass/plan.md) with 7 auditable checkpoints (CP1–CP7).

### 2026-12-22 — CP1 Completed (Proxy Skeleton & Config)
- Created `pyproject.toml`, `config.example.yaml`, `src/ghostglass/__init__.py`, `src/ghostglass/config.py`, `src/ghostglass/proxy.py`, `tests/test_proxy.py`.
- Verified: `pytest tests/test_proxy.py` (10 passed), `ruff check src tests` clean.

### 2026-12-22 — CP2 Completed (Synthetic Fixtures & Swift Vision Worker)
- Created `src/ghostglass/ocr/base.py`, `src/ghostglass/ocr/__init__.py`, `src/ghostglass/ocr/vision_client.py`, `swift/vision_worker.swift`, `scripts/generate_fixtures.py`, `scripts/bench_ocr.py`.
- Compiled `bin/vision_worker` cleanly and generated 6 synthetic fixtures in `fixtures/`.
- Benchmark results (warm persistent worker):
  - `fast`: p50 `20.9ms`, p95 `40.1ms`, exact substring recall `9/17 (52.9%)`
  - `accurate`: p50 `92.9ms`, p95 `119.0ms`, exact substring recall `15/17 (88.2%)` → well under `< 150ms` target.

### 2026-12-22 — CP3 Completed (Detection Engine & Text Scrubber)
- Created `src/ghostglass/detector.py` (23 built-in patterns, Luhn check, SSN/phone validators, Shannon entropy helper, OCR-tolerant `KEY=value` heuristic, custom YAML rules/deny keywords/allowlists).
- Created `src/ghostglass/text_scrubber.py` (deterministic per-session HMAC placeholders `[REDACTED_<CATEGORY>_<N>]`).
- Created `tests/test_detector.py` (7 passed).

### 2026-12-22 — CP4 Completed (Image Redactor & Frame Cache)
- Created `src/ghostglass/image_redactor.py` (EXIF orientation normalization, bottom-left → top-left coord mapping, sub-string `token_boxes` resolution with proportional fallback, bbox padding/merging, opaque box painting with category label, strict `W×H` and format preservation, LRU SHA-256 cache, fail-closed `on_error` policy).
- Created `tests/test_image_redactor.py` (4 passed).

### 2026-12-22 — CP5 Completed (End-to-End Request Wiring)
- Created `src/ghostglass/payload_walker.py` (OpenAI `/v1/chat/completions`, `/v1/responses`, Anthropic `/v1/messages`, nested `tool`/`tool_result` image blocks, remote URL policy).
- Wired `build_wired_app()` and `RedactionError` → HTTP `422` handling into `src/ghostglass/proxy.py`.
- Created `tests/test_payload_walker.py` (4 passed) and `tests/test_e2e.py` (2 passed).

### 2026-12-22 — CP6 Completed (Metadata-Only Audit Log & CLI)
- Created `src/ghostglass/audit.py` (SQLite & JSONL metadata-only logger + `summarize()`).
- Created `src/ghostglass/cli.py` (`serve`, `test`, `stats`) and registered `ghostglass = "ghostglass.cli:main"` in `pyproject.toml`.
- Created `tests/test_audit.py` (2 passed).
- Real OCR CLI smoke test verified:
  - `fixtures/terminal_dark_1x.png` (`1280x720`): 3/3 secrets caught (`AWS_KEY`, `OPENAI_KEY`, `GENERIC_SECRET` via OCR-tolerant heuristic).
  - `fixtures/billing_page.jpg` (`1280x800`): 4/4 PII caught (`CREDIT_CARD`, `EMAIL`, `PHONE`, `SSN`), `"Save Changes"` button untouched.
  - `ghostglass stats` printed clean metadata summary (`7` events, zero secrets).

### 2026-12-22 — CP7 Completed (Benchmark, Lint & Docs)
- Full test suite: `.venv/bin/pytest -v` → **29 passed in 1.66s**.
- Lint check: `.venv/bin/ruff check src tests scripts` → **All checks passed!**
- Created [README.md](file:///Users/athish/Desktop/computer-use/ghostglass/README.md) with quickstart, security model, benchmark table, known limitations, and demo recording checklist.

## Suggested Follow-Ups (Post-v0.1)
- Optionally run `uv pip install --no-deps --no-build-isolation -e .` if you want `.venv/bin/ghostglass` console wrapper created alongside `python -m ghostglass.cli`.
- Test live against Freefall or a real computer-use agent loop and verify click coordinates visually.
- Record the 20-second side-by-side demo GIF.

### 2026-12-22 — Simplified Install Flow
- Added `scripts/install.sh` (auto-detects Python 3.11+, creates `.venv`, installs package with `ghostglass` CLI script, compiles `bin/vision_worker` on macOS, creates `config.yaml` if missing).
- Updated `src/ghostglass/cli.py` to auto-detect `./config.yaml` when `--config` is omitted.
- Updated `README.md` Quickstart to two commands (`./scripts/install.sh` + `.venv/bin/ghostglass serve`), with manual steps collapsed under `<details>`.

### 2026-12-22 — Zero-Dependency Local Dashboard
- Initialized git repo (baseline commit `054c9fa` for v0.1 + install script).
- Added `AuditLogger.recent_events(limit=25)` in `src/ghostglass/audit.py` (SQLite & JSONL, newest-first metadata-only records).
- Added `src/ghostglass/dashboard.py` — self-contained HTML/CSS/JS dashboard (`Zero-Cloud Local`, no CDN/external assets) with KPI cards, category bar chart, auto-refresh toggle, metadata-only recent events table, and drag-and-drop **Local Redaction Lab** (before/after preview preserving exact `W×H`).
- Mounted `GET /dashboard`, `GET /api/dashboard/stats`, and `POST /api/dashboard/test-image` in `src/ghostglass/proxy.py`.
- Added `tests/test_dashboard.py` and updated `README.md`.
- Verified: `.venv/bin/ruff check src tests scripts` clean, `.venv/bin/pytest -v` → **30 passed in 0.77s**.

### 2026-12-22 — Code review fixes (branch `fix/review-findings`)
- Walker now scans every string (not a field list), including `computer_call_output` screenshots; uninspectable content is blocked under `on_error: block`.
- Detector: whole PEM blocks, JSON/quoted values, card + expiry, overlaps, word-based key names; new `layout.py` handles labels and wrapped tokens across OCR lines.
- Added `count_tokens`, `GET /v1/models`, off-event-loop OCR, cwd-independent paths; dashboard redesign with protection status.
- Added real Vision OCR tests (`tests/test_vision_real.py`, skipped without `bin/vision_worker`).
- Still open: live agent test, precision benchmark, CI, license.
