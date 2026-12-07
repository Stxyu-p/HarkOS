/* hark v3 — View 2: Dictate (OpenWhispr-Plus 4-mode STT, Waveform, History & Dictionary) */

import { api } from '../api.js'
import { DICTATE_MODES, esc, formatTime, notify, state, toast } from '../state.js'

export function createDictateView(ctx) {
  const $ = id => document.getElementById(id)
  const el = {
    modeBar: $('dictateModes'),
    recordBtn: $('dictateRecordBtn'),
    recordLabel: $('dictateRecordLabel'),
    targetApp: $('dictateTargetApp'),
    statusBadge: $('dictateStatusBadge'),
    waveWrap: $('dictateWave'),
    outputBox: $('dictateOutput'),
    copyBtn: $('dictateCopyBtn'),
    repasteBtn: $('dictateRepasteBtn'),
    addTermBtn: $('dictateAddTermBtn'),
    subtabs: $('dictateSubtabs'),
    historyPane: $('dictateHistoryPane'),
    historySearch: $('dictateHistorySearch'),
    historyList: $('dictateHistoryList'),
    dictPane: $('dictateDictPane'),
    dictSpoken: $('dictSpokenInput'),
    dictCanonical: $('dictCanonicalInput'),
    dictAddBtn: $('dictAddBtn'),
    dictList: $('dictList')
  }

  let waveBars = []
  let waveTimer = 0
  let browserRec = null
  let browserChunks = []

  // Build 24 waveform bars
  el.waveWrap.innerHTML = ''
  for (let i = 0; i < 24; i++) {
    const bar = document.createElement('span')
    bar.className = 'wave__bar'
    el.waveWrap.appendChild(bar)
    waveBars.push(bar)
  }

  const rmsHistory = new Array(24).fill(0)

  function tickWave() {
    const active = state.dictate.recording
    const rawRms = active ? Math.max(0, Math.min(1, Number(state.dictate.rms || 0))) : 0
    rmsHistory.shift()
    rmsHistory.push(rawRms)
    for (let i = 0; i < waveBars.length; i++) {
      const dist = Math.abs(i - 11.5) / 11.5
      const sample = rmsHistory[i] || 0
      const level = active ? Math.max(0.08, sample) * (1 - dist * 0.35) : 0
      const h = active ? Math.max(5, Math.round(5 + level * 26)) : 5
      waveBars[i].style.height = `${h}px`
    }
  }

  function syncWaveLoop() {
    if (state.dictate.recording && !waveTimer) {
      waveTimer = window.setInterval(tickWave, 80)
    } else if (!state.dictate.recording && waveTimer) {
      clearInterval(waveTimer)
      waveTimer = 0
      tickWave()
    }
  }

  async function refresh() {
    try {
      const [st, hist, dict] = await Promise.all([
        api.dictateStatus().catch(() => null),
        api.dictateHistory(el.historySearch ? el.historySearch.value.trim() : '').catch(() => null),
        api.dictateDictionary().catch(() => null)
      ])
      if (st) {
        state.dictate.recording = Boolean(st.recording)
        state.dictate.phase = st.phase || (st.recording ? 'recording' : 'idle')
        if (typeof st.live_text === 'string') state.dictate.liveText = st.live_text
        if (st.mode) state.dictate.mode = st.mode
        if (st.last_entry) state.dictate.lastEntry = st.last_entry
      }
      if (hist) state.dictate.history = Array.isArray(hist) ? hist : (hist.items || hist.history || [])
      if (dict) state.dictate.dictionary = dict.dictionary || dict
    } catch {}
    render()
  }

  async function toggleRecord(forcedMode) {
    const mode = forcedMode || state.dictate.mode || 'smart'
    state.dictate.mode = mode
    try {
      const res = await api.dictateToggle(mode)
      state.dictate.recording = Boolean(res && res.recording)
      if (!state.dictate.recording && ctx.restoreLiveMicAfterDictate) {
        ctx.restoreLiveMicAfterDictate()
      }
      if (res && res.ok === false && res.error) {
        toast(res.error)
      } else if (res && res.entry) {
        state.dictate.lastEntry = res.entry
        toast(res.entry.pasted ? 'Dictated & pasted' : 'Dictation captured')
      } else {
        toast(state.dictate.recording ? `Dictate listening (${mode})…` : 'Dictate stopped')
      }
      notify('dictate')
      await refresh()
      return
    } catch (err) {
      // Fallback to browser MediaRecorder if server Win32 MCI isn't available
      await toggleBrowserRecorder(mode, err)
    }
  }

  async function toggleBrowserRecorder(mode, serverErr) {
    if (browserRec && browserRec.state === 'recording') {
      browserRec.stop()
      return
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === 'undefined') {
      if (ctx.restoreLiveMicAfterDictate) ctx.restoreLiveMicAfterDictate()
      toast((serverErr && serverErr.message) || 'Mic capture unavailable')
      return
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      browserChunks = []
      browserRec = new MediaRecorder(stream)
      browserRec.ondataavailable = e => { if (e.data && e.data.size) browserChunks.push(e.data) }
      browserRec.onstop = async () => {
        stream.getTracks().forEach(t => t.stop())
        state.dictate.recording = false
        syncWaveLoop()
        if (ctx.restoreLiveMicAfterDictate) ctx.restoreLiveMicAfterDictate()
        render()
        const blob = new Blob(browserChunks, { type: browserRec.mimeType || 'audio/webm' })
        const buf = await blob.arrayBuffer()
        const bytes = new Uint8Array(buf)
        let bin = ''
        for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000))
        try {
          const out = await api.dictateTranscribe(btoa(bin), blob.type || 'audio/webm', mode)
          state.dictate.lastEntry = out.entry || out
          toast('Transcription ready')
          await refresh()
        } catch (e2) { toast(e2.message || 'Transcribe failed') }
      }
      browserRec.start()
      state.dictate.recording = true
      notify('dictate')
      render()
    } catch (e) {
      if (ctx.restoreLiveMicAfterDictate) ctx.restoreLiveMicAfterDictate()
      toast(e.message || 'Microphone permission denied')
    }
  }

  function renderModes() {
    el.modeBar.innerHTML = DICTATE_MODES.map(m => {
      const on = state.dictate.mode === m.id
      return (
        `<button type="button" class="mode-pill${on ? ' mode-pill--active' : ''}" data-dmode="${esc(m.id)}" title="${esc(m.hint)}">` +
        `<span>${esc(m.label)}</span></button>`
      )
    }).join('')
  }

  function renderHistory() {
    const items = state.dictate.history || []
    if (!items.length) {
      el.historyList.innerHTML = '<div class="empty-state">No dictations yet. Press Alt+Shift+D or click Record to dictate into any app.</div>'
      return
    }
    el.historyList.innerHTML = items.map((row, idx) => {
      const txt = row.final_text || row.text || row.raw_text || ''
      return (
        `<div class="timeline-row">` +
        `  <span class="badge mono">${esc(row.mode || 'smart')}</span>` +
        `  <div class="timeline-row__body">` +
        `    <span class="timeline-row__title">${esc(txt)}</span>` +
        `    <span class="timeline-row__detail">${esc(row.active_window || 'Any window')}${row.pasted ? ' · Auto-pasted' : ''}</span>` +
        `  </div>` +
        `  <span class="mono muted-ts">${esc(formatTime(row.ts))}</span>` +
        `  <button type="button" class="btn btn--sm btn--ghost" data-hcopy="${idx}">Copy</button>` +
        `</div>`
      )
    }).join('')
  }

  function renderDictionary() {
    const d = state.dictate.dictionary || {}
    const pmap = d.phonetic_map || {}
    const entries = Object.entries(pmap)
    if (!entries.length) {
      el.dictList.innerHTML = '<div class="empty-state">Personal dictionary is empty. Add Thai phonetic pronunciations → canonical spelling above.</div>'
      return
    }
    el.dictList.innerHTML = entries.map(([spoken, canonical]) => (
      `<div class="timeline-row">` +
      `  <div class="timeline-row__body">` +
      `    <span class="timeline-row__title"><span class="mono">${esc(spoken)}</span> → <strong>${esc(canonical)}</strong></span>` +
      `    <span class="timeline-row__detail">Auto-replaced in Dictate &amp; MemCore search</span>` +
      `  </div>` +
      `  <button type="button" class="btn btn--sm btn--ghost" data-dict-del="${esc(spoken)}">Remove</button>` +
      `</div>`
    )).join('')
  }

  function render() {
    renderModes()
    const rec = state.dictate.recording
    const transcribing = !rec && state.dictate.phase === 'transcribing'
    el.recordBtn.classList.toggle('btn--live', rec)
    el.recordBtn.classList.toggle('btn--primary', !rec)
    el.recordLabel.textContent = rec ? 'Stop & Paste' : transcribing ? 'Transcribing…' : 'Start Dictation'
    el.statusBadge.textContent = rec ? 'Recording' : transcribing ? 'Transcribing…' : 'Idle'
    el.statusBadge.className = 'badge mono ' + (rec ? 'badge--error' : transcribing ? 'badge--warn' : '')
    el.waveWrap.classList.toggle('wave--live', rec || transcribing)
    syncWaveLoop()

    const win = (state.ambient && state.ambient.window) || (state.dictate.lastEntry && state.dictate.lastEntry.active_window) || 'Active cursor window'
    el.targetApp.textContent = win.length > 38 ? win.slice(0, 37) + '…' : win

    const last = state.dictate.lastEntry || (state.dictate.history && state.dictate.history[0])
    const outText = (rec && state.dictate.liveText) ? state.dictate.liveText : ((last && (last.final_text || last.text || last.raw_text)) || '')
    el.outputBox.value = outText
    el.copyBtn.disabled = !outText
    el.repasteBtn.disabled = !outText

    const tab = state.activeDictateTab
    el.subtabs.querySelectorAll('.subtab').forEach(b => b.classList.toggle('subtab--active', b.dataset.dtab === tab))
    el.historyPane.classList.toggle('hidden', tab !== 'history')
    el.dictPane.classList.toggle('hidden', tab !== 'dictionary')
    if (tab === 'history') renderHistory()
    else renderDictionary()
  }

  // Events
  el.modeBar.addEventListener('click', e => {
    const b = e.target.closest('[data-dmode]')
    if (!b) return
    state.dictate.mode = b.dataset.dmode
    renderModes()
  })
  el.recordBtn.addEventListener('click', () => toggleRecord())
  el.copyBtn.addEventListener('click', async () => {
    if (!el.outputBox.value) return
    try { await navigator.clipboard.writeText(el.outputBox.value); toast('Copied to clipboard') }
    catch { toast('Copy blocked by browser') }
  })
  el.repasteBtn.addEventListener('click', async () => {
    if (!el.outputBox.value) return
    try { await navigator.clipboard.writeText(el.outputBox.value); toast('Copied — switch window & press Ctrl+V') }
    catch { toast('Clipboard write failed') }
  })
  el.addTermBtn.addEventListener('click', () => {
    state.activeDictateTab = 'dictionary'
    const sel = (el.outputBox.value || '').trim().split(/\s+/).slice(0, 2).join(' ')
    if (sel && !el.dictSpoken.value) el.dictSpoken.value = sel
    render()
    el.dictCanonical.focus()
  })
  el.subtabs.addEventListener('click', e => {
    const b = e.target.closest('[data-dtab]')
    if (!b) return
    state.activeDictateTab = b.dataset.dtab
    render()
  })
  el.historySearch.addEventListener('input', () => refresh())
  el.historyList.addEventListener('click', async e => {
    const b = e.target.closest('[data-hcopy]')
    if (!b) return
    const item = state.dictate.history[Number(b.dataset.hcopy)]
    const txt = item && (item.final_text || item.text || item.raw_text)
    if (txt) {
      try { await navigator.clipboard.writeText(txt); toast('Copied') } catch {}
    }
  })
  el.dictAddBtn.addEventListener('click', async () => {
    const spoken = (el.dictSpoken.value || '').trim()
    const canonical = (el.dictCanonical.value || '').trim()
    if (!spoken || !canonical) return toast('Enter both spoken and canonical terms')
    try {
      await api.dictateAddDict(spoken, canonical)
      el.dictSpoken.value = ''
      el.dictCanonical.value = ''
      toast(`Added "${spoken}" → "${canonical}"`)
      await refresh()
    } catch (err) { toast(err.message || 'Add term failed') }
  })
  el.dictList.addEventListener('click', async e => {
    const b = e.target.closest('[data-dict-del]')
    if (!b) return
    try {
      await api.dictateDelDict(b.dataset.dictDel)
      toast('Removed dictionary entry')
      await refresh()
    } catch (err) { toast(err.message || 'Delete failed') }
  })

  return { render, refresh, toggleRecord }
}
