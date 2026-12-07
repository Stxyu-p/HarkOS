/* hark Wave 1 — Unified Compact Floating Approval Mini-Pill (follows across every view) */

import { esc, state } from './state.js'
import { t } from './i18n.js'

function pickActiveApproval(snap) {
  const list = state.approvals || []
  const t4 = list.find(a => Number(a.tier) >= 4 || a.click_only)
  if (t4) return { source: 'queue', item: t4, more: Math.max(0, list.length - 1) }
  if (list.length) return { source: 'queue', item: list[0], more: Math.max(0, list.length - 1) }
  const edit = snap && snap.editApproval
  if (edit) return { source: 'engine', item: edit, more: 0 }
  return null
}

function summarizeItem(source, item) {
  if (source === 'queue') {
    const summary = String(item.summary || '').trim()
    const action = String(item.action || 'action').trim()
    return summary || action
  }
  const op = String(item.op || 'Edit').trim()
  const path = String(item.path || 'file').trim()
  const line = item.line ? `:${item.line}` : ''
  return `${op} ${path}${line}`
}

function detailOf(source, item) {
  if (source === 'queue') return String(item.detail || '').trim()
  const before = item.before != null ? `- ${item.before}\n` : ''
  const after = item.after != null ? `+ ${item.after}` : ''
  return `${before}${after}`.trim()
}

export function createApprovalPill(ctx) {
  const root = document.getElementById('approvalMiniPill')
  let expandedId = ''

  function render(snap) {
    if (!root) return
    const active = pickActiveApproval(snap || state.snap)
    root.classList.toggle('hidden', !active)
    if (!active) {
      expandedId = ''
      root.innerHTML = ''
      return
    }
    const { source, item, more } = active
    const tier = Number(item.tier || 2)
    const clickOnly = Boolean(item.click_only || tier >= 4)
    const itemId = source === 'queue' ? String(item.id || '') : String(item.id || 'edit')
    const isExpanded = expandedId === itemId
    const title = summarizeItem(source, item)
    const detail = detailOf(source, item)
    const hint = clickOnly ? t('tier4_click_only') : t('approve_voice_hint')
    const scopeKey = item.payload && typeof item.payload.scope_key === 'string' ? item.payload.scope_key.trim() : ''
    const allowScopeBtn = (!clickOnly && source === 'queue' && scopeKey)
      ? `<button type="button" class="btn btn--sm btn--ghost" data-pill-act="scope" title="${esc(scopeKey)}">${esc(t('approve_scope'))}</button>`
      : ''
    const detailBtn = detail
      ? `<button type="button" class="approval-pill__toggle" data-pill-act="toggle">${esc(isExpanded ? t('approve_hide_details') : t('approve_details'))}</button>`
      : ''
    const moreBadge = more > 0 ? `<span class="badge mono">${esc(t('approval_more', { n: more }))}</span>` : ''

    root.className = `approval-pill${clickOnly ? ' approval-pill--tier4' : ''}`
    root.dataset.source = source
    root.dataset.id = itemId
    root.innerHTML =
      `<div class="approval-pill__head">` +
      `  <span class="badge mono ${clickOnly ? 'badge--warn' : 'badge--working'}">T${tier}</span>` +
      `  <span class="approval-pill__title" title="${esc(title)}">${esc(title)}</span>` +
      `  ${moreBadge}` +
      `</div>` +
      `<div class="approval-pill__meta">` +
      `  <span class="approval-pill__hint">${esc(hint)}</span>` +
      `  ${detailBtn}` +
      `</div>` +
      (detail && isExpanded ? `<pre class="approval-pill__diff mono">${esc(detail)}</pre>` : '') +
      `<div class="approval-pill__actions">` +
      `  <button type="button" class="btn btn--sm btn--ghost" data-pill-act="deny">${esc(t('approve_deny'))}</button>` +
      `  ${allowScopeBtn}` +
      `  <button type="button" class="btn btn--sm btn--primary" data-pill-act="confirm">${esc(t('approve_confirm'))}</button>` +
      `</div>`
  }

  if (root) {
    root.addEventListener('click', e => {
      const btn = e.target.closest('[data-pill-act]')
      if (!btn) return
      const act = btn.dataset.pillAct
      const source = root.dataset.source
      const id = root.dataset.id
      if (act === 'toggle') {
        expandedId = expandedId === id ? '' : id
        render(state.snap)
        return
      }
      if (source === 'queue' && id) {
        if (act === 'confirm') ctx.answerQueueApproval(id, true, { scopeGrant: false })
        else if (act === 'scope') ctx.answerQueueApproval(id, true, { scopeGrant: true })
        else if (act === 'deny') ctx.answerQueueApproval(id, false, { scopeGrant: false })
      } else {
        ctx.engine.answerEdit(act === 'confirm' ? 'approve' : 'deny', 'ui_click')
      }
    })
  }

  return { render }
}
