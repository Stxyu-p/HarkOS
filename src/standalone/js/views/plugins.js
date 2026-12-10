/* hark v3 — View 4: Plugins (4-stat Health Banner, Trinity Cards, MCP Manager, Core Capabilities) */

import { api } from '../api.js'
import { esc, state, toast } from '../state.js'

const TRINITY_META = [
  {
    key: 'memcore',
    settingKey: 'trinity_memcore',
    title: 'MemCore',
    desc: 'Governed bitemporal memory with Thai phonetic alias expansion and pre-tool lesson recall.',
    tag: 'memcore'
  },
  {
    key: 'skill_proof',
    settingKey: 'trinity_skill_proof',
    title: 'Skill Proof',
    desc: 'Deterministic playbook routing and evolution queue digest for autonomous missions.',
    tag: 'skill-proof'
  },
  {
    key: 'trimtok',
    settingKey: 'trinity_trimtok',
    title: 'Trimtok',
    desc: 'Fail-open deterministic context compressor preserving fault polarity on noisy tool output.',
    tag: 'trimtok'
  }
]

const CORE_CAPABILITIES = [
  {
    id: 'desktop',
    title: 'Desktop & Media',
    settingKey: 'desktop_tools',
    desc: 'Pure Win32 hands, app launcher, media controls, and Co-Pilot human mouse override.',
    tags: ['act', 'desktop_open', 'media']
  },
  {
    id: 'vision',
    title: 'Smart Adaptive Vision',
    settingKey: 'screen_look',
    desc: 'Zero-pixel window tracking, UI Automation, perceptual dHash diff, and 3 smart crop modes.',
    tags: ['screen', 'look', 'cursor-crop']
  },
  {
    id: 'files',
    title: 'Multi-Root Files & Shell',
    settingKey: 'file_tools',
    desc: 'Read/search across home/workspace incl. .docx/.pdf, plus guarded Tier 2–4 edits & CLI.',
    tags: ['files', 'shell', 'undo']
  },
  {
    id: 'web',
    title: 'Web Search & Quick Facts',
    settingKey: 'google_search',
    desc: 'Grounded web Q&A with pool-wide 429 cooldown protection and live progress events.',
    tags: ['ask_web']
  },
  {
    id: 'reader',
    title: 'Universal Reader & TTS',
    settingKey: 'desktop_tools',
    desc: 'Read novels, docs, web pages, or clipboard aloud with bookmarks and edge-tts offload.',
    tags: ['read_aloud', 'edge-tts']
  },
  {
    id: 'mcp',
    title: 'Local MCP Bridge',
    settingKey: 'mcp_tools',
    desc: 'Connect local stdio JSON-RPC 2.0 MCP servers configured in your HARK user data folder (mcp.json).',
    tags: ['local_mcp']
  },
  {
    id: 'memory',
    title: 'Memory & Call Continuity',
    settingKey: 'call_journal',
    desc: 'Carry context and structured call digests seamlessly across voice sessions.',
    tags: ['recall_memory', 'remember']
  },
  {
    id: 'timers',
    title: 'Local Desktop Timers',
    settingKey: 'desktop_tools',
    desc: 'Countdown reminders running locally with zero external dependencies.',
    tags: ['set_timer']
  }
]

export function createPluginsView(ctx) {
  const $ = id => document.getElementById(id)
  const el = {
    refreshBtn: $('refreshToolsBtn'),
    statBrain: $('poolMode'),
    statPool: $('poolKeys'),
    statTrinity: $('poolModel'),
    statMcp: $('poolMemory'),
    trinityGrid: $('trinityGrid'),
    mcpName: $('mcpAddName'),
    mcpCmd: $('mcpAddCmd'),
    mcpArgs: $('mcpAddArgs'),
    mcpEnv: $('mcpAddEnv'),
    mcpAddBtn: $('mcpAddBtn'),
    mcpList: $('mcpList'),
    modelRegistryList: $('modelRegistryList'),
    toolsGrid: $('toolsGrid'),
    forgeFilterBar: $('forgeFilterBar'),
    forgeWatchName: $('forgeWatchName'),
    forgeWatchBtn: $('forgeWatchBtn'),
    forgeGrid: $('forgeGrid')
  }

  let expandedMcp = new Set()
  let forgeFilter = ''
  let forgeData = { items: [], watcher: { watching: false, step_count: 0 } }

  async function refresh() {
    try {
      const [tr, mcp, reg, fg] = await Promise.all([
        api.trinity().catch(() => null),
        api.mcpList().catch(() => null),
        api.modelsRegistry().catch(() => null),
        api.forgeList().catch(() => null)
      ])
      if (tr) state.trinity = tr.plugins || tr
      if (mcp) state.mcpServers = Array.isArray(mcp) ? mcp : (mcp.servers || mcp.items || [])
      if (reg) state.modelRegistry = reg
      if (fg && Array.isArray(fg.items)) forgeData = fg
    } catch {}
    render()
  }

  function renderHealthBanner() {
    const st = state.status || {}
    const s = st.settings || {}
    const brain = st.brain || {}
    const brainLabel = brain.active_label || brain.model || s.brain_model || (s.brain_mode || 'auto')
    el.statBrain.textContent = brainLabel
    el.statBrain.title = brainLabel

    const pool = st.pool || {}
    const total = Number(pool.keys || 0)
    const avail = Number(pool.available != null ? pool.available : total)
    el.statPool.textContent = total > 0 ? `${avail}/${total} ready` : (st.configured ? '1 key' : 'No key')
    el.statPool.title = el.statPool.textContent

    const tr = state.trinity || (st.trinity && (st.trinity.plugins || st.trinity)) || {}
    const trKeys = ['memcore', 'skill_proof', 'trimtok']
    const trActive = trKeys.filter(k => tr[k] && tr[k].enabled).length
    const trAvail = trKeys.filter(k => tr[k] && tr[k].available).length
    el.statTrinity.textContent = `${trActive}/${trAvail || 3} active`

    const servers = state.mcpServers || []
    el.statMcp.textContent = `${servers.length} server${servers.length === 1 ? '' : 's'}`
  }

  function renderTrinity() {
    const st = state.status || {}
    const s = st.settings || {}
    const tr = state.trinity || (st.trinity && (st.trinity.plugins || st.trinity)) || {}

    el.trinityGrid.innerHTML = TRINITY_META.map(meta => {
      const info = tr[meta.key] || {}
      const avail = Boolean(info.available)
      const on = s[meta.settingKey] !== false
      const saved = info.saved_tokens || info.tokens_saved || 0
      const statBadge = meta.key === 'trimtok' && saved
        ? `<span class="tag mono">${Number(saved).toLocaleString()} tok saved</span>`
        : `<span class="tag mono">${avail ? 'detected' : 'not installed'}</span>`
      return (
        `<article class="card">` +
        `  <div class="card__top">` +
        `    <span class="card__title"><span class="status-dot ${avail && on ? 'status-dot--live' : ''}"></span>${esc(meta.title)}</span>` +
        `    <input type="checkbox" class="switch" data-trinity-key="${esc(meta.settingKey)}" aria-label="Toggle ${esc(meta.title)}"${on ? ' checked' : ''} />` +
        `  </div>` +
        `  <p class="card__desc">${esc(meta.desc)}</p>` +
        `  <div class="card__tags"><span class="tag mono">${esc(meta.tag)}</span>${statBadge}</div>` +
        `</article>`
      )
    }).join('')
  }

  function renderMcp() {
    const servers = state.mcpServers || []
    if (!servers.length) {
      el.mcpList.innerHTML = '<div class="empty-state empty-state--compact">No MCP servers configured yet. Add a stdio command or a remote https://…/mcp url above (saved to mcp.json in your HARK user data folder).</div>'
      return
    }
    el.mcpList.innerHTML = servers.map(srv => {
      const name = srv.name || srv.id || 'unnamed'
      const remote = Boolean(String(srv.url || '').trim())
      const detail = remote
        ? `HTTP ${srv.url}${srv.auth ? ` · ${srv.auth}` : ''}`
        : [srv.command || '', ...(Array.isArray(srv.args) ? srv.args : [])].filter(Boolean).join(' ') || 'stdio server'
      const tools = Array.isArray(srv.tools) ? srv.tools : []
      const open = expandedMcp.has(name)
      const enabled = srv.enabled !== false
      return (
        `<div class="mcp-item">` +
        `  <div class="mcp-item__row">` +
        `    <div class="timeline-row__body">` +
        `      <span class="timeline-row__title"><span class="status-dot ${enabled ? 'status-dot--live' : ''}"></span> ${esc(name)}</span>` +
        `      <span class="timeline-row__detail mono">${esc(detail)}</span>` +
        `    </div>` +
        `    <div class="mcp-item__actions">` +
        (remote && String(srv.auth || '').toLowerCase() === 'oauth'
          ? `      <button type="button" class="btn btn--sm btn--ghost" data-mcp-auth="${esc(name)}">Authorize</button>` +
            `      <button type="button" class="btn btn--sm btn--ghost" data-mcp-revoke="${esc(name)}">Revoke</button>`
          : '') +
        `      <button type="button" class="btn btn--sm btn--ghost" data-mcp-toggle="${esc(name)}" data-mcp-on="${enabled ? '0' : '1'}">${enabled ? 'Turn off' : 'Turn on'}</button>` +
        `      <button type="button" class="btn btn--sm btn--ghost" data-mcp-inspect="${esc(name)}">${open ? 'Hide tools' : `Inspect (${tools.length})`}</button>` +
        `      <button type="button" class="btn btn--sm btn--ghost" data-mcp-del="${esc(name)}">Remove</button>` +
        `    </div>` +
        `  </div>` +
        (open
          ? `<div class="mcp-item__tools">${tools.length ? tools.map(t => `<span class="tag mono">${esc(typeof t === 'string' ? t : (t.name || ''))}</span>`).join('') : '<span class="setting-row__hint">No tool list reported yet (server starts on demand).</span>'}</div>`
          : '') +
        `</div>`
      )
    }).join('')
  }

  function renderCapabilities() {
    const s = (state.status && state.status.settings) || {}
    el.toolsGrid.innerHTML = CORE_CAPABILITIES.map(card => {
      const on = card.settingKey === 'screen_look' ? s[card.settingKey] === true : s[card.settingKey] !== false
      return (
        `<article class="card">` +
        `  <div class="card__top">` +
        `    <span class="card__title">${esc(card.title)}</span>` +
        `    <input type="checkbox" class="switch" data-tool-key="${esc(card.settingKey)}" aria-label="Toggle ${esc(card.title)}"${on ? ' checked' : ''} />` +
        `  </div>` +
        `  <p class="card__desc">${esc(card.desc)}</p>` +
        `  <div class="card__tags">${card.tags.map(t => `<span class="tag mono">${esc(t)}</span>`).join('')}</div>` +
        `</article>`
      )
    }).join('')
  }

  function renderModelRegistry() {
    if (!el.modelRegistryList) return
    const reg = state.modelRegistry
    if (!reg || !Array.isArray(reg.models)) {
      el.modelRegistryList.innerHTML = '<div class="empty-state empty-state--compact">Loading model registry…</div>'
      return
    }
    const pool = Number(reg.pool_size || 1)
    el.modelRegistryList.innerHTML = reg.models.map(m => {
      const u = m.usage_today || {}
      const rpdLabel = m.unlimited_rpd ? 'Unlimited RPD' : `${Number(m.effective_rpd || 0).toLocaleString()} RPD (${pool} keys)`
      const tpmLabel = m.effective_tpm ? `${Math.round(m.effective_tpm / 1000).toLocaleString()}K TPM` : ''
      const subs = (m.subsystems || []).map(s => `<span class="tag mono">${esc(s)}</span>`).join('')
      const callsLabel = `${u.calls || 0} calls${u.rate_limited ? ` · ${u.rate_limited} 429` : ''}`
      return (
        `<div class="timeline-row">` +
        `  <span class="badge mono ${m.api === 'live' ? 'badge--ok' : ''}">${esc(m.api)}</span>` +
        `  <div class="timeline-row__body">` +
        `    <span class="timeline-row__title">${esc(m.display_name)} <span class="mono muted-ts">${esc(m.id)}</span></span>` +
        `    <span class="timeline-row__detail">${esc(rpdLabel)}${tpmLabel ? ` · ${esc(tpmLabel)}` : ''} · Today: ${esc(callsLabel)}</span>` +
        (subs ? `<div class="tool-card__tags" style="margin-top:4px">${subs}</div>` : '') +
        `  </div>` +
        `</div>`
      )
    }).join('')
  }

  function renderForge() {
    if (!el.forgeGrid) return
    const watcher = forgeData.watcher || {}
    if (el.forgeWatchBtn) {
      el.forgeWatchBtn.textContent = watcher.watching
        ? `Stop Watch (${watcher.step_count || 0})`
        : 'Watch & Learn'
      el.forgeWatchBtn.classList.toggle('btn--live', Boolean(watcher.watching))
      el.forgeWatchBtn.classList.toggle('btn--primary', !watcher.watching)
    }
    const items = (forgeData.items || []).filter(it => !forgeFilter || it.kind === forgeFilter)
    if (!items.length) {
      el.forgeGrid.innerHTML = '<div class="empty-state empty-state--compact">No Forge items in this category yet.</div>'
      return
    }
    el.forgeGrid.innerHTML = items.map(it => {
      const h = it.health || {}
      const pct = Math.round(Number(h.success_rate != null ? h.success_rate : 1) * 100)
      const runs = Number(h.runs || 0)
      const ver = Number(it.version || 1)
      const trigs = (it.triggers || []).slice(0, 3).map(x => `<span class="tag">${esc(x)}</span>`).join('')
      const rbBtn = ver > 1 ? `<button type="button" class="btn btn--sm btn--ghost" data-forge-rb="${esc(it.id)}">Rollback</button>` : ''
      const delBtn = !it.builtin ? `<button type="button" class="btn btn--sm btn--ghost" data-forge-del="${esc(it.id)}">Prune</button>` : ''
      return (
        `<article class="card">` +
        `  <div class="card__top">` +
        `    <span class="card__title">${esc(it.name || it.id)}</span>` +
        `    <span class="badge mono">${esc(it.kind)} · v${ver}</span>` +
        `  </div>` +
        `  <p class="card__desc">${esc(it.description || '')}</p>` +
        `  <div class="card__tags"><span class="tag mono">${pct}% · ${runs} runs</span>${trigs}</div>` +
        `  <div class="inline-badges" style="margin-top:8px">` +
        `    <button type="button" class="btn btn--sm btn--primary" data-forge-run="${esc(it.id)}">${it.kind === 'widget' ? 'Preview' : 'Run'}</button>` +
        `    ${rbBtn}${delBtn}` +
        `  </div>` +
        `</article>`
      )
    }).join('')
  }

  function render() {
    renderHealthBanner()
    renderForge()
    renderTrinity()
    renderMcp()
    renderModelRegistry()
    renderCapabilities()
  }

  // Events
  el.refreshBtn.addEventListener('click', async () => {
    await ctx.loadStatus()
    await refresh()
    toast('Plugins & Pool refreshed')
  })

  el.trinityGrid.addEventListener('change', e => {
    const sw = e.target.closest('input[data-trinity-key]')
    if (!sw) return
    ctx.saveSettings({ [sw.dataset.trinityKey]: sw.checked }, `${sw.dataset.trinityKey} ${sw.checked ? 'enabled' : 'disabled'}`)
      .then(() => refresh())
  })

  el.toolsGrid.addEventListener('change', e => {
    const sw = e.target.closest('input[data-tool-key]')
    if (!sw) return
    ctx.saveSettings({ [sw.dataset.toolKey]: sw.checked }, `${sw.dataset.toolKey} ${sw.checked ? 'enabled' : 'disabled'}`)
  })

  function splitQuotedArgs(raw) {
    const out = []
    const re = /"([^"]*)"|'([^']*)'|(\S+)/g
    let m
    while ((m = re.exec(raw)) !== null) out.push(m[1] ?? m[2] ?? m[3])
    return out
  }

  function parseEnvPairs(raw) {
    const env = {}
    const txt = String(raw || '').trim()
    if (!txt) return env
    if (txt.startsWith('{')) {
      const obj = JSON.parse(txt)
      if (obj && typeof obj === 'object') {
        for (const [k, v] of Object.entries(obj)) {
          if (String(k).trim()) env[String(k).trim()] = String(v ?? '')
        }
      }
      return env
    }
    for (const part of txt.split(/[\n,]+/)) {
      const idx = part.indexOf('=')
      if (idx <= 0) continue
      const k = part.slice(0, idx).trim()
      const v = part.slice(idx + 1).trim()
      if (k) env[k] = v
    }
    return env
  }

  el.mcpAddBtn.addEventListener('click', async () => {
    const name = (el.mcpName.value || '').trim()
    const command = (el.mcpCmd.value || '').trim()
    const argsRaw = (el.mcpArgs.value || '').trim()
    const envRaw = el.mcpEnv ? (el.mcpEnv.value || '').trim() : ''
    // A url instead of a command adds a remote streamable-HTTP server.
    const remoteUrl = /^https?:\/\//i.test(command)
    if (!name || !command) return toast('Server name and a command or url are required')
    const args = !remoteUrl && argsRaw ? splitQuotedArgs(argsRaw) : []
    let env = {}
    try { env = parseEnvPairs(envRaw) } catch { return toast('Invalid env format (use KEY=$ENV_VAR or JSON)') }
    try {
      const payload = remoteUrl ? { name, url: command } : { name, command, args, env }
      await api.mcpAdd(payload)
      el.mcpName.value = ''
      el.mcpCmd.value = ''
      el.mcpArgs.value = ''
      if (el.mcpEnv) el.mcpEnv.value = ''
      toast(`Added MCP server "${name}" (${remoteUrl ? 'remote' : 'stdio'})`)
      await refresh()
    } catch (err) { toast(err.message || 'Add MCP server failed') }
  })

  el.mcpList.addEventListener('click', async e => {
    const authBtn = e.target.closest('[data-mcp-auth]')
    if (authBtn) {
      const name = authBtn.dataset.mcpAuth
      try {
        await api.mcpAuthorize(name)
        toast(`Authorizing "${name}" — finish in the browser tab that just opened`)
        for (let i = 0; i < 40; i += 1) {
          await new Promise(r => setTimeout(r, 1500))
          const st = await api.mcpAuth(name).catch(() => null)
          if (!st) continue
          if (st.state === 'authorized') { toast(`"${name}" authorized`); break }
          if (st.state === 'failed') { toast(st.error || 'Authorization failed'); break }
        }
        await refresh()
      } catch (err) { toast(err.message || 'Could not start authorization') }
      return
    }
    const revokeBtn = e.target.closest('[data-mcp-revoke]')
    if (revokeBtn) {
      const name = revokeBtn.dataset.mcpRevoke
      try {
        await api.mcpRevoke(name)
        toast(`Revoked access for "${name}"`)
        await refresh()
      } catch (err) { toast(err.message || 'Could not revoke') }
      return
    }
    const toggle = e.target.closest('[data-mcp-toggle]')
    if (toggle) {
      const name = toggle.dataset.mcpToggle
      const enabled = toggle.dataset.mcpOn === '1'
      try {
        await api.mcpEnable(name, enabled)
        toast(`${enabled ? 'Turned on' : 'Turned off'} MCP server "${name}"`)
        await refresh()
      } catch (err) { toast(err.message || 'Could not change the server') }
      return
    }
    const insp = e.target.closest('[data-mcp-inspect]')
    if (insp) {
      const name = insp.dataset.mcpInspect
      if (expandedMcp.has(name)) {
        expandedMcp.delete(name)
        renderMcp()
        return
      }
      expandedMcp.add(name)
      renderMcp()
      const srv = (state.mcpServers || []).find(s => (s.name || s.id) === name)
      if (srv && srv.enabled !== false && (!Array.isArray(srv.tools) || !srv.tools.length)) {
        try {
          const info = await api.mcpInspect(name)
          if (info && Array.isArray(info.tools)) {
            srv.tools = info.tools
            renderMcp()
          }
        } catch (err) { toast(err.message || `Inspect "${name}" failed`) }
      }
      return
    }
    const del = e.target.closest('[data-mcp-del]')
    if (del) {
      const name = del.dataset.mcpDel
      try {
        await api.mcpDelete(name)
        expandedMcp.delete(name)
        toast(`Removed MCP server "${name}"`)
        await refresh()
      } catch (err) { toast(err.message || 'Remove failed') }
    }
  })

  if (el.forgeFilterBar) {
    el.forgeFilterBar.addEventListener('click', e => {
      const btn = e.target.closest('[data-forge-filter]')
      if (!btn) return
      forgeFilter = btn.dataset.forgeFilter || ''
      el.forgeFilterBar.querySelectorAll('[data-forge-filter]').forEach(b => {
        b.classList.toggle('mode-pill--active', (b.dataset.forgeFilter || '') === forgeFilter)
      })
      renderForge()
    })
  }

  if (el.forgeWatchBtn) {
    el.forgeWatchBtn.addEventListener('click', async () => {
      const watching = Boolean(forgeData.watcher && forgeData.watcher.watching)
      try {
        if (watching) {
          const out = await api.forgeWatch({ action: 'stop' })
          toast(out.ok ? `Saved routine (${out.captured_steps || 0} steps)` : (out.error || 'Watch stopped'))
        } else {
          const name = (el.forgeWatchName && el.forgeWatchName.value.trim()) || 'custom_routine'
          await api.forgeWatch({ action: 'start', name, trigger: name })
          toast(`Watch & Learn started: ${name}`)
        }
        await refresh()
      } catch (err) { toast(err.message || 'Watch & Learn failed') }
    })
  }

  if (el.forgeGrid) {
    el.forgeGrid.addEventListener('click', async e => {
      const runBtn = e.target.closest('[data-forge-run]')
      if (runBtn) {
        const id = runBtn.dataset.forgeRun
        try {
          const out = await api.forgeRun({ id })
          toast(out.error ? out.error : (out.summary || `Ran ${id}`))
          if (out.status === 'rendered') ctx.switchView('studio')
          await refresh()
        } catch (err) { toast(err.message || 'Forge run failed') }
        return
      }
      const rbBtn = e.target.closest('[data-forge-rb]')
      if (rbBtn) {
        const id = rbBtn.dataset.forgeRb
        try { await api.forgeRollback(id); toast(`Rolled back ${id}`); await refresh() }
        catch (err) { toast(err.message || 'Rollback failed') }
        return
      }
      const delBtn = e.target.closest('[data-forge-del]')
      if (delBtn) {
        const id = delBtn.dataset.forgeDel
        try { await api.forgeDelete(id); toast(`Pruned ${id}`); await refresh() }
        catch (err) { toast(err.message || 'Prune failed') }
      }
    })
  }

  return { render, refresh }
}
