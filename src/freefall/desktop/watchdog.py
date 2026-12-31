"""Proactive System Health Watchdog & Alert Queue for ATLAS (zero new deps).

Monitors low-overhead local health signals on demand (never heavy polling):
- Disk free space on `C:` (and `D:` if present): warns < 5.0 GB, critical < 2.0 GB
- Pending approval prompts (surfaces to paired phone for remote Approve/Deny)
- Recent task/tool failure diagnostics (redacted, bounded)
- Rate-limit cooldown storms (all cloud STT or chat providers cooling)

Security:
- Zero secrets stored or emitted (`redact()` applied to every alert detail).
- No outbound network calls unless the user explicitly configures an opt-in
  alert hook callback.
"""

from __future__ import annotations

import shutil
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ..redact import redact

DISK_WARN_GB = 5.0
DISK_CRITICAL_GB = 2.0


@dataclass
class HealthAlert:
    alert_id: int
    severity: str  # "info" | "warn" | "critical"
    kind: str      # "disk_low" | "approval_needed" | "task_failed" | "rate_limit"
    title: str
    detail: str
    ts: float = field(default_factory=time.time)
    acknowledged: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.alert_id,
            "severity": self.severity,
            "kind": self.kind,
            "title": redact(self.title),
            "detail": redact(self.detail),
            "ts": self.ts,
            "acknowledged": self.acknowledged,
        }


class SystemWatchdog:
    """Bounded, redacted local health monitor feeding dashboard & paired phone alerts."""

    def __init__(self, *, max_alerts: int = 30) -> None:
        self._next_id = 1
        self._alerts: deque[HealthAlert] = deque(maxlen=max(5, int(max_alerts)))
        self._last_kind_ts: dict[str, float] = {}

    def add_alert(
        self,
        severity: str,
        kind: str,
        title: str,
        detail: str = "",
        *,
        dedupe_s: float = 300.0,
    ) -> HealthAlert | None:
        now = time.time()
        last = self._last_kind_ts.get(kind, 0.0)
        if dedupe_s > 0 and (now - last) < dedupe_s:
            return None
        self._last_kind_ts[kind] = now
        alert = HealthAlert(
            alert_id=self._next_id,
            severity=severity if severity in ("info", "warn", "critical") else "info",
            kind=str(kind),
            title=redact(str(title))[:140],
            detail=redact(str(detail))[:320],
            ts=now,
        )
        self._next_id += 1
        self._alerts.appendleft(alert)
        return alert

    def acknowledge(self, alert_id: int) -> bool:
        for a in self._alerts:
            if a.alert_id == alert_id:
                a.acknowledged = True
                return True
        return False

    def list_alerts(self, *, only_open: bool = False, limit: int = 20) -> list[dict[str, Any]]:
        items = [a for a in self._alerts if not (only_open and a.acknowledged)]
        return [a.to_dict() for a in items[: max(1, int(limit))]]

    def check_health(
        self,
        *,
        pending_approval: dict[str, Any] | None = None,
        active_cooldowns: dict[str, float] | None = None,
        last_error: str = "",
        drives: tuple[str, ...] = ("C:\\", "D:\\"),
    ) -> dict[str, Any]:
        """Inspect local disk space, cooldowns, errors, and approvals (fast, zero network)."""
        disk_info: dict[str, dict[str, float]] = {}
        new_alerts: list[HealthAlert] = []
        for drv in drives:
            try:
                usage = shutil.disk_usage(drv)
            except OSError:
                continue
            free_gb = round(usage.free / (1024**3), 2)
            total_gb = round(usage.total / (1024**3), 2)
            key = drv.rstrip("\\")
            disk_info[key] = {"free_gb": free_gb, "total_gb": total_gb}
            if free_gb < DISK_CRITICAL_GB:
                a = self.add_alert(
                    "critical",
                    f"disk_low_{key}",
                    f"Drive {key} critically low ({free_gb} GB free)",
                    f"Free space on {key} dropped below {DISK_CRITICAL_GB} GB.",
                    dedupe_s=600.0,
                )
                if a:
                    new_alerts.append(a)
            elif free_gb < DISK_WARN_GB:
                a = self.add_alert(
                    "warn",
                    f"disk_warn_{key}",
                    f"Drive {key} running low ({free_gb} GB free)",
                    f"Free space on {key} is under {DISK_WARN_GB} GB.",
                    dedupe_s=900.0,
                )
                if a:
                    new_alerts.append(a)

        if pending_approval is not None:
            a = self.add_alert(
                "warn",
                f"approval_{pending_approval.get('task_id', 0)}",
                "Approval needed on Windows PC",
                str(pending_approval.get("summary") or pending_approval.get("tool_name") or "Pending action"),
                dedupe_s=30.0,
            )
            if a:
                new_alerts.append(a)

        cd = active_cooldowns or {}
        stt_cooling = [k for k in cd if k.startswith("stt:")]
        if len(stt_cooling) >= 3:
            a = self.add_alert(
                "warn",
                "rate_limit_stt",
                "Cloud STT rate-limited",
                f"{len(stt_cooling)} cloud STT models are cooling down; offline fallback is active.",
                dedupe_s=300.0,
            )
            if a:
                new_alerts.append(a)

        if last_error:
            a = self.add_alert("warn", "last_error", "Recent ATLAS error", last_error, dedupe_s=180.0)
            if a:
                new_alerts.append(a)

        return {
            "ok": not any(a["severity"] == "critical" for a in self.list_alerts(only_open=True)),
            "disks": disk_info,
            "pending_approval": pending_approval,
            "cooldown_count": len(cd),
            "new_alerts": [a.to_dict() for a in new_alerts],
            "alerts": self.list_alerts(limit=15),
        }
