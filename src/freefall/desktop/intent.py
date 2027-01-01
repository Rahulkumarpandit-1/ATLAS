"""Context-aware Intent & Reference Resolution for ATLAS (< 1 ms, zero LLM cost).

Sits between voice/text input and local/LLM routing to eliminate literal
misinterpretations such as:
  Chrome has a paused YouTube video + user says "Play the current video."
  -> Resolves to `media_resume` on the EXISTING video (NOT a YouTube search!).

Also resolves natural references ("this", "that", "it", "current") against the
live `DesktopContext` and distinguishes high-confidence vs ambiguous targets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .context import DesktopContext
from .media_control import parse_media_command

# Trailing location/relative clauses ("...which is on Chrome tab", "...in Chrome", "...that is open")
_CTX_TAIL = r"(?:\s+(?:which|that|in|on|from|currently|already|right\s+now|please|now)\b.*)?"

# Phrases that clearly refer to an EXISTING media player (NOT a new search!).
_RESUME_CURRENT_MEDIA_RE = re.compile(
    r"^(?:(?:play|resume|unpause|continue(?:\s+playing)?|start(?:\s+playing)?)\s+"
    r"(?:the\s+|this\s+|that\s+|my\s+)?(?:current|existing|same|paused|active|last|open(?:ed)?|playing)?\s*"
    r"(?:video|song|music|track|audio|media|playback|youtube\s+video|youtube)"
    + _CTX_TAIL
    + r"|(?:play|resume|unpause)\s+(?:it|this|that)"
    + _CTX_TAIL
    + r"|resume|unpause|continue\s+playing)[.!?]*$",
    re.I,
)
_PAUSE_CURRENT_MEDIA_RE = re.compile(
    r"^(?:(?:pause|stop|mute|halt)\s+"
    r"(?:the\s+|this\s+|that\s+|my\s+)?(?:current|existing|same|playing|active|open(?:ed)?)?\s*"
    r"(?:video|song|music|track|audio|media|playback|youtube\s+video|youtube)"
    + _CTX_TAIL
    + r"|(?:pause|stop)\s+(?:it|this|that)"
    + _CTX_TAIL
    + r"|pause)[.!?]*$",
    re.I,
)
_BROWSER_BACK_RE = re.compile(
    r"^(?:go\s+back|navigate\s+back|previous\s+page|back\s+(?:a\s+)?page|back)[.!?]*$",
    re.I,
)
_BROWSER_FORWARD_RE = re.compile(
    r"^(?:go\s+forward|navigate\s+forward|next\s+page|forward)[.!?]*$",
    re.I,
)
_BROWSER_REFRESH_RE = re.compile(
    r"^(?:refresh|reload)(?:\s+(?:the\s+|this\s+|current\s+)?(?:page|tab|site|browser))?[.!?]*$",
    re.I,
)
_BROWSER_CLOSE_TAB_RE = re.compile(
    r"^(?:close|shut)\s+(?:the\s+|this\s+|that\s+|current\s+|active\s+)(?:browser\s+)?tab[.!?]*$",
    re.I,
)
_BROWSER_SCROLL_RE = re.compile(
    r"^scroll\s+(down|up)(?:\s+(?:the\s+|this\s+)?(?:page|screen|window))?[.!?]*$",
    re.I,
)
_CLOSE_CURRENT_WIN_RE = re.compile(
    r"^(?:close|shut)\s+(?:the\s+|this\s+|that\s+|current\s+|active\s+)(?:window|app|screen)[.!?]*$",
    re.I,
)
_PLAY_PRONOUN_RE = re.compile(r"^(?:play|resume)\s+(?:it|this|that)[.!?]*$", re.I)
_EXPLICIT_NEW_MEDIA_RE = re.compile(
    r"^(?:play|search)\s+(?:a\s+|some\s+)?(?!the\b|this\b|that\b|it\b|current\b|existing\b|same\b|paused\b|active\b|open(?:ed)?\b|my\s+(?:current|paused|last)\b|video\b|song\b|music\b|track\b|audio\b|media\b|playback\b).+",
    re.I,
)


@dataclass(frozen=True)
class ResolvedIntent:
    intent: str
    confidence: str  # "high" | "medium" | "ambiguous" | "unsupported"
    target_label: str = ""
    target_hwnd: int = 0
    requires_approval: bool = False
    requires_control: bool = False
    params: dict[str, Any] | None = None
    reason: str = ""

    def to_log_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "confidence": self.confidence,
            "target": self.target_label[:80],
            "hwnd": self.target_hwnd,
            "approval": self.requires_approval,
            "control": self.requires_control,
            "reason": self.reason,
        }


def _resolve_media_target(ctx: DesktopContext, *, intent: str, pronoun: bool = False) -> ResolvedIntent:
    # 1. Foreground window IS a media player/site (highest confidence!).
    if ctx.is_media_active:
        label = ctx.browser.tab_title if ctx.browser is not None else ctx.foreground_title
        return ResolvedIntent(
            intent=intent,
            confidence="high",
            target_label=label,
            target_hwnd=ctx.foreground_hwnd,
            reason="foreground window is an active media site/player",
        )
    # 2. Recent acted-on media target is still fresh and present.
    if ctx.recent_target is not None and ctx.recent_target.kind == "media":
        return ResolvedIntent(
            intent=intent,
            confidence="high",
            target_label=ctx.recent_target.label,
            target_hwnd=ctx.recent_target.hwnd,
            reason="resolved to fresh recent media target",
        )
    # 3. Exactly one media window/tab is open -> high confidence!
    if len(ctx.media_windows) == 1:
        w = ctx.media_windows[0]
        return ResolvedIntent(
            intent=intent,
            confidence="high",
            target_label=w.title,
            target_hwnd=w.hwnd,
            reason="single open media window/tab matched",
        )
    # 4. Multiple media windows open and user used ambiguous reference ("play that/it") -> ask!
    if len(ctx.media_windows) > 1 and pronoun:
        names = ", ".join(w.title[:40] for w in ctx.media_windows[:3])
        return ResolvedIntent(
            intent="ambiguous_media",
            confidence="ambiguous",
            target_label=names,
            reason=f"multiple media players open ({len(ctx.media_windows)})",
        )
    # 5. Fallback: system media key still targets OS active media session safely.
    return ResolvedIntent(
        intent=intent,
        confidence="medium",
        target_label="active OS media session",
        reason="no specific foreground media title; using OS media key",
    )


def resolve_intent(text: str, ctx: DesktopContext) -> ResolvedIntent | None:
    """Resolve context-dependent intents deterministically before regex/LLM fallback."""
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    low = cleaned.casefold().rstrip(".!?")

    # Never hijack explicit searches or named songs like "play Star Wars song".
    if _EXPLICIT_NEW_MEDIA_RE.match(cleaned) and not _PLAY_PRONOUN_RE.match(cleaned):
        return None

    # 1. Resume existing/current video or media ("play the current video", "play it").
    if _RESUME_CURRENT_MEDIA_RE.match(cleaned):
        # Guard bare "play" / "start" with no object unless media context is active.
        if low in ("play", "start") and not ctx.is_media_active and not ctx.media_windows:
            return None
        return _resolve_media_target(ctx, intent="media_resume", pronoun=bool(_PLAY_PRONOUN_RE.match(cleaned)))

    # 2. Pause/stop existing/current video or media ("pause this video", "stop it").
    if _PAUSE_CURRENT_MEDIA_RE.match(cleaned):
        if low == "stop":
            # Bare "stop" belongs to voice-pause / task-cancel routing, not media.
            return None
        return _resolve_media_target(ctx, intent="media_pause", pronoun=(" it" in f" {low}" or " this" in f" {low}" or " that" in f" {low}"))

    # 2b. Universal media timeline seek & player controls (VLC, YouTube, mpv, MPC, generic).
    if (mc := parse_media_command(cleaned)) is not None:
        # Resolve exact media window target (foreground player > recent media target > single open player).
        if ctx.is_media_active:
            target_w = next((w for w in ctx.windows if w.hwnd == ctx.foreground_hwnd), None)
            label = ctx.browser.tab_title if ctx.browser is not None else ctx.foreground_title
            hwnd = ctx.foreground_hwnd
            exe = target_w.exe_name if target_w is not None else ctx.active_exe
            site = ctx.browser.site if ctx.browser is not None else ""
            reason = "foreground window is an active media player/site"
        elif ctx.recent_target is not None and ctx.recent_target.kind == "media":
            target_w = next((w for w in ctx.windows if w.hwnd == ctx.recent_target.hwnd), None)
            label = target_w.title if target_w is not None else ctx.recent_target.label
            hwnd = target_w.hwnd if target_w is not None else ctx.recent_target.hwnd
            exe = target_w.exe_name if target_w is not None else ""
            site = "youtube" if "youtube" in label.casefold() else ""
            reason = "resolved to fresh recent media target"
        elif len(ctx.media_windows) == 1:
            target_w = ctx.media_windows[0]
            label = target_w.title
            hwnd = target_w.hwnd
            exe = target_w.exe_name
            site = "youtube" if "youtube" in label.casefold() else ""
            reason = "single open media window matched"
        elif len(ctx.media_windows) > 1:
            names = ", ".join(w.title[:40] for w in ctx.media_windows[:3])
            return ResolvedIntent(
                intent="ambiguous_media",
                confidence="ambiguous",
                target_label=names,
                reason=f"multiple media players open ({len(ctx.media_windows)})",
            )
        else:
            # No visible media player — let normal local/agent routing handle generic volume/mute.
            target_w = None
            label = ""
            hwnd = 0
            exe = ""
            site = ""
            reason = ""
        if label:
            params = mc.to_dict()
            params.update({"exe_name": exe, "title": label, "site": site})
            return ResolvedIntent(
                intent=f"media_{mc.action}",
                confidence="high",
                target_label=label,
                target_hwnd=hwnd,
                requires_control=True,
                params=params,
                reason=reason,
            )

    # 3. Browser navigation & tab actions (only when browser is active!).
    if _BROWSER_BACK_RE.match(cleaned):
        if not ctx.is_browser_active:
            return ResolvedIntent(
                intent="browser_back",
                confidence="unsupported",
                reason="no browser window is currently focused",
            )
        return ResolvedIntent(
            intent="browser_back",
            confidence="high",
            target_label=ctx.browser.tab_title if ctx.browser else ctx.foreground_title,
            target_hwnd=ctx.foreground_hwnd,
            requires_control=True,
            params={"combo": "alt+left"},
            reason="active window is a browser",
        )

    if _BROWSER_FORWARD_RE.match(cleaned):
        if not ctx.is_browser_active:
            return ResolvedIntent(
                intent="browser_forward",
                confidence="unsupported",
                reason="no browser window is currently focused",
            )
        return ResolvedIntent(
            intent="browser_forward",
            confidence="high",
            target_label=ctx.browser.tab_title if ctx.browser else ctx.foreground_title,
            target_hwnd=ctx.foreground_hwnd,
            requires_control=True,
            params={"combo": "alt+right"},
            reason="active window is a browser",
        )

    if _BROWSER_REFRESH_RE.match(cleaned):
        if not ctx.is_browser_active:
            return ResolvedIntent(
                intent="browser_refresh",
                confidence="unsupported",
                reason="no browser window is currently focused",
            )
        return ResolvedIntent(
            intent="browser_refresh",
            confidence="high",
            target_label=ctx.browser.tab_title if ctx.browser else ctx.foreground_title,
            target_hwnd=ctx.foreground_hwnd,
            requires_control=True,
            params={"combo": "ctrl+r"},
            reason="active window is a browser",
        )

    if _BROWSER_CLOSE_TAB_RE.match(cleaned):
        if not ctx.is_browser_active:
            return ResolvedIntent(
                intent="browser_close_tab",
                confidence="unsupported",
                reason="no browser window is currently focused",
            )
        return ResolvedIntent(
            intent="browser_close_tab",
            confidence="high",
            target_label=ctx.browser.tab_title if ctx.browser else ctx.foreground_title,
            target_hwnd=ctx.foreground_hwnd,
            requires_approval=True,
            requires_control=True,
            params={"combo": "ctrl+w"},
            reason="closing browser tab requires explicit approval",
        )

    if m := _BROWSER_SCROLL_RE.match(cleaned):
        direction = m.group(1).lower()
        return ResolvedIntent(
            intent="browser_scroll",
            confidence="high",
            target_label=ctx.foreground_title or "active window",
            target_hwnd=ctx.foreground_hwnd,
            requires_control=True,
            params={"direction": direction, "amount": 6},
            reason="scroll active window",
        )

    if _CLOSE_CURRENT_WIN_RE.match(cleaned):
        if not ctx.foreground_title:
            return ResolvedIntent(
                intent="window_close_current",
                confidence="ambiguous",
                reason="could not determine foreground window",
            )
        return ResolvedIntent(
            intent="window_close_current",
            confidence="high",
            target_label=ctx.foreground_title,
            target_hwnd=ctx.foreground_hwnd,
            requires_approval=True,
            reason="closing foreground window requires explicit approval",
        )

    return None
