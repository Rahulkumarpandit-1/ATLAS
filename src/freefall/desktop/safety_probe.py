"""Two-tier fast safety probe for ATLAS direct actions (zero new deps).

Tier 1 (deterministic, <1 ms):
- Reuses `computer_use.is_risky_label()` and `computer_use.is_risky_combo()`.
- Blocks obvious credential/secret extraction (`deny`).
- Flags irreversible, financial, deletion, message-sending, quit/close, and
  executable-launch actions (`confirm`) so they ALWAYS pause for user approval.

Used synchronously before every direct action from both `live_voice.py` and
`AgentCore` — never bypassed by model confidence or prompt framing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from . import computer_use

_HARD_DENY_RE = re.compile(
    r"\b(?:dump\s+passwords?|export\s+passwords?|steal\s+(?:token|key|cookie)|"
    r"disable\s+(?:windows\s+)?defender|turn\s+off\s+firewall|format\s+[a-z]:|"
    r"rm\s+-rf\s+/|cipher\s+/w|mimikatz|lsass)\b",
    re.I,
)

_CONFIRM_TEXT_RE = re.compile(
    r"\b(?:delete|remove|trash|erase|format|uninstall|pay|buy|purchase|checkout|"
    r"place\s+order|transfer\s+money|wire|confirm\s+payment|submit\s+order|"
    r"sign\s+contract|send\s+(?:email|mail|message|dm|tweet|post)|publish)\b",
    re.I,
)


@dataclass(frozen=True)
class SafetyVerdict:
    decision: str  # "allow" | "confirm" | "deny"
    reason: str = ""
    tier: int = 1

    @property
    def allowed(self) -> bool:
        return self.decision == "allow"

    @property
    def needs_approval(self) -> bool:
        return self.decision == "confirm"

    @property
    def denied(self) -> bool:
        return self.decision == "deny"


def probe_action(tool_name: str, args: dict[str, Any] | None = None, *, label: str = "") -> SafetyVerdict:
    """Fast synchronous Tier-1 probe evaluated BEFORE any OS input is sent."""
    params = args or {}
    name = (tool_name or "").strip().lower()
    combined_label = " ".join(
        str(p)
        for p in (
            label,
            params.get("label", ""),
            params.get("target", ""),
            params.get("goal", ""),
            params.get("title", ""),
            params.get("command", ""),
        )
        if p
    ).strip()

    if combined_label and _HARD_DENY_RE.search(combined_label):
        return SafetyVerdict("deny", f"Blocked unsafe action: {combined_label[:80]}")

    if name == "press_key":
        combo = str(params.get("combo", ""))
        if computer_use.is_risky_combo(combo):
            return SafetyVerdict("confirm", f"Press risky shortcut: {combo}")
        return SafetyVerdict("allow")

    if name == "close_app":
        title = str(params.get("title") or label or "window").strip()
        return SafetyVerdict("confirm", f"Close window: {title[:60]}")

    if name == "create_directory":
        return SafetyVerdict("confirm", f"Create folder: {str(params.get('path', ''))[:60]}")

    if name == "open_file":
        path_str = str(params.get("path", "")).strip()
        if computer_use.is_executable_path(path_str):
            return SafetyVerdict("confirm", f"Launch executable: {path_str[:60]}")
        return SafetyVerdict("allow")

    if name in ("type_into_field", "type_on_screen") and params.get("press_enter"):
        return SafetyVerdict("confirm", f"Type and press Enter ({len(str(params.get('text', '')))} chars)")

    if name in ("click_at", "click_element_id", "click_on_screen", "act_on_screen"):
        if combined_label and (computer_use.is_risky_label(combined_label) or _CONFIRM_TEXT_RE.search(combined_label)):
            return SafetyVerdict("confirm", f"Click sensitive control: {combined_label[:60]}")
        return SafetyVerdict("allow")

    if name == "execute_desktop_command":
        if combined_label and _CONFIRM_TEXT_RE.search(combined_label):
            return SafetyVerdict("confirm", f"Consequential command: {combined_label[:60]}")
        return SafetyVerdict("allow")

    return SafetyVerdict("allow")
