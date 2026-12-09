/* hark Wave 2 — Sandboxed Visual Widget Pop-Out Card (zero <script>, strict CSP iframe) */

import { esc, toast } from './state.js'

export function createWidgetCard() {
  const root = document.getElementById('studioWidgetCard')
  let current = null
  let expanded = false

  function hide() {
    current = null
    expanded = false
    if (!root) return
    root.classList.add('hidden')
    root.innerHTML = ''
  }

  function render() {
    if (!root) return
    if (!current || !current.html) {
      root.classList.add('hidden')
      root.innerHTML = ''
      return
    }
    root.classList.remove('hidden')
    root.classList.toggle('widget-card--expanded', expanded)
    const title = String(current.title || current.widget_id || 'Visual Card')
    const kind = String(current.widget_id || 'widget')
    root.innerHTML =
      `<div class="widget-card__head">` +
      `  <div class="widget-card__title-wrap">` +
      `    <span class="badge mono">${esc(kind)}</span>` +
      `    <span class="widget-card__title">${esc(title)}</span>` +
      `  </div>` +
      `  <div class="widget-card__actions">` +
      `    <button type="button" class="btn btn--sm btn--ghost" data-wcard="copy">JSON</button>` +
      `    <button type="button" class="btn btn--sm btn--ghost" data-wcard="expand">${expanded ? 'Compact' : 'Expand'}</button>` +
      `    <button type="button" class="btn btn--sm btn--ghost" data-wcard="close" aria-label="Close widget">✕</button>` +
      `  </div>` +
      `</div>` +
      `<iframe class="widget-card__frame" sandbox="" referrerpolicy="no-referrer" title="${esc(title)}"></iframe>`
    const frame = root.querySelector('iframe.widget-card__frame')
    if (frame) {
      frame.srcdoc = String(current.html)
    }
  }

  function show(meta) {
    if (!meta || !meta.html) return
    current = {
      widget_id: String(meta.widget_id || 'widget'),
      title: String(meta.title || meta.widget_id || 'Visual Card'),
      html: String(meta.html),
      data: meta.data || null
    }
    render()
  }

  if (root) {
    root.addEventListener('click', async e => {
      const btn = e.target.closest('[data-wcard]')
      if (!btn) return
      const act = btn.dataset.wcard
      if (act === 'close') return hide()
      if (act === 'expand') {
        expanded = !expanded
        // Toggle in place: a full render() rebuilds the iframe and reloads the widget.
        if (root) {
          root.classList.toggle('widget-card--expanded', expanded)
          const label = root.querySelector('[data-wcard="expand"]')
          if (label) label.textContent = expanded ? 'Compact' : 'Expand'
        }
        return
      }
      if (act === 'copy' && current) {
        try {
          await navigator.clipboard.writeText(JSON.stringify(current.data || {}, null, 2))
          toast('Copied widget data JSON')
        } catch {
          toast('Clipboard copy unavailable')
        }
      }
    })
  }

  return { show, hide, render }
}
