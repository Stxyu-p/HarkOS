# hark for Hermes

![hark for Hermes](docs/assets/banner.png)

Full-duplex voice calls with your Hermes agent, powered by the Gemini Live API. Talk naturally,
interrupt any time, and let the voice hand real work to Hermes while you keep talking. It can watch
and steer your other threads, bot chats and subagents, recall your memory, check the server, and
tell you when the work is done.

Bring your own Gemini API key. Works in **Hermes Desktop** and the **web dashboard**.

The voice takes the name of the profile you start the call from: its display name, then its bot name, then its profile name, then Hermes. The transcript, status and activity use that name too, and the voice treats background work as itself.

## What the voice can do

| Area | Tools | Notes |
|---|---|---|
| Delegate | `ask_hermes`, `check_hermes`, `cancel_hermes` | Hands a self-contained request to your real Hermes agent (all its tools, skills and approvals). Progress is live; the result is spoken when you go quiet. Several jobs can run at once on different chats; a second request for a chat that is already working is refused (steer it instead). |
| Threads & bots | `list_threads`, `read_thread`, `message_thread`, `stop_thread` | Running threads, recent chats and Bot Mode chats. `message_thread` steers a running turn, or starts one on an idle thread. With no thread it steers the job running for this call. Changes other threads only when you ask. |
| Subagents | `list_subagents`, `steer_subagent` | Goal, status and latest output of each subagent; steer one without stopping it. |
| Your setup | `agents_overview` | Every profile/bot: name, description, **model and provider** (e.g. `openai-codex` = ChatGPT subscription login), skill count, latest bot-chat activity. Never keys or credentials. |
| MCP | `list_mcp_tools`, `use_mcp_tool` (on by default) | The voice is told which MCP servers and tools this profile has, and can use them. Each use runs as a one-tool Hermes turn, so Hermes' MCP trust, credentials and approvals still apply. |
| iPhone | `mobile_alarm_create`, `mobile_timer_start`, `mobile_alarms_list`, `mobile_alarm_cancel`, `mobile_reminder_create`, `mobile_reminders_list`, `mobile_reminder_complete`, `mobile_request_result` (on by default) | Alarms, timers and reminders straight from the voice, without a Hermes turn. Needs the `hermes-mobile-device-access` plugin and a paired iPhone, and each tool appears only when the Hermes Agent app has granted that access. The voice says it's done only once the phone confirms. A sleeping phone can take a while or miss the request, and the voice says it's waiting rather than guessing. Everything else on the phone goes through `ask_hermes`. |
| Memory | `recall_memory`, `search_conversations` | Hermes' built-in memory and session search directly. An external provider (Honcho, Hindsight…) is searched through a Hermes turn, so its credentials stay with Hermes. |
| The server | `run_readonly` (opt-in), `system_check` (opt-in) | See [Read-only commands](#read-only-commands). |
| Project files | `read_file`, `grep_project` (on by default), `edit_line`, `undo_edit` (on by default) | Read-only eyes on the folder in `project_root`: numbered lines, a 200 KB / 400-line window, no hidden files, nothing outside the folder. `edit_line` only *proposes* a change — replace exact text or append a line — and nothing is written until you approve it on the call; every write keeps a `.bak-<stamp>` and `undo_edit` puts it back. See [Project files](#project-files). |
| Screen | `look` (**off** by default) | One screenshot of the main display, taken only when you ask what is on screen, sent straight into the call as a single frame. Nothing is stored; the frame goes to Gemini and nowhere else. |
| Web | Google Search grounding | Quick facts without a Hermes turn. Can be turned off. |
| The call | `end_call`, `pause_listening`, `switch_persona`, `change_voice` | Personas: Hermes, Concise, Coach, Briefing, plus your own. |

Reliability built in: session resumption across Gemini's socket rotation, quota/policy closes end
the call with a next step instead of looping, updates never talk over the model, steady background
noise can't hold an update back for more than ~8 s, and if the model *says* it will do something
without calling the tool, it is nudged once to follow through.

## Where work runs

The voice decides where each task runs. Work related to the chat you started the call from goes in that chat, and unrelated work starts a new session. A follow-up stays with the last task, and a change of mind while it runs steers it. If it can't tell, it uses the chat the call started from.

Several jobs can run at once, each on its own chat: a second request for a chat that is already working is refused (steer it instead), while a request for another chat runs alongside. The stage says how many are running, and `check_hermes` lists them; `cancel_hermes` takes the job id when more than one is live.

Hanging up no longer starts from blank. The plugin keeps a **call journal** from the event log it
already writes: the next call is told what the last one asked, what finished and what was still
running, and a job that is still alive on its chat is picked up again so `check_hermes` sees it and
its answer still arrives — for two minutes, after which the voice says where it lives instead of
tracking it forever. One line per call also goes into the `journal_project` memcore project, kept
apart from your project memory; `recall_memory` searches both. Nothing is ever rerun on its own.

The voice's own tool calls run **one at a time, in the order they were made** (a queue, with a
depth cap), so a check made right after a request sees that request instead of racing it.

## Approvals on a call

When a job needs permission, the voice tells you what it wants to do and Approve and Deny buttons appear on the call. Hermes' approval system still decides what needs asking, and the voice model has no way to answer. The buttons work in Desktop and in the web tab alike: the plugin polls for a pending approval and answers it through the gateway, so neither surface needs a host prompt of its own. Turn on `voice_approval` to answer hands-free by saying "approve" or "deny": the plugin matches your whole utterance on the microphone transcript, ignores it while the voice is speaking, and approves once only. Use headphones with it.

With the AirPods Approvals plugin installed, you can also nod to approve or shake your head to deny. The voice asks the question, AirPods Approvals stays quiet and only listens for the gesture, and the voice confirms the answer. Hermes still gets each answer once, from whichever way you gave it.

File edits have their own gate, because they are the plugin's own tool rather than a Hermes turn:
`edit_line` shows the old and new text with Approve and Deny on the call, and the voice cannot
answer it. With `voice_approval` on, the same whole-utterance rule answers it hands-free: say
"approve" or "deny" and nothing else. See [Project files](#project-files).

## Read-only commands

`run_readonly` lets the voice answer "is the backup container up?" or "what do the last log lines
say?" directly. A command runs only if **every** layer agrees, and each layer can only refuse:

1. **Hard rules (code).** An allow-list of programs and sub-commands (`df`, `du`, `free`, `ps`,
   `ls`, `cat`/`head`/`tail`, non-recursive `grep`, bounded `find`, `git status/log/diff`,
   `docker ps/logs`, `systemctl status`, `journalctl`, `ss`, `ip`, `tailscale status`…). No shell
   syntax at all (pipes, redirects, chaining, `$`, backticks), no `sudo`, no `env`, no interpreters,
   no `-exec`/`-delete`, no `docker inspect/exec`. File paths, resolved through symlinks, must
   sit inside an allow-listed root: the workspace folder set in `terminal.cwd`, `/var/log`, and a
   few plain system files such as `/etc/hostname`, `/etc/os-release` and `/proc/meminfo`. Without
   a workspace folder only `/var/log` and those files are readable. Dot-files and dot-directories
   (so `~/.config`, `~/.ssh`, shell history and `.env`), the whole Hermes home and known secret
   names are refused even inside those roots.
2. **Safety review.** A Gemini model (default `gemini-3.5-flash-lite`, your key) sees the command
   *and the recent call transcript*, so it can refuse something risky or something you did not
   actually ask for. Server safety comes first. Transcript text is treated as data, so a
   prompt-injection line read aloud is refused. If the review fails or is unclear, nothing runs.
3. **Contained run.** No shell, a minimal environment (no inherited secrets), no stdin, a 10 s
   timeout, CPU and file-size limits (it cannot write a file), and redacted, capped output.

Anything that changes the machine goes to Hermes (`ask_hermes`) and its normal approval flow. The iPhone tools are the one direct write the voice has, limited to the phone's alarms, timers and reminders and to what the app allows.

The other routes to Hermes (`ask_hermes`, `message_thread`, `steer_subagent`, `use_mcp_tool`) refuse requests to read or reveal `.env` files, keys, tokens, passwords and credentials, and the voice is told not to offer a way around that. This is a text check on what the voice sends, so treat it as a strong guard rather than a sandbox: Hermes itself keeps its normal file access and approvals.

## Project files

The folder in `project_root` is the only folder the voice can see. `read_file` shows a window of a
text file with line numbers (200 KB and 400 lines at a time), and `grep_project` finds where a word
or pattern lives. Both refuse `..`, absolute paths, dot-files and dot-folders, and anything outside
the folder; `.git`, `node_modules`, `dist` and similar are skipped by the search.

`edit_line` changes one thing at a time, and only after you say so:

1. The voice proposes: replace an exact piece of text that appears **exactly once**, or append one line.
2. Nothing is written. The change appears on the call screen with the old and new text.
3. **Approve** writes it, after copying the file to `<name>.bak-<stamp>`; **Deny** drops it. One change waits at a time, for two minutes.
4. `undo_edit` puts the newest backup back, keeping what it replaces as `<name>.redo-<stamp>`.

The voice cannot create or delete files, and cannot touch anything outside `project_root`. Turn
`file_tools` or `file_edits` off to remove the tools entirely.

## Install

```bash
hermes plugins install cineglobe/hermes-hark --enable
hermes config set GEMINI_LIVE_API_KEY <your key>     # https://aistudio.google.com/apikey
hermes hark doctor                             # checks the key and lists your Live models
```

A free Gemini API key works, within Google's free-tier limits. If a new call is over quota before Gemini speaks, it retries without Google Search and then on `gemini-2.5-flash-native-audio-latest`, and says so in the transcript.

`GEMINI_API_KEY` / `GOOGLE_API_KEY` are used if `GEMINI_LIVE_API_KEY` is not set. The key stays on
the Hermes backend: the browser only ever gets a single-use, 30-minute ephemeral token whose model,
voice, instructions and tools are locked server-side.

### Where it shows up

- **Desktop:** in the composer's voice-engine picker as **hark**, next to the built-in
  engines, when your Desktop has the `composer.voiceEngines` area (see below). The start-voice
  button then starts a hark call. On older Desktop builds it adds its own call button. Also:
  a **hark** page in the sidebar (call screen, transcript, activity, threads), a status-bar
  chip during a call, and palette commands (*hark: Start voice call*, *End call*, *Toggle mute*).
- **Web dashboard:** a **hark** tab with the same call screen.

### Settings (`plugins.entries.hark.settings`, or Settings → Plugins)

| Key | Default | |
|---|---|---|
| `model` | `gemini-3.8-live` | Any Live model your key can use; the call screen lists them. |
| `voice` / `persona` | `Laomedeia` / `hermes` | Changeable mid-call. |
| `custom_instructions`, `custom_personas` | — | Your own style rules and personas. |
| `google_search`, `thread_control`, `share_chat_context`, `mcp_tools`, `phone_tools` | on | `phone_tools` does nothing without a paired iPhone. |
| `system_checks`, `readonly_shell` | **off** | Server access is opt-in. |
| `readonly_reviewer_model` | `gemini-3.5-flash-lite` | The safety reviewer. |
| `turn_detection` | `balanced` | `patient` / `balanced` / `snappy`. |
| `file_tools`, `file_edits` | on | Read and propose edits inside `project_root`. Both refuse anything outside it, and every write needs your click. |
| `screen_look` | **off** | Let the voice take one screenshot when you ask what is on screen. |
| `tool_queue`, `tool_queue_depth` | on, `8` | Voice tool calls run one at a time in the order they were made; `depth` caps how many may wait (1-32). |
| `call_journal`, `journal_project`, `journal_window_minutes` | on, `hark`, `10` | What the last call asked and left running is carried into the next call, and one note per call goes to that memcore project (kept apart from `memory_project`; recall searches both). |
| `job_history` | `5` | How many recent jobs the call screen and `check_hermes` keep. |

## A hark entry in the built-in voice pickers

**Desktop.** The plugin SDK had no way to add an engine to the composer's voice picker, so this
project includes a small companion change to Hermes Desktop (`upstream/desktop-voice-engines.patch`):
a `composer.voiceEngines` contribution area. Plugin engines are listed after the core rows; choosing
one is remembered per connection and profile and routes the start-voice button to the plugin. No
backend change, and nothing changes for users without such a plugin. The plugin detects the area and
uses it automatically.

**Mobile — a request to the Hermes team.** The Hermes mobile app currently offers only GPT Live, and
its source is not public yet, so we could not add it ourselves. We would love **hark as an
option in the mobile voice picker** too. Everything the app would need already exists on the
backend side of this plugin (`/api/plugins/hark/session` mints the locked ephemeral token;
the tool router and delegation logic are framework-free in `src/engine.js`).

**Open offer.** If the Hermes maintainers would like it, we are happy to contribute the whole thing
to Hermes itself: the backend, the Desktop and dashboard UIs, and help with mobile, so hark
becomes a built-in voice engine everywhere next to GPT Live. Just say the word in the PR or an issue.

## Guides

- [`docs/MAC_SETUP.md`](docs/MAC_SETUP.md): install into a local Hermes Desktop and run the end-to-end checklist.
- [`docs/UNINSTALL.md`](docs/UNINSTALL.md): undo the whole install, including the optional picker patch and demo tools.

## What this plugin does on your machine

- **Network:** calls Google's Gemini API (`generativelanguage.googleapis.com`) with your key, from the Hermes backend, and your call audio and the instructions for the call go to Google over a browser WebSocket. It sends a recent call transcript to the safety reviewer model when `run_readonly` is on. Google Search grounding is on by default.
- **Reads outside its own data:** the profile's display name from `profile.yaml`, Hermes' built-in memory notes, session history and thread list, the open chat's title and latest messages (`share_chat_context`), profile names and models, and the MCP tool list. Never credentials.
- **Shell commands:** only with `readonly_shell` or `system_checks` turned on, which are off by default. These run on the Hermes host under the layers above, not through Hermes' approval prompts, because they can't change anything. Anything that changes the machine goes through Hermes.
- **Credentials:** your key is read through Hermes' secret scope. The browser only receives a single-use ephemeral token.
- **Background processes and telemetry:** none.

## Development

```
hark_core.py         backend: settings, key, model list, token mint, tool catalog, memory, server tools
hark_shell.py        run_readonly: rules → review → contained run
dashboard/plugin_api.py  REST routes at /api/plugins/hark (shared by Desktop and dashboard)
src/engine.js         the call engine (audio, Live socket, tool router, delegation) — no imports
src/desktop.js        Desktop shell        src/dashboard.js  dashboard shell        src/ui.css  styles
scripts/build.py      inlines the engine/CSS into desktop/plugin.js and dashboard/dist/ (--check for CI)
scripts/test.py       the one gate: bundles fresh + Python suite + engine suite, one verdict
scripts/deploy.py     link this checkout into ~/.hermes/plugins, enable it, run the doctor
upstream/             the companion Desktop patch and its PR notes
```

```bash
python scripts/test.py             # bundles, Python suite, engine suite → "3/3 gates passed"
python scripts/build.py            # regenerate the bundles after editing src/
python scripts/deploy.py           # install/refresh the live plugin (idempotent)
python bench/score_call.py --since "<call start>" --script fact-disk,mem-font   # score a real call
```

`scripts/test.py` finds the Hermes source itself (`HARK_HERMES_AGENT`, then `$HERMES_HOME/hermes-agent`,
then `~/.hermes/hermes-agent`) and bootstraps `.devdeps` from `requirements-dev.txt`, so no long
`PYTHONPATH` incantation is needed. `tests/test_shell.py` is POSIX-only and skips elsewhere; the
refusal on non-POSIX hosts is pinned by `tests/test_shell_platform.py`, which runs everywhere.

Never start a second `hermes serve`/`hermes dashboard` on a machine whose Hermes backend runs as a
service while testing: a new backend can reap the running one as an orphan. The tests above never do.

## License

MIT © cineglobe
