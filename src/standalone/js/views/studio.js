/* hark v3 — View 1: Studio (Ambient Pill, Living Orb, Progress HUD, Dock, Transcript) */

import { api } from '../api.js'
import { t } from '../i18n.js'
import { ORB_SKINS, esc, state, toast } from '../state.js'

const CAP_PILLS = [
  { key: 'screen_look', label: 'Vision' },
  { key: 'deep_think_voice', label: 'Deep Think' },
  { key: 'desktop_tools', label: 'Desktop' },
  { key: 'voice_approval', label: 'Voice Approve' },
  { key: 'google_search', label: 'Quick Facts' },
  { key: 'call_journal', label: 'Journal' }
]
const METER_BARS = 16

export function createStudioView(ctx) {
  const $ = id => document.getElementById(id)
  const el = {
    stageWrap: $('stageWrap'), ambientPill: $('ambientPill'), ambientWindow: $('ambientWindow'),
    ambientClip: $('ambientClip'), ambientMissions: $('ambientMissions'),
    mouseBanner: $('mouseOverrideBanner'), mouseResumeBtn: $('mouseResumeBtn'),
    capPills: $('capPills'), orbHalo: $('orbHalo'), orbCanvas: $('orb'), meter: $('meter'),
    phase: $('stagePhase'), subtitle: $('stageSubtitle'), error: $('stageError'),
    progressPill: $('liveProgressPill'), progressStep: $('progressStep'),
    progressDetail: $('progressDetail'), progressBar: $('progressBarFill'),
    progressSteerWrap: $('progressSteerWrap'), progressSteerInput: $('progressSteerInput'),
    progressSteerBtn: $('progressSteerBtn'), progressPauseBtn: $('progressPauseBtn'),
    progressUndoBtn: $('progressUndoBtn'),
    quickPrompts: $('quickPrompts'), callBtn: $('callBtn'), callBtnText: $('callBtnText'),
    muteBtn: $('muteBtn'), sayInput: $('sayInput'), sendBtn: $('sendBtn'),
    micTestBtn: $('micTestBtn'), micTestBtn2: $('micTestBtn2'), micRetryBtn: $('micRetryBtn'),
    errorActions: $('stageErrorActions'),
    chipBar: $('studioChipBar'),
    drawerBackdrop: $('drawerBackdrop'), drawerCloseBtn: $('drawerCloseBtn'),
    transcriptCount: $('transcriptCount'), transcriptBody: $('transcriptBody')
  }

  const meterBars = []
  el.meter.innerHTML = ''
  for (let i = 0; i < METER_BARS; i++) {
    const bar = document.createElement('span')
    bar.className = 'meter__bar'
    el.meter.appendChild(bar)
    meterBars.push(bar)
  }

  // Cursor-gravity mouse tracking relative to Orb center (-1..1)
  el.stageWrap.addEventListener('pointermove', e => {
    const r = el.orbCanvas.getBoundingClientRect()
    if (!r.width || !r.height) return
    const span = Math.max(r.width * 1.15, 220)
    state.pointerX = Math.max(-1, Math.min(1, (e.clientX - (r.left + r.width / 2)) / span))
    state.pointerY = Math.max(-1, Math.min(1, (e.clientY - (r.top + r.height / 2)) / span))
  })
  el.stageWrap.addEventListener('pointerleave', () => { state.pointerX = 0; state.pointerY = 0 })

  const activeMission = () => (state.missions || []).find(m => !['done', 'failed', 'cancelled'].includes(m.state)) || null
  const rollbackableMission = () => (state.missions || []).find(m => Array.isArray(m.files_touched) && m.files_touched.length > 0) || null

  function renderAmbient() {
    const a = state.ambient || {}
    const win = String(a.window || '').trim()
    el.ambientWindow.textContent = win ? (win.length > 42 ? win.slice(0, 41) + '…' : win) : 'Desktop idle'
    const chars = Number(a.clipboard_chars || 0)
    el.ambientClip.textContent = chars > 0 ? `Clip ${chars}c` : 'Clip empty'
    const mCount = Array.isArray(a.active_missions) ? a.active_missions.length : Number(a.active_missions || 0)
    el.ambientMissions.textContent = mCount > 0 ? `${mCount} mission${mCount > 1 ? 's' : ''}` : 'No missions'
    el.ambientMissions.classList.toggle('ambient-pill__active', mCount > 0)
    el.mouseBanner.classList.toggle('hidden', !a.mouse_yielded)
  }

  function renderCapPills() {
    const s = (state.status && state.status.settings) || {}
    el.capPills.innerHTML = CAP_PILLS.map(cap => {
      const on = (cap.key === 'screen_look' || cap.key === 'deep_think_voice') ? s[cap.key] === true : s[cap.key] !== false
      return `<button type="button" class="cap-pill${on ? ' cap-pill--on' : ''}" data-cap="${esc(cap.key)}" aria-pressed="${on}"><span class="cap-pill__dot"></span><span>${esc(cap.label)}</span></button>`
    }).join('')
  }

  let openChip = ''
  const selected = { model: 'gemini-4-live', voice: 'Callirrhoe', persona: 'mika', skin: state.orbSkin || 'obsidian-mist' }

  function renderPickers() {
    if (!state.status || !el.chipBar) return
    const s = state.status.settings || {}
    selected.model = s.model || state.status.model || 'gemini-4-live'
    selected.voice = s.voice || state.status.voice || 'Callirrhoe'
    selected.persona = s.persona || state.status.persona || 'mika'
    selected.skin = state.orbSkin || s.orb_skin || 'obsidian-mist'

    const models = state.models.length ? state.models.slice() : [{ id: selected.model, label: selected.model }]
    if (!models.some(m => (m.id || m) === selected.model)) models.unshift({ id: selected.model, label: selected.model })
    const voices = state.status.voices || ['Callirrhoe', 'Aoede']
    const personas = state.status.personas || [{ id: 'mika', label: 'Mika' }]
    const personaObj = personas.find(p => p.id === selected.persona)
    const skinObj = ORB_SKINS.find(sk => sk.id === selected.skin)

    const liveActive = state.snap && state.snap.phase !== 'idle' && state.snap.phase !== 'error'
    const chips = [
      { key: 'model', label: selected.model, disabled: liveActive, items: models.map(m => ({ id: typeof m === 'string' ? m : m.id, label: typeof m === 'string' ? m : (m.label || m.id) })) },
      { key: 'voice', label: `Voice · ${selected.voice}`, disabled: false, items: voices.map(v => ({ id: v, label: v })) },
      { key: 'persona', label: personaObj ? personaObj.label : selected.persona, disabled: false, items: personas.map(p => ({ id: p.id, label: p.label })) },
      { key: 'skin', label: `Orb · ${skinObj ? skinObj.name : selected.skin}`, disabled: false, items: ORB_SKINS.map(sk => ({ id: sk.id, label: sk.name })) }
    ]

    el.chipBar.innerHTML = chips.map(ch => {
      const isOpen = openChip === ch.key && !ch.disabled
      const menu = isOpen
        ? `<div class="chip-popover" role="listbox">${ch.items.map(it =>
            `<button type="button" role="option" aria-selected="${it.id === selected[ch.key] ? 'true' : 'false'}" class="chip-popover__item${it.id === selected[ch.key] ? ' is-selected' : ''}" data-chip-pick="${esc(ch.key)}" data-chip-val="${esc(it.id)}">${esc(it.label)}</button>`
          ).join('')}</div>`
        : ''
      return `<div class="chip-wrap"><button type="button" class="chip-btn${isOpen ? ' is-open' : ''}" data-chip-open="${esc(ch.key)}" aria-haspopup="listbox" aria-expanded="${isOpen ? 'true' : 'false'}"${ch.disabled ? ' disabled' : ''}>${esc(ch.label)} ▾</button>${menu}</div>`
    }).join('')
  }

  function renderProgressPill() {
    const m = activeMission()
    const p = state.latestProgress
    const show = Boolean(m || (p && p.status === 'working'))
    el.progressPill.classList.toggle('hidden', !show)
    if (!show) return
    el.progressStep.textContent = (p && p.step) || (m && `Mission · ${m.state}`) || 'Working…'
    el.progressDetail.textContent = (p && p.detail) || (m && m.goal) || ''
    const pct = p && typeof p.pct === 'number' ? Math.max(4, Math.min(100, p.pct)) : (m ? 38 : 28)
    el.progressBar.style.width = `${pct}%`
    el.progressSteerWrap.classList.toggle('hidden', !m)
    el.progressPauseBtn.classList.toggle('hidden', !m)
    el.progressUndoBtn.classList.toggle('hidden', !rollbackableMission())
  }

  function renderTranscript(snap) {
    const base = (snap && snap.transcript) || []
    const items = (state.localNotes && state.localNotes.length) ? base.concat(state.localNotes) : base
    el.transcriptCount.textContent = `${items.length} ${items.length === 1 ? 'turn' : 'turns'}`
    if (!items.length) {
      el.transcriptBody.innerHTML = '<div class="empty-state">Live transcript will appear here as you talk.</div>'
      return
    }
    const nearBottom = el.transcriptBody.scrollHeight - el.transcriptBody.scrollTop - el.transcriptBody.clientHeight < 64
    el.transcriptBody.innerHTML = items.map(row => {
      const role = row.role === 'user' ? 'user' : row.role === 'assistant' ? 'assistant' : 'system'
      const who = role === 'user' ? 'You' : role === 'assistant' ? ((snap && snap.agentName) || 'HarkOS') : 'System'
      const text = role === 'system' && window.harkNoticeShown ? window.harkNoticeShown(row.text) : row.text
      return `<div class="msg msg--${role}"><span class="msg__who">${esc(who)}</span><span>${esc(text)}</span></div>`
    }).join('')
    if (nearBottom) el.transcriptBody.scrollTop = el.transcriptBody.scrollHeight
  }

  function render(snap) {
    const s = snap || state.snap || { phase: 'idle' }
    const live = s.phase === 'live'
    const active = s.phase !== 'idle' && s.phase !== 'error'
    const stateKey = s.phase === 'error' ? 'error' : live && s.muted ? 'muted' : active ? 'live' : 'idle'

    el.stageWrap.classList.toggle('stage-wrap--live', stateKey === 'live')
    el.stageWrap.classList.toggle('stage-wrap--muted', stateKey === 'muted')
    el.stageWrap.classList.toggle('stage-wrap--error', stateKey === 'error')
    el.phase.textContent = (s.phase === 'idle' || !s.phase) ? t('studio_ready') : (window.harkPhaseLabel ? window.harkPhaseLabel(s) : s.phase)

    const utterances = (s.transcript || []).filter(r => r.role === 'user' || r.role === 'assistant')
    const latest = utterances[utterances.length - 1]
    el.subtitle.textContent = (latest && latest.text)
      || (live ? (s.muted ? 'Microphone muted. Press Alt+Shift+M to resume.' : 'Listening… speak naturally or type below.')
        : active ? 'Opening full-duplex Gemini Live audio session…'
          : t('studio_subtitle'))

    el.error.classList.toggle('hidden', !s.error)
    if (s.error) el.error.textContent = s.error
    if (el.errorActions) {
      const showActions = s.phase === 'error'
      el.errorActions.classList.toggle('hidden', !showActions)
      if (el.micRetryBtn) el.micRetryBtn.textContent = t('mic_retry') || 'ลองใหม่'
      if (el.micTestBtn2) el.micTestBtn2.textContent = t('mic_test') || 'ทดสอบไมค์'
    }
    el.quickPrompts.classList.toggle('hidden', active)
    el.callBtn.classList.toggle('btn--primary', !active)
    el.callBtn.classList.toggle('btn--live', active)
    el.callBtnText.textContent = active ? t('btn_end_call') : t('btn_start_call')
    el.muteBtn.disabled = !live
    el.muteBtn.classList.toggle('btn--muted', live && s.muted)
    el.muteBtn.setAttribute('aria-pressed', String(Boolean(live && s.muted)))
    renderPickers()

    renderAmbient()
    renderProgressPill()
    renderTranscript(s)
  }

  function updateMeter(now, snap, lv) {
    const energy = Math.min(1, Math.max(lv.input || 0, lv.output || 0) * 2.4)
    const live = snap.phase === 'live' && !snap.muted
    for (let i = 0; i < METER_BARS; i++) {
      const dist = Math.abs(i - (METER_BARS - 1) / 2) / ((METER_BARS - 1) / 2)
      const wave = 0.55 + 0.45 * Math.sin(now * 0.011 + i * 0.65)
      meterBars[i].style.height = `${live ? Math.max(4, Math.round(4 + energy * 16 * (1 - dist * 0.45) * wave)) : 4}px`
    }
  }

  // Drag-and-drop file onto Studio Orb -> POST /api/plugins/hark/orb/drop
  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => {
        const res = String(reader.result || '')
        const idx = res.indexOf(',')
        resolve(idx >= 0 ? res.slice(idx + 1) : res)
      }
      reader.onerror = () => reject(new Error('Could not read dropped file'))
      reader.readAsDataURL(file)
    })
  }

  async function handleOrbDropFile(file) {
    if (!file) return
    if (file.size > 15 * 1024 * 1024) {
      toast('Dropped file exceeds 15 MB limit')
      return
    }
    state.latestProgress = { kind: 'drop', step: 'Scanning dropped file…', detail: file.name, pct: 35, status: 'working' }
    renderProgressPill()
    try {
      const content_b64 = await readFileAsBase64(file)
      const res = await api.orbDrop({
        name: file.name,
        content_b64,
        mime: file.type || 'application/octet-stream'
      })
      const summary = (res && res.summary) || `Analyzed ${file.name}`
      state.latestProgress = { kind: 'drop', step: 'File analyzed', detail: summary, pct: 100, status: 'done', ts: Date.now() }
      state.progressLog.push(state.latestProgress)
      if (state.progressLog.length > 60) state.progressLog.shift()
      if (ctx.pulseGesture) ctx.pulseGesture('pass', 1000)
      state.localNotes.push({ role: 'system', text: `Dropped ${file.name}: ${summary}` })
      if (state.localNotes.length > 20) state.localNotes.shift()
      renderProgressPill()
      renderTranscript(ctx.engine.snapshot())
      if (ctx.engine.snapshot().phase === 'idle') el.subtitle.textContent = summary
      toast(summary.length > 72 ? summary.slice(0, 71) + '…' : summary)
      if (res && res.mission_id && ctx.refreshMissions) ctx.refreshMissions()
    } catch (err) {
      const msg = (err && err.message) || 'Orb drop failed'
      state.latestProgress = { kind: 'drop', step: 'Drop failed', detail: msg, pct: 100, status: 'error', ts: Date.now() }
      if (ctx.pulseGesture) ctx.pulseGesture('fail', 650)
      renderProgressPill()
      toast(msg)
    }
  }

  if (el.orbHalo) {
    el.orbHalo.addEventListener('dragenter', e => {
      e.preventDefault()
      el.orbHalo.classList.add('orb-halo--dragover')
    })
    el.orbHalo.addEventListener('dragover', e => {
      e.preventDefault()
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy'
      el.orbHalo.classList.add('orb-halo--dragover')
    })
    el.orbHalo.addEventListener('dragleave', e => {
      if (!el.orbHalo.contains(e.relatedTarget)) el.orbHalo.classList.remove('orb-halo--dragover')
    })
    el.orbHalo.addEventListener('drop', e => {
      e.preventDefault()
      el.orbHalo.classList.remove('orb-halo--dragover')
      const files = e.dataTransfer && e.dataTransfer.files
      if (files && files.length) handleOrbDropFile(files[0])
    })
  }

  if (el.drawerCloseBtn) el.drawerCloseBtn.addEventListener('click', () => ctx.applyFocusMode(true))
  if (el.drawerBackdrop) el.drawerBackdrop.addEventListener('click', () => ctx.applyFocusMode(true))

  // Event wiring
  el.callBtn.addEventListener('click', ctx.toggleCall)
  el.muteBtn.addEventListener('click', () => ctx.engine.toggleMute())

  // Voice-first simplify: one-tap mic check + retry when the mic fails.
  // The check opens the real mic once, listens for ~2.5s of level, then stops it.
  // It never starts a call and never sends audio anywhere else.
  let micTestStream = null
  async function runMicTest() {
    const testing = async (msg) => { el.subtitle.textContent = msg; toast(msg) }
    const failed = async (key, fallback) => {
      const msg = t(key) || fallback
      el.error.textContent = msg
      el.error.classList.remove('hidden')
      if (el.errorActions) el.errorActions.classList.remove('hidden')
      el.subtitle.textContent = msg
      toast(msg)
      if (ctx.pulseGesture) ctx.pulseGesture('fail', 650)
    }
    if (ctx.engine && ctx.engine.snapshot && ctx.engine.snapshot().phase === 'live') {
      const msg = t('mic_ok') || 'ไมค์ใช้ได้ ✓ พูดสั่งงานได้เลย'
      el.subtitle.textContent = msg
      toast(msg)
      return
    }
    await testing(t('mic_checking') || 'กำลังทดสอบไมค์… พูดอะไรสักอย่าง')
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      })
      micTestStream = stream
      const Ctx = window.AudioContext || window.webkitAudioContext
      const actx = new Ctx({ sampleRate: 16000 })
      const src = actx.createMediaStreamSource(stream)
      const an = actx.createAnalyser()
      an.fftSize = 512
      src.connect(an)
      const buf = new Float32Array(an.fftSize)
      let peak = 0
      const started = Date.now()
      await new Promise(res => {
        const tick = () => {
          an.getFloatTimeDomainData(buf)
          for (const v of buf) peak = Math.max(peak, Math.abs(v))
          if (Date.now() - started > 2500) res()
          else window.setTimeout(tick, 120)
        }
        tick()
      })
      try { src.disconnect() } catch {}
      stream.getTracks().forEach(tr => { try { tr.stop() } catch {} })
      micTestStream = null
      await actx.close().catch(() => {})
      const heard = peak > 0.01
      const msg = heard ? (t('mic_heard') || 'ได้ยินเสียงคุณแล้ว ✓ พูดสั่งงานได้เลย') : (t('mic_ok') || 'ไมค์ใช้ได้ ✓ พูดสั่งงานได้เลย')
      el.subtitle.textContent = msg
      el.error.classList.add('hidden')
      if (el.errorActions) el.errorActions.classList.add('hidden')
      toast(msg)
      if (ctx.pulseGesture) ctx.pulseGesture('pass', 1000)
    } catch (err) {
      const name = (err && err.name) || ''
      if (name === 'NotAllowedError' || name === 'PermissionDeniedError') await failed('mic_denied', 'ไมค์ถูกปฏิเสธ — อนุญาตไมโครโฟนในเบราว์เซอร์/ระบบ แล้วลองใหม่')
      else if (name === 'NotFoundError' || name === 'OverconstrainedError') await failed('mic_none', 'ไม่พบไมโครโฟน — เสียบไมค์หรือเปิดไมค์ในระบบ แล้วลองใหม่')
      else if (name === 'NotReadableError' || name === 'AbortError') await failed('mic_busy', 'ไมค์ถูกแอปอื่นใช้อยู่ — ปิดแอปที่อัดเสียงอยู่ แล้วลองใหม่')
      else await failed('mic_timeout', 'ไมค์ไม่ตอบสนอง — ลองใหม่ หรือพิมพ์สั่งงานในช่องด้านล่าง')
      if (micTestStream) { micTestStream.getTracks().forEach(tr => { try { tr.stop() } catch {} }); micTestStream = null }
    }
  }
  if (el.micTestBtn) el.micTestBtn.addEventListener('click', runMicTest)
  if (el.micTestBtn2) el.micTestBtn2.addEventListener('click', runMicTest)
  if (el.micRetryBtn) el.micRetryBtn.addEventListener('click', () => ctx.toggleCall())
  if (el.micTestBtn) el.micTestBtn.title = t('mic_test') || 'ทดสอบไมค์'
  el.orbCanvas.addEventListener('click', () => (ctx.engine.snapshot().phase === 'live' ? ctx.engine.toggleMute() : ctx.toggleCall()))
  const sendNow = () => ctx.submitSay(el.sayInput.value, () => { el.sayInput.value = '' })
  el.sendBtn.addEventListener('click', sendNow)
  el.sayInput.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendNow() } })
  el.quickPrompts.addEventListener('click', e => { const c = e.target.closest('.prompt-chip'); if (c && c.dataset.prompt) ctx.submitSay(c.dataset.prompt) })
  el.capPills.addEventListener('click', e => {
    const btn = e.target.closest('.cap-pill')
    if (!btn || !state.status) return
    const key = btn.dataset.cap
    const s = state.status.settings || {}
    const cur = (key === 'screen_look' || key === 'deep_think_voice') ? s[key] === true : s[key] !== false
    const next = !cur
    if (key === 'deep_think_voice' && ctx.engine && typeof ctx.engine.switchModel === 'function') {
      const targetModel = next ? 'gemini-3.8-live-extended-thinking' : (s.model || 'gemini-4-live')
      ctx.engine.switchModel(targetModel)
    }
    ctx.saveSettings({ [key]: next }, `${btn.textContent.trim()} ${next ? 'ON' : 'OFF'}`)
  })
  if (el.chipBar) {
    el.chipBar.addEventListener('click', e => {
      const pick = e.target.closest('[data-chip-pick]')
      if (pick) {
        const key = pick.dataset.chipPick
        const val = pick.dataset.chipVal
        openChip = ''
        if (key === 'model') ctx.saveSettings({ model: val }, `Model · ${val}`)
        else if (key === 'voice') { ctx.engine.switchVoice(val); ctx.saveSettings({ voice: val }, `Voice · ${val}`) }
        else if (key === 'persona') { ctx.engine.switchPersona(val); ctx.saveSettings({ persona: val }, `Persona · ${val}`) }
        else if (key === 'skin') ctx.setOrbSkin(val)
        renderPickers()
        return
      }
      const openBtn = e.target.closest('[data-chip-open]')
      if (openBtn) {
        const key = openBtn.dataset.chipOpen
        openChip = openChip === key ? '' : key
        renderPickers()
      }
    })
    document.addEventListener('click', e => {
      if (!openChip) return
      // The chipBar handler above already ran for this same click and (re)opened
      // a menu from its button; without this guard the outside-click closer
      // would close it again within the same dispatch (menu never stays open).
      if (e.target.closest('[data-chip-open]')) return
      if (!el.chipBar.contains(e.target)) {
        openChip = ''
        renderPickers()
      }
    })
    el.chipBar.addEventListener('keydown', e => {
      const openBtn = e.target.closest('[data-chip-open]')
      if (openBtn && e.key === 'ArrowDown') {
        e.preventDefault()
        openChip = openBtn.dataset.chipOpen
        renderPickers()
        const first = el.chipBar.querySelector('[data-chip-pick]')
        if (first) first.focus()
        return
      }
      if (!openChip || !el.chipBar.contains(e.target)) return
      if (e.key === 'Escape') {
        e.preventDefault()
        const key = openChip
        openChip = ''
        renderPickers()
        const btn = el.chipBar.querySelector(`[data-chip-open="${key}"]`)
        if (btn) btn.focus()
        return
      }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        const items = [...el.chipBar.querySelectorAll('[data-chip-pick]')]
        if (!items.length) return
        e.preventDefault()
        const idx = items.indexOf(document.activeElement)
        const next = e.key === 'ArrowDown'
          ? items[(idx + 1) % items.length]
          : items[(idx <= 0 ? items.length : idx) - 1]
        next.focus()
      }
    })
  }
  el.ambientPill.addEventListener('click', () => ctx.refreshAmbient())
  el.mouseResumeBtn.addEventListener('click', () => { state.ambient.mouse_yielded = false; renderAmbient(); toast('Automation resumed') })

  el.progressSteerBtn.addEventListener('click', async () => {
    const m = activeMission(); const txt = (el.progressSteerInput.value || '').trim()
    if (!m || !txt) return
    el.progressSteerInput.value = ''
    try { await api.steerMission(m.id, txt); toast('Mission steered'); ctx.refreshMissions() } catch (err) { toast(err.message || 'Steer failed') }
  })
  el.progressPauseBtn.addEventListener('click', async () => {
    const m = activeMission(); if (!m) return
    try { await api.cancelMission(m.id); toast('Mission paused/cancelled'); ctx.refreshMissions() } catch (err) { toast(err.message || 'Cancel failed') }
  })
  el.progressUndoBtn.addEventListener('click', async () => {
    const m = rollbackableMission(); if (!m) return
    try { await api.rollbackMission(m.id); toast('Mission files rolled back'); ctx.refreshMissions() } catch (err) { toast(err.message || 'Rollback failed') }
  })

  return { el, selected, render, renderCapPills, renderPickers, renderAmbient, renderProgressPill, updateMeter }
}
