# Hark Wave 1 Core Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Hark Wave 1 — zero-drift self-awareness, lean 18-tool self-healing core with Tier 0 web read and `bsk` same-tab media control, real multi-step `MissionRunner` function-calling, call-scoped seamless approvals with event-to-voice feedback, Voice↔Dictate auto duck/resume, clean TH/EN Control Center UI, and an audio-faithful 30-prompt Thai routing benchmark.

**Architecture:** All tool routing rules and capability lists generate directly from `ToolSpec` metadata in `hark/tools/registry.py`, while `hark_core.py` injects a compact Live Self-Manifest (<= 220 tokens) and removes legacy Hermes prompt/RPC debt. Backend approvals auto-resume parked standalone tools and emit SSE events bridged directly into the browser Gemini Live engine (`src/engine/`), paired with a unified Floating Approval Mini-Pill and lightweight client `i18n.js` (`th`/`en`) in `src/standalone/`.

**Tech Stack:** Python 3.x (FastAPI/stdlib, `sqlite3`, `websockets`, `edge-tts`, Playwright fallback), `bsk.EXE` live browser CLI, Zero-Bundler ES Modules (`src/standalone/`, `src/engine/`), Pytest + Node `node --test` (`python scripts/test.py`).

**Spec:** `docs/superpowers/specs/2026-12-07-hark-wave1-core-design.md`

## Global Constraints

- Platform: Windows 11 standalone (`hark_serve.py`), zero-bundler JS in `src/standalone/` and `src/engine/`.
- Security: Hard Secret Blocklist (`hark/core/policy.py`) and Tier 4 click-only enforcement (`requires_click_only(4)`) are non-negotiable; `approve_scope` and perimeter `self_inspect` settings (`project_root`, `voice_approval`, `browser_tools`) require `source="ui_click"`.
- Model Hygiene: `gemma-4-31b-it` MUST be absent from `hark/llm/models.py` (`BUILTIN_MODELS`, `SUBSYSTEM_BINDINGS`) and all fallback ladders.
- Live Tool Surface: Exactly **14 canonical core tools + 4 call controls = 18 total** visible in `tool_catalog()`, achieving >= 35% schema token reduction vs. the 25-tool baseline (~15,974 chars).
- Standalone Purity: Hermes Desktop host embedding (`env.rpc('session.*')`, `read_thread`, `ask_hermes`, `list_mcp_tools`, `use_mcp_tool`) is retired; legacy server tool aliases remain callable internally (`catalog_visible=False`).
- Verification: Every task uses TDD and passes `python scripts/test.py` with observed output before completion; Wave 1 ends with `bench/wave1-report.json` (`>= 90%` accuracy on headless `gemini-4-live` WebSocket + `edge-tts` 16 kHz PCM fixtures).

## Review Focus

- `self_inspect(action="configure")` passed a secret key (`api_key`, `brain_api_key`) or `fs_access_mode` escalation -> must reject unconditionally with an error without mutating settings (pinned in Task 2).
- `browser(action="open")` passed a dangerous non-http scheme (`javascript:alert(1)`, `file:///C:/Windows/win.ini`) -> URL auto-heal must NOT prepend `https://`; must reject cleanly (pinned in Task 3).
- `POST /api/plugins/hark/approvals/answer` called with `scope_grant=True` and `source="voice"` on a Tier 2 item -> must return HTTP 403 (`PermissionError`) because scope grants are strictly click-only (pinned in Task 4).
- `BrainClient._chat_gemini()` receives malformed `functionCall` arguments or empty `candidates` -> must return safe `tool_calls: []` or raise `BrainError` without crashing the `MissionRunner` daemon thread (pinned in Task 5).
- Dictate terminates via `error` SSE event while `state.liveAutoDuckedByDictate === true` -> must still unmute the live voice call so the user is never stranded muted (pinned in Task 7).

---

## File Structure Map

| File | Action | Responsibility |
|---|---|---|
| `hark/llm/models.py` | Modify | Purge `gemma-4-31b-it` from `BUILTIN_MODELS` and `SUBSYSTEM_BINDINGS`. |
| `hark/tools/registry.py` | Modify | Add `routing_hint`, `group`, `catalog_visible` to `ToolSpec`; check `ApprovalScopeStore` and store parked tool payloads in `ToolPipeline.execute()`; add URL/arg auto-heal hook. |
| `hark/tools/self_inspect.py` | Create | Live Self-Manifest builder (`<= 220` tokens) and `self_inspect` tool (`status` Tier 0, `configure` Tier 2 / Tier 4 perimeter). |
| `hark/tools/bsk_driver.py` | Create | Fail-open `bsk.EXE` live-browser & same-tab YouTube/Spotify media driver (`tabs`, `switch_tab`, `open`, `read`, `scroll`, `snapshot`, `click`, `fill`, `media_tab`). |
| `hark/tools/browser.py` | Modify | Add Playwright `read()` and `scroll()` for non-tab fallback when `bsk` is offline. |
| `hark/core/approvals.py` | Modify | Add call-scoped `ApprovalScopeStore` (click-only grant, call-end clear) and `scope_key` metadata on `ApprovalItem`. |
| `hark/core/telemetry.py` | Create | Append-only local JSONL latency logger (`first_audio_ms`, `tool_wait_ms`, `dictate_ms`) + p50/p95 summary helper. |
| `hark/llm/brain.py` | Modify | Implement Gemini `functionDeclarations` + `functionCall` / `functionResponse` support in `BrainClient._chat_gemini()`. |
| `hark/agent/runner.py` | Modify | Pass active canonical tool schemas into `BrainClient.chat()` from `MissionRunner._call_brain()`. |
| `hark_core.py` | Modify | Auto-generate `_POLICY` from `ToolRegistry`, inject Live Self-Manifest, scrub Hermes dead prompt text, set `browser_tools: True`, pass tool declarations into `start_mission()`. |
| `hark_tools.py` | Modify | Mark 9 legacy aliases `catalog_visible=False`, register `self_inspect`, wire `bsk_driver` + Tier 0/2/4 `_browser_tier()`, fuzzy workspace path resolution, `act(kind="music")` delegation, and `local_mcp` schema-on-error hints. |
| `hark_mcp.py` | Modify | Cache tool `inputSchema` per server/tool and auto-reconnect dead stdio servers once on connection loss. |
| `hark_api.py` | Modify | Auto-resume direct parked tools in `_answer_approval_sync()`, support `scope_grant` (click-only), add `POST /approvals/scopes/clear`, `POST /telemetry`, and stream Dictate mic RMS level frames. |
| `hark/agent/dictate_live.py` | Modify | Emit real 16 kHz PCM RMS level (`0.0..1.0`) callbacks during live dictation for SSE waveform. |
| `src/engine/03_tools.js`, `04_link.js`, `05_audio_store.js` | Modify | Strip retired Hermes `env.rpc` blocks, expose `injectNotice()`, clear approval scopes on call teardown, add WebSocket transient auto-reconnect + latency timestamps. |
| `src/standalone/js/i18n.js` | Create | Zero-bundler `th` / `en` dictionary, `t(key, params)`, and DOM `applyI18n()`. |
| `src/standalone/js/approval_pill.js` | Create | Unified compact Floating Approval Mini-Pill rendered across all 5 views (`Confirm` / `Allow task` / `Deny`, expandable diff). |
| `src/standalone/index.html`, `app.css`, `js/main.js`, `js/api.js`, `js/views/studio.js`, `js/views/dictate.js`, `js/views/settings.js` | Modify | Wire SSE->Voice Notice bridge, Auto Duck/Resume, real RMS waveform, Floating Approval Mini-Pill, Studio popover chips, Quick vs Advanced Settings, fixed enums, TH/EN toggle. |
| `bench/cases_wave1.json`, `bench/routing.py` | Create | 30 Thai/mixed-English audio-faithful benchmark cases (`edge-tts` -> 16 kHz PCM -> headless `gemini-4-live` WebSocket) producing `bench/wave1-report.json`. |

---

### Task 1: Purge `gemma-4-31b-it`, Metadata-Driven `ToolSpec` & Zero-Drift Policy

**Files:**
- Modify: `hark/llm/models.py:65-140`
- Modify: `hark/tools/registry.py:51-106`
- Create: `hark/tools/self_inspect.py` (manifest builder portion)
- Modify: `hark_core.py:530-684`
- Test: `tests/test_wave1_self_awareness.py`

**Interfaces:**
- Produces:
  - `ToolSpec(..., routing_hint: str = "", group: str = "general", catalog_visible: bool = True)` in `hark/tools/registry.py`
  - `ToolRegistry.catalog(settings, *, include_hidden: bool = False) -> list[dict[str, Any]]`
  - `ToolRegistry.disabled_tools(settings) -> list[tuple[str, str]]` (returns `(tool_name, setting_key)` for visible tools disabled by settings)
  - `build_live_self_manifest(settings: dict[str, Any], *, workspace_root: Optional[Path] = None, pool_summary: Optional[dict[str, Any]] = None, trinity: Optional[dict[str, Any]] = None, incidents: Optional[list[dict[str, Any]]] = None, browser_backend: str = "playwright") -> str` in `hark/tools/self_inspect.py` (capped at `<= 880` chars / `~220` tokens)

- [ ] **Step 1: Write the failing test**

Create `tests/test_wave1_self_awareness.py`:
```python
from pathlib import Path
import hark_core
from hark.llm.models import BUILTIN_MODELS, SUBSYSTEM_BINDINGS
from hark.tools.self_inspect import build_live_self_manifest


def test_gemma_4_31b_purged_from_models_and_ladders():
    ids = {m.id for m in BUILTIN_MODELS}
    assert "gemma-4-31b-it" not in ids
    for ladder in SUBSYSTEM_BINDINGS.values():
        assert "gemma-4-31b-it" not in ladder


def test_system_instruction_zero_drift_no_dead_hermes_tools():
    settings = hark_core.load_settings()
    prompt = hark_core.build_system_instruction(settings, persona="mika", context={})
    for forbidden in ("read_thread", "ask_hermes", "list_mcp_tools", "use_mcp_tool"):
        assert forbidden not in prompt
    active_names = {t["declaration"]["name"] for t in hark_core.tool_catalog(settings)}
    for name in ("files", "shell", "screen", "act", "mission"):
        if name in active_names:
            assert name in prompt


def test_live_self_manifest_compact_and_lists_workspace(tmp_path: Path):
    (tmp_path / "memcore").mkdir()
    (tmp_path / "hark").mkdir()
    (tmp_path / ".hidden").mkdir()
    text = build_live_self_manifest(
        {"persona": "mika", "primary_language": "th", "brain_mode": "openai_compat", "brain_model": "Codebuddy"},
        workspace_root=tmp_path,
        pool_summary={"available": 9, "keys": 10},
        incidents=[{"tool": "browser", "error": "open needs an http(s) url.", "count": 8}],
        browser_backend="bsk_live",
    )
    assert len(text) <= 880
    assert "memcore" in text and "hark" in text and ".hidden" not in text
    assert "9/10" in text and "bsk_live" in text and "browser" in text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_wave1_self_awareness.py -v`
Expected: FAIL (`ModuleNotFoundError` for `hark.tools.self_inspect` and `gemma-4-31b-it` still present).

- [ ] **Step 3: Purge `gemma-4-31b-it` in `hark/llm/models.py`**

Remove the `ModelSpec("gemma-4-31b-it", ...)` entry from `BUILTIN_MODELS` and remove `"gemma-4-31b-it"` from `SUBSYSTEM_BINDINGS["fast_text"]`.

- [ ] **Step 4: Extend `ToolSpec` and `ToolRegistry` in `hark/tools/registry.py`**

Add `routing_hint: str = ""`, `group: str = "general"`, `catalog_visible: bool = True` to `ToolSpec`. Update `ToolRegistry.catalog(settings, *, include_hidden: bool = False)` to skip specs with `not spec.catalog_visible` unless `include_hidden=True`. Add `ToolRegistry.disabled_tools(settings)` returning `[(s.name, s.setting)]` for visible specs where `not s.is_enabled(settings)`.

- [ ] **Step 5: Implement `build_live_self_manifest()` in `hark/tools/self_inspect.py`**

Build a crisp multi-line text summary (strictly truncated to `<= 880` chars) listing: persona/lang, `project_root` + up to 20 non-hidden subdirectory names, active Brain (`mode`/`model`), pool (`available/keys`), enabled Trinity bridges, browser backend, and top 3 recurring incidents (`count >= 2`, redacted).

- [ ] **Step 6: Auto-generate tool rules & inject manifest in `hark_core.py`**

Refactor `_policy(settings)` and `build_system_instruction()` in `hark_core.py:565-684` to:
- Generate the active tool routing lines directly from `tool_catalog(settings)` (`routing_hint` or first sentence of `description`) plus a one-line `"Disabled tools"` list from `REGISTRY.disabled_tools(settings)`.
- Remove lines 657-659 (`read_thread`) and fix lines 676-678 to reference `local_mcp` (not `list_mcp_tools`/`use_mcp_tool`).
- Append `build_live_self_manifest(...)` cleanly into `build_system_instruction()`.

- [ ] **Step 7: Run tests and verify pass**

Run: `pytest tests/test_wave1_self_awareness.py tests/test_core.py -v`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add hark/llm/models.py hark/tools/registry.py hark/tools/self_inspect.py hark_core.py tests/test_wave1_self_awareness.py
git commit -m "feat(core): purge gemma-4-31b-it, add metadata-driven zero-drift policy and live self-manifest"
```

---

### Task 2: Canonical 18-Tool Catalog Consolidation, `self_inspect` Tool & Input Auto-Heal

**Files:**
- Modify: `hark/tools/self_inspect.py`
- Modify: `hark_tools.py` (tool registrations, `v3_files` fuzzy resolver, `local_mcp` error enrichment)
- Modify: `hark_mcp.py` (cache `inputSchema` per server/tool for schema-on-error hints)
- Modify: `hark_core.py` (wire `self_inspect` into catalog + verify 18-tool count)
- Test: `tests/test_wave1_tools_heal.py`

**Interfaces:**
- Consumes: `ToolSpec(..., routing_hint, catalog_visible)` from Task 1; `APPROVAL_QUEUE` & `AutonomyTier` from `hark/core/policy.py`.
- Produces:
  - `self_inspect_tier(args: dict[str, Any], ctx: dict[str, Any]) -> int` in `hark/tools/self_inspect.py` (returns `0` for `status`, `2` for non-perimeter settings `{"primary_language", "turn_detection", "model", "voice", "persona", "screen_look"}`, `4` for perimeter settings `{"project_root", "voice_approval", "browser_tools"}`)
  - `run_self_inspect(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]`
  - `resolve_fuzzy_workspace_path(raw_path: str, workspace_root: Path, dictionary: Optional[dict[str, Any]] = None) -> tuple[Optional[Path], list[str]]` in `hark/tools/self_inspect.py` (or `hark/tools/files.py`)

- [ ] **Step 1: Write the failing tests**

Create `tests/test_wave1_tools_heal.py`:
```python
from pathlib import Path
import json
import hark_core
from hark.tools.self_inspect import self_inspect_tier, run_self_inspect, resolve_fuzzy_workspace_path


def test_live_catalog_consolidated_to_18_tools_and_35pct_smaller():
    settings = {**hark_core.load_settings(), "browser_tools": True, "screen_look": True}
    cat = hark_core.tool_catalog(settings)
    names = [t["declaration"]["name"] for t in cat]
    assert len(names) == 18
    for hidden in ("read_file", "grep_project", "edit_line", "undo_edit", "desktop_open", "media_control", "desktop_context", "system_check", "evolve"):
        assert hidden not in names
    assert "self_inspect" in names and "browser" in names
    total_chars = sum(len(json.dumps(t["declaration"], ensure_ascii=False)) for t in cat)
    assert total_chars <= int(15974 * 0.65)


def test_self_inspect_configure_tiers_and_secret_rejection():
    assert self_inspect_tier({"action": "status"}, {}) == 0
    assert self_inspect_tier({"action": "configure", "key": "turn_detection", "value": "snappy"}, {}) == 2
    assert self_inspect_tier({"action": "configure", "key": "project_root", "value": "C:\\Work"}, {}) == 4
    assert self_inspect_tier({"action": "configure", "key": "voice_approval", "value": True}, {}) == 4
    assert self_inspect_tier({"action": "configure", "key": "browser_tools", "value": True}, {}) == 4
    # Review Focus #1: secret keys & fs_access_mode escalation unconditionally rejected
    for bad_key in ("api_key", "brain_api_key", "fs_access_mode"):
        res = run_self_inspect({"action": "configure", "key": bad_key, "value": "x"})
        assert "error" in res


def test_fuzzy_workspace_path_heals_phonetic_and_typos(tmp_path: Path):
    (tmp_path / "memcore").mkdir()
    (tmp_path / "hark").mkdir()
    matched, suggestions = resolve_fuzzy_workspace_path(
        "memcall", tmp_path, dictionary={"phonetic_map": {"เมมคอร์": "memcore"}}
    )
    assert matched == tmp_path / "memcore"
    matched2, _ = resolve_fuzzy_workspace_path("เมมคอร์", tmp_path, dictionary={"phonetic_map": {"เมมคอร์": "memcore"}})
    assert matched2 == tmp_path / "memcore"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_wave1_tools_heal.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `self_inspect_tier()`, `run_self_inspect()`, and `resolve_fuzzy_workspace_path()` in `hark/tools/self_inspect.py`**

- `self_inspect_tier()` enforces exact allowlists: Tier 2 for `{"primary_language", "turn_detection", "model", "voice", "persona", "screen_look"}`, Tier 4 for `{"project_root", "voice_approval", "browser_tools"}`.
- `run_self_inspect()` rejects any key outside the union allowlist (including `api_key`, `brain_api_key`, `fs_access_mode`) before touching `save_settings()`.
- `resolve_fuzzy_workspace_path()` checks `dictionary["phonetic_map"]` / `aliases`, then `difflib.SequenceMatcher` against non-hidden subdirectories of `workspace_root` (auto-resolves single match `>= 0.72` ratio, else returns top 3 `suggestions`).

- [ ] **Step 4: Consolidate Live `tool_catalog()` to 18 tools & add `routing_hint` + auto-heal in `hark_tools.py` and `hark_mcp.py`**

- Mark `read_file`, `grep_project`, `edit_line`, `undo_edit`, `desktop_open`, `media_control`, `desktop_context`, `system_check`, `evolve` as `catalog_visible=False` (keeping them callable via `run_server_tool()` for backwards compatibility).
- Tighten verbose descriptions on the 14 visible core tools so total schema size drops `>= 35%` (`<= 10,383` chars).
- Register `self_inspect` with `tier=self_inspect_tier`.
- Wire `resolve_fuzzy_workspace_path()` into `v3_files()` on missing relative paths (returning `resolved_from` note or `suggestions`).
- In `hark_mcp.py`, cache `inputSchema` per `(server, tool)` during `list_tools()`, and when `call_tool()` returns a validation/invalid-input error, attach `"expected_schema": cached_schema` into the error payload.

- [ ] **Step 5: Run tests and verify pass**

Run: `pytest tests/test_wave1_tools_heal.py tests/test_wave1_self_awareness.py tests/test_v3_tools_body.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add hark/tools/self_inspect.py hark_tools.py hark_mcp.py hark_core.py tests/test_wave1_tools_heal.py
git commit -m "feat(tools): consolidate live catalog to 18 tools, add self_inspect and input auto-heal"
```

---

### Task 3: Tier 0 Read-Only Web + `bsk` Live Browser & Same-Tab Media Driver

**Files:**
- Create: `hark/tools/bsk_driver.py`
- Modify: `hark/tools/browser.py` (add `read()` and `scroll()` on `BrowserSession`)
- Modify: `hark_tools.py:2001-2085` (upgrade `_browser_tier()`, `v3_browser()`, and `v3_act(kind="music")` delegation)
- Modify: `hark_core.py:159` (set `DEFAULT_SETTINGS["browser_tools"] = True`)
- Test: `tests/test_wave1_browser_live.py`

**Interfaces:**
- Consumes: `bsk.EXE` CLI (`bsk tab list --json`, `bsk tab select`, `bsk open`, `bsk read`, `bsk wheel`, `bsk snapshot`, `bsk click`, `bsk fill`, `bsk evaluate`); `hark/core/policy.py:classify_desktop_action`.
- Produces:
  - `normalize_http_url(raw: str) -> tuple[Optional[str], Optional[str]]` in `hark/tools/bsk_driver.py` (auto-prepends `https://` to bare domains, rejects `javascript:`, `file:`, `data:`, `vbscript:`)
  - `BskLiveDriver(binary=None, runner=None)` with methods: `available()`, `tabs()`, `switch_tab(target)`, `open(url)`, `read(limit=4000)`, `scroll(direction, amount)`, `snapshot(limit=60)`, `click(ref)`, `fill(ref, text)`, `media_tab(media_action, *, query="", seek="", index=None, site="youtube")`
  - `_browser_tier(args, ctx) -> int` returning `0` for `open|read|scroll|tabs|switch_tab|snapshot|close`, `1` for `media_tab`, `0` for recognized benign read/nav clicks, `2` fail-closed for unlabeled/empty clicks or `fill`, `4` for destructive/pay/login/send clicks.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_wave1_browser_live.py`:
```python
import json
import subprocess
import hark_core
import hark_tools
from hark.tools.bsk_driver import BskLiveDriver, normalize_http_url


def test_url_auto_heal_and_dangerous_scheme_rejection():
    url, err = normalize_http_url("github.com/Stxyu-p/hark")
    assert err is None and url == "https://github.com/Stxyu-p/hark"
    # Review Focus #2: reject dangerous schemes without prepending https://
    for bad in ("javascript:alert(1)", "file:///C:/Windows/win.ini", "data:text/html,hi"):
        u, e = normalize_http_url(bad)
        assert u is None and e is not None


def test_browser_tiers_read_tier0_unlabeled_tier2_destructive_tier4(monkeypatch):
    assert hark_core.DEFAULT_SETTINGS["browser_tools"] is True
    for act in ("open", "read", "scroll", "tabs", "switch_tab", "snapshot"):
        assert hark_tools._browser_tier({"action": act}, {}) == 0
    assert hark_tools._browser_tier({"action": "media_tab", "media_action": "seek", "seek": "+30"}, {}) == 1

    monkeypatch.setattr("hark.tools.browser.SESSION.label_for_ref", lambda ref: {
        1: "Next chapter",
        2: "",
        3: "Delete account",
    }.get(int(ref), ""))
    assert hark_tools._browser_tier({"action": "click", "ref": 1}, {}) == 0
    assert hark_tools._browser_tier({"action": "click", "ref": 2}, {}) == 2
    assert hark_tools._browser_tier({"action": "click", "ref": 3}, {}) == 4


def test_bsk_driver_media_tab_and_playwright_fallback_error():
    calls = []
    def fake_run(argv, **_kw):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps([{"id": "t1", "title": "Lo-fi - YouTube", "url": "https://www.youtube.com/watch?v=abc"}]), "")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "currentTime": 90, "duration": 240, "paused": False}), "")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    res = drv.media_tab("seek", seek="+30")
    assert res.get("ok") is True and any("evaluate" in c for c in calls)

    offline = BskLiveDriver(binary="", runner=fake_run)
    assert "bsk" in (offline.media_tab("status").get("error") or "").lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_wave1_browser_live.py -v`
Expected: FAIL (`ModuleNotFoundError` for `hark.tools.bsk_driver`).

- [ ] **Step 3: Implement `hark/tools/bsk_driver.py` and extend `hark/tools/browser.py`**

- Implement `normalize_http_url()` allowing `http://`, `https://`, or domain-like bare strings (`^[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(/.*)?$`) while explicitly blocking `javascript:`, `file:`, `data:`, `vbscript:`, `about:`, `chrome:`.
- Implement `BskLiveDriver` wrapping `bsk --json` subprocess calls with short `status` liveness cache (5s TTL, fail-open). For `media_tab`, locate an existing matching YouTube/Spotify/audible tab via `bsk tab list --json`, select it (`bsk tab select`), and run safe bounded JS via `bsk evaluate` for `play|pause|toggle|seek|next|previous|status|list_tracks|pick_track|search_in_tab`.
- Add `read(limit=4000)` (`document.body.innerText` trimmed) and `scroll(direction, amount)` to `BrowserSession` in `hark/tools/browser.py`.

- [ ] **Step 4: Wire dual driver & smart `_browser_tier()` in `hark_tools.py` + default `browser_tools=True` in `hark_core.py`**

- Update `v3_browser()` to normalize URLs, route through `BskLiveDriver` when live, fall back to Playwright for `open|read|scroll|snapshot|click|fill|close`, and return clear `"Requires live browser bridge (bsk)"` for `tabs|switch_tab|media_tab` when `bsk` is offline.
- Update `v3_act()` so `action="open", kind="music"` delegates to `BskLiveDriver.media_tab("search_in_tab", ...)` when `bsk` is live (avoiding duplicate tabs).
- Update `_browser_tier()` so read/nav/media actions are Tier 0/1, unlabeled clicks fail-closed to Tier 2, and destructive/pay/send/auth clicks return Tier 4.

- [ ] **Step 5: Run tests and verify pass**

Run: `pytest tests/test_wave1_browser_live.py tests/test_browser.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add hark/tools/bsk_driver.py hark/tools/browser.py hark_tools.py hark_core.py tests/test_wave1_browser_live.py
git commit -m "feat(browser): add Tier 0 web read, URL auto-heal, and bsk live same-tab media control"
```

---

### Task 4: Call-Scoped `ApprovalScopeStore`, Auto-Resume Direct Parked Tools & Scope Clear Route

**Files:**
- Modify: `hark/core/approvals.py`
- Modify: `hark/tools/registry.py` (`ToolPipeline.execute()`)
- Modify: `hark_api.py:515-570`
- Test: `tests/test_wave1_approvals.py`

**Interfaces:**
- Consumes: `ApprovalQueue`, `ApprovalItem` (`hark/core/approvals.py`), `ToolPipeline` (`hark/tools/registry.py`).
- Produces:
  - `ApprovalScopeStore` (`grant(scope_key, *, tier, source)`, `is_allowed(scope_key, tier) -> bool`, `list_scopes() -> list[str]`, `clear() -> int`) + singleton `APPROVAL_SCOPES` in `hark/core/approvals.py`
  - `derive_scope_key(tool_name: str, args: dict[str, Any]) -> str` in `hark/tools/registry.py` (e.g., `files:write:<project>`, `browser:interact:<domain>`, `shell:workspace`, `<tool>:tier2`)
  - `POST /api/plugins/hark/approvals/answer` accepting optional `scope_grant: bool = False` (strictly `source="ui_click"` and `tier < 4`, else HTTP 403), auto-resuming direct parked tools via `core.run_server_tool()` and emitting SSE `"approval"` (`"resolved"`) + `"tool_resumed"` events.
  - `POST /api/plugins/hark/approvals/scopes/clear` returning `{"ok": True, "cleared": int}`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_wave1_approvals.py`:
```python
import pytest
from hark.core.approvals import ApprovalQueue, ApprovalScopeStore
from hark.tools.registry import ToolPipeline, ToolRegistry, ToolSpec
import hark_api
import hark_core


def test_scope_store_click_only_and_never_tier4():
    store = ApprovalScopeStore()
    # Review Focus #3: voice cannot grant scope
    with pytest.raises(PermissionError):
        store.grant("files:write:hark", tier=2, source="voice")
    with pytest.raises(PermissionError):
        store.grant("shell:destructive", tier=4, source="ui_click")
    store.grant("files:write:hark", tier=2, source="ui_click")
    assert store.is_allowed("files:write:hark", tier=2) is True
    assert store.is_allowed("files:write:hark", tier=4) is False
    assert store.clear() == 1
    assert store.is_allowed("files:write:hark", tier=2) is False


def test_direct_parked_tool_auto_resumes_and_emits_sse(monkeypatch):
    executed = []
    q = ApprovalQueue()
    scopes = ApprovalScopeStore()
    reg = ToolRegistry()
    reg.register(ToolSpec(name="demo_write", description="d", label="Wrote", tier=2,
                          handler=lambda args, ctx: (executed.append(args), {"status": "applied", "path": args["path"]})[1]))
    pipe = ToolPipeline(reg, approval_queue=q, scope_store=scopes)
    parked = pipe.execute("demo_write", {"path": "a.py"}, {}, {})
    assert parked["status"] == "pending_approval"
    aid = parked["approval_id"]

    emitted = []
    monkeypatch.setattr(hark_core, "APPROVAL_QUEUE", q)
    monkeypatch.setattr(hark_core, "APPROVAL_SCOPES", scopes)
    monkeypatch.setattr(hark_core, "run_server_tool", lambda n, a, c=None: pipe.execute(n, a, {}, c or {}))
    monkeypatch.setattr(hark_core.PROGRESS_BUS, "emit", lambda *a, **kw: emitted.append((a, kw)))

    res = hark_api._answer_approval_sync(hark_core, aid, True, "ui_click", scope_grant=True)
    assert res["ok"] is True
    assert res["resumed_result"]["status"] == "applied"
    assert len(executed) == 1
    assert any(a[0] == "approval" and a[1] == "resolved" for a, _ in emitted)
    # Second call in same scope runs automatically without parking
    second = pipe.execute("demo_write", {"path": "b.py"}, {}, {})
    assert second["status"] == "applied"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_wave1_approvals.py -v`
Expected: FAIL (`ImportError: cannot import name 'ApprovalScopeStore'`).

- [ ] **Step 3: Implement `ApprovalScopeStore` in `hark/core/approvals.py` and integrate into `ToolPipeline`**

- Add `ApprovalScopeStore` + `APPROVAL_SCOPES` singleton (enforcing `source == "ui_click"` and `tier < 4` on `grant()`).
- In `ToolPipeline.execute()`, check `scope_store.is_allowed(scope_key, tier)` before parking Tier 2–3 calls; when parking, store `{"tool": spec.name, "args": dict(args), "scope_key": scope_key}` in `ApprovalItem.payload` and human-readable `summary`.

- [ ] **Step 4: Auto-resume direct parked tools & add scope clear route in `hark_api.py`**

- Update `_answer_approval_sync(core, approval_id, approve, source, *, scope_grant=False)` to validate `scope_grant` (`PermissionError` if `source != "ui_click"` or `tier >= 4`), grant scope on `core.APPROVAL_SCOPES` if requested, auto-execute parked `payload["tool"]` via `core.run_server_tool(..., {"approved": True, "source": source})` when `approve=True` and not a mission/evolution patch, and emit `"approval"/"resolved"` with `{id, approved, tool, summary, scope_granted, result_preview}` on `PROGRESS_BUS`.
- Wire `scope_grant` into `POST /approvals/answer` and add `POST /approvals/scopes/clear`.

- [ ] **Step 5: Run tests and verify pass**

Run: `pytest tests/test_wave1_approvals.py tests/test_v3_api.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add hark/core/approvals.py hark/tools/registry.py hark_core.py hark_api.py tests/test_wave1_approvals.py
git commit -m "feat(approvals): add call-scoped click-only scopes and auto-resume parked tools with SSE notice"
```

---

### Task 5: Real Multi-Step Function-Calling in `BrainClient._chat_gemini()` & `MissionRunner`

**Files:**
- Modify: `hark/llm/brain.py:170-277`
- Modify: `hark/agent/runner.py:345-356, 760-870`
- Modify: `hark_core.py:1239-1275` (`start_mission()`)
- Test: `tests/test_wave1_missions_fc.py`

**Interfaces:**
- Consumes: `ToolRegistry.catalog()` (Task 1–2); `hark.llm.pool.KeyPool`.
- Produces:
  - `BrainClient._chat_gemini(messages, *, tools=None, system="", max_tokens=..., est_tokens=...) -> dict[str, Any]` returning parsed `tool_calls: [{"id": str, "name": str, "arguments": dict}]` from Gemini `functionCall` parts
  - `MissionRunner.start_mission(..., tools: Optional[list[dict[str, Any]]] = None)` passing canonical OpenAI/Gemini-normalized tool declarations into `_call_brain(brain, messages, system, tools=tools)`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_wave1_missions_fc.py`:
```python
from pathlib import Path
from hark.llm.brain import BrainClient, BrainConfig
from hark.agent.runner import MissionRunner


def test_brain_gemini_parses_function_calls_and_handles_malformed():
    seen_payloads = []
    def fake_post(url, headers, payload, timeout):
        seen_payloads.append(payload)
        return {
            "candidates": [{"content": {"parts": [
                {"functionCall": {"name": "files", "args": {"action": "read", "path": "README.md"}}}
            ]}}],
            "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 20, "totalTokenCount": 70},
        }

    client = BrainClient(BrainConfig(mode="gemini", api_key="AIzaFakeKey1234567890"), requester=fake_post)
    res = client.chat(
        [{"role": "user", "content": "read README"}],
        tools=[{"type": "function", "function": {"name": "files", "description": "Read", "parameters": {"type": "object", "properties": {"action": {"type": "string"}}}}}],
    )
    assert len(res["tool_calls"]) == 1
    assert res["tool_calls"][0]["name"] == "files"
    assert res["tool_calls"][0]["arguments"] == {"action": "read", "path": "README.md"}
    assert "tools" in seen_payloads[0]

    # Review Focus #4: malformed / empty candidates never crash
    bad_client = BrainClient(BrainConfig(mode="gemini", api_key="AIzaFakeKey1234567890"), requester=lambda *a: {"candidates": []})
    bad_res = bad_client.chat([{"role": "user", "content": "hi"}], tools=[])
    assert bad_res["tool_calls"] == [] and bad_res["text"] == ""


def test_mission_runner_passes_tools_and_completes_multistep(tmp_path: Path):
    seen_tools = []
    turn = {"n": 0}
    class StubBrain:
        def chat(self, messages, *, tools=None, system="", max_tokens=1024):
            seen_tools.append(tools)
            turn["n"] += 1
            if turn["n"] == 1:
                return {"text": "", "tool_calls": [{"id": "c1", "name": "files", "arguments": {"action": "list"}}]}
            return {"text": "Found 2 files.", "tool_calls": []}

    runner = MissionRunner(restore_on_init=False, db_path=tmp_path / "m.db", snapshot_root=tmp_path / "snaps")
    mid = runner.start_mission(
        "list files",
        brain=StubBrain(),
        tools=[{"type": "function", "function": {"name": "files", "description": "Files", "parameters": {"type": "object"}}}],
        tool_executor=lambda name, args, approved=False: {"ok": True, "files": ["a.py", "b.py"]},
    )
    rec = runner.wait_mission(mid, timeout=5.0)
    assert rec.state.value == "done"
    assert seen_tools[0] and seen_tools[0][0]["function"]["name"] == "files"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_wave1_missions_fc.py -v`
Expected: FAIL (`tool_calls == []` and `start_mission()` rejects `tools`).

- [ ] **Step 3: Implement Gemini `functionDeclarations` + `functionCall` support in `hark/llm/brain.py`**

Convert OpenAI-style `tools` declarations into Gemini `tools: [{"functionDeclarations": [...]}]` (uppercasing JSON Schema types cleanly), pass `contents` with proper `user`/`model`/`functionResponse` parts through `generateContent` via `KeyPool` key rotation (or injected `requester` for tests), and parse `functionCall` parts into normalized `tool_calls` safely (handling missing/malformed `candidates` or non-dict `args`).

- [ ] **Step 4: Wire `tools` through `MissionRunner` (`hark/agent/runner.py`) and `hark_core.start_mission()`**

Update `_call_brain(brain, messages, system, tools=None)` to pass `tools=tools` when non-empty (falling back cleanly for legacy test stubs that don't accept `tools`), add optional `tools` parameter on `MissionRunner.start_mission()`, and pass canonical OpenAI-formatted `ToolRegistry` declarations from `hark_core.start_mission()` (excluding `mission` itself to prevent recursion).

- [ ] **Step 5: Run tests and verify pass**

Run: `pytest tests/test_wave1_missions_fc.py tests/test_v3_agent.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add hark/llm/brain.py hark/agent/runner.py hark_core.py tests/test_wave1_missions_fc.py
git commit -m "feat(missions): wire real multi-step function-calling for both Gemini and OpenAI-compat brains"
```

---

### Task 6: Retire Dead Hermes RPC in `src/engine/` + Unified `SSE -> Voice Notice` Bridge & Call-End Scope Clear

**Files:**
- Modify: `src/engine/03_tools.js` (remove dead Hermes `env.rpc` delegation/thread code, expose `injectNotice(text, opts)`)
- Modify: `src/engine/04_link.js` (remove `ask_hermes` follow-through check, clear approval scopes on `stop()`, record turn timestamps)
- Modify: `src/engine/05_audio_store.js` (remove Hermes `env.rpc` `loadJournal`)
- Modify: `src/standalone/js/api.js` (add `clearApprovalScopes()`, update `answerApproval(id, approve, { scopeGrant, source })`)
- Modify: `src/standalone/js/main.js` (wire `SSE -> Voice Notice` bridge for `approval.resolved`, `mission.done`, `mission.failed`, `timer.fired`, `orb.done`; split-by-urgency policy)
- Modify: `tests/engine.test.mjs` (migrate/prune legacy Hermes gateway tests to standalone engine tests + add `injectNotice` & scope-clear tests)

**Interfaces:**
- Consumes: `POST /api/plugins/hark/approvals/answer` & `POST /api/plugins/hark/approvals/scopes/clear` (Task 4).
- Produces:
  - `engine.injectNotice(text, { urgent?: boolean } = {})` exposed on engine public API (waits for silence / idle turn before speaking so it never interrupts the user mid-sentence)
  - `api.clearApprovalScopes()` and `api.answerApproval(id, approve, { scopeGrant, source: 'ui_click' })`

- [ ] **Step 1: Write failing standalone engine tests in `tests/engine.test.mjs`**

Add tests asserting:
- `engine.injectNotice('[System update] Approved edit_line: applied')` queues a notice into the live Gemini WebSocket without throwing when live, and ignores/drops cleanly when idle.
- `engine.stop()` invokes `POST /approvals/scopes/clear` once to expire call-scoped approvals.
- `03_tools.js` contains zero references to `session.history`, `ask_hermes`, `list_threads`, or `read_thread`.

- [ ] **Step 2: Run Node engine test to verify new tests fail**

Run: `node --test tests/engine.test.mjs`
Expected: FAIL (`injectNotice` missing, legacy symbols present).

- [ ] **Step 3: Strip dead Hermes RPC from `src/engine/03_tools.js`, `04_link.js`, `05_audio_store.js` and add `injectNotice()` + call-end scope clear**

Remove `fakeGateway`/`env.rpc('session.*')`/`list_threads`/`readThread`/`ask_hermes` blocks cleanly; keep the 700ms async `Promise.race` tool runner, client `look`, call controls (`end_call`, `pause_listening`, `switch_persona`, `change_voice`), and earcons intact. Expose `injectNotice()` using `link.queueNotice()` (only firing after current user speech ends). Call `env.rest('/approvals/scopes/clear', { method: 'POST' })` in `stop()`.

- [ ] **Step 4: Wire Unified `SSE -> Voice Notice` bridge in `src/standalone/js/main.js` & `api.js`**

Route SSE `approval` (`resolved`), `mission` (`done`/`failed`), `timer` (`fired`), and `orb` (`done`) events to `engine.injectNotice(...)` + earcon, while keeping intermediate `working` progress ticks silent UI-only. Update `answerQueueApproval(id, approve, { scopeGrant })` to send `source: 'ui_click'` and `scope_grant: Boolean(scopeGrant)`.

- [ ] **Step 5: Migrate `tests/engine.test.mjs` & run full test suite**

Replace retired Hermes-gateway tests in `tests/engine.test.mjs` with standalone tests covering server tool dispatch, 700ms async race, `look`, call controls, `injectNotice()`, and call-end scope clear.
Run: `node --test tests/engine.test.mjs` and `node --check src/standalone/js/main.js`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/engine/03_tools.js src/engine/04_link.js src/engine/05_audio_store.js src/standalone/js/api.js src/standalone/js/main.js tests/engine.test.mjs
git commit -m "refactor(engine): retire dead Hermes RPC and add unified SSE-to-voice notice bridge"
```

---

### Task 7: Voice ↔ Dictate Auto Duck/Resume, Real Mic RMS Waveform & Shared Recent Context

**Files:**
- Modify: `hark/agent/dictate_live.py` (compute & throttle real PCM RMS level callbacks ~15 Hz)
- Modify: `hark_api.py` (emit `dictate`/`level` SSE frames with `{rms: float}`, expose `last_dictated_text` in `/ambient`)
- Modify: `src/standalone/js/main.js:142-175, 340-365` (auto duck/resume live mic without forcing `switchView('dictate')`)
- Modify: `src/standalone/js/views/dictate.js:44-63` (drive 24 waveform bars from real `state.dictate.rms` with gentle idle floor)
- Test: `tests/test_wave1_dictate_continuity.py`

**Interfaces:**
- Consumes: `PROGRESS_BUS` SSE stream; `engine.toggleMute()` & `engine.snapshot()` (Task 6).
- Produces:
  - `pcm16_rms(chunk: bytes) -> float` (normalized `0.0..1.0`) in `hark/agent/dictate_live.py`
  - `state.liveAutoDuckedByDictate` and `state.dictate.rms` in `src/standalone/js/state.js` / `main.js`
  - `last_dictated_text` field in `GET /api/plugins/hark/ambient`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_wave1_dictate_continuity.py`:
```python
import struct
from hark.agent.dictate_live import pcm16_rms
import pathlib


def test_pcm16_rms_silence_and_loud_signal():
    silence = b"\x00\x00" * 160
    assert pcm16_rms(silence) == 0.0
    loud = struct.pack("<160h", *([16000] * 160))
    val = pcm16_rms(loud)
    assert 0.45 <= val <= 0.55


def test_frontend_dictate_uses_real_rms_and_unmutes_on_done_or_error():
    main_js = pathlib.Path("src/standalone/js/main.js").read_text(encoding="utf-8")
    dict_js = pathlib.Path("src/standalone/js/views/dictate.js").read_text(encoding="utf-8")
    assert "liveAutoDuckedByDictate" in main_js
    # Review Focus #5: must restore live mic on BOTH done and error
    assert "ev.step === 'done' || ev.step === 'error'" in main_js
    assert "state.dictate.rms" in dict_js
    assert "Math.sin(t + i * 0.55)" not in dict_js
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_wave1_dictate_continuity.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `pcm16_rms()` in `hark/agent/dictate_live.py` and emit throttled RMS + `last_dictated_text` in `hark_api.py`**

Compute normalized RMS on each 16 kHz PCM chunk in `dictate_live.py`, throttle emissions to `~66ms` (`15 Hz`), emit `PROGRESS_BUS.emit("dictate", "level", "", meta={"rms": rms})` when recording, and include `last_dictated_text` (truncated to 300 chars) in `/ambient`.

- [ ] **Step 4: Implement Auto Duck/Resume in `src/standalone/js/main.js` and real RMS waveform in `dictate.js`**

- When SSE `dictate` `recording` arrives (or `toggleDictate` runs) while `snap.phase === 'live' && !snap.muted`, mute live mic and set `state.liveAutoDuckedByDictate = true` without yanking `state.activeView`.
- When SSE `dictate` `done` OR `error` arrives and `state.liveAutoDuckedByDictate` is `true`, reset the flag, reset `state.dictate.rms = 0`, and call `engine.toggleMute()` if still live and muted.
- Replace the fake `Math.sin` loop in `dictate.js` with real `state.dictate.rms` bar heights shaped smoothly across the 24 bars.

- [ ] **Step 5: Run tests and syntax checks**

Run: `pytest tests/test_wave1_dictate_continuity.py -v` and `node --check src/standalone/js/main.js` and `node --check src/standalone/js/views/dictate.js`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add hark/agent/dictate_live.py hark_api.py src/standalone/js/state.js src/standalone/js/main.js src/standalone/js/views/dictate.js tests/test_wave1_dictate_continuity.py
git commit -m "feat(dictate): add Voice-Dictate auto duck/resume, real mic RMS waveform, and shared context"
```

---

### Task 8: Unified Compact Floating Approval Mini-Pill Across All Views & TH/EN i18n Switcher

**Files:**
- Create: `src/standalone/js/i18n.js`
- Create: `src/standalone/js/approval_pill.js`
- Modify: `src/standalone/index.html` (remove legacy `tier4Banner` and center `studioApproval`; add TH/EN toggle button and single `#approvalMiniPill` container)
- Modify: `src/standalone/app.css` (compact bottom-right floating mini-pill styles + diff popover)
- Modify: `src/standalone/js/main.js`, `src/standalone/js/chrome.js`, `src/standalone/js/views/studio.js`
- Modify: `hark_core.py` (add `ui_language` setting `"th"|"en"`, default `"th"`)
- Test: `tests/test_wave1_ui_i18n.py`

**Interfaces:**
- Consumes: `answerQueueApproval(id, approve, { scopeGrant })` (Task 6); `state.approvals`.
- Produces:
  - `t(key, vars)` / `setLang('th' | 'en')` / `getLang()` / `applyI18n(root)` in `src/standalone/js/i18n.js`
  - `createApprovalPill(ctx)` in `src/standalone/js/approval_pill.js` rendering one compact floating pill over all views with concise Thai/English summary & buttons (`ยืนยัน` / `อนุญาตงานนี้` / `ยกเลิก` or `Confirm` / `Allow task` / `Cancel`, hiding `Allow task` and showing `🔒 กดเท่านั้น / Click only` for Tier 4)

- [ ] **Step 1: Write the failing tests**

Create `tests/test_wave1_ui_i18n.py`:
```python
import pathlib
import subprocess
import hark_core


def test_ui_language_setting_supported():
    assert "ui_language" in hark_core.DEFAULT_SETTINGS
    assert hark_core.DEFAULT_SETTINGS["ui_language"] in ("th", "en")


def test_approval_pill_unified_and_i18n_modules_valid():
    html = pathlib.Path("src/standalone/index.html").read_text(encoding="utf-8")
    assert 'id="approvalMiniPill"' in html
    assert 'id="langToggleBtn"' in html
    assert 'id="studioApproval"' not in html
    for js in ("src/standalone/js/i18n.js", "src/standalone/js/approval_pill.js", "src/standalone/js/main.js"):
        proc = subprocess.run(["node", "--check", js], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
    i18n_src = pathlib.Path("src/standalone/js/i18n.js").read_text(encoding="utf-8")
    for required_key in ("approve_confirm", "approve_scope", "approve_deny", "tier4_click_only"):
        assert required_key in i18n_src
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_wave1_ui_i18n.py -v`
Expected: FAIL (`ui_language` missing, `i18n.js` / `approval_pill.js` not found).

- [ ] **Step 3: Add `ui_language` setting in `hark_core.py` and create `src/standalone/js/i18n.js`**

Add `"ui_language": "th"` to `DEFAULT_SETTINGS` and `_ENUM_SETTINGS["ui_language"] = ("th", "en")`. Create `src/standalone/js/i18n.js` with complete `th` and `en` dictionaries covering nav rail, topbar, Studio stage, Dictate, Activity, Plugins, Settings headings, and Approval Mini-Pill labels.

- [ ] **Step 4: Create `src/standalone/js/approval_pill.js` and wire unified pill + TH/EN button in `index.html`, `app.css`, `main.js`, `studio.js`**

Replace the 3 legacy approval blocks with `#approvalMiniPill` (`position: fixed; right: 20px; bottom: 20px; max-width: 360px; z-index: 60`) rendered by `createApprovalPill(ctx)`. Include expandable diff/detail toggle, clear concise action copy, voice-approval hint for Tier 2–3, and hard click-only badge for Tier 4. Wire `#langToggleBtn` in the rail/topbar to call `setLang()` + persist `ui_language`.

- [ ] **Step 5: Run tests and verify pass**

Run: `pytest tests/test_wave1_ui_i18n.py tests/test_core.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add hark_core.py src/standalone/js/i18n.js src/standalone/js/approval_pill.js src/standalone/index.html src/standalone/app.css src/standalone/js/main.js src/standalone/js/chrome.js src/standalone/js/views/studio.js tests/test_wave1_ui_i18n.py
git commit -m "feat(ui): add unified floating approval mini-pill across all views and TH/EN i18n switcher"
```

---

### Task 9: Studio Popover Chips, Quick vs Advanced Settings, Enum Parity Fix & Self-Healing Runtime

**Files:**
- Modify: `src/standalone/index.html`, `src/standalone/app.css`, `src/standalone/js/views/studio.js` (replace 4 raw `<select>` elements with clean popover chips)
- Modify: `src/standalone/js/views/settings.js:1-120` (fix invalid `direct` brain mode & invalid persona axis enums; split into Quick Everyday vs Advanced toggle)
- Modify: `src/engine/04_link.js` (transient WebSocket/audio-device drop auto-recovery)
- Modify: `hark_mcp.py` (auto-restart dead stdio MCP server once on broken pipe/EOF)
- Modify: `requirements-standalone.txt` (document recommended `uvicorn>=0.30` and `Pillow>=10.0`)
- Test: `tests/test_wave1_settings_parity.py`

**Interfaces:**
- Consumes: `hark_core._ENUM_SETTINGS`, `hark_core.BRAIN_MODES`, `hark_core.PERSONA_*` constants.
- Produces: Frontend/backend 100% enum parity, Studio custom popover pickers, Quick vs Advanced Settings sections, and single-retry MCP/WebSocket reconnect hooks.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_wave1_settings_parity.py`:
```python
import pathlib
import re
import hark_core


def test_settings_js_enums_match_backend_exactly():
    src = pathlib.Path("src/standalone/js/views/settings.js").read_text(encoding="utf-8")
    assert "id: 'direct'" not in src
    for bad in ("affectionate", "direct", "razor", "expressive", "witty"):
        assert f"'{bad}'" not in src
    for axis_key, allowed in (
        ("persona_warmth", hark_core.PERSONA_WARMTH),
        ("persona_pushback", hark_core.PERSONA_PUSHBACK),
        ("persona_verbosity", hark_core.PERSONA_VERBOSITY),
        ("persona_playfulness", hark_core.PERSONA_PLAYFULNESS),
    ):
        assert axis_key in src
        for val in allowed:
            assert f"'{val}'" in src


def test_studio_replaces_native_select_dropdowns_with_popover_chips():
    html = pathlib.Path("src/standalone/index.html").read_text(encoding="utf-8")
    assert '<select class="dock-select' not in html
    assert 'id="studioChipBar"' in html
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_wave1_settings_parity.py -v`
Expected: FAIL (`direct` and invalid persona enums present; `<select class="dock-select` present).

- [ ] **Step 3: Fix `settings.js` enums + split Quick vs Advanced; replace Studio `<select>` bar with popover chips**

- Align `BRAIN_MODES` (`auto`, `openai_compat`, `gemini`) and `PERSONA_AXES` strictly to `hark_core.py:203-210`. Group Settings into a default **Quick Everyday** panel (Identity/Persona, Language TH/EN, Voice, Brain, Permissions) with a clean collapsible **Advanced** section (Hotkeys, Orb Details, Tier Matrix, Raw URLs, Export/Import).
- Replace the 4 `<select>` dropdowns in `index.html:267-272` with `#studioChipBar` (custom button chips opening crisp styled popovers in `studio.js` + `app.css`).

- [ ] **Step 4: Add transient reconnect hooks in `hark_mcp.py` & `src/engine/04_link.js` and update `requirements-standalone.txt`**

- In `hark_mcp.py`, when a stdio server pipe dies (`EOF`/broken pipe), tear down the stale handle and attempt 1 automatic clean restart before returning an error.
- In `src/engine/04_link.js`, listen to `navigator.mediaDevices.ondevicechange` to smoothly re-bind mic input on Bluetooth/headset swap without dropping the session, and retry transient abnormal WS close (`code !== 1000`) once using `resume_handle`.
- Add `# Recommended: faster SSE concurrency and zero-spawn screen capture` comments with `uvicorn>=0.30` and `Pillow>=10.0` in `requirements-standalone.txt`.

- [ ] **Step 5: Run tests and verify pass**

Run: `pytest tests/test_wave1_settings_parity.py -v` and `node --check src/standalone/js/views/studio.js` and `node --check src/standalone/js/views/settings.js`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/standalone/index.html src/standalone/app.css src/standalone/js/views/studio.js src/standalone/js/views/settings.js src/engine/04_link.js hark_mcp.py requirements-standalone.txt tests/test_wave1_settings_parity.py
git commit -m "feat(ui,runtime): replace native dropdowns, fix settings enum parity, and add transient auto-recovery"
```

---

### Task 10: Per-Turn Latency Telemetry, Audio-Faithful 30-Prompt Thai Benchmark & Final 7-Gate Verification

**Files:**
- Create: `hark/core/telemetry.py`
- Modify: `hark_api.py` (add `POST /api/plugins/hark/telemetry` + log `dictate_ms`)
- Modify: `hark/tools/self_inspect.py` (include p50/p95 latency stats in `status`)
- Modify: `src/engine/04_link.js` (post `first_audio_ms` and `tool_wait_ms` samples to `/telemetry`)
- Create: `bench/cases_wave1.json` (30 realistic Thai + mixed-English utterances across all 7 Wave 1 categories)
- Create: `bench/routing.py` (headless `gemini-4-live` WebSocket runner using `edge-tts` -> 16 kHz PCM fixtures, saving `bench/wave1-report.json`)
- Test: `tests/test_wave1_telemetry.py`

**Interfaces:**
- Consumes: `hark_core.build_setup()`, `hark_core.create_session()`, `edge_tts`, `websockets`.
- Produces:
  - `record_metric(kind: str, ms: float, *, meta: Optional[dict[str, Any]] = None) -> dict[str, Any]` and `latency_summary(limit: int = 200) -> dict[str, dict[str, float]]` in `hark/core/telemetry.py`
  - `python bench/routing.py --out bench/wave1-report.json` producing `{total, passed, accuracy, by_category, confusion_matrix, schema_chars, baseline_schema_chars, schema_reduction_pct}`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_wave1_telemetry.py`:
```python
from pathlib import Path
import json
from hark.core.telemetry import LatencyStore


def test_latency_store_computes_p50_and_p95(tmp_path: Path):
    store = LatencyStore(tmp_path / "telemetry.jsonl")
    for val in (100, 200, 300, 400, 500, 900, 1200):
        store.record("first_audio_ms", val)
    summary = store.summary()
    assert summary["first_audio_ms"]["count"] == 7
    assert summary["first_audio_ms"]["p50"] == 400.0
    assert summary["first_audio_ms"]["p95"] >= 900.0


def test_wave1_benchmark_cases_cover_30_thai_prompts():
    cases = json.loads(Path("bench/cases_wave1.json").read_text(encoding="utf-8"))
    assert len(cases) == 30
    categories = {c["category"] for c in cases}
    assert {"files", "web_read", "media_tab", "desktop", "memory", "mission", "self_inspect"}.issubset(categories)
    for c in cases:
        assert c["id"] and c["utterance"] and c["expected_tool"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_wave1_telemetry.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `hark/core/telemetry.py`, `/telemetry` route, and `self_inspect` latency summary**

Persist bounded JSONL rows (`{ts, kind, ms, meta}`) under `resolve_user_paths().root / "telemetry.jsonl"`, compute exact p50/p95 per metric (`first_audio_ms`, `tool_wait_ms`, `dictate_ms`), wire `POST /api/plugins/hark/telemetry` in `hark_api.py`, emit `first_audio_ms`/`tool_wait_ms` from `04_link.js`, and surface summary in `self_inspect(action="status")`.

- [ ] **Step 4: Create `bench/cases_wave1.json` and `bench/routing.py` (audio-faithful `edge-tts` -> 16 kHz PCM -> `gemini-4-live` WebSocket)**

Author 30 realistic Thai + mixed-English utterances across all 7 categories (files/workspace, web read, same-tab media control, desktop control, memory, background mission, self-inspection). In `bench/routing.py`:
- Synthesize/cache each utterance to 16 kHz mono PCM16 using `edge-tts` + `ffmpeg` (cached in `bench/.pcm_cache/` so reruns are fast).
- Stream PCM audio into a headless `gemini-4-live` WebSocket session minted with `hark_core.create_session()`, capture the first `toolCall.functionCalls[0]` (name + args), score against `expected_tool` and optional `expected_args`, and write `bench/wave1-report.json` with accuracy, category breakdown, confusion matrix, and schema token reduction vs. 15,974 chars.

- [ ] **Step 5: Run ALL 7 Verification Gates and capture proof**

Run:
1. `python scripts/test.py` (syntax + full pytest suite + Node `tests/engine.test.mjs`)
2. `pytest tests/test_wave1_*.py -v`
3. `python bench/routing.py --out bench/wave1-report.json`
Expected: All 3 gates in `scripts/test.py` PASS, all Wave 1 tests PASS, `bench/wave1-report.json` reports `accuracy >= 0.90` and `schema_reduction_pct >= 35.0`.

- [ ] **Step 6: Commit**

```bash
git add hark/core/telemetry.py hark_api.py hark/tools/self_inspect.py src/engine/04_link.js bench/cases_wave1.json bench/routing.py tests/test_wave1_telemetry.py
git commit -m "feat(telemetry,bench): add per-turn latency metrics and audio-faithful 30-prompt Thai benchmark"
```
