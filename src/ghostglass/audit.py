"""Metadata-only audit logger (SQLite or JSONL). Never stores raw secrets or images."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from ghostglass.payload_walker import AuditEvent


def _day_window(end: str, days: int = 14) -> dict[str, int]:
    """Zero-filled ISO dates, oldest first, ending on `end`."""
    last = date.fromisoformat(end)
    return {(last - timedelta(days=n)).isoformat(): 0 for n in range(days - 1, -1, -1)}


def empty_summary() -> dict[str, Any]:
    return {
        "total_events": 0,
        "redactions_today": 0,
        "by_category": {},
        "by_day": _day_window(datetime.now(UTC).date().isoformat()),
        "avg_latency_ms": 0.0,
        "cache_hit_rate": 0.0,
    }


class AuditLogger:
    """Thread-safe metadata-only audit log supporting SQLite and JSONL backends."""

    def __init__(
        self,
        path: str | Path,
        *,
        backend: Literal["sqlite", "jsonl"] = "sqlite",
        store_bboxes: bool = True,
        enabled: bool = True,
    ) -> None:
        self.path = Path(path).expanduser()
        self.backend = backend
        self.store_bboxes = store_bboxes
        self.enabled = enabled
        self._lock = threading.Lock()
        if self.enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.backend == "sqlite":
                self._init_sqlite()

    def _init_sqlite(self) -> None:
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS redaction_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    model TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    category TEXT NOT NULL,
                    count INTEGER NOT NULL,
                    latency_ms REAL NOT NULL,
                    cache_hit INTEGER NOT NULL,
                    bbox_json TEXT
                )
                """
            )
            conn.commit()

    def record_events(self, events: list[AuditEvent]) -> None:
        if not self.enabled or not events:
            return
        now_iso = datetime.now(UTC).isoformat()
        with self._lock:
            if self.backend == "sqlite":
                rows = [
                    (
                        now_iso,
                        ev.endpoint,
                        ev.model,
                        ev.media_type,
                        ev.category,
                        ev.count,
                        ev.latency_ms,
                        1 if ev.cache_hit else 0,
                        json.dumps(list(ev.bbox)) if (self.store_bboxes and ev.bbox) else None,
                    )
                    for ev in events
                ]
                with sqlite3.connect(self.path) as conn:
                    conn.executemany(
                        """
                        INSERT INTO redaction_events
                            (timestamp, endpoint, model, media_type, category, count,
                             latency_ms, cache_hit, bbox_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows,
                    )
                    conn.commit()
            else:
                with self.path.open("a", encoding="utf-8") as fh:
                    for ev in events:
                        record: dict[str, Any] = {
                            "timestamp": now_iso,
                            "endpoint": ev.endpoint,
                            "model": ev.model,
                            "media_type": ev.media_type,
                            "category": ev.category,
                            "count": ev.count,
                            "latency_ms": ev.latency_ms,
                            "cache_hit": ev.cache_hit,
                        }
                        if self.store_bboxes and ev.bbox is not None:
                            record["bbox"] = list(ev.bbox)
                        fh.write(json.dumps(record) + "\n")

    def summarize(self, *, day_prefix: str | None = None) -> dict[str, Any]:
        """Compute aggregate statistics from recorded metadata."""
        today = day_prefix or datetime.now(UTC).strftime("%Y-%m-%d")
        if not self.enabled or not self.path.exists():
            return empty_summary()

        records: list[dict[str, Any]] = []
        with self._lock:
            if not self.path.exists():
                return empty_summary()
            if self.backend == "sqlite":
                with sqlite3.connect(self.path) as conn:
                    conn.row_factory = sqlite3.Row
                    rows = conn.execute(
                        "SELECT timestamp, media_type, category, count, latency_ms, cache_hit "
                        "FROM redaction_events"
                    ).fetchall()
                    records = [dict(r) for r in rows]
            else:
                for line in self.path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line:
                        records.append(json.loads(line))

        by_category: dict[str, int] = {}
        redactions_today = 0
        by_day = _day_window(today)
        # One entry per image: its boxes share a timestamp and latency.
        images: dict[tuple[str, float], bool] = {}

        for rec in records:
            timestamp = str(rec.get("timestamp", ""))
            cached = bool(rec.get("cache_hit"))
            if rec.get("media_type") == "image":
                images[(timestamp, float(rec.get("latency_ms", 0.0)))] = cached
            # Agents resend history every turn; count each secret only when first seen.
            if cached:
                continue
            cnt = int(rec.get("count", 0))
            cat = str(rec.get("category", "UNKNOWN"))
            by_category[cat] = by_category.get(cat, 0) + cnt
            if timestamp.startswith(today):
                redactions_today += cnt
            if timestamp[:10] in by_day:
                by_day[timestamp[:10]] += cnt

        latencies = [latency for (_, latency), cached in images.items() if not cached]
        hits = sum(images.values())

        return {
            "total_events": len(records),
            "redactions_today": redactions_today,
            "by_category": dict(sorted(by_category.items())),
            "by_day": by_day,
            "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
            "cache_hit_rate": round(hits / len(images), 4) if images else 0.0,
        }

    def recent_events(self, limit: int = 25) -> list[dict[str, Any]]:
        """Return newest-first metadata-only redaction events."""
        if not self.enabled or limit <= 0:
            return []

        with self._lock:
            if not self.path.exists():
                return []
            if self.backend == "sqlite":
                with sqlite3.connect(self.path) as conn:
                    conn.row_factory = sqlite3.Row
                    rows = conn.execute(
                        """
                        SELECT timestamp, endpoint, model, media_type, category,
                               count, latency_ms, cache_hit, bbox_json
                        FROM redaction_events
                        ORDER BY id DESC
                        LIMIT ?
                        """,
                        (limit,),
                    ).fetchall()
                out: list[dict[str, Any]] = []
                for r in rows:
                    bbox_val = json.loads(r["bbox_json"]) if r["bbox_json"] else None
                    out.append(
                        {
                            "timestamp": r["timestamp"],
                            "endpoint": r["endpoint"],
                            "model": r["model"],
                            "media_type": r["media_type"],
                            "category": r["category"],
                            "count": int(r["count"]),
                            "latency_ms": round(float(r["latency_ms"]), 2),
                            "cache_hit": bool(r["cache_hit"]),
                            "bbox": bbox_val,
                        }
                    )
                return out

            lines = [
                ln.strip()
                for ln in self.path.read_text(encoding="utf-8").splitlines()
                if ln.strip()
            ]
        records = [json.loads(ln) for ln in lines[-limit:]]
        records.reverse()
        for rec in records:
            rec["latency_ms"] = round(float(rec.get("latency_ms", 0.0)), 2)
            rec["cache_hit"] = bool(rec.get("cache_hit", False))
            rec.setdefault("bbox", None)
        return records
