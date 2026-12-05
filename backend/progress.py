"""Thread-safe, bounded progress snapshots for synchronous compute endpoints.

The registry deliberately stores observed computation milestones only.  It does
not estimate remaining wall time or advance percentages from a timer.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import re
import threading
import time
from typing import Any


_PROGRESS_ID = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_TERMINAL_STATES = {"completed", "failed"}


class ProgressIdError(ValueError):
    """Raised when a client-supplied progress identifier is unsafe."""


class ProgressConflictError(RuntimeError):
    """Raised when the same identifier already names an active computation."""


def validate_progress_id(value: Any) -> str | None:
    """Return a normalized optional identifier or raise ``ProgressIdError``."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise ProgressIdError("progress_id must be a string")
    candidate = value.strip()
    if not _PROGRESS_ID.fullmatch(candidate):
        raise ProgressIdError(
            "progress_id must contain 8-128 ASCII letters, digits, '_' or '-'"
        )
    return candidate


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProgressRegistry:
    """In-memory progress registry with terminal-entry TTL and a hard bound."""

    def __init__(self, *, max_entries: int = 512, ttl_seconds: float = 900.0) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self.max_entries = int(max_entries)
        self.ttl_seconds = float(ttl_seconds)
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, Any]] = {}

    def _cleanup_locked(self, now_mono: float) -> None:
        expired = [
            key
            for key, entry in self._entries.items()
            if entry["state"] in _TERMINAL_STATES
            and now_mono - float(entry["_updated_mono"]) >= self.ttl_seconds
        ]
        for key in expired:
            self._entries.pop(key, None)
        if len(self._entries) < self.max_entries:
            return
        terminal = sorted(
            (
                (float(entry["_updated_mono"]), key)
                for key, entry in self._entries.items()
                if entry["state"] in _TERMINAL_STATES
            )
        )
        for _, key in terminal:
            if len(self._entries) < self.max_entries:
                break
            self._entries.pop(key, None)

    @staticmethod
    def _public(entry: dict[str, Any]) -> dict[str, Any]:
        return deepcopy({key: value for key, value in entry.items() if not key.startswith("_")})

    def start(self, progress_id: str, operation: str, *, total_units: int = 1) -> dict[str, Any]:
        progress_id = validate_progress_id(progress_id) or ""
        if not operation:
            raise ValueError("operation is required")
        now_mono = time.monotonic()
        now = _utc_now()
        with self._lock:
            self._cleanup_locked(now_mono)
            existing = self._entries.get(progress_id)
            if existing is not None and existing["state"] not in _TERMINAL_STATES:
                raise ProgressConflictError("progress_id already names an active computation")
            if existing is None and len(self._entries) >= self.max_entries:
                raise ProgressConflictError("progress registry is full of active computations")
            entry = {
                "progress_id": progress_id,
                "operation": str(operation),
                "state": "queued",
                "stage": "queued",
                "stage_label": "请求已进入计算队列",
                "percent": 0.0,
                "completed_units": 0,
                "total_units": max(1, int(total_units)),
                "cache": {"hit_count": 0, "miss_count": 0},
                "active_variant": None,
                "started_at": now,
                "updated_at": now,
                "_updated_mono": now_mono,
            }
            self._entries[progress_id] = entry
            return self._public(entry)

    def update(self, progress_id: str, *, percent: float | None = None, **fields: Any) -> dict[str, Any] | None:
        now_mono = time.monotonic()
        now = _utc_now()
        with self._lock:
            entry = self._entries.get(progress_id)
            if entry is None or entry["state"] in _TERMINAL_STATES:
                return None
            if percent is not None:
                observed = max(0.0, min(99.9, float(percent)))
                entry["percent"] = max(float(entry["percent"]), observed)
            fields = dict(fields)
            if isinstance(fields.get("completed_units"), (int, float)) and isinstance(
                entry.get("completed_units"), (int, float)
            ):
                fields["completed_units"] = max(
                    entry["completed_units"], fields["completed_units"]
                )
            if isinstance(fields.get("total_units"), (int, float)) and isinstance(
                entry.get("total_units"), (int, float)
            ):
                fields["total_units"] = max(entry["total_units"], fields["total_units"])
            entry.update(fields)
            entry["state"] = str(fields.get("state") or "running")
            entry["updated_at"] = now
            entry["_updated_mono"] = now_mono
            return self._public(entry)

    def complete(self, progress_id: str, **fields: Any) -> dict[str, Any] | None:
        return self._finish(progress_id, "completed", 100.0, fields)

    def fail(self, progress_id: str, error: dict[str, Any] | str, **fields: Any) -> dict[str, Any] | None:
        fields = {**fields, "error": deepcopy(error)}
        with self._lock:
            entry = self._entries.get(progress_id)
            percent = float(entry["percent"]) if entry is not None else 0.0
        return self._finish(progress_id, "failed", percent, fields)

    def _finish(self, progress_id: str, state: str, percent: float, fields: dict[str, Any]) -> dict[str, Any] | None:
        now_mono = time.monotonic()
        now = _utc_now()
        with self._lock:
            entry = self._entries.get(progress_id)
            if entry is None:
                return None
            entry.update(fields)
            entry["state"] = state
            entry["percent"] = float(percent)
            entry["finished_at"] = now
            entry["updated_at"] = now
            entry["_updated_mono"] = now_mono
            return self._public(entry)

    def get(self, progress_id: str) -> dict[str, Any] | None:
        progress_id = validate_progress_id(progress_id) or ""
        now_mono = time.monotonic()
        with self._lock:
            self._cleanup_locked(now_mono)
            entry = self._entries.get(progress_id)
            return None if entry is None else self._public(entry)

    def size(self) -> int:
        with self._lock:
            self._cleanup_locked(time.monotonic())
            return len(self._entries)
