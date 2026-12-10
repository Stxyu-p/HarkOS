/* hark v3 — Main App Orchestrator (SSE, Engine, Living Orb, Tier 4 Lock Banner, Routing) */

import { api, createEventStream, rest } from './api.js'
import { createApprovalPill } from './approval_pill.js'
import { createFaviconUpdater, createOrbLoop } from './chrome.js'
import { createCmdk } from './cmdk.js'
import { applyI18n, getLang, setLang, t } from './i18n.js'
import { createWidgetCard } from './widget_card.js'
import {
  FOCUS_KEY, MIKA_PRESET, SKIN_KEY, THEME_KEY, VIEW_ALIASES, VIEW_TITLES,
  formatDuration, hasTier4Pending, normalizeApprovals, state, toast
} from './state.js'
import { createActivityView } from './views/activity.js'
import { createDictateView } from './views/dictate.js'
import { createPluginsView } from './views/plugins.js'
import { createSettingsView } from './views/settings.js'
import { createSetupWizard } from './setup.js'
import { createStudioView } from './views/studio.js'

export function bootApp(deps = {}) {
  const createEngine = deps.createGeminiLiveEngine || window.createGeminiLiveEngine
  const createOrb = deps.harkCreateOrb || window.harkCreateOrb
  const $ = id => document.getElementById(id)

  const el = {
    appShell: $('appShell'), modeSwitch: $('modeSwitch'),
    favicon: $('favicon'), brandCore: $('brandCore'),
    railSub: $('railSub'), railDot: $('railDot'), railMode: $('railMode'), railPool: $('railPool'),
    poolPill: $('poolPill'), themeBtn: $('themeBtn'), themeLabel: $('themeLabel'),
    mobileThemeBtn: $('mobileThemeBtn'), activityBadge: $('activityBadge'),
    topbarHeading: $('topbarHeading'), topbarMeta: $('topbarMeta'),
    focusBtn: $('focusBtn'), focusLabel: $('focusLabel'), topbarCallBtn: $('topbarCallBtn'),
    langToggleBtn: $('langToggleBtn'),
  }

  const engine = createEngine({ rest: (path, init) => rest(path, init), log: () => {} })
  const orb = createOrb()
  const setFavicon = createFaviconUpdater(el.favicon, el.brandCore)

  function applyTheme(theme, showToast = false) {
    const next = theme === 'light' ? 'light' : 'dark'
    state.theme = next
    document.documentElement.setAttribute('data-theme', next)
    el.themeLabel.textContent = next === 'dark' ? t('theme_light') : t('theme_dark')
    try { localStorage.setItem(THEME_KEY, next) } catch {}
    if (showToast) toast(next === 'dark' ? 'Dark theme' : 'Light theme')
  }

  function applyLang(lang, persist = false) {
    const next = setLang(lang)
    if (el.langToggleBtn) el.langToggleBtn.textContent = next.toUpperCase()
    applyI18n(document)
    if (el.themeLabel) el.themeLabel.textContent = state.theme === 'dark' ? t('theme_light') : t('theme_dark')
    if (el.focusLabel) el.focusLabel.textContent = state.focusMode ? t('btn_transcript') : t('btn_hide_transcript')
    if (el.topbarHeading && VIEW_TITLES[state.activeView]) el.topbarHeading.textContent = t(`nav_${state.activeView === 'tools' ? 'plugins' : state.activeView}`)
    if (typeof studio !== 'undefined' && studio) studio.render(engine.snapshot())
    if (typeof settings !== 'undefined' && settings && state.activeView === 'settings') settings.render()
    if (typeof approvalPill !== 'undefined' && approvalPill) approvalPill.render(engine.snapshot())
    if (persist) api.saveSettings({ ui_language: next }).catch(() => {})
  }

  const toggleTheme = () => applyTheme(state.theme === 'dark' ? 'light' : 'dark', true)

  function applyFocusMode(enabled, persist = true) {
    state.focusMode = Boolean(enabled)
    const layout = $('studioLayout')
    if (layout) layout.classList.toggle('studio--focus', state.focusMode)
    el.focusLabel.textContent = state.focusMode ? t('btn_transcript') : t('btn_hide_transcript')
    el.focusBtn.setAttribute('aria-expanded', String(!state.focusMode))
    if (persist && window.innerWidth > 1120) {
      try { localStorage.setItem(FOCUS_KEY, state.focusMode ? '1' : '0') } catch {}
    }
  }

  function pulseGesture(kind, ms = 900) {
    state.orbGesture = kind
    state.orbGestureUntil = performance.now() + ms
  }

  async function toggleFloatingOrb(explicitEnabled) {
    try {
      const res = await api.orbOverlayToggle(explicitEnabled)
      state.orbOverlayRunning = Boolean(res && res.running)
      toast(state.orbOverlayRunning ? 'Floating Desktop Orb ON' : 'Floating Desktop Orb OFF')
      if (state.activeView === 'settings') settings.render()
      return res
    } catch (err) {
      toast(err.message || 'Floating Orb toggle failed')
      return null
    }
  }

  async function runPointAsk() {
    state.latestProgress = { kind: 'point_ask', step: 'Point & Ask · Cursor Crop…', detail: 'Capturing region around cursor', pct: 35, status: 'working' }
    studio.renderProgressPill()
    try {
      const res = await api.orbPointAsk()
      if (!res || res.ok === false) {
        throw new Error((res && res.error) || 'Point & Ask failed')
      }
      const win = (res && res.window) || 'cursor region'
      const detail = `Captured ${win}${res && res.bytes ? ` (${Math.round(res.bytes / 1024)} KB)` : ''}`
      state.latestProgress = { kind: 'point_ask', step: 'Point & Ask captured', detail, pct: 100, status: 'done', ts: Date.now() }
      state.progressLog.push(state.latestProgress)
      pulseGesture('pass', 1000)
      studio.renderProgressPill()
      if (res.image && engine.snapshot().phase === 'live' && typeof engine.sendImage === 'function') {
        engine.sendImage(res.image, res.mime || 'image/jpeg')
        if (typeof engine.injectNotice === 'function') {
          engine.injectNotice(`[System] Point & Ask cursor screenshot attached (${win}). Answer what the user points at.`)
        }
      }
      state.localNotes.push({ role: 'system', text: `Point & Ask: ${detail}` })
      if (state.localNotes.length > 20) state.localNotes.shift()
      studio.render(engine.snapshot())
      toast(`Point & Ask · ${win}`)
    } catch (err) {
      pulseGesture('fail', 650)
      state.latestProgress = { kind: 'point_ask', step: 'Point & Ask failed', detail: err.message || '', pct: 100, status: 'error', ts: Date.now() }
      studio.renderProgressPill()
      toast(err.message || 'Point & Ask failed')
    }
  }

  function openObsOverlay() {
    window.open('/overlay', '_blank', 'noopener')
  }

  async function activateMika() {
    engine.switchPersona('mika', 'Callirrhoe')
    await saveSettings(MIKA_PRESET, 'Loaded Mika (มิกะ) · Callirrhoe')
  }

  async function setOrbSkin(skinId) {
    state.orbSkin = skinId || 'obsidian-mist'
    try { localStorage.setItem(SKIN_KEY, state.orbSkin) } catch {}
    studio.renderPickers()
    if (state.activeView === 'settings') settings.render()
    await saveSettings({ orb_skin: state.orbSkin }, `Orb skin · ${state.orbSkin}`)
  }

  function switchView(rawView) {
    const view = VIEW_ALIASES[rawView] || rawView
    if (!VIEW_TITLES[view]) return
    state.activeView = view
    document.querySelectorAll('.nav-item[data-view]').forEach(btn => {
      const on = btn.dataset.view === view
      btn.classList.toggle('nav-item--active', on)
      if (on) btn.setAttribute('aria-current', 'page')
      else btn.removeAttribute('aria-current')
    })
    document.querySelectorAll('.view').forEach(p => p.classList.toggle('view--active', p.id === `view-${view}`))
    el.topbarHeading.textContent = t(`nav_${view === 'tools' ? 'plugins' : view}`) || VIEW_TITLES[view]
    el.focusBtn.classList.toggle('hidden', view !== 'studio')
    el.topbarCallBtn.classList.toggle('hidden', view === 'studio')
    if (view === 'dictate') dictate.refresh()
    if (view === 'activity') activity.refresh()
    if (view === 'tools') plugins.refresh()
    if (view === 'settings') {
      settings.render()
      if (settings.refreshHotkeys) settings.refreshHotkeys()
    }
  }

  function ensureLiveMicMutedForDictate() {
    const snap = engine.snapshot()
    if (snap.phase === 'live' && !snap.muted) {
      state.liveAutoDuckedByDictate = true
      engine.toggleMute()
      toast('Live mic ducked for Dictate')
    }
  }

  function restoreLiveMicAfterDictate() {
    state.dictate.rms = 0
    if (!state.liveAutoDuckedByDictate) return
    state.liveAutoDuckedByDictate = false
    const snap = engine.snapshot()
    if (snap.phase === 'live' && snap.muted) {
      engine.toggleMute()
      toast('Live mic resumed')
    }
  }

  function setAppMode(rawMode, { persist = true, silent = false } = {}) {
    const mode = rawMode === 'dictate' ? 'dictate' : 'assistant'
    state.appMode = mode
    if (el.appShell) el.appShell.classList.toggle('app--dictate-mode', mode === 'dictate')
    if (el.modeSwitch) {
      el.modeSwitch.querySelectorAll('[data-app-mode]').forEach(btn => {
        const on = btn.dataset.appMode === mode
        btn.classList.toggle('mode-switch__btn--active', on)
        btn.setAttribute('aria-pressed', String(on))
      })
    }
    if (mode === 'dictate') {
      ensureLiveMicMutedForDictate()
      switchView('dictate')
      if (!silent) toast('Dictate Mode (STT-only)')
    } else {
      if (state.dictate.recording) {
        dictate.toggleRecord(state.dictate.mode).catch(() => {})
      }
      if (state.activeView === 'dictate') switchView('studio')
      if (!silent) toast('Assistant Mode (Live + Tools)')
    }
    if (persist) {
      api.saveSettings({ app_mode: mode }).catch(() => {})
    }
  }

  function startCall() {
    if (state.appMode === 'dictate') setAppMode('assistant', { persist: true, silent: true })
    if (state.dictate.recording) {
      dictate.toggleRecord(state.dictate.mode).catch(() => {})
    }
    const s = (state.status && state.status.settings) || {}
    const pick = studio.selected || {}
    const effectiveModel = s.deep_think_voice === true
      ? 'gemini-3.8-live-extended-thinking'
      : (pick.model || s.model || 'gemini-4-live')
    engine.start({
      model: effectiveModel,
      voice: pick.voice || s.voice || 'Callirrhoe',
      persona: pick.persona || s.persona || 'mika'
    })
  }

  function toggleCall() {
    const snap = engine.snapshot()
    if (snap.phase === 'idle' || snap.phase === 'error') startCall()
    else engine.stop()
  }

  function submitSay(rawText, clearFn) {
    const text = String(rawText || '').trim()
    if (!text) return
    if (clearFn) clearFn()
    const snap = engine.snapshot()
    if (snap.phase === 'live') engine.sendText(text)
    else {
      state.pendingPrompt = text
      if (snap.phase === 'idle' || snap.phase === 'error') startCall()
      toast('Starting call and sending prompt…')
    }
  }

  async function answerQueueApproval(id, approve, { scopeGrant = false } = {}) {
    try {
      const answered = await api.answerApproval(id, approve, { scopeGrant, source: 'ui_click' })
      toast(approve ? (scopeGrant ? 'Approved for this call' : 'Approved (UI click verified)') : 'Denied')
      const res = await api.approvals().catch(() => null)
      if (res) state.approvals = normalizeApprovals(res)
      renderGlobalChrome()
      studio.render(engine.snapshot())
      if (state.activeView === 'activity') activity.refresh()
      // Fallback voice sync if SSE is disconnected so the voice model still learns immediately.
      if (!state.sseConnected && answered && engine.injectNotice) {
        const appr = answered.approval || {}
        const label = appr.action || 'action'
        engine.injectNotice(
          `[System update] The user ${approve ? 'approved' : 'denied'} ${label}. Acknowledge briefly.`
        )
      }
    } catch (err) { toast(err.message || 'Approval failed') }
  }

  async function loadStatus() {
    try {
      state.status = await api.status()
    } catch (err) {
      el.topbarMeta.textContent = 'Offline'
      studio.el.error.textContent = err.message || 'Could not reach HarkOS server'
      studio.el.error.classList.remove('hidden')
      return
    }
    const st = state.status
    setup.refresh(st)
    if (st.orb_skin) state.orbSkin = st.orb_skin
    else if (st.settings && st.settings.orb_skin) state.orbSkin = st.settings.orb_skin
    if (Array.isArray(st.approvals_pending)) state.approvals = normalizeApprovals(st.approvals_pending)
    if (Array.isArray(st.active_missions)) state.missions = st.active_missions
    if (st.trinity) state.trinity = st.trinity.plugins || st.trinity
    if (st.dictate && typeof st.dictate.recording === 'boolean') state.dictate.recording = st.dictate.recording
    if (st.dictate && st.dictate.mode) state.dictate.mode = st.dictate.mode
    if (!urlMode && st.settings && st.settings.app_mode && st.settings.app_mode !== state.appMode) {
      setAppMode(st.settings.app_mode, { persist: false, silent: true })
    }
    if (st.settings && (st.settings.ui_language === 'th' || st.settings.ui_language === 'en')) {
      applyLang(st.settings.ui_language, false)
    }

    el.railSub.textContent = st.version ? `Voice Secretary · v${st.version}` : 'Voice Secretary'
    el.railMode.textContent = st.host_mode === 'standalone' ? 'Standalone' : String(st.host_mode || 'Standalone')
    const pool = st.pool || {}
    const total = Number(pool.keys || 0)
    const avail = Number(pool.available != null ? pool.available : total)
    el.railPool.textContent = total > 0 ? `${avail}/${total} keys` : (st.configured ? '1 key' : 'No key')

    studio.renderPickers()
    studio.renderCapPills()
    plugins.render()
    if (state.activeView === 'settings') settings.render()
    renderAll(engine.snapshot())

    api.models().then(r => {
      if (r && Array.isArray(r.models) && r.models.length) {
        state.models = r.models
        studio.renderPickers()
      }
    }).catch(() => {})
  }

  async function saveSettings(patch, msg) {
    try {
      await api.saveSettings(patch)
      await loadStatus()
      if (msg) toast(msg)
    } catch (err) {
      toast(window.harkWriteError ? window.harkWriteError(err) : (err.message || 'Save failed'))
    }
  }

  function renderGlobalChrome() {
    const snap = state.snap || { phase: 'idle' }
    const live = snap.phase === 'live'
    const active = snap.phase !== 'idle' && snap.phase !== 'error'
    const t4 = hasTier4Pending()
    const stateKey = snap.phase === 'error' ? 'error' : t4 ? 'tier4' : state.dictate.recording ? 'dictate' : live && snap.muted ? 'muted' : active ? 'live' : 'idle'

    setFavicon(stateKey)
    el.railDot.className = 'status-dot' + (stateKey !== 'idle' ? ` status-dot--${stateKey === 'dictate' ? 'live' : stateKey === 'tier4' ? 'muted' : stateKey}` : '')
    const phaseText = window.harkPhaseLabel ? window.harkPhaseLabel(snap) : (snap.phase || 'Ready')
    document.title = t4 ? 'HarkOS · Tier 4 Approval' : live ? (snap.muted ? 'HarkOS · Muted' : 'HarkOS · Live') : active ? `HarkOS · ${phaseText}` : 'HarkOS · Voice Secretary'

    const modelId = snap.model || (state.status && state.status.settings && state.status.settings.model) || 'gemini-4-live'
    const voiceId = snap.voice || (state.status && state.status.settings && state.status.settings.voice) || 'Aoede'
    const dur = live && snap.startedAt ? ` · ${formatDuration(snap.startedAt)}` : ''
    el.topbarMeta.textContent = `${modelId} · ${voiceId}${dur}`

    el.topbarCallBtn.classList.toggle('btn--primary', !active)
    el.topbarCallBtn.classList.toggle('btn--live', active)
    el.topbarCallBtn.textContent = active ? t('btn_end_call') : t('btn_start_call')

    const badgeCount = (state.approvals || []).length + (state.missions || []).filter(m => !['done', 'failed', 'cancelled'].includes(m.state)).length
    el.activityBadge.textContent = String(badgeCount)
    el.activityBadge.classList.toggle('hidden', badgeCount === 0)
    if (approvalPill) approvalPill.render(snap)
  }

  let lastVoiceApprovalIdx = -1
  let voiceApprovalTimer = 0
  const VOICE_APPROVE_RE = /^\s*(yes|yep|yeah|approve|approved|confirm|confirmed|ok|okay|sure|go ahead|do it|ยืนยัน|อนุมัติ|ตกลง|ได้เลย|โอเค|เอาเลย)[.!?]*\s*$/i
  const VOICE_DENY_RE = /^\s*(no|nope|deny|denied|cancel|reject|stop|don't|ไม่|ยกเลิก|ปฏิเสธ|หยุด|ไม่ต้อง)[.!?]*\s*$/i

  function checkVoiceQueueApproval(snap) {
    const settingsObj = (state.status && state.status.settings) || {}
    if (!settingsObj.voice_approval || !snap || snap.phase !== 'live' || snap.modelSpeaking) return
    const pending = (state.approvals || []).filter(a => a && a.id && Number(a.tier || 2) < 4 && !a.click_only)
    if (!pending.length) return
    const rows = snap.transcript || []
    const idx = rows.length - 1
    if (idx < 0 || idx <= lastVoiceApprovalIdx) return
    const last = rows[idx]
    if (!last || last.role !== 'user' || !last.text) return
    const txt = String(last.text).trim()
    const isApprove = VOICE_APPROVE_RE.test(txt)
    const isDeny = !isApprove && VOICE_DENY_RE.test(txt)
    if (!isApprove && !isDeny) return
    lastVoiceApprovalIdx = idx
    const item = pending[0]
    if (voiceApprovalTimer) window.clearTimeout(voiceApprovalTimer)
    voiceApprovalTimer = window.setTimeout(async () => {
      voiceApprovalTimer = 0
      const stillPending = (state.approvals || []).find(a => a.id === item.id && Number(a.tier || 2) < 4 && !a.click_only)
      if (!stillPending) return
      try {
        await api.answerApproval(item.id, isApprove, { scopeGrant: false, source: 'voice' })
        const res = await api.approvals().catch(() => null)
        if (res) state.approvals = normalizeApprovals(res)
        renderGlobalChrome()
        studio.render(engine.snapshot())
      } catch (err) { toast(err.message || 'Voice approval failed') }
    }, 550)
  }

  function renderAll(snap) {
    state.snap = snap
    checkVoiceQueueApproval(snap)
    renderGlobalChrome()
    studio.render(snap)
    if (state.activeView === 'activity') activity.render()
    if (snap.phase === 'live' && state.pendingPrompt) {
      const txt = state.pendingPrompt
      state.pendingPrompt = ''
      window.setTimeout(() => engine.sendText(txt), 250)
    }
  }

  const ctx = {
    engine, switchView, toggleCall, submitSay, saveSettings, loadStatus,
    applyTheme, toggleTheme, applyFocusMode, setOrbSkin, answerQueueApproval,
    pulseGesture, toggleFloatingOrb, runPointAsk, openObsOverlay, activateMika,
    restoreLiveMicAfterDictate,
    refreshAmbient: () => stream.refreshNow(),
    refreshMissions: () => activity.refresh(),
    toggleDictate: mode => {
      ensureLiveMicMutedForDictate()
      return dictate.toggleRecord(mode)
    },
    setAppMode
  }

  const studio = createStudioView(ctx)
  const dictate = createDictateView(ctx)
  const activity = createActivityView(ctx)
  const plugins = createPluginsView(ctx)
  const settings = createSettingsView(ctx)
  const setup = createSetupWizard({ onConfigured: loadStatus })
  const approvalPill = createApprovalPill(ctx)
  const widgetCard = createWidgetCard()
  createCmdk(ctx)

  const stream = createEventStream({
    onState: ok => { state.sseConnected = ok },
    onProgress: ev => {
      state.latestProgress = ev
      state.progressLog.push(ev)
      if (state.progressLog.length > 60) state.progressLog.shift()
      if (ev && (ev.kind === 'dictate' || ev.scope === 'dictate')) {
        if (ev.step === 'level') {
          state.dictate.rms = Math.max(0, Math.min(1, Number((ev.meta && ev.meta.rms) || 0)))
          return
        }
        if (ev.step === 'recording') {
          ensureLiveMicMutedForDictate()
          state.dictate.recording = true
          state.dictate.phase = 'recording'
          state.dictate.liveText = ''
          dictate.refresh()
        } else if (ev.step === 'partial') {
          state.dictate.recording = true
          state.dictate.phase = 'recording'
          state.dictate.liveText = String(ev.detail || '')
          dictate.render()
        } else if (ev.step === 'transcribing') {
          state.dictate.recording = false
          state.dictate.rms = 0
          state.dictate.phase = 'transcribing'
          dictate.render()
        } else if (ev.step === 'done' || ev.step === 'error') {
          state.dictate.recording = false
          state.dictate.phase = ev.step
          state.dictate.liveText = ''
          restoreLiveMicAfterDictate()
          dictate.refresh()
        }
        renderGlobalChrome()
      }
      if (ev && (ev.status === 'done' || ev.status === 'ok')) pulseGesture('pass', 950)
      else if (ev && (ev.status === 'error' || ev.status === 'failed')) pulseGesture('fail', 600)
      // Unified SSE -> Voice Notice bridge (silent on intermediate progress ticks; calm notice on silence for high-signal events)
      if (ev && typeof engine.injectNotice === 'function') {
        const meta = ev.meta || {}
        if (ev.kind === 'approval' && (ev.step === 'resolved' || ev.step === 'answered')) {
          const verb = meta.approved === false || meta.status === 'rejected' ? 'denied' : 'approved'
          const preview = meta.result_preview || ev.detail || verb
          engine.injectNotice(
            `[System update] Approval ${verb} for ${meta.tool || meta.action || 'action'}: ${preview}. Acknowledge briefly in one sentence.`
          )
        } else if (ev.kind === 'mission' && (ev.step === 'done' || ev.step === 'failed')) {
          engine.injectNotice(
            `[System update] Background mission ${ev.step}: ${ev.detail || ''}. Tell the user in one concise sentence.`
          )
        } else if (ev.kind === 'timer' && ev.step === 'fired') {
          engine.injectNotice(`[System update] Timer finished: ${ev.detail || 'reminder'}. Tell the user now.`)
        } else if (ev.kind === 'orb' && (ev.step === 'done' || ev.step === 'pass') && ev.detail) {
          engine.injectNotice(`[System update] Dropped file ready: ${ev.detail}.`)
        } else if (ev.kind === 'forge' && ev.step === 'rollback') {
          toast(ev.detail || 'Forge item auto-rolled back')
          engine.injectNotice(`[System update] ${ev.detail || 'Forge item rolled back to previous version'}. Mention briefly.`)
        }
      }
      if (ev && ev.kind === 'forge' && ev.step === 'widget' && ev.meta && ev.meta.html) {
        widgetCard.show(ev.meta)
      }
      studio.renderProgressPill()
      if (state.activeView === 'activity') activity.render()
    },
    onApproval: payload => {
      const isProgressEvent = Boolean(
        payload && !Array.isArray(payload) && payload.kind === 'approval' && payload.step
        && !Array.isArray(payload.pending) && !Array.isArray(payload.approvals)
      )
      if (isProgressEvent) {
        if (typeof engine.injectNotice === 'function' && (payload.step === 'resolved' || payload.step === 'answered')) {
          const meta = payload.meta || {}
          const verb = meta.approved === false || meta.status === 'rejected' ? 'denied' : 'approved'
          const preview = meta.result_preview || payload.detail || verb
          engine.injectNotice(
            `[System update] Approval ${verb} for ${meta.tool || meta.action || 'action'}: ${preview}. Acknowledge briefly in one sentence.`
          )
        }
        api.approvals().then(res => {
          if (res) {
            state.approvals = normalizeApprovals(res)
            renderGlobalChrome()
            studio.render(engine.snapshot())
            if (state.activeView === 'activity') activity.render()
          }
        }).catch(() => {})
        return
      }
      state.approvals = normalizeApprovals(payload)
      renderGlobalChrome()
      studio.render(engine.snapshot())
      if (state.activeView === 'activity') activity.render()
    },
    onAmbient: amb => {
      state.ambient = Object.assign({}, state.ambient, amb)
      studio.renderAmbient()
      if (state.activeView === 'dictate') dictate.render()
    },
    onCommand: cmd => {
      const action = typeof cmd === 'string' ? cmd : (cmd && cmd.action)
      const snap = engine.snapshot()
      if (action === 'toggle_call') toggleCall()
      else if (action === 'start_call' && (snap.phase === 'idle' || snap.phase === 'error')) startCall()
      else if (action === 'stop_call' && snap.phase !== 'idle') engine.stop()
      else if (action === 'toggle_mute' && snap.phase === 'live') engine.toggleMute()
      else if (action === 'toggle_dictate' || action === 'dictate_toggle') {
        ensureLiveMicMutedForDictate()
        if (cmd && cmd.source === 'hotkey') dictate.refresh()
        else dictate.toggleRecord(state.dictate.mode || 'smart')
      }
      else if (action === 'toggle_translate' || action === 'translate_toggle') {
        ensureLiveMicMutedForDictate()
        if (cmd && cmd.source === 'hotkey') dictate.refresh()
        else dictate.toggleRecord('translate_en')
      }
      else if (action === 'toggle_orb') {
        if (cmd && cmd.source === 'hotkey') loadStatus()
        else toggleFloatingOrb()
      }
      else if (action === 'point_ask') {
        if (cmd && cmd.source === 'hotkey') {
          if (snap.phase === 'live') runPointAsk()
        } else {
          runPointAsk()
        }
      }
    }
  })

  // Navigation & Tier 4 banner clicks (always explicit ui_click)
  document.querySelectorAll('.nav-item[data-view]').forEach(b => b.addEventListener('click', () => switchView(b.dataset.view)))
  if (el.modeSwitch) {
    el.modeSwitch.addEventListener('click', e => {
      const btn = e.target.closest('[data-app-mode]')
      if (btn) setAppMode(btn.dataset.appMode)
    })
  }
  el.poolPill.addEventListener('click', () => switchView('tools'))
  el.themeBtn.addEventListener('click', toggleTheme)
  if (el.mobileThemeBtn) el.mobileThemeBtn.addEventListener('click', toggleTheme)
  el.focusBtn.addEventListener('click', () => applyFocusMode(!state.focusMode))
  el.topbarCallBtn.addEventListener('click', toggleCall)

  if (el.langToggleBtn) {
    el.langToggleBtn.addEventListener('click', () => applyLang(getLang() === 'th' ? 'en' : 'th', true))
  }
  applyLang(getLang(), false)

  const urlMode = (() => {
    try { return new URLSearchParams(window.location.search).get('mode') } catch { return null }
  })()

  try {
    applyTheme(localStorage.getItem(THEME_KEY) || 'dark')
    const narrow = window.innerWidth <= 1120
    applyFocusMode(narrow ? true : localStorage.getItem(FOCUS_KEY) === '1', false)
    state.orbSkin = localStorage.getItem(SKIN_KEY) || 'obsidian-mist'
  } catch { applyTheme('dark') }

  // Sampled once at boot, so shrinking the window left the drawer as a click-blocking scrim.
  let narrowNow = window.innerWidth <= 1120
  window.addEventListener('resize', () => {
    const narrow = window.innerWidth <= 1120
    if (narrow && !narrowNow) applyFocusMode(true, false)
    narrowNow = narrow
  })

  if (urlMode === 'dictate' || urlMode === 'assistant') {
    setAppMode(urlMode, { persist: false, silent: true })
  }

  engine.subscribe(renderAll)
  renderAll(engine.snapshot())
  loadStatus()
  createOrbLoop({ engine, orb, studio, topbarMeta: el.topbarMeta }).start()
}
