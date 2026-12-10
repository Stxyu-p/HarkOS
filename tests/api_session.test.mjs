import assert from 'node:assert/strict'
import test from 'node:test'

import { rest } from '../src/standalone/js/api.js'

test('rest() refreshes expired UI session once on 403 and retries the write', async () => {
  const metaEl = { content: 'stale-token', setAttribute(k, v) { if (k === 'content') this.content = v } }
  const prevDoc = globalThis.document
  const prevFetch = globalThis.fetch
  const calls = []

  globalThis.document = {
    querySelector(sel) {
      return sel === 'meta[name="hark-ui-token"]' ? metaEl : null
    }
  }
  globalThis.fetch = async (url, opts = {}) => {
    calls.push({ url, method: opts.method || 'GET', token: opts.headers && opts.headers['X-Hark-UI-Token'] })
    if (url === '/') {
      return {
        ok: true,
        status: 200,
        text: async () => '<html><head><meta name="hark-ui-token" content="fresh-token"></head></html>',
      }
    }
    if (opts.headers && opts.headers['X-Hark-UI-Token'] === 'stale-token') {
      return {
        ok: false,
        status: 403,
        text: async () => JSON.stringify({ detail: 'A verified HARK UI session is required.' }),
      }
    }
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ ok: true }),
    }
  }

  try {
    const out = await rest('/settings', { method: 'POST', body: { voice: 'Puck' } })
    assert.deepEqual(out, { ok: true })
    assert.equal(metaEl.content, 'fresh-token')
    assert.deepEqual(calls.map(c => c.url), ['/api/plugins/hark/settings', '/', '/api/plugins/hark/settings'])
    assert.equal(calls[2].token, 'fresh-token')
  } finally {
    globalThis.document = prevDoc
    globalThis.fetch = prevFetch
  }
})
