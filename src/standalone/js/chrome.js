/* hark v3 — Global Chrome: Dynamic SVG Favicon, Tier 4 Lock Banner, Visibility-Guarded Orb Loop */

import { formatDuration, hasTier4Pending, state } from './state.js'

const FAV_PALETTES = {
  idle: { ring: '#8f97a6', inner: '#eef0f4', core: '#eef0f4' },
  live: { ring: '#3dd68c', inner: '#3dd68c', core: '#3dd68c' },
  muted: { ring: '#f0b44c', inner: '#f0b44c', core: '#f0b44c' },
  dictate: { ring: '#5eead4', inner: '#5eead4', core: '#5eead4' },
  tier4: { ring: '#f0b44c', inner: '#f0b44c', core: '#f16a6a' },
  error: { ring: '#f16a6a', inner: '#f16a6a', core: '#f16a6a' }
}

export function createFaviconUpdater(faviconEl, brandCoreEl) {
  let lastKey = ''
  return stateKey => {
    if (stateKey === lastKey) return
    lastKey = stateKey
    const p = FAV_PALETTES[stateKey] || FAV_PALETTES.idle
    const svg =
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">' +
      '<rect width="32" height="32" rx="8" fill="#14161b"/>' +
      `<circle cx="16" cy="16" r="10.5" fill="none" stroke="${p.ring}" stroke-width="1.6" stroke-opacity="0.5"/>` +
      `<circle cx="16" cy="16" r="6.5" fill="none" stroke="${p.inner}" stroke-width="1.8" stroke-opacity="0.88"/>` +
      `<circle cx="16" cy="16" r="2.9" fill="${p.core}"/></svg>`
    if (faviconEl) faviconEl.href = 'data:image/svg+xml,' + encodeURIComponent(svg)
    if (brandCoreEl) brandCoreEl.setAttribute('fill', stateKey === 'idle' ? 'var(--text-primary)' : p.core)
  }
}

export function renderTier4Banner(el) {
  if (!el || !el.tier4Banner) return
  const t4 = (state.approvals || []).find(a => Number(a.tier) >= 4 || a.click_only)
  const edit = state.snap && state.snap.editApproval
  const editT4 = edit && (Number(edit.tier) >= 4 || edit.click_only) ? edit : null
  const active = t4 || editT4
  el.tier4Banner.classList.toggle('hidden', !active)
  if (!active) return
  el.tier4Banner.dataset.source = t4 ? 'queue' : 'engine'
  el.tier4Banner.dataset.id = t4 ? String(t4.id) : ''
  el.tier4Summary.textContent = t4
    ? `${t4.action || 'Critical action'} — ${t4.summary || t4.detail || ''}`
    : `${editT4.op || 'Edit'} ${editT4.path || ''}`
  const proof = t4 && t4.test_proof
  el.tier4Proof.classList.toggle('hidden', !proof)
  if (proof) el.tier4Proof.textContent = `Tests: ${typeof proof === 'string' ? proof : 'passed'}`
}

const SCAN_RE = /web|search|fetch|file|read|grep|find|screen|look|vision|scan|drop|point_ask|browser/i
const TYPE_RE = /act|shell|terminal|bash|edit|write|patch|type|click|dictate/i

function resolveOrbGesture(now, snap, vis) {
  const s = (state.status && state.status.settings) || {}
  const gesturesEnabled = s.orb_gestures !== false
  const activeM = (state.missions || []).find(m => !['done', 'failed', 'cancelled'].includes(m.state)) || null
  let missionStep = 0
  let missionTotal = 0
  if (activeM) {
    const steps = Array.isArray(activeM.steps) ? activeM.steps : []
    missionTotal = Number(activeM.total_steps || activeM.planned_steps || (steps.length > 0 ? Math.max(steps.length, 3) : 0))
    missionStep = Number(activeM.current_step || steps.filter(st => st.status === 'done' || st.ok === true).length)
  }

  let gesture = ''
  if (hasTier4Pending()) {
    gesture = 'waiting'
  } else if (state.orbGestureUntil > now && state.orbGesture) {
    gesture = state.orbGesture
  } else {
    const prog = state.latestProgress && state.latestProgress.status === 'working' ? state.latestProgress : null
    const probe = String((vis && vis.tool) || (snap && snap.activeTool) || (prog && (prog.kind || prog.step)) || '')
    if (probe && SCAN_RE.test(probe)) gesture = 'scanning'
    else if (probe && TYPE_RE.test(probe)) gesture = 'typing'
    else if (probe || (snap && snap.thinking) || activeM) gesture = 'thinking'
  }

  return { gesture, missionStep, missionTotal, gesturesEnabled }
}

export function createOrbLoop({ engine, orb, studio, topbarMeta }) {
  const orbCtx = studio.el.orbCanvas.getContext('2d')
  const reducedMotion = Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)
  let rafId = 0
  let lastTick = 0

  function orbColors(snap) {
    const cs = getComputedStyle(document.documentElement)
    const get = n => cs.getPropertyValue(n).trim()
    const danger = get('--brand-rose') || '#f16a6a'
    if (snap.phase === 'error') return { color: danger, danger }
    if (hasTier4Pending()) return { color: get('--brand-amber') || '#f0b44c', danger }
    if (snap.phase === 'live' && snap.muted) return { color: get('--brand-amber') || '#f0b44c', danger }
    if (snap.phase === 'live' || snap.phase === 'connecting' || snap.phase === 'reconnecting') {
      return { color: get('--brand-emerald') || '#3dd68c', danger }
    }
    return { color: get('--text-primary') || '#f2f4f8', danger }
  }

  function frame(now) {
    rafId = 0
    if (document.hidden) return
    const snap = engine.snapshot()
    const lv = engine.levels()
    const vis = engine.visual()
    if (orbCtx && state.activeView === 'studio') {
      const pal = orbColors(snap)
      const mood = hasTier4Pending() ? 'tier4' : state.dictate.recording ? 'dictate' : ''
      const gInfo = resolveOrbGesture(now, snap, vis)
      orb.draw(orbCtx, studio.el.orbCanvas.width, Object.assign({}, snap, lv, vis, pal, {
        now,
        reduced: reducedMotion,
        skin: state.orbSkin,
        mood,
        theme: state.theme,
        pointerX: state.pointerX,
        pointerY: state.pointerY,
        gesture: gInfo.gesture,
        missionStep: gInfo.missionStep,
        missionTotal: gInfo.missionTotal,
        gesturesEnabled: gInfo.gesturesEnabled
      }))
      studio.updateMeter(now, snap, lv)
    }
    if (snap.phase === 'live' && snap.startedAt && now - lastTick > 950) {
      lastTick = now
      const modelId = snap.model || (state.status && state.status.settings && state.status.settings.model) || 'gemini-4-live'
      const voiceId = snap.voice || (state.status && state.status.settings && state.status.settings.voice) || 'Aoede'
      topbarMeta.textContent = `${modelId} · ${voiceId} · ${formatDuration(snap.startedAt)}`
    }
    rafId = window.requestAnimationFrame(frame)
  }

  function start() {
    if (!document.hidden && !rafId) rafId = window.requestAnimationFrame(frame)
  }

  document.addEventListener('visibilitychange', () => {
    if (document.hidden && rafId) {
      cancelAnimationFrame(rafId)
      rafId = 0
    } else if (!document.hidden) {
      start()
    }
  })

  return { start }
}
