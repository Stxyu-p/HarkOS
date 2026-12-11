/* hark v3 — Shared reactive UI state, constants & formatting utilities */

export const THEME_KEY = 'hark.standalone.theme'
export const FOCUS_KEY = 'hark.standalone.focus'
export const SKIN_KEY = 'hark.standalone.orbSkin'

export const VIEW_TITLES = {
  studio: 'Studio',
  dictate: 'Dictate',
  activity: 'Activity',
  tools: 'Plugins & Capabilities',
  settings: 'Settings'
}

export const VIEW_ALIASES = {
  plugins: 'tools'
}

export const ORB_SKINS = [
  {
    id: 'obsidian-mist',
    name: 'Obsidian Mist',
    desc: 'Signature 3D depth-shaded particle sphere with tool morphing.'
  },
  {
    id: 'liquid-aurora',
    name: 'Liquid Aurora',
    desc: 'Layered translucent fluid ribbons and metaball aura.'
  },
  {
    id: 'acoustic-rings',
    name: 'Acoustic Rings',
    desc: 'Precision harmonic concentric rings reacting to voice peaks.'
  },
  {
    id: 'constellation',
    name: 'Constellation',
    desc: 'Fine star-field sphere linked by delicate geometric filaments.'
  }
]

export const DICTATE_MODES = [
  { id: 'smart', label: 'Smart Clean', hint: 'Removes fillers & fixes self-corrections' },
  { id: 'verbatim', label: 'Verbatim', hint: 'Exact words with personal dictionary' },
  { id: 'translate_en', label: 'Translate EN', hint: 'Speak Thai/mixed, paste crisp English' },
  { id: 'rewrite', label: 'Rewrite Selection', hint: 'Transform selected text by voice instruction' }
]

export const MIKA_PRESET = {
  persona: 'mika',
  voice: 'Callirrhoe',
  persona_warmth: 'warm',
  persona_pushback: 'candid',
  persona_verbosity: 'natural',
  persona_playfulness: 'playful'
}

export const PRESETS = {
  handsfree: {
    label: 'Hands-Free Secretary',
    desc: 'Vision, Desktop, Quick Facts & Voice Approve on · Balanced pace.',
    patch: {
      screen_look: true,
      desktop_tools: true,
      voice_approval: true,
      google_search: true,
      call_journal: true,
      turn_detection: 'balanced'
    }
  },
  coding: {
    label: 'Coding Partner',
    desc: 'Project files, guarded edits & Vision on · Patient turn-taking.',
    patch: {
      screen_look: true,
      file_tools: true,
      file_edits: true,
      desktop_tools: true,
      voice_approval: false,
      google_search: true,
      turn_detection: 'patient'
    }
  },
  private: {
    label: 'Private Voice Chat',
    desc: 'Vision, Desktop & file access off · Snappy voice-only mode.',
    patch: {
      screen_look: false,
      desktop_tools: false,
      file_tools: false,
      file_edits: false,
      google_search: false,
      voice_approval: false,
      turn_detection: 'snappy'
    }
  }
}

export const state = {
  status: null,
  models: [],
  activeView: 'studio',
  appMode: 'assistant',
  activeSettingsTab: 'identity',
  activeActivityTab: 'missions',
  activeDictateTab: 'history',
  focusMode: false,
  theme: 'dark',
  orbSkin: 'obsidian-mist',
  orbGesture: '',
  orbGestureUntil: 0,
  orbOverlayRunning: false,
  hotkeys: { enabled: true, bindings: {}, registered: {}, failed: {} },
  localNotes: [],
  sseConnected: false,
  pointerX: 0,
  pointerY: 0,
  pendingPrompt: '',
  ambient: { window: '', clipboard_chars: 0, active_missions: 0, mouse_yielded: false, last_dictated_text: '' },
  liveAutoDuckedByDictate: false,
  approvals: [],
  missions: [],
  trinity: null,
  mcpServers: [],
  evolution: { incidents: [], ledger: [], dictionary: {} },
  dictate: {
    recording: false,
    mode: 'smart',
    rms: 0,
    lastEntry: null,
    history: [],
    dictionary: { terms: [], phonetic_map: {}, aliases: {} }
  },
  latestProgress: null,
  progressLog: [],
  editingPersona: null,
  snap: null
}

const listeners = new Set()

export function subscribe(fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

export function notify(topic = 'all') {
  for (const fn of listeners) {
    try {
      fn(topic, state)
    } catch {}
  }
}

export function esc(str) {
  return String(str == null ? '' : str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

let toastTimer = 0
export function toast(msg) {
  const el = document.getElementById('toast')
  if (!el) return
  el.textContent = msg
  el.classList.add('toast--show')
  clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => el.classList.remove('toast--show'), 2400)
}

export function formatDuration(startedAt) {
  if (!startedAt) return ''
  const sec = Math.max(0, Math.floor((Date.now() - startedAt) / 1000))
  const m = String(Math.floor(sec / 60)).padStart(2, '0')
  const s = String(sec % 60).padStart(2, '0')
  return `${m}:${s}`
}

export function formatTime(ts) {
  if (!ts) return ''
  try {
    const d = typeof ts === 'number' && ts < 1e12 ? new Date(ts * 1000) : new Date(ts)
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  } catch {
    return ''
  }
}

export function normalizeApprovals(payload) {
  if (!payload) return []
  const list = Array.isArray(payload) ? payload : (payload.pending || payload.approvals || [])
  return list.filter(item => item && (!item.status || item.status === 'pending'))
}

export function hasMutatingPending() {
  const engineAppr = state.snap && state.snap.editApproval
  if (engineAppr && engineAppr.mutating) return true
  return (state.approvals || []).some(a => a.mutating)
}
export const hasTier4Pending = hasMutatingPending  // legacy alias
