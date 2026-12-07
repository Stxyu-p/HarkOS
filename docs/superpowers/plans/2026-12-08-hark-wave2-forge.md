# Hark Wave 2 Implementation Plan — Unified Reusable Forge, Smart Routing & Wave 1 Polish

**Goal:** Deliver Wave 1 review polish (P1–P8) plus Hark Wave 2 — Unified Reusable Forge (`<hark_user_root>/forge/`), 6 pure CSS+SVG Starter Widgets, CSS-safe `bsk` Adapters, fail-closed Tier-4 Python Script Sandbox, Watch & Learn v1, `SmartRouter` (`gemini-decision-1`), `Deep Think` live voice switching, App-Aware Manifest, and Forge Workshop + Sandboxed Widget Card UI.

**Spec:** `docs/superpowers/specs/2026-12-08-hark-wave2-forge-design.md`  
**Branch:** `master` (explicit user consent carried forward)  
**Baseline:** `d241391` (`python scripts/test.py` -> 3/3 gates: 395 Python, 86 Node engine, 2 task queue)

---

## Global Constraints & Review Focus

- **Model Hygiene:** `gemma-4-31b-it` MUST NEVER appear in `ForgeEvolver`, `SmartRouter`, or any ladder (enforced via `ValueError`/fallback, never `assert`).
- **Live Catalog Budget:** Exactly **19 visible tools** (15 core incl. `forge` + 4 call controls), `<= 9,000` schema chars (`>= 43%` reduction vs 15,974 baseline). `forge.params` declared as `STRING` (JSON object string) for Gemini Live wire compatibility.
- **Manifest Ceiling:** Keep `MAX_MANIFEST_CHARS = 880` (`hark/tools/self_inspect.py`).

### Review Focus (Every Item Pinned by Automated Tests)
1. **Fail-Closed Script Sandbox:** `validate_script_ast` rejects `open()`, `getattr`, `().__class__.__mro__`, `importlib`, `urllib.request`, and all `__*` dunders; isolated `Popen(-I)` strips secret env vars, caps stdout at `<= 64 KB`, enforces `<= 15s` timeout, and `script` create/update/merge strictly requires **Tier 4 click-only approval**.
2. **Widget XSS/CSP & Zero Live Token Leak:** `validate_widget_html` rejects `<script`, `http://`, `//`, `on*=`, `url(`, `sendBeacon`, and HTML-escapes all JSON-bound values; `widget_card.js` renders in `<iframe sandbox="" referrerpolicy="no-referrer">` with `default-src 'none'` CSP `<meta>`; `forge` tool return value contains NO raw HTML (emitted exclusively on `PROGRESS_BUS`).
3. **Routine Allowlist, Nested Secret Scan & Non-Escalation:** `_scan_args_for_secrets` catches `.env` inside nested `dict` / decoded JSON `params`; routines reject `forge`/`self_inspect`/`evolve`/`mission`/legacy tools; approval on outer routine never elevates a step beyond `outer_approved_tier` or bypasses Tier 4 `ui_click`.
4. **Adapter Selector Safety:** `BskLiveDriver` validates CSS selectors and passes them strictly via `json.dumps(js_payload)` (never interpolated into JS); `url_patterns` changes require Tier 2.
5. **Scope-Key & SmartRouter Fail-Closed Guarantees:** Unknown browser domain (`scope_key == ""`) forbids `scope_grant` in `hark_api.py` (HTTP 400 / `PermissionError`, never `"browser:tier2"`); `SmartRouter.classify_browser_click()` preserves Tiers `0 | 2 | 3 | 4`, never downgrades Tier 3/4, stays within `<= 1.8s` wall-clock budget, and fails closed to Tier 2.

---

## Tasks

### Task 1: Wave 1 Polish Bundle (P1–P8)
- **Files:** `hark_tools.py`, `hark/tools/registry.py`, `hark_api.py`, `hark_mcp.py`, `hark/agent/dictate_live.py`, `hark/tools/bsk_driver.py`, `hark_core.py`, `hark/tools/self_inspect.py`, `src/standalone/app.css`, `src/standalone/js/approval_pill.js`, `src/standalone/js/chrome.js`, `src/standalone/js/views/studio.js`, `src/standalone/js/main.js`.
- **Tests:** `tests/test_wave2_polish.py` + `python scripts/test.py`.

### Task 2: Unified Forge Store, 6 Starter Widgets, In-Memory Router & CSS-Safe Adapters
- **Files:** Create `hark/forge/__init__.py`, `hark/forge/store.py`, `hark/forge/widgets.py`, `hark/forge/router.py`; modify `hark/tools/bsk_driver.py`.
- **Tests:** `tests/test_wave2_forge_store.py`.

### Task 3: Fail-Closed Script Sandbox, Routine Executor, Forge Evolver & `forge` Tool (#19)
- **Files:** Create `hark/forge/sandbox.py`, `hark/forge/evolver.py`; modify `hark_tools.py`, `tests/test_wave1_tools_heal.py`.
- **Tests:** `tests/test_wave2_forge_store.py` (expanded) + `tests/test_wave1_tools_heal.py`.

### Task 4: Watch & Learn v1
- **Files:** Create `hark/forge/watcher.py`; modify `hark_tools.py`.
- **Tests:** `tests/test_wave2_watch_learn.py`.

### Task 5: SmartRouter (`gemini-decision-1`), Deep Think Voice (`switchModel`) & App-Aware Manifest
- **Files:** Create `hark/llm/router.py`; modify `hark_core.py`, `hark_tools.py`, `hark/tools/self_inspect.py`, `src/engine/01_utils.js`, `src/engine/04_link.js`, `src/engine/05_audio_store.js`, `tests/engine.test.mjs`.
- **Tests:** `tests/test_wave2_smart_router.py` + `tests/test_browser.py` + `tests/test_core.py` + `node tests/engine.test.mjs`.

### Task 6: Hardened Forge REST API, Sandboxed Widget Card & Forge Workshop UI
- **Files:** Modify `hark_api.py`, `src/standalone/index.html`, `src/standalone/app.css`, `src/standalone/js/api.js`, `src/standalone/js/main.js`, `src/standalone/js/views/studio.js`, `src/standalone/js/views/plugins.js`, `src/standalone/js/views/settings.js`, `src/standalone/js/i18n.js`; create `src/standalone/js/widget_card.js`.
- **Tests:** `tests/test_wave2_api_ui.py` + `node --check`.

### Task 7: Live 30-Prompt Benchmark, Fresh Whole-Branch Code Review & Final Verification
- Run `python scripts/test.py` (`3/3 gates`) + out-of-root pytest (`$env:TEMP`).
- Run `python bench/routing.py --out bench/wave2-report.json` (`>= 90%` accuracy).
- Run ONE fresh whole-branch code reviewer (`pro`), fix all Critical/Important findings in one TDD pass, re-verify `3/3 gates`, clean SDD ledger, and report.
