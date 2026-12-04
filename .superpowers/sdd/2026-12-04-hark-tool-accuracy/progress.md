# SDD ledger — plan: C:\Users\gugmn\Workspace\docs\superpowers\plans\2026-12-04-hark-tool-accuracy.md

Executor: inline (executing-plans), no implementer subagents. Spec: C:\Users\gugmn\Workspace\hark-design.md (read).

Pre-flight: Tasks 1→7 share `glive_core.py`; T7 consumes `create_session()` return shape (T2-T6 do not touch it) — no conflict found. T3/T4/T5 all edit `tool_catalog()`/`_POLICY` in the same file but different regions; sequential, no interface conflict.

Task 1: Ruling: plan Step 5b claims "JS ไม่ต้องแก้" — false. `src/desktop.js:29` and `src/dashboard.js:20` hardcode `gemini-live`. Changed both (+ palette id, event source, register name) and rebuilt bundles. Cost if wrong: bundles regenerate deterministically from src; `build.py --check` proves freshness.
Task 1: complete (commits 711d791, tests: pytest tests/ → 63 failed, 60 passed, 4 skipped [=plan baseline]; node tests/engine.test.mjs → 39 passed; python scripts/build.py --check → fresh)
## Reorder (พี่โชค, 2026-12-04)
1) ตัดการ hardcode ก่อน · 2) native ก่อน · 3) ใช้ทาง native ที่มีอยู่แล้ว ไม่ประดิษฐ์ใหม่
⇒ ลำดับใหม่: T1 → (de-hardcode) → T7 (native cwd) → T2 (bench) → T3-T6 → T8

De-hardcode: complete (commits df59511, tests: node tests/engine.test.mjs → 41 passed; python scripts/build.py --check → fresh; pytest tests/ → 63 failed, 64 passed, 4 skipped [baseline failures unchanged])
De-hardcode: Ruling: plan Step 5b said JS needs no change — false (`src/desktop.js` PLUGIN_ID/ROUTE, `src/dashboard.js` PLUGIN_API/register were hardcoded). Id now flows plugin.yaml → build.py injection + glive_core._manifest_id(). Cost if wrong: build --check fails loudly.
De-hardcode: Ruling: 4 upstream tests hardcoded `plugins.entries.gemini-live` in their config fixtures and silently stopped exercising settings after the rename (3 new failures) — switched them to `core.PLUGIN_ID`. Cost if wrong: none; they now follow the manifest.

Task 7: complete (native cwd, commits df59511, tests: pytest -k project_root → 2 passed; node tests/engine.test.mjs → 41 passed)
Task 7: Ruling: engine sends `{cwd, cwd_explicit: true}` not just `{cwd}` — SessionCreateParams documents cwd_explicit as the provenance flag for a deliberate workspace pick. Cost if wrong: a named profile's terminal.cwd stops yielding to ours.
Task 7: Ruling: `project_root` is a setting (empty = today's behaviour) rather than auto-derived from the focused chat — `focus()` exposes only sessionId and no native RPC returns a session's cwd. Cost if wrong: the user sets the folder once; the alternative needs an SDK change.

Native integration (§8.3 result binding): verified sound, no code change — `startTracking()` guards on `event.session_id === d.sessionId` and `d.id === delegation.id` (src/engine.js:1880-1883), and `ask_hermes` refuses a second job while one runs (`status: 'busy'`, src/engine.js:2212-2223). Covered by the existing test `a second ask_hermes never interrupts the running job` (tests/engine.test.mjs:429). Design doc §8.3 corrected: my earlier claim that updates cross threads was wrong.
Native registration: verified — `hermes plugins doctor hark` → runtime discovery/manifest/import/registration OK; `hermes plugins list` shows hark with source `git`; `hermes config set plugins.entries.hark.settings.*` then `load_settings()` returns model gemini-4-live + the Thai instruction, proving the manifest-derived id reads the right config entry.
Task 2: BLOCKED on the real baseline — Live API answers 1011 "You exceeded your current quota" for every case (mint OK, setup closes on quota). REST `generateContent` with `gemini-3.5-flash` works on the same key and returns correct tool calls — the proxy plan §9b already sanctions.
Task 2: Ruling: add `--mode rest` to bench/routing.py, record the baseline from it, label it a proxy in bench/README.md, re-measure on Live when quota returns. Cost if wrong: proxy numbers differ from the realtime model; the before/after delta on the same proxy still shows whether the policy change helped.

