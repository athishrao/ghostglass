<p align="center">
  <img src="src/ghostglass/assets/logo.png" alt="GhostGlass" width="180" />
</p>

# GhostGlass

Local, zero-cloud HTTP proxy that intercepts outbound screenshots and text sent by computer-use agents and paints opaque `[REDACTED]` boxes over secrets and PII before frames ever leave your machine—while strictly preserving exact image dimensions, orientation, and format so agent click coordinates continue to work.

## Quickstart (macOS / Apple Silicon)

One-command install (sets up `.venv`, compiles the native macOS Vision worker, and creates `config.yaml`):

```bash
./scripts/install.sh
.venv/bin/ghostglass serve
```

Verify redaction visually at **`http://127.0.0.1:8080/dashboard`** (zero-dependency local dashboard showing whether protection is on, daily and per-category counts, recent metadata-only events, and a drag-and-drop compare view for testing screenshots), or from the CLI:

```bash
.venv/bin/ghostglass test fixtures/terminal_dark_1x.png --out /tmp/redacted.png --record-audit
.venv/bin/ghostglass stats
```

<details>
<summary>Manual setup (optional)</summary>

1. Create a Python 3.11+ venv and install:
   ```bash
   uv venv --python /usr/local/bin/python3.12 .venv
   uv pip install --python .venv/bin/python -e ".[dev]"
   ```
2. Compile the macOS Vision worker:
   ```bash
   mkdir -p bin
   swiftc swift/vision_worker.swift -O -o bin/vision_worker
   ```
3. Copy config (optional—sensible defaults are built in):
   ```bash
   cp config.example.yaml config.yaml
   ```
4. Run without installing the script wrapper:
   ```bash
   .venv/bin/python -m ghostglass.cli serve
   ```

</details>

## Pointing Agents at GhostGlass

Configure your agent with a custom base URL pointing to `http://127.0.0.1:8080`:
- OpenAI (`/v1/chat/completions` and `/v1/responses`): `OPENAI_BASE_URL=http://127.0.0.1:8080/v1` (the OpenAI SDKs expect `/v1` in the base URL)
- Anthropic (`/v1/messages`): `ANTHROPIC_BASE_URL=http://127.0.0.1:8080`

Auth and version headers (`Authorization`, `x-api-key`, `anthropic-version`, `anthropic-beta`, `OpenAI-Organization`, `OpenAI-Project`) are forwarded upstream, and SSE streaming responses pass through untouched.

## Security Model
- **Fail-closed by default:** `redaction.on_error: "block"` returns HTTP `422`/`502` on OCR errors and on anything that cannot be inspected: corrupt or animated images, images with no OCR backend, remote image URLs, PDF/file and audio attachments.
- **Everything is scanned:** every string in a request is checked, including tool call arguments and unknown block types. Provider-signed `thinking` blocks are forwarded unchanged.
- **Zero-secret audit logging:** SQLite/JSONL audit logs record only `timestamp`, `endpoint`, `model`, `media_type`, `category`, `count`, `latency_ms`, `cache_hit`, and optional `bbox`—never raw secrets, prompts, or unredacted images.
- **Sub-string opaque boxes:** Uses macOS Vision `boundingBox(for: range)` with `usesLanguageCorrection = false` so adjacent clickable UI remains untouched.
- **EXIF & format preservation:** Normalizes EXIF orientation before OCR, preserves exact `W×H` dimensions, and keeps JPEG frames as JPEG to avoid API payload bloat.
- **Deterministic text placeholders:** Replaces text secrets with `[REDACTED_<CATEGORY>_<N>]` keyed by a per-session HMAC so multi-turn conversations stay consistent.

## Benchmark Summary (Apple Silicon, Synthetic Fixtures)

Warm persistent `vision_worker` (`scripts/bench_ocr.py` on 6 fixtures / 17 synthetic secrets):

| Level | p50 (ms) | p95 (ms) | Exact Substring Recall |
|-------|----------|----------|------------------------|
| `fast` | 20.9 | 40.1 | 9/17 (52.9%) |
| `accurate` | 92.9 | 119.0 | 15/17 (88.2%) |

End-to-end CLI test on `fixtures/terminal_dark_1x.png` caught **3/3 secrets** (the 1 OCR-mutated token was still caught by the OCR-tolerant `KEY=value` heuristic as `GENERIC_SECRET`), and `fixtures/billing_page.jpg` caught **4/4 PII items** while leaving the `"Save Changes"` button untouched.

## Known Limitations
- Redaction is best-effort pattern matching over OCR text. Secrets with no recognisable prefix or nearby label, and text OCR misreads, can get through. Check your own screens with the dashboard.
- Only the listed endpoints are proxied: the three message APIs, `/v1/messages/count_tokens` and `GET /v1/models`.
- Not yet verified against a live computer-use agent.
- Works transparently for API/OSS agents configured via custom base URLs; **cannot** directly intercept OS-native screen capture agents (e.g., OpenAI Skydive).

## Development & Tests
```bash
.venv/bin/pytest -v
.venv/bin/ruff check src tests scripts
```

## Demo Recording Checklist
1. Open terminal showing fake AWS/OpenAI/GitHub keys and a `.env` file.
2. Point the agent at `OPENAI_BASE_URL=http://127.0.0.1:8080/v1` or `ANTHROPIC_BASE_URL=http://127.0.0.1:8080`.
3. Capture side-by-side frame (input vs redacted output from `ghostglass test --out ...`).
4. Show agent still clicking the target button accurately and `ghostglass stats` summary.
