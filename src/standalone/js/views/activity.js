/* hark v3 — View 3: Activity (Missions & Approvals + Evolution & Lessons) */

import { api } from '../api.js'
import { esc, formatTime, normalizeApprovals, state, toast } from '../state.js'

export function createActivityView(ctx) {
  const $ = id => document.getElementById(id)
  const el = {
    queueBadge: $('queueStatusBadge'),
    subtabs: $('activitySubtabs'),
    missionsPane: $('activityMissionsPane'),
    evolutionPane: $('activityEvolutionPane'),
    missionInput: $('newMissionInput'),
    missionStartBtn: $('newMissionStartBtn'),
    approvalsList: $('approvalsQueueList'),
    missionsList: $('missionsList'),
    timeline: $('activityTimeline'),
    incidentsList: $('evolutionIncidentsList'),
    ledgerList: $('evolutionLedgerList'),
    refreshBtn: $('refreshActivityBtn')
  }

  async function refresh() {
    let evoErr = null
    try {
      const [appr, miss, evo] = await Promise.all([
        api.approvals().catch(() => null),
        api.missions().catch(() => null),
        api.evolution().catch(err => { evoErr = err; return null })
      ])
      if (appr) state.approvals = normalizeApprovals(appr)
      if (miss) state.missions = Array.isArray(miss) ? miss : (miss.missions || [])
      if (evo) {
        state.evolution = {
          incidents: evo.incidents || [],
          ledger: evo.ledger || [],
          dictionary: evo.dictionary || {}
        }
      }
    } catch (err) { evoErr = evoErr || err }
    state._evoError = evoErr ? String(evoErr.message || evoErr) : null
    render()
  }

  function renderApprovals() {
    const pending = (state.approvals || []).slice()
    const editAppr = state.snap && state.snap.editApproval
    if (!pending.length && !editAppr) {
      el.approvalsList.innerHTML = '<div class="empty-state empty-state--compact">No pending approvals. Tier 2–4 requests appear here.</div>'
      return
    }
    const cards = pending.map(a => {
      const tier = Number(a.tier || 2)
      const isT4 = tier >= 4 || Boolean(a.click_only)
      const proof = a.test_proof ? `<span class="badge badge--ok mono">Tests: ${esc(typeof a.test_proof === 'string' ? a.test_proof : 'passed')}</span>` : ''
      return (
        `<div class="approval-card${isT4 ? ' approval-card--tier4' : ''}">` +
        `  <div class="approval-card__head">` +
        `    <span>${isT4 ? '🔒 ' : ''}${esc(a.action || 'Action')} · ${esc(a.summary || '')}</span>` +
        `    <div class="inline-badges">${proof}<span class="badge mono ${isT4 ? 'badge--warn' : 'badge--working'}">Tier ${tier}${isT4 ? ' · Click Only' : ''}</span></div>` +
        `  </div>` +
        (a.detail ? `  <pre class="mono">${esc(a.detail)}</pre>` : '') +
        `  <div class="approval-card__actions">` +
        (isT4 ? `    <span class="lock-note">Voice approval disabled for Tier 4</span>` : '') +
        `    <button type="button" class="btn btn--sm" data-appr-deny="${esc(a.id)}">Deny</button>` +
        `    <button type="button" class="btn btn--primary btn--sm" data-appr-ok="${esc(a.id)}">Approve${isT4 ? ' (Click)' : ''}</button>` +
        `  </div>` +
        `</div>`
      )
    })
    if (editAppr) {
      const isT4 = Number(editAppr.tier || 2) >= 4 || Boolean(editAppr.click_only)
      const diff = `${editAppr.before != null ? '- ' + editAppr.before + '\n' : ''}${editAppr.after != null ? '+ ' + editAppr.after : ''}`.trim()
      cards.unshift(
        `<div class="approval-card${isT4 ? ' approval-card--tier4' : ''}">` +
        `  <div class="approval-card__head">` +
        `    <span>${esc(editAppr.op || 'Edit')} · ${esc(editAppr.path || 'file')}</span>` +
        `    <span class="badge mono ${isT4 ? 'badge--warn' : 'badge--working'}">${editAppr.line ? 'line ' + esc(editAppr.line) : 'diff'}</span>` +
        `  </div>` +
        `  <pre class="mono">${esc(diff || '(proposed edit)')}</pre>` +
        `  <div class="approval-card__actions">` +
        `    <button type="button" class="btn btn--sm" data-edit-deny="1">Deny</button>` +
        `    <button type="button" class="btn btn--primary btn--sm" data-edit-ok="1">Approve edit</button>` +
        `  </div>` +
        `</div>`
      )
    }
    el.approvalsList.innerHTML = cards.join('')
  }

  function renderMissions() {
    const list = state.missions || []
    if (!list.length) {
      el.missionsList.innerHTML = '<div class="empty-state empty-state--compact">No autonomous missions yet. Launch one above or ask hark by voice.</div>'
      return
    }
    el.missionsList.innerHTML = list.map(m => {
      const terminal = ['done', 'failed', 'cancelled'].includes(m.state)
      const badgeCls = m.state === 'done' ? 'badge--ok' : m.state === 'failed' ? 'badge--error' : 'badge--working'
      const steps = (m.steps || []).map(st => {
        const sOk = st.status === 'done' || st.ok === true
        const sErr = st.status === 'failed' || st.status === 'error'
        const mark = sOk ? '✓' : sErr ? '✕' : '•'
        return `<li class="mission-step${sOk ? ' mission-step--done' : sErr ? ' mission-step--err' : ''}"><span>${mark}</span><span>${esc(st.label || st.tool || st.step || JSON.stringify(st))}</span></li>`
      }).join('')
      const touched = Array.isArray(m.files_touched) ? m.files_touched : []
      return (
        `<article class="card mission-card">` +
        `  <div class="card__top">` +
        `    <span class="card__title">${esc(m.goal || m.id)}</span>` +
        `    <span class="badge mono ${badgeCls}">${esc(m.state || 'queued')}</span>` +
        `  </div>` +
        (steps ? `  <ul class="mission-steps">${steps}</ul>` : '') +
        (m.result ? `  <p class="card__desc">${esc(m.result)}</p>` : '') +
        (m.error ? `  <p class="card__desc text-rose">${esc(m.error)}</p>` : '') +
        `  <div class="mission-card__foot">` +
        `    <span class="mono muted-ts">${touched.length ? `${touched.length} file(s) snapshotted` : esc(formatTime(m.updated_at || m.created_at))}</span>` +
        `    <div class="mission-card__actions">` +
        (!terminal ? `<input type="text" class="field-input field-input--sm" placeholder="Steer instruction…" data-steer-input="${esc(m.id)}" /><button type="button" class="btn btn--sm" data-msteer="${esc(m.id)}">Steer</button><button type="button" class="btn btn--sm btn--ghost" data-mcancel="${esc(m.id)}">Cancel</button>` : '') +
        (touched.length ? `<button type="button" class="btn btn--sm btn--warn" data-mrollback="${esc(m.id)}">Undo Entire Mission</button>` : '') +
        `    </div>` +
        `  </div>` +
        `</article>`
      )
    }).join('')
  }

  function renderTimeline() {
    const snap = state.snap || {}
    const rows = []
    for (const ev of (state.progressLog || []).slice().reverse().slice(0, 12)) {
      rows.push({ title: ev.step || ev.kind || 'Progress', detail: ev.detail || '', status: ev.status || 'done', time: formatTime(ev.ts) })
    }
    for (const act of (snap.activity || []).slice().reverse()) {
      rows.push({ title: act.label || act.name || 'Tool', detail: act.detail || act.name || '', status: act.status || 'done', time: formatTime(act.ts) })
    }
    const continuity = (state.status && state.status.continuity) || []
    for (const c of (Array.isArray(continuity) ? continuity : []).slice(0, 5)) {
      rows.push({ title: c.title || 'Call Continuity Digest', detail: c.summary || c.digest || '', status: 'done', time: formatTime(c.ts) || 'digest' })
    }
    const journal = (snap.journal && snap.journal.finished) || []
    for (const item of journal.slice(0, 5)) {
      rows.push({ title: item.title || item.kind || 'Previous call', detail: item.summary || item.detail || '', status: 'done', time: 'journal' })
    }
    if (!rows.length) {
      el.timeline.innerHTML = '<div class="empty-state empty-state--compact">No live tool calls or continuity digests yet.</div>'
      return
    }
    el.timeline.innerHTML = rows.slice(0, 30).map(r => {
      const cls = r.status === 'working' || r.status === 'running' ? 'badge--working' : r.status === 'error' || r.status === 'failed' ? 'badge--error' : 'badge--ok'
      return (
        `<div class="timeline-row">` +
        `  <span class="badge ${cls}">${esc(r.status)}</span>` +
        `  <div class="timeline-row__body"><span class="timeline-row__title">${esc(r.title)}</span><span class="timeline-row__detail">${esc(r.detail)}</span></div>` +
        `  <span class="mono muted-ts">${esc(r.time)}</span>` +
        `</div>`
      )
    }).join('')
  }

  function renderEvolution() {
    const evo = state.evolution || { incidents: [], ledger: [], lessons: [] }
    const promotedFps = new Set((evo.lessons || []).map(l => l.fingerprint).filter(Boolean))
    if (state._evoError) {
      el.incidentsList.innerHTML = '<div class="empty-state empty-state--compact">Could not load evolution data. ' + esc(state._evoError) + ' — incidents/ledger below may be stale or empty. Press Refresh to retry.</div>'
    } else {
    el.incidentsList.innerHTML = (evo.incidents || []).length
      ? evo.incidents.map(inc => {
          const canPromote = (inc.count || 1) >= 2 && inc.fingerprint && !promotedFps.has(inc.fingerprint)
          return (
          `<div class="timeline-row">` +
          `  <span class="badge badge--error mono">×${esc(inc.count || 1)}</span>` +
          `  <div class="timeline-row__body">` +
          `    <span class="timeline-row__title">${esc(inc.tool || 'tool')} · ${esc(inc.kind || 'incident')}</span>` +
          `    <span class="timeline-row__detail">${esc(inc.error || '')}</span>` +
          `  </div>` +
          `  <span class="mono muted-ts">${esc(formatTime(inc.ts))}</span>` +
          (canPromote ? `  <button type="button" class="btn btn--sm btn--ghost" data-evo-promote="${esc(inc.fingerprint)}">Promote to lesson</button>` : '') +
          `</div>`
        )}).join('')
      : '<div class="empty-state empty-state--compact">Zero recorded incidents. Smooth sailing.</div>'
    }

    el.ledgerList.innerHTML = (evo.ledger || []).length
      ? evo.ledger.map(entry => {
          const isPatch = entry.kind === 'code_patch' || entry.tier >= 4
          return (
            `<div class="timeline-row">` +
            `  <span class="badge mono ${isPatch ? 'badge--warn' : 'badge--ok'}">${esc(entry.kind || 'lesson')}</span>` +
            `  <div class="timeline-row__body">` +
            `    <span class="timeline-row__title">${esc(entry.summary || entry.target || entry.id)}</span>` +
            `    <span class="timeline-row__detail">${esc(entry.detail || entry.reason || '')}</span>` +
            `  </div>` +
            `  <span class="mono muted-ts">${esc(formatTime(entry.ts))}</span>` +
            (entry.id ? `  <button type="button" class="btn btn--sm btn--ghost" data-evo-rollback="${esc(entry.id)}">Rollback</button>` : '') +
            `</div>`
          )
        }).join('')
      : '<div class="empty-state empty-state--compact">Evolution Ledger is empty. Learned fixes &amp; Tier 4 patches appear here with 1-click rollback.</div>'
  }

  function render() {
    const snap = state.snap || {}
    const q = snap.toolQueue || { running: false, waiting: [] }
    const activeM = (state.missions || []).filter(m => !['done', 'failed', 'cancelled'].includes(m.state)).length
    const pendingN = (state.approvals || []).length
    el.queueBadge.textContent = pendingN
      ? `${pendingN} approval${pendingN > 1 ? 's' : ''}`
      : activeM ? `${activeM} mission${activeM > 1 ? 's' : ''} active` : (q.running ? 'Tool running' : 'Queue idle')
    el.queueBadge.className = 'badge mono ' + (pendingN ? 'badge--warn' : (activeM || q.running) ? 'badge--working' : '')

    const tab = state.activeActivityTab
    el.subtabs.querySelectorAll('.subtab').forEach(b => b.classList.toggle('subtab--active', b.dataset.atab === tab))
    el.missionsPane.classList.toggle('hidden', tab !== 'missions')
    el.evolutionPane.classList.toggle('hidden', tab !== 'evolution')
    if (tab === 'missions') {
      renderApprovals()
      renderMissions()
      renderTimeline()
    } else {
      renderEvolution()
    }
  }

  // Events
  el.subtabs.addEventListener('click', e => {
    const b = e.target.closest('[data-atab]')
    if (!b) return
    state.activeActivityTab = b.dataset.atab
    render()
  })
  el.refreshBtn.addEventListener('click', () => refresh().then(() => toast('Activity refreshed')))
  el.missionStartBtn.addEventListener('click', async () => {
    const goal = (el.missionInput.value || '').trim()
    if (!goal) return
    el.missionInput.value = ''
    try {
      await api.startMission(goal)
      toast('Mission launched')
      await refresh()
    } catch (err) { toast(err.message || 'Mission start failed') }
  })
  el.missionInput.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); el.missionStartBtn.click() }
  })
  el.approvalsList.addEventListener('click', async e => {
    const okBtn = e.target.closest('[data-appr-ok]')
    const denyBtn = e.target.closest('[data-appr-deny]')
    if (okBtn) return ctx.answerQueueApproval(okBtn.dataset.apprOk, true)
    if (denyBtn) return ctx.answerQueueApproval(denyBtn.dataset.apprDeny, false)
    if (e.target.closest('[data-edit-ok]')) return ctx.engine.answerEdit('approve', 'ui_click')
    if (e.target.closest('[data-edit-deny]')) return ctx.engine.answerEdit('deny', 'ui_click')
  })
  el.missionsList.addEventListener('click', async e => {
    const steerBtn = e.target.closest('[data-msteer]')
    if (steerBtn) {
      const id = steerBtn.dataset.msteer
      const inp = el.missionsList.querySelector(`[data-steer-input="${CSS.escape(id)}"]`)
      const text = inp ? inp.value.trim() : ''
      if (!text) return toast('Enter steering instruction')
      try { await api.steerMission(id, text); toast('Steered'); await refresh() }
      catch (err) { toast(err.message || 'Steer failed') }
      return
    }
    const cancelBtn = e.target.closest('[data-mcancel]')
    if (cancelBtn) {
      try { await api.cancelMission(cancelBtn.dataset.mcancel); toast('Mission cancelled'); await refresh() }
      catch (err) { toast(err.message || 'Cancel failed') }
      return
    }
    const rbBtn = e.target.closest('[data-mrollback]')
    if (rbBtn) {
      try { await api.rollbackMission(rbBtn.dataset.mrollback); toast('Rolled back mission files'); await refresh() }
      catch (err) { toast(err.message || 'Rollback failed') }
    }
  })
  el.evolutionPane.addEventListener('click', async e => {
    const pm = e.target.closest('[data-evo-promote]')
    if (pm) {
      try { await api.evolutionPromote(pm.dataset.evoPromote); toast('Incident promoted to lesson'); await refresh() }
      catch (err) { toast(err.message || 'Promote failed') }
      return
    }
    const rb = e.target.closest('[data-evo-rollback]')
    if (!rb) return
    try { await api.evolutionRollback(rb.dataset.evoRollback); toast('Evolution entry rolled back'); await refresh() }
    catch (err) { toast(err.message || 'Rollback failed') }
  })

  return { render, refresh }
}
