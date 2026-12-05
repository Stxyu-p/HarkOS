// ── hark engine ─────────────────────────────────────────────────────────────────────────
// Shared by the Desktop half (desktop/plugin.js) and the web dashboard tab (dashboard/dist/index.js);
// scripts/build.py inlines this file into both, so it must stay import-free and framework-free.
//
// One call = one engine. It owns the Gemini Live WebSocket (opened with a single-use ephemeral
// token the plugin backend minted; the user's key never reaches this code), the microphone
// (16 kHz PCM up) and the speaker (24 kHz PCM down), the tool router and the Hermes delegation
// tracker. The host supplies the doors through `env`:
//
//   env.rest(path, { method, body })      → plugin backend (/api/plugins/hark/…)
//   env.rpc(method, params, timeoutMs)    → Hermes gateway JSON-RPC (sessions, threads, steering)
//   env.onEvent(listener) → unsubscribe   → Hermes gateway event stream ({ type, session_id, payload })
//   env.focus() → { sessionId, storedId }  → the chat the user is looking at (may be empty)
//   env.submitToChat(sessionId, text)     → optional: send through the app's own composer
//   env.ensureSession() → sessionId       → optional: create a session when none is focused
//   env.chatContext() → Promise<{ chat_title, recent }>
//   env.log(level, message)               → optional diagnostics
//
// The engine never stores anything; the UI reads `engine.snapshot()` and subscribes to changes.

/* eslint-disable no-restricted-syntax */

const GL_INPUT_RATE = 16000
const GL_OUTPUT_RATE = 24000
const GL_CHUNK = 1024 // 64 ms of mic audio per frame
const GL_MAX_TRANSCRIPT = 240
const GL_MAX_ACTIVITY = 80
const GL_RESULT_CLIP = 1800
const GL_RECONNECT_ATTEMPTS = 4
// When work is worth narrating: not before the job has run a while, then at most one notice per
// window, a few in all. Mutable so a test can shrink the clock instead of waiting it out.
const GL_PROGRESS = { minAge: 8000, gap: 15000, max: 4, partialAge: 15000, partialGap: 20000, partialMax: 2 }
// A job carried over from the last call stops being tracked after this, instead of hanging forever.
const GL_RESUME_DEADLINE = 120000
const GL_TERMINAL_STATUSES = { complete: 1, completed: 1, error: 1, failed: 1, interrupted: 1, cancelled: 1, canceled: 1 }
const GL_BUSY_STATUSES = { starting: 1, waiting: 1, working: 1, streaming: 1, resuming: 1 }

function harkNow() {
  return Date.now()
}

// Gemini puts the human reason in the close frame. Quota and policy closes are final: retrying
// only burns the next token, so they end the call with a next step instead of reconnecting.
// Requests that would surface secrets. Hermes can read files, so this gate covers every route the
// voice has to it (ask_hermes, message_thread, steer_subagent), not only run_readonly.
const GL_SECRET_FILE =
  /(?:^|[\s"'`(/~])\.env(?!\.(?:example|sample|template))(?:\.[\w-]+)?\b|\bdot[\s-]?env\b|\benv(?:ironment)?\s+file\b|\bauth\.json\b|\bid_(?:rsa|ed25519|ecdsa|dsa)\b|\.ssh\b|\.aws\/credentials\b|\.netrc\b|\.npmrc\b|\.pypirc\b|\/etc\/(?:shadow|sudoers|master\.passwd)\b|\bkeychain\b/i
const GL_SECRET_VALUE =
  /\b(?:api[\s_-]?keys?|(?:access|auth|bearer|session)[\s_-]?tokens?|secret[\s_-]?keys?|passwords?|private[\s_-]?keys?|credentials?)\b/i
const GL_REVEAL =
  /\b(?:read|show|open|print|cat|display|dump|list|summari[sz]e|tell me|what(?:'s| is| are)|contents?|copy|send|e-?mail|upload|post|share|paste|reveal|look (?:at|in|inside|through)|check|inspect|give me|extract|fetch|grep|search|review)\b/i

// One JSON line per event, so a real call can be measured afterwards. Events are batched: a live
// call fires dozens per turn and each POST is a round trip the audio pipeline does not need.
const GL_EVENT_BATCH = { size: 20, ms: 1500 }
let eventQueue = []
let eventEnv = null
let eventTimer = 0

function flushEvents() {
  if (eventTimer) {
    clearTimeout(eventTimer)
    eventTimer = 0
  }

  const batch = eventQueue
  eventQueue = []

  if (!batch.length || !eventEnv || !eventEnv.rest) {
    return
  }

  void eventEnv.rest('/log', { method: 'POST', body: { events: batch } }).catch(() => undefined)
}

function harkEvent(env, payload) {
  if (!env || !env.rest) {
    return
  }

  eventEnv = env
  eventQueue.push(payload)

  if (eventQueue.length >= GL_EVENT_BATCH.size) {
    flushEvents()

    return
  }

  if (!eventTimer) {
    eventTimer = setTimeout(flushEvents, GL_EVENT_BATCH.ms)
  }
}

// A request to reveal something secret is refused. "How to" used to wave it through, which let
// "how to print the .env" sail past the gate: a question is not a licence to read a credential.
function harkSecretRequest(text) {
  const value = String(text || '')
  if (!GL_REVEAL.test(value)) {
    return false
  }

  return GL_SECRET_FILE.test(value) || GL_SECRET_VALUE.test(value)
}

// The whole utterance must be the decision, so "approve... no, wait" is not a yes.
const GL_APPROVE = /^\W*(?:yes,?\s+)?approved?(?:\s+(?:it|that))?\W*$/i
const GL_DENY = /^\W*(?:no,?\s+)?(?:deny|denied|reject)(?:\s+(?:it|that))?\W*$/i

// What the user sees of a notice: the news, without the instructions meant for the voice.
function harkNoticeShown(text) {
  return text
    .replace(/\[Hermes update\]\s*/g, '')
    .replace(/\s*(?:Tell the user what that says, and only that\. Say something was done only if it says so\. If it asks a question, ask the user, then send their reply with ask_hermes, where last_task\.|Acknowledge it in a few words\.|Acknowledge it in a word or two[^\n]*|Ask it as one short, plain question[^\n]*|Say so briefly if the user is still deciding\.|Say in one plain sentence what it wants to do[^\n]*)/g, '')
}

const GL_APPROVAL_WORDS = /\b(?:approv\w*|den(?:y|ies|ied)|reject\w*|allow\w*|go ahead|yes|confirm\w*)\b/i

const GL_SECRET_REFUSAL = {
  refused: true,
  layer: 'secrets',
  reason: 'that would expose secrets',
  note: 'Not sent to Hermes. Secret files and credentials stay private on every route. Say so in a sentence and do not offer another way.'
}

// Tried in order when a fresh call hits a quota close before Gemini has said anything.
const GL_FALLBACK_MODEL = 'gemini-2.5-flash-native-audio-latest'

// Speech-to-text often mishears the name of the agent the whole call is about.
function harkFixName(text) {
  return String(text || '').replace(/\b(?:her ?m[ie]+s|h?armies|hermies|hermees|hermez|air ?mees)\b/gi, 'Hermes')
}

function harkCloseInfo(event) {
  const reason = String((event && event.reason) || '').trim()
  const quota = /quota|rate limit|resource.?exhausted|billing/i.test(reason)
  const code = event && event.code
  let message = reason ? `Gemini closed the call: ${reason}` : 'Gemini closed the call.'

  if (quota) {
    message = 'This Gemini key is out of quota for this model. Pick another Live model, or check billing at aistudio.google.com.'
  } else if (code === 1008 && /api key|permission|auth|token/i.test(reason)) {
    message = `Gemini rejected the key or token: ${reason}`
  }

  return { final: quota || code === 1008 || code === 1007, message, quota }
}

// "I'll ask Hermes", "let me check that", "I'm going to look it up": a spoken promise to act.
const GL_PROMISE = /\b(?:i'?ll|i will|let me|i'?m going to|i am going to|i'?m gonna)\s+(?!know\b)(?:\w+\s+){0,4}?(?:ask|check|look|find|get|have|send|pass|hand|start|run|search|fetch|pull|see)\b/i
// The same promise in Thai: เดี๋ยว/กำลังจะ/จะ + an action verb + ให้/ดู/นะ. Thai has no word breaks,
// so the marker and the verb are what carry it: "เดี๋ยวเช็คให้นะ" promises, "เช็คให้แล้วนะ" reports.
const GL_PROMISE_TH = /(?:^|[^\u0E00-\u0E7F])(?:เดี๋ยว|กำลังจะ|จะไป|จะ)[^\s]{0,12}?(?:เช็ค|ดู|ถาม|หา|เปิด|ลอง|สั่ง|เรียก|อ่าน|สรุป|ทำ|ส่ง)[^\s]{0,8}?(?:ให้|ดู|นะ)/

function harkPromisedAction(text) {
  const s = String(text || '')
  return GL_PROMISE.test(s) || GL_PROMISE_TH.test(s)
}

// One description of the settings screen, built from /status alone, so both shells render the same
// thing and a backend older than the UI says so instead of pretending.
function harkSettingsModel(status) {
  const settings = (status && status.settings) || {}
  const memory = (status && status.memory) || null
  const custom = settings.custom_personas || {}
  const persona = settings.persona || ''

  return {
    ready: Boolean(memory),
    stale: Boolean(status && status.ok && !memory),
    memory: {
      choice: (memory && memory.choice) || '',
      effective: (memory && memory.effective) || '',
      options: (memory && memory.options) || [],
      project: (memory && memory.project) || settings.memory_project || '',
      writable: Boolean(memory && memory.writable)
    },
    persona,
    custom,
    names: Object.keys(custom),
    toolEarcon: settings.tool_earcon !== false,
    toolQueue: settings.tool_queue !== false,
    toolQueueDepth: Number(settings.tool_queue_depth) || 8,
    callJournal: settings.call_journal !== false,
    journalProject: settings.journal_project || 'hark',
    fileTools: settings.file_tools !== false,
    fileEdits: settings.file_edits !== false,
    screenLook: settings.screen_look === true,
    adaptiveEndpointing: settings.adaptive_endpointing !== false,
    line: memory
      ? `Settings · persona ${persona || '—'} · memory ${memory.effective}${memory.project ? ` (${memory.project})` : ''}`
      : 'Settings · restart the gateway to load this screen'
  }
}

function harkWriteError(error) {
  const message = (error && (error.message || error.detail)) || String(error)
  if (/404|not found/i.test(message)) {
    return 'The gateway is running an older hark. Restart the gateway, then try again.'
  }

  return message
}

function harkSettingsSections(status) {
  const s = (status && status.settings) || {}
  const memory = (status && status.memory) || null
  const on = key => s[key] !== false
  const num = (key, fallback) => Number(s[key]) || fallback

  return {
    ready: Boolean(memory),
    stale: Boolean(status && status.ok && !memory),
    sections: [
      {
        id: 'voice',
        title: 'Voice and pace',
        fields: [
          { key: 'tool_earcon', kind: 'toggle', label: 'Tool blip', hint: 'A short tone when a tool starts.', value: on('tool_earcon') },
          { key: 'adaptive_endpointing', kind: 'toggle', label: 'Noise-adaptive pauses', hint: 'Wait longer when the room is noisy.', value: on('adaptive_endpointing') },
          { key: 'google_search', kind: 'toggle', label: 'Quick facts', hint: 'Google Search grounding, without a Hermes turn.', value: on('google_search') },
          { key: 'voice_approval', kind: 'toggle', label: 'Answer approvals by voice', hint: 'Say approve or deny. Use headphones.', value: on('voice_approval') },
          {
            key: 'turn_detection', kind: 'select', label: 'Turn taking', value: s.turn_detection || 'balanced',
            choices: [{ id: 'patient', label: 'Patient' }, { id: 'balanced', label: 'Balanced' }, { id: 'snappy', label: 'Snappy' }]
          }
        ]
      },
      {
        id: 'access',
        title: 'What the voice may do',
        fields: [
          { key: 'thread_control', kind: 'toggle', label: 'Threads and bots', hint: 'List, read, steer and stop them.', value: on('thread_control') },
          { key: 'mcp_tools', kind: 'toggle', label: 'MCP tools', hint: 'Use the servers connected to this profile.', value: on('mcp_tools') },
          { key: 'phone_tools', kind: 'toggle', label: 'iPhone tools', hint: 'Alarms, timers and reminders.', value: on('phone_tools') },
          { key: 'system_checks', kind: 'toggle', label: 'System checks', hint: 'Time, disk, memory, git status.', value: on('system_checks') },
          { key: 'readonly_shell', kind: 'toggle', label: 'Read-only commands', hint: 'macOS and Linux only.', value: on('readonly_shell') },
          { key: 'readonly_reviewer_model', kind: 'text', label: 'Safety reviewer', hint: 'Model that reviews read-only commands.', value: s.readonly_reviewer_model || 'gemini-3.5-flash-lite' },
          { key: 'share_chat_context', kind: 'toggle', label: 'Read the open chat', hint: 'The voice sees the chat on screen.', value: on('share_chat_context') }
        ]
      },
      {
        id: 'project',
        title: 'Project folder',
        fields: [
          { key: 'project_root', kind: 'text', label: 'Folder', hint: 'The only folder it can read or edit.', value: s.project_root || '' },
          { key: 'file_tools', kind: 'toggle', label: 'Read files and search', value: on('file_tools') },
          { key: 'file_edits', kind: 'toggle', label: 'Propose edits', hint: 'Nothing is written without your click.', value: on('file_edits') },
          { key: 'screen_look', kind: 'toggle', label: 'Look at the screen', hint: 'One screenshot, only when asked.', value: s.screen_look === true }
        ]
      },
      {
        id: 'memory',
        title: 'Memory and journal',
        fields: [
          {
            key: 'memory_provider', kind: 'select', label: 'Memory',
            value: (memory && memory.choice) || s.memory_provider || 'auto',
            choices: ((memory && memory.options) || ['auto']).map(id => ({ id, label: id === (memory && memory.effective) ? `${id} · in use` : id }))
          },
          { key: 'memory_project', kind: 'text', label: 'Memory project', value: s.memory_project || 'default' },
          { key: 'call_journal', kind: 'toggle', label: 'Call journal', hint: 'Carry work across calls.', value: on('call_journal') },
          { key: 'journal_project', kind: 'text', label: 'Journal project', hint: 'Kept apart from memory.', value: s.journal_project || 'hark' },
          { key: 'journal_window_minutes', kind: 'number', label: 'Journal window', hint: 'Minutes of history', min: 1, max: 120, value: num('journal_window_minutes', 10) }
        ]
      },
      {
        id: 'flow',
        title: 'Flow',
        fields: [
          { key: 'tool_queue', kind: 'toggle', label: 'Queue tool calls', hint: 'One at a time, in order.', value: on('tool_queue') },
          { key: 'tool_queue_depth', kind: 'number', label: 'Queue depth', min: 1, max: 32, value: num('tool_queue_depth', 8) },
          { key: 'job_history', kind: 'number', label: 'Jobs kept', min: 1, max: 20, value: num('job_history', 5) }
        ]
      }
    ]
  }
}

function harkClip(text, limit) {
  const s = String(text == null ? '' : text)
  return s.length <= limit ? s : `${s.slice(0, limit)} …`
}

function harkSquash(text) {
  return String(text == null ? '' : text).replace(/\s+/g, ' ').trim()
}

// Strip markdown so a Hermes reply reads as plain facts to the voice model.
function harkPlain(text) {
  return harkSquash(
    String(text || '')
      .replace(/```[\s\S]*?```/g, ' [code omitted] ')
      .replace(/`([^`]+)`/g, '$1')
      .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
      .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
      .replace(/^#{1,6}\s+/gm, '')
      .replace(/[*_~]{1,3}([^*_~]+)[*_~]{1,3}/g, '$1')
      .replace(/^\s*[-*+]\s+/gm, '• ')
  )
}

function harkBase64FromBytes(bytes) {
  let binary = ''
  const step = 0x8000

  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + step))
  }

  return btoa(binary)
}

function harkBytesFromBase64(b64) {
  const binary = atob(b64)
  const out = new Uint8Array(binary.length)

  for (let i = 0; i < binary.length; i += 1) {
    out[i] = binary.charCodeAt(i)
  }

  return out
}

function harkFloatToPcm16(float32) {
  const out = new Int16Array(float32.length)

  for (let i = 0; i < float32.length; i += 1) {
    const s = Math.max(-1, Math.min(1, float32[i]))
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff
  }

  return out
}

function harkRms(float32) {
  let sum = 0

  for (let i = 0; i < float32.length; i += 1) {
    sum += float32[i] * float32[i]
  }

  return Math.sqrt(sum / Math.max(1, float32.length))
}

// Linear resampler for mic input when the browser refuses a 16 kHz AudioContext.
function harkResample(input, fromRate, toRate) {
  if (fromRate === toRate) {
    return input
  }

  const ratio = fromRate / toRate
  const length = Math.floor(input.length / ratio)
  const out = new Float32Array(length)

  for (let i = 0; i < length; i += 1) {
    const pos = i * ratio
    const idx = Math.floor(pos)
    const frac = pos - idx
    const a = input[idx] || 0
    const b = input[idx + 1] === undefined ? a : input[idx + 1]
    out[i] = a + (b - a) * frac
  }

  return out
}

/** Condense a gateway transcript (session.history rows) into speakable lines. */
function harkCondense(messages, limit) {
  const out = []

  for (const m of messages || []) {
    const role = m && m.role

    if (role === 'tool') {
      out.push({ role: 'tool', text: `[${m.name || 'tool'} finished]` })
      continue
    }

    if (role !== 'user' && role !== 'assistant') {
      continue
    }

    let text = m.text
    if (text == null) {
      text = Array.isArray(m.content)
        ? m.content.map(p => (p && typeof p.text === 'string' ? p.text : '')).join(' ')
        : typeof m.content === 'string'
          ? m.content
          : ''
    }

    text = harkSquash(text)

    if (text) {
      out.push({ role, text: harkClip(text, 900) })
    }
  }

  return out.slice(-Math.max(1, Math.min(limit || 8, 30)))
}

// Tool symbols as line art in a -1..1 box. They are sampled into dots, so every symbol can be drawn
// by the same dots.
const GL_TAU = Math.PI * 2

function harkArc(x, y, rx, ry, from, to) {
  const points = []
  for (let i = 0; i <= 40; i += 1) {
    const a = from + ((to - from) * i) / 40
    points.push([x + Math.cos(a) * rx, y + Math.sin(a) * ry])
  }

  return points
}

function harkBox(l, t, r, b, c) {
  const q = Math.PI / 2

  return [...harkArc(r - c, t + c, c, c, -q, 0), ...harkArc(r - c, b - c, c, c, 0, q), ...harkArc(l + c, b - c, c, c, q, q * 2), ...harkArc(l + c, t + c, c, c, q * 2, q * 3), [r - c, t]]
}

function harkGear() {
  const points = []
  for (let i = 0; i <= 160; i += 1) {
    const a = (i / 160) * GL_TAU
    points.push([Math.cos(a), Math.sin(a)].map(v => v * (0.72 + 0.22 * Math.max(-1, Math.min(1, Math.sin(a * 8) * 3)))))
  }

  return points
}

const GL_SYMBOLS = {
  ring: [harkArc(0, 0, 0.8, 0.8, 0, GL_TAU)],
  idle: [harkArc(0, 0, 0.26, 0.26, 0, GL_TAU)],
  terminal: [harkBox(-0.92, -0.74, 0.92, 0.74, 0.16), [[-0.52, -0.32], [-0.12, 0], [-0.52, 0.32]], [[0.04, 0.34], [0.52, 0.34]]],
  web: [harkArc(0, 0, 0.94, 0.94, 0, GL_TAU), harkArc(0, 0, 0.4, 0.94, 0, GL_TAU), [[-0.94, 0], [0.94, 0]]],
  file: [[[0.2, -0.94], [-0.68, -0.94], [-0.68, 0.94], [0.68, 0.94], [0.68, -0.46], [0.2, -0.94], [0.2, -0.46], [0.68, -0.46]], [[-0.36, 0.06], [0.36, 0.06]], [[-0.36, 0.48], [0.36, 0.48]]],
  search: [harkArc(-0.16, -0.16, 0.66, 0.66, 0, GL_TAU), [[0.31, 0.31], [0.92, 0.92]]],
  memory: [harkArc(0, -0.62, 0.78, 0.3, 0, GL_TAU), [[-0.78, -0.62], [-0.78, 0.62]], [[0.78, -0.62], [0.78, 0.62]], harkArc(0, 0.62, 0.78, 0.3, 0, Math.PI), harkArc(0, 0, 0.78, 0.3, 0, Math.PI)],
  mcp: [[[-0.3, -0.96], [-0.3, -0.42]], [[0.3, -0.96], [0.3, -0.42]], [[-0.64, -0.42], [0.64, -0.42]], harkArc(0, -0.42, 0.64, 0.98, 0, Math.PI), [[0, 0.56], [0, 0.96]]],
  phone: [harkBox(-0.52, -0.96, 0.52, 0.96, 0.18), [[-0.16, -0.72], [0.16, -0.72]], [[-0.2, 0.72], [0.2, 0.72]]],
  agent: [harkArc(0, -0.46, 0.44, 0.44, 0, GL_TAU), harkArc(0, 0.94, 0.84, 0.92, Math.PI, GL_TAU), [[-0.84, 0.94], [0.84, 0.94]]],
  code: [[[-0.36, -0.62], [-0.94, 0], [-0.36, 0.62]], [[0.36, -0.62], [0.94, 0], [0.36, 0.62]], [[0.18, -0.8], [-0.18, 0.8]]],
  edit: [[[-0.8, 0.8], [-0.62, 0.2], [0.38, -0.8], [0.8, -0.38], [-0.2, 0.62], [-0.8, 0.8]], [[0.16, -0.58], [0.58, -0.16]]],
  browser: [harkBox(-0.94, -0.76, 0.94, 0.76, 0.14), [[-0.94, -0.34], [0.94, -0.34]], [[-0.5, 0.06], [0.5, 0.06]], [[-0.5, 0.38], [0.18, 0.38]]],
  screen: [harkBox(-0.94, -0.76, 0.94, 0.4, 0.1), [[0, 0.4], [0, 0.82]], [[-0.42, 0.82], [0.42, 0.82]]],
  pointer: [[[-0.5, -0.92], [-0.5, 0.6], [-0.12, 0.24], [0.14, 0.88], [0.42, 0.76], [0.14, 0.14], [0.62, 0.14], [-0.5, -0.92]]],
  image: [harkBox(-0.94, -0.76, 0.94, 0.76, 0.12), [[-0.94, 0.52], [-0.3, -0.1], [0.1, 0.3], [0.4, 0], [0.94, 0.52]], harkArc(0.42, -0.36, 0.16, 0.16, 0, GL_TAU)],
  eye: [harkArc(0, 0, 0.96, 0.54, 0, GL_TAU), harkArc(0, 0, 0.26, 0.26, 0, GL_TAU)],
  video: [harkBox(-0.94, -0.76, 0.94, 0.76, 0.14), [[-0.26, -0.38], [0.42, 0], [-0.26, 0.38], [-0.26, -0.38]]],
  audio: [[-0.8, 0.26], [-0.48, 0.6], [-0.16, 0.92], [0.16, 0.5], [0.48, 0.76], [0.8, 0.3]].map(([x, h]) => [[x, -h], [x, h]]),
  skill: [[[0, -0.6], [-0.4, -0.82], [-0.94, -0.72], [-0.94, 0.7], [-0.4, 0.6], [0, 0.82], [0.4, 0.6], [0.94, 0.7], [0.94, -0.72], [0.4, -0.82], [0, -0.6], [0, 0.82]]],
  todo: [-0.62, 0, 0.62].flatMap(y => [[[-0.88, y], [-0.7, y + 0.18], [-0.42, y - 0.2]], [[-0.16, y], [0.92, y]]]),
  clock: [harkArc(0, 0, 0.94, 0.94, 0, GL_TAU), [[0, -0.58], [0, 0], [0.4, 0.26]]],
  calendar: [harkBox(-0.84, -0.74, 0.84, 0.9, 0.12), [[-0.84, -0.3], [0.84, -0.3]], [[-0.42, -0.96], [-0.42, -0.54]], [[0.42, -0.96], [0.42, -0.54]], [[-0.42, 0.14], [0.42, 0.14]], [[-0.42, 0.5], [0.1, 0.5]]],
  board: [harkBox(-0.94, -0.84, -0.38, 0.84, 0.1), harkBox(-0.28, -0.84, 0.28, 0.3, 0.1), harkBox(0.38, -0.84, 0.94, 0.56, 0.1)],
  message: [harkBox(-0.94, -0.78, 0.94, 0.44, 0.24), [[-0.42, 0.44], [-0.52, 0.92], [0.04, 0.44]]],
  question: [harkArc(0, -0.42, 0.48, 0.48, Math.PI, Math.PI * 2.5), [[0, 0.06], [0, 0.34]], harkArc(0, 0.72, 0.1, 0.1, 0, GL_TAU)],
  folder: [[[-0.94, -0.64], [-0.34, -0.64], [-0.14, -0.38], [0.94, -0.38], [0.94, 0.76], [-0.94, 0.76], [-0.94, -0.64]]],
  home: [[[-0.94, -0.04], [0, -0.9], [0.94, -0.04]], [[-0.66, -0.24], [-0.66, 0.86], [0.66, 0.86], [0.66, -0.24]], [[-0.2, 0.86], [-0.2, 0.28], [0.2, 0.28], [0.2, 0.86]]],
  tool: [harkGear(), harkArc(0, 0, 0.3, 0.3, 0, GL_TAU)]
}

// First match wins, so the more specific names come first.
const GL_TOOL_SYMBOLS = [
  ['mcp', /mcp|connection/],
  ['calendar', /calendar|reminder/],
  ['clock', /alarm|cron|schedule|timer/],
  ['phone', /mobile|phone/],
  ['home', /^ha_|home/],
  ['board', /kanban/],
  ['todo', /todo|task_list/],
  ['agent', /delegate|subagent|agent/],
  ['skill', /skill|catalog/],
  ['memory', /memory|recall|session_search/],
  ['question', /clarify/],
  ['message', /message|discord|^yb_|slack|telegram|whatsapp|email|comment|send_/],
  ['folder', /drive|feishu_doc|folder/],
  ['video', /video/],
  ['eye', /vision/],
  ['image', /image/],
  ['audio', /speech|tts|audio|transcri/],
  ['pointer', /computer_use|gui_tour/],
  ['browser', /browser/],
  ['web', /web|fetch|http/],
  ['search', /search|grep|find/],
  ['terminal', /terminal|shell|bash|process/],
  ['code', /execute_code|python|code/],
  ['screen', /desktop|window|pane|preview|theme|tip/],
  ['edit', /patch|edit|write/],
  ['file', /file|(^|_)read/]
]

function harkSymbolFor(name) {
  const n = String(name || '').toLowerCase()
  const match = GL_TOOL_SYMBOLS.find(([, pattern]) => pattern.test(n))

  return match ? match[0] : 'tool'
}

// Easing for the messenger's hop. All take 0..1 and clamp outside it.
const harkSmooth = x => (x <= 0 ? 0 : x >= 1 ? 1 : x * x * (3 - 2 * x))
const harkSpring = x => (x <= 0 ? 0 : x >= 1 ? 1 : 1 - Math.exp(-6 * x) * Math.cos(7 * x))


// The one wording for the call's phase, shared by both shells so they cannot drift.
function harkTaskQueue(call) {
  if (!call) {
    return []
  }

  const rows = []
  const jobs = call.jobs || []
  const activities = call.activity || []

  jobs.forEach(job => {
    rows.push({
      id: `job:${job.id}`,
      title: job.request || 'Hermes task',
      detail: job.status === 'working' && job.lastTool ? `Using ${job.lastTool}` : job.result || '',
      status: job.status === 'working' ? 'working' : job.status === 'failed' ? 'failed' : 'done'
    })
  })

  activities.forEach(item => rows.push({
    id: `activity:${item.id}`,
    title: item.label || item.name || 'Tool call',
    detail: item.detail || '',
    status: item.status === 'running' ? 'working' : item.status === 'error' ? 'failed' : 'done'
  }))

  ;((call.toolQueue && call.toolQueue.waiting) || []).forEach((name, index) => rows.push({
    id: `queued:${index}:${name}`,
    title: name,
    detail: 'Waiting to run',
    status: 'queued'
  }))

  return rows
}

function harkPhaseLabel(call) {
  if (!call) {
    return 'Ready'
  }
  switch (call.phase) {
    case 'connecting':
      return 'Connecting…'
    case 'reconnecting':
      return 'Reconnecting…'
    case 'error':
      return 'Call failed'
    case 'ending':
      return 'Ending…'
    case 'live': {
      if (call.muted) {
        return call.pausedUntil ? 'Paused' : 'Muted'
      }
      const running = (call.jobs || []).filter(j => j.status === 'working').length
      if (running > 1) {
        return `${running} jobs running`
      }
      if (call.modelSpeaking) {
        return 'Speaking'
      }
      if (call.delegation && call.delegation.approval) {
        return `${call.agentName} needs you`
      }
      if (call.delegation && call.delegation.status === 'working') {
        return `${call.agentName} is working`
      }
      return call.userSpeaking ? 'Hearing you' : 'Listening'
    }
    default:
      return 'Ready'
  }
}

// `n` points spaced evenly along a symbol's lines.
function harkSample(kind, n) {
  const segments = []
  let total = 0
  for (const path of GL_SYMBOLS[kind]) {
    for (let i = 1; i < path.length; i += 1) {
      const length = Math.hypot(path[i][0] - path[i - 1][0], path[i][1] - path[i - 1][1])
      if (length > 0) {
        segments.push({ a: path[i - 1], b: path[i], length, start: total })
        total += length
      }
    }
  }
  const points = []
  let k = 0
  for (let i = 0; i < n; i += 1) {
    const at = ((i + 0.5) * total) / n
    while (k < segments.length - 1 && segments[k].start + segments[k].length < at) {
      k += 1
    }
    const { a, b, length, start } = segments[k]
    const f = (at - start) / length
    points.push([a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f])
  }

  return points
}

// The call's visual, drawn with one fixed set of dots that are never added or removed. They form a
// sphere that follows both voices. While Hermes works the sphere opens into a ring of six circles
// around a still disc of dots. Six shapes spin through that disc, swelling the dots they pass over,
// and every few seconds swap places through the middle. One group of dots, the messenger, draws
// each tool's symbol: on the next tool it breathes in and flies to the centre as a ball, where it
// sinks into one of the six shapes. That shape swells and swings round, widening like a rider on a
// roundabout, and flings the ball out to the next circle, where it opens and leaves a sparse echo
// behind. The circles turn slowly, each rim bounces when the messenger lands, and a tool the safety
// layers refused turns red where it lands.
function harkCreateOrb() {
  const NODES = 6
  const BLOBS = 6
  const NODE_AT = 0.345
  const NODE_SIZE = 0.118
  const CORE_AT = 0.122
  const CORE_SPAN = 0.195
  const TURN = GL_TAU / 5.4 // radians a second
  const SPINNING = 6
  const SWAPPING = 3.2
  const HOP = 2.7 // seconds for the messenger's whole trip, from leaving one circle to opening in the next
  const SCATTER = 0.1 // seconds of difference between its dots, so it moves as a loose group
  const LANDS = 2.4 // seconds until a symbol has opened
  let dots = []
  let plan = { carry: 0, echo: 0, rim: 0, core: 0 }
  let clock = 0
  let t = 0
  let sphereTurn = 0
  let ringTurn = 0
  let morph = 0
  let mic = 0
  let voice = 0
  let seen = 0
  let slots = []
  let active = 0
  let carryCells = []
  let order = [0, 1, 2, 3, 4, 5]
  let cycle = 0
  let tails = []
  let relayTurn = 0
  let sent = -9
  let rider = 0 // the shape that takes the messenger round
  let sweep = 0
  let seat = 0 // the rider's place on the ring when the trip began; swaps mustn't move the ball

  function layout(small) {
    plan = small ? { carry: 30, echo: 12, rim: 6, core: 60 } : { carry: 132, echo: 44, rim: 22, core: 520 }
    const count = plan.carry + (plan.echo + plan.rim) * NODES + plan.core
    carryCells = harkSample('ring', plan.carry)
    dots = []
    for (let i = 0; i < count; i += 1) {
      const y = 1 - (2 * (i + 0.5)) / count
      const r = Math.sqrt(1 - y * y)
      const a = i * 2.39996
      const d = { x: Math.cos(a) * r, y, z: Math.sin(a) * r, delay: ((i * 7) % 23) / 23, rx: null, ry: 0, qx: 0, qy: 0, swell: 0, k: 0, strength: 0.16, flight: null }
      // Roles are spread evenly over the sphere so it looks the same whichever dots end up where.
      const role = (i * 223) % count
      if (role < plan.carry) {
        d.role = 'carry'
        d.k = role
      } else if (role < plan.carry + plan.echo * NODES) {
        d.role = 'echo'
        d.node = (role - plan.carry) % NODES
        d.k = Math.floor((role - plan.carry) / NODES)
      } else if (role < plan.carry + (plan.echo + plan.rim) * NODES) {
        const n = role - plan.carry - plan.echo * NODES
        d.role = 'rim'
        d.node = n % NODES
        d.around = (Math.floor(n / NODES) / plan.rim) * GL_TAU
      } else {
        const n = role - plan.carry - (plan.echo + plan.rim) * NODES
        const pack = Math.sqrt((n + 0.5) / plan.core) * CORE_SPAN
        d.role = 'core'
        d.rx = Math.cos(n * 2.39996) * pack
        d.ry = Math.sin(n * 2.39996) * pack
        // Most of these sit on an inner shell of the sphere, so it keeps its airy look.
        d.x *= 0.6
        d.y *= 0.6
        d.z *= 0.6
      }
      dots.push(d)
    }
  }

  const nodeAt = n => {
    const a = (n / NODES) * GL_TAU - Math.PI / 2 + relayTurn

    return [Math.cos(a) * NODE_AT, Math.sin(a) * NODE_AT]
  }

  // Calls the messenger back through the orb from wherever each dot is, so nothing jumps. (hx, hy)
  // is the middle of the shape it is leaving.
  function send(hx, hy) {
    sent = t
    // The shape about two thirds of a lap behind the next circle takes it, so every ride is similar.
    const [nx, ny] = nodeAt(active)
    const start = Math.atan2(ny, nx) - 4
    rider = order.reduce((best, _, b) => (Math.abs(wrap(ringAngle(b) - start)) < Math.abs(wrap(ringAngle(best) - start)) ? b : best), 0)
    seat = (order[rider] / BLOBS) * GL_TAU
    sweep = (((Math.atan2(ny, nx) - ringAngle(rider)) % GL_TAU) + GL_TAU) % GL_TAU
    for (const d of dots) {
      if (d.role === 'carry' && d.rx !== null) {
        d.flight = { hx, hy, ox: d.rx, oy: d.ry, start: t + (((d.k * 37) % 41) / 41) * SCATTER }
      }
    }
  }

  const ringAngle = b => ringTurn + (order[b] / BLOBS) * GL_TAU
  const wrap = a => Math.atan2(Math.sin(a), Math.cos(a))
  // How far the messenger has sunk into its shape, `raw` 0..1 through the trip.
  const carried = raw => harkSmooth((raw - 0.24) / 0.09) * (1 - harkSmooth((raw - 0.66) / 0.07))

  // The ball's path to the circle at (nx, ny): it meets its shape on the ring, swings round with it,
  // widening, and leaves on the curve at that circle's angle.
  function ballAt(raw, nx, ny) {
    const exit = Math.atan2(ny, nx)
    const from = ringTurn + seat
    const x = Math.min(1, Math.max(0, (raw - 0.3) / 0.46))
    const a = from + (sweep + wrap(exit - from - sweep)) * harkSmooth(x ** 1.25)
    const ride = CORE_AT * (1 + 0.28 * harkSmooth((raw - 0.42) / 0.3))
    const r = ride + (NODE_AT - ride) * harkSpring((raw - 0.71) / 0.2)

    return [Math.cos(a) * r, Math.sin(a) * r, a, Math.sin(x * Math.PI)]
  }

  // Where a messenger dot is, `raw` 0..1 through its trip out to (tx, ty) in the circle at (nx, ny).
  function journey(f, raw, tx, ty, nx, ny, cx, cy) {
    const breath = 1 - 0.13 * Math.sin(Math.min(1, Math.max(0, raw / 0.12)) * Math.PI)
    const leftX = f.hx + (f.ox - f.hx) * breath
    const leftY = f.hy + (f.oy - f.hy) * breath
    const gather = harkSmooth((raw - 0.07) / 0.25)
    const [bx, by, a, speed] = ballAt(raw, nx, ny)
    // The ball tightens just before it is flung, and stretches along its path as it rides.
    const ball = 0.026 * (1 - 0.35 * Math.sin(Math.min(1, Math.max(0, (raw - 0.6) / 0.08)) * Math.PI))
    const pull = (cy * Math.cos(a) - cx * Math.sin(a)) * ball * 1.8 * speed
    const ix = bx + cx * ball - Math.sin(a) * pull
    const iy = by + cy * ball + Math.cos(a) * pull
    const heldX = leftX + (ix - leftX) * gather
    const heldY = leftY + (iy - leftY) * gather
    const open = harkSpring((raw - 0.83) / 0.17)

    return [heldX + (tx - bx - cx * ball) * open, heldY + (ty - by - cy * ball) * open]
  }

  function record(s) {
    if (s.tools < seen) {
      const [hx, hy] = nodeAt(active)
      seen = 0
      slots = []
      active = 0
      carryCells = harkSample('ring', plan.carry)
      send(hx, hy)
    }
    // Tools can fire faster than the messenger travels: it finishes its trip, then takes the latest.
    if (s.tools === seen || t - sent < HOP * 0.92) {
      return
    }
    const names = s.names || []
    for (let n = seen; n < s.tools; n += 1) {
      const name = String(names[names.length - (s.tools - n)] || '')
      const old = slots[n % NODES]
      slots[n % NODES] = { kind: harkSymbolFor(name.replace('!', '')), blocked: name.startsWith('!'), was: old ? old.kind : 'ring', order: n, ready: t + LANDS }
    }
    const last = (s.tools - 1) % NODES
    const [hx, hy] = seen ? nodeAt(active) : [0, 0]
    active = last
    carryCells = harkSample(slots[last].kind, plan.carry)
    seen = s.tools
    send(hx, hy)
  }

  const crossing = n => [[n % BLOBS, (n + 3) % BLOBS, 0], [(n + 1) % BLOBS, (n + 4) % BLOBS, 0.3]]
  const partner = (pairs, place) => pairs.find(p => p[0] === place || p[1] === place)

  // Where the six blobs are now: { x, y, r } in fractions of the canvas.
  function blobs(swapping, u) {
    const size = a => 0.02 + 0.026 * Math.pow(0.5 + 0.5 * Math.cos(a - ringTurn * 1.3), 1.5)
    const radius = CORE_AT * (1 + voice * 0.1 - mic * 0.07 - (swapping ? 0.16 * Math.sin(u * Math.PI) : 0))
    const spot = n => {
      const a = ringTurn + (n / BLOBS) * GL_TAU

      return { x: Math.cos(a) * radius, y: Math.sin(a) * radius, r: size(a) }
    }
    // Two opposite pairs cross per swap, the second a beat behind; the pairs move round each time.
    const pairs = crossing(cycle)

    return order.map(place => {
      const here = spot(place)
      const pair = swapping && partner(pairs, place)
      if (!pair) {
        return here
      }
      const there = spot(pair[0] === place ? pair[1] : pair[0])
      const k = Math.min(1, Math.max(0, (u - pair[2]) / 0.7))
      const e = k * k * k * (k * (6 * k - 15) + 10)
      const bow = Math.sin(e * Math.PI) * 0.17 // pairs pass side by side, not through each other

      return {
        x: here.x + (there.x - here.x) * e - (there.y - here.y) * bow,
        y: here.y + (there.y - here.y) * e + (there.x - here.x) * bow,
        r: (here.r + (there.r - here.r) * e) * (1 + 0.3 * Math.sin(e * Math.PI))
      }
    })
  }

  // The shapes as a field: each has a lagging tail, which stretches it along its path, and shapes
  // that come close neck together.
  // Returns [strength, pullX, pullY] at a point on the disc.
  function fieldOf(at, grow, follow) {
    const sources = []
    at.forEach((b, i) => {
      const tail = tails[i] || (tails[i] = { x: b.x, y: b.y })
      tail.x += (b.x - tail.x) * follow
      tail.y += (b.y - tail.y) * follow
      const stretch = Math.hypot(tail.x - b.x, tail.y - b.y)
      if (stretch > b.r * 1.3) {
        tail.x = b.x + ((tail.x - b.x) * b.r * 1.3) / stretch
        tail.y = b.y + ((tail.y - b.y) * b.r * 1.3) / stretch
      }
      const reach = (b.r * grow * 1.6) ** 2
      sources.push([b.x, b.y, reach], [tail.x, tail.y, reach])
    })

    return (x, y) => {
      let v = 0
      let px = 0
      let py = 0
      for (const [sx, sy, reach] of sources) {
        const q = 1 - ((x - sx) ** 2 + (y - sy) ** 2) / (reach || 1e-6)
        if (q > 0) {
          v += q * q
          px += (sx - x) * q * q
          py += (sy - y) * q * q
        }
      }

      return [v, px, py]
    }
  }

  // `s` is { input, output, phase, working, tools, names, color, reduced, now }; `now` is the
  // animation frame's timestamp in ms, so the motion keeps the same pace on 60 and 120 Hz screens.
  function draw(g, w, s) {
    const small = w < 140
    if (!dots.length || small !== (plan.blob === 6)) {
      layout(small)
    }
    const now = Number.isFinite(s.now) ? s.now / 1000 : clock + 1 / 60
    const dt = Math.min(0.05, Math.max(0, now - clock))
    clock = now
    t += dt
    const step = k => 1 - Math.pow(1 - k, dt * 60)
    const pace = s.reduced ? 0.25 : 1
    const live = s.phase === 'live'
    const waiting = s.phase === 'connecting' || s.phase === 'reconnecting'
    mic += ((live ? s.input : 0) - mic) * step(0.1)
    voice += ((live ? s.output : 0) - voice) * step(0.07)
    morph += ((s.working ? 1 : 0) - morph) * step(0.028)
    sphereTurn += dt * pace * (waiting ? 0.5 : 0.22)
    record(s)

    // Spin, then swap. The ring eases almost to a stop for the swap, as the iPhone's does.
    const period = SPINNING + SWAPPING
    const nextCycle = s.reduced ? cycle : Math.floor(t / period)
    if (nextCycle !== cycle) {
      const pairs = crossing(cycle)
      order = order.map(place => {
        const pair = partner(pairs, place)

        return pair ? (pair[0] === place ? pair[1] : pair[0]) : place
      })
      cycle = nextCycle
    }
    const into = t % period
    const swapping = !s.reduced && into > SPINNING
    const u = swapping ? (into - SPINNING) / SWAPPING : 0
    ringTurn += dt * TURN * pace * (swapping ? 1 - 0.75 * Math.sin(u * Math.PI) : 1)
    const grown = Math.min(1, Math.max(0, (morph - 0.5) / 0.45))
    const trip = (t - sent) / HOP
    const [targetX, targetY] = nodeAt(active)
    // The carrying shape swells as the ball sinks in, then slides back to its place once it's gone.
    const shapes = blobs(swapping, u)
    const [ballX, ballY] = ballAt(Math.min(trip, 0.7), targetX, targetY)
    const holding = harkSmooth((trip - 0.24) / 0.09) * (1 - harkSmooth((trip - 0.7) / 0.28))
    const full = carried(trip)
    const shape = shapes[rider]
    shapes[rider] = { x: shape.x + (ballX - shape.x) * holding, y: shape.y + (ballY - shape.y) * holding, r: shape.r + (0.045 - shape.r) * Math.max(full, holding * 0.4) }
    const field = fieldOf(shapes, grown * grown * (3 - 2 * grown), step(0.1))

    const c = w / 2
    const unit = w / 280
    const radius = w * 0.31 * (1 - mic * 0.1 + voice * 0.07 + (waiting ? 0.02 * Math.sin(t * 2.5) : 0))
    const cos = Math.cos(sphereTurn)
    const sin = Math.sin(sphereTurn)
    relayTurn += dt * pace * 0.07
    // Before the first tool the messenger waits inside the orb.
    const [ax, ay] = seen ? nodeAt(active) : [0, 0]
    const carrySize = seen ? NODE_SIZE : 0.024
    const cells = {}
    const echoCells = kind => cells[kind] || (cells[kind] = harkSample(kind, plan.echo))
    g.clearRect(0, 0, w, w)
    g.fillStyle = s.color

    for (const d of dots) {
      const px = d.x * cos + d.z * sin
      const pz = -d.x * sin + d.z * cos
      const wave = s.reduced ? 1 : 1 + voice * 0.07 * Math.sin(d.y * 5 - t * 3) - mic * 0.07 * Math.sin(d.y * 4 + t * 2.4)
      const depth = (pz + 1) / 2
      const sx = c + px * radius * wave
      const sy = c + d.y * radius * wave
      const k = Math.min(1, Math.max(0, morph * 1.5 - d.delay * 0.5))
      const m = k * k * (3 - 2 * k)
      let size
      let alpha
      let wobble = 0
      // A refused tool lands blue, then turns red with a short shiver.
      const owner = d.role === 'carry' ? slots[active] : d.role === 'core' ? null : slots[d.node]
      const refused = owner && owner.blocked ? harkSmooth((t - owner.ready) / 0.4) : 0
      const shiver = refused > 0 && refused < 1 ? 0.004 * Math.sin(t * 46) : 0

      if (d.role === 'core') {
        // Dots lean towards a passing shape and swell and fade gradually, so the shape flows through
        // the disc instead of stepping from dot to dot.
        const [v, pullX, pullY] = field(d.rx, d.ry)
        d.swell += (harkSmooth((v - 0.12) / 0.6) - d.swell) * step(0.14)
        d.qx += (pullX * 0.26 - d.qx) * step(0.14)
        d.qy += (pullY * 0.26 - d.qy) * step(0.14)
        size = 0.5 + d.swell * 1.85
        alpha = 0.13 + d.swell * 0.82
      } else if (d.role === 'echo') {
        const slot = slots[d.node]
        const kind = !slot ? 'idle' : t >= slot.ready ? slot.kind : slot.was === 'ring' ? 'idle' : slot.was
        const [nx, ny] = nodeAt(d.node)
        const [cx, cy] = echoCells(kind)[d.k]
        wobble = 1
        const tx = nx + cx * NODE_SIZE
        const ty = ny + cy * NODE_SIZE
        if (d.rx === null) {
          d.rx = tx
          d.ry = ty
        }
        d.rx += (tx - d.rx) * step(0.05)
        d.ry += (ty - d.ry) * step(0.05)
        const fresh = slot && t >= slot.ready ? Math.max(0.24, 0.8 - (seen - 1 - slot.order) * 0.12) : 0.2
        d.strength += (fresh - d.strength) * step(0.03)
        size = 0.86
        alpha = d.strength
      } else if (d.role === 'rim') {
        // A small wave always runs round the rim; the landing adds a bounce that dies away.
        const slot = slots[d.node]
        const since = slot ? t - slot.ready : -1
        const kick = since > 0 ? 0.2 * Math.exp(-2.4 * since) * Math.cos(8 * since) : 0
        const live = d.node === active && s.working
        const a = d.around + t * (d.node % 2 ? -0.16 : 0.16)
        const bounce = (live ? 0.05 : 0.025) * Math.sin(d.around * 3 - t * 2.6) + kick
        const [nx, ny] = nodeAt(d.node)
        d.rx = nx + Math.cos(a) * NODE_SIZE * (1.12 + bounce)
        d.ry = ny + Math.sin(a) * NODE_SIZE * (1.12 + bounce)
        d.strength += ((live ? 0.8 : slot ? 0.42 : 0.24) - d.strength) * step(0.04)
        size = 0.95
        alpha = d.strength
      } else {
        const [cx, cy] = carryCells[d.k]
        const tx = ax + cx * carrySize
        const ty = ay + cy * carrySize
        const f = d.flight
        const raw = f ? (t - f.start) / HOP : 1
        if (raw >= 1) {
          d.flight = null
        }
        if (!d.flight || d.rx === null) {
          d.rx = tx
          d.ry = ty
        } else if (raw > 0) {
          [d.rx, d.ry] = journey(f, raw, tx, ty, ax, ay, cx, cy)
        }
        const sunk = f ? carried(raw) : 0
        size = 0.92 * (1 - 0.6 * sunk)
        alpha = 0.95 * (1 - 0.96 * sunk)
        wobble = 1
      }

      // Symbols are never quite still: each one floats gently as a whole.
      const home = d.role === 'echo' ? d.node : active
      const driftX = d.qx + wobble * 0.0065 * Math.sin(t * 0.9 + home * 1.7)
      const driftY = d.qy + wobble * 0.0065 * Math.cos(t * 0.75 + home * 2.3)
      const inner = d.role === 'core' ? 0.22 : 1
      const r = (0.7 + depth * 1.9) * inner * (1 - m) + size * m
      g.globalAlpha = Math.max(0.04, Math.min(1, (0.14 + depth * 0.8) * inner * (1 - m) + alpha * m))
      g.beginPath()
      g.arc(sx + (c + (d.rx + driftX + shiver) * w - sx) * m, sy + (c + (d.ry + driftY) * w - sy) * m, Math.max(0.3, r) * unit, 0, GL_TAU)
      g.fill()
      if (refused > 0) {
        g.fillStyle = s.danger || '#d23a44'
        g.globalAlpha *= refused * m
        g.fill()
        g.fillStyle = s.color
      }
    }
    g.globalAlpha = 1
  }

  return { draw }
}

// ── tools: everything the voice model can call ──────────────────────────────────────────────────

function harkTools(env, store, link, wire) {
  const { state, set, log, nextId, addTranscript, addActivity, finishActivity, emit } = store
  const { send, queueNotice, session: sessionInfo } = link

  let mcpCache = null
  let mcpBrief = []

  let pauseTimer = 0
  const threadIndex = new Map() // thread id → { liveId, storedId, profile, title, kind }

  // Tools for the orb, in the order they happened. A leading ! marks one the safety layers refused.
  const orbTools = []
  let approvalWait = 0
  let refusedAt = 0

  function visual() {
    const d = state.delegation
    const working = Boolean(d && d.status === 'working')
    const active = state.phase === 'live' && (working || Date.now() - refusedAt < 5500)
    if (!active) {
      orbTools.length = 0 // the orb is a clean sphere again, ready for the next job
    }

    return { working: active, tools: orbTools.length, names: orbTools.slice(-6) }
  }

  async function loadMcpCatalog(force) {
    if (!force && mcpCache && harkNow() - mcpCache.at < 60000) {
      return mcpCache.servers
    }

    const sid = (env.focus && env.focus().sessionId) || ''
    const [shown, status] = await Promise.all([
      env.rpc('tools.show', sid ? { session_id: sid } : {}, 15000),
      env.rpc('mcp.servers.status', {}, 10000).catch(() => null)
    ])
    const states = new Map(((status && status.servers) || []).map(row => [row.name, row]))
    const servers = ((shown && shown.sections) || [])
      .filter(section => String(section.name || '').startsWith('mcp-'))
      .map(section => {
        const name = section.name.slice(4)
        const row = states.get(name)

        return {
          server: name,
          status: row ? row.status : 'connected',
          tools: (section.tools || []).map(t => ({ name: t.name, description: harkClip(t.description || '', 160) }))
        }
      })

    // Configured servers that are not exposed right now (failed, needs sign-in, disabled).
    for (const [name, row] of states) {
      if (!servers.some(s => s.server === name)) {
        servers.push({ server: name, status: row.needs_auth ? 'needs sign-in' : row.status, tools: [] })
      }
    }

    mcpCache = { at: harkNow(), servers }

    return servers
  }

  function mcpToolKnown(name) {
    return Boolean(mcpCache && mcpCache.servers.some(s => s.tools.some(t => t.name === name)))
  }

  // ── tools ────────────────────────────────────────────────────────────────────────────────────

  const cancelledCalls = new Set()

  // ── tool queue ───────────────────────────────────────────────────────────────────────────────
  // Gemini sends several calls in one frame and more while one runs. Running them in arrival
  // order is what makes a check made right after a request see it.
  const toolQueue = []
  let toolRunning = false

  function queueConfig() {
    const cfg = (sessionInfo && sessionInfo()) || {}
    const depth = Number(cfg.tool_queue_depth)

    return { on: cfg.tool_queue !== false, max: depth > 0 ? Math.floor(depth) : 8 }
  }

  function jobCap() {
    const n = Number(((sessionInfo && sessionInfo()) || {}).job_history)

    return n > 0 ? Math.floor(n) : 5
  }

  function queueSnapshot() {
    return { running: toolRunning, depth: toolQueue.length, waiting: toolQueue.map(c => c.name) }
  }

  function queueChanged() {
    set({ toolQueue: queueSnapshot() })
  }

  function enqueueTool(call) {
    const { on, max } = queueConfig()

    if (!on) {
      void runTool(call)

      return
    }

    if (toolQueue.length >= max) {
      harkEvent(env, { event: 'tool.queued', tool: call.name, status: 'refused', depth: toolQueue.length })
      send({ toolResponse: { functionResponses: [{ id: call.id, name: call.name,
        response: { error: `The tool queue is full (${max} waiting). Nothing ran; try again when it drains.` } }] } })

      return
    }

    toolQueue.push(call)
    queueChanged()
    harkEvent(env, { event: 'tool.queued', tool: call.name, depth: toolQueue.length })
    void drainTools()
  }

  async function drainTools() {
    if (toolRunning) {
      return
    }

    toolRunning = true
    try {
      while (toolQueue.length) {
        const call = toolQueue.shift()
        queueChanged()
        try {
          await runTool(call)
        } catch (error) {
          log('warn', `tool ${call.name} failed: ${(error && error.message) || error}`)
        }
      }
    } finally {
      toolRunning = false
      queueChanged()
    }
  }

  // A cancelled call that has not started yet leaves the queue silently: Gemini expects no
  // response for a cancelled call.
  function cancelQueuedTool(id) {
    const at = toolQueue.findIndex(c => c.id === id)

    if (at < 0) {
      return false
    }

    toolQueue.splice(at, 1)
    queueChanged()

    return true
  }

  // A reconnect starts a new socket: calls queued for the old one can never be answered, and a
  // running one must not leave the queue believing it is still busy.
  function clearToolQueue() {
    toolQueue.length = 0
    toolRunning = false
    queueChanged()
  }

  function routeOf(name) {
    const tools = (sessionInfo() && sessionInfo().tools) || []
    const hit = tools.find(t => t.name === name)

    return hit ? hit.where : ''
  }

  async function runTool(call) {
    const name = call.name
    const args = call.args || {}
    const label = (TOOL_LABELS[name] || name).replace('Hermes', state.agentName)
    const item = addActivity(name, label, 'running', summariseArgs(name, args))
    const startedAt = harkNow()
    const call_session = sessionInfo && sessionInfo()
    if ((!call_session || call_session.tool_earcon !== false) && wire.cue) {
      wire.cue()
    }
    // Every routing decision is recorded, on the host's log and as one JSON line, so a real call
    // can be measured afterwards against bench/cases.json instead of being judged by ear.
    log('info', `tool ${name} ${harkClip(JSON.stringify(args || {}), 200)}`)
    harkEvent(env, {
      event: 'tool.start',
      tool: name,
      args,
      job: (state.delegation && state.delegation.id) || '',
      session: (state.delegation && state.delegation.sessionId) || ''
    })
    let result

    try {
      const where = routeOf(name)

      if (where === 'server') {
        const body = { name, args }
        if (name === 'run_readonly') {
          // The reviewer judges the command against what was actually said on this call.
          body.context = {
            transcript: state.transcript.slice(-16).map(t => ({ role: t.role, text: harkClip(t.text, 400) }))
          }
        }
        const response = await env.rest('/tool', { method: 'POST', body })
        result = (response && response.result) || { error: 'no result' }
      } else if (where === 'client' || where === 'call') {
        const handler = CLIENT_TOOLS[name]
        result = handler ? await handler(args, item) : { error: `${name} is not available here` }
      } else {
        result = { error: `Unknown tool ${name}` }
      }
    } catch (error) {
      result = { error: harkClip((error && error.message) || String(error), 300) }
    }

    if (result && result.edit_approval) {
      set({ editApproval: result.edit_approval })
    }

    if (result && result.refused) {
      orbTools.push(name === 'run_readonly' ? '!terminal' : '!read_file')
      refusedAt = Date.now()
      // A refused command is a safety outcome, not a crash: show which layer said no and why.
      finishActivity(item, 'error', `Refused (${result.layer === 'review' ? 'safety review' : 'rules'}): ${harkClip(result.reason || '', 160)}`)
    } else {
      finishActivity(item, result && result.error ? 'error' : 'done', result && result.error ? String(result.error) : item.detail)
    }

    if (cancelledCalls.has(call.id)) {
      cancelledCalls.delete(call.id)

      return
    }

    harkEvent(env, {
      event: 'tool.end',
      tool: name,
      status: result && result.refused ? 'refused' : result && result.error ? 'error' : 'ok',
      detail: result && result.error ? harkClip(String(result.error), 200) : undefined,
      ms: harkNow() - startedAt,
      job: (state.delegation && state.delegation.id) || ''
    })
    if (wire.noteToolWait) {
      wire.noteToolWait(harkNow() - startedAt)
    }
    send({ toolResponse: { functionResponses: [{ id: call.id, name, response: limitResult(result) }] } })
  }

  function limitResult(result) {
    const json = JSON.stringify(result == null ? {} : result)

    if (json.length <= 7000) {
      return typeof result === 'object' && result !== null ? result : { result }
    }

    return { result: `${json.slice(0, 7000)} …[truncated]` }
  }

  function summariseArgs(name, args) {
    if (args.command) {
      return harkClip(args.command, 120)
    }
    if (args.tool) {
      return harkClip(`${args.tool}${args.goal ? ` · ${args.goal}` : ''}`, 120)
    }
    if (name === 'ask_hermes') {
      return harkClip(args.request || '', 140)
    }
    if (args.query) {
      return harkClip(args.query, 120)
    }
    if (args.message) {
      return harkClip(args.message, 120)
    }
    if (args.persona) {
      return String(args.persona)
    }
    if (args.voice) {
      return String(args.voice)
    }
    if (args.check) {
      return String(args.check)
    }
    return args.thread_id ? `thread ${String(args.thread_id).slice(0, 12)}` : ''
  }

  const TOOL_LABELS = {
    look: 'Looked at the screen',
    ask_hermes: 'Asked Hermes',
    check_hermes: 'Checked progress',
    cancel_hermes: 'Stopped Hermes',
    list_threads: 'Listed threads',
    read_thread: 'Read a thread',
    message_thread: 'Messaged a thread',
    stop_thread: 'Stopped a thread',
    list_subagents: 'Listed subagents',
    steer_subagent: 'Steered a subagent',
    recall_memory: 'Searched memory',
    search_conversations: 'Searched past chats',
    system_check: 'System check',
    run_readonly: 'Ran a read-only command',
    mobile_alarm_create: 'Set an alarm',
    mobile_timer_start: 'Started a timer',
    mobile_alarms_list: 'Listed alarms',
    mobile_alarm_cancel: 'Cancelled an alarm',
    mobile_reminder_create: 'Created a reminder',
    mobile_reminders_list: 'Read reminders',
    mobile_reminder_complete: 'Completed a reminder',
    mobile_request_result: 'Checked with the phone',
    list_mcp_tools: 'Listed MCP tools',
    use_mcp_tool: 'Used an MCP tool',
    agents_overview: 'Looked at your agents',
    end_call: 'Ending call',
    pause_listening: 'Paused listening',
    switch_persona: 'Switching persona',
    change_voice: 'Changing voice'
  }

  // ── Hermes delegation ────────────────────────────────────────────────────────────────────────

  async function resolveTarget(threadId) {
    if (threadId) {
      const known = threadIndex.get(String(threadId))
      if (known && known.liveId) {
        return { sessionId: known.liveId, viaComposer: false }
      }
      if (known && known.storedId && !known.profile) {
        const resumed = await env.rpc('session.resume', { session_id: known.storedId, omit_messages: true, inline_images: false }, 60000)
        const liveId = resumed && resumed.session_id
        if (liveId) {
          known.liveId = liveId

          return { sessionId: liveId, viaComposer: false }
        }
      }

      return { sessionId: String(threadId), viaComposer: false }
    }

    const focus = (env.focus && env.focus()) || {}

    if (focus.sessionId) {
      return { sessionId: focus.sessionId, viaComposer: Boolean(env.submitToChat) }
    }

    if (env.ensureSession) {
      const created = await env.ensureSession()

      if (created) {
        return { sessionId: created, viaComposer: false }
      }
    }

    return { sessionId: '', viaComposer: Boolean(env.submitToChat) }
  }

  async function voiceContext() {
    return state.transcript
      .filter(t => t.role !== 'system')
      .slice(-10)
      .map(t => `${t.role === 'user' ? 'User' : 'Voice'}: ${harkSquash(t.text)}`)
      .join('\n')
  }

  // The voice chooses: the chat the call started from, a new session, or the last task's session.
  async function taskTarget(args, previous) {
    if (args.thread_id) {
      return resolveTarget(args.thread_id)
    }
    if (args.where === 'last_task' && previous && previous.sessionId) {
      return { sessionId: previous.sessionId, viaComposer: false }
    }
    const focus = (env.focus && env.focus()) || {}
    if (args.where !== 'new' && focus.sessionId) {
      return resolveTarget()
    }
    // A session the voice starts itself runs in the user's project folder when one is set, so
    // project memory and relative paths resolve the same way they do in the chat they came from.
    const cwd = sessionInfo() && sessionInfo().project_root
    const created = await env.rpc('session.create', cwd ? { cwd, cwd_explicit: true } : {}, 30000).catch(() => null)

    return created && created.session_id ? { sessionId: created.session_id, viaComposer: false, fresh: true } : resolveTarget()
  }

  async function submitToHermes(sessionId, text, viaComposer, fresh) {
    if (viaComposer && env.submitToChat && env.submitToChat(sessionId || null, text)) {
      return sessionId || (await waitForFocusedSession())
    }

    if (!sessionId) {
      throw new Error('Open a chat first, then ask again.')
    }

    // A new session stands on its own request; the call's transcript would also become its title.
    const context = fresh ? '' : await voiceContext()
    await env.rpc('prompt.submit', { session_id: sessionId, text, surface: 'voice-live', voice_context: context }, 30000)

    return sessionId
  }

  async function waitForFocusedSession() {
    for (let i = 0; i < 40; i += 1) {
      const focus = (env.focus && env.focus()) || {}
      if (focus.sessionId) {
        return focus.sessionId
      }
      await new Promise(r => window.setTimeout(r, 150))
    }

    return ''
  }

  // Approvals stay Hermes': this only surfaces a waiting request and passes on the user's answer.
  // The voice model has no tool for it. A button or, if voice_approval is on, the user's own words
  // answer it, matched here on the microphone transcript and never while the voice is speaking.
  function syncApproval(pending) {
    const d = state.delegation
    if (!d || d.status !== 'working' || state.phase !== 'live') {
      return
    }
    const next = pending[0]
    if (!next) {
      if (d.approval) {
        const gone = d.approval
        d.approval = null
        d.lastApproval = gone
        emit()
        // AirPods Approvals reports a nod or shake just after Hermes takes it; give that a moment to
        // arrive so the voice can say what happened instead of "answered elsewhere".
        window.setTimeout(() => {
          if (!gone.settled) {
            gone.settled = true
            queueNotice('[Hermes update] That approval request was answered elsewhere or timed out. Say so briefly if the user is still deciding.')
          }
        }, 1500)
      }
      return
    }
    if (d.approval && d.approval.id === next.request_id) {
      return
    }
    const action = harkClip(next.command || next.description || 'a protected action', 200)
    d.approval = { id: next.request_id, action, reason: harkClip(next.description || '', 200), after: state.transcript.length }
    emit()
    const gestures = Boolean(env.gestures && env.gestures())
    const ways = [gestures && 'nod to approve or shake their head to deny', link.voiceApproval() && 'say approve or deny', 'use the buttons on screen'].filter(Boolean)
    const how = `They can ${ways.length > 1 ? `${ways.slice(0, -1).join(', ')} or ${ways[ways.length - 1]}` : ways[0]}.`
    const ask = gestures
      ? "Ask it as one short, plain question, as if it's yours to do, like \"Can I clear out the old build folder?\" Assume they know what the task is for. Then say they can nod or shake."
      : 'Say in one plain sentence what it wants to do and ask them to decide.'
    queueNotice(`[Hermes update] ${state.agentName} needs the user's approval before it can do this: ${action}. ${ask} ${how} You cannot approve it yourself.`)
  }

  async function answerApproval(choice) {
    const d = state.delegation
    const asked = d && d.approval
    if (!asked) {
      return
    }
    const approved = choice === 'once'
    asked.settled = true
    d.approval = null
    emit()
    finishActivity(addActivity('approval', approved ? 'Approved' : 'Denied', 'running', asked.action), 'done', asked.action)
    try {
      await env.rpc('approval.respond', { session_id: d.sessionId, request_id: asked.id, choice: approved ? 'once' : 'deny' }, 300000)
      queueNotice(`[Hermes update] The user ${approved ? 'approved' : 'denied'} that request. Acknowledge it in a few words.`)
    } catch (error) {
      addTranscript('system', `Could not send that approval: ${harkClip((error && error.message) || String(error), 160)}`, true)
    }
  }

  // AirPods Approvals answered with a nod or shake and Hermes has already taken it: only update the
  // call and let the voice acknowledge it. This sends nothing to Hermes.
  function gestureAnswered(requestId, choice) {
    const d = state.delegation
    if (!d || !requestId) {
      return
    }
    const asked = [d.approval, d.lastApproval].find(a => a && a.id === requestId)
    if (!asked || asked.settled) {
      return
    }
    asked.settled = true
    if (d.approval === asked) {
      d.approval = null
      d.lastApproval = asked
    }
    emit()
    const approved = choice === 'once'
    finishActivity(addActivity('approval', approved ? 'Approved' : 'Denied', 'running', asked.action), 'done', asked.action)
    queueNotice(`[Hermes update] The user ${approved ? 'nodded to approve' : 'shook their head to deny'} that request, and ${state.agentName} has it. Acknowledge it in a word or two, like "Approved."`)
  }

  // Judges the user's line as heard: by the time the timer fires the voice may have replied, and
  // anything heard while it was speaking could be its own words coming back through the speakers.
  function listenForApproval() {
    clearTimeout(approvalWait)
    const index = state.transcript.length - 1
    const line = state.transcript[index]
    if (!link.voiceApproval() || state.modelSpeaking || !line || line.role !== 'user') {
      return
    }
    // A file edit waiting on screen is answered by the same whole-utterance rule.
    const edit = state.editApproval
    if (edit) {
      approvalWait = setTimeout(() => {
        if (state.editApproval !== edit) {
          return
        }
        if (GL_APPROVE.test(line.text)) {
          void wire.answerEdit('approve')
        } else if (GL_DENY.test(line.text)) {
          void wire.answerEdit('deny')
        }
      }, 600)

      return
    }
    const d = state.delegation
    const asked = d && d.approval
    if (!asked || index < asked.after) {
      return
    }
    approvalWait = setTimeout(() => {
      if (d.approval !== asked) {
        return
      }
      if (GL_APPROVE.test(line.text)) {
        void answerApproval('once')
      } else if (GL_DENY.test(line.text)) {
        void answerApproval('deny')
      }
    }, 600)
  }

  // ── tracking: every job on this call, not only the newest one ───────────────────────────────
  let unsubscribeEvents = null
  let pollTimer = 0
  let approvalPoll = 0

  function activeJobs() {
    return (state.jobs || []).filter(j => j.status === 'working')
  }

  function newestJob() {
    const list = activeJobs()

    return list.length ? list[list.length - 1] : null
  }

  // The stage and the orb read `delegation`; it points at the newest job, finished or not, so a
  // result stays on screen. Steering and the busy check look at the active jobs instead.
  function syncDelegationPointer() {
    const list = state.jobs || []
    state.delegation = list.length ? list[list.length - 1] : null
    emit()
  }

  // Work that takes a while should be audible while it happens, not only at the end. The notice
  // queue already waits for a quiet moment, so this only decides *whether* there is something to say.
  function noteProgress(d) {
    const now = harkNow()
    d.progressAt = d.progressAt || 0
    d.progressCount = d.progressCount || 0
    if (d.progressCount >= GL_PROGRESS.max || now - d.startedAt < GL_PROGRESS.minAge || now - d.progressAt < GL_PROGRESS.gap) {
      return
    }
    d.progressAt = now
    d.progressCount += 1
    queueNotice(`[Hermes update] Progress only, do not repeat it word for word: ${state.agentName} is using `
      + `${d.lastTool} on “${harkClip(d.request, 90)}”, step ${d.toolCount || 1}. `
      + 'Tell the user in one short sentence what is happening now, then keep listening.')
  }

  // A long job that is writing an answer can say what it has so far, without pretending it is done.
  function notePartial(d) {
    const now = harkNow()
    const said = String((d && d.partial) || '').trim()
    d.partialAt = d.partialAt || 0
    d.partialCount = d.partialCount || 0
    if (d.partialCount >= GL_PROGRESS.partialMax || !said || said.length < 200
      || now - d.startedAt < GL_PROGRESS.partialAge || now - d.partialAt < GL_PROGRESS.partialGap) {
      return
    }
    d.partialAt = now
    d.partialCount += 1
    queueNotice(`[Hermes update] Progress only, not the final answer. So far: “${harkClip(said.slice(-240), 240)}”. `
      + 'Tell the user in one short sentence what has been found so far. Do not read it out word for word, '
      + 'and do not say it is finished.')
  }

  function handleJobEvent(event) {
    if (!event) {
      return
    }
    const job = (state.jobs || []).find(j => j.sessionId && j.sessionId === event.session_id && j.status === 'working')
    if (!job) {
      return
    }
    const payload = event.payload || {}

    switch (event.type) {
      case 'message.start':
        job.status = 'working'
        break
      case 'message.delta':
        if (typeof payload.text === 'string') {
          job.partial = harkClip((job.partial || '') + payload.text, 6000)
          notePartial(job)
        }
        break
      case 'tool.start':
        job.lastTool = payload.name || job.lastTool
        job.toolCount = (job.toolCount || 0) + 1
        orbTools.push(job.lastTool)
        noteProgress(job)
        break
      case 'message.complete':
        finishDelegation(job, payload)
        return
      default:
        return
    }

    emit()
  }

  async function pollJob(job) {
    // A job carried over from the last call is not ours to wait on forever.
    if (job.resumed && harkNow() - job.resumedAt > GL_RESUME_DEADLINE) {
      finishDelegation(job, { status: 'failed',
        note: `${state.agentName} is still working on “${harkClip(job.request, 120)}” in its own chat; open that chat to see it.` })

      return
    }

    const live = await env.rpc('session.active_list', {}, 10000)
    const row = ((live && live.sessions) || []).find(s => s.id === job.sessionId)

    if (row && GL_BUSY_STATUSES[row.status]) {
      job.seenWorking = true
      job.status = 'working'

      return
    }

    if ((row && row.status === 'idle' && job.seenWorking) || harkNow() - job.startedAt > 20000) {
      const history = await env.rpc('session.history', { session_id: job.sessionId }, 15000)
      const msgs = (history && history.messages) || []
      const probe = harkSquash(job.request).slice(0, 40)
      let anchor = -1

      msgs.forEach((m, i) => {
        if (m.role === 'user' && harkSquash(m.text).includes(probe)) {
          anchor = i
        }
      })

      const reply = anchor < 0 ? null : msgs.slice(anchor + 1).filter(m => m.role === 'assistant' && harkSquash(m.text)).pop()

      if (reply && (!row || row.status === 'idle')) {
        finishDelegation(job, { text: reply.text, status: 'complete' })
      }
    }
  }

  // Poll as the fallback: events can be missed across reconnects, and some transports deliver only
  // the focused session's stream.
  function pollJobs() {
    for (const job of activeJobs()) {
      pollJob(job).catch(error => log('debug', `delegation poll: ${error && error.message}`))
    }
  }

  function pollApprovals() {
    for (const job of activeJobs()) {
      env.rpc('approval.pending', { session_id: job.sessionId }, 5000)
        .then(reply => syncApproval((reply && reply.approvals) || []))
        .catch(() => {})
    }
  }

  // Started once per call; every job is picked up by the same listener and poller.
  function startTracking() {
    if (!unsubscribeEvents) {
      unsubscribeEvents = env.onEvent(handleJobEvent)
    }
    if (!pollTimer) {
      pollTimer = window.setInterval(pollJobs, 3000)
    }
    if (!approvalPoll) {
      approvalPoll = window.setInterval(pollApprovals, 2000)
    }
  }

  function dropApproval() {
    let changed = false
    for (const job of [...(state.jobs || []), state.delegation]) {
      if (job && job.approval) {
        job.approval = null
        changed = true
      }
    }
    if (changed) {
      emit()
    }
  }

  function stopTracking() {
    clearInterval(approvalPoll)
    // Without the reset the next call sees a stale handle and never polls for approvals again.
    approvalPoll = 0
    clearTimeout(approvalWait)
    if (unsubscribeEvents) {
      unsubscribeEvents()
      unsubscribeEvents = null
    }

    if (pollTimer) {
      window.clearInterval(pollTimer)
      pollTimer = 0
    }
  }

  function finishDelegation(d, payload) {
    if (d.status === 'done' || d.status === 'failed') {
      return
    }

    harkEvent(env, { event: 'job.end', job: d.id, session: d.sessionId || '', status: (payload && payload.status) || 'complete', ms: harkNow() - d.startedAt })
    const status = String(payload.status || 'complete')
    const failed = status === 'error' || status === 'failed' || Boolean(payload.error)
    const interrupted = status === 'interrupted' || status === 'cancelled'
    const text = harkPlain(typeof payload.text === 'string' ? payload.text : d.partial || '')
    d.status = failed ? 'failed' : 'done'
    d.result = harkClip(text, GL_RESULT_CLIP)
    d.finishedAt = harkNow()
    syncDelegationPointer()

    const what = harkClip(d.request, 160)
    const outcome = payload.note
      ? payload.note
      : interrupted
      ? `${state.agentName} stopped before finishing.`
      : failed
        ? `${state.agentName} hit a problem: ${harkClip(payload.error || payload.failure_reason || text || 'unknown error', 400)}`
        : text
          ? `${state.agentName} replied: ${d.result}`
          : `${state.agentName} finished without a written answer.`
    queueNotice(`[Hermes update] About your request “${what}”: ${outcome} Tell the user what that says, and only that. Say something was done only if it says so. If it asks a question, ask the user, then send their reply with ask_hermes, where last_task.`)
  }

  // ── client tools ─────────────────────────────────────────────────────────────────────────────

  async function listThreads(args) {
    const scope = args.scope || 'all'
    const focus = (env.focus && env.focus()) || {}
    const out = {}

    if (scope === 'active' || scope === 'all') {
      const live = await env.rpc('session.active_list', { current_session_id: focus.sessionId || null }, 10000)
      out.active = ((live && live.sessions) || []).slice(0, 15).map(s => {
        threadIndex.set(s.id, { liveId: s.id, storedId: s.session_key, title: s.title, kind: 'live' })

        return {
          thread_id: s.id,
          title: harkClip(s.title || 'Untitled', 80),
          status: s.status,
          on_screen: Boolean(s.current),
          working: Boolean(GL_BUSY_STATUSES[s.status]),
          last_active_min_ago: Math.max(0, Math.round((harkNow() / 1000 - (s.last_active || 0)) / 60)),
          latest: harkClip(s.preview || '', 160)
        }
      })
    }

    if (scope === 'recent' || scope === 'all') {
      const stored = await env.rpc('session.list', { limit: 10 }, 10000)
      const liveKeys = new Set([...threadIndex.values()].map(v => v.storedId).filter(Boolean))
      out.recent = ((stored && stored.sessions) || [])
        .filter(s => !liveKeys.has(s.id))
        .slice(0, 10)
        .map(s => {
          threadIndex.set(s.id, { storedId: s.id, title: s.title, kind: 'stored' })

          return { thread_id: s.id, title: harkClip(s.title || s.preview || 'Untitled', 80), messages: s.message_count, latest: harkClip(s.preview || '', 140) }
        })
    }

    if (scope === 'bots' || scope === 'all') {
      try {
        const roster = await env.rpc('profiles.list', { include_sessions: true }, 15000)
        const liveByKey = new Map([...threadIndex.values()].filter(v => v.liveId && v.storedId).map(v => [v.storedId, v.liveId]))
        out.bots = ((roster && roster.profiles) || [])
          .filter(p => !p.is_default && p.canonical_session)
          .slice(0, 12)
          .map(p => {
            const chat = p.canonical_session
            const storedId = chat.resolved_id || chat.id
            const liveId = liveByKey.get(storedId) || ''
            const id = liveId || `bot:${p.name}`
            threadIndex.set(id, { liveId, storedId, profile: p.name, title: p.display_name || p.name, kind: 'bot', preview: chat.preview })

            return {
              thread_id: id,
              bot: p.display_name || p.name,
              live: Boolean(liveId),
              last_active_min_ago: chat.last_active ? Math.max(0, Math.round((harkNow() / 1000 - chat.last_active) / 60)) : null,
              latest: harkClip(chat.preview || '', 180)
            }
          })
      } catch (error) {
        out.bots_error = harkClip(error && error.message, 160)
      }
    }

    return out
  }

  async function readThread(args) {
    const raw = String(args.thread_id || '')
    // A job id is a fair thing for the voice to hold: check_hermes reports one, so resolve it.
    const job = (state.jobs || []).find(j => j.id === raw)
    const id = (job && job.sessionId) || raw
    const limit = Math.max(1, Math.min(Number(args.messages) || 8, 20))
    const known = threadIndex.get(id) || {}

    if (known.kind === 'bot' && !known.liveId) {
      return {
        thread_id: id,
        bot: known.title,
        note: 'This bot chat is not running right now; this is its latest message.',
        latest: harkClip(known.preview || '', 1200)
      }
    }

    const liveId = known.liveId || (known.kind ? '' : id)

    if (liveId) {
      try {
        const [history, live] = await Promise.all([
          env.rpc('session.history', { session_id: liveId }, 15000),
          env.rpc('session.active_list', {}, 10000).catch(() => null)
        ])
        const row = ((live && live.sessions) || []).find(s => s.id === liveId)
        const messages = (history && history.messages) || []

        // An id nobody knows, with nothing behind it, is a wrong id: say so instead of an empty read.
        if (!row && !known.kind && !messages.length) {
          return { error: `No thread called “${harkClip(id, 40)}”. list_threads gives the ids that exist; check_hermes gives a job's thread_id.` }
        }

        return {
          thread_id: id,
          title: (row && row.title) || known.title || '',
          status: row ? row.status : 'unknown',
          messages: harkCondense(messages, limit)
        }
      } catch (error) {
        log('debug', `live history for ${liveId} failed (${error && error.message}); trying the stored transcript`)
      }
    }

    const storedId = known.storedId || id
    try {
      const stored = await env.rest(`/thread/${encodeURIComponent(storedId)}?limit=${limit}`)

      return { thread_id: id, title: stored.title, status: 'not running', messages: stored.messages }
    } catch (error) {
      return { error: `No thread called “${harkClip(id, 40)}”. list_threads gives the ids that exist; check_hermes gives a job's thread_id.` }
    }
  }

  async function liveIdFor(threadId) {
    const id = String(threadId || '')
    if (!id) {
      const focus = (env.focus && env.focus()) || {}

      return focus.sessionId || ''
    }

    const known = threadIndex.get(id)
    if (known && known.liveId) {
      return known.liveId
    }

    if (known && known.storedId && !known.profile) {
      const target = await resolveTarget(id)

      return target.sessionId
    }

    return known ? '' : id
  }

  const CLIENT_TOOLS = {
    async look() {
      const shot = await env.rest('/look')

      if (!shot || shot.error || !shot.image) {
        return { error: (shot && shot.error) || 'The screenshot did not come back.' }
      }

      send({ realtimeInput: { video: { data: shot.image, mimeType: shot.mime || 'image/jpeg' } } })
      // Let the frame land before the model is told to describe it.
      await new Promise(resolve => setTimeout(resolve, 250))

      return { status: 'sent',
        note: 'The screenshot is in front of you now. Say what matters in one or two sentences, not the whole screen.' }
    },

    async list_mcp_tools(args) {
      const servers = await loadMcpCatalog(true)
      const want = String(args.server || '').trim().toLowerCase()
      const picked = want ? servers.filter(s => s.server.toLowerCase() === want) : servers

      if (want && !picked.length) {
        return { error: `No MCP server named ${args.server}.`, servers: servers.map(s => s.server) }
      }

      return {
        servers: picked.map(s => ({
          server: s.server,
          status: s.status,
          tools: want ? s.tools : s.tools.slice(0, 40).map(t => t.name),
          more: want ? undefined : Math.max(0, s.tools.length - 40) || undefined
        }))
      }
    },

    async use_mcp_tool(args, item) {
      if (harkSecretRequest(`read ${args.arguments || ''} ${args.goal || ''}`)) {
        return GL_SECRET_REFUSAL
      }
      const tool = String(args.tool || '').trim()
      if (!mcpToolKnown(tool)) {
        await loadMcpCatalog(true).catch(() => undefined)
      }
      if (!mcpToolKnown(tool)) {
        return { error: `${tool || 'That tool'} is not one of this profile's MCP tools. Call list_mcp_tools first.` }
      }

      const goal = harkSquash(args.goal || '')
      const input = typeof args.arguments === 'string' ? args.arguments.trim() : ''
      // A one-tool Hermes turn: Hermes' MCP trust gate, credentials and approvals stay in charge.
      const request =
        `Call the MCP tool \`${tool}\` once${input ? ` with these arguments: ${harkClip(input, 1500)}` : ''}.` +
        (goal ? ` Purpose: ${harkClip(goal, 300)}.` : '') +
        ' Use no other tools unless that call needs a required value you can look up. Reply with a short plain summary of its result.'

      return CLIENT_TOOLS.ask_hermes({ request, thread_id: args.thread_id, where: args.where }, item)
    },

    async agents_overview() {
      const roster = await env.rpc('profiles.list', { include_sessions: true }, 15000)
      const nowS = harkNow() / 1000
      const ago = ts => (ts ? Math.max(0, Math.round((nowS - ts) / 60)) : null)
      const profiles = ((roster && roster.profiles) || []).slice(0, 24).map(p => {
        const bot = p.canonical_session
        const worker = p.worker_session

        return {
          profile: p.name,
          name: p.display_name || p.name,
          default: Boolean(p.is_default),
          description: harkClip(p.description || '', 200) || undefined,
          model: p.model || 'not set',
          provider: p.provider || 'not set',
          skills: p.skill_count || 0,
          bot_chat: bot ? { latest: harkClip(bot.preview || '', 160), last_active_min_ago: ago(bot.last_active) } : undefined,
          last_chat: !bot && p.last_session ? { title: harkClip(p.last_session.title || '', 80), last_active_min_ago: ago(p.last_session.last_active) } : undefined,
          working_on: worker ? harkClip(worker.title || worker.source || 'a background job', 100) : undefined
        }
      })

      return { count: profiles.length, profiles }
    },

    async ask_hermes(args, item) {
      const request = harkSquash(args.request)

      if (!request) {
        return { error: 'request is empty' }
      }

      if (harkSecretRequest(request)) {
        return GL_SECRET_REFUSAL
      }

      const previous = (state.jobs || []).slice(-1)[0] || null
      const target = await taskTarget(args, previous)

      // One job per chat: a second request for the same chat would fight the first one. Another
      // chat runs alongside, which is how the voice keeps working while it talks.
      const clash = (state.jobs || []).find(j => j.status === 'working' && j.sessionId && j.sessionId === target.sessionId)
      if (clash && !args.thread_id) {
        return {
          status: 'busy',
          working_on: harkClip(clash.request, 160),
          note: routeOf('message_thread')
            ? `Nothing was sent and the running job continues. If this changes that job, call message_thread with no thread_id. If it is separate, send it to a new session (where new) or tell the user ${state.agentName} is busy with that chat.`
            : `Nothing was sent and the running job continues. Tell the user ${state.agentName} is busy with that chat.`
        }
      }

      if (target.sessionId) {
        const live = await env.rpc('session.active_list', {}, 10000).catch(() => null)
        const row = ((live && live.sessions) || []).find(s => s.id === target.sessionId)

        if (row && GL_BUSY_STATUSES[row.status]) {
          return {
            status: 'busy',
            note: 'That chat is in the middle of other work. Ask the user whether to steer it with this request (message_thread mode steer), stop it first, or wait.'
          }
        }
      }

      const sessionId = await submitToHermes(target.sessionId, request, target.viaComposer, target.fresh)
      const delegation = { id: nextId('d'), request, sessionId, status: 'working', lastTool: '', partial: '', result: '', startedAt: harkNow(), toolCount: 0 }
      harkEvent(env, { event: 'job.start', job: delegation.id, session: sessionId || '', args: { request, where: args.where || 'open_chat' } })
      // How many jobs the stage and the tools keep is a setting, not a code decision.
      state.jobs = [...(state.jobs || []), delegation].slice(-jobCap())
      set({ delegation })

      if (sessionId) {
        startTracking()
      }

      item.detail = harkClip(request, 140)

      return { status: 'started', note: `${state.agentName} is working on it in the background. Its result will arrive as a [Hermes update] message; keep talking with the user meanwhile.` }
    },

    async check_hermes(args) {
      const jobs = state.jobs || []
      const active = activeJobs()
      const pick = args && args.job ? jobs.find(j => j.id === args.job) : null
      const one = pick || (active.length === 1 ? active[0] : null)

      const detail = d => ({
        job: d.id,
        thread_id: d.sessionId || undefined,
        status: d.status,
        request: harkClip(d.request, 200),
        seconds_running: Math.round(((d.finishedAt || harkNow()) - d.startedAt) / 1000),
        current_tool: d.lastTool || null,
        tools_used: d.toolCount || 0,
        partial_answer: d.status === 'working' ? harkClip(harkPlain(d.partial), 600) : undefined,
        result: d.status !== 'working' ? d.result : undefined
      })

      if (one) {
        return detail(one)
      }
      if (active.length > 1) {
        return {
          status: 'working',
          jobs: active.map(d => ({
            job: d.id,
            thread_id: d.sessionId || undefined,
            request: harkClip(d.request, 120),
            current_tool: d.lastTool || null,
            seconds_running: Math.round((harkNow() - d.startedAt) / 1000)
          })),
          note: 'Several jobs are running. Say what each one is doing, and ask which one the user means when it matters.'
        }
      }
      const last = jobs.slice(-1)[0]
      if (!last) {
        return { status: 'idle', note: 'Nothing has been delegated in this call.' }
      }

      return detail(last)
    },

    async cancel_hermes(args) {
      const active = activeJobs()
      const d = args && args.job
        ? (state.jobs || []).find(j => j.id === args.job && j.status === 'working')
        : (active.length === 1 ? active[0] : null)

      if (!d) {
        if (active.length > 1) {
          return {
            status: 'which',
            jobs: active.map(j => ({ job: j.id, request: harkClip(j.request, 120) })),
            note: 'More than one job is running. Ask the user which one to stop, then call this again with its job id.'
          }
        }

        return { status: 'nothing to cancel' }
      }

      const response = await env.rpc('session.interrupt', { session_id: d.sessionId }, 10000)
      d.status = 'failed'
      d.result = 'Stopped by the user.'
      stopTracking()
      emit()

      return { status: response && response.interrupted === false ? 'was not running' : 'stopped' }
    },

    list_threads: listThreads,
    read_thread: readThread,

    async message_thread(args) {
      const message = harkSquash(args.message)

      if (harkSecretRequest(message)) {
        return GL_SECRET_REFUSAL
      }

      if (state.delegation && state.delegation.approval && GL_APPROVAL_WORDS.test(message)) {
        return { status: 'not_sent', note: 'Messages cannot answer an approval. Nothing was sent. Tell the user to answer it themselves.' }
      }

      const job = newestJob()
      const sessionId = args.thread_id ? await liveIdFor(args.thread_id) : job && job.sessionId

      if (!sessionId) {
        return { error: args.thread_id ? 'That thread is not running in this app, so it cannot be messaged from here.' : 'Nothing was sent, because Hermes is not working on anything for this call. For a follow-up to its last answer, call ask_hermes with where last_task.' }
      }
      if (!message) {
        return { error: 'message is empty' }
      }

      const live = await env.rpc('session.active_list', {}, 10000).catch(() => null)
      const row = ((live && live.sessions) || []).find(s => s.id === sessionId)
      const running = row ? Boolean(GL_BUSY_STATUSES[row.status]) : false
      const mode = args.mode || 'auto'

      if ((mode === 'steer' || mode === 'auto') && running) {
        const response = await env.rpc('session.steer', { session_id: sessionId, text: message }, 15000)

        return { delivered_as: 'steer', status: response && response.status }
      }

      if (mode === 'steer') {
        return { error: 'That thread is idle, so there is no running turn to steer. Use new_turn instead.' }
      }

      await env.rpc('prompt.submit', { session_id: sessionId, text: message }, 30000)

      return { delivered_as: 'new_turn', status: 'started' }
    },

    async stop_thread(args) {
      const sessionId = await liveIdFor(args.thread_id)
      if (!sessionId) {
        return { error: 'That thread is not running in this app.' }
      }

      const response = await env.rpc('session.interrupt', { session_id: sessionId }, 10000)

      return { status: response && response.status }
    },

    async list_subagents(args) {
      const sessionId = await liveIdFor(args.thread_id)
      if (!sessionId) {
        return { error: 'That thread is not running in this app.' }
      }

      const roster = await env.rpc('subagent.list', { session_id: sessionId }, 10000)
      const subagents = ((roster && roster.subagents) || []).slice(0, 8)
      const detailed = []

      for (const child of subagents) {
        const row = {
          subagent_id: child.subagent_id || child.id,
          goal: harkClip(child.goal || child.title || '', 200),
          status: child.status,
          last_tool: child.last_tool || null
        }

        if (detailed.length < 3 && row.subagent_id && !GL_TERMINAL_STATUSES[String(child.status || '')]) {
          try {
            const tail = await env.rpc('subagent.tail', { session_id: sessionId, subagent_id: row.subagent_id }, 10000)
            if (tail && tail.available) {
              row.latest_output = harkClip(harkPlain(String(tail.text || '').slice(-1200)), 600)
            }
          } catch {
            // tail is best-effort
          }
        }

        detailed.push(row)
      }

      return { thread_id: args.thread_id || sessionId, subagents: detailed, count: subagents.length }
    },

    async steer_subagent(args) {
      if (harkSecretRequest(args.message || args.guidance || args.text)) {
        return GL_SECRET_REFUSAL
      }
      const sessionId = await liveIdFor(args.thread_id)
      const response = await env.rpc('subagent.steer', { session_id: sessionId, subagent_id: String(args.subagent_id || ''), text: harkSquash(args.message) }, 15000)

      return { status: response && response.status }
    },

    async end_call() {
      link.hangupAfterGoodbye()

      return { status: 'ending after your goodbye' }
    },

    async pause_listening(args) {
      const seconds = Math.max(5, Math.min(Number(args.seconds) || 60, 600))
      wire.setMuted(true)
      state.pausedUntil = harkNow() + seconds * 1000
      if (pauseTimer) {
        window.clearTimeout(pauseTimer)
      }
      pauseTimer = window.setTimeout(() => {
        state.pausedUntil = 0
        wire.setMuted(false)
      }, seconds * 1000)

      return { status: `microphone paused for ${seconds} seconds` }
    },

    async switch_persona(args) {
      link.swapLater({ persona: String(args.persona || ''), voice: state.voice })

      return { status: 'switching after this reply' }
    },

    async change_voice(args) {
      link.swapLater({ persona: state.persona, voice: String(args.voice || '') })

      return { status: 'switching after this reply' }
    }
  }

  // The profile's MCP tools, shaped small enough to ride into the call's instructions.
  async function refreshBrief() {
    const servers = await loadMcpCatalog(true)
    mcpBrief = servers
      .filter(s => s.tools.length)
      .slice(0, 12)
      .map(s => ({ server: s.server, tools: s.tools.slice(0, 30).map(t => t.name) }))
  }

  // A pause belongs to pause_listening; a call that ends cancels it.
  function cancelPause() {
    if (pauseTimer) {
      window.clearTimeout(pauseTimer)
      pauseTimer = 0
    }
  }

  return {
    loadMcpCatalog,
    cancelPause,
    refreshBrief,
    runTool,
    listenForApproval,
    cancelledCalls,
    syncApproval,
    answerApproval,
    gestureAnswered,
    startTracking,
    stopTracking,
    finishDelegation,
    dropApproval,
    visual,
    noteProgress,
    notePartial,
    threadIndex,
    CLIENT_TOOLS,
    enqueueTool,
    cancelQueuedTool,
    clearToolQueue,
    jobCap,
    pollJob,
    mcpBrief: () => mcpBrief
  }
}

// ── link: the socket, the session token, and when it is safe to speak ──────────────────────────

function harkLink(env, store, audio, wire) {
  const { state, set, log, addTranscript, sealTranscript } = store
  const { playPcm, flushPlayback, clock, idle: audioIdle } = audio

  let ws = null
  let wsGen = 0
  let session = null // last /session response
  let resumeHandle = ''
  let reconnecting = false
  let reconnectAttempts = 0
  let ending = false
  let noticesSince = 0
  let turnOpen = false
  let turnStartedAt = 0
  let turnFirstAudioMs = null
  let turnToolWaitMs = 0
  let turnToolCount = 0
  // Follow-through guard: what the model said this turn, whether it called a tool, and whether
  // it was already nudged since the user last spoke (one nudge per user turn, never a loop).
  let turnSpeech = ''
  let turnTools = 0
  let nudged = false
  const pendingNotices = []
  let noticeTimer = 0
  let pendingSwap = null // { persona, voice } — reconnect after the current answer
  let endAfterTurn = false
  let endRequestedAt = 0
  let goodbyeNudged = false
  let quotaStep = 0
  let noSearch = false
  let freshContext = {}
  let voiceApproval = false

  // Follow-through guard: what the model said this turn, whether it called a tool, and whether
  // it was already nudged since the user last spoke (one nudge per user turn, never a loop).

  // ── socket ───────────────────────────────────────────────────────────────────────────────────

  function send(frame) {
    if (ws && ws.readyState === 1) {
      ws.send(JSON.stringify(frame))

      return true
    }

    return false
  }

  async function mintSession(overrides) {
    const context = {
      ...(overrides.context || {}),
      ...(wire.mcpBrief && wire.mcpBrief().length ? { mcp: wire.mcpBrief() } : {}),
      time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone
    }
    const response = await env.rest('/session', {
      method: 'POST',
      body: {
        model: overrides.model || state.model || undefined,
        voice: overrides.voice || state.voice || undefined,
        persona: overrides.persona || state.persona || undefined,
        resume_handle: overrides.resumeHandle || '',
        no_search: noSearch || undefined,
        noise: audio.noiseLevel ? audio.noiseLevel() : undefined,
        context
      }
    })

    if (!response || !response.token) {
      throw new Error((response && (response.detail || response.error)) || 'The plugin backend did not return a session.')
    }

    return response
  }

  function openSocket(minted, { fresh }) {
    return new Promise((resolve, reject) => {
      const gen = (wsGen += 1)
      const socket = new WebSocket(`${minted.ws_url}?access_token=${encodeURIComponent(minted.token)}`)
      socket.binaryType = 'arraybuffer'
      let ready = false
      const timeout = window.setTimeout(() => {
        if (!ready) {
          try {
            socket.close()
          } catch {
            // ignore
          }
          reject(new Error('Gemini did not answer the call setup in time.'))
        }
      }, 15000)

      socket.onopen = () => {
        socket.send(JSON.stringify({ setup: { model: `models/${minted.model}` } }))
      }

      socket.onmessage = event => {
        let frame
        try {
          const text = typeof event.data === 'string' ? event.data : new TextDecoder().decode(event.data)
          frame = JSON.parse(text)
        } catch {
          return
        }

        if (!ready && frame.setupComplete) {
          ready = true
          window.clearTimeout(timeout)
          const old = ws
          ws = socket
          if (old && old !== socket) {
            try {
              old.close(1000, 'replaced')
            } catch {
              // ignore
            }
          }
          resolve({ fresh })

          return
        }

        if (gen === wsGen || socket === ws) {
          handleFrame(frame)
        }
      }

      socket.onerror = () => {
        if (!ready) {
          window.clearTimeout(timeout)
          reject(new Error('Could not connect to hark.'))
        }
      }

      socket.onclose = event => {
        window.clearTimeout(timeout)

        if (!ready) {
          reject(new Error(event.reason ? harkCloseInfo(event).message : 'Gemini closed the call during setup.'))

          return
        }

        if (socket !== ws || ending) {
          return
        }

        ws = null
        log('warn', `socket closed ${event.code} ${event.reason || ''}`)

        // 1000 with a reason after goAway is routine; anything else is retried while resumable.
        const info = harkCloseInfo(event)
        if (info.quota && recoverFromQuota()) {
          return
        }
        if (info.final) {
          wire.fail(info.message)

          return
        }

        void reconnect('dropped')
      }
    })
  }

  // The default setup can be over a free key's quota when a lighter one is not: drop Search, then
  // fall back to the 2.5 model. Only before Gemini has spoken, so a live call never changes silently.
  function recoverFromQuota() {
    if (clock().lastAudioAt >= state.startedAt || quotaStep >= 2 || ending) {
      return false
    }
    quotaStep += 1
    noSearch = true
    const model = quotaStep === 2 && state.model !== GL_FALLBACK_MODEL ? GL_FALLBACK_MODEL : undefined
    if (model) {
      addTranscript('system', `Out of quota on ${state.model}, so this call uses ${model}.`, true)
    }
    log('warn', `quota close before the first reply: retrying (step ${quotaStep})`)
    connect({ model, context: freshContext })
      .then(() => set({ phase: 'live' }))
      .catch(error => {
        if (!(/quota/i.test(String(error && error.message)) && recoverFromQuota())) {
          wire.fail((error && error.message) || String(error))
        }
      })

    return true
  }

  async function connect(overrides) {
    const minted = await mintSession(overrides)
    session = minted
    freshContext = overrides.context || {}
    voiceApproval = Boolean(minted.voice_approval)
    set({ agentName: minted.agent_name || state.agentName, model: minted.model, voice: minted.voice, persona: minted.persona, personaLabel: minted.persona_label || minted.persona })
    await openSocket(minted, { fresh: !overrides.resumeHandle })

    return minted
  }

  function carryOver() {
    return state.transcript
      .filter(t => t.role === 'user' || t.role === 'assistant')
      .slice(-24)
      .map(t => `${t.role === 'user' ? 'User' : 'You'}: ${harkSquash(t.text)}`)
      .join('\n')
  }

  async function reconnect(reason, swap) {
    if (reconnecting || ending) {
      return
    }

    reconnecting = true
    set({ phase: 'reconnecting' })
    flushPlayback()
    wire.clearToolQueue()

    try {
      while (reconnectAttempts < GL_RECONNECT_ATTEMPTS && !ending) {
        reconnectAttempts += 1

        try {
          if (swap) {
            // A persona/voice change needs a new system instruction, so it is a new session
            // that carries the conversation over as context instead of a resumed one.
            await connect({ persona: swap.persona, voice: swap.voice, context: { carry_over: carryOver() } })
          } else {
            await connect({ resumeHandle: resumeHandle, context: resumeHandle ? {} : { carry_over: carryOver() } })
          }

          reconnectAttempts = 0
          set({ phase: 'live', error: '' })
          addTranscript('system', swap ? `Switched to ${state.personaLabel} · ${state.voice}` : 'Reconnected', true)
          if (swap) {
            send({ realtimeInput: { text: '[System] The voice settings just changed. Say one short sentence in the new style to confirm.' } })
          }

          return
        } catch (error) {
          log('warn', `reconnect (${reason}) failed: ${error && error.message}`)
          if (resumeHandle) {
            // A resumption handle that expired fails the setup itself. Drop it and carry the
            // conversation over as context instead, so a long call survives its own socket.
            resumeHandle = ''
          }
          await new Promise(r => window.setTimeout(r, 600 * reconnectAttempts))
        }
      }

      wire.fail('Lost the connection to hark.')
    } finally {
      reconnecting = false
    }
  }

  function handleFrame(frame) {
    if (frame.sessionResumptionUpdate) {
      const update = frame.sessionResumptionUpdate
      if (update.resumable && update.newHandle) {
        resumeHandle = update.newHandle
      }
    }

    if (frame.goAway) {
      // The socket is about to rotate (~10 min lifetime). Resume on a fresh token now.
      void reconnect('goAway')
    }

    if (frame.toolCall && Array.isArray(frame.toolCall.functionCalls)) {
      for (const call of frame.toolCall.functionCalls) {
        turnTools += 1
        wire.enqueueTool(call)
      }
    }

    if (frame.toolCallCancellation && Array.isArray(frame.toolCallCancellation.ids)) {
      for (const id of frame.toolCallCancellation.ids) {
        wire.cancelledCalls.add(id)
        wire.cancelQueuedTool(id)
      }
    }

    const content = frame.serverContent

    if (!content) {
      return
    }

    if (content.interrupted) {
      flushPlayback()
      sealTranscript('assistant')
    }

    if (content.inputTranscription && content.inputTranscription.text) {
      sealTranscript('assistant')
      addTranscript('user', harkFixName(content.inputTranscription.text), false)
      nudged = false
      turnStartedAt = harkNow()
      turnFirstAudioMs = null
      turnToolWaitMs = 0
      turnToolCount = 0
      set({ userSpeaking: true })
      wire.listenForApproval()
    }

    if (content.modelTurn && Array.isArray(content.modelTurn.parts)) {
      turnOpen = true
      sealTranscript('user')
      if (state.userSpeaking) {
        set({ userSpeaking: false })
      }

      for (const part of content.modelTurn.parts) {
        if (part.inlineData && part.inlineData.data && String(part.inlineData.mimeType || '').startsWith('audio/pcm')) {
          if (turnStartedAt && turnFirstAudioMs === null) {
            turnFirstAudioMs = harkNow() - turnStartedAt
          }
          playPcm(part.inlineData.data)
        }
      }
    }

    if (content.outputTranscription && content.outputTranscription.text) {
      sealTranscript('user')
      const spoken = content.outputTranscription.text.replace(/<no speech>(\{[^}]*\})?/gi, '')
      addTranscript('assistant', spoken, false)
      turnSpeech += spoken
    }

    if (content.turnComplete) {
      if (turnStartedAt) {
        harkEvent(env, {
          event: 'turn.end',
          ms: harkNow() - turnStartedAt,
          first_audio_ms: turnFirstAudioMs === null ? undefined : turnFirstAudioMs,
          tool_wait_ms: turnToolCount > 0 ? turnToolWaitMs : undefined
        })
        turnStartedAt = 0
        turnFirstAudioMs = null
        turnToolWaitMs = 0
        turnToolCount = 0
      }
      turnOpen = false
      sealTranscript('assistant')
      if (state.userSpeaking) {
        set({ userSpeaking: false })
      }
      scheduleNotices(clock().playing ? 0 : 350)
      checkFollowThrough()

      if (endAfterTurn && !goodbyeNudged && clock().lastAudioAt < endRequestedAt - 4000) {
        // The model hung up without speaking: give it one turn to say goodbye (the timer still ends it).
        goodbyeNudged = true
        send({ realtimeInput: { text: '[System] Say a short goodbye out loud now.' } })
      } else if (endAfterTurn) {
        endAfterTurn = false
        afterPlayback(() => void wire.stop('goodbye'))
      } else if (pendingSwap) {
        const swap = pendingSwap
        pendingSwap = null
        afterPlayback(() => void reconnect('swap', swap))
      }
    }
  }

  // Native-audio models sometimes announce an action ("I'll ask Hermes to check") and end the
  // turn without calling the tool, so nothing happens. Catch that once and make it act or own up.
  function checkFollowThrough() {
    const spoke = turnSpeech
    const tools = turnTools
    turnSpeech = ''
    turnTools = 0

    const working = state.delegation && state.delegation.status === 'working'

    // While Hermes is already on it, "I'll check on that" is about the running work, not a new job.
    if (nudged || tools > 0 || working || endAfterTurn || pendingSwap || !harkPromisedAction(spoke)) {
      return
    }

    nudged = true
    log('info', 'model promised an action without a tool call; nudging')
    send({
      realtimeInput: {
        text:
          '[System] You just said you would do something, but you called no tool, so nothing is happening. ' +
          'If it needs Hermes, call ask_hermes now and do not repeat what you already said. ' +
          'If you can answer it yourself, just answer.'
      }
    })
  }

  function afterPlayback(fn) {
    const wait = () => {
      if (audioIdle()) {
        fn()
      } else {
        window.setTimeout(wait, 150)
      }
    }

    window.setTimeout(wait, 150)
  }

  // ── system updates into the conversation ─────────────────────────────────────────────────────
  // Injected text interrupts a model that is mid-answer, so updates wait for a quiet moment:
  // the model finished its turn and its audio, and the user is not talking.

  function queueNotice(text) {
    if (!pendingNotices.length) {
      noticesSince = harkNow()
    }
    pendingNotices.push(text)
    scheduleNotices(0)
  }

  function scheduleNotices(delay) {
    if (noticeTimer) {
      window.clearTimeout(noticeTimer)
    }

    noticeTimer = window.setTimeout(flushNotices, delay)
  }

  function flushNotices() {
    noticeTimer = 0

    if (!pendingNotices.length || state.phase !== 'live') {
      return
    }

    const now = harkNow()
    const speaking = clock()
    const modelBusy = turnOpen || speaking.playing > 0 || now - speaking.lastAudioAt < 600
    // After 8 s an update stops waiting for the user to go quiet (a noisy room never does); it
    // still never talks over the model.
    const userBusy = now - noticesSince < 8000 && (state.userSpeaking || now - speaking.lastUserVoiceAt < 900)

    if (modelBusy || userBusy) {
      scheduleNotices(500)

      return
    }

    const text = pendingNotices.splice(0, pendingNotices.length).join('\n\n')
    send({ realtimeInput: { text } })
    addTranscript('system', harkClip(harkNoticeShown(text), 400), true)
  }

  // ── lifecycle ────────────────────────────────────────────────────────────────────────────────

  function begin() {
    ending = false
    reconnectAttempts = 0
    resumeHandle = ''
    pendingSwap = null
    endAfterTurn = false
    endRequestedAt = 0
    goodbyeNudged = false
    quotaStep = 0
    noSearch = false
    freshContext = {}
    pendingNotices.length = 0
  }

  function end() {
    ending = true
  }

  function teardown() {
    if (ws) {
      try {
        ws.close(1000, 'call ended')
      } catch {
        // ignore
      }
      ws = null
    }

    if (noticeTimer) {
      window.clearTimeout(noticeTimer)
      noticeTimer = 0
    }
  }

  function live() {
    return Boolean(ws && ws.readyState === 1)
  }

  function resetNudge() {
    nudged = false
  }

  // A persona or voice change waits for the answer to finish, then reconnects with it.
  function swapLater(swap) {
    pendingSwap = swap
  }

  // The goodbye turn gets 9 s; if the model stays silent, hang up anyway.
  function hangupAfterGoodbye() {
    endAfterTurn = true
    endRequestedAt = harkNow()
    window.setTimeout(() => {
      if (endAfterTurn) {
        void wire.stop('goodbye')
      }
    }, 9000)
  }

  return {
    begin,
    end,
    teardown,
    live,
    resetNudge,
    swapLater,
    hangupAfterGoodbye,
    send,
    connect,
    reconnect,
    handleFrame,
    queueNotice,
    scheduleNotices,
    flushNotices,
    afterPlayback,
    checkFollowThrough,
    recoverFromQuota,
    carryOver,
    session: () => session,
    voiceApproval: () => voiceApproval,
    noteToolWait: ms => { turnToolWaitMs += ms; turnToolCount += 1 }
  }
}

// ── audio: the microphone, the speaker, and their levels ────────────────────────────────────────

function harkAudio(env, store, wire) {
  const { state, set } = store
  const send = frame => wire.send(frame)
  const live = () => Boolean(wire.live && wire.live())

  let micStream = null
  let micCtx = null
  let micNode = null
  let micSource = null
  let micSink = null
  let outCtx = null
  let outGain = null
  let outAnalyser = null
  let playHead = 0
  const playing = new Set()
  let inLevel = 0
  let lastUserVoiceAt = 0
  // Background level the mic settles to (fans, music, a fake test device). "The user is talking"
  // means clearly above it, so steady noise cannot hold updates back.
  let noiseFloor = 0.01
  let ambientPeak = 0
  let lastModelAudioAt = 0

  function ensureOutput() {
    if (outCtx) {
      return
    }

    const Ctx = window.AudioContext || window.webkitAudioContext
    outCtx = new Ctx({ sampleRate: GL_OUTPUT_RATE })
    outGain = outCtx.createGain()
    outAnalyser = outCtx.createAnalyser()
    outAnalyser.fftSize = 512
    outGain.connect(outAnalyser)
    outAnalyser.connect(outCtx.destination)
    playHead = 0
  }

  function playPcm(b64) {
    ensureOutput()
    const bytes = harkBytesFromBase64(b64)
    const samples = new Int16Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 2))
    const buffer = outCtx.createBuffer(1, samples.length, GL_OUTPUT_RATE)
    const channel = buffer.getChannelData(0)

    for (let i = 0; i < samples.length; i += 1) {
      channel[i] = samples[i] / 0x8000
    }

    const node = outCtx.createBufferSource()
    node.buffer = buffer
    node.connect(outGain)
    const start = Math.max(outCtx.currentTime + 0.04, playHead)
    node.start(start)
    playHead = start + buffer.duration
    playing.add(node)
    node.onended = () => {
      playing.delete(node)

      if (!playing.size) {
        set({ modelSpeaking: false })
        if (wire.scheduleNotices) {
          wire.scheduleNotices(450)
        }
      }
    }
    lastModelAudioAt = harkNow()

    if (!state.modelSpeaking) {
      set({ modelSpeaking: true })
    }
  }

  function flushPlayback() {
    playing.forEach(node => {
      try {
        node.stop()
      } catch {
        // already stopped
      }
    })
    playing.clear()
    playHead = 0

    if (state.modelSpeaking) {
      set({ modelSpeaking: false })
    }
  }

  async function startMic() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error('This window has no microphone access.')
    }

    // A second start (a reconnect, a repeated click) must not leak the first context and stream.
    stopMic()

    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
    })
    const Ctx = window.AudioContext || window.webkitAudioContext

    try {
      micCtx = new Ctx({ sampleRate: GL_INPUT_RATE })
    } catch {
      micCtx = new Ctx()
    }

    micSource = micCtx.createMediaStreamSource(micStream)
    // ScriptProcessor, not AudioWorklet: Chromium loads no worklet module on the Desktop file:// origin
    // (blob: and data: both fail there). Measured mic cost per frame is 0.036 ms of a 64 ms budget.
    micNode = micCtx.createScriptProcessor(GL_CHUNK, 1, 1)
    micSink = micCtx.createGain()
    micSink.gain.value = 0
    micNode.onaudioprocess = event => {
      const input = event.inputBuffer.getChannelData(0)
      const level = harkRms(input)
      inLevel = inLevel * 0.6 + level * 0.4

      // A muted or dead call must not train the noise floor or count as the user speaking.
      if (state.muted || !live() || state.phase !== 'live') {
        return
      }

      noiseFloor = level < noiseFloor ? noiseFloor * 0.9 + level * 0.1 : noiseFloor * 0.998 + level * 0.002
      ambientPeak = Math.max(level, ambientPeak * 0.95)

      if (level > Math.max(0.02, noiseFloor * 3)) {
        lastUserVoiceAt = harkNow()
      }

      const pcm = harkFloatToPcm16(harkResample(input, micCtx.sampleRate, GL_INPUT_RATE))
      send({
        realtimeInput: {
          audio: { data: harkBase64FromBytes(new Uint8Array(pcm.buffer)), mimeType: `audio/pcm;rate=${GL_INPUT_RATE}` }
        }
      })
    }
    micSource.connect(micNode)
    micNode.connect(micSink)
    micSink.connect(micCtx.destination)
  }

  function stopMic() {
    // Each node is torn down on its own: one failure must not leave the others connected.
    const drop = (node, before) => {
      if (!node) {
        return
      }
      try {
        if (before) {
          before(node)
        }
        node.disconnect()
      } catch {
        // already disconnected
      }
    }

    drop(micNode, node => { node.onaudioprocess = null })
    drop(micSource)
    drop(micSink)

    if (micStream) {
      micStream.getTracks().forEach(track => track.stop())
    }

    if (micCtx) {
      micCtx.close().catch(() => undefined)
    }

    micStream = micCtx = micNode = micSource = micSink = null
    inLevel = 0
  }

  function levels() {
    let out = 0

    if (outAnalyser && playing.size) {
      const data = new Uint8Array(outAnalyser.fftSize)
      outAnalyser.getByteTimeDomainData(data)
      let sum = 0

      for (let i = 0; i < data.length; i += 1) {
        const v = (data[i] - 128) / 128
        sum += v * v
      }

      out = Math.sqrt(sum / data.length)
    }

    return { input: state.muted ? 0 : Math.min(1, inLevel * 4), output: Math.min(1, out * 3) }
  }

  // The mic and the speakers need the click's user activation: start both in one go.
  async function begin() {
    ensureOutput()
    await outCtx.resume()
    await startMic()
  }

  // What the notice queue needs to know about speaking, without reaching into the device state.
  function clock() {
    return { playing: playing.size, lastAudioAt: lastModelAudioAt, lastUserVoiceAt }
  }

  function idle() {
    return !playing.size || !outCtx || outCtx.currentTime >= playHead
  }

  // Recent loudest mic reading (~1 s window): how noisy the room is right now.
  function noiseLevel() {
    return ambientPeak
  }

  function cue() {
    if (!outCtx) {
      return
    }
    try {
      const osc = outCtx.createOscillator()
      const gain = outCtx.createGain()
      osc.frequency.value = 880
      gain.gain.setValueAtTime(0.12, outCtx.currentTime)
      gain.gain.exponentialRampToValueAtTime(0.0001, outCtx.currentTime + 0.08)
      osc.connect(gain)
      gain.connect(outGain)
      osc.start()
      osc.stop(outCtx.currentTime + 0.09)
    } catch {
      // A silent tool blip beats a broken call.
    }
  }

  function teardown() {
    stopMic()
    flushPlayback()

    if (outCtx) {
      outCtx.close().catch(() => undefined)
      outCtx = outGain = outAnalyser = null
    }
  }

  return { begin, playPcm, flushPlayback, levels, clock, idle, teardown, ensureOutput, startMic, stopMic, noiseLevel, cue }
}

// ── store: the one place the call's state lives ─────────────────────────────────────────────────

function harkStore(env) {
  const listeners = new Set()
  const state = {
    phase: 'idle', // idle | connecting | live | reconnecting | ending | error
    error: '',
    muted: false,
    pausedUntil: 0,
    modelSpeaking: false,
    userSpeaking: false,
    model: '',
    voice: '',
    persona: '',
    personaLabel: '',
    agentName: 'Hermes', // this profile's display name, from the backend
    startedAt: 0,
    transcript: [], // { id, role: 'user'|'assistant'|'system', text, ts, final }
    activity: [], // { id, name, label, status: 'running'|'done'|'error', detail, ts }
    jobs: [], // { id, request, sessionId, status, lastTool, partial, result, startedAt, finishedAt }
    toolQueue: { running: false, depth: 0, waiting: [] }, // voice tool calls waiting their turn
    journal: { running: [], finished: [] }, // what the previous call left behind
    editApproval: null, // { id, path, op, line, before, after } waiting for the user's click
    delegation: null // the newest job that is still working, for the stage and the orb
  }
  let seq = 0
  let emitQueued = false

  function emit() {
    if (emitQueued) {
      return
    }

    emitQueued = true
    Promise.resolve().then(() => {
      emitQueued = false
      const snap = snapshot()
      listeners.forEach(fn => {
        try {
          fn(snap)
        } catch (error) {
          log('warn', `listener failed: ${error}`)
        }
      })
    })
  }

  function snapshot() {
    return {
      ...state,
      transcript: state.transcript.slice(),
      activity: state.activity.slice(),
      jobs: (state.jobs || []).map(j => ({ ...j })),
      delegation: state.delegation ? { ...state.delegation } : null
    }
  }

  function set(patch) {
    Object.assign(state, patch)
    emit()
  }

  function log(level, message) {
    if (env.log) {
      env.log(level, message)
    }
  }

  function nextId(prefix) {
    seq += 1

    return `${prefix}${seq}`
  }

  function addTranscript(role, text, final) {
    const clean = String(text || '')
    const last = state.transcript[state.transcript.length - 1]

    if (last && last.role === role && !last.final) {
      last.text += clean
      last.final = Boolean(final)
      last.ts = harkNow()
    } else if (clean.trim()) {
      state.transcript.push({ id: nextId('t'), role, text: clean, ts: harkNow(), final: Boolean(final) })

      if (state.transcript.length > GL_MAX_TRANSCRIPT) {
        state.transcript.splice(0, state.transcript.length - GL_MAX_TRANSCRIPT)
      }
    }

    emit()
  }

  function sealTranscript(role) {
    const last = state.transcript[state.transcript.length - 1]

    if (last && (!role || last.role === role)) {
      last.final = true
    }
  }

  function addActivity(name, label, status, detail) {
    const item = { id: nextId('a'), name, label, status, detail: detail || '', ts: harkNow() }
    state.activity.push(item)

    if (state.activity.length > GL_MAX_ACTIVITY) {
      state.activity.splice(0, state.activity.length - GL_MAX_ACTIVITY)
    }

    emit()

    return item
  }

  function finishActivity(item, status, detail) {
    item.status = status
    if (detail !== undefined) {
      item.detail = detail
    }
    emit()
  }

  function subscribe(fn) {
    listeners.add(fn)
    fn(snapshot())

    return () => listeners.delete(fn)
  }

  return { state, set, emit, snapshot, log, nextId, addTranscript, sealTranscript, addActivity, finishActivity, subscribe }
}

function createGeminiLiveEngine(env) {
  const store = harkStore(env)
  const wire = {}
  const audio = harkAudio(env, store, wire)
  const { state, set, snapshot, log, addTranscript, subscribe } = store
  const { levels, teardown: teardownAudio } = audio
  const link = harkLink(env, store, audio, wire)
  const {
    send, connect, reconnect, handleFrame, queueNotice, scheduleNotices, flushNotices, recoverFromQuota, carryOver
  } = link
  const tools = harkTools(env, store, link, wire)
  const {
    refreshBrief, stopTracking, dropApproval, answerApproval, gestureAnswered,
    syncApproval, listenForApproval, runTool, visual, noteProgress, notePartial, CLIENT_TOOLS, threadIndex, finishDelegation,
    enqueueTool, cancelQueuedTool, clearToolQueue, jobCap, startTracking, pollJob
  } = tools
  // Every factory reaches the others through wire, and only through wire.
  wire.send = link.send
  wire.live = link.live
  wire.scheduleNotices = delay => link.scheduleNotices(delay)
  wire.mcpBrief = tools.mcpBrief
  wire.runTool = call => runTool(call)
  wire.answerEdit = choice => answerEdit(choice)
  wire.enqueueTool = call => enqueueTool(call)
  wire.cancelQueuedTool = id => cancelQueuedTool(id)
  wire.clearToolQueue = () => clearToolQueue()
  wire.listenForApproval = () => listenForApproval()
  wire.cancelledCalls = tools.cancelledCalls
  wire.cue = () => audio.cue()
  wire.noteToolWait = ms => link.noteToolWait(ms)
  wire.fail = message => fail(message)
  wire.stop = reason => stop(reason)
  wire.setMuted = muted => setMuted(muted)
  // ── lifecycle ────────────────────────────────────────────────────────────────────────────────

  function fail(message) {
    link.end()
    stopTracking()
    teardown()
    dropApproval()
    set({ phase: 'error', error: message, modelSpeaking: false, userSpeaking: false })
  }

  function teardown() {
    teardownAudio()
    link.teardown()
    tools.cancelPause()
  }

  async function start(options) {
    if (state.phase === 'connecting' || state.phase === 'live' || state.phase === 'reconnecting') {
      return
    }

    link.begin()
    // The transcript is the call's memory: a dropped call must not take it away. A new call
    // continues the same conversation, and the first connect carries it over as context.
    const before = state.transcript.slice()
    set({
      phase: 'connecting',
      error: '',
      muted: false,
      pausedUntil: 0,
      startedAt: harkNow(),
      transcript: before,
      activity: [],
      delegation: null,
      model: (options && options.model) || '',
      voice: (options && options.voice) || '',
      persona: (options && options.persona) || ''
    })

    try {
      // The mic prompt and the AudioContexts need the click's user activation: start them first.
      await audio.begin()
      const [context] = await Promise.all([
        env.chatContext ? env.chatContext().catch(() => ({})) : {},
        refreshBrief().catch(error => log('warn', `MCP catalog unavailable: ${(error && error.message) || error}`)),
        loadJournal()
      ])
      const carried = before.some(row => row.role === 'user' || row.role === 'assistant')
      await connect({
        ...(options || {}),
        context: carried ? { ...context, carry_over: carryOver() } : context
      })
      if (carried) {
        addTranscript('system', 'Call resumed with the conversation so far', true)
      }
      set({ phase: 'live' })
    } catch (error) {
      if (/quota/i.test(String(error && error.message)) && recoverFromQuota()) {
        return
      }
      const message =
        error && error.name === 'NotAllowedError'
          ? 'Microphone access was denied. Allow it in your system settings and try again.'
          : (error && error.message) || String(error)
      fail(message)
    }
  }

  async function loadJournal() {
    try {
      const out = await env.rest('/journal')
      const running = (out && out.running) || []
      const finished = (out && out.finished) || []

      set({ journal: { running, finished } })
      if (!running.length) {
        return
      }

      // Only a session that still exists is worth tracking again.
      const live = await env.rpc('session.active_list', {}, 10000).catch(() => null)
      const ids = new Set(((live && live.sessions) || []).map(s => s.id))
      const tracked = new Set((state.jobs || []).map(j => j.id))
      const attach = running
        .filter(j => j.session && (!live || ids.has(j.session)) && !tracked.has(j.job))
        .slice(-jobCap())
        .map(j => ({
          id: j.job, request: j.request || '', sessionId: j.session, status: 'working',
          lastTool: '', partial: '', result: '', toolCount: 0, resumed: true, resumedAt: harkNow(),
          startedAt: harkNow() - (Number(j.minutes_ago) || 0) * 60000
        }))

      if (!attach.length) {
        return
      }

      state.jobs = [...(state.jobs || []), ...attach].slice(-jobCap())
      set({ delegation: attach[attach.length - 1] })
      startTracking()
    } catch (error) {
      log('warn', `journal unavailable: ${(error && error.message) || error}`)
    }
  }

  // One line into the journal project, so the next call knows what this one was about.
  function noteJournal() {
    const jobs = state.jobs || []
    const asked = jobs.map(j => j.request).filter(Boolean).slice(-5)
    const running = jobs.filter(j => j.status === 'working').map(j => j.request).filter(Boolean).slice(-5)

    if (!asked.length && !running.length) {
      return
    }

    void env.rest('/journal/note', { method: 'POST', body: { asked, running } }).catch(() => undefined)
  }

  // One parked file edit waits on screen; only the user's click decides it.
  async function answerEdit(choice) {
    const pending = state.editApproval

    if (!pending) {
      return
    }

    set({ editApproval: null })
    try {
      const out = await env.rest('/edit/answer', {
        method: 'POST', body: { id: pending.id, approve: choice === 'approve' }
      })
      const said = out && out.status === 'applied'
        ? `The user approved the change to ${pending.path}; it is written.`
        : out && out.status === 'denied'
          ? 'The user denied the change; nothing was written.'
          : 'That change could not be applied.'
      addTranscript('system', said, true)
      send({ realtimeInput: { text: `[System] ${said} Say it in one short sentence.` } })
    } catch (error) {
      log('warn', `edit answer failed: ${(error && error.message) || error}`)
    }
  }

  async function stop() {
    if (state.phase === 'idle') {
      return
    }

    link.end()
    noteJournal()
    flushEvents()
    set({ phase: 'ending' })
    stopTracking()
    teardown()
    dropApproval()
    set({ phase: 'idle', modelSpeaking: false, userSpeaking: false })
  }

  function setMuted(muted) {
    const next = Boolean(muted)

    if (next && !state.muted) {
      send({ realtimeInput: { audioStreamEnd: true } })
    }

    if (!next) {
      state.pausedUntil = 0
    }

    set({ muted: next })
  }

  function switchPersona(persona) {
    if (state.phase !== 'live') {
      set({ persona })

      return
    }

    void reconnect('swap', { persona, voice: state.voice })
  }

  function switchVoice(voice) {
    if (state.phase !== 'live') {
      set({ voice })

      return
    }

    void reconnect('swap', { persona: state.persona, voice })
  }

  function sendText(text) {
    const clean = harkSquash(text)

    if (!clean || state.phase !== 'live') {
      return false
    }

    addTranscript('user', clean, true)

    link.resetNudge()

    return send({ realtimeInput: { text: clean } })
  }

  return {
    start,
    stop,
    setMuted,
    toggleMute: () => setMuted(!state.muted),
    switchPersona,
    switchVoice,
    sendText,
    subscribe,
    snapshot,
    levels,
    visual,
    cancelHermes: () => CLIENT_TOOLS.cancel_hermes(),
    answerEdit: choice => answerEdit(choice),
    answerApproval,
    gestureAnswered,
    _test: {
      syncApproval, gestureAnswered, listenForApproval, handleFrame, runTool, CLIENT_TOOLS, threadIndex, state,
      enqueueTool, cancelQueuedTool, clearToolQueue, pollJob, startTracking, harkEvent, flushEvents,
      queueNotice, flushNotices, finishDelegation, noteProgress, notePartial, progress: GL_PROGRESS
    }
  }
}
