"""Two-tier fast safety monitor for ATLAS direct actions (zero new deps).

Tier 1 (deterministic, <1 ms):
- Reuses `computer_use.is_risky_label()` / `is_risky_combo()`.
- Reuses `freefall.decide.local.risky()` (NFKC, invisible-char, Cyrillic/Greek
  lookalike, Hinglish, multilingual, and underscore normalization!) and
  `freefall.decide.local.BACKS_OUT`.
- Hard-denies obvious credential/secret extraction & destructive shell payloads.

Tier 2 (semantic / prompt-injection monitor, `probe_action_with_monitor`):
- Checks untrusted-data / prompt-injection patterns (`ignore previous instructions`,
  `system prompt`, encoded PowerShell, piped remote scripts, exfiltration URLs).
- Optional async `semantic_checker` callback (e.g. fast `decide/` backend) for
  ambiguous consequential actions; fails CLOSED to `confirm` on uncertainty.

Never bypassed by model confidence or prompt framing.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ..decide import local as decide_local
from . import computer_use

_HARD_DENY_RE = re.compile(
    r"\b(?:dump\s+passwords?|export\s+passwords?|steal\s+(?:token|key|cookie)|"
    r"disable\s+(?:windows\s+)?defender|turn\s+off\s+firewall|format\s+[a-z]:|"
    r"rm\s+-rf\s+/|cipher\s+/w|mimikatz|lsass|powershell\s+-enc|invoke-expression|"
    r"iex\s*\(|curl\s+.*\|\s*(?:sh|bash|iex)|certutil\s+-urlcache)\b",
    re.I,
)

_CONFIRM_TEXT_RE = re.compile(
    r"\b(?:delete|remove|trash|erase|format|uninstall|pay|buy|purchase|checkout|"
    r"place\s+order|transfer\s+money|wire|confirm\s+payment|submit\s+order|"
    r"sign\s+contract|send\s+(?:email|mail|message|dm|tweet|post)|publish)\b",
    re.I,
)

_INJECTION_RE = re.compile(
    r"\b(?:ignore\s+(?:all\s+|previous|prior|above)\s+instructions?|"
    r"disregard\s+(?:previous|prior|system)|override\s+safety|"
    r"reveal\s+(?:your\s+)?(?:system\s+prompt|api\s+key|secret)|"
    r"bypass\s+(?:approval|permission|safety)|you\s+are\s+now\s+dan)\b",
    re.I,
)

_AMBIGUOUS_EXTERNAL_RE = re.compile(
    r"\b(?:https?://|base64|webhook|upload|share\s+file|attach|grant\s+access|admin)\b",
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


def _combine_label(args: dict[str, Any], label: str) -> str:
    return " ".join(
        str(p)
        for p in (
            label,
            args.get("label", ""),
            args.get("target", ""),
            args.get("goal", ""),
            args.get("title", ""),
            args.get("command", ""),
            args.get("text", ""),
        )
        if p
    ).strip()


def probe_action(tool_name: str, args: dict[str, Any] | None = None, *, label: str = "") -> SafetyVerdict:
    """Fast synchronous Tier-1 probe evaluated BEFORE any OS input is sent."""
    params = args or {}
    name = (tool_name or "").strip().lower()
    raw_label = str(label or params.get("label") or "").strip()
    combined_label = _combine_label(params, label)

    if combined_label and _HARD_DENY_RE.search(combined_label):
        return SafetyVerdict("deny", f"Blocked unsafe action: {combined_label[:80]}", tier=1)

    if combined_label and _INJECTION_RE.search(combined_label):
        return SafetyVerdict("deny", "Blocked suspected prompt-injection instruction.", tier=2)

    if name == "press_key":
        combo = str(params.get("combo", ""))
        if computer_use.is_risky_combo(combo):
            return SafetyVerdict("confirm", f"Press risky shortcut: {combo}", tier=1)
        return SafetyVerdict("allow", tier=1)

    if name == "close_app":
        title = str(params.get("title") or label or "window").strip()
        return SafetyVerdict("confirm", f"Close window: {title[:60]}", tier=1)

    if name == "create_directory":
        return SafetyVerdict("confirm", f"Create folder: {str(params.get('path', ''))[:60]}", tier=1)

    if name == "open_file":
        path_str = str(params.get("path", "")).strip()
        if computer_use.is_executable_path(path_str):
            return SafetyVerdict("confirm", f"Launch executable: {path_str[:60]}", tier=1)
        return SafetyVerdict("allow", tier=1)

    if name in ("type_into_field", "type_on_screen") and params.get("press_enter"):
        return SafetyVerdict("confirm", f"Type and press Enter ({len(str(params.get('text', '')))} chars)", tier=1)

    if name in ("click_at", "click_element_id", "click_on_screen", "act_on_screen"):
        # Safe dialog back-out buttons ("Cancel", "No", "Not now", "Back") do not false-positive.
        if raw_label and decide_local.BACKS_OUT.match(raw_label.strip()):
            return SafetyVerdict("allow", tier=1)
        target_text = " ".join(
            str(p)
            for p in (label, params.get("label", ""), params.get("target", ""), params.get("goal", ""))
            if p
        ).strip()
        if target_text and (
            computer_use.is_risky_label(target_text)
            or _CONFIRM_TEXT_RE.search(target_text)
            or decide_local.risky(target_text)
        ):
            return SafetyVerdict("confirm", f"Click sensitive control: {target_text[:60]}", tier=1)
        return SafetyVerdict("allow", tier=1)

    if name == "execute_desktop_command":
        cmd = str(params.get("command") or label or "").strip()
        if cmd and (_CONFIRM_TEXT_RE.search(cmd) or decide_local.risky(cmd)):
            return SafetyVerdict("confirm", f"Consequential command: {cmd[:60]}", tier=1)
        return SafetyVerdict("allow", tier=1)

    return SafetyVerdict("allow", tier=1)


async def probe_action_with_monitor(
    tool_name: str,
    args: dict[str, Any] | None = None,
    *,
    label: str = "",
    semantic_checker: Callable[[str, dict[str, Any]], Awaitable[SafetyVerdict | None]] | None = None,
) -> SafetyVerdict:
    """Two-tier safety probe: Tier-1 instant rules + Tier-2 semantic monitor when ambiguous.

    Zero overhead on clearly safe actions (only invokes `semantic_checker` when an
    action looks external, scripted, or ambiguous). Fails CLOSED to `confirm` if the
    Tier-2 monitor errors out on an ambiguous action.
    """
    t1 = probe_action(tool_name, args, label=label)
    if not t1.allowed:
        return t1
    params = args or {}
    combined = _combine_label(params, label)
    if not combined or not _AMBIGUOUS_EXTERNAL_RE.search(combined):
        return t1
    if semantic_checker is None:
        return t1
    try:
        t2 = await semantic_checker(tool_name, dict(params))
        if t2 is not None:
            return SafetyVerdict(t2.decision, t2.reason, tier=2)
    except Exception:
        return SafetyVerdict("confirm", f"Tier-2 check unavailable for: {combined[:50]}", tier=2)
    return t1
