/* hark — Standalone Production Web App Controller
   Zero-bundler vanilla JS wired to /engine.js and /api/plugins/hark/* */
;(function () {
  'use strict'

  const API_BASE = '/api/plugins/hark'
  const THEME_KEY = 'hark.standalone.theme'
  const FOCUS_KEY = 'hark.standalone.focus'
  const METER_BARS = 16

  const VIEW_TITLES = {
    studio: 'Studio',
    activity: 'Activity',
    tools: 'Tools & Pool',
    settings: 'Settings'
  }

  const CAP_PILLS = [
    { key: 'screen_look', label: 'Vision' },
    { key: 'desktop_tools', label: 'Desktop' },
    { key: 'voice_approval', label: 'Voice Approve' },
    { key: 'google_search', label: 'Quick Facts' },
    { key: 'call_journal', label: 'Journal' }
  ]

  const TOOL_CARDS = [
    {
      id: 'desktop',
      title: 'Desktop & Media',
      settingKey: 'desktop_tools',
      desc: 'Launch apps, websites, YouTube/Spotify, and control playback or volume hands-free.',
      tags: ['desktop_open', 'media_control']
    },
    {
      id: 'reader',
      title: 'Universal Reader & Local TTS',
      settingKey: 'desktop_tools',
      desc: 'Read novels, files, web articles, or clipboard aloud with persistent bookmarks and edge-tts offload.',
      tags: ['read_aloud', 'edge-tts']
    },
    {
      id: 'vision',
      title: 'Smart Lazy Vision & UI Tree',
      settingKey: 'screen_look',
      desc: 'Inspect the active window, clipboard, UI Automation controls, or take a compressed screen capture on demand.',
      tags: ['look', 'desktop_context']
    },
    {
      id: 'web',
      title: 'Web Search & Page Q&A',
      settingKey: 'google_search',
      desc: 'Fast grounded web search and URL summarization routed through the 15K RPD workhorse pool.',
      tags: ['ask_web']
    },
    {
      id: 'files',
      title: 'Project Files & Guarded Edits',
      settingKey: 'file_tools',
      desc: 'Search and read project files safely, and propose line edits with explicit on-screen approval.',
      tags: ['read_file', 'grep_project', 'edit_line']
    },
    {
      id: 'timers',
      title: 'Local Desktop Timers',
      settingKey: 'desktop_tools',
      desc: 'Set countdown reminders locally without needing an external phone bridge.',
      tags: ['set_timer']
    },
    {
      id: 'mcp',
      title: 'Local MCP Servers',
      settingKey: 'mcp_tools',
      desc: 'Connect to standalone stdio JSON-RPC 2.0 MCP tools configured in ~/.hark/mcp.json.',
      tags: ['local_mcp']
    },
    {
      id: 'memory',
      title: 'Memory & Call Journal',
      settingKey: 'call_journal',
      desc: 'Recall and save durable preferences across calls and carry context into the next session.',
      tags: ['recall_memory', 'remember']
    }
  ]

  const PRESETS = {
    handsfree: {
      label: 'Hands-Free Secretary',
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

  // ── State ──────────────────────────────────────────────────────────────────────────────────────
  let status = null
  let models = []
  let activeView = 'studio'
  let activeSettingsTab = 'voice'
  let focusMode = false
  let pendingPrompt = ''
  let cmdSeq = 0
  let lastFavKey = ''
  let toastTimer = null
  let cmdkOpen = false
  let cmdkItems = []
  let cmdkIndex = 0
  let editingPersona = null // { id, label, style } or null

  // ── DOM References ─────────────────────────────────────────────────────────────────────────────
  const $ = id => document.getElementById(id)
  const el = {
    favicon: $('favicon'),
    brandCore: $('brandCore'),
    railSub: $('railSub'),
    railDot: $('railDot'),
    railMode: $('railMode'),
    railPool: $('railPool'),
    poolPill: $('poolPill'),
    themeBtn: $('themeBtn'),
    themeLabel: $('themeLabel'),
    mobileCmdkBtn: $('mobileCmdkBtn'),
    mobileThemeBtn: $('mobileThemeBtn'),
    activityBadge: $('activityBadge'),
    topbarHeading: $('topbarHeading'),
    topbarMeta: $('topbarMeta'),
    focusBtn: $('focusBtn'),
    focusLabel: $('focusLabel'),
    topbarCallBtn: $('topbarCallBtn'),
    studioLayout: $('studioLayout'),
    stageWrap: $('stageWrap'),
    capPills: $('capPills'),
    orbCanvas: $('orb'),
    meter: $('meter'),
    stagePhase: $('stagePhase'),
    stageSubtitle: $('stageSubtitle'),
    stageError: $('stageError'),
    quickPrompts: $('quickPrompts'),
    studioApproval: $('studioApproval'),
    studioApprovalTitle: $('studioApprovalTitle'),
    studioApprovalLine: $('studioApprovalLine'),
    studioApprovalDiff: $('studioApprovalDiff'),
    studioApproveBtn: $('studioApproveBtn'),
    studioDenyBtn: $('studioDenyBtn'),
    callBtn: $('callBtn'),
    callBtnText: $('callBtnText'),
    muteBtn: $('muteBtn'),
    sayInput: $('sayInput'),
    sendBtn: $('sendBtn'),
    modelSelect: $('modelSelect'),
    voiceSelect: $('voiceSelect'),
    personaSelect: $('personaSelect'),
    transcriptCount: $('transcriptCount'),
    transcriptBody: $('transcriptBody'),
    queueStatusBadge: $('queueStatusBadge'),
    activityApproval: $('activityApproval'),
    activityApprovalTitle: $('activityApprovalTitle'),
    activityApprovalLine: $('activityApprovalLine'),
    activityApprovalDiff: $('activityApprovalDiff'),
    activityApproveBtn: $('activityApproveBtn'),
    activityDenyBtn: $('activityDenyBtn'),
    activityTimeline: $('activityTimeline'),
    refreshToolsBtn: $('refreshToolsBtn'),
    poolMode: $('poolMode'),
    poolKeys: $('poolKeys'),
    poolModel: $('poolModel'),
    poolMemory: $('poolMemory'),
    toolsGrid: $('toolsGrid'),
    settingsSubline: $('settingsSubline'),
    settingsNav: $('settingsNav'),
    settingsBody: $('settingsBody'),
    cmdkTrigger: $('cmdkTrigger'),
    cmdkBackdrop: $('cmdkBackdrop'),
    cmdkInput: $('cmdkInput'),
    cmdkList: $('cmdkList'),
    toast: $('toast')
  }

  // ── Helpers ────────────────────────────────────────────────────────────────────────────────────
  function esc(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
  }

  function toast(msg) {
    el.toast.textContent = msg
    el.toast.classList.add('toast--show')
    clearTimeout(toastTimer)
    toastTimer = setTimeout(() => el.toast.classList.remove('toast--show'), 2200)
  }

  function formatDuration(startedAt) {
    if (!startedAt) return ''
    const sec = Math.max(0, Math.floor((Date.now() - startedAt) / 1000))
    const m = String(Math.floor(sec / 60)).padStart(2, '0')
    const s = String(sec % 60).padStart(2, '0')
    return `${m}:${s}`
  }

  function formatTime(ts) {
    if (!ts) return ''
    try {
      return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    } catch {
      return ''
    }
  }

  async function rest(path, init) {
    const opts = Object.assign({ method: 'GET', headers: {} }, init || {})
    if (opts.body && typeof opts.body !== 'string') {
      opts.headers['Content-Type'] = 'application/json'
      opts.body = JSON.stringify(opts.body)
    }
    const res = await fetch(API_BASE + path, opts)
    const text = await res.text()
    let data = null
    try { data = text ? JSON.parse(text) : {} } catch { data = { detail: text } }
    if (!res.ok) {
      const err = new Error((data && (data.detail || data.error)) || `HTTP ${res.status}`)
      err.status = res.status
      throw err
    }
    return data
  }

  // ── Dynamic Favicon & Theme ────────────────────────────────────────────────────────────────────
  function setFavicon(stateKey) {
    if (stateKey === lastFavKey) return
    lastFavKey = stateKey
    const palette = {
      idle: { ring: '#8f97a6', inner: '#eef0f4', core: '#eef0f4' },
      live: { ring: '#3dd68c', inner: '#3dd68c', core: '#3dd68c' },
      muted: { ring: '#f0b44c', inner: '#f0b44c', core: '#f0b44c' },
      error: { ring: '#f16a6a', inner: '#f16a6a', core: '#f16a6a' }
    }[stateKey] || { ring: '#8f97a6', inner: '#eef0f4', core: '#eef0f4' }

    const svg =
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">' +
      '<rect width="32" height="32" rx="8" fill="#14161b"/>' +
      `<circle cx="16" cy="16" r="10.5" fill="none" stroke="${palette.ring}" stroke-width="1.6" stroke-opacity="0.5"/>` +
      `<circle cx="16" cy="16" r="6.5" fill="none" stroke="${palette.inner}" stroke-width="1.8" stroke-opacity="0.88"/>` +
      `<circle cx="16" cy="16" r="2.9" fill="${palette.core}"/>` +
      '</svg>'
    el.favicon.href = 'data:image/svg+xml,' + encodeURIComponent(svg)
    el.brandCore.setAttribute('fill', stateKey === 'idle' ? 'var(--text-primary)' : palette.core)
  }

  function applyTheme(theme) {
    const next = theme === 'light' ? 'light' : 'dark'
    document.documentElement.setAttribute('data-theme', next)
    el.themeLabel.textContent = next === 'dark' ? 'Light' : 'Dark'
    try { localStorage.setItem(THEME_KEY, next) } catch {}
  }

  function toggleTheme() {
    const current = document.documentElement.getAttribute('data-theme') || 'dark'
    const next = current === 'dark' ? 'light' : 'dark'
    applyTheme(next)
    toast(next === 'dark' ? 'Dark theme' : 'Light theme')
  }

  function applyFocusMode(enabled) {
    focusMode = Boolean(enabled)
    el.studioLayout.classList.toggle('studio--focus', focusMode)
    el.focusLabel.textContent = focusMode ? 'Show Transcript' : 'Transcript'
    try { localStorage.setItem(FOCUS_KEY, focusMode ? '1' : '0') } catch {}
  }

  // ── Engine & Orb Setup ─────────────────────────────────────────────────────────────────────────
  const engine = window.createGeminiLiveEngine({
    rest: (path, init) => rest(path, init),
    log: () => {}
  })
  const orb = window.harkCreateOrb()

  // Populate 16 meter bars
  const meterBars = []
  for (let i = 0; i < METER_BARS; i++) {
    const bar = document.createElement('span')
    bar.className = 'meter__bar'
    el.meter.appendChild(bar)
    meterBars.push(bar)
  }

  // ── View Routing ───────────────────────────────────────────────────────────────────────────────
  function switchView(view) {
    if (!VIEW_TITLES[view]) return
    activeView = view
    document.querySelectorAll('.nav-item').forEach(btn => {
      const on = btn.dataset.view === view
      btn.classList.toggle('nav-item--active', on)
      if (on) btn.setAttribute('aria-current', 'page')
      else btn.removeAttribute('aria-current')
    })
    document.querySelectorAll('.view').forEach(panel => {
      panel.classList.toggle('view--active', panel.id === `view-${view}`)
    })
    el.topbarHeading.textContent = VIEW_TITLES[view]
    el.focusBtn.classList.toggle('hidden', view !== 'studio')
    el.topbarCallBtn.classList.toggle('hidden', view === 'studio')
    if (view === 'settings') renderSettings()
    if (view === 'tools') renderTools()
    if (view === 'activity') renderActivity(engine.snapshot())
  }

  // ── Status & Settings API ──────────────────────────────────────────────────────────────────────
  async function loadStatus() {
    try {
      status = await rest('/status')
    } catch (err) {
      el.topbarMeta.textContent = 'Offline'
      el.stageError.textContent = err.message || 'Could not reach hark server'
      el.stageError.classList.remove('hidden')
      return
    }
    populatePickers()
    renderRailFooter()
    renderCapPills()
    renderTools()
    if (activeView === 'settings') renderSettings()
    renderAll(engine.snapshot())

    // Load live models list in background
    rest('/models')
      .then(res => {
        if (res && Array.isArray(res.models) && res.models.length) {
          models = res.models
          populateModelPicker()
        }
      })
      .catch(() => {})
  }

  async function saveSettings(patch, toastMsg) {
    try {
      await rest('/settings', { method: 'POST', body: patch })
      status = await rest('/status')
      populatePickers()
      renderCapPills()
      renderTools()
      if (activeView === 'settings') renderSettings()
      renderAll(engine.snapshot())
      if (toastMsg) toast(toastMsg)
    } catch (err) {
      toast(window.harkWriteError ? window.harkWriteError(err) : (err.message || 'Save failed'))
    }
  }

  function populateModelPicker() {
    if (!status) return
    const current = (status.settings && status.settings.model) || status.model || 'gemini-4-live'
    const list = models.length ? models.slice() : [{ id: current, label: current }]
    if (!list.some(m => (m.id || m) === current)) {
      list.unshift({ id: current, label: current })
    }
    el.modelSelect.innerHTML = list
      .map(m => {
        const id = typeof m === 'string' ? m : m.id
        const label = typeof m === 'string' ? m : (m.label || m.id)
        return `<option value="${esc(id)}"${id === current ? ' selected' : ''}>${esc(label)}</option>`
      })
      .join('')
  }

  function populatePickers() {
    if (!status) return
    populateModelPicker()
    const voices = status.voices || ['Aoede']
    const curVoice = (status.settings && status.settings.voice) || status.voice || voices[0]
    el.voiceSelect.innerHTML = voices
      .map(v => `<option value="${esc(v)}"${v === curVoice ? ' selected' : ''}>Voice · ${esc(v)}</option>`)
      .join('')

    const personas = status.personas || [{ id: 'hermes', label: 'Hermes' }]
    const curPersona = (status.settings && status.settings.persona) || status.persona || 'hermes'
    el.personaSelect.innerHTML = personas
      .map(p => `<option value="${esc(p.id)}"${p.id === curPersona ? ' selected' : ''}>${esc(p.label)}</option>`)
      .join('')
  }

  function renderRailFooter() {
    if (!status) return
    el.railSub.textContent = status.version ? `Voice Secretary · v${status.version}` : 'Voice Secretary'
    el.railMode.textContent = status.host_mode === 'standalone' ? 'Standalone' : 'Hermes Bridge'
    const pool = status.pool || {}
    const total = Number(pool.keys || 0)
    const avail = Number(pool.available != null ? pool.available : total)
    el.railPool.textContent = total > 0 ? `${avail}/${total} keys` : (status.configured ? '1 key' : 'No key')
  }

  // ── Capability Pills ───────────────────────────────────────────────────────────────────────────
  function renderCapPills() {
    const s = (status && status.settings) || {}
    el.capPills.innerHTML = CAP_PILLS.map(cap => {
      const on = cap.key === 'screen_look' ? s[cap.key] === true : s[cap.key] !== false
      return (
        `<button type="button" class="cap-pill${on ? ' cap-pill--on' : ''}" data-cap="${esc(cap.key)}" aria-pressed="${on}">` +
        `<span class="cap-pill__dot"></span>` +
        `<span>${esc(cap.label)}</span>` +
        `</button>`
      )
    }).join('')
  }

  // ── Tools & Pool View ──────────────────────────────────────────────────────────────────────────
  function renderTools() {
    if (!status) return
    const s = status.settings || {}
    const pool = status.pool || {}
    const total = Number(pool.keys || 0)
    const avail = Number(pool.available != null ? pool.available : total)
    const cooling = Number(pool.cooling || 0)

    el.poolMode.textContent = status.host_mode === 'standalone' ? 'Standalone' : 'Hermes Bridge'
    el.poolKeys.textContent = total > 0
      ? `${avail}/${total} ready${cooling ? ` (${cooling} cool)` : ''}`
      : (status.configured ? 'Single key' : 'Not configured')
    el.poolModel.textContent = s.model || status.model || 'gemini-4-live'
    el.poolMemory.textContent = status.memory_provider || (status.memory && status.memory.effective) || 'none'

    el.toolsGrid.innerHTML = TOOL_CARDS.map(card => {
      const on = card.settingKey === 'screen_look' ? s[card.settingKey] === true : s[card.settingKey] !== false
      return (
        `<article class="card">` +
        `  <div class="card__top">` +
        `    <span class="card__title">${esc(card.title)}</span>` +
        `    <input type="checkbox" class="switch" data-tool-key="${esc(card.settingKey)}" aria-label="Toggle ${esc(card.title)}"${on ? ' checked' : ''} />` +
        `  </div>` +
        `  <p class="card__desc">${esc(card.desc)}</p>` +
        `  <div class="card__tags">` +
        card.tags.map(t => `<span class="tag mono">${esc(t)}</span>`).join('') +
        `  </div>` +
        `</article>`
      )
    }).join('')
  }

  // ── Settings View (Linear-style 2-column) ──────────────────────────────────────────────────────
  function renderSettings() {
    if (!status || !window.harkSettingsSections || !window.harkSettingsModel) return
    const model = window.harkSettingsModel(status)
    const schema = window.harkSettingsSections(status)
    el.settingsSubline.textContent = model.line || 'Fine-tune voice latency, capabilities, memory, and custom personas.'

    const tabs = schema.sections.map(sec => ({ id: sec.id, title: sec.title }))
    tabs.push({ id: 'personas', title: 'Personas' })
    if (!tabs.some(t => t.id === activeSettingsTab)) activeSettingsTab = tabs[0].id

    el.settingsNav.innerHTML = tabs.map(t =>
      `<button type="button" class="nav-item${t.id === activeSettingsTab ? ' nav-item--active' : ''}" data-stab="${esc(t.id)}"${t.id === activeSettingsTab ? ' aria-current="page"' : ''}>${esc(t.title)}</button>`
    ).join('')

    if (activeSettingsTab === 'personas') {
      renderPersonasSettings(model)
      return
    }

    const sec = schema.sections.find(s => s.id === activeSettingsTab) || schema.sections[0]
    if (!sec) return

    const rowsHtml = sec.fields.map(f => {
      const info =
        `<div class="setting-row__info">` +
        `  <span class="setting-row__label">${esc(f.label)}</span>` +
        (f.hint ? `  <span class="setting-row__hint">${esc(f.hint)}</span>` : '') +
        `</div>`

      if (f.kind === 'toggle') {
        return (
          `<label class="setting-row">` +
          info +
          `<input type="checkbox" class="switch" data-setting="${esc(f.key)}"${f.value ? ' checked' : ''} />` +
          `</label>`
        )
      }
      if (f.kind === 'select') {
        const opts = (f.choices || []).map(c =>
          `<option value="${esc(c.id)}"${c.id === f.value ? ' selected' : ''}>${esc(c.label)}</option>`
        ).join('')
        return (
          `<div class="setting-row">` +
          info +
          `<select class="field-select" data-setting="${esc(f.key)}">${opts}</select>` +
          `</div>`
        )
      }
      if (f.kind === 'number') {
        return (
          `<div class="setting-row">` +
          info +
          `<input type="number" class="field-input field-input--num mono" data-setting="${esc(f.key)}" min="${f.min || 1}" max="${f.max || 999}" value="${esc(f.value)}" />` +
          `</div>`
        )
      }
      return (
        `<div class="setting-row setting-row--stack">` +
        info +
        `<input type="text" class="field-input mono" data-setting="${esc(f.key)}" value="${esc(f.value || '')}" placeholder="Not set" />` +
        `</div>`
      )
    }).join('')

    el.settingsBody.innerHTML = `<div class="setting-card">${rowsHtml}</div>`
  }

  function renderPersonasSettings(model) {
    const custom = model.custom || {}
    const names = Object.keys(custom)
    const cur = editingPersona || { id: '', label: '', style: '' }

    const listRows = names.length
      ? names.map(id => {
          const item = custom[id] || {}
          return (
            `<div class="setting-row">` +
            `  <div class="setting-row__info">` +
            `    <span class="setting-row__label">${esc(item.label || id)} <span class="mono" style="color:var(--text-muted)">(${esc(id)})</span></span>` +
            `    <span class="setting-row__hint">${esc((item.style || '').slice(0, 110))}</span>` +
            `  </div>` +
            `  <div style="display:flex;gap:6px">` +
            `    <button type="button" class="btn btn--sm" data-persona-edit="${esc(id)}">Edit</button>` +
            `    <button type="button" class="btn btn--sm btn--ghost" data-persona-del="${esc(id)}">Delete</button>` +
            `  </div>` +
            `</div>`
          )
        }).join('')
      : `<div class="setting-row"><div class="setting-row__info"><span class="setting-row__hint">No custom personas yet. Create one below to customize voice style and tone.</span></div></div>`

    el.settingsBody.innerHTML =
      `<div class="setting-card">${listRows}</div>` +
      `<div class="setting-card">` +
      `  <div class="setting-row setting-row--stack">` +
      `    <div class="setting-row__info">` +
      `      <span class="setting-row__label">${cur.id ? 'Edit Persona' : 'New Custom Persona'}</span>` +
      `      <span class="setting-row__hint">Define a slug name, display label, and voice speaking style instructions.</span>` +
      `    </div>` +
      `    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">` +
      `      <input type="text" class="field-input mono" id="pId" placeholder="slug (e.g. aisha)" value="${esc(cur.id)}" />` +
      `      <input type="text" class="field-input" id="pLabel" placeholder="Display label (e.g. Aisha)" value="${esc(cur.label)}" />` +
      `    </div>` +
      `    <textarea class="field-input" id="pStyle" rows="4" placeholder="Speaking style & personality instructions…">${esc(cur.style)}</textarea>` +
      `    <div style="display:flex;justify-content:flex-end;gap:8px">` +
      (cur.id ? `<button type="button" class="btn btn--sm btn--ghost" id="pCancel">Cancel</button>` : '') +
      `      <button type="button" class="btn btn--primary btn--sm" id="pSave">Save persona</button>` +
      `    </div>` +
      `  </div>` +
      `</div>`
  }

  // ── Live Render (Studio + Activity + Topbar + Favicon) ─────────────────────────────────────────
  function renderApproval(approval) {
    const pairs = [
      { box: el.studioApproval, title: el.studioApprovalTitle, line: el.studioApprovalLine, diff: el.studioApprovalDiff },
      { box: el.activityApproval, title: el.activityApprovalTitle, line: el.activityApprovalLine, diff: el.activityApprovalDiff }
    ]
    for (const p of pairs) {
      if (!approval) {
        p.box.classList.add('hidden')
        continue
      }
      p.box.classList.remove('hidden')
      p.title.textContent = `${approval.op || 'Edit'} · ${approval.path || 'file'}`
      p.line.textContent = approval.line ? `line ${approval.line}` : 'diff'
      const before = approval.before != null ? `- ${approval.before}\n` : ''
      const after = approval.after != null ? `+ ${approval.after}` : ''
      p.diff.textContent = (before + after).trim() || '(proposed edit)'
    }
  }

  function renderTranscript(snap) {
    const items = snap.transcript || []
    el.transcriptCount.textContent = `${items.length} ${items.length === 1 ? 'turn' : 'turns'}`
    if (!items.length) {
      el.transcriptBody.innerHTML = '<div class="empty-state">Live transcript will appear here as you talk.</div>'
      return
    }
    const nearBottom = el.transcriptBody.scrollHeight - el.transcriptBody.scrollTop - el.transcriptBody.clientHeight < 64
    el.transcriptBody.innerHTML = items.map(row => {
      const role = row.role === 'user' ? 'user' : row.role === 'assistant' ? 'assistant' : 'system'
      const who = role === 'user' ? 'You' : role === 'assistant' ? (snap.agentName || 'hark') : 'System'
      const text = role === 'system' && window.harkNoticeShown ? window.harkNoticeShown(row.text) : row.text
      return (
        `<div class="msg msg--${role}">` +
        `  <span class="msg__who">${esc(who)}</span>` +
        `  <span>${esc(text)}</span>` +
        `</div>`
      )
    }).join('')
    if (nearBottom) el.transcriptBody.scrollTop = el.transcriptBody.scrollHeight
  }

  function renderActivity(snap) {
    const q = snap.toolQueue || { running: false, depth: 0, waiting: [] }
    const waitingCount = (q.waiting || []).length
    el.queueStatusBadge.textContent = q.running
      ? `Running${waitingCount ? ` · ${waitingCount} queued` : ''}`
      : 'Queue idle'
    el.queueStatusBadge.className = 'badge mono' + (q.running ? ' badge--working' : '')

    const rows = []
    for (const act of (snap.activity || []).slice().reverse()) {
      rows.push({
        title: act.label || act.name || 'Tool',
        detail: act.detail || act.name || '',
        status: act.status || 'done',
        time: formatTime(act.ts)
      })
    }
    for (const job of (snap.jobs || []).slice().reverse()) {
      rows.push({
        title: `Background · ${job.lastTool || 'task'}`,
        detail: job.request || job.partial || job.result || '',
        status: job.status === 'running' ? 'running' : job.status === 'error' ? 'error' : 'done',
        time: formatTime(job.finishedAt || job.startedAt)
      })
    }
    const journal = snap.journal || {}
    for (const item of (journal.finished || []).slice(0, 5)) {
      rows.push({
        title: item.title || item.kind || 'Previous call',
        detail: item.summary || item.detail || '',
        status: 'done',
        time: 'journal'
      })
    }

    const totalActive = (snap.activity || []).length + (snap.jobs || []).length
    el.activityBadge.textContent = String(totalActive)
    el.activityBadge.classList.toggle('hidden', totalActive === 0)

    if (!rows.length) {
      el.activityTimeline.innerHTML = '<div class="empty-state">No tool activity yet. Start a call to inspect live execution.</div>'
      return
    }
    el.activityTimeline.innerHTML = rows.map(r => {
      const badgeCls = r.status === 'running' ? 'badge--working' : r.status === 'error' ? 'badge--error' : 'badge--ok'
      return (
        `<div class="timeline-row">` +
        `  <span class="badge ${badgeCls}">${esc(r.status)}</span>` +
        `  <div class="timeline-row__body">` +
        `    <span class="timeline-row__title">${esc(r.title)}</span>` +
        `    <span class="timeline-row__detail">${esc(r.detail)}</span>` +
        `  </div>` +
        `  <span class="mono" style="font-size:11px;color:var(--text-muted)">${esc(r.time)}</span>` +
        `</div>`
      )
    }).join('')
  }

  function renderAll(snap) {
    const live = snap.phase === 'live'
    const active = snap.phase !== 'idle' && snap.phase !== 'error'
    const stateKey = snap.phase === 'error' ? 'error' : live && snap.muted ? 'muted' : active ? 'live' : 'idle'

    setFavicon(stateKey)
    el.railDot.className = 'status-dot' + (stateKey !== 'idle' ? ` status-dot--${stateKey}` : '')
    el.stageWrap.classList.toggle('stage-wrap--live', stateKey === 'live')
    el.stageWrap.classList.toggle('stage-wrap--muted', stateKey === 'muted')
    el.stageWrap.classList.toggle('stage-wrap--error', stateKey === 'error')

    const phaseText = window.harkPhaseLabel ? window.harkPhaseLabel(snap) : (snap.phase || 'Ready')
    el.stagePhase.textContent = phaseText

    // Live title
    document.title = live
      ? (snap.muted ? 'hark · Muted' : 'hark · Live')
      : active
        ? `hark · ${phaseText}`
        : 'hark · Voice Secretary'

    // Topbar meta
    const modelId = snap.model || (status && status.settings && status.settings.model) || 'gemini-4-live'
    const voiceId = snap.voice || (status && status.settings && status.settings.voice) || 'Aoede'
    const dur = live && snap.startedAt ? ` · ${formatDuration(snap.startedAt)}` : ''
    el.topbarMeta.textContent = `${modelId} · ${voiceId}${dur}`

    // Stage subtitle: latest non-system utterance
    const utterances = (snap.transcript || []).filter(r => r.role === 'user' || r.role === 'assistant')
    const latest = utterances[utterances.length - 1]
    if (latest && latest.text) {
      el.stageSubtitle.textContent = latest.text
    } else if (live) {
      el.stageSubtitle.textContent = snap.muted ? 'Microphone muted. Press Alt+Shift+M to resume.' : 'Listening… speak naturally or type below.'
    } else if (active) {
      el.stageSubtitle.textContent = 'Opening full-duplex Gemini Live audio session…'
    } else {
      el.stageSubtitle.textContent = 'Press Start call or Alt+Shift+H to speak hands-free.'
    }

    // Error banner
    if (snap.error) {
      el.stageError.textContent = snap.error
      el.stageError.classList.remove('hidden')
    } else {
      el.stageError.classList.add('hidden')
    }

    // Quick prompt chips (idle only)
    el.quickPrompts.classList.toggle('hidden', active)

    // Primary Call buttons
    el.callBtn.classList.toggle('btn--primary', !active)
    el.callBtn.classList.toggle('btn--live', active)
    el.callBtnText.textContent = active ? 'End call' : 'Start call'

    el.topbarCallBtn.classList.toggle('btn--primary', !active)
    el.topbarCallBtn.classList.toggle('btn--live', active)
    el.topbarCallBtn.textContent = active ? 'End call' : 'Start call'

    // Mute button
    el.muteBtn.disabled = !live
    el.muteBtn.classList.toggle('btn--muted', live && snap.muted)
    el.muteBtn.setAttribute('aria-pressed', String(Boolean(live && snap.muted)))

    // Model select disabled while live
    el.modelSelect.disabled = active

    renderApproval(snap.editApproval)
    renderTranscript(snap)
    renderActivity(snap)

    // Flush queued prompt once call goes live
    if (live && pendingPrompt) {
      const text = pendingPrompt
      pendingPrompt = ''
      setTimeout(() => engine.sendText(text), 250)
    }
  }

  // ── Call Controls ──────────────────────────────────────────────────────────────────────────────
  function startCall() {
    const s = (status && status.settings) || {}
    engine.start({
      model: el.modelSelect.value || s.model || 'gemini-4-live',
      voice: el.voiceSelect.value || s.voice || 'Aoede',
      persona: el.personaSelect.value || s.persona || 'hermes'
    })
  }

  function toggleCall() {
    const snap = engine.snapshot()
    if (snap.phase === 'idle' || snap.phase === 'error') startCall()
    else engine.stop()
  }

  function submitSay(customText) {
    const text = String(customText != null ? customText : el.sayInput.value).trim()
    if (!text) return
    if (customText == null) el.sayInput.value = ''
    const snap = engine.snapshot()
    if (snap.phase === 'live') {
      engine.sendText(text)
    } else {
      pendingPrompt = text
      if (snap.phase === 'idle' || snap.phase === 'error') startCall()
      toast('Starting call and sending prompt…')
    }
  }

  // ── Command Palette (Ctrl+K) ───────────────────────────────────────────────────────────────────
  function buildCommands() {
    const snap = engine.snapshot()
    const active = snap.phase !== 'idle' && snap.phase !== 'error'
    const s = (status && status.settings) || {}
    const cmds = [
      { label: active ? 'End voice call' : 'Start voice call', hint: 'Alt+Shift+H', run: toggleCall },
      { label: snap.muted ? 'Unmute microphone' : 'Mute microphone', hint: 'Alt+Shift+M', run: () => { if (snap.phase === 'live') engine.toggleMute() } },
      { label: 'Go to Studio', hint: 'View', run: () => switchView('studio') },
      { label: 'Go to Activity', hint: 'View', run: () => switchView('activity') },
      { label: 'Go to Tools & Key Pool', hint: 'View', run: () => switchView('tools') },
      { label: 'Go to Settings', hint: 'View', run: () => switchView('settings') },
      { label: focusMode ? 'Show Transcript drawer' : 'Enter Focus mode', hint: 'Studio', run: () => { switchView('studio'); applyFocusMode(!focusMode) } },
      { label: 'Toggle Light / Dark theme', hint: 'Appearance', run: toggleTheme },
      { label: `Vision: ${s.screen_look ? 'Turn OFF' : 'Turn ON'}`, hint: 'Capability', run: () => saveSettings({ screen_look: !s.screen_look }, `Vision ${!s.screen_look ? 'enabled' : 'disabled'}`) },
      { label: `Desktop & Media: ${s.desktop_tools !== false ? 'Turn OFF' : 'Turn ON'}`, hint: 'Capability', run: () => saveSettings({ desktop_tools: s.desktop_tools === false }, `Desktop tools ${s.desktop_tools === false ? 'enabled' : 'disabled'}`) },
      { label: `Voice Approval: ${s.voice_approval !== false ? 'Turn OFF' : 'Turn ON'}`, hint: 'Capability', run: () => saveSettings({ voice_approval: s.voice_approval === false }, `Voice approval ${s.voice_approval === false ? 'enabled' : 'disabled'}`) }
    ]
    for (const [id, preset] of Object.entries(PRESETS)) {
      cmds.push({
        label: `Apply Preset: ${preset.label}`,
        hint: 'Preset',
        run: () => saveSettings(preset.patch, `Applied ${preset.label}`)
      })
    }
    for (const p of (status && status.personas) || []) {
      cmds.push({
        label: `Switch Persona: ${p.label}`,
        hint: 'Persona',
        run: () => {
          el.personaSelect.value = p.id
          engine.switchPersona(p.id)
          saveSettings({ persona: p.id }, `Persona · ${p.label}`)
        }
      })
    }
    return cmds
  }

  function renderCmdk() {
    const q = el.cmdkInput.value.trim().toLowerCase()
    const all = buildCommands()
    cmdkItems = q ? all.filter(c => c.label.toLowerCase().includes(q) || c.hint.toLowerCase().includes(q)) : all
    if (cmdkIndex >= cmdkItems.length) cmdkIndex = 0
    if (!cmdkItems.length) {
      el.cmdkList.innerHTML = '<div style="padding:14px;text-align:center;color:var(--text-muted);font-size:12.5px">No matching commands</div>'
      return
    }
    el.cmdkList.innerHTML = cmdkItems.map((c, idx) =>
      `<button type="button" class="cmdk__item${idx === cmdkIndex ? ' cmdk__item--sel' : ''}" data-cmdk-idx="${idx}" role="option" aria-selected="${idx === cmdkIndex}">` +
      `  <span>${esc(c.label)}</span>` +
      `  <span class="cmdk__item-hint">${esc(c.hint)}</span>` +
      `</button>`
    ).join('')
  }

  function openCmdk() {
    cmdkOpen = true
    cmdkIndex = 0
    el.cmdkInput.value = ''
    el.cmdkBackdrop.classList.add('cmdk-backdrop--open')
    renderCmdk()
    el.cmdkInput.focus()
  }

  function closeCmdk() {
    cmdkOpen = false
    el.cmdkBackdrop.classList.remove('cmdk-backdrop--open')
  }

  function runCmdk(idx) {
    const item = cmdkItems[idx]
    closeCmdk()
    if (item && item.run) item.run()
  }

  // ── Animation Loop (Orb + 16-Bar Live Audio Meter + Timer) ─────────────────────────────────────
  const orbCtx = el.orbCanvas.getContext('2d')
  const reducedMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches
  let lastTick = 0

  function orbColors(snap) {
    const cs = getComputedStyle(document.documentElement)
    const get = name => cs.getPropertyValue(name).trim()
    const danger = get('--brand-rose') || '#f16a6a'
    if (snap.phase === 'error') return { color: danger, danger }
    if (snap.phase === 'live' && snap.muted) return { color: get('--brand-amber') || '#f0b44c', danger }
    if (snap.phase === 'live' || snap.phase === 'connecting' || snap.phase === 'reconnecting') {
      return { color: get('--brand-emerald') || '#3dd68c', danger }
    }
    return { color: get('--text-primary') || '#f2f4f8', danger }
  }

  function frame(now) {
    const snap = engine.snapshot()
    const lv = engine.levels()
    const vis = engine.visual()
    if (orbCtx) {
      const pal = orbColors(snap)
      orb.draw(orbCtx, el.orbCanvas.width, Object.assign({}, snap, lv, vis, pal, { reduced: reducedMotion }))
    }

    const energy = Math.min(1, Math.max(lv.input || 0, lv.output || 0) * 2.4)
    const live = snap.phase === 'live' && !snap.muted
    for (let i = 0; i < METER_BARS; i++) {
      const centerDist = Math.abs(i - (METER_BARS - 1) / 2) / ((METER_BARS - 1) / 2)
      const wave = 0.55 + 0.45 * Math.sin(now * 0.011 + i * 0.65)
      const h = live ? Math.max(4, Math.round(4 + energy * 16 * (1 - centerDist * 0.45) * wave)) : 4
      meterBars[i].style.height = `${h}px`
    }

    if (snap.phase === 'live' && snap.startedAt && now - lastTick > 950) {
      lastTick = now
      const modelId = snap.model || (status && status.settings && status.settings.model) || 'gemini-4-live'
      const voiceId = snap.voice || (status && status.settings && status.settings.voice) || 'Aoede'
      el.topbarMeta.textContent = `${modelId} · ${voiceId} · ${formatDuration(snap.startedAt)}`
    }

    window.requestAnimationFrame(frame)
  }

  // ── Event Listeners ────────────────────────────────────────────────────────────────────────────
  document.querySelectorAll('.nav-item[data-view]').forEach(btn => {
    btn.addEventListener('click', () => switchView(btn.dataset.view))
  })

  el.poolPill.addEventListener('click', () => switchView('tools'))
  el.themeBtn.addEventListener('click', toggleTheme)
  if (el.mobileThemeBtn) el.mobileThemeBtn.addEventListener('click', toggleTheme)
  if (el.mobileCmdkBtn) el.mobileCmdkBtn.addEventListener('click', openCmdk)
  el.focusBtn.addEventListener('click', () => applyFocusMode(!focusMode))
  el.callBtn.addEventListener('click', toggleCall)
  el.topbarCallBtn.addEventListener('click', toggleCall)
  el.muteBtn.addEventListener('click', () => engine.toggleMute())
  el.orbCanvas.addEventListener('click', () => {
    const snap = engine.snapshot()
    if (snap.phase === 'live') engine.toggleMute()
    else toggleCall()
  })

  el.sendBtn.addEventListener('click', () => submitSay())
  el.sayInput.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      submitSay()
    }
  })

  el.quickPrompts.addEventListener('click', e => {
    const chip = e.target.closest('.prompt-chip')
    if (chip && chip.dataset.prompt) submitSay(chip.dataset.prompt)
  })

  el.modelSelect.addEventListener('change', () => {
    saveSettings({ model: el.modelSelect.value }, `Model · ${el.modelSelect.value}`)
  })
  el.voiceSelect.addEventListener('change', () => {
    const v = el.voiceSelect.value
    engine.switchVoice(v)
    saveSettings({ voice: v }, `Voice · ${v}`)
  })
  el.personaSelect.addEventListener('change', () => {
    const p = el.personaSelect.value
    engine.switchPersona(p)
    saveSettings({ persona: p }, `Persona · ${p}`)
  })

  el.capPills.addEventListener('click', e => {
    const btn = e.target.closest('.cap-pill')
    if (!btn || !status) return
    const key = btn.dataset.cap
    const s = status.settings || {}
    const cur = key === 'screen_look' ? s[key] === true : s[key] !== false
    saveSettings({ [key]: !cur }, `${btn.textContent.trim()} ${!cur ? 'ON' : 'OFF'}`)
  })

  el.toolsGrid.addEventListener('change', e => {
    const sw = e.target.closest('input[data-tool-key]')
    if (!sw) return
    const key = sw.dataset.toolKey
    saveSettings({ [key]: sw.checked }, `${key} ${sw.checked ? 'enabled' : 'disabled'}`)
  })

  el.refreshToolsBtn.addEventListener('click', () => {
    loadStatus().then(() => toast('Status refreshed'))
  })

  // Approval buttons
  const approve = () => engine.answerEdit(true)
  const deny = () => engine.answerEdit(false)
  el.studioApproveBtn.addEventListener('click', approve)
  el.studioDenyBtn.addEventListener('click', deny)
  el.activityApproveBtn.addEventListener('click', approve)
  el.activityDenyBtn.addEventListener('click', deny)

  // Presets
  document.querySelectorAll('.preset-card[data-preset]').forEach(btn => {
    btn.addEventListener('click', () => {
      const p = PRESETS[btn.dataset.preset]
      if (p) saveSettings(p.patch, `Applied ${p.label}`)
    })
  })

  // Settings category nav & fields
  el.settingsNav.addEventListener('click', e => {
    const btn = e.target.closest('button[data-stab]')
    if (!btn) return
    activeSettingsTab = btn.dataset.stab
    editingPersona = null
    renderSettings()
  })

  el.settingsBody.addEventListener('change', e => {
    const input = e.target.closest('[data-setting]')
    if (!input) return
    const key = input.dataset.setting
    let val
    if (input.type === 'checkbox') val = input.checked
    else if (input.type === 'number') val = Number(input.value)
    else val = input.value.trim()
    saveSettings({ [key]: val }, 'Saved')
  })

  el.settingsBody.addEventListener('click', async e => {
    const editBtn = e.target.closest('[data-persona-edit]')
    if (editBtn && status) {
      const id = editBtn.dataset.personaEdit
      const item = ((status.settings && status.settings.custom_personas) || {})[id] || {}
      editingPersona = { id, label: item.label || id, style: item.style || '' }
      renderSettings()
      return
    }
    const delBtn = e.target.closest('[data-persona-del]')
    if (delBtn) {
      const id = delBtn.dataset.personaDel
      try {
        await rest('/persona/' + encodeURIComponent(id), { method: 'DELETE' })
        editingPersona = null
        await loadStatus()
        toast(`Deleted persona ${id}`)
      } catch (err) {
        toast(err.message || 'Delete failed')
      }
      return
    }
    if (e.target.id === 'pCancel') {
      editingPersona = null
      renderSettings()
      return
    }
    if (e.target.id === 'pSave') {
      const name = ($('pId').value || '').trim().toLowerCase()
      const label = ($('pLabel').value || '').trim() || name
      const style = ($('pStyle').value || '').trim()
      if (!name || !style) {
        toast('Persona slug and style are required')
        return
      }
      try {
        await rest('/persona', { method: 'POST', body: { name, label, style } })
        editingPersona = null
        await loadStatus()
        toast(`Saved persona ${label}`)
      } catch (err) {
        toast(err.message || 'Save persona failed')
      }
    }
  })

  // Command palette events
  el.cmdkTrigger.addEventListener('click', openCmdk)
  el.cmdkBackdrop.addEventListener('click', e => {
    if (e.target === el.cmdkBackdrop) closeCmdk()
  })
  el.cmdkInput.addEventListener('input', () => {
    cmdkIndex = 0
    renderCmdk()
  })
  el.cmdkList.addEventListener('click', e => {
    const item = e.target.closest('.cmdk__item')
    if (item) runCmdk(Number(item.dataset.cmdkIdx))
  })

  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault()
      if (cmdkOpen) closeCmdk()
      else openCmdk()
      return
    }
    if (!cmdkOpen) return
    if (e.key === 'Escape') {
      e.preventDefault()
      closeCmdk()
    } else if (e.key === 'ArrowDown') {
      e.preventDefault()
      cmdkIndex = (cmdkIndex + 1) % Math.max(1, cmdkItems.length)
      renderCmdk()
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      cmdkIndex = (cmdkIndex - 1 + Math.max(1, cmdkItems.length)) % Math.max(1, cmdkItems.length)
      renderCmdk()
    } else if (e.key === 'Enter') {
      e.preventDefault()
      runCmdk(cmdkIndex)
    }
  })

  // Global Hotkey CommandBus Polling
  function handleRemoteCommand(action) {
    const snap = engine.snapshot()
    if (action === 'toggle_call') toggleCall()
    else if (action === 'start_call' && (snap.phase === 'idle' || snap.phase === 'error')) startCall()
    else if (action === 'stop_call' && snap.phase !== 'idle') engine.stop()
    else if (action === 'toggle_mute' && snap.phase === 'live') engine.toggleMute()
  }

  async function pollCommands() {
    try {
      const res = await rest('/commands?since=' + cmdSeq)
      if (res && typeof res.seq === 'number') cmdSeq = res.seq
      for (const item of (res && res.commands) || []) handleRemoteCommand(item.action)
    } catch {}
  }

  // ── Bootstrap ──────────────────────────────────────────────────────────────────────────────────
  try {
    applyTheme(localStorage.getItem(THEME_KEY) || 'dark')
    applyFocusMode(localStorage.getItem(FOCUS_KEY) === '1')
  } catch {
    applyTheme('dark')
  }

  engine.subscribe(renderAll)
  renderAll(engine.snapshot())
  loadStatus()
  rest('/commands?since=0').then(r => { if (r && typeof r.seq === 'number') cmdSeq = r.seq }).catch(() => {})
  window.setInterval(pollCommands, 350)
  window.requestAnimationFrame(frame)
})()
