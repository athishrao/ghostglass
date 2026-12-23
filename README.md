<p align="center">
  <img src="src/ghostglass/assets/logo.png" alt="GhostGlass" width="180" />
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/macOS-Apple%20Silicon-black?logo=apple" alt="macOS on Apple Silicon">
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11 or later">
</p>

# GhostGlass

**Let agents see your screen, with the secrets painted out.**

GhostGlass is a local proxy that sits between a computer-use agent and its model. It finds secrets and personal data in outgoing screenshots and text, and redacts them before they leave your machine. Images keep their dimensions, orientation and format, so the agent's click coordinates still work.

Redaction is best-effort pattern matching, not a guarantee. See [Known Limitations](#known-limitations).

## Quickstart (macOS / Apple Silicon)

The install script sets up `.venv`, compiles the native macOS Vision worker and creates `config.yaml`:

```bash
./scripts/install.sh
.venv/bin/ghostglass serve
```

Then open **`http://127.0.0.1:8080/dashboard`**. It shows whether protection is on, counts by day and category, and recent events (metadata only), and lets you drop in a screenshot to compare before and after. You can also test from the CLI:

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

Set your agent's base URL to GhostGlass:
- OpenAI (`/v1/chat/completions` and `/v1/responses`): `OPENAI_BASE_URL=http://127.0.0.1:8080/v1` (the OpenAI SDKs expect `/v1` in the base URL)
- Anthropic (`/v1/messages`): `ANTHROPIC_BASE_URL=http://127.0.0.1:8080`

Auth and version headers (`Authorization`, `x-api-key`, `anthropic-version`, `anthropic-beta`, `OpenAI-Organization`, `OpenAI-Project`) are forwarded upstream, and SSE streaming responses pass through untouched.

## Pausing & Resuming Protection (`/settings`)

If GhostGlass blocks or over-redacts something you know is safe, override it temporarily from **`/settings`**, without restarting or editing `config.yaml`:

- **Unlocking:** When `ghostglass serve` starts, it prints a random control token and a one-click link (`http://127.0.0.1:8080/settings#<token>`) to your terminal. Opening the link unlocks the page and clears `#<token>` from the address bar; you can also paste the token into `/settings` directly. The token lives only in memory (never written to disk), and mutating API calls also enforce a localhost `Origin` check.
- **Timed pause (`1m` / `5m` / `15m`):** Forwards HTTP requests and Gemini Live frames/text unredacted until the timer expires, then automatically resumes enforcing. `/dashboard` displays a warning banner while paused.
- **Next request only:** Lets the very next HTTP request through unredacted, then resumes. Ignored by Gemini Live so high-frequency video frames cannot consume it.
- **Allow once queue:** Recently blocked or redacted items appear in `/settings` for 5 minutes (metadata and SHA-256 prefix only). Clicking **Allow once** lets the next matching retry of that exact image or request through unmodified (bypassing the redaction cache), then enforces again.
- **Resume now:** Immediately re-enables protection and clears any active pause. All overrides live strictly in memory—restarting GhostGlass always resumes enforcing.

For scripting, pass the token in the `X-GhostGlass-Token` header:

```bash
curl -X POST http://127.0.0.1:8080/api/settings/pause \
  -H "X-GhostGlass-Token: $GHOSTGLASS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"duration_seconds": 300}'

curl -X POST http://127.0.0.1:8080/api/settings/resume \
  -H "X-GhostGlass-Token: $GHOSTGLASS_TOKEN"
```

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
- Only the listed endpoints are proxied: the three message APIs, `/v1/messages/count_tokens`, `GET /v1/models` and Gemini Live.
- Tested end to end with Freefall and a local model. The Anthropic, OpenAI Responses and Gemini Live paths are covered by automated tests.
- Works transparently for API/OSS agents configured via custom base URLs; **cannot** directly intercept OS-native screen capture agents (e.g., OpenAI Skydive).

## Contributing
Issues and pull requests are welcome. Before opening a pull request, run:

```bash
.venv/bin/pytest -v
.venv/bin/ruff check src tests scripts
```

Use made-up secrets in tests, fixtures and bug reports, never real ones. The website lives in `site/` and needs no build step.

## Security
If something sensitive gets past GhostGlass, see [SECURITY.md](SECURITY.md).

## License
[MIT](LICENSE)
