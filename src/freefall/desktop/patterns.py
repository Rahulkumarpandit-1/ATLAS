"""Centralized voice, approval, and fast-path command patterns for ATLAS desktop.

Extracted from `service.py` (Phase E) so routing rules stay easy to inspect,
audit, and trim as the universal `AppAdapter` engine handles more workflows.
"""

from __future__ import annotations

import re

# ---- Voice lifecycle & interrupt patterns ----

CANCEL_TASK_RE = re.compile(
    r"^(?:cancel|stop|abort|kill|forget\s+it|never\s*mind|leave\s+it|skip\s+it)"
    r"(?:\s+(?:the\s+|this\s+|that\s+|current\s+|ongoing\s+|running\s+|active\s+)?(?:task|command|action|request|it|that)(?:\s+(?:please|now))?)?[.!?]*$",
    re.I,
)
VOICE_SLEEP_RE = re.compile(
    r"^(?:stop|stop\s+listening(?:\s+to\s+me)?|stop\s+hearing(?:\s+me)?|pause\s+listening|go\s+to\s+sleep|sleep|standby|mute\s+mic)[.!?]*$",
    re.I,
)
LEADING_WAKE_PREFIX_RE = re.compile(
    r"^(?:(?:hey|ok|okay|hi|hello)\s+)?(?:atlas|atlast|at\s+last|adlas|atlis)\s*[,:.!?\-]+\s*(.+)$"
    r"|^(?:(?:hey|ok|okay|hi|hello)\s+)?(?:atlas|atlast|at\s+last|adlas|atlis)\s+(.+)$",
    re.I,
)
VOICE_WAKE_RE = re.compile(
    r"^(?:(?:hey|ok|okay|hi|hello)\s+)?(?:atlas|atlast|at\s+last|adlas|atlis)(?:\s+wake\s+up)?[.!?]*$"
    r"|^(?:start|start\s+listening(?:\s+to\s+me)?|start\s+now|wake\s+up|resume(?:\s+listening)?|listen(?:\s+to\s+me)?|begin)[.!?]*$",
    re.I,
)
CLOSE_ATLAS_RE = re.compile(
    r"^(?:close|exit|quit|shut\s*down|turn\s+off|goodbye)\s+atlas[.!?]*$",
    re.I,
)

WAKE_STT_PROMPT = "ATLAS, Hey ATLAS, Start, Start listening, Wake up, Close ATLAS."
APPROVAL_STT_PROMPT = "Approve, Deny, Yes, No, Cancel, Go ahead, Stop."
INTERRUPT_STT_PROMPT = "ATLAS, Hey ATLAS, Atlast, Cancel, Stop, Wait."
STT_VOCAB_PROMPT = (
    "ATLAS, Antigravity, Google Chrome, Firefox, Chrome tab, YouTube, WhatsApp, VS Code, Notepad, "
    "Play the song, Play the next song, Pause the song, Resume the song, Switch to Firefox, Switch to Chrome, "
    "approve, deny, cancel, stop, start, open, close, mute, click, type, scroll."
)

VOICE_APPROVE_PHRASES = frozenset(
    {
        "yes", "yeah", "yep", "yup", "approve", "approved", "approve it", "yes approve",
        "ok approve", "okay approve", "please approve", "yes please", "confirm", "confirmed",
        "allow", "allow it", "go ahead", "proceed", "do it", "ok", "okay", "sure",
        "haan", "ha", "kar do", "theek hai", "yes do it", "okay do it", "ok do it",
    }
)
VOICE_DENY_PHRASES = frozenset(
    {
        "no", "nope", "deny", "denied", "deny it", "no deny", "please deny", "reject", "rejected",
        "cancel", "cancel it", "no cancel", "stop", "stop it", "dont", "don't", "don't do it",
        "dont do it", "abort", "nahi", "na", "mat karo", "ruko", "no thanks",
    }
)


def parse_voice_approval(text: str) -> bool | None:
    """Strictly parse explicit voice Approve/Deny replies (never guesses on ambiguous text)."""
    norm = re.sub(r"[^a-z0-9'\s]+", " ", (text or "").strip().casefold())
    norm = " ".join(norm.split())
    if norm in VOICE_APPROVE_PHRASES:
        return True
    if norm in VOICE_DENY_PHRASES:
        return False
    return None


# ---- Fast-path local command patterns ----

REMEMBER_RE = re.compile(r"^remember\s+([^=:]+?)\s*(?:=|:|is)\s*(.+)$", re.I)
OPEN_APP_RE = re.compile(
    r"^(?:open|launch|start)\s+(.+?)(?:\s+(?:on|in)\s+(chrome|google chrome|edge|microsoft edge|firefox|browser))?[.!?]*$",
    re.I,
)
MEDIA_PAUSE_RE = re.compile(
    r"^(?:(?:stop|pause|resume|toggle)\s+(?:the\s+|this\s+|my\s+)?(?:song|music|video|track|audio|playback|youtube)|pause|resume|unpause)[.!?]*$",
    re.I,
)
MEDIA_NAV_RE = re.compile(
    r"^(?:(?:play|go\s+to|switch\s+to)\s+(?:the\s+)?)?(?:(next|skip|previous|prev)\s+(?:the\s+)?(?:song|music|video|track)|next|previous|(?:mute|unmute)(?:\s+(?:the\s+)?(?:sound|audio|volume))?|(volume\s+up|volume\s+down|increase\s+volume|decrease\s+volume|louder|quieter))[.!?]*$",
    re.I,
)
PLAY_YOUTUBE_RE = re.compile(
    r"^(?:(?:open|go\s+to)\s+(?:https?://)?(?:www\.)?youtube(?:\.com)?\s+(?:and|in|on)\s+)?play\s+(.+?)(?:\s+(?:on|in)\s+(?:youtube(?:\.com)?|chrome|google chrome|edge|firefox))*[.!?]*$",
    re.I,
)
YOUTUBE_SEARCH_RE = re.compile(
    r"^(?:search(?:\s+for)?|find|look\s+up)\s+(.+?)\s+(?:on|in)\s+youtube(?:\.com)?(?:\s+(?:on|in)\s+(chrome|google chrome|edge|microsoft edge|firefox))?[.!?]*$",
    re.I,
)
SEARCH_RE = re.compile(
    r"^(?:search|google)(?:\s+for)?\s+(.+?)(?:\s+(?:on|in)\s+(chrome|google chrome|edge|microsoft edge|firefox|browser))?[.!?]*$",
    re.I,
)
GREETING_RE = re.compile(
    r"^(?:hi|hello|hey|yo|sup|good\s+(?:morning|afternoon|evening)|how\s+are\s+you)(?:\s+atlas)?[.!?]*$",
    re.I,
)
OPEN_FULL_REPLY_RE = re.compile(
    r"^(?:(?:show|so|open|view|read|see|display|expand)\s+)?"
    r"(?:it\s+|this\s+|that\s+|me\s+|the\s+)?"
    r"(?:(?:in|into)\s+)?(?:a\s+|the\s+)?"
    r"(?:full|complete|whole|detailed|expanded)\s+"
    r"(?:view|reply|answer|response|plan|text|message|screen|page|card|mode)"
    r"(?:\s+(?:please|now))?[.!?]*$"
    r"|^(?:open|show|expand|view)\s+(?:this|that|it|the\s+reply|full|details|in\s+full)(?:\s+(?:please|now))?[.!?]*$",
    re.I,
)
ATLAS_SELF_CHECK_RE = re.compile(
    r"^(?:is\s+everything(?:\s+internally)?\s+working(?:\s+fine)?(?:\s+in\s+you)?|check\s+(?:your\s+)?(?:status|health)|open\s+(?:your\s+screen|atlas\s+dashboard|the\s+dashboard))[.!?]*$",
    re.I,
)
OTHER_WINDOW_RE = re.compile(
    r"^(?:switch|go|open|move|flip)\s+(?:to\s+)?(?:the\s+)?(?:another|other|second|next)\s+(?:window|screen|tab)(?:\s+(?:of|in|for)\s+(.+?))?[.!?]*$",
    re.I,
)
SWITCH_RE = re.compile(r"^(?:switch|focus|go|return)\s+(?:(?:back|over)\s+)?(?:to\s+)?(.+?)[.!?]*$", re.I)
# Phrases that describe an in-app tab/section/state rather than a top-level window name.
DESCRIPTIVE_SWITCH_RE = re.compile(
    r"\b(?:tab|tabs|which|where|that|with|playing|audio|sound|speaker|mode|theme|channel|section|page|panel|sidebar|profile|account)\b",
    re.I,
)
SEARCH_CURRENT_TAB_RE = re.compile(
    r"^(?:now\s+)?(?:search|play|find)\s+(?:the\s+|this\s+|for\s+)?(?:song\s+|video\s+)?(?:on|in)\s+(?:this\s+|the\s+)?(?:current\s+|active\s+|same\s+)?(?:tab|page|youtube)[,:]?\s+(.+?)[.!?]*$"
    r"|^(?:now\s+)?(?:search|play|find)\s+(.+?)\s+(?:on|in)\s+(?:this\s+|the\s+)?(?:current\s+|active\s+|same\s+)?tab[.!?]*$",
    re.I,
)
CLOSE_WIN_RE = re.compile(
    r"^close\s+(?:the\s+|this\s+|currently\s+open\s+|current\s+){0,2}(.+?)(?:\s+(?:window|app|tab))?[.!?]*$",
    re.I,
)
# Unmistakable single-control UI actions -> direct 1-call Vision+UIA fast path.
# Multi-step dialogs (e.g. "share entire screen") stay on AgentCore.
DIRECT_SCREEN_ACTION_RE = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you)\s+)?"
    r"(?:(?:turn\s+(?:off|on)|toggle|mute|unmute|deafen|undeafen|disconnect|leave)\s+.*\b(?:mic|microphone|deafen|camera|webcam|voice\s+channel|call|discord|obs|recording)\b.*"
    r"|switch\s+(?:to\s+)?(?:the\s+)?tab\b.*"
    r"|(?:click|tap|press)\s+(?:the\s+|on\s+(?:the\s+)?)?(?!ctrl|alt|shift|enter|esc|escape|space|tab|back|windows?\b).+(?:\bbutton\b|\bicon\b|\btab\b|\boption\b|\bsetting\b|\bmenu\b)"
    r"|(?:start|stop)\s+(?:the\s+)?recording)[.!?]*$",
    re.I,
)
KNOWN_TARGET_APPS = (
    ("discord", "discord"),
    ("whatsapp", "whatsapp"),
    ("spotify", "spotify"),
    ("obs", "obs"),
    ("slack", "slack"),
    ("teams", "teams"),
    ("zoom", "zoom"),
    ("telegram", "telegram"),
    ("vs code", "visual studio code"),
    ("vscode", "visual studio code"),
    ("antigravity", "antigravity"),
    ("notepad", "notepad"),
    ("settings", "settings"),
)
EXISTING_OPEN_RE = re.compile(
    r"^(?:i\s+mean\s+)?(?:open|switch\s+to|focus)\s+(?:the\s+)?(?:existing\s+)?(.+?)\s+(?:existing|already\s+open|opened?)(?:\s+(?:window|app|tab))?[.!?]*$",
    re.I,
)
TAKE_SCREENSHOT_RE = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you|now)\s+)?"
    r"(?:take|capture|grab|save|make)\s+(?:a\s+|the\s+)?(?:screen\s*shot|screen\s+capture|snap)"
    r"(\s+and\s+(?:open|show|view)\s+it)?[.!?]*$"
    r"|^screen\s*shot(?:\s+(?:this|now|please))?[.!?]*$",
    re.I,
)
LIST_WINDOWS_RE = re.compile(r"^(?:list|show)\s+(?:open\s+)?windows?$", re.I)
LIST_DIR_RE = re.compile(r"^(?:list|show)\s+(?:files|folder|dir|directory)(?:\s+in)?\s+(.+)$", re.I)
