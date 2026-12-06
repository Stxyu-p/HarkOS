/* hark v3 — View 5: Settings (3 Presets + 6 Linear Categories: Brain, Orb, Safety, Voice, Memory, Persona Studio) */

import { api } from '../api.js'
import { ORB_SKINS, PRESETS, esc, state, toast } from '../state.js'

const TABS = [
  { id: 'brain', title: 'Brain & Models' },
  { id: 'orb', title: 'Orb & Appearance' },
  { id: 'safety', title: 'Permissions & Safety' },
  { id: 'voice', title: 'Voice & Pace' },
  { id: 'memory', title: 'Memory & Continuity' },
  { id: 'personas', title: 'Persona Studio' }
]

const BRAIN_MODES = [
  { id: 'auto', label: 'Hermes Auto (Detect)' },
  { id: 'openai_compat', label: '9router / OpenAI-Compat' },
  { id: 'direct', label: 'Direct API Key' },
  { id: 'gemini', label: 'Gemini Free Pool' }
]

const PERSONA_AXES = [
  { key: 'persona_warmth', label: 'Warmth', levels: ['cool', 'balanced', 'warm', 'affectionate'] },
  { key: 'persona_pushback', label: 'Pushback', levels: ['gentle', 'candid', 'direct', 'razor'] },
  { key: 'persona_verbosity', label: 'Verbosity', levels: ['terse', 'natural', 'expressive', 'detailed'] },
  { key: 'persona_playfulness', label: 'Playfulness', levels: ['serious', 'subtle', 'witty', 'playful'] }
]

const TIER_MATRIX = [
  { tier: 'Tier 0', rule: 'Auto-run silently', ex: 'Time, window title, clipboard, read-only status' },
  { tier: 'Tier 1', rule: 'Auto-run + progress', ex: 'Web search, file read, git status/diff, pytest' },
  { tier: 'Tier 2', rule: 'Workspace confirmation', ex: 'Workspace file edits, benign scripts (Voice or UI)' },
  { tier: 'Tier 3', rule: 'Elevated confirmation', ex: 'External writes, outside workspace edits' },
  { tier: 'Tier 4', rule: 'Click-Only Hard Lock', ex: 'Destructive shell, git push/reset, self-evolution patches (Voice forbidden)' }
]

export function createSettingsView(ctx) {
  const $ = id => document.getElementById(id)
  const el = {
    subline: $('settingsSubline'),
    nav: $('settingsNav'),
    body: $('settingsBody')
  }

  let brainTestResult = null

  const toggleRow = (key, label, hint, checked) =>
    `<label class="setting-row"><div class="setting-row__info"><span class="setting-row__label">${esc(label)}</span>${hint ? `<span class="setting-row__hint">${esc(hint)}</span>` : ''}</div>` +
    `<input type="checkbox" class="switch" data-setting="${esc(key)}"${checked ? ' checked' : ''} /></label>`

  const selectRow = (key, label, hint, val, choices) =>
    `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">${esc(label)}</span>${hint ? `<span class="setting-row__hint">${esc(hint)}</span>` : ''}</div>` +
    `<select class="field-select" data-setting="${esc(key)}">${choices.map(c => `<option value="${esc(c.id)}"${c.id === val ? ' selected' : ''}>${esc(c.label)}</option>`).join('')}</select></div>`

  const textRow = (key, label, hint, val, placeholder = 'Not set', type = 'text') =>
    `<div class="setting-row setting-row--stack"><div class="setting-row__info"><span class="setting-row__label">${esc(label)}</span>${hint ? `<span class="setting-row__hint">${esc(hint)}</span>` : ''}</div>` +
    `<input type="${type}" class="field-input mono" data-setting="${esc(key)}" value="${esc(val || '')}" placeholder="${esc(placeholder)}" /></div>`

  function renderBrain(s) {
    const mode = s.brain_mode || 'auto'
    const testBadge = brainTestResult
      ? `<span class="badge mono ${brainTestResult.ok ? 'badge--ok' : 'badge--error'}">${esc(brainTestResult.msg)}</span>`
      : ''
    return (
      `<div class="setting-card">` +
      selectRow('brain_mode', 'Thinker Brain Mode', 'Route heavy reasoning & missions through Hermes, 9router, Direct Key, or Gemini Pool.', mode, BRAIN_MODES) +
      textRow('brain_base_url', 'Base URL (OpenAI-Compatible)', 'e.g. http://127.0.0.1:20128/v1 or https://openrouter.ai/api/v1', s.brain_base_url, 'http://127.0.0.1:20128/v1') +
      textRow('brain_model', 'Model ID', 'Leave blank for provider default.', s.brain_model, 'e.g. gpt-5.4 / claude-sonnet-4-6 / gemini-3.5-flash-lite') +
      textRow('brain_api_key', 'API Key (Optional)', 'Stored locally in ~/.hark/config.json; or reference an env var below.', s.brain_api_key, 'sk-…', 'password') +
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
      `<div class="skin-grid">${cards}</div>` +
      `<div class="setting-card">` +
      `<label class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Light Studio Paper Theme</span><span class="setting-row__hint">Switch between Obsidian Graphite (dark) and Studio Paper (light).</span></div>` +
      `<input type="checkbox" class="switch" id="settingsThemeSwitch"${state.theme === 'light' ? ' checked' : ''} /></label>` +
      `<label class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Focus Mode (Hide Transcript Drawer)</span><span class="setting-row__hint">Maximize the centered Living Orb stage in Studio.</span></div>` +
      `<input type="checkbox" class="switch" id="settingsFocusSwitch"${state.focusMode ? ' checked' : ''} /></label>` +
      `</div>`
    )
  }

  function renderSafety(s) {
    const rows = TIER_MATRIX.map(r =>
      `<div class="tier-row"><span class="badge mono ${r.tier === 'Tier 4' ? 'badge--warn' : ''}">${esc(r.tier)}</span>` +
      `<div class="tier-row__body"><strong>${esc(r.rule)}</strong><span>${esc(r.ex)}</span></div></div>`
    ).join('')
    return (
      `<div class="setting-card">` +
      selectRow('fs_access_mode', 'File Read Scope', 'Controls where files tool can list/read (Secret Blocklist always active).', s.fs_access_mode || 'user_home', [
        { id: 'project', label: 'Project Folder Only' },
        { id: 'workspace', label: 'Workspace Directory' },
        { id: 'user_home', label: 'User Home (Default Read)' }
      ]) +
      textRow('project_root', 'Project Root Folder', 'Default workspace for Tier 2 file edits and grep.', s.project_root, 'C:\\Users\\…\\Workspace') +
      toggleRow('file_tools', 'Read & Search Files', 'Enable fs_list, fs_find, fs_read (.docx/.pdf), fs_grep.', s.file_tools !== false) +
      toggleRow('file_edits', 'Propose Guarded File Edits', 'Creates .bak snapshots before modifying files.', s.file_edits !== false) +
      toggleRow('screen_look', 'Smart Lazy Vision', 'Capture compressed screen context when needed.', s.screen_look === true) +
      selectRow('vision_crop', 'Default Vision Crop', 'Choose focused window, 800×600 cursor region, or full desktop.', s.vision_crop || 'window', [
        { id: 'window', label: 'Active Window' },
        { id: 'cursor', label: 'Around Cursor (800×600)' },
        { id: 'desktop', label: 'Full Primary Desktop' }
      ]) +
      toggleRow('voice_approval', 'Voice Approval (Tiers 2–3 only)', 'Tier 4 ALWAYS requires explicit UI click regardless of this setting.', s.voice_approval !== false) +
      `</div>` +
      `<div class="setting-card"><div class="tier-matrix">${rows}</div></div>`
    )
  }

  function renderVoice(s) {
    return (
      `<div class="setting-card">` +
      selectRow('turn_detection', 'Turn Taking Pace', 'How quickly hark responds after you pause.', s.turn_detection || 'balanced', [
        { id: 'patient', label: 'Patient' }, { id: 'balanced', label: 'Balanced' }, { id: 'snappy', label: 'Snappy' }
      ]) +
      toggleRow('tool_earcon', 'Tool Start Blip', 'Subtle acoustic earcon when a tool starts running.', s.tool_earcon !== false) +
      toggleRow('adaptive_endpointing', 'Noise-Adaptive Pauses', 'Extend silence threshold in noisy rooms.', s.adaptive_endpointing !== false) +
      toggleRow('google_search', 'Quick Facts Grounding', 'Fast grounded search without full mission delegation.', s.google_search !== false) +
      toggleRow('tool_queue', 'Queue Tool Calls', 'Run overlapping tool calls sequentially in order.', s.tool_queue !== false) +
      `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Tool Queue Depth</span></div>` +
      `<input type="number" class="field-input field-input--num mono" data-setting="tool_queue_depth" min="1" max="32" value="${esc(Number(s.tool_queue_depth) || 8)}" /></div>` +
      `</div>`
    )
  }

  function renderMemory(s) {
    const mem = (state.status && state.status.memory) || {}
    const opts = (mem.options || ['auto', 'memcore', 'builtin', 'none']).map(id => ({
      id, label: id === mem.effective ? `${id} · in use` : id
    }))
    return (
      `<div class="setting-card">` +
      selectRow('memory_provider', 'Memory Provider', 'Active durable cross-session memory backend.', mem.choice || s.memory_provider || 'auto', opts) +
      textRow('memory_project', 'Memory Project', 'Project namespace for recalled memories.', s.memory_project || 'default', 'default') +
      toggleRow('call_journal', 'Call Continuity Journal', 'Inject recent call digests into new sessions.', s.call_journal !== false) +
      textRow('journal_project', 'Journal Namespace', 'Kept separate from durable long-term facts.', s.journal_project || 'hark', 'hark') +
      `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__label">Continuity Window (Minutes)</span></div>` +
      `<input type="number" class="field-input field-input--num mono" data-setting="journal_window_minutes" min="1" max="120" value="${esc(Number(s.journal_window_minutes) || 10)}" /></div>` +
      `</div>`
    )
  }

  function renderPersonas(s) {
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
    const cur = state.editingPersona || { id: '', label: '', style: '' }
    const listHtml = names.length
      ? names.map(id => {
          const item = custom[id] || {}
          return (
            `<div class="setting-row"><div class="setting-row__info">` +
            `<span class="setting-row__label">${esc(item.label || id)} <span class="mono muted-ts">(${esc(id)})</span></span>` +
            `<span class="setting-row__hint">${esc((item.style || '').slice(0, 100))}</span></div>` +
            `<div class="inline-badges"><button type="button" class="btn btn--sm" data-persona-edit="${esc(id)}">Edit</button>` +
            `<button type="button" class="btn btn--sm btn--ghost" data-persona-del="${esc(id)}">Delete</button></div></div>`
          )
        }).join('')
      : '<div class="setting-row"><span class="setting-row__hint">No custom personas yet. Create one below.</span></div>'

    return (
      `<div class="setting-card">${sliders}</div>` +
      `<div class="setting-card">${listHtml}</div>` +
      `<div class="setting-card"><div class="setting-row setting-row--stack">` +
      `<div class="setting-row__info"><span class="setting-row__label">${cur.id ? 'Edit Custom Persona' : 'New Custom Persona'}</span>` +
      `<span class="setting-row__hint">Define slug, label, and natural spoken style instructions.</span></div>` +
      `<div class="two-col"><input type="text" class="field-input mono" id="pId" placeholder="slug (e.g. mika)" value="${esc(cur.id)}" />` +
      `<input type="text" class="field-input" id="pLabel" placeholder="Display label" value="${esc(cur.label)}" /></div>` +
      `<textarea class="field-input" id="pStyle" rows="4" placeholder="Spoken personality, tone, language instructions…">${esc(cur.style)}</textarea>` +
      `<div class="approval-card__actions">${cur.id ? '<button type="button" class="btn btn--sm btn--ghost" id="pCancel">Cancel</button>' : ''}` +
      `<button type="button" class="btn btn--primary btn--sm" id="pSave">Save persona</button></div>` +
      `</div></div>`
    )
  }

  function render() {
    const s = (state.status && state.status.settings) || {}
    if (window.harkSettingsModel && state.status) {
      const m = window.harkSettingsModel(state.status)
      el.subline.textContent = m.line || 'Configure brain routing, orb skins, safety tiers, voice pace, memory, and personas.'
    }
    const tab = state.activeSettingsTab
    el.nav.innerHTML = TABS.map(t =>
      `<button type="button" class="nav-item${t.id === tab ? ' nav-item--active' : ''}" data-stab="${esc(t.id)}"${t.id === tab ? ' aria-current="page"' : ''}>${esc(t.title)}</button>`
    ).join('')

    if (tab === 'brain') el.body.innerHTML = renderBrain(s)
    else if (tab === 'orb') el.body.innerHTML = renderOrb(s)
    else if (tab === 'safety') el.body.innerHTML = renderSafety(s)
    else if (tab === 'voice') el.body.innerHTML = renderVoice(s)
    else if (tab === 'memory') el.body.innerHTML = renderMemory(s)
    else el.body.innerHTML = renderPersonas(s)
  }

  // Events
  document.querySelectorAll('.preset-card[data-preset]').forEach(btn => {
    btn.addEventListener('click', () => {
      const p = PRESETS[btn.dataset.preset]
      if (p) ctx.saveSettings(p.patch, `Applied ${p.label}`)
    })
  })
  el.nav.addEventListener('click', e => {
    const b = e.target.closest('[data-stab]')
    if (!b) return
    state.activeSettingsTab = b.dataset.stab
    state.editingPersona = null
    render()
  })
  el.body.addEventListener('change', e => {
    if (e.target.id === 'settingsThemeSwitch') return ctx.applyTheme(e.target.checked ? 'light' : 'dark', true)
    if (e.target.id === 'settingsFocusSwitch') return ctx.applyFocusMode(e.target.checked)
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
    const val = inp.type === 'checkbox' ? inp.checked : inp.type === 'number' ? Number(inp.value) : inp.value.trim()
    ctx.saveSettings({ [key]: val }, 'Saved')
  })
  el.body.addEventListener('click', async e => {
    const skinBtn = e.target.closest('[data-skin-pick]')
    if (skinBtn) return ctx.setOrbSkin(skinBtn.dataset.skinPick)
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
      const item = ((state.status.settings && state.status.settings.custom_personas) || {})[id] || {}
      state.editingPersona = { id, label: item.label || id, style: item.style || '' }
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
      const style = ($('pStyle').value || '').trim()
      if (!name || !style) return toast('Persona slug and style are required')
      try { await api.savePersona({ name, label, style }); state.editingPersona = null; await ctx.loadStatus(); toast(`Saved persona ${label}`) }
      catch (err) { toast(err.message || 'Save failed') }
    }
  })

  return { render }
}
