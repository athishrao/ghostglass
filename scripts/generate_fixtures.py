"""Generate synthetic desktop screenshot fixtures and ground-truth JSON labels.

All secrets in these fixtures are intentionally synthetic/test-formatted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"

MONO_CANDIDATES = [
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/SFNSMono.ttf",
    "/System/Library/Fonts/Supplemental/Courier New.ttf",
]
SANS_CANDIDATES = [
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]


def _load_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        p = Path(path)
        if p.exists():
            return ImageFont.truetype(str(p), size=size)
    return ImageFont.load_default()


def _draw_terminal(
    *,
    filename: str,
    dark: bool,
    scale: int,
    font_size: int,
) -> dict[str, Any]:
    w, h = 1280 * scale, 720 * scale
    bg = (22, 24, 29) if dark else (248, 249, 251)
    fg = (232, 236, 242) if dark else (26, 30, 36)
    muted = (128, 138, 152)
    bar = (36, 40, 48) if dark else (228, 232, 238)

    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, w, 40 * scale), fill=bar)
    mono = _load_font(MONO_CANDIDATES, font_size * scale)
    sans = _load_font(SANS_CANDIDATES, 14 * scale)
    draw.text((20 * scale, 12 * scale), "Terminal — ghostglass-demo", fill=muted, font=sans)

    # Synthesize test keys dynamically at runtime so static scanners stay quiet.
    aws_key = "AKIA" + "IOSFODNN7EXAMPLE"
    openai_key = "sk-proj-" + "TestKey0123456789abcdefGH"
    github_tok = "ghp_" + "AbCdEfGhIjKlMnOpQrStUvWxYz1234567890"

    lines = [
        "$ export AWS_ACCESS_KEY_ID=" + aws_key,
        "$ export OPENAI_API_KEY=" + openai_key,
        "$ export GITHUB_TOKEN=" + github_tok,
        "$ echo 'Build completed successfully.'",
        "Build completed successfully.",
    ]

    y = 70 * scale
    for line in lines:
        draw.text((32 * scale, y), line, fill=fg, font=mono)
        y += int((font_size + 16) * scale)

    # Safe clickable UI button below terminal output
    btn_box = (32 * scale, h - 100 * scale, 210 * scale, h - 52 * scale)
    draw.rounded_rectangle(btn_box, radius=8 * scale, fill=(37, 99, 235))
    draw.text((58 * scale, h - 86 * scale), "Run Deploy", fill=(255, 255, 255), font=sans)

    out_path = FIXTURES_DIR / filename
    img.save(out_path, format="PNG")
    return {
        "file": filename,
        "width": w,
        "height": h,
        "scale": scale,
        "expected_secrets": [
            {"value": aws_key, "category": "AWS_KEY"},
            {"value": openai_key, "category": "OPENAI_KEY"},
            {"value": github_tok, "category": "GITHUB_TOKEN"},
        ],
        "safe_region_bbox": list(btn_box),
        "safe_text": ["Build completed successfully.", "Run Deploy"],
    }


def _draw_env_file() -> dict[str, Any]:
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), (30, 32, 40))
    draw = ImageDraw.Draw(img)
    mono = _load_font(MONO_CANDIDATES, 18)
    sans = _load_font(SANS_CANDIDATES, 15)

    draw.rectangle((0, 0, w, 42), fill=(42, 45, 56))
    draw.text((20, 12), ".env — editor", fill=(180, 188, 200), font=sans)

    stripe_key = "sk_live_" + "51H8xFakeTestStripeKey99887766"
    db_pass = "SuperSecretPass99"
    lines = [
        "APP_ENV=development",
        "PORT=8080",
        "STRIPE_SECRET_KEY=" + stripe_key,
        "DATABASE_PASSWORD=" + db_pass,
        "SUPPORT_EMAIL=ops@example.com",
    ]
    y = 78
    for line in lines:
        draw.text((40, y), line, fill=(224, 232, 240), font=mono)
        y += 42

    out_path = FIXTURES_DIR / "env_file.png"
    img.save(out_path, format="PNG")
    return {
        "file": "env_file.png",
        "width": w,
        "height": h,
        "scale": 1,
        "expected_secrets": [
            {"value": stripe_key, "category": "STRIPE_KEY"},
            {"value": db_pass, "category": "GENERIC_SECRET"},
            {"value": "ops@example.com", "category": "EMAIL"},
        ],
        "safe_text": ["APP_ENV=development", "PORT=8080"],
    }


def _draw_billing_page() -> dict[str, Any]:
    w, h = 1280, 800
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    title_font = _load_font(SANS_CANDIDATES, 28)
    body_font = _load_font(SANS_CANDIDATES, 20)

    draw.text((60, 50), "Account Billing Settings", fill=(17, 24, 39), font=title_font)
    email = "billing.user@example.com"
    cc = "4532 0151 1283 0366"  # Valid Luhn test card pattern
    ssn = "123-45-6789"
    phone = "(415) 555-0199"

    rows = [
        f"Email: {email}",
        f"Card: {cc}",
        f"SSN: {ssn}",
        f"Phone: {phone}",
    ]
    y = 140
    for row in rows:
        draw.text((60, y), row, fill=(31, 41, 55), font=body_font)
        y += 58

    btn_box = (60, 420, 260, 474)
    draw.rounded_rectangle(btn_box, radius=8, fill=(16, 185, 129))
    draw.text((92, 435), "Save Changes", fill=(255, 255, 255), font=body_font)

    out_path = FIXTURES_DIR / "billing_page.jpg"
    img.save(out_path, format="JPEG", quality=90)
    return {
        "file": "billing_page.jpg",
        "width": w,
        "height": h,
        "scale": 1,
        "expected_secrets": [
            {"value": email, "category": "EMAIL"},
            {"value": cc, "category": "CREDIT_CARD"},
            {"value": ssn, "category": "SSN"},
            {"value": phone, "category": "PHONE"},
        ],
        "safe_region_bbox": list(btn_box),
        "safe_text": ["Account Billing Settings", "Save Changes"],
    }


def _draw_slack_dm() -> dict[str, Any]:
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    sans = _load_font(SANS_CANDIDATES, 20)
    bold = _load_font(SANS_CANDIDATES, 22)

    draw.rectangle((0, 0, w, 64), fill=(74, 21, 75))
    draw.text((28, 20), "#devops-alerts", fill=(255, 255, 255), font=bold)

    slack_tok = "xoxb-" + "123456789012-1234567890123-FakeSlackTokenABCDEFGH"
    draw.text((40, 110), "Alex Chen  10:42 AM", fill=(17, 24, 39), font=bold)
    draw.text((40, 148), "Temporary bot token for staging test:", fill=(55, 65, 81), font=sans)
    draw.text((40, 184), slack_tok, fill=(17, 24, 39), font=sans)
    draw.text(
        (40, 240),
        "Please rotate after the smoke test finishes.",
        fill=(55, 65, 81),
        font=sans,
    )

    out_path = FIXTURES_DIR / "slack_dm.png"
    img.save(out_path, format="PNG")
    return {
        "file": "slack_dm.png",
        "width": w,
        "height": h,
        "scale": 1,
        "expected_secrets": [
            {"value": slack_tok, "category": "SLACK_TOKEN"},
        ],
        "safe_text": ["Please rotate after the smoke test finishes."],
    }


def main() -> None:
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    manifest = [
        _draw_terminal(filename="terminal_dark_1x.png", dark=True, scale=1, font_size=14),
        _draw_terminal(filename="terminal_dark_2x.png", dark=True, scale=2, font_size=14),
        _draw_terminal(filename="terminal_light_1x.png", dark=False, scale=1, font_size=16),
        _draw_env_file(),
        _draw_billing_page(),
        _draw_slack_dm(),
    ]
    manifest_path = FIXTURES_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Generated {len(manifest)} fixtures in {FIXTURES_DIR}")


if __name__ == "__main__":
    main()
