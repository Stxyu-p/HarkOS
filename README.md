<div align="center">

# hark

**Full-duplex Gemini Live voice secretary & real-time Windows dictation — 100% Standalone.**

Talk naturally, interrupt anytime, dictate/translate across any Windows app with a floating HUD, see your screen on demand, launch desktop apps, read articles aloud, and automate local tools without ever breaking flow.

[![Version](https://img.shields.io/badge/version-2.4.0-111216?style=flat-square)](hark_core.py)
[![Default Model](https://img.shields.io/badge/default%20model-gemini--4--live-3dd68c?style=flat-square&labelColor=111216)](hark_core.py)
[![Mode](https://img.shields.io/badge/mode-Pure%20Standalone-6cb4ff?style=flat-square&labelColor=111216)](#quick-start)
[![Zero Bundler](https://img.shields.io/badge/frontend-Zero--Bundler%20JS-f0b44c?style=flat-square&labelColor=111216)](src/standalone)
[![License: MIT](https://img.shields.io/badge/license-MIT-9ba3b2?style=flat-square&labelColor=111216)](#license)

<br />

<img src="docs/preview-studio.png" alt="hark Production Standalone Web App — Studio View" width="100%" />

</div>

---

## Why hark?

Most voice assistants trap you in one of two bad extremes: a dumb chat bubble that can't touch your computer, or a heavy wrapper that stalls 10 seconds before saying hello.

**hark** splits the problem cleanly:
- **Sub-second full-duplex voice** over Google's **Gemini 4 Live** WebSocket (`gemini-4-live` default), with instant barge-in and live 3D particle Orb feedback.
- **Real-time Streaming Dictate & Live Translation** (`Alt+Shift+D` via `gemini-3.5-transcribe-live` / `Alt+Shift+T` via `gemini-4-live-translate`) with a non-activating Windows Floating Pill HUD (`hark/dictate_hud.py`) and cursor auto-paste (`Ctrl+V` / `Ctrl+Shift+V`).
- **Hands-free local execution** for everyday desktop tasks — opening apps/URLs, controlling media, reading novels/PDFs/clipboard aloud (`edge-tts` local offload), inspecting active windows & UI Automation trees, lazy on-demand screenshots, timers, grounded web search, and local stdio MCP servers.
- **Zero-dependency Standalone Web App** that runs out of the box with standard Python (`python hark_serve.py --open`) and optional FastAPI/Uvicorn or built-in `ThreadingHTTPServer`.
- **10-Key Auto-Rotating Free-Tier Pool & Model Registry** (`hark/llm/pool.py`, `hark/llm/models.py`) that tracks daily quota usage, routes each subsystem to its optimal model ladder, and rotates keys automatically on HTTP `429` or socket failures.

---

## Architecture

```mermaid
flowchart LR
    subgraph UI["Surfaces (Zero-Bundler)"]
        SA["Standalone Web App\n3-Zone Shell + Ctrl+K\nsrc/standalone/*"]
        HUD["Floating Dictate HUD & Orb\nWS_EX_NOACTIVATE Pill\nhark/dictate_hud.py · hark/overlay.py"]
        HK["Windows Global Hotkeys\nAlt+Shift+H/M/D/T/O/A\nhark_hotkey.py"]
    end

    subgraph API["Shared REST + CommandBus (/api/plugins/hark/*)"]
        SRV["hark_serve.py (FastAPI / stdlib)\nhark_api.py"]
    end

    subgraph CORE["hark Core & Subsystems"]
        HC["hark_core.py · hark_host.py\nSettings · Ephemeral Tokens · Policy"]
        POOL["hark/llm/pool.py · models.py\n10-Key Rotating Pool + Quota Ledger"]
        DIC["hark/agent/dictate_live.py · dictate.py\nWin32 PCM Streamer · Dictionary · Auto-Paste"]
        TOOLS["hark_tools.py · hark_mcp.py\nDesktop · Vision · UI Tree · Reader\nLocal TTS · Web · Timers · Local MCP"]
        FILES["hark_files.py · hark_shell.py\nGuarded Edits · Read-Only Sandbox"]
        MEM["hark_memory.py · hark/agent/continuity.py\nMemory + Cross-Call Continuity"]
    end

    subgraph EXT["Gemini Endpoints"]
        GL["Gemini 4 Live API\nVoice Assistant + Live Translate + Live STT"]
        GEN["Gemini Workhorse Endpoints\ngenerateContent · decisions · embeddings"]
    end

    SA & HUD & HK --> SRV
    SA -. "Locked Ephemeral Token" .-> GL
    DIC -. "16 kHz PCM Stream + Pool Rotation" .-> GL
    SRV --> HC
    HC --> POOL & DIC & TOOLS & FILES & MEM
    POOL --> GEN
```

---

## Quick Start

Runs directly with Python (FastAPI/Uvicorn when installed, or built-in stdlib `ThreadingHTTPServer` fallback).

```bash
# Clone the repo
git clone https://github.com/Stxyu-p/hark.git
cd hark

# Provide a Gemini API key (or a 10-key pool in your HARK user-data directory; see docs/USER_DATA_PATHS.md)
export GEMINI_LIVE_API_KEY="your-key-here"   # Windows PowerShell: $env:GEMINI_LIVE_API_KEY="your-key"

# Launch the Production Web App & open in your browser
python hark_serve.py --open
```

- Opens at **`http://127.0.0.1:7865`** (customize with `--port 8765`, or `--dictate-only` for Dictate-first mode).
- Standalone settings, key pool, dictionary, continuity digests, and local stdio MCP definitions persist in HARK's OS-native per-user data directory; see [docs/USER_DATA_PATHS.md](docs/USER_DATA_PATHS.md). Set `HARK_HOME` to override it.
- **Windows Global Hotkeys** register automatically on startup (disable with `--no-hotkey`):
  - `Alt+Shift+H` — Start / End voice call from any app
  - `Alt+Shift+M` — Toggle mic mute during a call
  - `Alt+Shift+D` — Start / Stop Smart Dictation (real-time streaming STT + cursor auto-paste)
  - `Alt+Shift+T` — Start / Stop Live Translate (`gemini-4-live-translate` → crisp English at cursor)
  - `Alt+Shift+O` — Toggle Floating Desktop Orb
  - `Alt+Shift+A` — Point & Ask (800×600 crop around cursor)

---

## Production Standalone Web App

Designed as a clean, distraction-free instrument inspired by **Linear × ElevenLabs** (Obsidian Graphite dark theme & Crisp Studio Paper light theme):

| Feature | Details |
|---|---|
| **2-Mode Workspace Switch** | Switch cleanly between **Assistant** (Voice Studio) and **Dictate** workspace without mic contention. |
| **Voice Studio** | Centered interactive 3D particle Orb (click to start/mute), 16-bar live audio meter, live 2-line subtitle, collapsible **Transcript Drawer** (Focus Mode), interactive capability pills, and **Floating Bottom Dock**. |
| **Live Dictate & HUD** | Non-activating floating Windows pill with acoustic waveform bars, confirmed + interim streaming words, Thai/English dictionary normalization, and mode switcher (`smart`, `verbatim`, `translate_en`, `rewrite`). |
| **`Ctrl+K` Command Palette** | Instant keyboard control for call actions, Dictate modes, view jumps, Focus Mode, Light/Dark theme, capability toggles, presets, and persona switching. |
| **Tools, MCP & Quota Hub** | Live key pool health (`N/N ready`), local stdio MCP servers (`mcp.json`), per-model quota & usage ledger (`/api/plugins/hark/models`), and 8 capability cards. |
| **Linear-Style Settings** | 3 one-click configuration presets (**Hands-Free Secretary**, **Coding Partner**, **Private Voice Chat**), 7 categories, live hotkey recorder, and **Custom Persona Studio**. |

---

## Capabilities & Tool Matrix

| Category | Tools | What It Does |
|---|---|---|
| **Desktop & Media** | `desktop_open`, `media_control` | Open apps, URLs, or YouTube/Spotify searches directly; play/pause, skip tracks, and adjust system volume. |
| **Universal Reader & TTS** | `read_aloud` | Read novels, local files, web articles, or clipboard aloud passage-by-passage with persistent bookmarks. Supports `speak="local"` to offload long passages to local **`edge-tts` + `mpv`/`ffplay`**. |
| **Smart Lazy Vision & UI Tree** | `look`, `desktop_context` | `screen_look` is **on by default**. Captures one compressed JPEG (`PIL.ImageGrab` → `ffmpeg gdigrab`, zero AMSI triggers) only when visual context is genuinely needed. `desktop_context(what='window'\|'clipboard'\|'ui')` inspects active windows, clipboard, and Windows UI Automation cleanly first. |
| **Web Search & Page Q&A** | `ask_web` | Fast grounded web search and URL summarization routed through the 10-key pool (`gemini-2.5-flash-lite` → `gemini-2.5-flash`). |
| **Local Timers** | `set_timer` | Local desktop countdown reminders with spoken/notification alerts. |
| **Project Files & Guarded Edits** | `read_file`, `grep_project`, `edit_line`, `undo_edit` | Sandboxed to `project_root` (no `..`, no dotfiles/secrets). `edit_line` proposes exact diffs that **never write until you approve**, keeping `.bak-<stamp>` backups for undo. |
| **Local MCP** | `local_mcp` | Standalone stdio JSON-RPC 2.0 client connecting to servers defined in `mcp.json` (with `$ENV_VAR` expansion and Windows `npx.cmd` shim resolution). |
| **Memory & Call Journal** | `recall_memory`, `remember` | Persist preferences and decisions across calls; rolling `carry_over` journal resumes context smoothly into the next call. |
| **Call Control** | `end_call`, `pause_listening`, `switch_persona`, `change_voice` | Switch voice or persona mid-call with automatic context-preserving reconnection. |

---

## 3-Tier Hands-Free Autonomy & Safety

hark operates under a strict 3-tier policy so routine tasks stay instant while risky actions stay gated behind you:

1. **Tier 0 — Auto-Run (Reversible):** `desktop_open`, `media_control`, `read_aloud`, `ask_web`, `desktop_context`, `set_timer`, `read_file`, `grep_project`, `recall_memory`, `remember`, `look`. Executes immediately in the same turn.
2. **Tier 1 — Do & Announce (Non-Destructive):** Research, planning, analysis, and multi-step read-only tasks. Runs and notifies clearly without blocking conversation.
3. **Tier 2+ — Confirm First (Irreversible / Mutating):** `edit_line`, file writes, external actions. Never executes until you click **Approve** — or, with `voice_approval` enabled, speak an exact whole-utterance approval in English or Thai (`"approve"`, `"ตกลง"`, `"อนุมัติ"`, `"ลุยเลย"` / `"deny"`, `"ยกเลิก"`, `"ปฏิเสธ"`).

**Privacy & Security Guarantees:**
- Your API keys **never** touch the browser for Voice Calls — the backend mints a single-use, 30-minute locked ephemeral token.
- Hardcoded secret guards refuse `.env`, API keys, private keys, tokens, and credential files across every route.
- Zero telemetry, zero background daemons when closed.

---

## 10-Key Free-Tier Pool & Quota Routing

Place multiple Gemini API keys in `keys.json` inside the HARK user-data directory (or point `HARK_KEYS_PATH` to a JSON file). Existing `~/.config/gemini-api/keys.json` files are read as a compatibility fallback:

```json
{
  "keys": [
    "AIzaSy...key1",
    "AIzaSy...key2"
  ]
}
```

| Subsystem | Routing Ladder | Why |
|---|---|---|
| **Voice Assistant Live** | `gemini-4-live` (default) → `gemini-3.8-live` → `gemini-3.1-flash-live-preview` → `gemini-2.5-flash-native-audio-latest` | Unlimited RPM/RPD on free tier; smooth automatic fallback. |
| **Dictate Live STT** | `gemini-3.5-transcribe-live` | Real-time 16 kHz PCM streaming STT with interim HUD preview. |
| **Dictate Live Translate** | `gemini-4-live-translate` → `gemini-3.5-live-translate-preview` | Unlimited RPD live spoken translation straight into English text. |
| **Web Grounding (`ask_web`)** | `gemini-2.5-flash-lite` → `gemini-2.5-flash` | High-RPD grounded search workhorse (**1,500 RPD × 10 keys = 15,000 RPD**). |
| **Fast Text & Batch Fallback** | `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemma-4-31b-it` | High-RPD cleanup, condensation, and batch WAV fallback. |
| **Decisions & Embeddings** | `gemini-decision-1` · `gemini-embedding-2` → `gemini-embedding-001` | Structured gating & local vector similarity. |

---

## Project Layout & Verification

```text
hark/
├── hark_serve.py            # Standalone FastAPI / stdlib HTTP server + hotkey registration
├── hark_api.py              # REST + CommandBus + SSE router (/api/plugins/hark/*)
├── hark_core.py             # Core config, ephemeral tokens, tool catalog, system policy
├── hark_host.py             # Standalone OS-native path & key adapter
├── hark_pool.py             # Compatibility shim re-exporting hark.llm.pool
├── hark_tools.py            # ToolRegistry (Desktop, Reader, Vision, Web, Timers, Local MCP)
├── hark_files.py            # Scoped file reads, guarded edits, PIL/ffmpeg screen capture
├── hark_memory.py           # Local / MemCore memory + cross-call journal
├── hark_hotkey.py           # Win32 global hotkeys (Alt+Shift+H/M/D/T/O/A) + CommandBus
├── hark_mcp.py              # Standalone stdio JSON-RPC 2.0 MCP client
├── hark_tts.py              # Local TTS offload (edge-tts -> SAPI/PowerShell)
├── hark_shell.py            # 3-layer POSIX read-only command sandbox
├── hark/
│   ├── agent/               # DictateEngine, LiveTranscribeSession, MissionRunner, EvolutionEngine, Continuity
│   ├── core/                # Progress bus & approval queue
│   ├── llm/                 # ModelRegistry, KeyPool, BrainClient, embeddings
│   ├── dictate_hud.py       # Non-activating Windows Floating Dictate HUD
│   └── overlay.py           # Floating Desktop Orb overlay
├── src/
│   ├── standalone/          # Production Zero-Bundler 3-Zone Web App (index.html, app.css, js/*)
│   └── engine/              # Modular browser Gemini Live engine (01_utils .. 05_audio_store)
├── scripts/
│   └── test.py              # Unified standalone 3-gate runner (syntax + pytest + node engine tests)
└── tests/                   # Pytest + Node test suites
```

```bash
python scripts/test.py                   # Run all 3 standalone verification gates
node --check src/standalone/app.js       # Syntax-check Standalone frontend
```

### Guides & Documentation
- [`docs/SPECIALIST_AGENTS.md`](docs/SPECIALIST_AGENTS.md) — specialist roles, deterministic routing, tool scopes, and Phase 2 boundaries
- [`docs/USER_DATA_PATHS.md`](docs/USER_DATA_PATHS.md) — OS-native user data locations, overrides, and compatibility
- [`docs/PRIVACY_DATA.md`](docs/PRIVACY_DATA.md) — Local activity data, export, deletion, and boundaries
- [`docs/FIRST_RUN_SETUP.md`](docs/FIRST_RUN_SETUP.md) — First-run setup and OS credential-store behavior
- [`docs/UNINSTALL.md`](docs/UNINSTALL.md) — Clean uninstall guide
- [`docs/TEARDOWN-voice-agents-2026-12-05.md`](docs/TEARDOWN-voice-agents-2026-12-05.md) — Open-source voice agent architecture teardown

---

## License

MIT © cineglobe & contributors
