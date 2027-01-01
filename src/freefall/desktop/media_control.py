"""Universal media-player control & timeline seek engine for ATLAS (zero new deps).

Works across VLC, YouTube/HTML5 browsers (CDP DOM exact seek + hotkey fallback),
mpv, MPC-HC/BE, and any unfamiliar media player via clean player profiles instead
of brittle one-off regexes.

Safety invariants:
- Pure read/planning functions never send OS input.
- Only sends safe, non-destructive media/navigation shortcuts (never quit/close/delete).
- Reports honest player profile, steps taken, and any rounding/limitations.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_NUMBER_WORDS: dict[str, int] = {
    "zero": 0,
    "one": 1,
    "a": 1,
    "an": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
}

_MAX_STEPS = 12

# Match HH:MM:SS or MM:SS timestamps.
_COLON_TIME_RE = re.compile(r"\b(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\b")
# Match compound durations like "1 hour 20 min 30 sec", "5m 10s", "8min", "45 seconds".
_UNIT_TIME_RE = re.compile(
    r"(\d+(?:\.\d+)?|half(?:\s+an?)?|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")\s*"
    r"(hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b",
    re.I,
)

# Relative seek cues.
_SEEK_FORWARD_RE = re.compile(
    r"^(?:(?:can\s+you|please|atlas)[,\s]+)*"
    r"(?:(?:skip|jump|seek|move|fast\s*forward|ff|forward|go|advance)\s+"
    r"(?:ahead|forward|after|later|forw?ard)?\s*(?:by\s+)?(?P<dur1>.+?)"
    r"(?:\s+(?:ahead|forward|after|later|from\s+(?:here|current|now|this\s+point)(?:\s+position|\s+time)?|on\s+(?:the\s+)?timeline))?"
    r"|(?:skip|jump|seek|move|go)\s+(?P<dur2>.+?)\s+(?:ahead|forward|after|later)(?:\s+from\s+(?:here|current|now))?)"
    r"[.!?]*$",
    re.I,
)
_SEEK_BACKWARD_RE = re.compile(
    r"^(?:(?:can\s+you|please|atlas)[,\s]+)*"
    r"(?:(?:skip|jump|seek|move|rewind|back|backward|go)\s+"
    r"(?:back(?:ward)?|before|earlier|previous)?\s*(?:by\s+)?(?P<dur1>.+?)"
    r"(?:\s+(?:back(?:ward)?|before|earlier|from\s+(?:here|current|now|this\s+point)))?"
    r"|(?:skip|jump|seek|move|go)\s+(?P<dur2>.+?)\s+(?:back(?:ward)?|before|earlier)(?:\s+from\s+(?:here|current|now))?)"
    r"[.!?]*$",
    re.I,
)
# Absolute seek cues ("skip the video to 8 min on timeline", "jump to 1:20:00", "go to 5 minutes").
_SEEK_ABSOLUTE_RE = re.compile(
    r"^(?:(?:can\s+you|please|atlas)[,\s]+)*"
    r"(?:skip|jump|seek|go|move|scrub|set|take\s+me)\s+"
    r"(?:(?:the\s+|this\s+|current\s+)?(?:video|movie|song|audio|track|media|playback)\s+)?"
    r"(?:to|at)\s+(?:the\s+)?(?P<dur>.+?)"
    r"(?:\s+(?:mark|point|timestamp|position|on\s+(?:the\s+)?(?:timeline|seek\s*bar|progress\s*bar|video)|in\s+(?:the\s+)?(?:video|movie|vlc|player)))?"
    r"[.!?]*$",
    re.I,
)

# Simple transport / player control patterns.
_SPEED_UP_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:speed\s+up|increase\s+(?:the\s+)?(?:playback\s+)?speed|play\s+faster|faster\s+playback)[.!?]*$",
    re.I,
)
_SPEED_DOWN_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:slow\s+down|decrease\s+(?:the\s+)?(?:playback\s+)?speed|play\s+slower|slower\s+playback)[.!?]*$",
    re.I,
)
_SPEED_RESET_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:normal\s+speed|reset\s+(?:the\s+)?(?:playback\s+)?speed|1x\s+speed|default\s+speed)[.!?]*$",
    re.I,
)
_FULLSCREEN_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:(?:go|enter|exit|leave|toggle)\s+)?full\s*screen(?:\s+(?:mode|video|player|vlc))?[.!?]*$",
    re.I,
)
_MUTE_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:mute|unmute)(?:\s+(?:the\s+|this\s+)?(?:video|audio|sound|movie|vlc|player|media))?[.!?]*$",
    re.I,
)
_VOL_UP_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:volume\s+up|increase\s+(?:the\s+)?volume|turn\s+(?:the\s+)?volume\s+up|louder|boost\s+volume)[.!?]*$",
    re.I,
)
_VOL_DOWN_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:volume\s+down|decrease\s+(?:the\s+)?volume|turn\s+(?:the\s+)?volume\s+down|quieter|lower\s+(?:the\s+)?volume)[.!?]*$",
    re.I,
)
_SUBTITLE_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:toggle\s+|next\s+|switch\s+|turn\s+(?:on|off)\s+|change\s+|cycle\s+)?(?:subtitles?|captions?)[.!?]*$",
    re.I,
)
_AUDIO_TRACK_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:next|switch|change|cycle)\s+(?:the\s+)?audio\s+(?:track|language)[.!?]*$",
    re.I,
)
_NEXT_MEDIA_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:next|play\s+next)\s+(?:video|movie|episode|track|song|file)[.!?]*$",
    re.I,
)
_PREV_MEDIA_RE = re.compile(
    r"^(?:(?:please|can\s+you|atlas)[,\s]+)*(?:prev(?:ious)?|play\s+prev(?:ious)?)\s+(?:video|movie|episode|track|song|file)[.!?]*$",
    re.I,
)


def format_hhmmss(seconds: int) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


def format_human_duration(seconds: int) -> str:
    s = abs(int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    parts: list[str] = []
    if h:
        parts.append(f"{h}h")
    if m:
        parts.append(f"{m}m")
    if sec or not parts:
        parts.append(f"{sec}s")
    return " ".join(parts)


def parse_duration_seconds(raw: str) -> int | None:
    """Parse natural duration or timestamp ('8min', '5 minutes', '1:20:30', '1h 5m') into seconds."""
    text = (raw or "").strip().casefold()
    if not text:
        return None
    # Strip trailing filler phrases before parsing.
    text = re.sub(r"\b(?:on|in|from|at|the|timeline|video|movie|current|here|now|position|time|mark|point|vlc|player)\b", " ", text)
    text = " ".join(text.split())
    if not text:
        return None

    # 1. Colon timestamp: HH:MM:SS or MM:SS
    cm = _COLON_TIME_RE.search(text)
    if cm:
        hrs = int(cm.group(1) or 0)
        mins = int(cm.group(2))
        secs = int(cm.group(3))
        if mins < 60 and secs < 60:
            return hrs * 3600 + mins * 60 + secs

    # 2. Unit-based duration: "1 hour 20 min", "8min", "half a minute", "five minutes"
    total = 0.0
    matched = False
    for m in _UNIT_TIME_RE.finditer(text):
        num_tok = " ".join(m.group(1).casefold().split())
        unit = m.group(2).casefold()
        if num_tok.startswith("half"):
            val = 0.5
        elif num_tok in _NUMBER_WORDS:
            val = float(_NUMBER_WORDS[num_tok])
        else:
            try:
                val = float(num_tok)
            except ValueError:
                continue
        if unit.startswith("h"):
            total += val * 3600.0
        elif unit.startswith("m"):
            total += val * 60.0
        else:
            total += val
        matched = True

    if matched and total >= 0:
        return int(round(total))
    return None


@dataclass(frozen=True)
class MediaCommand:
    action: str  # seek_absolute | seek_relative | speed_up | speed_down | speed_reset | fullscreen | mute | volume_up | volume_down | subtitle | audio_track | next | prev
    seconds: int = 0  # absolute target (>=0) or signed relative delta
    raw: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"action": self.action, "seconds": self.seconds, "raw": self.raw}


def parse_media_command(text: str) -> MediaCommand | None:
    """Parse a natural media timeline / playback control request, or None."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return None
    low = cleaned.casefold()

    # Check absolute seek FIRST ("skip the video to 8 min on timeline").
    if (m := _SEEK_ABSOLUTE_RE.match(cleaned)) is not None:
        secs = parse_duration_seconds(m.group("dur"))
        if secs is not None:
            return MediaCommand(action="seek_absolute", seconds=secs, raw=cleaned)

    # Check explicit backward cues before forward so "skip 2 min back" never goes forward.
    has_back_word = bool(re.search(r"\b(?:rewind|back(?:ward)?|before|earlier|previous)\b", low))
    has_fwd_word = bool(re.search(r"\b(?:fast\s*forward|ff|forward|ahead|after|later|advance)\b", low))

    if has_back_word and not has_fwd_word:
        if (m := _SEEK_BACKWARD_RE.match(cleaned)) is not None:
            dur_str = m.group("dur1") or m.group("dur2") or ""
            secs = parse_duration_seconds(dur_str)
            if secs is not None and secs > 0:
                return MediaCommand(action="seek_relative", seconds=-secs, raw=cleaned)

    if (has_fwd_word or low.startswith(("skip ", "jump ", "seek ", "fast forward", "ff "))) and not has_back_word:
        if (m := _SEEK_FORWARD_RE.match(cleaned)) is not None:
            dur_str = m.group("dur1") or m.group("dur2") or ""
            secs = parse_duration_seconds(dur_str)
            if secs is not None and secs > 0:
                return MediaCommand(action="seek_relative", seconds=secs, raw=cleaned)

    if _SPEED_UP_RE.match(cleaned):
        return MediaCommand(action="speed_up", raw=cleaned)
    if _SPEED_DOWN_RE.match(cleaned):
        return MediaCommand(action="speed_down", raw=cleaned)
    if _SPEED_RESET_RE.match(cleaned):
        return MediaCommand(action="speed_reset", raw=cleaned)
    if _FULLSCREEN_RE.match(cleaned):
        return MediaCommand(action="fullscreen", raw=cleaned)
    if _MUTE_RE.match(cleaned):
        return MediaCommand(action="mute", raw=cleaned)
    if _VOL_UP_RE.match(cleaned):
        return MediaCommand(action="volume_up", raw=cleaned)
    if _VOL_DOWN_RE.match(cleaned):
        return MediaCommand(action="volume_down", raw=cleaned)
    if _SUBTITLE_RE.match(cleaned):
        return MediaCommand(action="subtitle", raw=cleaned)
    if _AUDIO_TRACK_RE.match(cleaned):
        return MediaCommand(action="audio_track", raw=cleaned)
    if _NEXT_MEDIA_RE.match(cleaned):
        return MediaCommand(action="next", raw=cleaned)
    if _PREV_MEDIA_RE.match(cleaned):
        return MediaCommand(action="prev", raw=cleaned)
    return None


@dataclass(frozen=True)
class PlayerProfile:
    name: str  # "vlc" | "youtube" | "mpv" | "mpc" | "generic"
    # Relative jumps sorted descending by step seconds: (step_s, fwd_combo, back_combo)
    seek_jumps: tuple[tuple[int, str, str], ...]
    goto_combo: str = ""  # e.g. "ctrl+t" for VLC, "ctrl+g" for MPC-HC
    combos: dict[str, str] | None = None


PLAYER_PROFILES: dict[str, PlayerProfile] = {
    "vlc": PlayerProfile(
        name="vlc",
        # Official VLC Windows defaults: Ctrl+Alt+Arrow = 5m, Ctrl+Arrow = 1m, Alt+Arrow = 10s, Shift+Arrow = 3s
        seek_jumps=(
            (300, "ctrl+alt+right", "ctrl+alt+left"),
            (60, "ctrl+right", "ctrl+left"),
            (10, "alt+right", "alt+left"),
            (3, "shift+right", "shift+left"),
        ),
        goto_combo="ctrl+t",
        combos={
            "speed_up": "]",
            "speed_down": "[",
            "speed_reset": "=",
            "fullscreen": "f",
            "mute": "m",
            "volume_up": "ctrl+up",
            "volume_down": "ctrl+down",
            "subtitle": "v",
            "audio_track": "b",
            "next": "n",
            "prev": "p",
        },
    ),
    "youtube": PlayerProfile(
        name="youtube",
        seek_jumps=(
            (10, "l", "j"),
            (5, "right", "left"),
        ),
        goto_combo="",
        combos={
            "speed_up": "shift+.",
            "speed_down": "shift+,",
            "fullscreen": "f",
            "mute": "m",
            "volume_up": "up",
            "volume_down": "down",
            "subtitle": "c",
            "next": "shift+n",
            "prev": "shift+p",
        },
    ),
    "mpv": PlayerProfile(
        name="mpv",
        seek_jumps=(
            (600, "pageup", "pagedown"),
            (60, "up", "down"),
            (5, "right", "left"),
        ),
        goto_combo="",
        combos={
            "speed_up": "]",
            "speed_down": "[",
            "speed_reset": "backspace",
            "fullscreen": "f",
            "mute": "m",
            "volume_up": "0",
            "volume_down": "9",
            "subtitle": "v",
            "audio_track": "#",
            "next": ">",
            "prev": "<",
        },
    ),
    "mpc": PlayerProfile(
        name="mpc",
        seek_jumps=(
            (20, "ctrl+right", "ctrl+left"),
            (5, "right", "left"),
        ),
        goto_combo="ctrl+g",
        combos={
            "speed_up": "ctrl+up",
            "speed_down": "ctrl+down",
            "speed_reset": "ctrl+r",
            "fullscreen": "alt+return",
            "mute": "ctrl+m",
            "volume_up": "up",
            "volume_down": "down",
            "subtitle": "s",
            "audio_track": "a",
            "next": "pagedown",
            "prev": "pageup",
        },
    ),
    "generic": PlayerProfile(
        name="generic",
        seek_jumps=((5, "right", "left"),),
        goto_combo="",
        combos={
            "fullscreen": "f",
            "mute": "m",
            "volume_up": "up",
            "volume_down": "down",
        },
    ),
}


def detect_player_profile(*, exe_name: str = "", title: str = "", site: str = "") -> PlayerProfile:
    """Select the best media-player control profile by exe name, site, or window title."""
    exe = (exe_name or "").strip().casefold()
    low_title = (title or "").strip().casefold()
    low_site = (site or "").strip().casefold()
    if exe == "vlc.exe" or "vlc media player" in low_title or low_title.endswith(" - vlc"):
        return PLAYER_PROFILES["vlc"]
    if low_site == "youtube" or "youtube" in low_title:
        return PLAYER_PROFILES["youtube"]
    if exe == "mpv.exe" or " - mpv" in low_title:
        return PLAYER_PROFILES["mpv"]
    if exe in ("mpc-hc64.exe", "mpc-hc.exe", "mpc-be64.exe") or "media player classic" in low_title:
        return PLAYER_PROFILES["mpc"]
    return PLAYER_PROFILES["generic"]


def plan_relative_seek_steps(profile: PlayerProfile, delta_s: int, *, max_steps: int = _MAX_STEPS) -> tuple[list[str], int]:
    """Greedily decompose a relative seek delta into player hotkeys.

    Returns `(combo_list, achieved_seconds_signed)`.
    """
    if delta_s == 0:
        return [], 0
    forward = delta_s > 0
    remaining = abs(int(delta_s))
    combos: list[str] = []
    achieved = 0
    jumps = profile.seek_jumps
    smallest = jumps[-1][0] if jumps else 5

    for step_s, fwd_key, back_key in jumps:
        key = fwd_key if forward else back_key
        while remaining >= step_s and len(combos) < max_steps:
            combos.append(key)
            remaining -= step_s
            achieved += step_s

    # Round final tiny remainder to the nearest smallest jump if closer.
    if remaining > 0 and remaining >= (smallest / 2.0) and len(combos) < max_steps and jumps:
        _step_s, fwd_key, back_key = jumps[-1]
        combos.append(fwd_key if forward else back_key)
        achieved += smallest

    return combos, (achieved if forward else -achieved)
