# Hark Wave 1 — Core Self-Awareness, Reliable Tools & Seamless Flow (Design Doc)

- **Date:** 2026-12-07
- **Status:** Ready for User Approval (Builder Review Passed — all 6 review items resolved)
- **Repository:** `C:\Users\gugmn\Workspace\hark` (v2.4.0 Standalone)
- **Roadmap Context:** Wave 1 of 3 under Approach A (Core-First Waves). Wave 2 covers the Unified Reusable Forge (`~/.hark/forge/` for Tools + Visual Widgets + Adapters); Wave 3 covers the Thin Native Shell (`Go + WebView2` or `Tauri v2`) with 60fps GPU Floating Orb, Visual Pop-out Cards, and Embodied Screen Pointer.

---

## 1. Intent & Why

`hark` v2.4.0 is already 100% standalone with Gemini 4 Live voice, streaming Dictate/Translate, 10-key pool, `MissionRunner`, `BrainClient`, `EvolutionEngine`, and Trinity bridges — yet real daily usage exposes seven concrete, code-verified friction points:

1. **Prompt & Identity Drift (`hark_core.py:658, 676`):** `_POLICY` still instructs the model to call dead Hermes-era tools (`read_thread`, `list_mcp_tools`, `use_mcp_tool`) instead of `local_mcp`, omits v3 tools (`mission`, `evolve`, `act`, `screen`, `files`), and gives the model no live awareness of enabled/disabled capabilities, workspace project names, pool/Brain status, or recent failures.
2. **Tool Surface Bloat & Duplicate Overlap (`tool_catalog()`):** Sends **25 active tools (~4,000 schema tokens + ~1,521 system prompt tokens = ~5.5K tokens before turn 1)**, including overlapping tools (`files` vs `read_file`/`grep_project`/`edit_line`/`undo_edit`; `look` vs `screen`/`desktop_context`; `shell` vs `system_check`).
3. **Recurring Preventable Tool Failures (`~/.hark/evolution/incidents.jsonl`):** `browser` failed 8 consecutive times (`"open needs an http(s) url."`), `local_mcp` failed twice guessing `q` vs `query` without schema hints, and `files` failed on Thai voice STT misses (`"memcall"` / `"memcore"`).
4. **Over-Gated Web Reading & Shallow Media Control (`hark_tools.py:2001-2016`, `hark/tools/browser.py`):** `_browser_tier()` forces every `click` to `>= Tier 2`, `browser.py` has no `read`/`scroll` actions, and Playwright launches an isolated headless browser — unable to read logged-in pages or control an existing YouTube/Spotify tab (seek time, pick/switch song in the same tab).
5. **Broken Approval Feedback Loop & Approval Fatigue (`src/standalone/js/main.js:209-219`):** Clicking Approve on a queue item resolves the backend record and refreshes HTML, but **never notifies the live voice session or auto-resumes execution** — forcing the user to verbally tell `hark` *"กดแล้วนะ"*. Approvals are also scattered across 3 places (top Tier 4 banner, center Studio card, Activity tab) and demand step-by-step confirmation even for repetitive safe workspace/task steps.
6. **Voice ↔ Dictate & Background Flow Seams (`main.js:142-171, 334-360`, `missions.sqlite3 = 0 rows`, `03_tools.js:940-1014`):** Switching to Dictate mutes the live call and never unmutes when Dictate finishes; SSE progress/mission/timer/approval events do not bridge into the voice session; slow multi-step tasks stall turns instead of delegating to `MissionRunner`; `03_tools.js` still carries ~900 lines of dead Hermes RPC code.
7. **Legacy UI Debt, Invalid Settings Enums & Junk Model (`settings.js:19, 46-50`, `index.html:268-271`, `dictate.js:44-52`, `models.py:88, 127`):** Studio dock uses 4 native `<select>` dropdowns; Settings mixes everyday and advanced controls in 7 tabs and exposes invalid enum values (`direct`, `affectionate`, `razor`, `expressive`, `witty`) that fail backend validation; Dictate uses a fake sine wave; UI is English-only (no TH/EN toggle); `gemma-4-31b-it` remains registered in `models.py` despite unusable output quality.

Wave 1 fixes this entire core foundation in one cohesive, strictly verified release so `hark` is accurate, reliable, self-aware, and seamless before Wave 2 (Unified Forge) and Wave 3 (Thin Native Shell).

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- **Zero-Drift Self-Awareness:** System prompt tool rules and capability lists are auto-generated directly from `ToolRegistry` metadata (never hand-maintained), enforced by a CI zero-drift test; add an on-demand `self_inspect` tool and user-confirmed non-secret self-setting updates.
- **Lean, Self-Healing Core Toolset:** Consolidate active tools from 25 down to **14 canonical core tools + 4 call controls (18 total)** (cutting schema token overhead by >= 35%), add input auto-heal (URL normalization, fuzzy project/path resolution, MCP schema-on-error hints), and permanently purge `gemma-4-31b-it`.
- **Tier 0 Web Reading & Live Tab Media Control:** Make read-only web browsing (`open`, `read`, `scroll`, `tabs`, recognized benign navigation links) Tier 0 auto-run, and connect to the user's real logged-in browser via `bsk` CLI (auto-detected, falling back to Playwright for non-tab actions) for same-tab YouTube/Spotify control (play/pause, seek, pick track, switch tab).
- **Real End-to-End Background Missions & Seamless Approval Loop:** Wire genuine multi-step function-calling into `MissionRunner` + `BrainClient` for **both `openai_compat` (Codebuddy) and Gemini pool (`_chat_gemini`)**; fix the click-approval blind spot via a unified `SSE -> Voice Notice` bridge + automatic parked-tool resume; add call-scoped **Click-Only Scoped Approval** (`approve_scope`, cleared on call end) for Tier 2–3 while keeping Tier 4 click-only per action; consolidate all approvals into **one compact Floating Mini-Pill across every view**.
- **Seamless Voice ↔ Dictate & Standalone Cleanup:** Auto duck/resume live mic around `Alt+Shift+D`/`T` without forcing view switches; wire 3-lane execution (inline <800ms, async 700ms race in `03_tools.js`, prompt-driven `mission(action="start")` into `MissionRunner`); officially retire Hermes Desktop host hooks across `src/engine/` and migrate Hermes-gateway tests in `tests/engine.test.mjs` to standalone tests.
- **Clean Control Center + TH/EN i18n + Audio-Faithful Verification:** Replace Studio's 4 raw `<select>` controls with popover chips, split Settings into Quick vs Advanced, fix invalid enum options, wire real mic RMS into Dictate waveform, add TH/EN UI switcher, log per-turn latency metrics, and run a repeatable 30-prompt Thai **TTS-PCM -> `gemini-4-live` WebSocket** routing benchmark (`bench/routing.py`).

### Non-Goals (Explicitly Deferred to Wave 2 & Wave 3)
- **Wave 2:** Unified Reusable Forge (`~/.hark/forge/` CRUD/Merge/Prune/Auto-Rollback for custom Tools, Visual Widgets, and Site Adapters) and Watch & Learn.
- **Wave 3:** Rebuilding the desktop Floating Orb in `Go + WebView2` or `Tauri v2`, Orb Visual Pop-out Cards, and Embodied Screen Pointer (`WS_EX_TRANSPARENT` highlight ring). *(Wave 1 does NOT rewrite `hark/overlay.py` into a native shell, though we may fix the obvious 30fps `root.geometry()` spam if trivial — otherwise leave overlay overhaul to Wave 3.)*
- Mobile apps, telephony/SIP, or multi-user authentication.

### Anti-Goals (Failure Even If Code Compiles)
- Claiming any feature works without observable verification (unit/integration tests, real latency/bench numbers, or live check).
- Increasing baseline Live API token overhead or breaking existing standalone API contracts/tests without explicit migration.
- Allowing Tier 4 destructive/secret actions to bypass click-only approval or weakening the Hard Secret Blocklist.
- Letting `gemma-4-31b-it` remain anywhere in active routing ladders.

---

## 3. Constraints

- **OS & Runtime:** Windows 11, Python 3.x standalone server (`hark_serve.py`), zero-bundler ES modules in `src/standalone/` and `src/engine/`.
- **Installed Local Tooling:** `bsk` CLI is available at `C:\Users\gugmn\.local\bin\bsk.EXE` (must remain fail-open when `bsk` is absent on clean machines, falling back cleanly to Playwright or clear actionable error).
- **Hermes Desktop Host Officially Retired:** Per commit `eaf28c2` and `hark_host.py:19-21` (`is_standalone() -> True`), Hermes Desktop embedding is retired. Dead `env.rpc('session.*')` / `ask_hermes` / `list_threads` / `readThread` hooks in `src/engine/` (`03_tools.js`, `04_link.js`, `05_audio_store.js`) are removed, and legacy Hermes-gateway tests in `tests/engine.test.mjs` are explicitly migrated/pruned to standalone engine tests so `python scripts/test.py` stays 100% green.
- **Backward Compatibility for Internal Tool Names:** Deprecated legacy server tool names (`read_file`, `grep_project`, `edit_line`, `undo_edit`, `desktop_open`, `media_control`, `desktop_context`, `system_check`) are hidden from the Gemini Live `tool_catalog()` (`catalog_visible=False`) to save tokens while remaining callable via internal aliases in `run_server_tool()` so internal/test callers do not break silently.
- **Security Invariant:** Hard Secret Blocklist (`hark/core/policy.py`) and Tier 4 click-only enforcement (`requires_click_only(4)`) are non-negotiable.
- **Model Quality Invariant:** `gemma-4-31b-it` must be removed from `hark/llm/models.py` (`BUILTIN_MODELS`, `SUBSYSTEM_BINDINGS`) and never used as a fallback.

---

## 4. Approaches Considered

| Approach | Summary | Trade-offs | Decision |
|---|---|---|---|
| **A. Core-First Waves** | **Wave 1:** Core Self-Awareness, Tool Consolidation/Reliability, Live Browser/Media, Seamless Approval/Event Loop, Control Center + TH/EN, Bench. **Wave 2:** Unified Reusable Forge. **Wave 3:** Thin Native Shell (`Go+WebView2` / `Tauri v2`) + Embodied Orb & Visual Cards. | Safest, delivers immediate daily relief on every real bug first, each wave independently verified; new 60fps native Orb arrives in Wave 3. | **Selected by user (`A`)** — matches "do one piece at a time so nothing slips or gets falsely claimed done." |
| **B. Native-Shell-First** | Build the Go+WebView2 / Tauri v2 Orb and Visual Card host first, then fix backend tools and approvals. | Fastest visual wow, but new UI sits on top of broken approvals and bloated 25-tool catalog. | Rejected |
| **C. Dual-Track Parallel** | Freeze REST/SSE contract upfront and build Python Core+Forge alongside Thin Native Shell in parallel. | Fastest end-to-end wall clock, but high contract-drift and integration risk across 2 languages. | Rejected |

---

## 5. Detailed Design — Wave 1

### 5.1 Zero-Drift Self-Awareness & `self_inspect`

1. **Metadata-Driven Policy Generation (`hark/tools/registry.py`, `hark_core.py`):**
   - Extend `ToolSpec` with optional fields: `routing_hint: str = ""` (1 concise sentence telling the Live model *when* to pick this tool), `group: str = "general"`, and `catalog_visible: bool = True` (so deprecated compatibility aliases stay hidden from Live API declarations).
   - Replace hardcoded tool references in `_POLICY` (`hark_core.py:565-594`) with a **generated capability & routing block** built directly from `tool_catalog(settings)` plus a short disabled-tools note (e.g., `Disabled right now: browser (enable browser_tools)`), so the model never hallucinates calling disabled or non-existent tools.
   - Delete dead Hermes prompt fragments (`read_thread` at line 658, `list_mcp_tools`/`use_mcp_tool` at line 676) and replace default persona identity fallback `"hermes"` text where appropriate while preserving persona slug compatibility.
   - **Zero-Drift Test Gate:** Add a pytest test asserting that every backtick/snake_case tool name referenced in `build_system_instruction()` exists in `tool_catalog()` (or is explicitly listed under "Disabled tools"), and zero forbidden dead names (`read_thread`, `ask_hermes`, `use_mcp_tool`, `list_mcp_tools`) appear.

2. **Compact Live Self-Manifest (<= 220 tokens injected at session start):**
   - Inject a tight structured summary into `build_system_instruction()`:
     - Active mode, persona, primary language, `project_root` + top-level workspace project folder names (max 20 names, filtered to non-hidden dirs — directly fixing `"memcore"` lookup misses).
     - Active Brain (`mode` + `model`), Key Pool readiness (`N/M keys`), Trinity availability (`memcore`, `skill-proof`, `trimtok`), and browser backend (`bsk_live` vs `playwright`).
     - Top 3 recurring unresolved incidents from `EvolutionEngine.list_incidents()` (fingerprint count >= 2, redacted summary only) so `hark` avoids repeating known mistakes.

3. **On-Demand `self_inspect` & Safe Self-Config Tool (`hark_tools.py`):**
   - Add a single canonical `self_inspect` tool:
     - `action="status"` (Tier 0): returns live capabilities (on/off + setting key), workspace projects, pool/model quota headroom, Brain health, active missions, pending approvals, and recent incidents.
     - `action="configure"`: updates one allowlisted non-secret setting with split security tiers (decided by user):
       - **Tier 2 (Voice or Click approvable):** non-perimeter preferences (`primary_language`, `turn_detection`, `model`, `voice`, `persona`, `screen_look`).
       - **Tier 4 (Click-Only — `source="ui_click"` required):** security-perimeter settings (`project_root`, `voice_approval`, `browser_tools`).
       - Strictly rejects `_SECRET_SETTING_KEYS` and `fs_access_mode` escalation beyond configured ceiling.

4. **Purge `gemma-4-31b-it` (`hark/llm/models.py`, `hark/llm/pool.py`):**
   - Remove `gemma-4-31b-it` from `BUILTIN_MODELS` and `SUBSYSTEM_BINDINGS["fast_text"]` (keeping `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` and BrainClient for heavier work). Add a test asserting `gemma-4-31b-it` is absent from all active ladders.

---

### 5.2 Lean Core Tool Catalog, Auto-Heal & Live Browser/Media Control

1. **Canonical Live Tool Surface (25 -> 18 total: 14 core tools + 4 call controls):**
   - **Keep visible in Live `tool_catalog()` (14 core tools — Aisha's call: keep `recall_memory` + `remember` split for crisp zero-confusion intent, and give `browser` canonical ownership of web music playback):**
     1. `files` (replaces `read_file`, `grep_project`, `edit_line`, `undo_edit` — all actions `list|find|read|grep|write|undo`)
     2. `shell` (replaces `system_check` — Tier 0/1 read-only commands auto-run safely via `hark/core/policy.py`)
     3. `screen` (replaces `desktop_context` — `window|list_windows|ui|clipboard|time|capture`)
     4. `look` (client screenshot trigger into Gemini Live multimodal turn)
     5. `act` (desktop actuator for apps/URLs/windows/clicks/typing/hotkeys/OS media keys — **web music ownership moves to `browser(action="media_tab")`**, and if `act(action="open", kind="music")` is ever called while `bsk` is live, it internally delegates to `browser(media_tab)` so no duplicate tab spawns)
     6. `browser` (upgraded with Tier 0 read + live tab & same-tab YouTube/Spotify `media_tab` control via `bsk` / Playwright fallback)
     7. `read_aloud` (universal reader + local `edge-tts`)
     8. `ask_web` (grounded web search & URL Q&A)
     9. `local_mcp` (stdio MCP servers with schema-on-error hints)
     10. `set_timer` (local reminders)
     11. `recall_memory` (read governed MemCore / local memory)
     12. `remember` (persist durable preference/decision/fact)
     13. `mission` (long-running background `MissionRunner` with real multi-step tool-calling)
     14. `self_inspect` (live status & tiered non-secret self-config)
     *(Note: `evolve` stays accessible as a `catalog_visible=False` internal/API tool in Wave 1 while automatic incident capture runs transparently in `ToolPipeline`; full conversational Tool Forge exposure comes in Wave 2 so Wave 1 stays locked at 14 core + 4 call = 18 total.)*
   - **Call controls (4):** `end_call`, `pause_listening`, `switch_persona`, `change_voice`.
   - **Legacy aliases (`catalog_visible=False`):** `read_file`, `grep_project`, `edit_line`, `undo_edit`, `desktop_open`, `media_control`, `desktop_context`, `system_check`, `evolve` stay registered in `REGISTRY` with `catalog_visible=False` so existing internal/test callers keep working cleanly while Gemini Live sees zero duplicates.

2. **Input Auto-Heal Middleware (`hark/tools/registry.py` + handlers):**
   - **URL normalization (`browser` / `ask_web` / `act`):** Bare domain strings like `youtube.com` or `github.com/Stxyu-p/hark` auto-prepend `https://` before validation (eliminates the 8x `open needs an http(s) url.` failure class).
   - **Fuzzy Workspace & Phonetic Path Resolution (`files`):** When a relative path fails `exists()`, check `EvolutionEngine.load_dictionary()` (`phonetic_map` / `aliases`) and fuzzy-match top-level folder names in `project_root` (e.g., `"memcall"` / `"เมมคอร์"` → `C:\Users\gugmn\Workspace\memcore`) if a single high-confidence match (>= 0.78 similarity) exists; otherwise return a helpful `"Did you mean: [...]?"` list instead of a bare `"File not found"`.
   - **MCP Schema-on-Error Hint (`hark_mcp.py` / `local_mcp`):** Whenever `local_mcp(action='call')` returns a validation/invalid-input error, automatically attach the target tool's cached `inputSchema` (required fields + types) in the error response so the model self-corrects on the very next retry without guessing.

3. **Tier 0 Read-Only Web + Live Logged-In Browser & Media Tab Control (`hark/tools/browser.py`, `hark_tools.py`):**
   - **Backend Dual-Driver (Live `bsk` First, Playwright Fallback — Aisha's call on default & parity):**
     - Set `DEFAULT_SETTINGS["browser_tools"] = True` statically (clean actionable error if neither `bsk` nor Playwright is available).
     - Detect `bsk` CLI (`shutil.which("bsk")`) and probe bridge liveness (briefly cached, fail-open).
     - When `bsk` is unavailable, `open`/`read`/`scroll`/`snapshot`/`click`/`fill` fall back cleanly to Playwright, while live-browser-only actions (`tabs`, `switch_tab`, `media_tab`) return a clear actionable error (`"Requires live browser bridge (bsk)"`) instead of building duplicate multi-tab DOM players in Playwright.
   - **New `browser` Actions:**
     - **Read-Only (Tier 0 Auto-Run — ZERO approval prompts):**
       - `tabs` — list open tabs (id, title, url, active, audible/media state)
       - `switch_tab` — focus an existing tab by id or title/domain match
       - `open` — navigate current/new tab (auto-normalizes `https://`)
       - `read` — extract clean readable text / article content from the active or specified tab (truncated cleanly via Trimtok or char budget)
       - `scroll` — scroll page `up`/`down`/`top`/`bottom`
       - `snapshot` — list interactive elements with refs
     - **Same-Tab Media Control (`media_tab` action on `browser`, Tier 1 Auto-Run):**
       - Targets the active or matching YouTube / YouTube Music / Spotify / HTML5 `<video>`/`<audio>` tab **without opening a new tab** (opens one only if no matching tab exists):
       - `play`, `pause`, `toggle`, `seek` (relative `+30` / `-15` seconds or absolute `MM:SS`), `next`, `previous`, `status` (title, currentTime/duration, paused), `list_tracks` (visible playlist/up-next/search items in that tab), `pick_track` (select item by index or title match in the same tab), `search_in_tab` (search inside the existing YouTube/Spotify tab instead of spawning a new tab).
     - **Smart Click / Fill Gating (`_browser_tier` — Aisha's call on ambiguous fallback):**
       - `click`: Inspect target control label + tag/role + deterministic keyword classifier (with optional cached `gemini-decision-1` check):
         - **Tier 0** for recognized benign read/navigation/media labels (article link, next chapter/page, tab, expand, play/pause, video tile) that do NOT match outbound/destructive/auth keywords.
         - **Tier 2 (Fail-Closed)** when label is empty/unlabeled (`""`, `"Control 0"` — preserving `test_browser.py` safety invariant), `gemini-decision-1` times out on an ambiguous label, or for form submits/posting/non-search fills.
         - **Tier 4 (Click-Only)** for delete, pay, checkout, purchase, send email/message, account/password/login changes.

---

### 5.3 Seamless Approval Loop, Event-to-Voice Bridge & Voice ↔ Dictate Continuity

1. **Fix Approval Blind Spot & Auto-Resume (`hark_api.py`, `src/standalone/js/main.js`, `src/engine/`):**
   - When `POST /api/plugins/hark/approvals/{id}` resolves an approval (via UI click OR voice):
     1. Backend stores the decision on `APPROVAL_QUEUE` AND — for standalone direct tool calls parked outside a mission — **automatically executes the parked handler** (or signals the waiting `MissionRunner` thread) and emits an `approval_resolved` + `tool_resumed` SSE event containing `{id, approved, tool, summary, result_preview}`.
     2. Frontend `main.js` stops treating `answerQueueApproval` as UI-only; the unified **SSE -> Voice Notice Bridge** receives `approval_resolved` / `tool_resumed` and calls `engine.injectNotice(...)` so the active Gemini Live call immediately knows the user approved/denied AND receives the actual execution outcome without the user saying *"กดแล้วนะ"*.

2. **Call-Scoped Click-Only Scoped Approval (`hark/core/approvals.py`, `hark/core/policy.py`):**
   - Add an in-memory `ApprovalScopeStore` bound to the **active voice call lifecycle** (automatically cleared on call end, manual revoke, or server restart — decided by user):
     - Approval actions support 3 decisions for **Tier 2–3**: `approve_once` (voice or UI click), `approve_scope` (**UI click-only**, `source="ui_click"`, e.g., `files:write:<project>`, `browser:interact:<domain>`, `shell:workspace`), and `deny`.
     - **Tier 4 (`click_only`)** NEVER allows `approve_scope` and NEVER accepts voice approval.
   - `ToolPipeline.execute()` checks `ApprovalScopeStore` before parking Tier 2–3 calls; matched scopes auto-run silently and log a brief audit note. Hook `POST /api/plugins/hark/approvals/scopes/clear` on voice call teardown in `src/engine/`.

3. **Unified Compact Floating Approval Mini-Pill (`src/standalone/`):**
   - Remove the 3 fragmented approval surfaces (top `tier4-banner`, center `studioApproval` card, duplicate queue actions) and replace with **ONE compact Floating Mini-Pill** anchored bottom-right (`position: fixed`, z-index above all 5 views — Studio, Dictate, Activity, Plugins, Settings) so it follows the user on every page without obscuring the main content.
   - Shows:
     - 1 short, human-readable line describing the exact action (e.g., `"แก้ hark_core.py บรรทัด 658"` or `"รัน pytest ใน hark"`), expandable to diff preview on click.
     - Compact labeled buttons with clear meaning: e.g., **ยืนยัน / Confirm**, **อนุญาตงานนี้ / Allow task** (Tier 2–3 only), **ยกเลิก / Deny** + subtle badge (`พูด "ยืนยัน"` for Tier 2–3, `🔒 กดเท่านั้น / Click only` for Tier 4).

4. **Unified Event-to-Voice Bridge & Announcement Policy (`main.js`, `src/engine/`):**
   - Route high-signal SSE events (`approval_pending`, `approval_resolved`, `mission_done`, `mission_failed`, `timer_fired`, `orb_drop_done`) into `engine` via a single quiet-turn notice queue:
     - **Silent UI-only:** intermediate progress ticks (20%, 60%) update only the compact progress pill.
     - **Gentle earcon + Mini-Pill + 1-sentence spoken notice on silence:** approval needed, mission finished/failed, timer fired — never interrupts while the user is actively speaking.

5. **Voice ↔ Dictate Auto Duck & Resume (`main.js`, `hark_api.py`):**
   - Track `state.liveAutoDuckedByDictate`: when `Alt+Shift+D` / `Alt+Shift+T` starts dictation while a voice call is live and unmuted, pause/mute live mic **without forcing `switchView('dictate')`**; the instant Dictate emits `done` or `error`, automatically unmute live mic back!
   - Expose the latest dictated text + active window + latest mission in a lightweight shared context hook so the user can dictate text and immediately tell `hark` by voice to refine or act on it.

6. **3-Lane Execution Routing, Real `MissionRunner` Function-Calling & Dead Hermes RPC Cleanup:**
   - **Real Multi-Step Tool-Calling in `MissionRunner` + `BrainClient` (decided by user):**
     - Pass active canonical `ToolRegistry` declarations into `brain.chat(..., tools=...)` from `MissionRunner._call_brain()` (`hark/agent/runner.py:345-347`).
     - Implement Gemini `functionDeclarations` + `functionCall` parsing + `functionResponse` turn history inside `BrainClient._chat_gemini()` (`hark/llm/brain.py:235-276`), matching the existing OpenAI-compat tool-call format so missions execute real multi-step tool loops on **both `openai_compat` (Codebuddy) and Gemini pool**.
   - **3-Lane Routing Architecture:**
     - **Lane 1 (<700ms):** inline sync tool reply in `03_tools.js`.
     - **Lane 2 (700ms–10s):** `03_tools.js` async `Promise.race` returns `{status: "working"}` + earcon, then delivers result via voice notice when ready.
     - **Lane 3 (multi-step / code+test / deep research):** prompt-driven routing where Gemini Live invokes `mission(action="start", goal=...)` directly into `MissionRunner`, keeping the voice turn unblocked and reporting progress/completion via the Unified Event-to-Voice Bridge.
   - **Retire Dead Hermes Hooks (`src/engine/` & `tests/engine.test.mjs`):** Remove dead `env.rpc('session.*')`, `list_threads`, `readThread`, `ask_hermes`, and `loadJournal` Hermes gateway blocks across `03_tools.js`, `04_link.js`, and `05_audio_store.js`, and migrate `tests/engine.test.mjs` to test the standalone engine cleanly.

---

### 5.4 Control Center Polish, TH/EN i18n & Observable Telemetry / Bench

1. **Calm Studio & Clean Settings (`src/standalone/`):**
   - Replace the 4 native `<select>` elements in `index.html:268-271` (`modelSelect`, `voiceSelect`, `personaSelect`, `orbSkinQuick`) with lightweight custom popover chips matching the Obsidian/Paper design system.
   - Fix enum mismatches in `settings.js:19` (remove invalid `direct`) and `settings.js:46-50` (align `PERSONA_AXES` strictly to `hark_core.py:207-210`: `cool/balanced/warm`, `gentle/candid/sharp`, `terse/natural/detailed`, `serious/subtle/playful`, plus add a test verifying frontend/backend enum parity!).
   - Split Settings into **Quick Everyday** (Persona, Language TH/EN, Voice, Brain, Permissions, Hotkeys) and **Advanced** (collapsed/tabbed: raw URLs, tuning thresholds, tier matrix, export/import).
   - Replace fake `Math.sin` waveform in `dictate.js:44-52` with real mic RMS level pushed via SSE `dictate` audio level frames (with gentle fallback bar when server RMS isn't streaming).

2. **TH / EN UI Switcher (`src/standalone/js/i18n.js`):**
   - Zero-bundler client-side i18n module supporting `"th"` and `"en"` (persisted in `localStorage` + `hark` setting `ui_language` default `"th"` or `"en"`).
   - Instant toggle button in the topbar/rail updates nav items, Studio labels, Dictate console, Settings headings, and the Floating Approval Mini-Pill text/buttons immediately without reloading.

3. **Runtime Tuning, Latency Telemetry & Routing Bench:**
   - Document & support `uvicorn` + `Pillow` in `requirements-standalone.txt` as recommended runtime extras for fast SSE concurrency and zero-spawn screen capture.
   - Add lightweight per-turn latency logging (`first_audio_ms`, `tool_wait_ms`, `dictate_ms`) to local JSONL + expose p50/p95 in `self_inspect`.
   - Build `bench/routing.py` (audio-faithful, decided by user): 30 realistic Thai + mixed-English voice utterances covering all canonical Wave 1 categories (files/workspace, web read, same-tab music control, desktop control, memory, background mission, self-inspection), pre-synthesized to 16 kHz PCM audio fixtures via local `edge-tts` and streamed into a headless **`gemini-4-live` WebSocket** session using the exact `build_setup()` payload — producing deterministic `accuracy %`, confusion matrix, and baseline vs. post-Wave-1 `bench/wave1-report.json` (`target >= 90%` overall accuracy).
   - Add WebSocket / MCP / audio-device drop auto-recovery hooks so transient disconnects reconnect cleanly without restarting the server.

---

## 6. Verification Gates (No Claim Without Proof)

Wave 1 is complete ONLY when all of the following pass with captured output:
1. `python scripts/test.py` (syntax + full pytest suite + Node engine tests) passes 100%.
2. **Zero-Drift Test:** verifies `build_system_instruction()` contains zero dead Hermes tools and matches active `tool_catalog()`, and `gemma-4-31b-it` is absent from all model ladders.
3. **Frontend/Backend Enum Parity Test:** verifies `settings.js` persona/brain enums match `hark_core.py`.
4. **Approval Loop, Scope & Mission Function-Calling Tests:** verifies UI click emits SSE notice to voice engine, auto-resumes parked execution, `approve_scope` (click-only) skips repeat prompts for Tier 2–3 and clears on call end, Tier 4 strictly rejects voice and scope approval (including perimeter `self_inspect` settings), and `MissionRunner` executes real multi-step tool calls on both `openai_compat` and Gemini `BrainClient` modes.
5. **Browser & Same-Tab Media Tests:** verifies URL auto-heal, Tier 0 classification for read/scroll/navigation links, Tier 4 lock for destructive clicks, and `bsk` live-tab driver unit + fail-open fallback tests.
6. **Dictate Auto Duck/Resume Test:** verifies live mic mutes on Dictate start and restores automatically on `done`/`error` without view hijack.
7. **Audio-Faithful Routing Benchmark (`bench/routing.py`):** measured baseline vs post-Wave-1 accuracy report saved to `bench/wave1-report.json` (run via headless `gemini-4-live` WebSocket + `edge-tts` PCM fixtures) showing >= 90% accuracy and >= 35% tool-schema token reduction.

---

## 7. What's Left to the Builder

- Exact CSS micro-layout/animations for the Floating Approval Mini-Pill and custom popover chips (keeping existing dark/light theme tokens in `src/standalone/app.css`).
- Exact `bsk` CLI subcommand invocation syntax (builder must inspect `bsk --help` / `browser-skill` docs before wiring).
- Internal helper module boundaries when refactoring `hark_tools.py` (2,545 lines) — builder may extract new browser/self-inspect helpers into `hark/tools/` cleanly while keeping `hark_tools.py` imports intact.
- Exact Thai/English copy wording for every i18n key beyond the core labels specified above.
- Whether `uvicorn`/`Pillow` are installed into the local Python environment via user confirmation or documented as optional extras.
