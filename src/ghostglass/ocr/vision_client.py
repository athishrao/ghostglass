"""Persistent subprocess client for the macOS Vision Swift OCR worker."""

from __future__ import annotations

import base64
import json
import subprocess
import threading
import uuid
from pathlib import Path

from ghostglass.ocr.base import NormalizedBBox, OCRError, OCRLine, OCRRangeBox, OCRResult


class VisionOCRClient:
    """Manages a warm persistent Swift Vision worker over stdin/stdout JSON."""

    def __init__(
        self,
        worker_path: str | Path = "bin/vision_worker",
        *,
        default_recognition_level: str = "accurate",
        default_timeout_seconds: float = 5.0,
    ) -> None:
        self.worker_path = Path(worker_path)
        self.default_recognition_level = default_recognition_level
        self.default_timeout_seconds = default_timeout_seconds
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def _start_locked(self) -> subprocess.Popen[str]:
        if not self.worker_path.exists():
            raise OCRError(f"Vision worker binary not found: {self.worker_path}")
        proc = subprocess.Popen(
            [str(self.worker_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,  # never read, so a pipe would fill and hang
            text=True,
            bufsize=1,
        )
        self._proc = proc
        return proc

    def _ensure_worker_locked(self) -> subprocess.Popen[str]:
        if self._proc is None or self._proc.poll() is not None:
            return self._start_locked()
        return self._proc

    def _kill_locked(self) -> None:
        if self._proc is not None:
            try:
                self._proc.kill()
                self._proc.wait(timeout=2.0)
            except Exception:
                pass
            finally:
                self._proc = None

    def _send_and_read(
        self,
        proc: subprocess.Popen[str],
        request_line: str,
        timeout_seconds: float,
    ) -> str:
        assert proc.stdin is not None
        assert proc.stdout is not None

        result: dict[str, str | BaseException] = {}

        def _io() -> None:
            try:
                proc.stdin.write(request_line + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                result["line"] = line
            except BaseException as exc:  # pragma: no cover - defensive IO guard
                result["error"] = exc

        thread = threading.Thread(target=_io, daemon=True)
        thread.start()
        thread.join(timeout=timeout_seconds)

        if thread.is_alive():
            self._kill_locked()
            raise OCRError(f"Vision worker timed out after {timeout_seconds:.2f}s")
        if "error" in result:
            self._kill_locked()
            raise OCRError(f"Vision worker IO error: {type(result['error']).__name__}")
        line = str(result.get("line", ""))
        if not line:
            self._kill_locked()
            raise OCRError("Vision worker exited unexpectedly")
        return line

    def recognize(
        self,
        image_bytes: bytes,
        *,
        recognition_level: str | None = None,
        timeout_seconds: float | None = None,
    ) -> OCRResult:
        """Send raw image bytes to the persistent Vision worker and parse OCRResult."""
        level = recognition_level or self.default_recognition_level
        timeout = timeout_seconds or self.default_timeout_seconds
        req_id = uuid.uuid4().hex
        payload = json.dumps(
            {
                "id": req_id,
                "image_base64": base64.b64encode(image_bytes).decode("ascii"),
                "recognition_level": level,
            }
        )

        with self._lock:
            proc = self._ensure_worker_locked()
            try:
                raw_line = self._send_and_read(proc, payload, timeout)
            except OCRError:
                # One clean restart retry if the worker died mid-stream.
                proc = self._ensure_worker_locked()
                raw_line = self._send_and_read(proc, payload, timeout)

        try:
            data = json.loads(raw_line)
        except ValueError as exc:
            raise OCRError("Vision worker returned invalid JSON") from exc

        if not data.get("ok"):
            raise OCRError(f"Vision OCR failed: {data.get('error', 'unknown error')}")

        lines: list[OCRLine] = []
        for item in data.get("lines", []):
            raw_bbox = item["bbox"]
            bbox = NormalizedBBox(
                x=float(raw_bbox["x"]),
                y=float(raw_bbox["y"]),
                width=float(raw_bbox["width"]),
                height=float(raw_bbox["height"]),
            )
            token_boxes: list[OCRRangeBox] = []
            for tb in item.get("token_boxes", []):
                tb_bbox = tb["bbox"]
                token_boxes.append(
                    OCRRangeBox(
                        start=int(tb["start"]),
                        end=int(tb["end"]),
                        bbox=NormalizedBBox(
                            x=float(tb_bbox["x"]),
                            y=float(tb_bbox["y"]),
                            width=float(tb_bbox["width"]),
                            height=float(tb_bbox["height"]),
                        ),
                    )
                )
            lines.append(
                OCRLine(
                    text=str(item["text"]),
                    confidence=float(item.get("confidence", 0.0)),
                    bbox=bbox,
                    token_boxes=token_boxes,
                )
            )

        return OCRResult(
            width=int(data["width"]),
            height=int(data["height"]),
            lines=lines,
            latency_ms=float(data.get("latency_ms", 0.0)),
        )

    def close(self) -> None:
        with self._lock:
            self._kill_locked()
