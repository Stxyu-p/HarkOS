# hark — voice-agent teardown, 2026-12-05

Competitive teardown of hark against the realtime voice-agent market. Every row is either
**code-verified** (file:line in this repo), **measured** (we ran it), or **claimed** (vendor
documentation, dated). No row is an opinion.

## 1. Category, buyer, moment of choice

hark is not a call-centre bot and not a voice SDK. It is the **voice front-end of an agent that
has hands**: a live call that can hand real work to Hermes, keep working while the user talks,
and come back with the result.

> We compete with *the voice mode of a general assistant* (ChatGPT voice, Gemini Live in AI Studio,
> Copilot Voice) for the attention of one power user at their desk, at the moment they would rather
> say the task than type it.

That buyer does not compare per-minute pricing. They compare **"did the thing actually get done"**.

## 2. Evidence rules used here

| Grade | Meaning | Example |
|---|---|---|
| code | true in this repo, cited by file:line | `runTool` awaits the tool before replying (engine.js:965-999) |
| measured | we ran it and have a number | memcore recall 0.5 s warm (2026-12-05) |
| claimed | vendor documentation, dated | OpenAI: long-running tool calls no longer disrupt the session |

A teardown row that is `claimed` on their side and `code` on ours is still fair: we are stating what
we know, not scoring ourselves.

## 3. Matrix

| Dimension | hark | OpenAI Realtime (gpt-realtime, GA) | ElevenLabs Agents | LiveKit Agents | Vapi / Retell |
|---|---|---|---|---|---|
| Barge-in | code: `content.interrupted` → `flushPlayback` | claimed: native | claimed: configurable in conversation flow | claimed: interruption modes | claimed |
| Turn-taking | code: 3 presets, silence 350/900 ms | claimed: server VAD, tunable | claimed: turn-taking + timeout settings | claimed: endpointing, VAD thresholds, audio-based turn detector, adaptive | claimed |
| Slow tool call | **code: blocks the turn** (reply sent only after the tool returns) | claimed: does not disrupt the session (GA) | claimed: tools + tool-call sounds | claimed: async | claimed |
| Long-running work | **code: delegation, progress, partial preview, concurrent jobs** | none (tools only) | none | must be built | must be built |
| Memory | measured: memcore 0.5 s warm, provider switchable | none built in | claimed: knowledge base (RAG) | bring your own | bring your own |
| Call continuity | code: resume handle → carry_over fallback; transcript kept | claimed: context controls; rotate 8–12 turns | — | — | — |
| Noise / echo | code: browser flags only (`noiseSuppression`, `echoCancellation`) | — | — | claimed: Krisp / ai-coustics | claimed: telephony-grade |
| Image / screen | **none** (audio-only) | claimed: image input | — | — | — |
| Telephony (SIP) | **none** | claimed: SIP at GA | claimed: inbound/outbound | claimed | claimed: core product |
| Latency metrics | **none** (0 hits for latency in engine/core/api) | claimed: session reliability guidance | claimed: analytics | claimed: metrics | claimed |
| Self-host / privacy | **full** (own key, no middle service) | no | no | open source | no |

## 4. Deep dive per rival

### 4.1 OpenAI Realtime (the incumbent)

**Where they are better (claimed).** GA added exactly the thing hark lacks: *long-running function
calls no longer disrupt the session* — the model keeps talking while a slow tool resolves. Also
remote MCP, image input, SIP calling, reusable prompts, and an explicit "measure session
reliability separately from task scores" recommendation.
Sources: developers.openai.com/api/docs/guides/realtime · openai.com/index/introducing-gpt-realtime

**Where we are better (code).** They have no concept of work that outlives a turn: no delegation,
no progress narration, no partial preview, no second job on another chat. hark does all four
(`harkTools`, `startTracking`, `noteProgress`, `notePartial`, `state.jobs`). Their memory is "bring
your own context"; ours is a real store at 0.5 s.

**Steal now.** Async tool replies: a tool that will take longer than ~800 ms should answer
`{status:'working'}` at once and send the result later as a notice, instead of holding the turn.

**Trap.** Do not copy "rotate the session every 8–12 turns and reseed a summary" as a *default*.
That is their mitigation for context drift in a stateless API; hark already rotates on `goAway` and
keeps a transcript. Copy the summariser, not the rotation cadence.

### 4.2 ElevenLabs Agents (the productised voice agent)

**Where they are better (claimed).** Conversation flow as a first-class object (turn-taking,
interruptions, timeouts), a knowledge base with RAG, and — the sharp idea — **tool-call sounds**:
ambient audio while a tool runs. That is a perceived-latency trick, not a latency fix.
Sources: elevenlabs.io/docs/eleven-agents/overview · /customization/tools

**Where we are better (code).** Their agent is a scripted conversation with tools; ours is a
general agent with a tool surface of 19 and real long-running work. Our approval path is a real
safety gate (voice/AirPods/buttons, answered once, only by the user).

**Steal now.** The earcon. 80 ms tone when a tool starts, different pitch on refusal. Ten lines in
`harkAudio`, and the "it is thinking" gap stops feeling like a stall.

**Trap.** Do not build a knowledge-base/RAG layer inside hark. memcore already answers in 0.5 s and
is governed (scope, lifecycle, verification). A second index would be a second truth.

### 4.3 LiveKit Agents (the framework)

**Where they are better (claimed).** The most serious turn-taking stack in the market: endpointing
delays, interruption modes, VAD thresholds, an audio-based turn detector, adaptive interruption,
and real noise cancellation (Krisp / ai-coustics). Their docs are also honest that WebRTC echo
cancellation is client-side only.
Sources: docs.livekit.io/agents/logic/turns/ · livekit.com/blog/noise-cancellation

**Where we are better (code).** No framework tax: one file, one runtime, no SFU, no media server.
And the agent behind the voice is a full Hermes with skills, memory and approvals — LiveKit gives
you the pipe, not the hands.

**Steal now.** Use the `noiseFloor` we already compute (`harkAudio`) to adapt endpointing: when the
room is noisy, extend the silence window instead of guessing one preset. Zero new dependency.

**Trap.** Do not adopt an SFU/WebRTC stack for a desktop app. It buys multi-party and telephony,
which is a different product, at the cost of the whole deployment story.

### 4.4 Vapi / Retell (fast and cheap)

**Where they are better (claimed).** Time to ship and telephony bundled, priced per minute.
**Where we are better (code).** No per-minute fee, no middle service, the key never leaves the
process, and the agent is yours. **Steal now.** Their monitoring vocabulary (per-turn latency p50/p95,
drop rate, cost per session) — as metrics, not as a service. **Trap.** Do not chase their buyer:
inbound call handling is a different job with different acceptance tests.

### 4.5 Hume (adjacent, noted once)

Claimed: an empathic eLLM that reads tone and adapts delivery. Interesting for persona work, but
one source reports the EVI API being wound down — treat as unverified and do not plan on it.

## 5. Steal list, ranked by impact ÷ cost

| # | Item | Source | Smallest change | Cost | Test that fails today |
|---|---|---|---|---|---|
| 1 | Per-turn latency telemetry (`first_audio_ms`, `turn_ms`, `tool_wait_ms`) | OpenAI / LiveKit practice | `harkLink` timestamps → `harkEvent` → `/log` | S | `events.jsonl` has a `turn.end` row with a number |
| 2 | Earcon on tool start / refusal | ElevenLabs | oscillator in `harkAudio`, called from `runTool` | XS | a tone node is created when a tool starts |
| 3 | Noise-adaptive endpointing from `noiseFloor` | LiveKit | extend `_activity_detection` input with measured floor | S | a noisy floor yields a longer silence window |
| 4 | Async tool reply for slow tools | OpenAI GA | `runTool` returns `working` + later notice | M | a 2 s tool no longer delays `toolResponse` |
| 5 | Rolling summary for `carryOver` | OpenAI guidance | summarise the tail before seeding a new session | M | a 40-turn call seeds ≤ 8 lines |
| 6 | Real-call eval set (10 Thai phrases) | OpenAI "session reliability" | `bench/` script + scorecard fields | M | score prints accuracy + latency + drop rate |

## 6. Plan

**Status 2026-12-05: Phase 1 landed** (`71f8b0c` — `turn.end` telemetry, tool earcon, noise-adaptive endpointing; gate 3/3, python 42 passed/105 skipped, node 55 passed). No real-call numbers yet: the bench baseline is still empty (key out of quota, verified 2026-12-05).

**Phase 1 — see the machine (S).** Items 1–3. Acceptance: one real call produces a `turn.end`
event per turn with `first_audio_ms` and `tool_wait_ms`; a tool start is audible; endpointing
follows the measured noise floor. No behaviour change otherwise.

**Phase 2 — stop the stall (M).** Item 4. Acceptance: a tool that takes 2 s replies `working`
immediately, the voice says so, and the result arrives as a notice; the existing tool tests stay
green plus one new one.

**Phase 3 — survive length (M).** Items 5–6. Acceptance: a 40-turn call seeds a summary of ≤ 8
lines instead of 24 raw turns; the eval script prints accuracy, p50 latency and drops per call.

## 7. Not now

| Item | Why not |
|---|---|
| SIP / telephony | Different product and buyer; needs a media stack we deliberately do not run |
| Knowledge-base RAG | memcore is faster and governed; a second index is a second truth |
| SFU / multi-party | No user need; large deployment cost |
| Emotion detection | Unproven vendor viability; not the differentiator |
| Session rotation cadence | hark rotates on goAway and keeps the transcript; only the summariser is worth copying |

## 8. What we still cannot say

- Our first-audio latency: unmeasured (that is item 1).
- Our turn-detection quality in a noisy Thai room: unmeasured (items 3 and 6).
- Whether a 30-minute call stays coherent: untested (item 5).

Until those three have numbers, every comparison above stays "claimed vs code", and the verdict is
**defend the moat, close the table stakes** — not "we are better".


---

## 9. Open-Source Personal-Agent Teardown, 2026-12-06 (Standalone + Tool Upgrades)

Follow-up teardown of four open-source standalone personal-agent / desktop-control projects against
`hark` (now at modular backend + 10-key rotating pool + 4 universal desktop tools). Focus: what to
steal to make `hark` **run lightweight standalone** (no heavy Hermes Desktop required for everyday
use) while keeping a **native Hermes bridge** when heavy multi-step agent power is needed.

### 9.1 Comparison Matrix

| Project | Core Strength (verified via repo/docs) | What to Steal for `hark` | Trap to Avoid |
|---|---|---|---|
| **OpenJarvis** (`open-jarvis/openjarvis`) | Local-first 5-primitive stack (`Intelligence / Engine / Agents / Tools+Memory / Learning`), `jarvis serve` + lightweight browser/Tauri tray UI, hardware-aware presets, fast local TTS (Kokoro/Piper/Edge-TTS) | 1. **`hark serve` standalone local server + tray/browser shell** (~50 MB RAM, no Hermes needed).<br>2. **Local TTS offload for `read_aloud`** (Edge-TTS / Kokoro) so reading long novels does not burn Gemini Live's 65K TPM. | Do not bundle local LLM runtimes (Ollama/vLLM) inside `hark` — defeats lightweight desktop footprint. |
| **Open Interpreter** (`openinterpreter/openinterpreter`) | OS Mode (visual UI + accessibility-tree desktop control), granular sandbox profiles (`read-only` / `workspace-write` / `full`), JSON-RPC/WS `app-server` daemon | 1. **Windows UI Automation / Accessibility Tree sensing** in `desktop_context` (read button/text structure without taking a screenshot).<br>2. **Daemon architecture**: one lightweight local server serving Browser, Tray, CLI, and Hermes Desktop alike. | Do not rewrite core in Rust; Python + zero-bundler JS stays fast to iterate. |
| **LobeHub** (`lobehub/lobehub`) | First-class MCP client (stdio + SSE) with structured tool returns & vision ingestion, plugin gateway/manifest ecosystem, cross-platform desktop + PWA | 1. **Direct local MCP client in standalone mode** so `hark` can call local MCP servers (`memcore`, `obsidian`, `filesystem`, etc.) without Hermes running.<br>2. **Structured rich returns** (text + optional image/preview) from tools. | Do not adopt Next.js + Postgres + Redis + S3 stack — heavier than Hermes itself. |
| **Leon AI** (`leon-ai/leon`) | Fully self-hosted standalone assistant, 3 execution modes (**Controlled** deterministic skills / **Smart** / **Agent** `SKILL.md`), offline **wake-word / hotword** trigger | 1. **Global Push-to-Talk / Wake-Word trigger** on Windows so `hark` works hands-free from any app without keeping the UI open.<br>2. **Deterministic fast-path tools** (<100ms) vs agent escalation (matches our 3-tier autonomy). | Do not build a separate legacy NLU/intent-classifier pipeline — Gemini Live handles natural Thai natively. |

### 9.2 Dual-Mode Architecture: Standalone-First + Native Hermes Bridge

Today `hark` is hard-coupled to Hermes in 4 places (`_home()`, `load_settings()`/`save_settings()`,
`resolve_api_key()`, and `env.rpc(...)` for delegation). Decoupling them into a thin `hark_host.py`
adapter unlocks both worlds with minimal code:

1. **Standalone Mode (`python hark_serve.py` → `http://127.0.0.1:7865`)**
   - Settings stored in `~/.hark/config.json`; API keys come straight from `hark_pool.py` (`~/.config/gemini-api/keys.json` 10-key pool).
   - Memory reads/writes directly via `memcore` CLI (no Hermes process required).
   - Full Universal Desktop Suite works out of the box (`desktop_open`, `read_aloud`, `desktop_context`, `ask_web`, `media_control`, `set_timer`, `look`, `read_file`, `grep_project`, `edit_line`, `undo_edit`).
   - Serves the existing `dashboard/dist/` UI directly via FastAPI + `uvicorn` (~50 MB RAM).
2. **Native Hermes Bridge (auto-detected when Hermes is running or loaded as a plugin)**
   - Automatically attaches `ask_hermes`, `check_hermes`, `cancel_hermes`, `list_threads`, `read_thread`, `message_thread`, `stop_thread`, `list_subagents`, `steer_subagent`, `mcp_tools`, and `phone_tools`.
   - When Hermes is offline, those tools are cleanly omitted from `tool_catalog()` instead of failing — zero friction, zero heavy startup.

### 9.3 Ranked Upgrade Roadmap (Steal List v2)

| Priority | Upgrade | Inspired By | Cost | Why It Matters |
|---|---|---|---|---|
| **P0** | **`hark_host.py` + `hark_serve.py` (Standalone Mode + Native Hermes Bridge)** | OpenJarvis + Leon | M | Use `hark` daily at ~50 MB RAM without launching Hermes Desktop; auto-bridge Hermes when needed. |
| **P1** | **Global Hotkey / System Tray (`Alt+Space` talk from any window)** | Leon + OpenJarvis | S | True hands-free desktop secretary without switching to a browser tab. |
| **P2** | **Accessibility-Tree UI reading in `desktop_context`** | Open Interpreter | M | Read active app controls/text deterministically in <20ms instead of burning vision tokens with `look`. |
| **P3** | **Standalone Local MCP Client (stdio)** | LobeHub | M | Plug Obsidian, GitHub, filesystem, or custom MCP servers directly into standalone `hark`. |
| **P4** | **Local TTS offload for long `read_aloud` sessions (Edge-TTS / Kokoro)** | OpenJarvis | M | Read entire novel chapters without hitting Gemini Live's 65K TPM ceiling. |
