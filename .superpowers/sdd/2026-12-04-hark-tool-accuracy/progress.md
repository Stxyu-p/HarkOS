# SDD ledger — plan: C:\Users\gugmn\Workspace\docs\superpowers\plans\2026-12-04-hark-tool-accuracy.md

Executor: inline (executing-plans), no implementer subagents. Spec: C:\Users\gugmn\Workspace\hark-design.md (read).

Pre-flight: Tasks 1→7 share `glive_core.py`; T7 consumes `create_session()` return shape (T2-T6 do not touch it) — no conflict found. T3/T4/T5 all edit `tool_catalog()`/`_POLICY` in the same file but different regions; sequential, no interface conflict.

Task 1: Ruling: plan Step 5b claims "JS ไม่ต้องแก้" — false. `src/desktop.js:29` and `src/dashboard.js:20` hardcode `gemini-live`. Changed both (+ palette id, event source, register name) and rebuilt bundles. Cost if wrong: bundles regenerate deterministically from src; `build.py --check` proves freshness.
Task 1: complete (commits 711d791, tests: pytest tests/ → 63 failed, 60 passed, 4 skipped [=plan baseline]; node tests/engine.test.mjs → 39 passed; python scripts/build.py --check → fresh)
