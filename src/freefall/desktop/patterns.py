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
APPROVAL_STT_PROMPT = "Approve, Approved, Yes, Yes close it, Do it, Go ahead, Go for it, Deny, No, Cancel, Don't do it, Wait, Stop."
INTERRUPT_STT_PROMPT = "ATLAS, Hey ATLAS, Atlast, Cancel, Stop, Wait."
STT_VOCAB_PROMPT = (
    "Open Chrome, Switch to Chrome, Close Chrome, Open YouTube, Open WhatsApp, Open Antigravity, "
    "Open VS Code, Open Notepad, Open Discord, Switch to Firefox, Chrome tab, New tab, Close tab, "
    "Play the song, Pause the song, Next song, Resume, Mute, Unmute, Volume up, Volume down, "
    "Approve, Yes, Close it, Do it, Deny, No, Cancel, Stop, Start, ATLAS, Take screenshot, Scroll down."
)

# ---- Lightweight phonetic / fuzzy repair for common Whisper command mishearings ----

_VERB_REPAIRS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?:twist|which|swift|sweep|wish|fish|fetch|twitch)\s+to\b", re.I), "switch to"),
    (re.compile(r"^(?:oven|opin|opn|upon|up\s+on|hope\s+in|open\s+up)\s+", re.I), "open "),
    (re.compile(r"^(?:clothes|clothe|claws|clown|glows)\s+", re.I), "close "),
    (re.compile(r"^(?:go\s+tube|play\s+to)\s+", re.I), "play "),
)
_TARGET_REPAIRS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:crone|crown|comb|crome|krome|grow\s+me|home\s+tab)\s+tab\b", re.I), "chrome tab"),
    (re.compile(r"\b(?:crone|crown|comb|crome|krome|chorme|chrom|groom|room|from)\b", re.I), "chrome"),
    (re.compile(r"\b(?:anti[\s\-]?gravity|auntie\s+gravity|and\s+the\s+gravity)\b", re.I), "antigravity"),
    (re.compile(r"\b(?:what['’]?s\s+up|whats\s+up|what\s+app|watsapp|watts\s+app)\b", re.I), "whatsapp"),
    (re.compile(r"\byou\s+tube\b", re.I), "youtube"),
    (re.compile(r"\b(?:v\s*s\s*code|vs\s*cold|we\s+s\s+code)\b", re.I), "vs code"),
    (re.compile(r"\bfire\s+box\b", re.I), "firefox"),
    (re.compile(r"\bnote\s+bad\b", re.I), "notepad"),
    (re.compile(r"\b(?:atlast|at\s+last|adlas|atlis)\b", re.I), "atlas"),
)
_CMD_PREFIX_RE = re.compile(
    r"^(?:(?:hey|ok|okay|please|can\s+you|could\s+you|atlas)[,\s]+)*"
    r"(?:open|switch\s+to|focus|go\s+to|close|launch|start|minimize|maximize|show|restart)\b",
    re.I,
)


def repair_command_transcript(text: str) -> str:
    """Repair common Whisper phonetic mishearings strictly in command phrases.

    Examples:
      "open crone" -> "open chrome"
      "twist to comb" -> "switch to chrome"
      "open what's up" -> "open whatsapp"
      "anti-gravity" -> "antigravity"
    Never rewrites general prose or search queries without a command verb.
    """
    raw = " ".join((text or "").strip().split())
    if not raw or len(raw.split()) > 10:
        return raw
    s = raw
    for pat, repl in _VERB_REPAIRS:
        if pat.search(s):
            s = pat.sub(repl, s, count=1)
            break
    if _CMD_PREFIX_RE.match(s):
        for pat, repl in _TARGET_REPAIRS:
            s = pat.sub(repl, s)
    return " ".join(s.split())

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


_APPROVAL_AMBIGUOUS_RE = re.compile(
    r"\b(?:maybe|perhaps|might|not\s+sure|unsure|dunno|don't\s+know|idk|hmm|uh+|um+|wait\s+a|or)\b",
    re.I,
)
_APPROVAL_DENY_RE = re.compile(
    r"\b(?:no|nope|nah|deny|denied|reject|rejected|cancel|cancelled|canceled|abort|stop|wait|hold\s+on|"
    r"never\s*mind|forget\s+it|don't|dont|do\s+not|never|nahi|mat\s+karo|ruko|leave\s+it|skip(?:\s+it)?|keep\s+it|not\s+now)\b",
    re.I,
)
_APPROVAL_YES_LEAD_RE = re.compile(
    r"^(?:(?:hey|ok|okay|atlas|please|just)\s+)*"
    r"(?:yes|yeah|yep|yup|ya|approve|approved|confirm|confirmed|allow|allowed|"
    r"go\s+ahead|go\s+for\s+it|proceed|do\s+it|do\s+that|sure(?:\s+thing)?|alright|all\s+right|"
    r"fine|of\s+course|absolutely|definitely|sounds\s+good|looks\s+good|"
    r"please\s+do|ok|okay|haan|ha|kar\s+do|band\s+kar\s+do|theek\s+hai|bilkul|chalo)"
    r"(?:\s+(?:please|atlas|now|bro|buddy|just|it|that|this|close|shut|open|press|send|save|delete|launch|"
    r"run|create|exit|quit|approve|approved|confirm|allow|proceed|go|ahead|for|do|yes|yeah|ok|okay|"
    r"the|my|tab|window|app|file|folder|message|kar|do|band|hai))*"
    r"$",
    re.I,
)
_APPROVAL_ACTION_CONFIRM_RE = re.compile(
    r"^(?:(?:hey|ok|okay|yes|yeah|yep|yup|ya|sure|alright|please|atlas)\s+)*"
    r"(?:go\s+ahead(?:\s+and)?|you\s+can(?:\s+just)?|just)\s+"
    r"(?:close|shut|open|press|do|run|launch|save|create|exit|quit|approve|allow)\b"
    r"(?:\s+\w+){0,4}$",
    re.I,
)


def parse_voice_approval(text: str) -> bool | None:
    """Understand natural voice Approve/Deny replies while rejecting ambiguous/unrelated speech.

    Safety invariants:
    - Questions (`?`), hedged replies (`maybe`, `not sure`, `yes or no`), and unrelated
      sentences always return `None` (never guess approval on consequential actions!).
    - Any explicit negation/deny wins over affirmative words (`"yes wait no cancel"` -> False
      or None when mixed with hedging).
    """
    raw = (text or "").strip()
    if not raw or "?" in raw:
        return None
    norm = re.sub(r"[^a-z0-9'\s]+", " ", raw.casefold())
    norm = " ".join(norm.split())
    if not norm:
        return None
    if norm in VOICE_APPROVE_PHRASES:
        return True
    if norm in VOICE_DENY_PHRASES:
        return False
    # Never guess on long unrelated sentences or hedged/contradictory phrasing.
    words = norm.split()
    if len(words) > 8:
        return None
    if _APPROVAL_AMBIGUOUS_RE.search(norm):
        return None
    has_deny = bool(_APPROVAL_DENY_RE.search(norm))
    has_yes = bool(_APPROVAL_YES_LEAD_RE.match(norm) or _APPROVAL_ACTION_CONFIRM_RE.match(norm))
    if has_deny and has_yes:
        # Explicit phrases like "no don't do it" don't match yes_lead; if both appear
        # (e.g. "yes actually no"), refuse to auto-approve — treat as deny.
        return False
    if has_deny:
        return False
    if has_yes:
        return True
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
# ---- ATLAS self-voice & TTS settings patterns ----

TTS_CHANGE_VOICE_RE = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you|hey\s+atlas|atlas)[,\s]+)?"
    r"(?:change|switch|set|make|use|turn)\s+(?:your\s+|the\s+|my\s+)?(?:atlas\s+)?voice"
    r"(?:\s+(?:to|into|as))?\s+(?:a\s+|an\s+|the\s+)?(.+?)(?:\s+voice)?(?:\s+(?:please|now|for\s+me))?[.!?]*$"
    r"|^(?:(?:please|can\s+you|could\s+you|hey\s+atlas|atlas)[,\s]+)?"
    r"(?:change|switch|set|use|speak\s+(?:in|with)|talk\s+(?:in|with))\s+(?:to\s+)?(?:a\s+|an\s+|the\s+)?(female|male|woman|girl|lady|man|boy|zira|david)(?:\s+voice)?(?:\s+(?:please|now|for\s+me))?[.!?]*$",
    re.I,
)
TTS_STOP_SPEAK_RE = re.compile(
    r"^(?:(?:please|ok|okay|hey\s+atlas|atlas)[,\s]+)?"
    r"(?:stop\s+(?:speaking|talking)|be\s+quiet|quiet\s+please|shut\s+up|"
    r"(?:turn\s+off|disable|mute)\s+(?:your\s+|the\s+)?(?:voice|speech|tts|audio\s+reply|speaking)|"
    r"mute\s+yourself|don'?t\s+speak|do\s+not\s+speak)(?:\s+(?:right\s+now|now|please|atlas))?[.!?]*$",
    re.I,
)
TTS_START_SPEAK_RE = re.compile(
    r"^(?:(?:please|ok|okay|hey\s+atlas|atlas)[,\s]+)?"
    r"(?:(?:can|could|will)\s+(?:you|u)\s+(?:speak|talk)(?:\s+(?:to\s+me|right\s+now|now|please))?|"
    r"(?:speak|talk)\s+(?:to\s+me|right\s+now|now|out\s+loud)|"
    r"(?:turn\s+on|enable|unmute)\s+(?:your\s+|the\s+)?(?:voice|speech|tts|speaking)|"
    r"unmute\s+yourself|say\s+something|test\s+(?:your\s+)?voice)[.!?]*$",
    re.I,
)
TTS_SPEED_RE = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you|hey\s+atlas|atlas)[,\s]+)?"
    r"(?:(speak|talk)\s+(?:a\s+bit\s+|a\s+little\s+|slightly\s+)?(faster|quicker|slower|normally)|"
    r"(speed\s+up|slow\s+down)(?:\s+(?:your\s+)?(?:voice|speech))?|"
    r"(?:reset|normal)\s+(?:your\s+)?(?:voice|speech)\s+speed)(?:\s+(?:please|now))?[.!?]*$",
    re.I,
)
TTS_INFO_RE = re.compile(
    r"^(?:what|which)\s+voices?\s+(?:are\s+you\s+using|do\s+you\s+have|are\s+available|can\s+you\s+use)"
    r"(?:\s+(?:right\s+now|now|please))?[.!?]*$",
    re.I,
)

TIME_DATE_RE = re.compile(
    r"^(?:(?:what(?:'s|\s+is)\s+(?:the\s+)?|tell\s+me\s+(?:the\s+)?)?(?:current\s+)?(?:time|date|day)|what\s+(?:time|day)\s+is\s+(?:it|today)|today'?s\s+date)(?:\s+(?:right\s+now|now|today|please))?[.!?]*$",
    re.I,
)
BATTERY_RE = re.compile(
    r"^(?:(?:what(?:'s|\s+is)\s+(?:my\s+|the\s+)?|check\s+(?:my\s+|the\s+)?|how\s+much\s+)?battery(?:\s+(?:level|status|percentage|left))?|is\s+(?:it|my\s+laptop|the\s+battery)\s+charging)(?:\s+(?:right\s+now|now|please))?[.!?]*$",
    re.I,
)
ACTIVE_CONTEXT_RE = re.compile(
    r"^(?:what(?:'s|\s+is)\s+(?:the\s+)?(?:active|current|open)\s+(?:app|window|tab)|what\s+(?:app|window|tab)\s+(?:is\s+open|am\s+i\s+(?:in|on|using))|which\s+(?:app|window|tab)\s+is\s+(?:active|open))[.!?]*$",
    re.I,
)
WINDOW_STATE_RE = re.compile(
    r"^(minimize|maximise|maximize|restore)\s+(?:this\s+|the\s+|current\s+)?(?:window|app|screen)(?:\s+(?:please|now))?[.!?]*$",
    re.I,
)
LIST_WINDOWS_RE = re.compile(r"^(?:list|show)\s+(?:open\s+)?windows?$", re.I)
LIST_DIR_RE = re.compile(r"^(?:list|show)\s+(?:files|folder|dir|directory)(?:\s+in)?\s+(.+)$", re.I)
