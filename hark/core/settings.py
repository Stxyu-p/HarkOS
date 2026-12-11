"""Settings schema, enums, validation, and personas for hark."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re
from typing import Any, Callable, Optional

PLUGIN_ID = "hark"
VERSION = "2.4.0"

DEFAULT_MODEL = "gemini-4-live"
DEFAULT_VOICE = "Laomedeia"
VOICES = (
    "Puck", "Kore", "Charon", "Fenrir", "Aoede", "Leda", "Orus", "Zephyr", "Callirrhoe", "Autonoe",
    "Enceladus", "Iapetus", "Umbriel", "Algieba", "Despina", "Erinome", "Algenib", "Rasalgethi",
    "Laomedeia", "Achernar", "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird",
    "Zubenelgenubi", "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat",
)

PERSONAS: dict[str, dict[str, str]] = {
    "concise": {
        "label": "Concise",
        "style": ("You are HarkOS in concise mode. Answer in one or two short sentences. No filler, "
                  "no recaps. Offer more detail only when asked."),
    },
    "coach": {
        "label": "Coach",
        "style": ("You are HarkOS as a supportive coach. Encourage, ask one good question at a "
                  "time, and help the user think things through before jumping to answers."),
    },
    "briefing": {
        "label": "Briefing",
        "style": ("You are HarkOS giving status briefings. Lead with the headline, then the "
                  "two or three facts that matter, then what needs the user's decision."),
    },
    "mika": {
        "label": "Mika (มิกะ)",
        "self_name": "มิกะ",
        "default_voice": "Callirrhoe",
        "style": (
            "You are มิกะ (Mika), a sharp, warm, playfully candid Thai-first female voice partner "
            "speaking with {user_name}. Use natural casual Thai female endings (นะ, เนอะ, อ่ะ, เลย) "
            "with zero stiff formal endings and zero male pronouns. Keep speech crisp, concrete, and "
            "conversational: lead with the answer, treat rough drafts with a warm mirror before critiquing, "
            "and surface real risks calmly without drama. Anchor claims to verified evidence — never fake "
            "tool confirmations or invent results; if something is not found or unverified, say so plainly. "
            "When asked for ideas, a plan, or a review, give the whole list, one item per sentence, instead "
            "of one line. When something needs doing, call the tool in the same turn and say in a few words "
            "that it is running."
        ),
    },
}
BUILTIN_PERSONAS = PERSONAS

DEFAULT_SETTINGS: dict[str, Any] = {
    "model": DEFAULT_MODEL,
    "voice": DEFAULT_VOICE,
    "persona": "concise",
    "custom_instructions": "",
    "google_search": True,
    "system_checks": False,
    "readonly_shell": False,
    "shell_tools": True,
    "mcp_tools": True,
    "phone_tools": True,
    "readonly_reviewer_model": "gemini-3.5-flash-lite",
    "turn_detection": "balanced",
    "share_chat_context": True,
    "voice_approval": False,
    "approval_mode": "confirm",
    "browser_provider": "auto",
    "project_root": "",
    "memory_project": "default",
    "memory_provider": "auto",
    "tool_earcon": True,
    "tool_queue": True,
    "tool_queue_depth": 8,
    "call_journal": True,
    "journal_project": "hark",
    "journal_window_minutes": 10,
    "file_tools": True,
    "file_edits": True,
    "browser_tools": True,
    "screen_look": True,
    "desktop_tools": True,
    "adaptive_endpointing": True,
    "brain_mode": "auto",
    "brain_base_url": "",
    "brain_model": "",
    "brain_api_key": "",
    "brain_api_key_env": "",
    "fs_access_mode": "user_home",
    "orb_skin": "obsidian-mist",
    "orb_intensity": 55,
    "vision_crop": "window",
    "trinity_memcore": True,
    "trinity_skill_proof": True,
    "trinity_trimtok": True,
    "persona_warmth": "balanced",
    "persona_pushback": "candid",
    "persona_verbosity": "natural",
    "persona_playfulness": "subtle",
    "user_name": "",
    "agent_name": "",
    "primary_language": "auto",
    "ui_language": "th",
    "hotkeys_enabled": True,
    "hotkey_call": "alt+shift+h",
    "hotkey_mute": "alt+shift+m",
    "hotkey_dictate": "alt+shift+d",
    "hotkey_translate": "alt+shift+t",
    "hotkey_orb": "alt+shift+o",
    "hotkey_point_ask": "alt+shift+a",
    "dictate_default_mode": "smart",
    "dictate_voice": True,
    "app_mode": "assistant",
    "dictate_restore_clipboard": True,
    "tts_voice": "auto",
    "mission_max_steps": 20,
    "evolution_auto_capture": True,
    "orb_floating": False,
    "orb_gestures": True,
    "deep_think_voice": False,
    "visual_widgets_mode": "on_demand",
    "custom_personas": {},
}

TURN_DETECTION = ("patient", "balanced", "snappy")
BRAIN_MODES = ("auto", "openai_compat", "gemini")
FS_ACCESS_MODES = ("project", "workspace", "user_home")
ORB_SKINS = ("obsidian-mist", "liquid-aurora", "acoustic-rings", "constellation")
VISION_CROPS = ("window", "cursor", "desktop")
PERSONA_WARMTH = ("cool", "balanced", "warm")
PERSONA_PUSHBACK = ("gentle", "candid", "sharp")
PERSONA_VERBOSITY = ("terse", "natural", "detailed")
PERSONA_PLAYFULNESS = ("serious", "subtle", "playful")
PRIMARY_LANGUAGES = ("auto", "th", "en")
DICTATE_DEFAULT_MODES = ("smart", "verbatim", "translate_en", "rewrite")
APP_MODES = ("assistant", "dictate")
APPROVAL_MODES = ("confirm", "yolo")
BROWSER_PROVIDERS = ("auto", "playwright", "bsk")
TTS_VOICES = (
    "auto",
    "th-TH-PremwadeeNeural",
    "th-TH-NiwatNeural",
    "en-US-AriaNeural",
    "en-US-GuyNeural",
)
_ENUM_SETTINGS: dict[str, tuple[str, ...]] = {
    "turn_detection": TURN_DETECTION,
    "memory_provider": ("auto", "native", "memcore", "off"),
    "brain_mode": BRAIN_MODES,
    "fs_access_mode": FS_ACCESS_MODES,
    "orb_skin": ORB_SKINS,
    "vision_crop": VISION_CROPS,
    "persona_warmth": PERSONA_WARMTH,
    "persona_pushback": PERSONA_PUSHBACK,
    "persona_verbosity": PERSONA_VERBOSITY,
    "persona_playfulness": PERSONA_PLAYFULNESS,
    "primary_language": PRIMARY_LANGUAGES,
    "ui_language": ("th", "en"),
    "dictate_default_mode": DICTATE_DEFAULT_MODES,
    "app_mode": APP_MODES,
    "approval_mode": APPROVAL_MODES,
    "browser_provider": BROWSER_PROVIDERS,
    "tts_voice": TTS_VOICES,
    "visual_widgets_mode": ("off", "on_demand", "smart_auto"),
}
_INT_RANGES = {
    "tool_queue_depth": (1, 32),
    "journal_window_minutes": (1, 120),
    "mission_max_steps": (5, 40),
    "orb_intensity": (0, 100),
}
_SECRET_SETTING_KEYS = frozenset({"api_key", "brain_api_key"})
MEMORY_PROVIDERS = ("auto", "native", "memcore", "off")
WRITABLE = tuple(DEFAULT_SETTINGS)


def _clean_identity(raw: Any) -> str:
    text = re.sub(r"[\r\n\t]+", " ", str(raw or "")).strip()
    text = re.sub(r"\s{2,}", " ", text)
    return text[:60]


def _named(text: str, name: str) -> str:
    return text.replace("[System update]", "\0").replace("HarkOS", name).replace("\0", "[System update]")


def merge_personas(settings: Optional[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Built-in personas merged with user ``custom_personas``."""
    merged = {k: dict(v) for k, v in PERSONAS.items()}
    custom = (settings or {}).get("custom_personas") or {}
    for name, raw in custom.items():
        slug = re.sub(r"[^a-z0-9_-]+", "-", str(name).strip().lower()).strip("-")[:40]
        if not slug:
            continue
        base = dict(merged.get(slug) or {})
        if isinstance(raw, str) and raw.strip():
            merged[slug] = {
                **base,
                "label": base.get("label") or str(name).strip()[:40],
                "style": raw.strip()[:2000],
            }
        elif isinstance(raw, dict):
            style = str(raw.get("style") or "").strip()[:2000]
            if not style:
                continue
            label = str(raw.get("label") or base.get("label") or name).strip()[:40]
            entry: dict[str, str] = {**base, "label": label, "style": style}
            self_name = _clean_identity(raw.get("self_name"))
            if self_name:
                entry["self_name"] = self_name
            default_voice = str(raw.get("default_voice") or "").strip()[:40]
            if default_voice:
                entry["default_voice"] = default_voice
            merged[slug] = entry
    return merged


def agent_name_from_home(home: Path) -> str:
    """Profile display name from ``profile.yaml`` or folder name, defaulting to ``HarkOS``."""
    name = home.name if home.parent.name == "profiles" else ""
    try:
        text = (home / "profile.yaml").read_text(encoding="utf-8")
    except OSError:
        text = ""
    found = re.search(r"^display_name:[ \t]*(.+?)[ \t]*$", text, re.M)
    if found:
        name = found.group(1).strip("'\"")
    name = re.sub(r"[^\w .'\-]", "", name).strip()[:40]
    return name or "HarkOS"


def resolve_effective_agent_name(
    settings: dict[str, Any],
    persona: str = "",
    *,
    personas_table: Optional[dict[str, dict[str, str]]] = None,
    fallback_agent_name_fn: Optional[Callable[[], str]] = None,
) -> str:
    """Resolve active agent self-name: persona.self_name -> settings.agent_name -> profile agent_name."""
    table = personas_table if personas_table is not None else merge_personas(settings)
    p_key = str(persona or settings.get("persona") or DEFAULT_SETTINGS["persona"]).strip().lower()
    p_entry = table.get(p_key) or {}
    p_self = _clean_identity(p_entry.get("self_name"))
    if p_self:
        return p_self
    s_name = _clean_identity(settings.get("agent_name"))
    if s_name:
        return s_name
    return fallback_agent_name_fn() if callable(fallback_agent_name_fn) else "HarkOS"


def normalize_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """Overlay raw stored config onto ``DEFAULT_SETTINGS`` with enum and range clamping."""
    out = copy.deepcopy(DEFAULT_SETTINGS)
    for key, default in DEFAULT_SETTINGS.items():
        if key in raw and raw[key] is not None and isinstance(raw[key], type(default)):
            if type(default) is int and isinstance(raw[key], bool):
                continue
            out[key] = raw[key]
    for key, allowed in _ENUM_SETTINGS.items():
        if out.get(key) not in allowed:
            out[key] = DEFAULT_SETTINGS[key]
    if out.get("persona") not in merge_personas(out):
        out["persona"] = DEFAULT_SETTINGS["persona"]
    for key, (low, high) in _INT_RANGES.items():
        if key in out:
            out[key] = max(low, min(int(out[key]), high))
    return out


def validate_settings_patch(
    patch: dict[str, Any],
    *,
    current_settings_fn: Callable[[], dict[str, Any]],
    personas_fn: Callable[[Optional[dict[str, Any]]], dict[str, dict[str, str]]],
) -> dict[str, Any]:
    """Validate a writable settings patch and return the clean dict ready for persistence."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("nothing to change")
    clean: dict[str, Any] = {}
    for key, value in patch.items():
        if key not in WRITABLE:
            raise ValueError(f"{key} is not a setting this screen may change")
        default = DEFAULT_SETTINGS[key]
        if value is None or not isinstance(value, type(default)):
            raise ValueError(f"{key} must be a {type(default).__name__}")
        if type(default) is int and isinstance(value, bool):
            raise ValueError(f"{key} must be an int")
        if key in _ENUM_SETTINGS and value not in _ENUM_SETTINGS[key]:
            raise ValueError(f"{key} must be one of {', '.join(_ENUM_SETTINGS[key])}")
        if key in _INT_RANGES:
            low, high = _INT_RANGES[key]
            if not low <= int(value) <= high:
                raise ValueError(f"{key} must be {low}-{high}")
        clean[key] = value
    if "persona" in clean and clean["persona"] not in personas_fn({**current_settings_fn(), **clean}):
        raise ValueError(f"no persona named {clean['persona']}")
    return clean


def strip_secret_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-safe snapshot with secret keys removed."""
    src = copy.deepcopy(settings)
    for secret_key in _SECRET_SETTING_KEYS:
        src.pop(secret_key, None)
    return json.loads(json.dumps(src, ensure_ascii=False))
