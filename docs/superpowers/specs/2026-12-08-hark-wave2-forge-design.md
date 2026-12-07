# Hark Wave 2 Core Design — Unified Reusable Forge, Smart Routing & Wave 1 Polish

**Date:** 2026-12-08  
**Project:** `hark` (`C:\Users\gugmn\Workspace\hark`, Standalone Windows 11 Voice Secretary)  
**Base Commit:** `d241391` (Wave 1 Core complete & pushed to `origin/master`)  
**Status:** Revised after Builder Review — Ready for User Approval

---

## 1. Goal & Non-Goals

### Goal
Deliver **Wave 2** of the approved Approach A roadmap plus the **7 deferred polish items** from Wave 1 review:
1. Close all 7 Wave 1 minor polish findings and 2 audio-routing tweaks (`browser(action="media_action")` auto-heal and `self_inspect` hint clarity).
2. Build **Unified Reusable Forge (`resolve_user_paths().root / "forge"`)** — one governed, versioned, self-healing store for reusable **Tools** (declarative step pipelines & Tier-4 fail-closed sandboxed micro-scripts), **Site/App Adapters**, **Voice Routines**, and **Visual Widget Components** (6 pre-built starter widgets rendered in `<200ms` via pure escaped CSS + animated inline SVG, zero `<script>`, never redrawn from scratch).
3. Wire **Real-Time Self-Evolution** (CRUD, Overlap-Merge, Verify-Before-Activate, Health Score, Auto-Rollback on 2 consecutive failures) backed by `BrainClient` (permanently excluding `gemma-4-31b-it` via explicit `ValueError`/fallback, never `assert`) and exposed to Gemini Live through **one meta-dispatcher tool (`forge`)** with `<1ms` in-memory Thai/English trigger & trigram routing.
4. Add **Watch & Learn v1** (`watch_start` / `watch_stop`) capturing semantic foreground-window & active browser-tab transitions (never keystrokes or passwords, scrubbing URL `#fragments`, credentials, and token params) and compiling them deterministically (`<50ms`) into parameterized `routine` items in Forge.
5. Activate **Smart Model Routing** (`gemini-decision-1` fast browser-click & widget selector bounded by a single `<= 1.8s` wall-clock budget with deterministic fail-closed fallback preserving all Tiers `0 | 2 | 3 | 4`, `gemini-3.8-live-extended-thinking` Deep Think voice toggle via real `switchModel()` reconnect, and App-Aware Context Priority inside the existing `<= 880`-char manifest cap).
6. Expose a **Sandboxed Visual Widget Pop-out Card** in Studio (`<iframe sandbox="" referrerpolicy="no-referrer">` with strict CSP `<meta>`) and a **Forge Workshop** panel in Plugins + hardened REST/SSE endpoints.

### Non-Goals (Deferred to Wave 3)
- Thin Native Desktop Shell (`Go + WebView2` / `Tauri v2`) and 60fps GPU Floating Orb rewrite.
- Native `WS_EX_TRANSPARENT` Embodied Screen Pointer overlay.
- Removing `overlay.py` / `dictate_hud.py` tkinter windows (replaced in Wave 3).

---

## 2. Wave 1 Polish Bundle (7 Deferred Minors + 2 Routing Tweaks)

| # | Location | Change |
|---|---|---|
| P1 | `hark_tools.py:332-339` | Filter `spec.posix_only and os.name != "posix"` out of `ToolRegistry.disabled_tools()` (matching `hark_tools.py:72`) so `run_readonly` never appears in Windows Live prompts. |
| P2 | `hark/tools/registry.py:304-305, 341-345` | Forward `getattr(item, "decision_source", None) or "ui_click"` on approval retry callbacks instead of hardcoding `"ui_click"` (Tier 4 click-only gate remains strictly enforced). |
| P3 | `hark_mcp.py:345` | Match both `"connection was lost"` and `"exited before replying"` in single-retry stdio reconnect. |
| P4 | `hark/agent/dictate_live.py:578-586` | Export `"pcm16_rms"` in `__all__`. |
| P5 | `hark_core.py:681`, `hark/tools/self_inspect.py:257`, `hark/tools/bsk_driver.py` | Add `threading.Lock()` in `BskLiveDriver`; detect `"bsk_live"` via `BSK_DRIVER.available(timeout=0.5)` (cached 5s TTL) so `/session` never stalls 2.5s on a dead daemon while reporting honest live daemon status. |
| P6 | `hark/tools/registry.py:145-159`, `hark_api.py:559-563`, `src/standalone/js/approval_pill.js:56` | Tighten `derive_scope_key()` with **zero subprocess spawns**: root-level files without subdir map to `files:<action>:_root_`; browser calls without `url` read only cached `BSK_DRIVER._active_tab_url` / `web.SESSION` current URL, returning `""` when host is unknown. When `scope_key == ""`, `hark_api.py` **forbids `scope_grant`** (HTTP 400 / `PermissionError`, never falling back to `f"{item.action}:tier{item.tier}"`) and `approval_pill.js` hides `"Allow task"`. |
| P7 | `src/standalone/app.css:400, 415-426`, `chrome.js:31-47`, `studio.js:129-147`, `main.js:33-34` | Make `.stage-center` scrollable (`min-height: 0; overflow-y: auto`) while `.stage-wrap` / `.studio` allow `.chip-popover` overflow cleanly; remove dead `renderStudioApproval()` & `tier4Banner` refs. |
| P8 | `hark_tools.py` (`_browser_tier`, `v3_browser`, `self_inspect`) | Normalize `action == "media_action"` -> `"media_tab"` in **both** `_browser_tier()` and `v3_browser()` (Wave 1 benchmark `m05`); explicitly list common settings (`turn_detection`, `primary_language`, `screen_look`, `voice`, `persona`, `deep_think_voice`, `visual_widgets_mode`) in `self_inspect` `routing_hint` & `key` description (Wave 1 benchmark `s03`). |

---

## 3. Unified Reusable Forge (`hark/forge/` -> `resolve_user_paths().root / "forge"`)

### 3.1 On-Disk Layout & Data Model (`hark/forge/store.py`)
All forged artifacts live under `resolve_user_paths().root / "forge"` (with optional `base_dir` injection for `HARK_HOME` and `tmp_path` test isolation):
```text
<hark_user_root>/forge/
  registry.json               # atomic index of active items + metadata
  items/<id>.json             # canonical item definition (vN)
  snapshots/<id>/v<N>.json    # immutable version history for instant rollback
  health.json                 # per-item telemetry: runs, successes, consecutive_failures, avg_ms, corrections, last_used_at
```

Four item `kind` values sharing one unified schema (`id`, `kind`, `name`, `description`, `triggers`, `version`, `builtin`, `mutating`, `tier`, `spec`, `smoke_input`, `updated_at`):
1. **`routine`** (unified declarative step-pipeline for BOTH reusable tool recipes and Voice Routines — YAGNI single executor):
   - `spec: {"steps": [{"tool": "...", "args": {...}}], "params_schema": {...}}` with `{{param}}` substitution.
   - **Step Tool Allowlist:** Only canonical safe tools (`files`, `screen`, `act`, `browser`, `ask_web`, `read_aloud`, `set_timer`, `recall_memory`, `remember`, `shell`, `local_mcp`) are permitted inside steps. Explicitly **forbids** `forge`, `evolve`, `self_inspect`, `mission`, and hidden legacy aliases (`read_file`, `desktop_open`, etc.) to prevent recursion and perimeter escalation.
   - **Upfront Max-Tier & Non-Escalating Execution:** `_forge_tier()` renders steps and computes `max_tier` across every step upfront (listing all mutating steps in approval `detail`). Inside execution, each step runs through `ToolPipeline` with a fresh stripped `ctx` that NEVER forwards `approved=True` to any step with `step_tier > outer_approved_tier` and NEVER bypasses Tier 4 `ui_click`.
   - Built-in starters seeded idempotently: `work_mode` (`"โหมดทำงาน"`), `morning_brief` (`"สรุปเช้านี้"`).
2. **`script`** (sandboxed Python micro-tool `def run(params: dict) -> dict`):
   - **Strict Fail-Closed AST Allowlist (`validate_script_ast`):**
     - Allowed imports ONLY: `json`, `math`, `re`, `datetime`, `statistics`, `collections`, `itertools`, `functools`, `decimal`, `fractions`, `csv`, `base64`, `hashlib`, `urllib.parse`.
     - Rejects **all** dunder names/attributes (`__*`), all disallowed imports, and all dangerous calls (`open`, `eval`, `exec`, `compile`, `getattr`, `setattr`, `delattr`, `globals`, `locals`, `vars`, `importlib`, `builtins`, `input`, `breakpoint`).
   - **Isolated Subprocess Runner:** Runs `Popen([sys.executable, "-I", runner_script])` with `cwd=tmp_dir`, stripped environment (zero keys/tokens/user vars), restricted `__builtins__` dict (pure computation builtins only — no `open`/`__import__`), hard `<= 15s` wall-clock timeout, and streaming `<= 64 KB` stdout/stderr byte cap (preventing OOM DoS).
   - **Tier 4 Click-Only Approval** mandatory on `create` / `update` / `merge` before activation; **Tier 2** on `run`.
3. **`adapter`** (thin site/app selector JSON for `bsk_driver.py`):
   - Built-in starters seeded idempotently: `youtube_media`, `spotify_media`.
   - `BskLiveDriver` accepts an optional `adapter_loader` (defaulting to `ForgeStore` read) and passes adapter `selectors` strictly inside `json.dumps(js_payload)` — **NEVER string-interpolated into JS**.
   - **Strict CSS Selector Validator:** Every selector value must pass `validate_css_selector()` (rejecting `<>{}`, `url(`, `;`, quotes, newlines, `javascript:`, `expression(`).
   - `selectors`-only repair runs at **Tier 0–1** after smoke validation; any change to `url_patterns` requires **Tier 2 approval**.
4. **`widget`** (reusable HTML + Inline Animated SVG Visual Widget Components):
   - **6 built-in Starter Widgets** seeded idempotently (`hark/forge/widgets.py`): `diagram`, `compare_table`, `chart`, `step_guide`, `code_diff`, `animated_scene`.
   - Built-in and custom widgets render **pure HTML-escaped CSS + animated inline SVG (`@keyframes`) with ZERO `<script>`**, executing in `<200ms` via JSON data binding.
   - **Strict Static HTML Safety Gate (`validate_widget_html`):** Rejects `<script`, `<iframe`, `<object`, `<embed`, `<meta`, `<base`, `<link`, `<form`, `javascript:`, `data:text/html`, `//`, `http://`, `https://`, `url(`, `on[a-z]+=`, `expression(`, `sendBeacon`, `EventSource`, and HTML-entity-encoded variants; every JSON-bound value is passed through `html.escape(..., quote=True)`.
   - **Zero Token Leak to Gemini Live:** `forge(action="run")` on a `widget` emits rendered HTML ONLY over `PROGRESS_BUS` (`kind="forge", step="widget", meta={widget_id, title, html, data}`) and returns a tiny `{status: "rendered", widget_id, title, summary}` dict to Gemini Live.

### 3.2 Single Meta-Dispatcher Tool (`forge`), Schema Hygiene & Test Alignment
- Add **exactly 1 tool** (`forge`) to live `tool_catalog()` -> **19 total visible tools** (`~8,350` chars = **-47.7%** vs 15,974 baseline, comfortably below the `10,383`-char 65% cap and `9,000`-char Wave 2 target).
- **Explicit Wave 1 Test Migration:** Update `tests/test_wave1_tools_heal.py:17` from `18` -> `19` (asserting `"forge" in names`).
- **Gemini Live Wire Compatibility:** Declare `params` as `STRING` (`"JSON object string."`, matching `local_mcp.arguments` at `hark_tools.py:2409`) and `target_ids` as comma-separated `STRING`, while accepting both `str` and `dict`/`list` inside the handler. Never use untyped `OBJECT` schemas with empty `properties`.
- **Nested Secret Guard Fix:** Update `_scan_args_for_secrets()` in `hark/tools/registry.py:122-131` to recurse through nested `dict` values (and JSON-decoded `params` in `forge`) so `forge(action="run", params='{"path":".env"}')` is blocked at the pipeline boundary.
- **Fast In-Memory Router (`hark/forge/router.py`):** `<1ms` pure in-memory exact `id`/`triggers` match (Thai + English case-folded) + token/trigram similarity (`threshold >= 0.55`) — zero subprocess spawn on the voice macro hot path.

### 3.3 Real-Time Self-Evolution, Verify-Before-Activate & Auto-Rollback (`hark/forge/evolver.py`)
- **Model Hygiene (Runtime-Safe):** Reject `"gemma-4-31b-it"` explicitly with `ValueError` (never Python `assert`, which fails under `-O` or throws unhandled `AssertionError` if saved in legacy config) and fall back cleanly to `FAST_TEXT_LADDER` when selecting an evolver model.
- **Overlap & Merge Guard:** Before `create`, computes similarity (name + triggers + description + step tools) against existing items of the same `kind`. If overlap `>= 0.72` and `force_new` is false, returns a structured merge proposal (or merges directly on `action="merge"`).
- **Verify-Before-Activate:** Every `create` / `update` / `merge` validates schema, runs kind-specific safety gates (`validate_widget_html`, `validate_css_selector`, `validate_script_ast`, step allowlist), and executes deterministic `smoke_input` verification BEFORE writing active `items/<id>.json`. Failing candidates never overwrite active items.
- **Health Score & Auto-Rollback:** Every `forge(action="run")` updates `health.json`. On **`consecutive_failures >= 2`** with an existing snapshot in `snapshots/<id>/`, `ForgeStore` automatically restores `v(N-1)`, resets `consecutive_failures = 0`, records the event in `health.json`, and emits `("forge", "rollback", ...)` on `PROGRESS_BUS`.

---

## 4. Watch & Learn v1 (`hark/forge/watcher.py`)

- **Privacy & Safety Hard Rule:** Zero keyboard hooks, zero keystroke logging, zero password/credential field capture.
- **Low-Overhead Semantic Observer:**
  - `forge(action="watch_start", name=..., trigger=...)` starts a bounded daemon thread polling every `2.0s` (hard cap: `120s` or `40` transitions).
  - Captures foreground window/process transitions via `hark.tools.desktop.active_window`.
  - Queries `BSK_DRIVER.tabs()` **only when the foreground process is a browser** (`chrome`, `msedge`, `firefox`, `brave`) and `BSK_DRIVER.available()` is true, extracting ONLY the active tab's URL/title.
  - **Strict URL/Title Redaction (`scrub_watch_url`):** Strips URL `#fragments`, `user:pass@host` authority credentials, sensitive query parameters (`token`, `key`, `secret`, `auth`, `code`, `state`, `session`, `jwt`, `password`, `sig`), and applies `EvolutionEngine._redact_text()` to window/tab titles.
- **Deterministic `<50ms` Compilation (`watch_stop`):**
  - Deduplicates consecutive identical states and sub-poll jitter, compiles transitions into canonical allowlisted steps (`act(action="open", kind="app", ...)`, `browser(action="open", url=...)`), verifies via `ForgeStore`, and saves as a `routine` ready to invoke immediately by its trigger phrase (no blocking LLM call on `watch_stop`).

---

## 5. Smart Model Routing, Deep Think Voice & Context Adaptation (`hark/llm/router.py`)

### 5.1 `SmartRouter` (`gemini-decision-1` + Fail-Closed Deterministic Fallback)
- **`classify_browser_click(label, url, context) -> 0 | 2 | 3 | 4`:**
  1. Runs deterministic `hark.core.policy.classify_desktop_action()` FIRST: preserves **Tier 4** destructive (`delete`, `pay`, `checkout`, `transfer`, `ลบ`, `จ่ายเงิน`, `โอน`), **Tier 3** outbound (`send`, `submit`, `publish`, `login`, `post`), and **Tier 0** known read-only controls (`next`, `previous`, `read more`, `expand`, `ตอนต่อไป`). Hard-guarded Tier 3/4 clicks can **NEVER** be downgraded by any model.
  2. Empty or generic synthetic labels (`""`, `"Control 0"`, `"button"`, `"link"`) return **Tier 2** deterministically without calling any LLM (preserving `tests/test_browser.py:152-156, 247-253`).
  3. Only genuinely ambiguous natural-language labels invoke `create_decision(..., model="gemini-decision-1")` bounded by a **single outer wall-clock deadline `<= 1.8s` (max 1 attempt)**, recording usage in `MODEL_REGISTRY.record_usage("gemini-decision-1", ...)`, parsing `answers[qid]["value"]`, and **failing closed to Tier 2** on timeout/error/offline.
  4. Add `BskLiveDriver.label_for_ref(ref)` + cached `_active_tab_url` populated during `snapshot()` / `tabs()` so live `bsk` clicks get the same label/URL classification as Playwright.
- **`select_widget(intent, data_hint, available_widgets, mode) -> Optional[str]`:**
  - Respects `visual_widgets_mode` (`"off"` -> `None`; `"on_demand"` -> explicit visual request only; `"smart_auto"` -> fast deterministic keyword match + optional bounded `gemini-decision-1` selection).

### 5.2 Deep Think Voice Shortcut (`gemini-3.8-live-extended-thinking`)
- Add writable settings in `hark_core.py`:
  - `deep_think_voice: False` (`bool`)
  - `visual_widgets_mode: "on_demand"` (`_ENUM_SETTINGS`: `("off", "on_demand", "smart_auto")`)
  - Wire both into `src/engine/01_utils.js:harkSettingsSections` (or `tests/test_core.py` `elsewhere`) so `test_every_writable_setting_has_a_field_on_the_screen` stays 100% green.
- **Preserve Base Model & Real Live Model Reconnect:**
  - Never overwrite `settings["model"]` when toggling `deep_think_voice`.
  - In `hark_core.py:create_session()`: resolve `effective_model = "gemini-3.8-live-extended-thinking"` when `body.get("deep_think") or settings.get("deep_think_voice")` (unless explicit non-default model requested).
  - Add `switchModel(model)` in `src/engine/05_audio_store.js` and pass `model: swap.model` through `src/engine/04_link.js:227-230` (`reconnect('swap', swap)`) so toggling the Studio `Deep Think` chip mid-call cleanly reconnects with carried-over transcript and returns cleanly to the user's base `settings["model"]` when toggled OFF.
  - Check live tool compatibility of `gemini-3.8-live-extended-thinking` during implementation (if `bidiGenerateContent` rejects `functionDeclarations` on that model, strip tools cleanly and surface a 1-line notice; otherwise keep tools enabled).

### 5.3 App-Aware Context Priority (Within `<= 880` Chars)
- Keep `MAX_MANIFEST_CHARS = 880` (`hark/tools/self_inspect.py:11`) so `tests/test_wave1_self_awareness.py:38` stays 100% green with zero prompt bloat.
- Pass optional `active_app` and `forge_count` into `build_live_self_manifest()` emitting a compact suffix (`Focus: coding | Forge: 10`), fitting cleanly inside the 880-char ceiling.

---

## 6. UI, Hardened REST API & SSE Integration

### Backend REST Endpoints (`hark_api.py`)
All mutating Forge endpoints enforce `_require_loopback_credential_write(request)` and NEVER trust client-supplied `approved` / `approval_source` fields:
- `GET /api/plugins/hark/forge` — list items + health stats + watcher state (`watching`, `step_count`).
- `GET /api/plugins/hark/forge/{item_id}` — full item spec + version list + health.
- `POST /api/plugins/hark/forge/run` — execute a Forge item through `ToolPipeline` (`{id, query, params}`; Tier >= 2 parks in `APPROVAL_QUEUE`).
- `POST /api/plugins/hark/forge/create` — validate + smoke-test; read-only declarative activates immediately; mutating declarative parks Tier 2; `script` strictly parks **Tier 4 click-only** in `APPROVAL_QUEUE`.
- `POST /api/plugins/hark/forge/{item_id}/rollback` — roll back to prior snapshot (loopback write guarded).
- `DELETE /api/plugins/hark/forge/{item_id}` — prune item (loopback write guarded).
- `POST /api/plugins/hark/forge/watch` — `{action: "start"|"stop", name, trigger}` (loopback write guarded).

### Studio Visual Widget Pop-Out (`src/standalone/js/widget_card.js`)
- Listens to SSE `progress` event `kind === "forge"` with `step === "widget"`.
- Renders a collapsible Visual Card in Studio hosting `<iframe sandbox="" referrerpolicy="no-referrer" srcdoc="...">` with strict CSP `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; form-action 'none'; frame-src 'none';">` — zero script execution, zero network, zero parent DOM access.
- Controls: Close, Expand/Collapse, Copy JSON, plus `Deep Think` quick toggle chip in Studio and `Visual Widgets` mode selector in Quick Settings (`Off / On-Demand / Smart Auto`).

### Forge Workshop (`src/standalone/js/views/plugins.js`)
- Adds a **Unified Forge** section inside Plugins view (no extra top-level nav tab):
  - Filter pills: `All | Routines | Scripts | Adapters | Widgets`
  - Health badges (`100% · 12 runs · v2`), **Run/Preview**, **Rollback** (when `v > 1`), and **Prune** buttons.
  - **Watch & Learn** Start/Stop control bar with live captured-step count.

---

## 7. Security Invariants & Verification Plan

### Hard Security Invariants
1. `gemma-4-31b-it` MUST NEVER appear in `ForgeEvolver`, `SmartRouter`, or any ladder (enforced with runtime-safe `ValueError`/fallback, never `assert`).
2. `script` items MUST pass strict fail-closed AST allowlist, run inside isolated `Popen` subprocess (`-I`, stripped env, restricted `__builtins__`, `cwd=tmp_dir`, `<= 15s`, `<= 64 KB` cap), and require **Tier 4 click-only approval** before activation.
3. `adapter` selectors MUST pass strict CSS selector validation and be passed exclusively via `json.dumps(js_payload)` (never interpolated into JS); `url_patterns` edits require Tier 2.
4. `widget` HTML MUST escape all JSON values, pass `validate_widget_html()`, inject strict `default-src 'none'` CSP `<meta>`, render inside `<iframe sandbox="" referrerpolicy="no-referrer">`, and NEVER dump raw HTML into Gemini Live tool responses.
5. `routine` steps MUST obey the canonical tool allowlist (no recursion into `forge`/`self_inspect`/`evolve`/`mission`), recurse secret scanning through nested dicts, and NEVER escalate approval tier across steps.
6. `Watch & Learn` MUST NEVER log keystrokes or persist unredacted `#fragments`, auth URLs, or credential params.
7. `SmartRouter.classify_browser_click()` MUST preserve Tiers `0 | 2 | 3 | 4`, NEVER downgrade Tier 3/4, stay within `<= 1.8s` outer wall-clock deadline, and fail closed to Tier 2.

### Verification Gates
1. `python scripts/test.py` passes **3/3 gates** (0 failures) + out-of-root Wave 1 & Wave 2 pytest pass.
2. Dedicated Wave 2 test suites:
   - `tests/test_wave2_polish.py` (P1–P8 including `scope_key == ""` forbidding `scope_grant` and `media_action` auto-heal)
   - `tests/test_wave2_forge_store.py` (CRUD, starter seeding, widget CSP/XSS fuzz checks, adapter CSS validation, fail-closed AST allowlist bypass attempts, isolated subprocess 64KB/timeout/no-env-secret proofs, routine allowlist + non-escalation + nested `.env` secret block, overlap-merge, auto-rollback on 2 consecutive failures)
   - `tests/test_wave2_watch_learn.py` (semantic window/tab capture, dedup, `#fragment` + token URL scrubbing, deterministic `<50ms` compilation, zero keylogger)
   - `tests/test_wave2_smart_router.py` (`gemini-decision-1` mock, Tier 3/4 non-downgrade, `<= 1.8s` deadline, fail-closed fallback, widget selection modes, Deep Think `create_session` + `switchModel` preservation of base model, `<= 880`-char App-Aware manifest)
   - `tests/test_wave2_api_ui.py` (Forge REST endpoints + loopback write guard + no client `approved` bypass, `widget_card.js` `sandbox=""` + CSP, `plugins.js` Forge Workshop syntax & wiring, 19-tool catalog `<= 9,000` chars)
3. Audio-faithful 30-prompt Thai benchmark re-run (`python bench/routing.py --out bench/wave2-report.json`) confirming `>= 90%` accuracy with the 19-tool catalog.
