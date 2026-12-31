"""Safe opt-in 'act while speaking' early transcription & whitelist helper.

Reuses `freefall.audio.early.EarlyTranscriber` concepts safely:
- Only pre-transcribes during the end-of-speech silence window when STT stays
  LOCAL (zero double cloud API quota burn!).
- Strictly whitelists ONLY reversible, zero-risk read/navigation/focus phrases
  (`is_safe_early_command`). NEVER speculatively clicks, types, sends, deletes,
  closes, or runs anything requiring approval.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_SAFE_EARLY_RE = re.compile(
    r"^(?:(?:hey|ok|okay|atlas)[,\s]+)?"
    r"(?:(?:open|switch\s+to|focus|go\s+to)\s+(?:chrome|google\s+chrome|firefox|edge|notepad|vs\s*code|discord|whatsapp|youtube|antigravity)|"
    r"(?:list|show)\s+(?:open\s+)?windows?|"
    r"(?:what(?:'s|\s+is)\s+(?:the\s+)?)?(?:time|date|battery(?:\s+status)?)|what\s+time\s+is\s+it|"
    r"(?:pause|resume|mute|unmute)(?:\s+(?:the\s+)?(?:song|music|video|audio|sound))?|"
    r"(?:volume\s+up|volume\s+down|next\s+song|previous\s+song))[.!?]*$",
    re.I,
)


def is_safe_early_command(text: str) -> bool:
    """Return True ONLY for zero-risk, reversible read/focus/media commands."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned or len(cleaned.split()) > 6:
        return False
    return bool(_SAFE_EARLY_RE.match(cleaned))


def is_local_stt_spec(spec: str) -> bool:
    """True when STT runs completely locally with zero per-call cloud quota."""
    return (spec or "").strip().lower().startswith(("whisper:", "parakeet:", "canary:", "whisper-local"))


@dataclass
class EarlyExecStats:
    started: int = 0
    used: int = 0
    discarded: int = 0
    last_wait_ms: float = 0.0

    def to_dict(self) -> dict[str, float | int]:
        return {
            "started": self.started,
            "used": self.used,
            "discarded": self.discarded,
            "last_wait_ms": round(self.last_wait_ms, 1),
        }
