#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "Installing GhostGlass in $ROOT_DIR..."

# 1. Find a Python 3.11+ interpreter
PYTHON_BIN=""
for candidate in python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
      PYTHON_BIN="$(command -v "$candidate")"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo "Error: Python 3.11+ is required. Install it with: brew install python@3.12" >&2
  exit 1
fi

# 2. Create .venv and install ghostglass
if command -v uv >/dev/null 2>&1; then
  [ -d .venv ] || uv venv --python "$PYTHON_BIN" .venv
  uv pip install --python .venv/bin/python -e .
else
  [ -d .venv ] || "$PYTHON_BIN" -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -e .
fi

# 3. Compile native macOS Vision OCR worker if on macOS
if [ "$(uname -s)" = "Darwin" ]; then
  if ! command -v swiftc >/dev/null 2>&1; then
    echo "Error: swiftc not found. Install Xcode Command Line Tools: xcode-select --install" >&2
    exit 1
  fi
  mkdir -p bin
  swiftc swift/vision_worker.swift -O -o bin/vision_worker
  echo "Built native macOS Vision worker: bin/vision_worker"
fi

# 4. Create default config.yaml if missing
if [ ! -f config.yaml ] && [ -f config.example.yaml ]; then
  cp config.example.yaml config.yaml
  echo "Created config.yaml from config.example.yaml"
fi

echo ""
echo "GhostGlass is ready!"
echo "  Start proxy:  .venv/bin/ghostglass serve"
echo "  Test image:   .venv/bin/ghostglass test fixtures/terminal_dark_1x.png --out /tmp/redacted.png"
echo "  View stats:   .venv/bin/ghostglass stats"
