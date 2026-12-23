"""Typed YAML configuration loader for GhostGlass."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65535)


class UpstreamsConfig(BaseModel):
    openai: str = "https://api.openai.com"
    anthropic: str = "https://api.anthropic.com"
    gemini: str = "https://generativelanguage.googleapis.com"
    timeout_seconds: float = Field(default=120.0, gt=0)
    routes: dict[str, str] = Field(default_factory=dict)

    @field_validator("openai", "anthropic", "gemini")
    @classmethod
    def strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("routes")
    @classmethod
    def normalize_route_values(cls, value: dict[str, str]) -> dict[str, str]:
        return {k: v.rstrip("/") for k, v in value.items()}

    def resolve_base_url(self, path: str) -> str:
        """Return upstream base URL for a given API route path."""
        if path in self.routes:
            return self.routes[path]
        if path.startswith("/v1/messages"):
            return self.routes.get("/v1/messages", self.anthropic)
        if path in {"/v1/chat/completions", "/v1/responses"}:
            return self.openai
        raise ValueError(f"Unsupported proxy route: {path}")


class RedactionConfig(BaseModel):
    on_error: Literal["block", "passthrough"] = "block"
    remote_image_policy: Literal["block", "passthrough"] = "block"
    text_enabled: bool = True
    image_enabled: bool = True
    box_padding_px: int = Field(default=4, ge=0)
    cache_max_entries: int = Field(default=128, ge=0)


class OCRConfig(BaseModel):
    backend: Literal["vision", "none"] = "vision"
    worker_path: str = "bin/vision_worker"
    recognition_level: Literal["fast", "accurate"] = "accurate"
    timeout_seconds: float = Field(default=5.0, gt=0)


class CustomPattern(BaseModel):
    name: str
    pattern: str


class RulesConfig(BaseModel):
    custom_patterns: list[CustomPattern] = Field(default_factory=list)
    deny_keywords: list[str] = Field(default_factory=list)
    allowlist: list[str] = Field(default_factory=list)


class AuditConfig(BaseModel):
    enabled: bool = True
    backend: Literal["sqlite", "jsonl"] = "sqlite"
    path: str = "~/.ghostglass/audit.db"
    store_bboxes: bool = True


class GhostGlassConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    upstreams: UpstreamsConfig = Field(default_factory=UpstreamsConfig)
    redaction: RedactionConfig = Field(default_factory=RedactionConfig)
    ocr: OCRConfig = Field(default_factory=OCRConfig)
    rules: RulesConfig = Field(default_factory=RulesConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)


def load_config(path: str | Path | None = None) -> GhostGlassConfig:
    """Load GhostGlass configuration from a YAML file, or return defaults if omitted."""
    if path is None:
        return GhostGlassConfig()
    config_path = Path(path).expanduser()
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if raw is None:
        return GhostGlassConfig()
    if not isinstance(raw, dict):
        raise ValueError("Configuration root must be a YAML mapping")
    return GhostGlassConfig.model_validate(raw)
