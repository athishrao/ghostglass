"""In-memory runtime policy for timed pause and allow-once overrides.

Intentionally never persisted to disk: restarting GhostGlass always resumes
enforcing protection.
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MAX_PAUSE_SECONDS = 3600.0
DEFAULT_PENDING_TTL_SECONDS = 300.0
DEFAULT_ALLOW_ONCE_TTL_SECONDS = 300.0
DEFAULT_MAX_PENDING = 50


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def write_control_token(token: str, path: Path) -> None:
    """Write a local control token with owner-only permissions (0600)."""
    target = path.expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, f"{token}\n".encode())
    finally:
        os.close(fd)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass


@dataclass(slots=True)
class PendingItem:
    """Metadata-only record of a blocked or redacted item eligible for allow-once."""

    id: str
    sha256: str
    kind: str  # "image" | "request" | "ws_frame"
    reason: str
    route: str
    categories: list[str]
    created_at: str
    expires_at_mono: float

    def to_dict(self, *, now_mono: float) -> dict[str, Any]:
        return {
            "id": self.id,
            "sha256_prefix": self.sha256[:12],
            "kind": self.kind,
            "reason": self.reason,
            "route": self.route,
            "categories": list(self.categories),
            "created_at": self.created_at,
            "expires_in_seconds": max(0, int(round(self.expires_at_mono - now_mono))),
        }


class RuntimePolicy:
    """Thread-safe in-memory state for timed pause and single-use hash overrides."""

    def __init__(
        self,
        *,
        control_token: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_pending: int = DEFAULT_MAX_PENDING,
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._max_pending = max(1, max_pending)
        self.control_token = control_token or secrets.token_urlsafe(24)

        self._pause_until: float | None = None
        self._pause_next_request: bool = False
        self._allow_once_hashes: dict[str, float] = {}
        self._pending: OrderedDict[str, PendingItem] = OrderedDict()

    def _prune_locked(self, now: float) -> None:
        if self._pause_until is not None and now >= self._pause_until:
            self._pause_until = None
        expired_hashes = [h for h, exp in self._allow_once_hashes.items() if now >= exp]
        for h in expired_hashes:
            del self._allow_once_hashes[h]
        expired_ids = [pid for pid, item in self._pending.items() if now >= item.expires_at_mono]
        for pid in expired_ids:
            del self._pending[pid]

    def pause(self, duration_seconds: float) -> dict[str, Any]:
        """Pause enforcement for duration_seconds, auto-resuming afterward."""
        if duration_seconds <= 0:
            raise ValueError("duration_seconds must be positive")
        clamped = min(float(duration_seconds), MAX_PAUSE_SECONDS)
        with self._lock:
            now = self._clock()
            self._pause_until = now + clamped
            self._pause_next_request = False
            return self._snapshot_locked(now)

    def pause_next_request(self) -> dict[str, Any]:
        """Allow the very next request/frame through unredacted, then resume."""
        with self._lock:
            now = self._clock()
            self._pause_until = None
            self._pause_next_request = True
            return self._snapshot_locked(now)

    def resume(self) -> dict[str, Any]:
        """Immediately resume enforcing protection."""
        with self._lock:
            now = self._clock()
            self._pause_until = None
            self._pause_next_request = False
            return self._snapshot_locked(now)

    def should_bypass(self, *, consume: bool = True, allow_next_request: bool = True) -> bool:
        """True if protection is currently paused (or next-request override is armed)."""
        with self._lock:
            now = self._clock()
            self._prune_locked(now)
            if self._pause_until is not None:
                return True
            if allow_next_request and self._pause_next_request:
                if consume:
                    self._pause_next_request = False
                return True
            return False

    def record_pending(
        self,
        *,
        sha256: str,
        kind: str,
        reason: str,
        route: str = "",
        categories: list[str] | None = None,
        ttl_seconds: float = DEFAULT_PENDING_TTL_SECONDS,
    ) -> PendingItem:
        """Add or refresh a metadata-only pending item eligible for allow-once."""
        unique_cats = sorted(set(categories or []))
        with self._lock:
            now = self._clock()
            self._prune_locked(now)
            for item_id, existing in self._pending.items():
                if existing.sha256 == sha256 and existing.kind == kind:
                    existing.reason = reason
                    existing.route = route or existing.route
                    existing.categories = unique_cats or existing.categories
                    existing.created_at = _utc_now_iso()
                    existing.expires_at_mono = now + ttl_seconds
                    self._pending.move_to_end(item_id)
                    return existing

            item_id = secrets.token_hex(6)
            item = PendingItem(
                id=item_id,
                sha256=sha256,
                kind=kind,
                reason=reason,
                route=route,
                categories=unique_cats,
                created_at=_utc_now_iso(),
                expires_at_mono=now + ttl_seconds,
            )
            self._pending[item_id] = item
            while len(self._pending) > self._max_pending:
                self._pending.popitem(last=False)
            return item

    def list_pending(self) -> list[dict[str, Any]]:
        """Return unexpired pending items, newest first."""
        with self._lock:
            now = self._clock()
            self._prune_locked(now)
            return [item.to_dict(now_mono=now) for item in reversed(self._pending.values())]

    def dismiss_pending(self, item_id: str) -> bool:
        """Remove a pending item without allowing it."""
        with self._lock:
            now = self._clock()
            self._prune_locked(now)
            return self._pending.pop(item_id, None) is not None

    def allow_once(
        self,
        item_id: str,
        *,
        ttl_seconds: float = DEFAULT_ALLOW_ONCE_TTL_SECONDS,
    ) -> dict[str, Any] | None:
        """Promote a pending item to a single-use allow-once hash."""
        with self._lock:
            now = self._clock()
            self._prune_locked(now)
            item = self._pending.pop(item_id, None)
            if item is None:
                return None
            self._allow_once_hashes[item.sha256] = now + ttl_seconds
            return {
                "id": item.id,
                "sha256_prefix": item.sha256[:12],
                "kind": item.kind,
                "expires_in_seconds": int(round(ttl_seconds)),
            }

    def consume_allow_once(self, sha256: str) -> bool:
        """Consume a single-use allow-once hash if present and unexpired."""
        with self._lock:
            now = self._clock()
            self._prune_locked(now)
            return self._allow_once_hashes.pop(sha256, None) is not None

    def _snapshot_locked(self, now: float) -> dict[str, Any]:
        self._prune_locked(now)
        if self._pause_until is not None:
            mode = "paused"
            remaining = max(0, int(round(self._pause_until - now)))
        elif self._pause_next_request:
            mode = "paused"
            remaining = None
        else:
            mode = "enforce"
            remaining = 0
        return {
            "mode": mode,
            "pause_next_request": self._pause_next_request,
            "remaining_seconds": remaining,
            "pending_count": len(self._pending),
            "allow_once_active_count": len(self._allow_once_hashes),
        }

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable metadata-only summary of runtime state."""
        with self._lock:
            return self._snapshot_locked(self._clock())
