"""Tiny persistent wall-clock cooldown store for rate-limited AI/STT models.

Stores ONLY `{model_or_stt_spec: unix_expiry_ts}` (never API keys or prompts)
so restarting ATLAS immediately skips exhausted daily-quota (`429 RPD`) models
in 0 ms instead of wasting 3-6 s re-probing them.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path


class CooldownStore:
    """Thread-safe JSON map of active provider cooldowns backed by wall-clock epoch."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._until: dict[str, float] = {}
        self._load()

    def _load(self) -> None:
        if self._path is None or not self._path.is_file():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                now = time.time()
                self._until = {
                    str(k): float(v)
                    for k, v in raw.items()
                    if isinstance(v, (int, float)) and float(v) > now
                }
        except Exception:
            self._until = {}

    def _save_unlocked(self) -> None:
        if self._path is None:
            return
        try:
            now = time.time()
            active = {k: round(v, 1) for k, v in self._until.items() if v > now}
            self._until = active
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(active, sort_keys=True), encoding="utf-8")
        except Exception:
            pass

    def set(self, key: str, seconds: float) -> None:
        if not key or seconds <= 0:
            return
        with self._lock:
            self._until[str(key)] = time.time() + min(3600.0, float(seconds))
            self._save_unlocked()

    def is_cooling(self, key: str, *, now: float | None = None) -> bool:
        t = time.time() if now is None else now
        with self._lock:
            exp = self._until.get(str(key), 0.0)
            if exp <= t:
                if str(key) in self._until:
                    self._until.pop(str(key), None)
                return False
            return True

    def remaining(self, key: str) -> float:
        with self._lock:
            return max(0.0, self._until.get(str(key), 0.0) - time.time())

    def active(self) -> dict[str, float]:
        now = time.time()
        with self._lock:
            return {k: round(v - now, 1) for k, v in self._until.items() if v > now}
