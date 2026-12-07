<div align="center">

# hark

**Full-duplex Gemini Live voice secretary — Standalone-first, natively bridged to Hermes.**

Talk naturally, interrupt anytime, see your screen on demand, launch desktop apps, read articles aloud, and delegate deep background work without ever breaking flow.

[![Version](https://img.shields.io/badge/version-2.3.0-111216?style=flat-square)](plugin.yaml)
[![Default Model](https://img.shields.io/badge/default%20model-gemini--4--live-3dd68c?style=flat-square&labelColor=111216)](hark_core.py)
[![Mode](https://img.shields.io/badge/mode-Standalone%20%2B%20Hermes-6cb4ff?style=flat-square&labelColor=111216)](#two-ways-to-run)
[![Zero Bundler](https://img.shields.io/badge/frontend-Zero--Bundler%20JS-f0b44c?style=flat-square&labelColor=111216)](src/standalone)
[![License: MIT](https://img.shields.io/badge/license-MIT-9ba3b2?style=flat-square&labelColor=111216)](#license)

<br />

<img src="docs/preview-studio.png" alt="hark Production Standalone Web App — Studio View" width="100%" />

</div>

---

## Why hark?

Most voice assistants trap you in one of two bad extremes: a dumb chat bubble that can't touch your computer, or a heavy agent wrapper that stalls 10 seconds before saying hello.

**hark** splits the problem cleanly:
- **Sub-second full-duplex voice** over Google's **Gemini 4 Live** WebSocket (`gemini-4-live` default), with instant barge-in and live 3D particle Orb feedback.
- **Hands-free local execution** for everyday desktop tasks — opening apps/URLs, controlling media, reading novels/PDFs/clipboard aloud (with `edge-tts` local offload), inspecting active windows & UI Automation trees, taking lazy on-demand screenshots, setting local timers, searching the web, and talking to local stdio MCP servers.
- **Zero-dependency Standalone Web App** that runs anywhere with Python (`python hark_serve.py --open`) — and seamlessly upgrades into a **native Hermes plugin** when Hermes Desktop / Dashboard is present, unlocking multi-chat background delegation, thread steering, subagents, and iPhone tools.
- **10-Key Auto-Rotating Free-Tier Pool** (`hark_pool.py`) that automatically rotates keys on `429` cooldowns and routes search/review calls away from `0/0`-quota models so free-tier keys run reliably all day.

---

## Architecture

```mermaid
flowchart LR
    subgraph UI["Surfaces (Zero-Bundler)"]
        SA["Standalone Web App\n3-Zone Shell + Ctrl+K\nsrc/standalone/*"]
        HD["Hermes Desktop & Dashboard\nPlugin Bundles\ndesktop/ · dashboard/"]
        HK["Windows Global Hotkeys\nAlt+Shift+H · Alt+Shift+M\nhark_hotkey.py"]
    end

    subgraph API["Shared REST + CommandBus (/api/plugins/hark/*)"]
        SRV["hark_serve.py (FastAPI / stdlib)\ndashboard/plugin_api.py"]
    end

    subgraph CORE["hark Core & Tool Registry"]
        HC["hark_core.py · hark_host.py\nSettings · Ephemeral Tokens · Policy"]
        POOL["hark_pool.py\n10-Key Rotating Pool + Ladders"]
        TOOLS["hark_tools.py\nDesktop · Vision · UI Tree · Reader\nLocal TTS · Web · Timers · Local MCP"]
        FILES["hark_files.py · hark_shell.py\nGuarded Edits · Read-Only Sandbox"]
        MEM["hark_memory.py\nMemory + Cross-Call Journal"]
    end

    subgraph EXT["Live & Agent Backends"]
        GL["Gemini 4 Live API\nFull-Duplex Audio WebSocket"]
        HERMES["Hermes Agent (Optional)\nBackground Jobs · Threads · Subagents"]
    end

    SA & HD --> SRV
    HK --> SRV
    SA & HD -. "Locked Ephemeral Token" .-> GL
    SRV --> HC
    HC --> POOL & TOOLS & FILES & MEM
    HC -. "Hermes Bridge Mode" .-> HERMES
```

---

## Two Ways to Run

### 1. Standalone Mode (No Hermes Required)

Runs out of the box with standard Python (even without `uvicorn` — automatically falls back to a built-in `ThreadingHTTPServer`).

```bash
# Clone the repo
git clone https://github.com/Stxyu-p/hark.git
cd hark

# Provide a Gemini API key (or a 10-key pool in your HARK user-data directory; see docs/USER_DATA_PATHS.md)
export GEMINI_LIVE_API_KEY="your-key-here"   # Windows PowerShell: $env:GEMINI_LIVE_API_KEY="your-key"

# Launch the Production Web App & open in your browser
python hark_serve.py --open
```

- Opens at **`http://127.0.0.1:7865`** (customize with `--port 8765`).
- Standalone settings and local stdio MCP definitions persist in HARK's OS-native per-user data directory; see [docs/USER_DATA_PATHS.md](docs/USER_DATA_PATHS.md). Set `HARK_HOME` to override it.
- **Windows Global Hotkeys** register automatically when running `hark_serve.py`:
  - `Alt+Shift+H` — Start / End call from any app
  - `Alt+Shift+M` — Toggle mute from any app
  - Disable with `--no-hotkey`, or rebind with `--hotkey` / `--mute-hotkey`.

### 2. Native Hermes Plugin Mode

Deploy directly from your local checkout via symlink/junction so edits stay live:

```bash
python scripts/build.py     # rebuild desktop/plugin.js & dashboard/dist/
python scripts/deploy.py    # links ~/.hermes/plugins/hark, enables it, runs doctor
hermes hark doctor          # verifies API key / pool and lists Live models
```

> **Windows Hermes Desktop note:** If `hermes plugins doctor hark` reports a stale copy in `%LOCALAPPDATA%\hermes\desktop-plugins\hark`, refresh via **Capabilities → Plugins → Rescan** (or restart Hermes Desktop).

---

## Production Standalone Web App

Designed as a clean, distraction-free instrument inspired by **Linear × ElevenLabs** (Obsidian Graphite dark theme & Crisp Studio Paper light theme):

| Feature | Details |
|---|---|
| **3-Zone App Shell** | Left Navigation Rail (`Studio`, `Activity`, `Tools`, `Settings`), persistent Topbar with live call timer, and responsive mobile bottom bar (`<= 780px`). |
| **Voice Studio** | Centered interactive 3D particle Orb (click to start/mute), 16-bar live audio meter, live 2-line subtitle, collapsible **Transcript Drawer** (Focus Mode), interactive capability pills, Thai/English quick starter chips, and **Floating Bottom Dock**. |
| **`Ctrl+K` Command Palette** | Instant keyboard control for call actions, view jumps, Focus Mode, Light/Dark theme, capability toggles, presets, and persona switching. |
| **Tools & Key Pool Dashboard** | Live runtime mode badge, free-tier pool health (`N/N ready`), and 8 capability cards with tactile pill switches and tool tags. |
| **Linear-Style Settings** | 3 one-click configuration presets (**Hands-Free Secretary**, **Coding Partner**, **Private Voice Chat**), 2-column category navigation, and a built-in **Custom Persona Studio**. |
| **Dynamic Status Favicon** | Browser tab icon and title shift automatically between `idle` (neutral), `live` (emerald), `muted` (amber), and `error` (rose). |

---

## Capabilities & Tool Matrix

### Universal Tools (Available in Both Standalone & Hermes Modes)

| Category | Tools | What It Does |
|---|---|---|
| **Desktop & Media** | `desktop_open`, `media_control` | Open apps, URLs, or YouTube/Spotify searches directly; play/pause, skip tracks, and adjust system volume. |
| **Universal Reader & TTS** | `read_aloud` | Read novels, local files, web articles, or clipboard aloud passage-by-passage with persistent bookmarks. Supports `speak="local"` to offload long passages to local **`edge-tts` + `mpv`/`ffplay`** (saves Live audio quota). |
| **Smart Lazy Vision & UI Tree** | `look`, `desktop_context` | `screen_look` is **on by default**. Captures one compressed JPEG (`PIL.ImageGrab` → `ffmpeg gdigrab`, zero AMSI triggers) only when visual context is genuinely needed. `desktop_context(what='window'\|'clipboard'\|'ui')` inspects active windows, clipboard, and the **Windows UI Automation** accessibility tree cheaply first. |
| **Web Search & Page Q&A** | `ask_web` | Fast grounded web search and URL summarization routed through the 10-key workhorse pool (`gemini-2.5-flash-lite` → `gemini-2.5-flash`). |
| **Local Timers** | `set_timer` | Local desktop countdown reminders with spoken/notification alerts. |
| **Project Files & Guarded Edits** | `read_file`, `grep_project`, `edit_line`, `undo_edit` | Sandboxed to `project_root` (no `..`, no dotfiles/secrets). `edit_line` proposes exact diffs that **never write until you approve**, keeping `.bak-<stamp>` backups for one-command undo. |
| **Local MCP** | `local_mcp` | Standalone stdio JSON-RPC 2.0 client connecting to servers defined in the HARK user-data directory (`mcp.json`). |
| **Memory & Call Journal** | `recall_memory`, `remember` | Persist preferences and decisions across calls; rolling `carry_over` journal resumes context smoothly into the next call. |
| **Call Control** | `end_call`, `pause_listening`, `switch_persona`, `change_voice` | Switch voice or persona mid-call with automatic context-preserving reconnection. |

### Hermes-Native Tools (Unlocked Automatically in Hermes Bridge Mode)

| Category | Tools | What It Does |
|---|---|---|
| **Background Delegation** | `ask_hermes`, `check_hermes`, `cancel_hermes` | Offload complex research, coding, or multi-step jobs to your full Hermes agent across parallel chats while you keep talking. Soft-timeout async replies keep conversation fluid. |
| **Threads & Subagents** | `list_threads`, `read_thread`, `message_thread`, `stop_thread`, `list_subagents`, `steer_subagent`, `agents_overview` | Monitor and steer active Hermes threads, Bot Mode chats, and subagents by voice. |
| **Hermes MCP & iPhone** | `list_mcp_tools`, `use_mcp_tool`, `mobile_*` | Invoke profile MCP tools under Hermes trust policies, and set iPhone alarms/timers/reminders via `hermes-mobile-device-access`. |
| **Read-Only Host Shell** | `system_check`, `run_readonly` *(opt-in, POSIX)* | 3-layer defense: strict command allow-list → Gemini safety reviewer model → contained no-shell execution with redacted output. |

---

## 3-Tier Hands-Free Autonomy & Safety

hark operates under a strict 3-tier policy so routine tasks stay instant while risky actions stay locked behind you:

1. **Tier 0 — Auto-Run (Reversible):** `desktop_open`, `media_control`, `read_aloud`, `ask_web`, `desktop_context`, `set_timer`, `read_file`, `grep_project`, `recall_memory`, `remember`, `look`. Executes immediately in the same turn.
2. **Tier 1 — Do & Announce (Non-Destructive Background):** `ask_hermes` research, summaries, planning. Kicks off in the background and notifies you when finished without talking over you.
3. **Tier 2 — Confirm First (Irreversible / Mutating):** `edit_line`, file writes, external actions. Never executes until you click **Approve** — or, with `voice_approval` enabled (best with headphones), speak an exact whole-utterance approval in English or Thai (`"approve"`, `"ตกลง"`, `"อนุมัติ"`, `"ลุยเลย"` / `"deny"`, `"ยกเลิก"`, `"ปฏิเสธ"`).

**Privacy & Security Guarantees:**
- Your API keys **never** touch the browser — the backend mints a single-use, 30-minute locked ephemeral token.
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

| Workload | Routing Ladder | Why |
|---|---|---|
| **Live Voice Audio** | `gemini-4-live` (default) → `gemini-3.8-live` → `gemini-2.5-flash-native-audio-latest` | Unlimited RPM/RPD on free tier; smooth automatic fallback on close. |
| **Web Grounding (`ask_web`)** | `gemini-2.5-flash-lite` → `gemini-2.5-flash` | Gemini 3+/4 models have `0/0` free-tier Search Grounding quota; `2.5-flash-lite` gives **1,500 RPD × 10 keys = 15,000 RPD**. |
| **Safety Reviewer / Fast Text** | `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemma-4-31b-it` → `gemini-decision-1` | High-RPD workhorse ladders rotate automatically across keys on HTTP `429`. |

---

## Configuration Reference

Settings live in the OS-native HARK user-data directory (Standalone) or `plugins.entries.hark.settings` (Hermes), and every writable key can be toggled live in the **Settings** view:

| Key | Default | Description |
|---|---|---|
| `model` | `gemini-4-live` | Gemini Live model ID (selectable in the dock). |
| `voice` / `persona` | `Laomedeia` / `hermes` | 30 Gemini voices + built-in (`hermes`, `concise`, `coach`, `briefing`) & custom personas. |
| `screen_look` | `true` | Smart lazy on-demand screen capture (`look`). |
| `desktop_tools` | `true` | `desktop_open`, `media_control`, `read_aloud`, `desktop_context`, `set_timer`. |
| `google_search` | `true` | Web grounding (`ask_web`). |
| `voice_approval` | `false` | Whole-utterance Thai/English hands-free approval for pending edits & jobs. |
| `turn_detection` | `balanced` | Voice endpointing pace: `patient` · `balanced` · `snappy`. |
| `file_tools` / `file_edits` | `true` / `true` | Scoped file reads/grep and approval-gated `edit_line` inside `project_root`. |
| `mcp_tools` | `true` | Local stdio MCP (`mcp.json` in the HARK user-data directory) in Standalone, profile MCP in Hermes. |
| `call_journal` | `true` | Cross-call `carry_over` journal (`journal_project: "hark"`, `journal_window_minutes: 10`). |
| `tool_queue` / `tool_queue_depth` | `true` / `8` | Serializes voice tool calls in strict order (`1–32`). |
| `system_checks` / `readonly_shell` | `false` / `false` | Opt-in host checks and 3-layer sandboxed POSIX commands. |

---

## Project Layout & Development

```text
hark/
├── hark_serve.py          # Standalone server (FastAPI + zero-dep ThreadingHTTPServer fallback)
├── hark_core.py           # Core config, ephemeral tokens, tool catalog, system policy
├── hark_host.py           # Dual-mode adapter (OS-native Standalone paths vs Hermes Bridge)
├── hark_pool.py           # 10-key auto-rotating free-tier pool & fallback ladders
├── hark_tools.py          # Unified ToolRegistry (Desktop, Reader, Vision, Web, Timers, MCP)
├── hark_files.py          # Scoped file reads, guarded edits, PIL/ffmpeg screen capture
├── hark_memory.py         # Native / MemCore memory + cross-call journal
├── hark_hotkey.py         # Win32 global hotkeys (Alt+Shift+H/M) + CommandBus
├── hark_mcp.py            # Standalone stdio JSON-RPC 2.0 MCP client
├── hark_tts.py            # Local TTS offload (edge-tts -> SAPI/PowerShell)
├── hark_shell.py          # 3-layer POSIX read-only command sandbox
├── src/
│   ├── standalone/        # Production 3-Zone Web App (index.html, app.css, app.js)
│   ├── engine/            # Modular browser Live engine (01_utils .. 05_audio_store)
│   ├── desktop.js         # Hermes Desktop plugin shell
│   ├── dashboard.js       # Hermes Web Dashboard shell
│   └── ui.css             # Shared Hermes plugin styles
├── dashboard/plugin_api.py# Shared /api/plugins/hark/* FastAPI router
├── scripts/
│   ├── build.py           # Inline src/engine/* + src/ui.css into plugin bundles (--check for CI)
│   ├── test.py            # Unified 3-gate runner (bundles + pytest + node engine tests)
│   └── deploy.py          # Idempotent symlink/junction installer for Hermes (--unlink to remove)
└── tests/                 # Pytest + Node test suites
```

### Verification Commands

```bash
python scripts/build.py --check          # Verify bundles match src/
python scripts/test.py                   # Run all 3 gates (bundles + pytest + node)
node --check src/standalone/app.js       # Syntax-check Standalone frontend
python scripts/deploy.py                 # Link & verify live Hermes plugin
```

### Guides & Research
- [`docs/MAC_SETUP.md`](docs/MAC_SETUP.md) — macOS Hermes Desktop installation & checklist
- [`docs/UNINSTALL.md`](docs/UNINSTALL.md) — Clean uninstall guide
- [`docs/USER_DATA_PATHS.md`](docs/USER_DATA_PATHS.md) — OS-native user data locations, overrides, and legacy compatibility
- [`docs/PRIVACY_DATA.md`](docs/PRIVACY_DATA.md) — local activity data, export, deletion, and data boundaries
- [`docs/FIRST_RUN_SETUP.md`](docs/FIRST_RUN_SETUP.md) — first-run setup and OS credential-store behavior
- [`docs/TEARDOWN-voice-agents-2026-12-05.md`](docs/TEARDOWN-voice-agents-2026-12-05.md) — Open-source voice agent architecture teardown

---

## License

MIT © cineglobe & contributors
