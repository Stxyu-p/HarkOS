"""hark Standalone Voice Secretary: backend core shared by runtime & API routes.

Owns everything that needs the user's Gemini API pool or local HARK state:

* settings (``config.json`` in HARK's OS-native user-data directory) with schema defaults;
* API key resolution via ``hark.llm.pool``, environment variables, or the OS credential store;
* the Live model list and ephemeral-token mint (locking model, voice, system instruction,
  and tool catalog server-side so the browser renderer never holds raw keys);
* the system instruction, personas, and standalone tool catalog;
* server-side tools: local/MemCore memory recall, cross-call continuity, desktop/vision/reader
  actions, guarded project file edits, local stdio MCP, and read-only sandbox checks.
"""

from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

_PKG_ROOT = str(Path(__file__).resolve().parent)
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)
_HARK_SUBPKG = str(Path(__file__).resolve().parent / "hark")
_existing_hark = sys.modules.get("hark")
if _existing_hark is not None and hasattr(_existing_hark, "__path__") and _HARK_SUBPKG not in _existing_hark.__path__:
    _existing_hark.__path__.append(_HARK_SUBPKG)

from hark.core.events import PROGRESS_BUS  # noqa: E402
from hark.core.approvals import APPROVAL_QUEUE, APPROVAL_SCOPES, UI_SESSIONS  # noqa: E402
from hark.agent.runner import MissionRunner  # noqa: E402
from hark.agent.evolve import EvolutionEngine  # noqa: E402
from hark.agent.specialists import (  # noqa: E402
    list_agents as _list_specialists, route_agent, restrict_tool_parameters,
)
from hark.agent.dictate import DictateEngine, VALID_MODES as DICTATE_MODES  # noqa: E402
from hark.llm.brain import BrainClient, BrainConfig  # noqa: E402
from hark.plugins.trinity import (  # noqa: E402
    MemCoreBridge,
    SkillProofBridge,
    TrimtokBridge,
    trinity_status,
)


from hark.core.settings import (  # noqa: E402,F401
    APP_MODES,
    BRAIN_MODES,
    BUILTIN_PERSONAS,
    DEFAULT_MODEL,
    DEFAULT_SETTINGS,
    DEFAULT_VOICE,
    DICTATE_DEFAULT_MODES,
    FS_ACCESS_MODES,
    MEMORY_PROVIDERS,
    ORB_SKINS,
    PERSONAS,
    PERSONA_PLAYFULNESS,
    PERSONA_PUSHBACK,
    PERSONA_VERBOSITY,
    PERSONA_WARMTH,
    PLUGIN_ID,
    PRIMARY_LANGUAGES,
    TTS_VOICES,
    TURN_DETECTION,
    VERSION,
    VISION_CROPS,
    VOICES,
    WRITABLE,
    _ENUM_SETTINGS,
    _INT_RANGES,
    _SECRET_SETTING_KEYS,
    _clean_identity,
    _named,
    agent_name_from_home as _agent_name_from_home,
    merge_personas as _merge_personas,
    normalize_settings as _normalize_settings,
    resolve_effective_agent_name as _resolve_effective_agent_name,
    strip_secret_settings as _strip_secret_settings,
    validate_settings_patch as _validate_settings_patch,
)
from hark.core.prompts import (  # noqa: E402,F401
    NOISY_ROOM_LEVEL,
    _CARRY_OVER_SUMMARISE_AT,
    _POLICY,
    _POLICY_BASE,
    _S,
    _activity_detection,
    _first_sentence,
    _fn,
    _live_supports_search,
    _persona_slider_guidance,
    build_live_setup as _build_live_setup,
    build_policy_text as _build_policy_text,
    build_system_instruction as _build_system_instruction_impl,
    build_tool_catalog as _build_tool_catalog,
    condense_carry_over as _condense_carry_over_impl,
)

API_ROOT = "https://generativelanguage.googleapis.com"
# Ephemeral tokens are minted on v1beta and spent on the v1alpha *Constrained* socket (verified).
TOKEN_URL = f"{API_ROOT}/v1beta/auth_tokens"
MODELS_URL = f"{API_ROOT}/v1beta/models"
WS_URL = ("wss://generativelanguage.googleapis.com/ws/"
          "google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContentConstrained")

# Common Gemini key names. HARK's own name first, then the other conventional names.
KEY_ENV_NAMES = ("GEMINI_LIVE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")

# Live models that are not conversational assistants.
_NON_CONVERSATIONAL = re.compile(r"transcribe|translate|robotics", re.I)

TOKEN_TTL_MINUTES = 30
NEW_SESSION_WINDOW_MINUTES = 2
HTTP_TIMEOUT = 20


def _home() -> Path:
    return _host().home_dir()


def load_settings() -> dict[str, Any]:
    """Effective settings: schema defaults overlaid with standalone config."""
    return _normalize_settings(_host().read_raw_settings(PLUGIN_ID))


def save_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Write a validated patch into the standalone config and return the result."""
    clean = _validate_settings_patch(patch, current_settings_fn=load_settings, personas_fn=personas)
    _host().write_settings_patch(PLUGIN_ID, clean)
    return load_settings()


def export_settings(settings: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Return a clean JSON-safe settings snapshot with secret keys strictly stripped."""
    src = settings if isinstance(settings, dict) else load_settings()
    return _strip_secret_settings(src)


def import_settings(data: dict[str, Any]) -> dict[str, Any]:
    """Import a validated subset of settings, ignoring unknown and secret keys."""
    if not isinstance(data, dict):
        raise ValueError("settings payload must be an object")
    clean = {k: v for k, v in data.items() if k not in _SECRET_SETTING_KEYS and k in WRITABLE}
    return load_settings() if not clean else save_settings(clean)


def set_persona(name: str, style: str, *, label: str = "", self_name: str = "") -> dict[str, Any]:
    """Add or replace one custom persona (preserving built-ins), with optional ``label`` and ``self_name``."""
    slug = re.sub(r"[^a-z0-9_-]+", "-", str(name or "").strip().lower()).strip("-")[:40]
    text = str(style or "").strip()[:2000]
    if not slug or not text:
        raise ValueError("a persona needs a name and a style")
    if slug in PERSONAS:
        raise ValueError(f"{slug} is a built-in persona")
    current = dict(load_settings().get("custom_personas") or {})
    clean_label = str(label or "").strip()[:40]
    clean_self = _clean_identity(self_name)
    if clean_label or clean_self:
        entry: dict[str, str] = {"label": clean_label or str(name).strip()[:40], "style": text}
        if clean_self:
            entry["self_name"] = clean_self
        current[slug] = entry
    else:
        current[slug] = text
    return save_settings({"custom_personas": current})


def delete_persona(name: str) -> dict[str, Any]:
    slug = re.sub(r"[^a-z0-9_-]+", "-", str(name or "").strip().lower()).strip("-")[:40]
    current = dict(load_settings().get("custom_personas") or {})
    if slug not in current:
        raise ValueError(f"no custom persona named {slug}")
    current.pop(slug)
    patch: dict[str, Any] = {"custom_personas": current}
    if load_settings().get("persona") == slug:
        patch["persona"] = DEFAULT_SETTINGS["persona"]
    return save_settings(patch)


def agent_name() -> str:
    """What this profile's agent is called: display name, then profile, then HarkOS."""
    return _agent_name_from_home(_home())


def effective_agent_name(settings: Optional[dict[str, Any]] = None, persona: str = "") -> str:
    """Resolve active agent self-name: persona.self_name -> settings.agent_name -> agent_name()."""
    s = settings if isinstance(settings, dict) else load_settings()
    return _resolve_effective_agent_name(
        s, persona, personas_table=personas(s), fallback_agent_name_fn=agent_name,
    )


def personas(settings: Optional[dict[str, Any]] = None) -> dict[str, dict[str, str]]:
    """Built-in personas plus the user's ``custom_personas`` (str or ``{label, style, self_name?}``)."""
    return _merge_personas(settings or load_settings())


# ── credentials ─────────────────────────────────────────────────────────────────────────────────

def resolve_api_key() -> tuple[str, str]:
    """``(key, source)`` for the active profile or standalone pool; ``("", "")`` when none is set."""
    key, source = _host().resolve_api_key(KEY_ENV_NAMES, _pool())
    return (key or ""), (source or "")


def _key_fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:16]


class GeminiApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _google_request(url: str, key: str, body: Optional[dict] = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode() or "{}").get("error", {}).get("message", "")
        except Exception:
            detail = ""
        raise GeminiApiError(exc.code, _scrub(detail) or f"Gemini API returned HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise GeminiApiError(0, f"Could not reach the Gemini API: {exc.reason}") from None


def _scrub(text: str) -> str:
    """Error text from Google can echo the request; never let a key-shaped string through."""
    return re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "[redacted]", str(text))[:400]


# ── models ──────────────────────────────────────────────────────────────────────────────────────

_MODELS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_MODELS_TTL = 600.0
_MODELS_LOCK = threading.Lock()


def list_live_models(key: str, *, include_all: bool = False) -> list[dict[str, Any]]:
    """Live (``bidiGenerateContent``) models this key can use, conversational ones by default."""
    fp = _key_fingerprint(key)
    with _MODELS_LOCK:
        hit = _MODELS_CACHE.get(fp)
    if hit and time.time() - hit[0] < _MODELS_TTL:
        models = hit[1]
    else:
        models, page = [], ""
        for _ in range(10):
            url = f"{MODELS_URL}?pageSize=200" + (f"&pageToken={page}" if page else "")
            payload = _google_request(url, key)
            for m in payload.get("models") or []:
                if "bidiGenerateContent" not in (m.get("supportedGenerationMethods") or []):
                    continue
                mid = str(m.get("name", "")).removeprefix("models/")
                models.append({"id": mid, "label": m.get("displayName") or mid,
                               "description": (m.get("description") or "")[:200],
                               "conversational": not _NON_CONVERSATIONAL.search(mid)})
            page = payload.get("nextPageToken") or ""
            if not page:
                break
        with _MODELS_LOCK:
            _MODELS_CACHE[fp] = (time.time(), models)
    shown = models if include_all else [m for m in models if m["conversational"]]
    return sorted(shown, key=lambda m: (m["id"] != DEFAULT_MODEL, m["id"]))


_MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9.\-]{1,80}$")


def valid_model_id(model: str) -> bool:
    return bool(_MODEL_ID.match(model or ""))


# ── tool catalog ────────────────────────────────────────────────────────────────────────────────
# ``where``: ``client``/``call`` tools run in the UI; ``server`` tools run in the backend.

def tool_catalog(settings: dict[str, Any]) -> list[dict[str, Any]]:
    return _build_tool_catalog(settings, registry=_tools().REGISTRY, personas_fn=personas)


def _policy(settings: dict[str, Any]) -> str:
    return _build_policy_text(settings, tool_catalog_fn=tool_catalog, registry=_tools().REGISTRY, policy_base=_POLICY_BASE)


def _condense_carry_over(raw: str) -> str:
    return _condense_carry_over_impl(raw, api_key_fn=resolve_api_key, pool_mod=_pool(), logger=logger)


def build_system_instruction(settings: dict[str, Any], *, persona: str, context: dict[str, Any]) -> str:
    return _build_system_instruction_impl(
        settings,
        persona=persona,
        context=context,
        personas_fn=personas,
        effective_agent_name_fn=effective_agent_name,
        policy_fn=_policy,
        journal_state_fn=journal_state,
        build_continuity_fn=build_continuity_context,
        project_root_fn=_project_root,
        evolution_engine_fn=get_evolution_engine,
        trinity_info_fn=trinity_info,
        pool_mod=_pool(),
        carry_over_fn=_condense_carry_over,
    )


def build_setup(settings: dict[str, Any], *, model: str, voice: str, persona: str,
                context: dict[str, Any], resume_handle: str = "",
                noise: float = 0.0) -> tuple[dict[str, Any], list[dict]]:
    return _build_live_setup(
        settings,
        model=model,
        voice=voice,
        persona=persona,
        context=context,
        resume_handle=resume_handle,
        noise=noise,
        tool_catalog_fn=tool_catalog,
        system_instruction_fn=build_system_instruction,
        activity_detection_fn=_activity_detection,
    )


def _iso(ts: _dt.datetime) -> str:
    return ts.astimezone(_dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _persona_label(persona: str, settings: dict[str, Any]) -> str:
    return personas(settings)[persona]["label"]


def create_session(body: dict[str, Any]) -> dict[str, Any]:
    """Mint a single-use ephemeral token whose constraints carry the whole setup.

    ``body``: optional ``model``, ``voice``, ``persona``, ``resume_handle`` and ``context``
    (``chat_title``, ``recent`` [{role, text}], ``carry_over``). Overrides are validated; the
    token, never the key, goes back to the client.
    """
    key, _source = resolve_api_key()
    if not key:
        raise GeminiApiError(412, "No Gemini API key is set. Add one in the plugin settings.")
    settings = load_settings()
    if body.get("no_search"):
        settings = {**settings, "google_search": False}
    deep_think = bool(body.get("deep_think")) if "deep_think" in body else bool(settings.get("deep_think_voice"))
    raw_model = str(body.get("model") or "").strip().removeprefix("models/")
    if raw_model:
        model = raw_model
    elif deep_think:
        model = "gemini-3.8-live-extended-thinking"
    else:
        model = str(settings["model"]).strip().removeprefix("models/")
    if not valid_model_id(model):
        raise GeminiApiError(400, "That model name is not valid.")
    voice = str(body.get("voice") or settings["voice"]).strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,40}", voice):
        voice = DEFAULT_VOICE
    persona = str(body.get("persona") or settings["persona"]).strip().lower()
    if persona not in personas(settings):
        persona = DEFAULT_SETTINGS["persona"]
    # A noisy room needs a wider end-of-speech window; the engine reports what it hears.
    try:
        noise = float(body.get("noise") or 0.0)
    except (TypeError, ValueError):
        noise = 0.0
    handle = str(body.get("resume_handle") or "").strip()
    if handle and not re.fullmatch(r"[A-Za-z0-9_\-./=+:]{8,2048}", handle):
        handle = ""
    context = body.get("context") if isinstance(body.get("context"), dict) else {}

    setup, routes = build_setup(settings, model=model, voice=voice, persona=persona,
                                context=context, resume_handle=handle, noise=noise)
    now = _dt.datetime.now(_dt.timezone.utc)
    expires = now + _dt.timedelta(minutes=TOKEN_TTL_MINUTES)
    token = _google_request(TOKEN_URL, key, {
        "uses": 1,
        "expireTime": _iso(expires),
        "newSessionExpireTime": _iso(now + _dt.timedelta(minutes=NEW_SESSION_WINDOW_MINUTES)),
        "bidiGenerateContentSetup": setup,
    })
    name = str(token.get("name") or "")
    if not name:
        raise GeminiApiError(502, "Gemini did not return a session token.")
    return {"token": name, "ws_url": WS_URL, "model": model, "voice": voice, "persona": persona,
            "persona_label": _persona_label(persona, settings),
            "agent_name": effective_agent_name(settings, persona),
            "voice_approval": bool(settings.get("voice_approval")), "tools": routes,
            "project_root": str(settings.get("project_root") or ""),
            "tool_earcon": bool(settings.get("tool_earcon", True)),
            "tool_queue": bool(settings.get("tool_queue", True)),
            "tool_queue_depth": int(settings.get("tool_queue_depth") or 8),
            "expires_at": _iso(expires), "resumed": bool(handle)}


# ── sibling module loader & server tools ────────────────────────────────────────────────────────

_MAX_RESULT = 6000


def _clip(text: str, limit: int = _MAX_RESULT) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit] + " …[truncated]"


_SIBLING_LOCK = threading.RLock()


def _load_sibling(module_name: str, filename: str):
    """Load a sibling .py beside this file, however hark_core itself was imported."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
    with _SIBLING_LOCK:
        module = sys.modules.get(module_name)
        if module is not None and getattr(module, "__file__", None) == path:
            if hasattr(module, "bind_core"):
                module.bind_core(sys.modules[__name__])
            return module
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(module_name, None)
            raise
        if hasattr(module, "bind_core"):
            module.bind_core(sys.modules[__name__])
        return module


def _host():
    return _load_sibling("hark_host", "hark_host.py")


def _memory():
    return _load_sibling("hark_memory", "hark_memory.py")


def _files():
    return _load_sibling("hark_files", "hark_files.py")


def _shell():
    return _load_sibling("hark_shell", "hark_shell.py")


def _pool():
    return _load_sibling("hark_pool", "hark_pool.py")


def _mcp():
    return _load_sibling("hark_mcp", "hark_mcp.py")


def _tts():
    return _load_sibling("hark_tts", "hark_tts.py")


def _tools():
    mod = _load_sibling("hark_tools", "hark_tools.py")
    mod.register_core_tools(sys.modules[__name__])
    return mod


# ── memory, journal & threads (delegated to hark_memory.py) ─────────────────────────────────────

def _active_memory_provider_name() -> str: return _memory().active_memory_provider_name()
def _builtin_memory(query: str) -> list[str]: return _memory().builtin_memory(query)
def effective_memory_provider() -> str: return _memory().effective_memory_provider()
def memory_state() -> dict[str, Any]: return _memory().memory_state()
def memory_inventory() -> dict[str, Any]: return _memory().memory_inventory()
def recall_memory(query: str) -> dict[str, Any]: return _memory().recall_memory(query)
def remember(text: str, kind: str = "") -> dict[str, Any]: return _memory().remember(text, kind)
def _memcore_cli(*args: str): return _memory().memcore_cli(*args)
def _memcore_search(query: str, limit: int = 5, project: str = ""): return _memory().memcore_search(query, limit, project)
def trim_event_log(path: Path, max_bytes: int = 2_000_000, keep: int = 5000) -> bool: return _memory().trim_event_log(path, max_bytes, keep)
def journal_state(limit: int = 6) -> dict[str, Any]: return _memory().journal_state(limit)
def journal_note(payload: dict[str, Any]) -> dict[str, Any]: return _memory().journal_note(payload)
def recent_call_digests(limit: int = 3) -> list[dict[str, Any]]: return _memory().recent_call_digests(limit)
def build_continuity_context(limit: int = 3) -> str: return _memory().build_continuity_context(limit)
def condense_messages(msgs: list[dict[str, Any]], limit: int = 8) -> list[dict[str, str]]: return _memory().condense_messages(msgs, limit)


# ── project files & screen capture (delegated to hark_files.py) ─────────────────────────────────

def _project_root() -> Optional[Path]: return _files().project_root()
def _project_file(relative: Any) -> Path: return _files().project_file(relative)
def _edit_scope_key() -> str: return _files().edit_scope_key()
def read_project_file(args: dict[str, Any]) -> dict[str, Any]: return _files().read_project_file(args)
def grep_project(args: dict[str, Any]) -> dict[str, Any]: return _files().grep_project(args)
def edit_project_file(args: dict[str, Any]) -> dict[str, Any]: return _files().edit_project_file(args)
def answer_edit(approve: bool, edit_id: str = "") -> dict[str, Any]: return _files().answer_edit(approve, edit_id)
def edit_requires_click(edit_id: str = "") -> bool: return _files().edit_requires_click(edit_id)
def issue_edit_proof(edit_id: str, *, session_id: str, approve: bool = True, ttl: float = 60.0) -> dict[str, Any]: return _files().issue_edit_proof(edit_id, session_id=session_id, approve=approve, ttl=ttl)
def verify_edit_proof(edit_id: str, proof: Optional[str], *, session_id: Optional[str], approve: bool = True) -> Any: return _files().verify_edit_proof(edit_id, proof, session_id=session_id, approve=approve)
def undo_project_file(args: dict[str, Any]) -> dict[str, Any]: return _files().undo_project_file(args)
def _capture_windows(out: Path, max_width: int) -> None: return _files().capture_windows(out, max_width)
def capture_screen(max_width: int = 1280, mode: Optional[str] = None) -> dict[str, Any]: return _files().capture_screen(max_width, mode=mode)


# ── system checks & read-only shell ─────────────────────────────────────────────────────────────

def _run(argv: list[str], cwd: Optional[str] = None) -> str:
    if not shutil.which(argv[0]):
        return f"{argv[0]} is not available on this machine."
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=8, cwd=cwd, stdin=subprocess.DEVNULL,
                          env={"PATH": os.environ.get("PATH", os.defpath),
                               "LC_ALL": "C", "LANG": "C"})
    return _clip((proc.stdout or proc.stderr or "").strip(), 3000)


def _workspace_cwd() -> Optional[str]:
    """The one project folder for shell work: the configured ``project_root``."""
    project = str(load_settings().get("project_root") or "").strip()
    if project and Path(project).is_dir():
        return project
    return None


def _time_check() -> str:
    return _dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M:%S %Z")


# Fixed argv per check: no user text ever reaches a command line.
SYSTEM_CHECKS: dict[str, Callable[[], str]] = {
    "time": _time_check,
    "uptime": lambda: _run(["uptime"]),
    "load": lambda: _run(["uptime"]),
    "memory": lambda: _run(["free", "-h"]) if shutil.which("free") else _run(["vm_stat"]),
    "disk": lambda: _run(["df", "-h", "/"]),
    "os": lambda: _run(["uname", "-srm"]),
    "top_processes": lambda: _run(["ps", "-Ao", "pid,pcpu,pmem,comm", "-r"]
                                  if shutil.which("vm_stat") else
                                  ["ps", "-eo", "pid,pcpu,pmem,comm", "--sort=-pcpu"]),
    "git_status": lambda: _run(["git", "status", "-sb"], cwd=_workspace_cwd())
    if _workspace_cwd() else "No workspace folder is configured.",
    "git_log": lambda: _run(["git", "log", "--oneline", "-8"], cwd=_workspace_cwd())
    if _workspace_cwd() else "No workspace folder is configured.",
}


def system_check(check: str) -> dict[str, Any]:
    if not load_settings().get("system_checks", False):
        return {"error": "System checks are turned off in the hark settings."}
    fn = SYSTEM_CHECKS.get(str(check or ""))
    if fn is None:
        return {"error": f"Unknown check. Choose one of: {', '.join(sorted(SYSTEM_CHECKS))}."}
    try:
        return {"check": check, "output": fn()}
    except subprocess.TimeoutExpired:
        return {"check": check, "error": "timed out"}


def _transcript_text(context: Optional[dict[str, Any]]) -> str:
    rows = (context or {}).get("transcript") or []
    lines = []
    for row in rows[-16:] if isinstance(rows, list) else []:
        if isinstance(row, dict):
            who = {"user": "User", "assistant": "Assistant"}.get(str(row.get("role")), "App")
            text = re.sub(r"\s+", " ", str(row.get("text") or "")).strip()[:400]
            if text:
                lines.append(f"{who}: {text}")
    return "\n".join(lines)


def _pooled_review_request(url: str, key: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Route safety-reviewer calls through the 10-key pool with 429 rotation and fallback."""
    pool_mod = _pool()
    match = re.search(r"/models/([^/:]+):", url)
    requested_model = match.group(1) if match else "gemini-3.5-flash-lite"
    ladder = tuple(dict.fromkeys((requested_model, *pool_mod.DECISION_LADDER)))

    def _invoke(k: str, m: str) -> dict[str, Any]:
        target_url = re.sub(r"/models/[^/:]+:", f"/models/{m}:", url) if match else url
        try:
            return _google_request(target_url, k, payload)
        except GeminiApiError as exc:
            raise pool_mod.PoolError(exc.status, str(exc)) from None

    try:
        _, resp = pool_mod.POOL.call_with_fallback(ladder, _invoke, fallback_key=key or "")
        return resp
    except pool_mod.PoolError as exc:
        raise GeminiApiError(exc.status, str(exc)) from None


def run_readonly(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    settings = load_settings()
    key, _source = resolve_api_key()
    model = str(settings.get("readonly_reviewer_model") or "").strip() or "gemini-3.5-flash-lite"
    if not valid_model_id(model):
        return {"error": "The reviewer model id in the settings is not valid."}
    why = re.sub(r"\s+", " ", str(args.get("why") or "")).strip()[:200]
    transcript = _transcript_text(context)
    if why:
        transcript += f"\n(The assistant says the user wants: {why})"
    result = _shell().run_readonly(
        str(args.get("command") or ""), transcript, enabled=bool(settings.get("readonly_shell", False)),
        key=key, model=model, cwd=_workspace_cwd(), request=_pooled_review_request, blocked_home=str(_home()))
    logger.info("hark: run_readonly %r -> %s", str(args.get("command") or "")[:120],
                "refused (" + result.get("layer", "") + ")" if result.get("refused") else "ran")
    return result


# ── unified server tool dispatcher ──────────────────────────────────────────────────────────────

def run_server_tool(name: str, args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    args = args if isinstance(args, dict) else {}
    registry = _tools().REGISTRY
    if registry.get(name) is None:
        return {"error": f"{name} is not a server tool"}
    tool_ctx = dict(context) if isinstance(context, dict) else {}
    tool_ctx.setdefault("scope", _edit_scope_key())
    tool_ctx.setdefault("project_root", _project_root())
    try:
        res = registry.dispatch(name, args, load_settings(), tool_ctx)
        return res if res is not None else {"error": f"{name} is not a server tool"}
    except Exception as exc:
        logger.warning("hark: tool %s failed: %s", name, exc)
        return {"error": f"{name} failed: {type(exc).__name__}"}


# ── v3 shared runtime singletons & helpers ──────────────────────────────────────────────────────

def capture_evolution_incident(
    tool: str, error: str, args: Optional[dict[str, Any]] = None,
    context: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Persist a redacted metadata-only incident when automatic capture is enabled."""
    ctx = context if isinstance(context, dict) else {}
    # MissionRunner owns capture for mission calls so the pipeline cannot double-count them.
    if ctx.get("mission"):
        return None
    settings = load_settings()
    if not bool(settings.get("evolution_auto_capture", True)):
        return None

    supplied_keys = (args or {}).get("__argument_keys") if isinstance(args, dict) else None
    argument_keys = supplied_keys if isinstance(supplied_keys, list) else list((args or {}).keys())
    metadata: dict[str, Any] = {
        "source": str(ctx.get("source") or "tool_pipeline")[:40],
        "argument_keys": sorted(str(key)[:80] for key in argument_keys)[:40],
    }
    for key in ("mission_id", "step", "call_index"):
        value = ctx.get(key)
        if isinstance(value, (str, int, float)):
            metadata[key] = value
    try:
        return get_evolution_engine().capture_incident(
            tool, error, context=metadata, kind=f"{metadata['source']}_error",
        )
    except Exception as exc:
        logger.debug("hark: automatic incident capture unavailable (%s)", type(exc).__name__)
        return None


def _dictate_llm_fn(system_prompt: str, user_text: str) -> str:
    """Run brain post-processing for translate_en / rewrite dictate modes when configured."""
    if str(system_prompt or "").startswith("Clean dictation"):
        return user_text
    try:
        brain = get_brain_client()
        if not (brain.config.api_key or brain.config.base_url):
            return user_text
        res = brain.chat([{"role": "user", "content": user_text}], system=system_prompt, max_tokens=1024)
        return str((res or {}).get("text") or "").strip() or user_text
    except Exception:
        return user_text


MISSION_RUNNER = MissionRunner(restore_on_init=False, incident_callback=capture_evolution_incident)
EVOLUTION_ENGINE = EvolutionEngine()
DICTATE_ENGINE = DictateEngine(llm_fn=_dictate_llm_fn)
TRINITY: dict[str, Any] = {
    "memcore": MemCoreBridge(enabled=True),
    "skill_proof": SkillProofBridge(enabled=True),
    "trimtok": TrimtokBridge(enabled=True),
}
COMMAND_BUS: Any = None
_RUNTIME_LOCK = threading.Lock()
_EVO_CACHE: dict[str, EvolutionEngine] = {}
_DICTATE_CACHE: dict[str, DictateEngine] = {}
_DICTATE_MODE: str = "smart"


def _effective_brain_mode(configured: str) -> str:
    mode = str(configured or "auto").strip().lower()
    if mode == "auto":
        return "gemini"
    return mode if mode in ("openai_compat", "gemini") else "gemini"


def get_brain_client(
    settings: Optional[dict[str, Any]] = None,
    override: Optional[dict[str, Any]] = None,
) -> BrainClient:
    cfg_src = dict(settings or load_settings())
    ov = override or {}
    raw_mode = ov.get("mode") if "mode" in ov else ov.get("brain_mode", cfg_src.get("brain_mode", "auto"))
    eff_mode = _effective_brain_mode(str(raw_mode or "auto"))
    base_url = str(ov.get("base_url") if "base_url" in ov else cfg_src.get("brain_base_url", "")).strip()
    model = str(ov.get("model") if "model" in ov else cfg_src.get("brain_model", "")).strip()
    api_key = str(ov.get("api_key") if "api_key" in ov else cfg_src.get("brain_api_key", "")).strip()
    api_key_env = str(ov.get("api_key_env") if "api_key_env" in ov else cfg_src.get("brain_api_key_env", "")).strip()
    if eff_mode == "gemini" and not api_key:
        fallback_key, _ = resolve_api_key()
        api_key = fallback_key or ""
    return BrainClient(
        BrainConfig(
            mode=eff_mode,
            base_url=base_url,
            model=model,
            api_key=api_key,
            api_key_env=api_key_env,
        ),
        pool=_pool().POOL,
    )


BRAIN_CLIENT = BrainClient(BrainConfig(mode="gemini"))


def get_evolution_engine() -> EvolutionEngine:
    home = Path(_home())
    base = home if _host().is_standalone() else (home / "hark")
    key = str(base)
    with _RUNTIME_LOCK:
        if str(EVOLUTION_ENGINE.base_dir) == key:
            return EVOLUTION_ENGINE
        eng = _EVO_CACHE.get(key)
        if eng is None:
            eng = EvolutionEngine(base_dir=base)
            _EVO_CACHE[key] = eng
        return eng


def get_dictate_engine() -> DictateEngine:
    home = Path(_home())
    base = home if _host().is_standalone() else (home / "hark")
    key = str(base)
    with _RUNTIME_LOCK:
        if str(DICTATE_ENGINE.base_dir) == key:
            return DICTATE_ENGINE
        eng = _DICTATE_CACHE.get(key)
        if eng is None:
            eng = DictateEngine(base_dir=base, llm_fn=_dictate_llm_fn)
            _DICTATE_CACHE[key] = eng
        return eng


def get_trinity(settings: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    s = settings or load_settings()
    TRINITY["memcore"].enabled = bool(s.get("trinity_memcore", True))
    TRINITY["skill_proof"].enabled = bool(s.get("trinity_skill_proof", True))
    TRINITY["trimtok"].enabled = bool(s.get("trinity_trimtok", True))
    return TRINITY


def trinity_info(settings: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    s = settings or load_settings()
    raw = trinity_status(
        {
            "memcore": bool(s.get("trinity_memcore", True)),
            "skill_proof": bool(s.get("trinity_skill_proof", True)),
            "trimtok": bool(s.get("trinity_trimtok", True)),
        }
    )
    any_avail = bool(raw.pop("any_available", False))
    return {"plugins": raw, "any_available": any_avail}


def list_agents() -> list[dict[str, Any]]:
    """Return the public specialist catalog exposed by HARK."""
    return _list_specialists()


def start_mission(
    goal: str, *, max_steps: Optional[int] = None, agent_id: Optional[str] = None,
    brain: Any = None, tool_executor: Any = None,
) -> str:
    """Start a background mission using one bounded specialist profile."""
    settings = load_settings()
    steps = max(5, min(int(max_steps if max_steps is not None else settings.get("mission_max_steps", 20)), 40))
    use_brain = brain or get_brain_client(settings)
    agent = route_agent(goal, requested_id=agent_id)
    trinity = get_trinity(settings)

    def _exec_tool(name: str, args: dict[str, Any], approved: bool = False) -> dict[str, Any]:
        ctx: dict[str, Any] = {"approved": bool(approved), "mission": True}
        return run_server_tool(name, args, ctx)

    def _load_skill(mission_goal: str) -> Any:
        sp = trinity["skill_proof"]
        if sp.enabled and sp.available():
            return sp.select_skill(mission_goal)
        return None

    def _mission_tool_schemas(
        allowed_tools: Optional[frozenset[str]] = None,
        allowed_tool_actions: Optional[dict[str, frozenset[str]]] = None,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for entry in _tools().REGISTRY.catalog(settings):
            decl = entry.get("declaration") or {}
            name = str(decl.get("name") or "").strip()
            if not name or name in ("mission", "look"):
                continue
            if allowed_tools is not None and name not in allowed_tools:
                continue
            fn_obj: dict[str, Any] = {
                "name": name,
                "description": str(decl.get("description") or ""),
            }
            if decl.get("parameters"):
                fn_obj["parameters"] = copy.deepcopy(decl["parameters"])
            action_scope = (allowed_tool_actions or {}).get(name)
            if action_scope is not None and isinstance(fn_obj.get("parameters"), dict):
                fn_obj["parameters"] = restrict_tool_parameters(fn_obj["parameters"], action_scope)
            out.append({"type": "function", "function": fn_obj})
        return out

    return MISSION_RUNNER.start_mission(
        goal=goal,
        brain=use_brain,
        tool_executor=tool_executor or _exec_tool,
        skill_loader=_load_skill,
        progress_bus=PROGRESS_BUS,
        approval_queue=APPROVAL_QUEUE,
        max_steps=steps,
        verifier=_mission_verifier,
        tools=_mission_tool_schemas(agent.allowed_tools, dict(agent.allowed_tool_actions)),
        agent_id=agent.id,
        system_prompt=agent.instructions,
        allowed_tools=agent.allowed_tools,
        allowed_tool_actions=dict(agent.allowed_tool_actions),
    )


def _mission_verifier(rec: Any) -> tuple[bool, str]:
    """A mission cannot call itself done on its own word: work must end in a clean step and an answer."""
    steps = getattr(rec, "steps", None) or []
    clean = [s for s in steps if s.get("tool") and not s.get("error")]
    if not clean:
        return False, ("No tool ran without an error, so nothing was actually done. "
                       "Report what failed instead of saying it is finished.")
    if steps and steps[-1].get("error"):
        return False, f"The last action failed: {steps[-1]['error']}. Say so instead of reporting success."

    def _is_mutating(step: dict[str, Any]) -> bool:
        # Runner-recorded steps always carry args; minimal records without
        # args expose no callable surface to classify (legacy unit stubs).
        if not isinstance(step.get("args"), dict):
            return False
        try:
            spec = _tools().REGISTRY.get(str(step.get("tool") or ""))
            return bool(spec and spec.resolve_mutating(dict(step.get("args") or {}), {"mission": True}))
        except Exception:
            return False

    for step in steps:
        if not isinstance(step, dict) or step.get("error"):
            continue
        out = step.get("output") if isinstance(step.get("output"), dict) else None
        check = out.get("verification") if out and isinstance(out.get("verification"), dict) else None
        if check and check.get("ok") is False:
            return False, (f"The action '{step.get('tool')}' reported success but its result could not be verified: "
                           f"{check.get('error') or 'postcondition failed'}. Say so instead of reporting success.")
        if out and out.get("outcome") in {"unknown", "command_completed_unverified"}:
            return False, (f"The action '{step.get('tool')}' completed but its effect could not be verified "
                           f"(outcome={out.get('outcome')}). Say so instead of reporting success.")
        if check and check.get("effect_confirmed") is False and check.get("command_completed") is True:
            return False, (f"The action '{step.get('tool')}' completed but its effect could not be verified. "
                           "Say so instead of reporting success.")
        if _is_mutating(step):
            passed = bool(check) and (check.get("effect_confirmed") is True
                                      or (check.get("ok") is True and check.get("effect_confirmed") is not False))
            if not passed:
                return False, (f"The mutating action '{step.get('tool')}' has no passed postcondition verification, "
                               "so its effect could not be verified. Say so instead of reporting success.")
    if not str(getattr(rec, "result", "") or "").strip():
        return False, "The mission ended without a written result, so the user cannot tell what happened."
    return True, ""


def ambient_state() -> dict[str, Any]:
    """Fast zero-screenshot ambient snapshot for HUD and SSE."""
    tools = _tools()
    try:
        win = tools.active_window({}).get("title", "")
    except Exception:
        win = ""
    try:
        clip = tools.read_clipboard({})
        clip_chars = 0 if (clip.get("refused") or clip.get("error")) else int(clip.get("chars") or len(str(clip.get("text") or "")))
    except Exception:
        clip_chars = 0
    active = [m for m in MISSION_RUNNER.list_missions() if m["state"] not in ("done", "failed", "cancelled", "interrupted")]
    guard = getattr(tools, "MOUSE_GUARD", None)
    return {
        "window": win or "(none)",
        "clipboard_chars": clip_chars,
        "active_missions": active,
        "mouse_yielded": bool(getattr(guard, "yielded", False)),
        "mouse_yield_reason": str(getattr(guard, "reason", "") or ""),
    }


def status() -> dict[str, Any]:
    key, source = resolve_api_key()
    settings = load_settings()
    eff_brain = _effective_brain_mode(str(settings.get("brain_mode") or "auto"))
    dictate_eng = get_dictate_engine()
    active_missions = [
        m for m in MISSION_RUNNER.list_missions() if m["state"] not in ("done", "failed", "cancelled", "interrupted")
    ]
    persona_table = personas(settings)
    persona_rows = [
        {
            "id": k,
            "label": _persona_label(k, settings),
            "builtin": k in PERSONAS,
            **({"self_name": v["self_name"]} if v.get("self_name") else {}),
            **({"default_voice": v["default_voice"]} if v.get("default_voice") else {}),
        }
        for k, v in persona_table.items()
    ]
    return {"ok": True, "version": VERSION, "configured": bool(key), "key_source": source,
            "model": settings["model"], "voice": settings["voice"], "persona": settings["persona"],
            "settings": settings,
            "personas": persona_rows,
            "agent_name": effective_agent_name(settings, settings["persona"]),
            "voices": list(VOICES), "memory_provider": effective_memory_provider(),
            "memory": memory_state(), "pool": _pool().POOL.status(fallback_key=key or ""),
            "host_mode": _host().mode(),
            "settings_writable": list(WRITABLE),
            "brain": {
                "mode": eff_brain,
                "configured_mode": settings.get("brain_mode", "auto"),
                "model": settings.get("brain_model") or _pool().FAST_TEXT_LADDER[0],
                "base_url": settings.get("brain_base_url", ""),
            },
            "trinity": trinity_info(settings),
            "approvals_pending": [item.to_dict() for item in APPROVAL_QUEUE.list_pending()],
            "active_missions": active_missions,
            "orb_skin": settings.get("orb_skin", "obsidian-mist"),
            "dictate": {
                "recording": dictate_eng.recorder.is_recording,
                "mode": _DICTATE_MODE,
                "modes": sorted(DICTATE_MODES),
                "hotkeys": {
                    "dictate": str(settings.get("hotkey_dictate") or "alt+shift+d"),
                    "translate": str(settings.get("hotkey_translate") or "alt+shift+t"),
                },
            }}
