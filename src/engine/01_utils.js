// ── hark engine ─────────────────────────────────────────────────────────────────────────
// Shared by the Desktop half (desktop/plugin.js) and the web dashboard tab (dashboard/dist/index.js);
// scripts/build.py inlines this file into both, so it must stay import-free and framework-free.
//
// One call = one engine. It owns the Gemini Live WebSocket (opened with a single-use ephemeral
// token the backend minted; the user's key never reaches this code), the microphone
// (16 kHz PCM up) and the speaker (24 kHz PCM down), and the tool router.
// The host supplies the doors through `env`:
//
//   env.rest(path, { method, body })      → backend (/api/plugins/hark/…)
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
const GL_RECONNECT_ATTEMPTS = 4

function harkNow() {
  return Date.now()
}

// Gemini puts the human reason in the close frame. Quota and policy closes are final: retrying
// only burns the next token, so they end the call with a next step instead of reconnecting.
// Requests that would surface secrets. File and shell tools can read files, so this gate
// covers every voice route into them, not only run_readonly.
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

// The whole utterance must be the decision, so "approve... no, wait" or "ตกลง เดี๋ยวก่อน" is not a yes.
const GL_APPROVE = /^[\s.,!?'"()\-]*(?:(?:yes,?\s+)?approved?(?:\s+(?:it|that))?|ตกลง(?:ครับ|ค่ะ|เลย)?|อนุมัติ(?:ครับ|ค่ะ|เลย)?|ยืนยัน(?:ครับ|ค่ะ|เลย)?|ลุยเลย|ทำเลย|ได้เลย|โอเค)[\s.,!?'"()\-]*$/i
const GL_DENY = /^[\s.,!?'"()\-]*(?:(?:no,?\s+)?(?:deny|denied|reject)(?:\s+(?:it|that))?|ยกเลิก(?:ครับ|ค่ะ|เลย)?|ปฏิเสธ(?:ครับ|ค่ะ|เลย)?|ไม่ต้อง(?:ครับ|ค่ะ|แล้ว)?|ไม่เอา(?:ครับ|ค่ะ|แล้ว)?|หยุดก่อน)[\s.,!?'"()\-]*$/i

// What the user sees of a notice: the news (after the [System] tag), without the instructions.
function harkNoticeShown(text) {
  return String(text || '')
    .replace(/^\[System\]\s*/, '')
    .replace(/\s+(?:Tell the user briefly\.|Tell the user in plain speech\.|Say it in one short sentence\.|Acknowledge it in a few words\.|Acknowledge it in a word or two[^.]*\.)\s*$/g, '')
    .trim()
}

const GL_SECRET_REFUSAL = {
  refused: true,
  layer: 'secrets',
  reason: 'that would expose secrets',
  note: 'Not run. Secret files and credentials stay private on every route. Say so in a sentence and do not offer another way.'
}

// Tried in order when a fresh call hits a quota close before Gemini has said anything.
const GL_FALLBACK_MODEL = 'gemini-2.5-flash-native-audio-latest'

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

// "I'll check that", "let me look it up": a spoken promise to act.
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
    orbSkin: settings.orb_skin || 'obsidian-mist',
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
          { key: 'google_search', kind: 'toggle', label: 'Quick facts', hint: 'Google Search grounding for fast answers.', value: on('google_search') },
          { key: 'voice_approval', kind: 'toggle', label: 'Answer approvals by voice', hint: 'Say approve or deny. Use headphones.', value: on('voice_approval') },
          { key: 'dictate_voice', kind: 'toggle', label: 'Dictate by voice', hint: 'Search dictate history and teach dictionary terms by voice.', value: on('dictate_voice') },
          {
            key: 'turn_detection', kind: 'select', label: 'Turn taking', value: s.turn_detection || 'balanced',
            choices: [{ id: 'patient', label: 'Patient' }, { id: 'balanced', label: 'Balanced' }, { id: 'snappy', label: 'Snappy' }]
          },
          {
            key: 'orb_skin', kind: 'select', label: 'Orb skin', value: s.orb_skin || 'obsidian-mist',
            choices: [
              { id: 'obsidian-mist', label: 'Obsidian Mist' },
              { id: 'liquid-aurora', label: 'Liquid Aurora' },
              { id: 'acoustic-rings', label: 'Acoustic Rings' },
              { id: 'constellation', label: 'Constellation' }
            ]
          }
        ]
      },
      {
        id: 'access',
        title: 'What the voice may do',
        fields: [
          {
            key: 'approval_mode', kind: 'select', label: 'Approval mode', hint: 'Confirm parks changes for approval; YOLO auto-runs everything.', value: s.approval_mode || 'confirm',
            choices: [{ id: 'confirm', label: 'Confirm' }, { id: 'yolo', label: 'YOLO' }]
          },
          { key: 'mcp_tools', kind: 'toggle', label: 'MCP tools', hint: 'Use the servers connected to this profile.', value: on('mcp_tools') },
          { key: 'phone_tools', kind: 'toggle', label: 'iPhone tools', hint: 'Alarms, timers and reminders.', value: on('phone_tools') },
          { key: 'desktop_tools', kind: 'toggle', label: 'Desktop & media tools', hint: 'Open websites, control media playback, and read stories aloud.', value: on('desktop_tools') },
          { key: 'system_checks', kind: 'toggle', label: 'System checks', hint: 'Time, disk, memory, git status.', value: on('system_checks') },
          { key: 'readonly_shell', kind: 'toggle', label: 'Read-only commands', hint: 'macOS and Linux only.', value: on('readonly_shell') },
          { key: 'readonly_reviewer_model', kind: 'text', label: 'Safety reviewer', hint: 'Model that reviews read-only commands.', value: s.readonly_reviewer_model || 'gemini-3.5-flash-lite' },
          { key: 'share_chat_context', kind: 'toggle', label: 'Read the open chat', hint: 'The voice sees recent chat context.', value: on('share_chat_context') }
        ]
      },
      {
        id: 'project',
        title: 'Project folder',
        fields: [
          { key: 'project_root', kind: 'text', label: 'Folder', hint: 'The only folder it can read or edit.', value: s.project_root || '' },
          { key: 'file_tools', kind: 'toggle', label: 'Read files and search', value: on('file_tools') },
          { key: 'browser_tools', kind: 'toggle', label: 'Web page control', hint: 'Open, read, click and fill a page in Chromium.', value: on('browser_tools') },
          {
            key: 'browser_provider', kind: 'select', label: 'Browser provider', hint: 'Auto picks the live provider; pin Playwright or BSK to force one.', value: s.browser_provider || 'auto',
            choices: [{ id: 'auto', label: 'Auto' }, { id: 'playwright', label: 'Playwright' }, { id: 'bsk', label: 'BSK (live)' }]
          },
          { key: 'file_edits', kind: 'toggle', label: 'Propose edits', hint: 'Nothing is written without your click.', value: on('file_edits') },
          { key: 'screen_look', kind: 'toggle', label: 'Look at the screen', hint: 'One compressed screenshot, only when visual context is needed.', value: on('screen_look') }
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
          { key: 'deep_think_voice', kind: 'toggle', label: 'Deep Think voice', hint: 'Use extended thinking Live model without changing your default model.', value: on('deep_think_voice') },
          {
            key: 'visual_widgets_mode', kind: 'select', label: 'Visual widgets',
            value: s.visual_widgets_mode || 'on_demand',
            choices: [
              { id: 'off', label: 'Off' },
              { id: 'on_demand', label: 'On-Demand' },
              { id: 'smart_auto', label: 'Smart Auto' }
            ]
          }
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

// Strip markdown so a tool reply reads as plain facts to the voice model.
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

// Tool symbols as line art in a -1..1 box. They are sampled into dots, so every symbol can be drawn
// by the same dots.
