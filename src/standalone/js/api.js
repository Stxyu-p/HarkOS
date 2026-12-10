/* hark v3 — REST helper + SSE /stream subscriber with clean polling fallback */

export const API_BASE = '/api/plugins/hark'

let _refreshUiSessionPromise = null

async function refreshUiSessionToken() {
  if (typeof fetch !== 'function') return ''
  if (_refreshUiSessionPromise) return _refreshUiSessionPromise
  _refreshUiSessionPromise = (async () => {
    try {
      const res = await fetch('/', { cache: 'no-store' })
      if (!res.ok) return ''
      const html = await res.text()
      const match = /<meta\s+name="hark-ui-token"\s+content="([^"]+)"/i.exec(html)
      const token = (match && match[1]) || ''
      if (token && typeof document !== 'undefined') {
        let meta = document.querySelector('meta[name="hark-ui-token"]')
        if (!meta && document.head && document.createElement) {
          meta = document.createElement('meta')
          meta.setAttribute('name', 'hark-ui-token')
          document.head.appendChild(meta)
        }
        if (meta) {
          if (typeof meta.setAttribute === 'function') meta.setAttribute('content', token)
          meta.content = token
        }
      }
      return token
    } catch {
      return ''
    } finally {
      _refreshUiSessionPromise = null
    }
  })()
  return _refreshUiSessionPromise
}

export async function rest(path, init, _retried = false) {
  const opts = Object.assign({ method: 'GET', headers: {} }, init || {})
  opts.headers = Object.assign({}, opts.headers || {})
  const method = String(opts.method || 'GET').toUpperCase()
  const isWrite = !['GET', 'HEAD', 'OPTIONS'].includes(method)
  if (isWrite && typeof document !== 'undefined') {
    const meta = document.querySelector('meta[name="hark-ui-token"]')
    if (meta && meta.content) opts.headers['X-Hark-UI-Token'] = meta.content
  }
  if (opts.body && typeof opts.body !== 'string') {
    opts.headers['Content-Type'] = 'application/json'
    opts.body = JSON.stringify(opts.body)
  }
  const res = await fetch(API_BASE + path, opts)
  const text = await res.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : {}
  } catch {
    data = { detail: text }
  }
  if (!res.ok) {
    const detail = String((data && (data.detail || data.error)) || '')
    if (
      res.status === 403
      && !_retried
      && isWrite
      && detail.includes('A verified HARK UI session is required')
    ) {
      const refreshed = await refreshUiSessionToken()
      if (refreshed) return rest(path, init, true)
    }
    const err = new Error(detail || `HTTP ${res.status}`)
    err.status = res.status
    err.data = data
    throw err
  }
  return data
}

export const api = {
  status: () => rest('/status'),
  models: () => rest('/models'),
  modelsRegistry: () => rest('/models/registry'),
  saveSettings: patch => rest('/settings', { method: 'POST', body: patch }),
  ambient: () => rest('/ambient'),
  approvals: () => rest('/approvals'),
  answerApproval: async (id, approve, { scopeGrant = false, source = 'ui_click' } = {}) => {
    let approval_proof
    if (source === 'ui_click') {
      const issued = await rest('/approvals/' + encodeURIComponent(id) + '/proof', {
        method: 'POST', headers: { 'X-Hark-UI-Action': 'click' }, body: { approve: Boolean(approve) }
      })
      approval_proof = issued.approval_proof
    }
    return rest('/approvals/answer', {
      method: 'POST',
      body: { id, approve: Boolean(approve), scope_grant: Boolean(scopeGrant), source, approval_proof }
    })
  },
  clearApprovalScopes: () => rest('/approvals/scopes/clear', { method: 'POST' }),
  missions: () => rest('/missions'),
  startMission: goal => rest('/missions', { method: 'POST', body: { goal } }),
  steerMission: (id, instruction) =>
    rest(`/missions/${encodeURIComponent(id)}/steer`, { method: 'POST', body: { instruction } }),
  cancelMission: id => rest(`/missions/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
  rollbackMission: id => rest(`/missions/${encodeURIComponent(id)}/rollback`, { method: 'POST' }),
  testBrain: cfg => rest('/brain/test', { method: 'POST', body: cfg }),
  trinity: () => rest('/trinity'),
  mcpList: () => rest('/mcp'),
  mcpInspect: name => rest('/mcp?inspect=' + encodeURIComponent(name)),
  mcpAdd: payload => rest('/mcp', { method: 'POST', body: payload }),
  mcpEnable: (name, enabled) => rest(`/mcp/${encodeURIComponent(name)}/enable`, { method: 'POST', body: { enabled: Boolean(enabled) } }),
  mcpAuthorize: name => rest(`/mcp/${encodeURIComponent(name)}/authorize`, { method: 'POST' }),
  mcpAuth: name => rest(`/mcp/${encodeURIComponent(name)}/auth`),
  mcpRevoke: name => rest(`/mcp/${encodeURIComponent(name)}/revoke`, { method: 'POST' }),
  mcpDelete: name => rest(`/mcp/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  evolution: () => rest('/evolution'),
  evolutionRollback: entryId =>
    rest(`/evolution/rollback/${encodeURIComponent(entryId)}`, { method: 'POST' }),
  evolutionPromote: fingerprint =>
    rest(`/evolution/promote/${encodeURIComponent(fingerprint)}`, { method: 'POST' }),
  dictateStatus: () => rest('/dictate/status'),
  dictateToggle: mode => rest('/dictate/toggle', { method: 'POST', body: { mode } }),
  dictateTranscribe: (audio_b64, mime, mode) =>
    rest('/dictate/transcribe', { method: 'POST', body: { audio_b64, mime, mode } }),
  dictateHistory: (q = '') => rest('/dictate/history' + (q ? `?q=${encodeURIComponent(q)}` : '')),
  dictateDictionary: () => rest('/dictate/dictionary'),
  dictateAddDict: (spoken, canonical) =>
    rest('/dictate/dictionary', { method: 'POST', body: { spoken, canonical } }),
  dictateDelDict: spoken => rest(`/dictate/dictionary/${encodeURIComponent(spoken)}`, { method: 'DELETE' }),
  savePersona: payload => rest('/persona', { method: 'POST', body: payload }),
  deletePersona: id => rest(`/persona/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  hotkeys: () => rest('/hotkeys'),
  saveHotkeys: payload => rest('/hotkeys', { method: 'POST', body: payload }),
  setupStatus: () => rest('/setup/status'),
  saveLiveKey: api_key => rest('/setup/credentials', { method: 'POST', body: { api_key } }),
  deleteLiveKey: () => rest('/setup/credentials', { method: 'DELETE' }),
  privacyData: () => rest('/privacy/data'),
  memoryInventory: () => rest('/memory/inventory'),
  exportActivity: async () => {
    const response = await fetch(API_BASE + '/privacy/export')
    if (!response.ok) {
      let error = {}
      try { error = await response.json() } catch {}
      throw new Error(error.detail || 'Activity export failed')
    }
    return response.blob()
  },
  clearActivity: () => rest('/privacy/activity', { method: 'DELETE' }),
  exportSettings: () => rest('/settings/export'),
  importSettings: settings => rest('/settings/import', { method: 'POST', body: { settings } }),
  orbDrop: payload => rest('/orb/drop', { method: 'POST', body: payload }),
  orbPointAsk: (prompt = '') => rest('/orb/point_ask', { method: 'POST', body: prompt ? { prompt } : {} }),
  orbOverlayToggle: enabled => rest('/orb/overlay/toggle', { method: 'POST', body: typeof enabled === 'boolean' ? { enabled } : {} }),
  forgeList: (kind = '') => rest('/forge' + (kind ? `?kind=${encodeURIComponent(kind)}` : '')),
  forgeRun: payload => rest('/forge/run', { method: 'POST', body: payload }),
  forgeCreate: payload => rest('/forge/create', { method: 'POST', body: payload }),
  forgeRollback: (id, version) => rest(`/forge/${encodeURIComponent(id)}/rollback`, { method: 'POST', body: version != null ? { version } : {} }),
  forgeDelete: id => rest(`/forge/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  forgeWatch: payload => rest('/forge/watch', { method: 'POST', body: payload }),
  commands: since => rest(`/commands?since=${Number(since) || 0}`),
  progress: since => rest(`/progress?since=${Number(since) || 0}`)
}

function parseJson(raw) {
  try {
    return JSON.parse(raw)
  } catch {
    return null
  }
}

export function createEventStream(handlers = {}) {
  let es = null
  let closed = false
  let reconnectTimer = 0
  let pollTimer = 0
  let ambientTimer = 0
  let backoffMs = 1500
  let cmdSeq = 0
  let progressSeq = 0

  const emitState = connected => {
    if (handlers.onState) handlers.onState(connected)
  }

  async function seedCursors() {
    try {
      const r = await api.commands(0)
      if (r && typeof r.seq === 'number') cmdSeq = r.seq
    } catch {}
    try {
      const p = await api.progress(0)
      if (p && typeof p.seq === 'number') progressSeq = p.seq
    } catch {}
  }

  async function pollOnce() {
    if (closed || document.hidden) return
    try {
      const r = await api.commands(cmdSeq)
      if (r && typeof r.seq === 'number') cmdSeq = r.seq
      for (const item of (r && r.commands) || []) {
        if (handlers.onCommand) handlers.onCommand(item)
      }
    } catch {}
    try {
      const p = await api.progress(progressSeq)
      if (p && typeof p.seq === 'number') progressSeq = p.seq
      const events = (p && (p.events || p.items)) || []
      for (const ev of events) {
        if (handlers.onProgress) handlers.onProgress(ev)
      }
    } catch {}
  }

  async function pollAmbient() {
    if (closed || document.hidden) return
    try {
      const amb = await api.ambient()
      if (amb && handlers.onAmbient) handlers.onAmbient(amb)
    } catch {}
    try {
      const appr = await api.approvals()
      if (appr && handlers.onApproval) handlers.onApproval(appr)
    } catch {}
  }

  function startFallbackPolling() {
    if (!pollTimer) pollTimer = window.setInterval(pollOnce, 600)
    if (!ambientTimer) ambientTimer = window.setInterval(pollAmbient, 3000)
  }

  function stopFallbackPolling() {
    if (pollTimer) {
      clearInterval(pollTimer)
      pollTimer = 0
    }
    if (ambientTimer) {
      clearInterval(ambientTimer)
      ambientTimer = 0
    }
  }

  function connect() {
    if (closed) return
    if (typeof EventSource === 'undefined') {
      emitState(false)
      startFallbackPolling()
      return
    }
    try {
      es = new EventSource(API_BASE + '/stream')
    } catch {
      emitState(false)
      startFallbackPolling()
      return
    }

    es.onopen = () => {
      backoffMs = 1500
      emitState(true)
      stopFallbackPolling()
    }

    es.addEventListener('progress', e => {
      const d = parseJson(e.data)
      if (!d) return
      if (typeof d.seq === 'number' && d.seq > progressSeq) progressSeq = d.seq
      if (handlers.onProgress) handlers.onProgress(d)
    })

    es.addEventListener('approval', e => {
      const d = parseJson(e.data)
      if (d && handlers.onApproval) handlers.onApproval(d)
    })

    es.addEventListener('command', e => {
      const d = parseJson(e.data)
      if (!d) return
      if (typeof d.seq === 'number' && d.seq > cmdSeq) cmdSeq = d.seq
      if (handlers.onCommand) handlers.onCommand(d)
    })

    es.addEventListener('ambient', e => {
      const d = parseJson(e.data)
      if (d && handlers.onAmbient) handlers.onAmbient(d)
    })

    es.onerror = () => {
      emitState(false)
      if (es) {
        es.close()
        es = null
      }
      startFallbackPolling()
      if (!closed && !reconnectTimer) {
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = 0
          backoffMs = Math.min(15000, backoffMs * 1.6)
          connect()
        }, backoffMs)
      }
    }
  }

  seedCursors().finally(() => {
    pollAmbient()
    connect()
  })

  return {
    refreshNow: () => pollAmbient(),
    close: () => {
      closed = true
      stopFallbackPolling()
      if (reconnectTimer) clearTimeout(reconnectTimer)
      if (es) es.close()
    }
  }
}
