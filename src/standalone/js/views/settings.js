/* hark v3 — View 5: Settings (3 Presets + 7 Categories, Live Key Recorder, Mika Preset, Export/Import) */

import { api } from '../api.js'
import { t } from '../i18n.js'
import { DICTATE_MODES, ORB_SKINS, PRESETS, esc, state, toast } from '../state.js'

const TABS = [
  { id: 'identity', title: 'Identity & Persona', group: 'quick' },
  { id: 'voice', title: 'Voice, Dictate & TTS', group: 'quick' },
  { id: 'brain', title: 'Brain & Models', group: 'quick' },
  { id: 'safety', title: 'Permissions & Safety', group: 'quick' },
  { id: 'hotkeys', title: 'Hotkeys & App', group: 'advanced' },
  { id: 'orb', title: 'Orb & Appearance', group: 'advanced' },
  { id: 'memory', title: 'Memory & Continuity', group: 'advanced' }
]

const BRAIN_MODES = [
  { id: 'auto', label: 'Auto (Gemini Pool)' },
  { id: 'openai_compat', label: '9router / OpenAI-Compat' },
  { id: 'gemini', label: 'Gemini Free Pool' }
]

const LANGUAGE_CHOICES = [
  { id: 'auto', label: 'Auto (Mirror User)' },
  { id: 'th', label: 'Thai-First (ภาษาไทย + Eng Tech)' },
  { id: 'en', label: 'English-First' }
]

const TTS_VOICE_CHOICES = [
  { id: 'auto', label: 'Auto (Match Language)' },
  { id: 'th-TH-PremwadeeNeural', label: 'Thai · Premwadee (Female)' },
  { id: 'th-TH-NiwatNeural', label: 'Thai · Niwat (Male)' },
  { id: 'en-US-AriaNeural', label: 'English · Aria (Female)' },
  { id: 'en-US-GuyNeural', label: 'English · Guy (Male)' }
]

const HOTKEY_ROWS = [
  { action: 'toggle_call', settingKey: 'hotkey_call', label: 'Start / End Voice Call', hint: 'Toggle hands-free full-duplex Gemini Live session.', fallback: 'alt+shift+h' },
  { action: 'toggle_mute', settingKey: 'hotkey_mute', label: 'Mute / Unmute Mic', hint: 'Silence microphone during an active call.', fallback: 'alt+shift+m' },
  { action: 'toggle_dictate', settingKey: 'hotkey_dictate', label: 'Dictate (Smart Clean)', hint: 'Start or stop voice dictation into the focused cursor.', fallback: 'alt+shift+d' },
  { action: 'toggle_translate', settingKey: 'hotkey_translate', label: 'Dictate (Translate EN)', hint: 'Speak Thai or mixed speech and paste crisp English.', fallback: 'alt+shift+t' },
  { action: 'toggle_orb', settingKey: 'hotkey_orb', label: 'Floating Desktop Orb', hint: 'Show or hide the always-on-top native desktop Orb.', fallback: 'alt+shift+o' },
  { action: 'point_ask', settingKey: 'hotkey_point_ask', label: 'Point & Ask (Cursor Snap)', hint: 'Capture an 800×600 crop around your mouse cursor.', fallback: 'alt+shift+a' }
]

const PERSONA_AXES = [
  { key: 'persona_warmth', label: 'Warmth', levels: ['cool', 'balanced', 'warm'] },
  { key: 'persona_pushback', label: 'Pushback', levels: ['gentle', 'candid', 'sharp'] },
  { key: 'persona_verbosity', label: 'Verbosity', levels: ['terse', 'natural', 'detailed'] },
  { key: 'persona_playfulness', label: 'Playfulness', levels: ['serious', 'subtle', 'playful'] }
]

const TIER_MATRIX = [
  { tier: 'Tier 0', rule: 'Auto-run silently', ex: 'Time, window title, clipboard, read-only status' },
  { tier: 'Tier 1', rule: 'Auto-run + progress', ex: 'Web search, file read, git status/diff, pytest' },
  { tier: 'Tier 2', rule: 'Workspace confirmation', ex: 'Workspace file edits, benign scripts (Voice or UI)' },
  { tier: 'Tier 3', rule: 'Elevated confirmation', ex: 'External writes, outside workspace edits' },
  { tier: 'Tier 4', rule: 'Click-Only Hard Lock', ex: 'Destructive shell, git push/reset, self-evolution patches (Voice forbidden)' }
]

const MODIFIER_KEYS = new Set(['Control', 'Alt', 'Shift', 'Meta', 'OS'])

function formatComboDisplay(spec) {
  const raw = String(spec || '').trim()
  if (!raw) return 'Unbound'
  return raw.split('+').map(part => {
    const p = part.trim().toLowerCase()
    if (p === 'ctrl' || p === 'control') return 'Ctrl'
    if (p === 'alt') return 'Alt'
    if (p === 'shift') return 'Shift'
    if (p === 'win' || p === 'meta' || p === 'super') return 'Win'
    if (p.length === 1) return p.toUpperCase()
    return p.charAt(0).toUpperCase() + p.slice(1)
  }).join('+')
}

function keyEventToCombo(e) {
  if (MODIFIER_KEYS.has(e.key)) return null
  const parts = []
  if (e.ctrlKey) parts.push('ctrl')
  if (e.altKey) parts.push('alt')
  if (e.shiftKey) parts.push('shift')
  if (e.metaKey) parts.push('win')

  let main = ''
  const code = String(e.code || '')
  if (/^Key([A-Z])$/.test(code)) main = code.slice(3).toLowerCase()
  else if (/^Digit([0-9])$/.test(code)) main = code.slice(5)
  else if (/^F([1-9]|1[0-2])$/.test(code)) main = code.toLowerCase()
  else if (code === 'Space') main = 'space'
  else if (code === 'Tab') main = 'tab'
  else if (code === 'Enter') main = 'enter'
  else if (code === 'Backspace') main = 'backspace'
  else if (code.startsWith('Arrow')) main = code.slice(5).toLowerCase()
  else main = String(e.key || '').trim().toLowerCase()

  if (!main || main === 'unidentified' || main === 'dead') return null
  if (!parts.length && !/^f([1-9]|1[0-2])$/.test(main)) return null
  parts.push(main)
  return parts.join('+')
}

function overlayUrl() {
  try {
    return `${window.location.origin}/overlay`
  } catch {
    return 'http://127.0.0.1:8787/overlay'
  }
}

export function createSettingsView(ctx) {
  const $ = id => document.getElementById(id)
  const el = {
    subline: $('settingsSubline'),
    sysBadges: $('settingsSysBadges'),
    nav: $('settingsNav'),
    body: $('settingsBody')
  }

  let brainTestResult = null
  let recordingHotkey = null
  let memoryInventory = null
  let memoryInventoryLoading = false
  let memoryInventoryError = ''
  let advancedOpen = false

  function cancelRecording() {
    if (!recordingHotkey) return
    recordingHotkey = null
    window.removeEventListener('keydown', onRecordKeyDown, true)
  }

  async function refreshHotkeys() {
    try {
      const res = await api.hotkeys()
      if (res) {
        state.hotkeys = {
          enabled: res.enabled !== false,
          bindings: res.bindings || {},
          registered: res.registered || {},
          failed: res.failed || {}
        }
        if (state.activeView === 'settings') render()
      }
    } catch {}
  }

  async function commitHotkey(action, settingKey, combo) {
    const s = (state.status && state.status.settings) || {}
    const bindings = Object.assign({}, state.hotkeys.bindings || {})
    for (const row of HOTKEY_ROWS) {
      if (!bindings[row.action]) bindings[row.action] = s[row.settingKey] || row.fallback
    }
    bindings[action] = combo
    try {
      const res = await api.saveHotkeys({
        enabled: s.hotkeys_enabled !== false,
        bindings
      })
      if (res) {
        state.hotkeys = {
          enabled: res.enabled !== false,
          bindings: res.bindings || bindings,
          registered: res.registered || {},
          failed: res.failed || {}
        }
      }
      await ctx.loadStatus()
      const failedReason = state.hotkeys.failed && state.hotkeys.failed[action]
      if (failedReason) toast(`Hotkey conflict (${formatComboDisplay(combo)}): ${failedReason}`)
      else toast(`Bound ${formatComboDisplay(combo)}`)
    } catch (err) {
      // Fallback to direct settings save if /hotkeys endpoint is unavailable
      await ctx.saveSettings({ [settingKey]: combo }, `Saved ${formatComboDisplay(combo)}`)
    }
    render()
  }

  function onRecordKeyDown(e) {
    if (!recordingHotkey) return
    e.preventDefault()
    e.stopPropagation()
    if (e.key === 'Escape') {
      cancelRecording()
      render()
      return
    }
    const combo = keyEventToCombo(e)
    if (!combo) return
    const target = recordingHotkey
    cancelRecording()
    commitHotkey(target.action, target.settingKey, combo)
  }

  const toggleRow = (key, label, hint, checked) =>
    `<label class="setting-row"><div class="setting-row__info"><span class="setting-row__label">${esc(label)}</span>${hint ? `<span class="setting-row__hint">${esc(hint)}</span>` : ''}</div>` +
    `<input type="checkbox" class="switch" data-setting="${esc(key)}"${checked ? ' checked' : ''} /></label>`

  const selectRow = (key, label, hint, val, choices) =>
    `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">${esc(label)}</span>${hint ? `<span class="setting-row__hint">${esc(hint)}</span>` : ''}</div>` +
    `<select class="field-select" data-setting="${esc(key)}">${choices.map(c => `<option value="${esc(c.id)}"${c.id === val ? ' selected' : ''}>${esc(c.label)}</option>`).join('')}</select></div>`

  const textRow = (key, label, hint, val, placeholder = 'Not set', type = 'text', mono = true) =>
    `<div class="setting-row setting-row--stack"><div class="setting-row__info"><span class="setting-row__label">${esc(label)}</span>${hint ? `<span class="setting-row__hint">${esc(hint)}</span>` : ''}</div>` +
    `<input type="${type}" class="field-input${mono ? ' mono' : ''}" data-setting="${esc(key)}" value="${esc(val || '')}" placeholder="${esc(placeholder)}" /></div>`

  const textareaRow = (key, label, hint, val, placeholder = '', rows = 3) =>
    `<div class="setting-row setting-row--stack"><div class="setting-row__info"><span class="setting-row__label">${esc(label)}</span>${hint ? `<span class="setting-row__hint">${esc(hint)}</span>` : ''}</div>` +
    `<textarea class="field-input" data-setting="${esc(key)}" rows="${rows}" placeholder="${esc(placeholder)}">${esc(val || '')}</textarea></div>`

  function renderIdentity(s) {
    const isMika = (s.persona || (state.status && state.status.persona)) === 'mika'
    const sliders = PERSONA_AXES.map(axis => {
      const cur = s[axis.key] || axis.levels[1]
      const idx = Math.max(0, axis.levels.indexOf(cur))
      return (
        `<div class="setting-row">` +
        `  <div class="setting-row__info"><span class="setting-row__label">${esc(axis.label)}</span><span class="setting-row__hint mono">${esc(axis.levels[idx])}</span></div>` +
        `  <div class="slider-wrap"><input type="range" class="range-slider" min="0" max="${axis.levels.length - 1}" step="1" value="${idx}" data-axis-key="${esc(axis.key)}" data-axis-levels="${esc(axis.levels.join(','))}" /></div>` +
        `</div>`
      )
    }).join('')

    const custom = s.custom_personas || {}
    const names = Object.keys(custom)
    const cur = state.editingPersona || { id: '', label: '', self_name: '', style: '' }
    const listHtml = names.length
      ? names.map(id => {
          const raw = custom[id]
          const item = typeof raw === 'string' ? { label: id, style: raw, self_name: '' } : (raw || {})
          const selfTag = item.self_name ? ` · self: ${item.self_name}` : ''
          return (
            `<div class="setting-row"><div class="setting-row__info">` +
            `<span class="setting-row__label">${esc(item.label || id)} <span class="mono muted-ts">(${esc(id)}${esc(selfTag)})</span></span>` +
            `<span class="setting-row__hint">${esc((item.style || '').slice(0, 110))}</span></div>` +
            `<div class="inline-badges"><button type="button" class="btn btn--sm" data-persona-edit="${esc(id)}">Edit</button>` +
            `<button type="button" class="btn btn--sm btn--ghost" data-persona-del="${esc(id)}">Delete</button></div></div>`
          )
        }).join('')
      : '<div class="setting-row"><span class="setting-row__hint">No custom personas yet. Create one below.</span></div>'

    return (
      `<h2 class="settings-section-title">Identity &amp; Persona</h2>` +
      `<div class="setting-card">` +
      textRow('user_name', 'Your Name', 'How hark addresses you in conversation (e.g. พี่โชค or Alex).', s.user_name, 'e.g. พี่โชค / Alex', 'text', false) +
      selectRow('primary_language', 'Primary Language', 'Controls default spoken language preference across personas.', s.primary_language || 'auto', LANGUAGE_CHOICES) +
      textareaRow('custom_instructions', 'Global Custom Instructions', 'Extra spoken behavior rules appended to every voice session.', s.custom_instructions, 'e.g. Keep answers crisp, speak naturally without markdown or URLs…', 3) +
      `</div>` +
      `<div class="mika-card">` +
      `  <div class="mika-card__info">` +
      `    <span class="mika-card__title">Mika · มิกะ ${isMika ? '<span class="badge badge--ok">Active</span>' : '<span class="badge">Built-in Preset</span>'}</span>` +
      `    <span class="mika-card__desc">Activates Mika persona + Callirrhoe voice + Warm / Candid / Natural / Playful mood sliders in 1 click.</span>` +
      `  </div>` +
      `  <button type="button" class="btn btn--primary btn--sm" id="loadMikaBtn">Load Mika · มิกะ</button>` +
      `</div>` +
      `<div class="setting-card">${sliders}</div>` +
      `<div class="setting-card">${listHtml}</div>` +
      `<div class="setting-card"><div class="setting-row setting-row--stack">` +
      `<div class="setting-row__info"><span class="setting-row__label">${cur.id ? 'Edit Custom Persona' : 'New Custom Persona'}</span>` +
      `<span class="setting-row__hint">Define slug, display label, optional self name, and natural spoken style instructions.</span></div>` +
      `<div class="three-col">` +
      `  <input type="text" class="field-input mono" id="pId" placeholder="slug (e.g. mika)" value="${esc(cur.id)}" />` +
      `  <input type="text" class="field-input" id="pLabel" placeholder="Display label" value="${esc(cur.label)}" />` +
      `  <input type="text" class="field-input" id="pSelfName" placeholder="Self name (e.g. มิกะ)" value="${esc(cur.self_name || '')}" />` +
      `</div>` +
      `<textarea class="field-input" id="pStyle" rows="4" placeholder="Spoken personality, tone, language instructions…">${esc(cur.style)}</textarea>` +
      `<div class="approval-card__actions">${cur.id ? '<button type="button" class="btn btn--sm btn--ghost" id="pCancel">Cancel</button>' : ''}` +
      `<button type="button" class="btn btn--primary btn--sm" id="pSave">Save persona</button></div>` +
      `</div></div>`
    )
  }

  function renderHotkeys(s) {
    const enabled = s.hotkeys_enabled !== false
    const hk = state.hotkeys || {}
    const bindings = hk.bindings || {}
    const registered = hk.registered || {}
    const failed = hk.failed || {}

    const rowsHtml = HOTKEY_ROWS.map(row => {
      const isRec = recordingHotkey && recordingHotkey.action === row.action
      const combo = bindings[row.action] || s[row.settingKey] || row.fallback
      let badgeHtml = ''
      if (!enabled) {
        badgeHtml = '<span class="badge">Disabled</span>'
      } else if (failed[row.action]) {
        badgeHtml = `<span class="badge badge--error" title="${esc(failed[row.action])}">Conflict</span>`
      } else if (registered[row.action]) {
        badgeHtml = '<span class="badge badge--ok">Active</span>'
      } else {
        badgeHtml = '<span class="badge">Saved</span>'
      }
      return (
        `<div class="setting-row">` +
        `  <div class="setting-row__info"><span class="setting-row__label">${esc(row.label)}</span><span class="setting-row__hint">${esc(row.hint)}</span></div>` +
        `  <div class="hotkey-row__controls">` +
        `    ${badgeHtml}` +
        `    <button type="button" class="hotkey-btn${isRec ? ' hotkey-btn--recording' : ''}" data-hotkey-action="${esc(row.action)}" data-hotkey-setting="${esc(row.settingKey)}" title="Click then press a key combo (Esc to cancel)">${isRec ? 'Press keys…' : esc(formatComboDisplay(combo))}</button>` +
        `  </div>` +
        `</div>`
      )
    }).join('')

    const ovUrl = overlayUrl()
    return (
      `<h2 class="settings-section-title">Hotkeys &amp; App</h2>` +
      `<div class="setting-card">` +
      toggleRow('hotkeys_enabled', 'Enable Global Hotkeys', 'Listen for system-wide shortcuts even when hark is minimized.', enabled) +
      rowsHtml +
      `</div>` +
      `<div class="setting-card">` +
      `<div class="setting-row">` +
      `  <div class="setting-row__info"><span class="setting-row__label">Floating Desktop Orb</span><span class="setting-row__hint">Lazy native always-on-top orb with drag-and-drop &amp; Tier 4 hover pill (0 RAM when off).</span></div>` +
      `  <div class="inline-badges">${state.orbOverlayRunning ? '<span class="badge badge--ok">Running</span>' : ''}<button type="button" class="btn btn--sm" id="toggleFloatingOrbBtn">Toggle Floating Desktop Orb</button></div>` +
      `</div>` +
      `<div class="setting-row">` +
      `  <div class="setting-row__info"><span class="setting-row__label">OBS Broadcast Overlay</span><span class="setting-row__hint mono">${esc(ovUrl)}</span></div>` +
      `  <div class="inline-badges"><button type="button" class="btn btn--sm" id="copyOverlayUrlBtn">Copy OBS Overlay URL</button><a class="btn btn--sm btn--ghost" href="/overlay" target="_blank" rel="noopener">Open</a></div>` +
      `</div>` +
      `<div class="setting-row">` +
      `  <div class="setting-row__info"><span class="setting-row__label">Frameless Desktop App Mode</span><span class="setting-row__hint">Launch hark in a dedicated borderless desktop window without browser chrome.</span></div>` +
      `  <code class="kbd">python hark_serve.py --app</code>` +
      `</div>` +
      `</div>`
    )
  }

  function renderBrain(s) {
    const mode = s.brain_mode || 'auto'
    const testBadge = brainTestResult
      ? `<span class="badge mono ${brainTestResult.ok ? 'badge--ok' : 'badge--error'}">${esc(brainTestResult.msg)}</span>`
      : ''
    return (
      `<h2 class="settings-section-title">Brain &amp; Models</h2>` +
      `<div class="setting-card">` +
      selectRow('brain_mode', 'Thinker Brain Mode', 'Route heavy reasoning & missions through 9router / OpenAI-compatible, Direct Key, or the Gemini Pool.', mode, BRAIN_MODES) +
      textRow('brain_base_url', 'Base URL (OpenAI-Compatible)', 'e.g. http://127.0.0.1:20128/v1 or https://openrouter.ai/api/v1', s.brain_base_url, 'http://127.0.0.1:20128/v1') +
      textRow('brain_model', 'Model ID', 'Leave blank for provider default.', s.brain_model, 'e.g. gpt-5.4 / claude-sonnet-4-6 / gemini-3.5-flash-lite') +
      textRow('brain_api_key', 'API Key (Optional)', 'Saved locally in this HARK profile; settings exports omit it. Use an environment variable to avoid storing a raw key here.', s.brain_api_key, 'sk-…', 'password') +
      textRow('brain_api_key_env', 'API Key Env Var', 'Preferred over raw key (e.g. OPENAI_API_KEY, ROUTER_API_KEY).', s.brain_api_key_env, 'OPENAI_API_KEY') +
      `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Connection Check</span><span class="setting-row__hint">Verify endpoint reachability and model response.</span></div>` +
      `<div class="inline-badges">${testBadge}<button type="button" class="btn btn--primary btn--sm" id="brainTestBtn">Test Connection</button></div></div>` +
      `</div>`
    )
  }

  function renderOrb(s) {
    const cur = state.orbSkin || s.orb_skin || 'obsidian-mist'
    const cards = ORB_SKINS.map(sk =>
      `<button type="button" class="skin-card${sk.id === cur ? ' skin-card--active' : ''}" data-skin-pick="${esc(sk.id)}">` +
      `  <span class="skin-card__swatch skin-card__swatch--${esc(sk.id)}"></span>` +
      `  <span class="skin-card__name">${esc(sk.name)}</span>` +
      `  <span class="skin-card__desc">${esc(sk.desc)}</span>` +
      `</button>`
    ).join('')
    return (
      `<h2 class="settings-section-title">Orb &amp; Appearance</h2>` +
      `<div class="skin-grid">${cards}</div>` +
      `<div class="setting-card">` +
      `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Orb Intensity</span><span class="setting-row__hint">0 hides the orb · 55 calm default · 75+ expressive while tools run.</span></div>` +
      `<input type="number" class="field-input field-input--num mono" data-setting="orb_intensity" min="0" max="100" value="${esc(Number(s.orb_intensity ?? 55))}" /></div>` +
      toggleRow('orb_floating', 'Floating Desktop Orb', 'Start native always-on-top desktop Orb overlay (lazy OFF by default).', Boolean(s.orb_floating)) +
      toggleRow('orb_gestures', 'Semantic Action Gestures', 'Show scanline, typing pulse, mission rim dots, and pass/fail bloom on the Orb.', s.orb_gestures !== false) +
      `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">OBS Broadcast Overlay</span><span class="setting-row__hint">Transparent or chroma-key Browser Source at <span class="mono">/overlay</span>.</span></div>` +
      `<div class="inline-badges"><button type="button" class="btn btn--sm" id="copyOverlayUrlBtn">Copy URL</button><a class="btn btn--sm btn--primary" href="/overlay" target="_blank" rel="noopener">Open /overlay</a></div></div>` +
      `<label class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Light Studio Paper Theme</span><span class="setting-row__hint">Switch between Obsidian Graphite (dark) and Studio Paper (light).</span></div>` +
      `<input type="checkbox" class="switch" id="settingsThemeSwitch"${state.theme === 'light' ? ' checked' : ''} /></label>` +
      `<label class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Focus Mode (Hide Transcript Drawer)</span><span class="setting-row__hint">Maximize the centered Living Orb stage in Studio.</span></div>` +
      `<input type="checkbox" class="switch" id="settingsFocusSwitch"${state.focusMode ? ' checked' : ''} /></label>` +
      `</div>`
    )
  }

  function renderVoice(s) {
    const dictateOpts = DICTATE_MODES.map(m => ({ id: m.id, label: m.label }))
    return (
      `<h2 class="settings-section-title">Voice, Dictate &amp; TTS</h2>` +
      `<div class="setting-card">` +
      selectRow('turn_detection', 'Turn Taking Pace', 'How quickly hark responds after you pause.', s.turn_detection || 'balanced', [
        { id: 'patient', label: 'Patient' }, { id: 'balanced', label: 'Balanced' }, { id: 'snappy', label: 'Snappy' }
      ]) +
      toggleRow('tool_earcon', 'Tool Start Blip', 'Subtle acoustic earcon when a tool starts running.', s.tool_earcon !== false) +
      toggleRow('adaptive_endpointing', 'Noise-Adaptive Pauses', 'Extend silence threshold in noisy rooms.', s.adaptive_endpointing !== false) +
      toggleRow('deep_think_voice', 'Deep Think Voice Mode', 'Use gemini-3.8-live-extended-thinking without overwriting your base voice model.', s.deep_think_voice === true) +
      selectRow('visual_widgets_mode', 'Visual Widgets', 'When Studio pops out sandboxed SVG visual cards.', s.visual_widgets_mode || 'on_demand', [
        { id: 'off', label: 'Off' }, { id: 'on_demand', label: 'On-Demand' }, { id: 'smart_auto', label: 'Smart Auto' }
      ]) +
      toggleRow('google_search', 'Quick Facts Grounding', 'Fast grounded search without full mission delegation.', s.google_search !== false) +
      toggleRow('tool_queue', 'Queue Tool Calls', 'Run overlapping tool calls sequentially in order.', s.tool_queue !== false) +
      `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Tool Queue Depth</span></div>` +
      `<input type="number" class="field-input field-input--num mono" data-setting="tool_queue_depth" min="1" max="32" value="${esc(Number(s.tool_queue_depth) || 8)}" /></div>` +
      `</div>` +
      `<div class="setting-card">` +
      selectRow('app_mode', 'Operating Mode', 'Choose whether HARK opens in Assistant (Live + Tools) or isolated Dictate (STT-only) mode.', s.app_mode || 'assistant', [
        { id: 'assistant', label: 'Assistant (Live + Tools)' },
        { id: 'dictate', label: 'Dictate (STT-only)' }
      ]) +
      selectRow('dictate_default_mode', 'Default Dictate Mode', 'Mode used when triggering global dictation hotkey.', s.dictate_default_mode || 'smart', dictateOpts) +
      toggleRow('dictate_restore_clipboard', 'Restore Clipboard after Paste', 'Preserve your prior clipboard content after auto-pasting dictated text.', s.dictate_restore_clipboard !== false) +
      toggleRow('dictate_voice', 'Dictate History & Dictionary by Voice', 'Let the voice search past dictations and teach/remove dictionary terms.', s.dictate_voice !== false) +
      selectRow('tts_voice', 'Local TTS Voice', 'Neural voice used for local edge-tts read-aloud offload.', s.tts_voice || 'auto', TTS_VOICE_CHOICES) +
      `</div>`
    )
  }

  function renderSafety(s) {
    const rows = TIER_MATRIX.map(r =>
      `<div class="tier-row"><span class="badge mono ${r.tier === 'Tier 4' ? 'badge--warn' : ''}">${esc(r.tier)}</span>` +
      `<div class="tier-row__body"><strong>${esc(r.rule)}</strong><span>${esc(r.ex)}</span></div></div>`
    ).join('')
    return (
      `<h2 class="settings-section-title">Permissions &amp; Safety</h2>` +
      `<div class="setting-card">` +
      selectRow('fs_access_mode', 'File Read Scope', 'Controls where files tool can list/read (Secret Blocklist always active).', s.fs_access_mode || 'user_home', [
        { id: 'project', label: 'Project Folder Only' },
        { id: 'workspace', label: 'Workspace Directory' },
        { id: 'user_home', label: 'User Home (Default Read)' }
      ]) +
      textRow('project_root', 'Project Root Folder', 'Choose the folder HARK should use for scoped file reads, searches, and approved edits.', s.project_root, 'Absolute folder path on this device') +
      toggleRow('file_tools', 'Read & Search Files', 'Enable fs_list, fs_find, fs_read (.docx/.pdf), fs_grep.', s.file_tools !== false) +
      toggleRow('shell_tools', 'Run Shell Commands', 'Checks and tests run immediately; anything that changes state parks for approval.', s.shell_tools !== false) +
      toggleRow('file_edits', 'Propose Guarded File Edits', 'Creates .bak snapshots before modifying files.', s.file_edits !== false) +
      toggleRow('screen_look', 'Smart Lazy Vision', 'Capture compressed screen context when needed.', s.screen_look === true) +
      selectRow('vision_crop', 'Default Vision Crop', 'Choose focused window, 800×600 cursor region, or full desktop.', s.vision_crop || 'window', [
        { id: 'window', label: 'Active Window' },
        { id: 'cursor', label: 'Around Cursor (800×600)' },
        { id: 'desktop', label: 'Full Primary Desktop' }
      ]) +
      toggleRow('voice_approval', 'Voice Approval (Tiers 2–3 only)', 'Tier 4 ALWAYS requires explicit UI click regardless of this setting.', s.voice_approval !== false) +
      `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Mission Max Steps</span><span class="setting-row__hint">Step ceiling for autonomous missions (5–40).</span></div>` +
      `<input type="number" class="field-input field-input--num mono" data-setting="mission_max_steps" min="5" max="40" value="${esc(Number(s.mission_max_steps) || 20)}" /></div>` +
      toggleRow('evolution_auto_capture', 'Evolution Auto-Capture', 'Automatically record recurring tool failures and learned lessons.', s.evolution_auto_capture !== false) +
      `</div>` +
      `<div class="setting-card"><div class="tier-matrix">${rows}</div></div>`
    )
  }

  function renderMemoryInventoryPanel() {
    if (memoryInventoryLoading) return '<div class="setting-row"><span class="setting-row__hint">Scanning memory stores…</span></div>'
    if (memoryInventoryError) return '<div class="setting-row"><span class="setting-row__hint">' + esc(memoryInventoryError) + '</span></div>'
    if (!memoryInventory) return '<div class="setting-row"><span class="setting-row__hint">Inventory has not been loaded yet.</span></div>'
    const rows = (memoryInventory.stores || []).map(store => {
      const status = String(store.status || 'unknown').replace(/_/g, ' ')
      const caps = Object.entries(store.hark_capabilities || {})
        .filter(([, value]) => value === true || value === 'delegated')
        .map(([key, value]) => key + (value === 'delegated' ? ' (via provider)' : ''))
      const providerCaps = Array.isArray(store.provider_capabilities)
        ? store.provider_capabilities.join(', ')
        : String(store.provider_capabilities || 'not inspected')
      const engineCaps = Array.isArray(store.engine_capabilities) ? store.engine_capabilities.join(', ') : ''
      const artifacts = (store.artifacts || []).map(item =>
        esc(item.name) + ' · ' + (item.present ? Number(item.size_bytes || 0).toLocaleString() + ' bytes' : item.blocked_symlink ? 'blocked symlink' : item.unreadable ? 'unreadable' : 'not present')
      ).join(' · ')
      const retention = store.retention
        ? 'Retention: ' + (store.retention.max_items == null ? 'provider-defined' : 'max ' + store.retention.max_items + ' items') + (store.retention.expires_after_days == null ? ' · no age expiry' : ' · ' + store.retention.expires_after_days + ' day expiry')
        : ''
      const namespaces = store.namespaces
        ? 'Namespaces: memory=' + String(store.namespaces.memory_project || '') + ' · journal=' + String(store.namespaces.journal_project || '')
        : ''
      return '<div class="setting-row setting-row--stack"><div class="setting-row__info">' +
        '<span class="setting-row__label">' + esc(store.name) + ' <span class="badge mono">' + esc(status) + '</span></span>' +
        '<span class="setting-row__hint">Owner: ' + esc(store.owner || 'unknown') + ' · Storage: ' + esc(store.storage || 'provider-managed') + '</span>' +
        (store.notes ? '<span class="setting-row__hint">' + esc(store.notes) + '</span>' : '') +
        (artifacts ? '<span class="setting-row__hint mono">' + artifacts + '</span>' : '') +
        (namespaces ? '<span class="setting-row__hint">' + esc(namespaces) + '</span>' : '') +
        (retention ? '<span class="setting-row__hint">' + esc(retention) + '</span>' : '') +
        '<span class="setting-row__hint">HARK access: ' + esc(caps.join(', ') || 'none exposed') + ' · Provider operations: ' + esc(providerCaps) + '</span>' +
        (engineCaps ? '<span class="setting-row__hint">Engine lifecycle: ' + esc(engineCaps) + '</span>' : '') +
        '</div></div>'
    }).join('')
    return rows || '<div class="setting-row"><span class="setting-row__hint">No stores reported.</span></div>'
  }

  async function refreshMemoryInventory() {
    memoryInventoryLoading = true
    memoryInventoryError = ''
    const target = $('memoryInventoryBody')
    if (target) target.innerHTML = renderMemoryInventoryPanel()
    try {
      memoryInventory = await api.memoryInventory()
    } catch (err) {
      memoryInventoryError = err.message || 'Could not load memory inventory'
    } finally {
      memoryInventoryLoading = false
      const body = $('memoryInventoryBody')
      if (body) body.innerHTML = renderMemoryInventoryPanel()
    }
  }

  function renderMemory(s) {
    const mem = (state.status && state.status.memory) || {}
    const opts = (mem.options || ['auto', 'memcore', 'builtin', 'none']).map(id => ({
      id, label: id === mem.effective ? `${id} · in use` : id
    }))
    return (
      `<h2 class="settings-section-title">Memory &amp; Continuity</h2>` +
      `<div class="setting-card">` +
      selectRow('memory_provider', 'Memory Provider', 'Active durable cross-session memory backend.', mem.choice || s.memory_provider || 'auto', opts) +
      textRow('memory_project', 'Memory Project', 'Project namespace for recalled memories.', s.memory_project || 'default', 'default') +
      toggleRow('call_journal', 'Call Continuity Journal', 'Store local call summaries, inject recent digests, and write notes to the MemCore journal project when available. Disable to stop future journal writes.', s.call_journal !== false) +
      textRow('journal_project', 'Journal Namespace', 'Kept separate from durable long-term facts.', s.journal_project || 'hark', 'hark') +
      `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Continuity Window (Minutes)</span></div>` +
      `<input type="number" class="field-input field-input--num mono" data-setting="journal_window_minutes" min="1" max="120" value="${esc(Number(s.journal_window_minutes) || 10)}" /></div>` +
      `</div>` +
      `<div class="setting-card">` +
      `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Memory Ownership Inventory</span><span class="setting-row__hint">Read-only scan of data owners, storage locations, retention, and verified HARK/provider capabilities. No memory content is loaded.</span></div><button type="button" class="btn btn--sm" id="refreshMemoryInventoryBtn">Refresh</button></div>` +
      `<div id="memoryInventoryBody">${renderMemoryInventoryPanel()}</div>` +
      `</div>` +
      `<div class="setting-card">` +
      `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Your Activity Data</span><span class="setting-row__hint">Export or clear HARK-owned local event metadata and Call Continuity files. This does not remove MemCore journal copies.</span></div>` +
      `<div class="inline-badges"><button type="button" class="btn btn--sm" id="exportActivityBtn">Export Activity</button><button type="button" class="btn btn--sm btn--ghost" id="clearActivityBtn">Clear Local Activity</button></div></div>` +
      `</div>` +
      `<div class="setting-card">` +
      `<div class="setting-row">` +
      `  <div class="setting-row__info"><span class="setting-row__label">Backup &amp; Portability</span><span class="setting-row__hint">Export or import hark settings as clean JSON (API keys are automatically stripped).</span></div>` +
      `  <div class="inline-badges">` +
      `    <button type="button" class="btn btn--sm" id="exportSettingsBtn">Export Config JSON</button>` +
      `    <button type="button" class="btn btn--sm btn--ghost" id="importSettingsBtn">Import Config JSON</button>` +
      `    <input type="file" id="importSettingsFile" accept=".json,application/json" class="hidden" />` +
      `  </div>` +
      `</div>` +
      `</div>`
    )
  }

  function render() {
    const s = (state.status && state.status.settings) || {}
    if (window.harkSettingsModel && state.status) {
      const m = window.harkSettingsModel(state.status)
      el.subline.textContent = m.line || 'Configure identity, hotkeys, brain routing, orb skins, voice, safety tiers, and memory.'
    }

    const presetMatches = key => {
      const patch = PRESETS[key]?.patch || {}
      return Object.entries(patch).every(([k, v]) => s[k] === v)
    }
    document.querySelectorAll('.preset-card[data-preset]').forEach(btn => {
      const active = presetMatches(btn.dataset.preset)
      btn.classList.toggle('preset-card--active', active)
      btn.setAttribute('aria-pressed', active ? 'true' : 'false')
      const badge = btn.querySelector('.preset-card__badge')
      if (badge) badge.hidden = !active
    })

    if (el.sysBadges && state.status) {
      const st = state.status
      const badge = (label, value) =>
        `<span class="sys-badge">${esc(label)} <b>${esc(value)}</b></span>`
      el.sysBadges.innerHTML = [
        badge('Persona', st.persona || s.persona || '—'),
        badge('Model', st.model || '—'),
        badge('Memory', st.memory_provider || st.memory || s.memory_provider || '—'),
        badge('Keys', `${st.pool?.available ?? '—'}/${st.pool?.keys ?? '—'}`),
        badge('Mode', s.app_mode || state.appMode || 'assistant'),
        badge('Hotkeys', `${Object.keys(state.hotkeys?.registered || {}).length}/6`)
      ].join('')
    }
    const validTab = TABS.some(t => t.id === state.activeSettingsTab) ? state.activeSettingsTab : 'identity'
    state.activeSettingsTab = validTab
    if (TABS.some(t => t.id === validTab && t.group === 'advanced')) advancedOpen = true

    const quickTabs = TABS.filter(t => t.group === 'quick')
    const advTabs = TABS.filter(t => t.group === 'advanced')
    const renderTabBtn = t =>
      `<button type="button" class="nav-item${t.id === validTab ? ' nav-item--active' : ''}" data-stab="${esc(t.id)}"${t.id === validTab ? ' aria-current="page"' : ''}>${esc(t.title)}</button>`

    el.nav.innerHTML =
      `<div class="rail__section-label">${esc(t('settings_quick'))}</div>` +
      quickTabs.map(renderTabBtn).join('') +
      `<button type="button" class="nav-item settings-adv-toggle" id="settingsAdvToggle" aria-expanded="${advancedOpen}">${advancedOpen ? '▾ ' : '▸ '}${esc(t('settings_advanced'))}</button>` +
      (advancedOpen ? advTabs.map(renderTabBtn).join('') : '')

    if (validTab === 'identity') el.body.innerHTML = renderIdentity(s)
    else if (validTab === 'hotkeys') el.body.innerHTML = renderHotkeys(s)
    else if (validTab === 'brain') el.body.innerHTML = renderBrain(s)
    else if (validTab === 'orb') el.body.innerHTML = renderOrb(s)
    else if (validTab === 'voice') el.body.innerHTML = renderVoice(s)
    else if (validTab === 'safety') el.body.innerHTML = renderSafety(s)
    else el.body.innerHTML = renderMemory(s)
    if (validTab === 'memory' && !memoryInventory && !memoryInventoryLoading && !memoryInventoryError) refreshMemoryInventory()
  }

  // Events
  document.querySelectorAll('.preset-card[data-preset]').forEach(btn => {
    btn.addEventListener('click', () => {
      const p = PRESETS[btn.dataset.preset]
      if (p) ctx.saveSettings(p.patch, `Applied ${p.label}`)
    })
  })

  el.nav.addEventListener('click', e => {
    if (e.target.closest('#settingsAdvToggle')) {
      advancedOpen = !advancedOpen
      render()
      return
    }
    const b = e.target.closest('[data-stab]')
    if (!b) return
    cancelRecording()
    state.activeSettingsTab = b.dataset.stab
    state.editingPersona = null
    render()
    if (state.activeSettingsTab === 'hotkeys') refreshHotkeys()
  })

  el.body.addEventListener('change', async e => {
    if (e.target.id === 'settingsThemeSwitch') return ctx.applyTheme(e.target.checked ? 'light' : 'dark', true)
    if (e.target.id === 'settingsFocusSwitch') return ctx.applyFocusMode(e.target.checked)
    if (e.target.id === 'importSettingsFile') {
      const file = e.target.files && e.target.files[0]
      e.target.value = ''
      if (!file) return
      try {
        const text = await file.text()
        const parsed = JSON.parse(text)
        const payload = (parsed && typeof parsed === 'object' && parsed.settings && typeof parsed.settings === 'object')
          ? parsed.settings
          : parsed
        if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
          return toast('Invalid config JSON file')
        }
        await api.importSettings(payload)
        await ctx.loadStatus()
        toast('Imported hark config JSON')
        render()
      } catch (err) {
        toast(err.message || 'Import failed')
      }
      return
    }
    const slider = e.target.closest('[data-axis-key]')
    if (slider) {
      const levels = slider.dataset.axisLevels.split(',')
      const val = levels[Number(slider.value)] || levels[0]
      ctx.saveSettings({ [slider.dataset.axisKey]: val }, `${slider.dataset.axisKey.replace('persona_', '')}: ${val}`)
      return
    }
    const inp = e.target.closest('[data-setting]')
    if (!inp) return
    const key = inp.dataset.setting
    let val = inp.type === 'checkbox' ? inp.checked : inp.type === 'number' ? Number(inp.value) : inp.value.trim()
    if (key === 'mission_max_steps') val = Math.max(5, Math.min(40, Math.round(val || 20)))
    if (key === 'orb_intensity') val = Math.max(0, Math.min(100, Math.round(Number.isFinite(val) ? val : 55)))
    if (key === 'hotkeys_enabled') {
      await ctx.saveSettings({ hotkeys_enabled: val }, val ? 'Global hotkeys enabled' : 'Global hotkeys paused')
      try {
        const res = await api.saveHotkeys({ enabled: val })
        if (res) {
          state.hotkeys = {
            enabled: res.enabled !== false,
            bindings: res.bindings || state.hotkeys.bindings || {},
            registered: res.registered || {},
            failed: res.failed || {}
          }
          render()
        }
      } catch {}
      return
    }
    if (key === 'orb_floating') {
      await ctx.saveSettings({ orb_floating: val }, val ? 'Floating Orb enabled' : 'Floating Orb disabled')
      if (ctx.toggleFloatingOrb) await ctx.toggleFloatingOrb(Boolean(val))
      return
    }
    if (key === 'deep_think_voice' && ctx.engine && typeof ctx.engine.switchModel === 'function') {
      const s = (state.status && state.status.settings) || {}
      ctx.engine.switchModel(val ? 'gemini-3.8-live-extended-thinking' : (s.model || 'gemini-4-live'))
    }
    ctx.saveSettings({ [key]: val }, 'Saved')
  })

  el.body.addEventListener('click', async e => {
    if (e.target.id === 'refreshMemoryInventoryBtn') return refreshMemoryInventory()

    const skinBtn = e.target.closest('[data-skin-pick]')
    if (skinBtn) return ctx.setOrbSkin(skinBtn.dataset.skinPick)

    if (e.target.id === 'loadMikaBtn') {
      if (ctx.activateMika) await ctx.activateMika()
      render()
      return
    }

    const hkBtn = e.target.closest('[data-hotkey-action]')
    if (hkBtn) {
      const action = hkBtn.dataset.hotkeyAction
      const settingKey = hkBtn.dataset.hotkeySetting
      if (recordingHotkey && recordingHotkey.action === action) {
        cancelRecording()
        render()
        return
      }
      cancelRecording()
      recordingHotkey = { action, settingKey }
      window.addEventListener('keydown', onRecordKeyDown, true)
      render()
      return
    }

    if (e.target.id === 'toggleFloatingOrbBtn') {
      if (ctx.toggleFloatingOrb) await ctx.toggleFloatingOrb()
      return
    }

    if (e.target.id === 'copyOverlayUrlBtn') {
      const url = overlayUrl()
      try {
        await navigator.clipboard.writeText(url)
        toast(`Copied ${url}`)
      } catch {
        toast(url)
      }
      return
    }

    if (e.target.id === 'exportActivityBtn') {
      try {
        const blob = await api.exportActivity()
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = 'hark-activity-export.zip'
        document.body.appendChild(a)
        a.click()
        a.remove()
        URL.revokeObjectURL(url)
        toast('Exported HARK activity data')
      } catch (err) {
        toast(err.message || 'Activity export failed')
      }
      return
    }

    if (e.target.id === 'clearActivityBtn') {
      const confirmed = window.confirm('Clear HARK local event metadata and Call Continuity files? This will not delete MemCore journal copies.')
      if (!confirmed) return
      try {
        const result = await api.clearActivity()
        toast('Cleared ' + ((result.deleted || []).join(', ') || 'no local activity files'))
      } catch (err) {
        toast(err.message || 'Could not clear activity data')
      }
      return
    }
    if (e.target.id === 'exportSettingsBtn') {
      try {
        const res = await api.exportSettings()
        const json = JSON.stringify((res && res.settings) || res || {}, null, 2)
        const blob = new Blob([json], { type: 'application/json' })
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = 'hark-settings.json'
        document.body.appendChild(a)
        a.click()
        a.remove()
        URL.revokeObjectURL(url)
        toast('Exported hark-settings.json (keys stripped)')
      } catch (err) {
        toast(err.message || 'Export failed')
      }
      return
    }

    if (e.target.id === 'importSettingsBtn') {
      const picker = $('importSettingsFile')
      if (picker) picker.click()
      return
    }

    if (e.target.id === 'brainTestBtn') {
      const s = (state.status && state.status.settings) || {}
      e.target.disabled = true
      e.target.textContent = 'Testing…'
      try {
        const res = await api.testBrain({
          mode: s.brain_mode || 'auto', base_url: s.brain_base_url || '',
          model: s.brain_model || '', api_key: s.brain_api_key || '', api_key_env: s.brain_api_key_env || ''
        })
        brainTestResult = { ok: res.ok !== false, msg: res.ok !== false ? `OK · ${res.model || res.provider || 'ready'}${res.latency_ms ? ` (${res.latency_ms}ms)` : ''}` : (res.error || 'Failed') }
      } catch (err) {
        brainTestResult = { ok: false, msg: err.message || 'Connection failed' }
      }
      render()
      return
    }

    const editBtn = e.target.closest('[data-persona-edit]')
    if (editBtn && state.status) {
      const id = editBtn.dataset.personaEdit
      const raw = ((state.status.settings && state.status.settings.custom_personas) || {})[id]
      const item = typeof raw === 'string' ? { label: id, style: raw, self_name: '' } : (raw || {})
      state.editingPersona = { id, label: item.label || id, self_name: item.self_name || '', style: item.style || '' }
      return render()
    }

    const delBtn = e.target.closest('[data-persona-del]')
    if (delBtn) {
      try { await api.deletePersona(delBtn.dataset.personaDel); state.editingPersona = null; await ctx.loadStatus(); toast('Persona deleted') }
      catch (err) { toast(err.message || 'Delete failed') }
      return
    }

    if (e.target.id === 'pCancel') { state.editingPersona = null; return render() }

    if (e.target.id === 'pSave') {
      const name = ($('pId').value || '').trim().toLowerCase()
      const label = ($('pLabel').value || '').trim() || name
      const self_name = ($('pSelfName').value || '').trim()
      const style = ($('pStyle').value || '').trim()
      if (!name || !style) return toast('Persona slug and style are required')
      try {
        await api.savePersona({ name, label, self_name, style })
        state.editingPersona = null
        await ctx.loadStatus()
        toast(`Saved persona ${label}`)
      } catch (err) {
        toast(err.message || 'Save failed')
      }
    }
  })

  return { render, refreshHotkeys }
}
