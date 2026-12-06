/* hark v3 — Ctrl+K Command Palette (5 Views, 4 Orb Skins, Dictate, Brain/Presets, Capabilities, Personas, Theme, Focus) */

import { DICTATE_MODES, ORB_SKINS, PRESETS, esc, state } from './state.js'

export function createCmdk(ctx) {
  const backdrop = document.getElementById('cmdkBackdrop')
  const input = document.getElementById('cmdkInput')
  const list = document.getElementById('cmdkList')
  const trigger = document.getElementById('cmdkTrigger')
  const mobileBtn = document.getElementById('mobileCmdkBtn')

  let open = false
  let items = []
  let selIndex = 0

  function buildCommands() {
    const snap = ctx.engine.snapshot()
    const active = snap.phase !== 'idle' && snap.phase !== 'error'
    const s = (state.status && state.status.settings) || {}
    const cmds = [
      { label: active ? 'End voice call' : 'Start voice call', hint: s.hotkey_call || 'Alt+Shift+H', run: ctx.toggleCall },
      { label: snap.muted ? 'Unmute microphone' : 'Mute microphone', hint: s.hotkey_mute || 'Alt+Shift+M', run: () => { if (snap.phase === 'live') ctx.engine.toggleMute() } },
      { label: state.dictate.recording ? 'Stop Dictation & Paste' : 'Start Dictation (Smart Clean)', hint: s.hotkey_dictate || 'Alt+Shift+D', run: () => { ctx.switchView('dictate'); ctx.toggleDictate('smart') } },
      { label: 'Dictate · Translate to English', hint: s.hotkey_translate || 'Alt+Shift+T', run: () => { ctx.switchView('dictate'); ctx.toggleDictate('translate_en') } },
      { label: 'Toggle Floating Desktop Orb', hint: s.hotkey_orb || 'Alt+Shift+O', run: ctx.toggleFloatingOrb },
      { label: 'Point & Ask (Cursor Crop)', hint: s.hotkey_point_ask || 'Alt+Shift+A', run: ctx.runPointAsk },
      { label: 'Open OBS Broadcast Overlay', hint: '/overlay', run: ctx.openObsOverlay },
      { label: 'Switch to Mika Persona', hint: 'Mika · Callirrhoe', run: ctx.activateMika },
      { label: 'Go to Studio', hint: 'View', run: () => ctx.switchView('studio') },
      { label: 'Go to Dictate', hint: 'View', run: () => ctx.switchView('dictate') },
      { label: 'Go to Activity (Missions & Evolution)', hint: 'View', run: () => ctx.switchView('activity') },
      { label: 'Go to Plugins & MCP', hint: 'View', run: () => ctx.switchView('tools') },
      { label: 'Go to Settings', hint: 'View', run: () => ctx.switchView('settings') },
      { label: state.focusMode ? 'Show Transcript drawer' : 'Enter Focus mode', hint: 'Studio', run: () => { ctx.switchView('studio'); ctx.applyFocusMode(!state.focusMode) } },
      { label: 'Toggle Light / Dark theme', hint: 'Appearance', run: ctx.toggleTheme }
    ]

    for (const sk of ORB_SKINS) {
      cmds.push({
        label: `Orb Skin: ${sk.name}`,
        hint: sk.id === state.orbSkin ? 'Active' : 'Orb',
        run: () => ctx.setOrbSkin(sk.id)
      })
    }

    for (const dm of DICTATE_MODES) {
      cmds.push({
        label: `Dictate Mode: ${dm.label}`,
        hint: 'Dictate',
        run: () => { state.dictate.mode = dm.id; ctx.switchView('dictate') }
      })
    }

    cmds.push(
      { label: `Vision: ${s.screen_look ? 'Turn OFF' : 'Turn ON'}`, hint: 'Capability', run: () => ctx.saveSettings({ screen_look: !s.screen_look }, `Vision ${!s.screen_look ? 'ON' : 'OFF'}`) },
      { label: `Desktop & Media: ${s.desktop_tools !== false ? 'Turn OFF' : 'Turn ON'}`, hint: 'Capability', run: () => ctx.saveSettings({ desktop_tools: s.desktop_tools === false }, `Desktop ${s.desktop_tools === false ? 'ON' : 'OFF'}`) },
      { label: `Voice Approval (T2-3): ${s.voice_approval !== false ? 'Turn OFF' : 'Turn ON'}`, hint: 'Safety', run: () => ctx.saveSettings({ voice_approval: s.voice_approval === false }, `Voice approval ${s.voice_approval === false ? 'ON' : 'OFF'}`) },
      { label: 'Brain: Hermes Auto', hint: 'Brain', run: () => ctx.saveSettings({ brain_mode: 'auto' }, 'Brain · Hermes Auto') },
      { label: 'Brain: 9router / OpenAI-Compat', hint: 'Brain', run: () => ctx.saveSettings({ brain_mode: 'openai_compat' }, 'Brain · OpenAI-Compat') },
      { label: 'Brain: Gemini Free Pool', hint: 'Brain', run: () => ctx.saveSettings({ brain_mode: 'gemini' }, 'Brain · Gemini Pool') }
    )

    for (const preset of Object.values(PRESETS)) {
      cmds.push({
        label: `Apply Preset: ${preset.label}`,
        hint: 'Preset',
        run: () => ctx.saveSettings(preset.patch, `Applied ${preset.label}`)
      })
    }

    for (const p of (state.status && state.status.personas) || []) {
      cmds.push({
        label: `Switch Persona: ${p.label}`,
        hint: 'Persona',
        run: () => {
          ctx.engine.switchPersona(p.id)
          ctx.saveSettings({ persona: p.id }, `Persona · ${p.label}`)
        }
      })
    }

    return cmds
  }

  function render() {
    const q = input.value.trim().toLowerCase()
    const all = buildCommands()
    items = q ? all.filter(c => c.label.toLowerCase().includes(q) || c.hint.toLowerCase().includes(q)) : all
    if (selIndex >= items.length) selIndex = 0
    if (!items.length) {
      list.innerHTML = '<div class="cmdk__empty">No matching commands</div>'
      return
    }
    list.innerHTML = items.map((c, idx) =>
      `<button type="button" class="cmdk__item${idx === selIndex ? ' cmdk__item--sel' : ''}" data-cmdk-idx="${idx}" role="option" aria-selected="${idx === selIndex}">` +
      `<span>${esc(c.label)}</span><span class="cmdk__item-hint">${esc(c.hint)}</span></button>`
    ).join('')
  }

  function openPalette() {
    open = true
    selIndex = 0
    input.value = ''
    backdrop.classList.add('cmdk-backdrop--open')
    render()
    input.focus()
  }

  function closePalette() {
    open = false
    backdrop.classList.remove('cmdk-backdrop--open')
  }

  function runAt(idx) {
    const item = items[idx]
    closePalette()
    if (item && item.run) item.run()
  }

  if (trigger) trigger.addEventListener('click', openPalette)
  if (mobileBtn) mobileBtn.addEventListener('click', openPalette)
  backdrop.addEventListener('click', e => { if (e.target === backdrop) closePalette() })
  input.addEventListener('input', () => { selIndex = 0; render() })
  list.addEventListener('click', e => {
    const row = e.target.closest('.cmdk__item')
    if (row) runAt(Number(row.dataset.cmdkIdx))
  })

  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault()
      if (open) closePalette()
      else openPalette()
      return
    }
    if (!open) return
    if (e.key === 'Escape') { e.preventDefault(); closePalette() }
    else if (e.key === 'ArrowDown') { e.preventDefault(); selIndex = (selIndex + 1) % Math.max(1, items.length); render() }
    else if (e.key === 'ArrowUp') { e.preventDefault(); selIndex = (selIndex - 1 + Math.max(1, items.length)) % Math.max(1, items.length); render() }
    else if (e.key === 'Enter') { e.preventDefault(); runAt(selIndex) }
  })

  return { open: openPalette, close: closePalette }
}
