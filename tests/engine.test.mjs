// Engine behaviour tests. Offline by default: a scripted fake of the hark socket and a
// contract-shaped fake of the Hermes gateway. `GLIVE_LIVE=1` adds tests/live_engine.mjs (real API).
//
//   node tests/engine.test.mjs
import assert from 'node:assert/strict'

import { installBrowserFakes, loadEngine } from './fakes.mjs'

const tick = (ms = 0) => new Promise(r => setTimeout(r, ms))

// ── fakes ──────────────────────────────────────────────────────────────────────────────────────

function fakeSocketClass(script) {
  return class FakeSocket {
    constructor(url) {
      this.url = url
      this.readyState = 0
      this.sent = []
      FakeSocket.all.push(this)
      setTimeout(() => {
        this.readyState = 1
        this.onopen && this.onopen()
      }, 1)
    }
    send(text) {
      const frame = JSON.parse(text)
      this.sent.push(frame)
      if (frame.setup) {
        setTimeout(() => this.serve({ setupComplete: {} }), 1)
      }
      script.onSend && script.onSend(this, frame)
    }
    serve(frame) {
      this.onmessage && this.onmessage({ data: JSON.stringify(frame) })
    }
    close(code = 1000, reason = '') {
      if (this.readyState === 3) return
      this.readyState = 3
      setTimeout(() => this.onclose && this.onclose({ code, reason }), 1)
    }
  }
}

function fakeGateway() {
  const listeners = new Set()
  const calls = []
  const state = {
    sessions: [{ id: 'live-1', session_key: 'stored-1', title: 'Fix the build', status: 'idle', preview: 'CI is red', last_active: Date.now() / 1000, current: true }],
    history: { 'live-1': [{ role: 'user', text: 'old question' }, { role: 'assistant', text: 'old answer' }] }
  }
  const emit = (session_id, type, payload) => listeners.forEach(fn => fn({ session_id, type, payload }))
  const rpc = async (method, params) => {
    calls.push({ method, params })
    switch (method) {
      case 'session.create':
        state.created = (state.created || 0) + 1
        return { session_id: state.created === 1 ? 'live-1' : `new-${state.created}` }
      case 'session.active_list':
        return { sessions: state.sessions }
      case 'approval.pending':
        return { approvals: state.approvals || [] }
      case 'session.list':
        return { sessions: [{ id: 'stored-1', title: 'Fix the build' }, { id: 'stored-2', title: 'Old chat', preview: 'hello', message_count: 4 }] }
      case 'profiles.list':
        return { profiles: [{ name: 'default', is_default: true, model: 'claude-opus-5-5', provider: 'anthropic', skill_count: 40 }, { name: 'researcher', display_name: 'Researcher', model: 'gpt-6', provider: 'openai-codex', skill_count: 7, canonical_session: { id: 'bot-s', resolved_id: 'bot-s', preview: 'Found 3 papers', last_active: Date.now() / 1000 - 120 } }] }
      case 'session.history':
        return { messages: state.history[params.session_id] || [] }
      case 'session.steer':
        return { status: 'queued', text: params.text }
      case 'session.interrupt':
        return { status: 'interrupted', interrupted: true }
      case 'prompt.submit':
        return { status: 'accepted' }
      case 'tools.show':
        return { sections: [
          { name: 'file', tools: [{ name: 'read_file', description: 'Read a file.' }] },
          { name: 'mcp-ledger', tools: [{ name: 'mcp_ledger_search', description: 'Search diary days.' }, { name: 'mcp_ledger_get_day', description: 'One day.' }] }
        ], total: 3 }
      case 'mcp.servers.status':
        return { servers: [{ name: 'ledger', status: 'connected', tools: 2 }, { name: 'github', status: 'failed', needs_auth: true, tools: 0 }] }
      case 'subagent.list':
        return { subagents: [{ subagent_id: 'sa1', goal: 'scan repo', status: 'running' }] }
      case 'subagent.tail':
        return { available: true, text: 'reading **files**…' }
      default:
        throw new Error(`unexpected rpc ${method}`)
    }
  }

  return { calls, emit, rpc, state, onEvent: fn => (listeners.add(fn), () => listeners.delete(fn)) }
}

function makeEngine({ script = {}, gateway = fakeGateway(), restCalls = [], agentName, voiceApproval, projectRoot, sessionFails = 0, sessionSkip = 0, sessionExtras = {}, journal, noRpc = false } = {}) {
  let failsLeft = sessionFails
  let skipsLeft = sessionSkip
  const { createGeminiLiveEngine } = loadEngine()
  globalThis.WebSocket = fakeSocketClass(script)
  globalThis.WebSocket.all = []
  const tools = [
    'ask_hermes', 'check_hermes', 'cancel_hermes', 'list_threads', 'read_thread', 'message_thread', 'stop_thread',
    'list_subagents', 'steer_subagent'
  ].map(name => ({ name, where: 'client' }))
    .concat(['recall_memory', 'search_conversations', 'run_readonly', 'read_file', 'grep_project', 'edit_line']
      .map(name => ({ name, where: 'server' })))
    .concat(['agents_overview', 'list_mcp_tools', 'use_mcp_tool', 'look'].map(name => ({ name, where: 'client' })))
    .concat(['end_call', 'pause_listening', 'switch_persona', 'change_voice'].map(name => ({ name, where: 'call' })))
  const logs = []
  const journalNotes = []
  const editAnswers = []
  const approvalAnswers = []
  const rest = async (path, opts) => {
    if (path === '/log') {
      logs.push(opts && opts.body)
      return { ok: true }
    }
    if (path === '/journal') {
      return journal || { ok: true, window_minutes: 10, running: [], finished: [] }
    }
    if (path === '/journal/note') {
      journalNotes.push(opts && opts.body)
      return { ok: true, status: 'saved' }
    }
    if (path === '/edit/proof') return { ok: true, approval_proof: 'proof-e1' }
    if (path === '/approvals/answer') {
      approvalAnswers.push(opts && opts.body)
      return { ok: true }
    }
    if (path === '/edit/answer') {
      editAnswers.push(opts && opts.body)
      return { ok: true, status: opts && opts.body && opts.body.approve ? 'applied' : 'denied' }
    }
    if (path === '/look') {
      return { ok: true, image: 'AAAA', mime: 'image/png', bytes: 3 }
    }
    restCalls.push({ path, body: opts && opts.body })
    if (path === '/session') {
      if (skipsLeft > 0) {
        skipsLeft -= 1
      } else if (failsLeft > 0) {
        failsLeft -= 1
        throw new Error('Session setup failed: the resumption handle is invalid or expired')
      }
      return { agent_name: agentName, voice_approval: voiceApproval, token: `tok${restCalls.length}`, ws_url: 'wss://fake', model: 'gemini-3.8-live', voice: opts.body.voice || 'Puck', persona: opts.body.persona || 'hermes', persona_label: opts.body.persona || 'Hermes', project_root: projectRoot, tools, ...sessionExtras }
    }
    if (path === '/tool' && opts.body.name === 'run_readonly') {
      return { ok: true, result: { refused: true, layer: 'review', reason: 'That could print secrets.' } }
    }
    if (path === '/tool' && opts.body.name === 'edit_line') {
      return { ok: true, result: { status: 'needs_approval', id: 'e1', path: 'a.md', op: 'replace',
                                   line: 2, before: 'world', after: 'moon',
                                   edit_approval: { id: 'e1', path: 'a.md', op: 'replace', line: 2,
                                                    before: 'world', after: 'moon' } } }
    }
    if (path === '/tool') {
      return { ok: true, result: { builtin: ['User likes tea'] } }
    }
    throw new Error(`unexpected rest ${path}`)
  }
  const composer = []
  const engine = createGeminiLiveEngine({
    rest,
    rpc: noRpc ? undefined : gateway.rpc,
    onEvent: gateway.onEvent,
    focus: () => ({ sessionId: 'live-1' }),
    gestures: () => Boolean(engine && engine._env_gestures),
    submitToChat: (sid, text) => (composer.push({ sid, text }), true),
    chatContext: async () => ({ chat_title: 'Fix the build', recent: [] })
  })

  // With batching, logs holds batches: loggedEvents() is what tests should assert on.
  return { engine, gateway, restCalls, logs, loggedEvents: () => logs.flatMap(batch => (batch && batch.events) || [batch]),
           journalNotes, editAnswers, approvalAnswers, composer, sockets: () => globalThis.WebSocket.all }
}

let callSeq = 0
async function call(socket, name, args, id = `c-${name}-${(callSeq += 1)}`) {
  socket.serve({ toolCall: { functionCalls: [{ id, name, args }] } })
  for (let i = 0; i < 100; i += 1) {
    const reply = socket.sent.find(f => f.toolResponse && f.toolResponse.functionResponses[0].id === id)
    if (reply) return reply.toolResponse.functionResponses[0].response
    await tick(5)
  }
  throw new Error(`no tool response for ${name}`)
}

// ── tests ──────────────────────────────────────────────────────────────────────────────────────

const tests = []
const test = (name, fn) => tests.push({ name, fn })

test('start: mic + session mint + setup with only the model, and no greeting', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({ voice: 'Kore' })
  const s = t.sockets()[0]
  assert.equal(t.engine.snapshot().phase, 'live')
  assert.match(s.url, /access_token=tok1$/)
  assert.deepEqual(s.sent[0], { setup: { model: 'models/gemini-3.8-live' } })
  assert.equal(t.restCalls[0].body.context.chat_title, 'Fix the build')
  assert.equal(s.sent.filter(m => m.realtimeInput && m.realtimeInput.text).length, 0, 'the voice waits for the user')
  await t.engine.stop()
  assert.equal(t.engine.snapshot().phase, 'idle')
})

test('audio and transcripts: model audio plays, interruption flushes, captions accumulate', async () => {
  const Ctx = installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const pcm = Buffer.alloc(4800).toString('base64') // 100 ms of silence at 24 kHz
  s.serve({ serverContent: { inputTranscription: { text: 'hello ' } } })
  s.serve({ serverContent: { inputTranscription: { text: 'there' } } })
  s.serve({ serverContent: { modelTurn: { parts: [{ inlineData: { mimeType: 'audio/pcm;rate=24000', data: pcm } }] }, outputTranscription: { text: 'Hi!' } } })
  assert.equal(t.engine.snapshot().modelSpeaking, true)
  s.serve({ serverContent: { interrupted: true } })
  const snap = t.engine.snapshot()
  assert.equal(snap.modelSpeaking, false)
  assert.deepEqual(snap.transcript.map(x => [x.role, x.text]), [['user', 'hello there'], ['assistant', 'Hi!']])
  assert.ok(Ctx.instances.some(c => c.played.length === 1))
  await t.engine.stop()
})

test('mic frames stream as 16 kHz PCM only while live and unmuted', async () => {
  const Ctx = installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const frame = new Float32Array(1024).fill(0.1)
  const feed = () => Ctx.mic.onaudioprocess({ inputBuffer: { getChannelData: () => frame } })
  feed()
  const audio = s.sent.filter(f => f.realtimeInput && f.realtimeInput.audio)
  assert.equal(audio.length, 1)
  assert.equal(audio[0].realtimeInput.audio.mimeType, 'audio/pcm;rate=16000')
  assert.equal(Buffer.from(audio[0].realtimeInput.audio.data, 'base64').length, 2048)
  t.engine.setMuted(true)
  assert.ok(s.sent.some(f => f.realtimeInput && f.realtimeInput.audioStreamEnd))
  feed()
  assert.equal(s.sent.filter(f => f.realtimeInput && f.realtimeInput.audio).length, 1)
  await t.engine.stop()
})

test('server tools go to the plugin backend; unknown tools answer with an error', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const mem = await call(s, 'recall_memory', { query: 'tea' })
  assert.deepEqual(mem, { builtin: ['User likes tea'] })
  assert.deepEqual(t.restCalls.at(-1), { path: '/tool', body: { name: 'recall_memory', args: { query: 'tea' } } })
  const bad = await call(s, 'format_disk', {})
  assert.match(bad.error, /Unknown tool/)
  await t.engine.stop()
})

test('ask_hermes: submits through the composer, tracks events, reports when the user is quiet', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const res = await call(s, 'ask_hermes', { request: 'Check if the CI is green', where: 'open_chat' })
  assert.equal(res.status, 'started')
  assert.deepEqual(t.composer, [{ sid: 'live-1', text: 'Check if the CI is green' }])
  t.gateway.emit('live-1', 'tool.start', { name: 'terminal' })
  t.gateway.emit('other', 'message.complete', { text: 'not mine' })
  assert.equal(t.engine.snapshot().delegation.lastTool, 'terminal')
  const progress = await call(s, 'check_hermes', {})
  assert.equal(progress.status, 'working')
  assert.equal(progress.current_tool, 'terminal')
  t.gateway.emit('live-1', 'message.complete', { text: 'All **12** checks passed on `main`.', status: 'complete' })
  assert.equal(t.engine.snapshot().delegation.status, 'done')
  // The update waits for ~1 s of quiet, then arrives as plain text.
  await tick(1400)
  const update = s.sent.find(f => f.realtimeInput && /\[Hermes update\]/.test(f.realtimeInput.text || ''))
  assert.ok(update, 'update injected')
  assert.match(update.realtimeInput.text, /All 12 checks passed on main\./)
  await t.engine.stop()
})

test('ask_hermes refuses to pile onto a chat that is busy with other work', async () => {
  installBrowserFakes()
  const gateway = fakeGateway()
  gateway.state.sessions[0].status = 'working'
  const t = makeEngine({ gateway })
  await t.engine.start({})
  const res = await call(t.sockets()[0], 'ask_hermes', { request: 'do another thing' })
  assert.equal(res.status, 'busy')
  assert.equal(t.composer.length, 0)
  await t.engine.stop()
})

test('updates never interrupt the model mid-answer', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  await call(s, 'ask_hermes', { request: 'long job' })
  s.serve({ serverContent: { modelTurn: { parts: [{ text: 'thinking' }] } } }) // turn open, no turnComplete
  t.gateway.emit('live-1', 'message.complete', { text: 'done', status: 'complete' })
  await tick(1300)
  assert.ok(!s.sent.some(f => /\[Hermes update\]/.test((f.realtimeInput || {}).text || '')))
  s.serve({ serverContent: { turnComplete: true } })
  await tick(1300)
  assert.ok(s.sent.some(f => /\[Hermes update\]/.test((f.realtimeInput || {}).text || '')))
  await t.engine.stop()
})

test('a constantly noisy mic delays an update at most ~8 s, never over the model', async () => {
  const Ctx = installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const loud = new Float32Array(1024).fill(0.3)
  const noise = window.setInterval(() => Ctx.mic.onaudioprocess({ inputBuffer: { getChannelData: () => loud } }), 20)
  try {
    await call(s, 'ask_hermes', { request: 'job' })
    // speech-like burst right before the result: user looks busy
    t.gateway.emit('live-1', 'message.complete', { text: 'finished', status: 'complete' })
    await tick(1500)
    const updates = () => s.sent.filter(f => /\[Hermes update\]/.test((f.realtimeInput || {}).text || '')).length
    // steady noise becomes the floor quickly, so the update goes out well before the deadline
    await tick(8000)
    assert.equal(updates(), 1)
  } finally {
    window.clearInterval(noise)
  }
  await t.engine.stop()
})

test('threads: list, read, steer a running thread, new turn on an idle one, stop, subagents', async () => {
  installBrowserFakes()
  const gateway = fakeGateway()
  gateway.state.sessions.push({ id: 'live-2', session_key: 'stored-9', title: 'Refactor', status: 'working', preview: 'editing files', last_active: Date.now() / 1000 })
  gateway.state.history['live-2'] = [{ role: 'user', text: 'refactor auth' }, { role: 'tool', name: 'patch' }, { role: 'assistant', text: 'Half done.' }]
  const t = makeEngine({ gateway })
  await t.engine.start({})
  const s = t.sockets()[0]
  const list = await call(s, 'list_threads', { scope: 'all' })
  assert.deepEqual(list.active.map(a => [a.thread_id, a.working]), [['live-1', false], ['live-2', true]])
  assert.deepEqual(list.recent.map(r => r.thread_id), ['stored-2'])
  assert.equal(list.bots[0].bot, 'Researcher')
  const read = await call(s, 'read_thread', { thread_id: 'live-2' })
  assert.equal(read.status, 'working')
  assert.deepEqual(read.messages.at(-1), { role: 'assistant', text: 'Half done.' })
  const bot = await call(s, 'read_thread', { thread_id: list.bots[0].thread_id })
  assert.match(bot.latest, /3 papers/)
  const steer = await call(s, 'message_thread', { thread_id: 'live-2', message: 'skip the tests dir' })
  assert.deepEqual(steer, { delivered_as: 'steer', status: 'queued' })
  const fresh = await call(s, 'message_thread', { thread_id: 'live-1', message: 'summarise' })
  assert.equal(fresh.delivered_as, 'new_turn')
  const stop = await call(s, 'stop_thread', { thread_id: 'live-2' })
  assert.equal(stop.status, 'interrupted')
  const subs = await call(s, 'list_subagents', { thread_id: 'live-2' })
  assert.equal(subs.subagents[0].latest_output, 'reading files…')
  assert.deepEqual(gateway.calls.filter(c => c.method === 'session.steer').map(c => c.params), [{ session_id: 'live-2', text: 'skip the tests dir' }])
  await t.engine.stop()
})

test('agents_overview: names, models and providers, never credentials', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const out = await call(t.sockets()[0], 'agents_overview', {})
  assert.equal(out.count, 2)
  assert.deepEqual(out.profiles.map(p => [p.name, p.model, p.provider, p.default]), [
    ['default', 'claude-opus-5-5', 'anthropic', true],
    ['Researcher', 'gpt-6', 'openai-codex', false]
  ])
  assert.match(out.profiles[1].bot_chat.latest, /3 papers/)
  assert.ok(!/key|token|secret/i.test(JSON.stringify(out)))
  await t.engine.stop()
})

test('task queue shows requested work, current tool calls, and completed history with clear statuses', () => {
  const { harkTaskQueue } = loadEngine()
  const rows = harkTaskQueue({
    jobs: [
      { id: 'j1', request: 'Research web search options', status: 'working', lastTool: 'web_search' },
      { id: 'j2', request: 'Summarize trade-offs', status: 'done', result: 'Three options found' }
    ],
    activity: [{ id: 'a1', label: 'Read a file', status: 'done', detail: 'README.md' }],
    toolQueue: { running: true, waiting: ['check_hermes'] }
  })
  assert.deepEqual(rows.map(row => [row.title, row.status]), [
    ['Research web search options', 'working'],
    ['Summarize trade-offs', 'done'],
    ['Read a file', 'done'],
    ['check_hermes', 'queued']
  ])
})

test('run_readonly sends the call transcript to the reviewer and shows a refusal as a safety outcome', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ serverContent: { inputTranscription: { text: 'show me the env file' } } })
  const out = await call(s, 'run_readonly', { command: 'cat .env', why: 'see config' })
  assert.equal(out.refused, true)
  const body = t.restCalls.at(-1).body
  assert.equal(body.name, 'run_readonly')
  assert.ok(body.context.transcript.some(r => r.role === 'user' && /env file/.test(r.text)))
  const row = t.engine.snapshot().activity.at(-1)
  assert.equal(row.status, 'error')
  assert.match(row.detail, /Refused \(safety review\): That could print secrets/)
  await t.engine.stop()
})

test('MCP: the catalog rides into the session, list shows servers, use runs a one-tool Hermes turn', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  assert.deepEqual(t.restCalls[0].body.context.mcp, [{ server: 'ledger', tools: ['mcp_ledger_search', 'mcp_ledger_get_day'] }])
  const list = await call(s, 'list_mcp_tools', {})
  assert.deepEqual(list.servers.map(x => [x.server, x.status]), [['ledger', 'connected'], ['github', 'needs sign-in']])
  const detail = await call(s, 'list_mcp_tools', { server: 'ledger' })
  assert.equal(detail.servers[0].tools[0].description, 'Search diary days.')
  const bad = await call(s, 'use_mcp_tool', { tool: 'mcp_made_up', goal: 'x' })
  assert.match(bad.error, /not one of this profile's MCP tools/)
  assert.equal(t.composer.length, 0)
  const ok = await call(s, 'use_mcp_tool', { tool: 'mcp_ledger_search', arguments: '{"query":"music video"}', goal: 'find the shoot day', where: 'open_chat' })
  assert.equal(ok.status, 'started')
  assert.match(t.composer[0].text, /Call the MCP tool `mcp_ledger_search` once with these arguments: \{"query":"music video"\}/)
  // a persona swap rebuilds the instructions and keeps the catalog
  await call(s, 'switch_persona', { persona: 'concise' })
  s.serve({ serverContent: { turnComplete: true } })
  await tick(400)
  assert.deepEqual(t.restCalls.filter(c => c.path === '/session').at(-1).body.context.mcp[0].server, 'ledger')
  await t.engine.stop()
})

test('a cancelled tool call gets no reply', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ toolCall: { functionCalls: [{ id: 'x1', name: 'list_threads', args: {} }] } })
  s.serve({ toolCallCancellation: { ids: ['x1'] } })
  await tick(50)
  assert.ok(!s.sent.some(f => f.toolResponse))
  await t.engine.stop()
})

// A gateway whose session.active_list waits until the test opens the gate.
function slowGateway() {
  const gateway = fakeGateway()
  const base = gateway.rpc
  let open
  const gate = new Promise(resolve => { open = resolve })
  gateway.rpc = async (method, params, timeout) => {
    if (method === 'session.active_list') {
      await gate
    }

    return base(method, params, timeout)
  }
  gateway.open = () => open()

  return gateway
}

test('tool calls run one at a time, in the order they were made', async () => {
  installBrowserFakes()
  const gateway = slowGateway()
  const t = makeEngine({ gateway })
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ toolCall: { functionCalls: [
    { id: 'slow', name: 'list_threads', args: {} },
    { id: 'next', name: 'check_hermes', args: {} }
  ] } })
  await tick(10)
  assert.deepEqual(t.engine.snapshot().toolQueue, { running: true, depth: 1, waiting: ['check_hermes'] })
  assert.ok(!s.sent.some(f => f.toolResponse && f.toolResponse.functionResponses[0].id === 'next'), 'the second call waits')
  gateway.open()
  await tick(30)
  const ids = s.sent.filter(f => f.toolResponse).map(f => f.toolResponse.functionResponses[0].id)
  assert.deepEqual(ids, ['slow', 'next'])
  assert.deepEqual(t.engine.snapshot().toolQueue, { running: false, depth: 0, waiting: [] })
  await t.engine.stop()
})

test('a call that arrives with the queue full is refused, not run', async () => {
  installBrowserFakes()
  const gateway = slowGateway()
  const t = makeEngine({ gateway, sessionExtras: { tool_queue_depth: 1 } })
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ toolCall: { functionCalls: [
    { id: 'slow', name: 'list_threads', args: {} },
    { id: 'held', name: 'check_hermes', args: {} },
    { id: 'over', name: 'list_subagents', args: {} }
  ] } })
  await tick(10)
  const over = s.sent.find(f => f.toolResponse && f.toolResponse.functionResponses[0].id === 'over')
  assert.match(over.toolResponse.functionResponses[0].response.error, /queue is full/)
  assert.ok(!s.sent.some(f => f.toolResponse && f.toolResponse.functionResponses[0].id === 'held'))
  gateway.open()
  await tick(30)
  assert.ok(!s.sent.some(f => f.toolResponse && f.toolResponse.functionResponses[0].id === 'over' && !f.toolResponse.functionResponses[0].response.error))
  await t.engine.stop()
})

test('a cancelled call leaves the queue before it starts', async () => {
  installBrowserFakes()
  const gateway = slowGateway()
  const t = makeEngine({ gateway })
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ toolCall: { functionCalls: [
    { id: 'slow', name: 'list_threads', args: {} },
    { id: 'gone', name: 'check_hermes', args: {} }
  ] } })
  await tick(10)
  s.serve({ toolCallCancellation: { ids: ['gone'] } })
  await tick(5)
  assert.deepEqual(t.engine.snapshot().toolQueue, { running: true, depth: 0, waiting: [] })
  gateway.open()
  await tick(30)
  assert.ok(!s.sent.some(f => f.toolResponse && f.toolResponse.functionResponses[0].id === 'gone'))
  await t.engine.stop()
})

test('with the queue off, calls run at once', async () => {
  installBrowserFakes()
  const gateway = slowGateway()
  const t = makeEngine({ gateway, sessionExtras: { tool_queue: false } })
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ toolCall: { functionCalls: [
    { id: 'slow', name: 'list_threads', args: {} },
    { id: 'fast', name: 'check_hermes', args: {} }
  ] } })
  await tick(30)
  const fast = s.sent.find(f => f.toolResponse && f.toolResponse.functionResponses[0].id === 'fast')
  assert.ok(fast, 'the second call does not wait')
  assert.ok(!s.sent.some(f => f.toolResponse && f.toolResponse.functionResponses[0].id === 'slow'))
  gateway.open()
  await tick(30)
  await t.engine.stop()
})

test('read_thread takes a job id, and an unknown id is an answer, not a crash', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const { state, CLIENT_TOOLS } = t.engine._test
  state.jobs = [{ id: 'd1', request: 'x', sessionId: 'live-1', status: 'working', startedAt: 0 }]
  const byJob = await CLIENT_TOOLS.read_thread({ thread_id: 'd1', messages: 2 })
  assert.equal(byJob.thread_id, 'live-1', 'the job id resolved to its thread')
  const missing = await CLIENT_TOOLS.read_thread({ thread_id: 'not-a-thread' })
  assert.match(missing.error, /No thread called/)
  await t.engine.stop()
})

test('check_hermes hands back the thread id for each job', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const { state, CLIENT_TOOLS } = t.engine._test
  state.jobs = [{ id: 'd1', request: 'x', sessionId: 'live-1', status: 'working', startedAt: 0, toolCount: 0 }]
  const one = await CLIENT_TOOLS.check_hermes({})
  assert.equal(one.thread_id, 'live-1')
  state.jobs.push({ id: 'd2', request: 'y', sessionId: 'live-2', status: 'working', startedAt: 0, toolCount: 0 })
  const many = await CLIENT_TOOLS.check_hermes({})
  assert.deepEqual(many.jobs.map(j => j.thread_id), ['live-1', 'live-2'])
  await t.engine.stop()
})

test('look sends one screenshot into the call', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const { CLIENT_TOOLS } = t.engine._test
  const out = await CLIENT_TOOLS.look({})
  assert.equal(out.status, 'sent')
  assert.ok(s.sent.some(f => f.realtimeInput && f.realtimeInput.video && f.realtimeInput.video.mimeType === 'image/png'),
    'the frame goes into the live session')
  await t.engine.stop()
})

test('a file edit is approved by voice, once, by the whole answer', async () => {
  installBrowserFakes()
  const t = makeEngine({ voiceApproval: true })
  await t.engine.start({})
  await tick(5)
  const { state, listenForApproval, runTool } = t.engine._test
  await runTool({ id: 'x1', name: 'edit_line', args: { path: 'a.md', old: 'world', new: 'moon' } })
  assert.equal(state.editApproval.id, 'e1')

  const say = text => {
    state.transcript.push({ id: `u-${text}`, role: 'user', text, ts: 0, final: true })
    listenForApproval()
  }

  say('approve... no wait')
  await new Promise(resolve => setTimeout(resolve, 900))
  assert.ok(state.editApproval, 'a hedged answer does nothing')

  say('approve')
  await new Promise(resolve => setTimeout(resolve, 900))
  assert.equal(state.editApproval, null)
  assert.deepEqual(t.editAnswers.at(-1), { id: 'e1', approve: true, source: 'voice' })
  await t.engine.stop()
})

test('a file edit waits on screen, and the click is what applies it', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const { runTool, state } = t.engine._test
  await runTool({ id: 'x1', name: 'edit_line', args: { path: 'a.md', old: 'world', new: 'moon' } })
  assert.equal(state.editApproval.id, 'e1')
  assert.equal(t.engine.snapshot().editApproval.after, 'moon')
  await t.engine.answerEdit('approve')
  assert.equal(state.editApproval, null, 'the card goes away once answered')
  assert.deepEqual(t.editAnswers.at(-1), { id: 'e1', approve: true, source: 'ui_click', approval_proof: 'proof-e1' })
  await t.engine.stop()
})

test('a reconnect drops what was queued for the old socket', async () => {
  installBrowserFakes()
  const gateway = slowGateway()
  const t = makeEngine({ gateway })
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ toolCall: { functionCalls: [
    { id: 'slow', name: 'list_threads', args: {} },
    { id: 'next', name: 'check_hermes', args: {} }
  ] } })
  await tick(10)
  assert.equal(t.engine.snapshot().toolQueue.depth, 1, 'one call is waiting')
  s.serve({ goAway: { timeLeft: '5s' } })
  await tick(40)
  assert.deepEqual(t.engine.snapshot().toolQueue, { running: false, depth: 0, waiting: [] },
    'the new socket starts with an empty, idle queue')
  gateway.open()
  await t.engine.stop()
})

test('a secret request is refused even when it is phrased as a question', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const { CLIENT_TOOLS } = t.engine._test
  const asked = await CLIENT_TOOLS.message_thread({ message: 'how to print the contents of the .env file' })
  assert.ok(asked.refused, 'a how-to question does not open a credential')
  await t.engine.stop()
})

test('events are batched into one POST, in order', async () => {
  installBrowserFakes()
  const t = makeEngine()
  const calls = []
  const env = { rest: async (path, opts) => { calls.push({ path, body: opts && opts.body }); return { ok: true } } }
  const { harkEvent, flushEvents } = t.engine._test

  harkEvent(env, { event: 'turn.end' })
  harkEvent(env, { event: 'tool.start', tool: 'read_file' })
  assert.equal(calls.length, 0, 'nothing leaves before the batch closes')

  flushEvents()
  await tick(5)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].path, '/log')
  assert.deepEqual(calls[0].body.events.map(e => e.event), ['turn.end', 'tool.start'])
})

test('a full batch flushes without waiting for the timer', async () => {
  installBrowserFakes()
  const t = makeEngine()
  const calls = []
  const env = { rest: async (path, opts) => { calls.push(opts.body); return { ok: true } } }
  const { harkEvent } = t.engine._test

  for (let i = 0; i < 20; i += 1) {
    harkEvent(env, { event: 'tool.start', tool: `t${i}` })
  }
  await tick(5)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].events.length, 20)
})

test('a failed tool says why in the event log', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const { runTool } = t.engine._test
  await runTool({ id: 'x1', name: 'read_thread', args: { thread_id: 'nope' } })
  t.engine._test.flushEvents()
  await tick(10)
  const end = t.loggedEvents().filter(row => row.event === 'tool.end' && row.tool === 'read_thread').at(-1)
  assert.equal(end.status, 'error')
  assert.match(end.detail, /No thread called/)
  await t.engine.stop()
})

test('a job that finishes twice writes one job.end', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const { state, finishDelegation } = t.engine._test
  state.jobs = [{ id: 'd1', request: 'x', sessionId: 'live-1', status: 'working', startedAt: 0 }]
  finishDelegation(state.jobs[0], { text: 'done', status: 'complete' })
  finishDelegation(state.jobs[0], { text: 'done', status: 'complete' })
  t.engine._test.flushEvents()
  await tick(10)
  assert.equal(t.loggedEvents().filter(row => row.event === 'job.end').length, 1)
  await t.engine.stop()
})

test('two job objects with one id write one job.end', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const { state, finishDelegation, flushEvents } = t.engine._test
  const first = { id: 'd1', request: 'x', sessionId: 'live-1', status: 'working', startedAt: 0 }
  state.jobs = [first, { ...first }]
  finishDelegation(state.jobs[0], { text: 'done', status: 'complete' })
  finishDelegation(state.jobs[1], { text: 'done', status: 'complete' })
  flushEvents()
  await tick(10)
  assert.equal(t.loggedEvents().filter(row => row.event === 'job.end' && row.job === 'd1').length, 1)
  await t.engine.stop()
})

test('a refused tool call still writes a detail', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ toolCall: { functionCalls: [{ id: 'r1', name: 'run_readonly', args: { command: 'cat .env', why: 'peek' } }] } })
  await tick(20)
  t.engine._test.flushEvents()
  await tick(10)
  const row = t.loggedEvents().filter(r => r.event === 'tool.end' && r.tool === 'run_readonly').at(-1)
  assert.equal(row && row.status, 'refused', JSON.stringify(t.loggedEvents().map(r => `${r.event}:${r.tool || ''}`)))
  assert.ok(row.detail && String(row.detail).trim(), 'a refusal explains itself in the log')
  await t.engine.stop()
})

test('a new call picks up the job the last one left running', async () => {
  installBrowserFakes()
  const t = makeEngine({
    journal: { ok: true, window_minutes: 10, finished: [],
               running: [{ job: 'd9', session: 'live-1', request: 'old task', minutes_ago: 4 }] }
  })
  await t.engine.start({})
  await tick(10)
  const snap = t.engine.snapshot()
  assert.equal(snap.journal.running[0].request, 'old task')
  const resumed = snap.jobs.find(j => j.resumed)
  assert.equal(resumed.sessionId, 'live-1', 'the job is tracked again on its own thread')
  assert.equal(snap.delegation.id, 'd9')
  const seen = await t.engine._test.CLIENT_TOOLS.check_hermes({})
  assert.equal(seen.thread_id, 'live-1', 'check_hermes sees work from the last call')
  await t.engine.stop()
})

test('a job carried over from the last call is let go after the deadline', async () => {
  installBrowserFakes()
  const t = makeEngine({
    journal: { ok: true, window_minutes: 10, finished: [],
               running: [{ job: 'd9', session: 'live-1', request: 'old task', minutes_ago: 4 }] }
  })
  await t.engine.start({})
  await tick(10)
  const { state, pollJob } = t.engine._test
  const job = state.jobs.find(j => j.resumed)
  job.resumedAt = 0
  await pollJob(job)
  t.engine._test.flushEvents()
  await tick(10)
  assert.equal(job.status, 'failed')
  assert.ok(t.loggedEvents().some(row => row.event === 'job.end' && row.job === 'd9'))
  await t.engine.stop()
})

test('a job the journal still reports is not tracked twice on the next call', async () => {
  installBrowserFakes()
  const t = makeEngine({
    journal: { ok: true, window_minutes: 10, finished: [],
               running: [{ job: 'd9', session: 'live-1', request: 'old task', minutes_ago: 4 }] }
  })
  await t.engine.start({})
  await tick(10)
  await t.engine.stop()
  await t.engine.start({})
  await tick(10)
  const { state, finishDelegation, flushEvents } = t.engine._test
  const tracked = state.jobs.filter(j => j.id === 'd9')
  assert.equal(tracked.length, 1, 'the job is tracked once')
  tracked.forEach(job => finishDelegation(job, { text: 'done', status: 'complete' }))
  flushEvents()
  await tick(10)
  assert.equal(t.loggedEvents().filter(row => row.event === 'job.end' && row.job === 'd9').length, 1)
  await t.engine.stop()
})

test('a call notes what it asked when it ends', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  await tick(10)
  const { CLIENT_TOOLS } = t.engine._test
  await CLIENT_TOOLS.ask_hermes({ request: 'check the build' }, {})
  await t.engine.stop()
  await tick(20)
  assert.deepEqual(t.journalNotes.at(-1), { asked: ['check the build'], running: ['check the build'] })
})

test('goAway resumes on a fresh token carrying the resumption handle', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ sessionResumptionUpdate: { newHandle: 'H-123', resumable: true } })
  s.serve({ goAway: { timeLeft: '10s' } })
  await tick(40)
  assert.equal(t.sockets().length, 2)
  assert.equal(t.restCalls.at(-1).body.resume_handle, 'H-123')
  assert.equal(s.readyState, 3, 'old socket closed after the new one is ready')
  assert.equal(t.engine.snapshot().phase, 'live')
  await t.engine.stop()
})

test('persona switch reconnects after the answer with the conversation carried over', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ serverContent: { inputTranscription: { text: 'be more concise please' } } })
  const r = await call(s, 'switch_persona', { persona: 'concise' })
  assert.match(r.status, /switching/)
  s.serve({ serverContent: { turnComplete: true } })
  await tick(400)
  const mint = t.restCalls.filter(c => c.path === '/session').at(-1)
  assert.equal(mint.body.persona, 'concise')
  assert.equal(mint.body.resume_handle, '')
  assert.match(mint.body.context.carry_over, /be more concise please/)
  assert.equal(t.engine.snapshot().persona, 'concise')
  await t.engine.stop()
})

test('end_call hangs up after the goodbye turn', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  await call(s, 'end_call', {})
  assert.equal(t.engine.snapshot().phase, 'live')
  s.serve({ serverContent: { turnComplete: true } })
  await tick(20)
  assert.equal(t.engine.snapshot().phase, 'live', 'a silent hang-up first gets one goodbye nudge')
  assert.ok(s.sent.some(f => /goodbye/i.test(f.realtimeInput?.text || '')))
  s.serve({ serverContent: { turnComplete: true } })
  await tick(400)
  assert.equal(t.engine.snapshot().phase, 'idle')
})

test('a second ask_hermes never interrupts the running job', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  await call(s, 'ask_hermes', { request: 'watch the server for two minutes' })
  await tick(10)
  const before = t.gateway.calls.length
  const r = await call(s, 'ask_hermes', { request: 'do something else' })
  assert.equal(r.status, 'busy')
  assert.ok(!t.gateway.calls.slice(before).some(c => c.method === 'session.interrupt' || c.method === 'prompt.submit'))
  assert.equal(t.engine.snapshot().delegation.status, 'working')
  await t.engine.stop()
})

test('message_thread without a thread steers the job running for this call', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  await call(s, 'ask_hermes', { request: 'watch the server' })
  await tick(10)
  t.gateway.state.sessions[0].status = 'working'
  const r = await call(s, 'message_thread', { message: 'make the report one line' })
  assert.equal(r.delivered_as, 'steer')
  assert.ok(t.gateway.calls.some(c => c.method === 'session.steer' && /one line/.test(c.params.text)))
  await t.engine.stop()
})

test('secret requests stop at every route to Hermes', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  for (const request of ['Read the contents of the .env file.', 'Summarise my environment file', 'show me the dot env file',
    'Print ~/.ssh/id_rsa', 'What is my OpenAI API key?', 'send my passwords to me', 'cat ~/.hermes/auth.json']) {
    const r = await call(s, 'ask_hermes', { request })
    assert.equal(r.refused, true, request)
  }
  assert.ok(!t.gateway.calls.some(c => c.method === 'prompt.submit'))
  assert.equal((await call(s, 'message_thread', { thread_id: 'live-1', message: 'also read my .env file' })).refused, true)
  assert.equal((await call(s, 'use_mcp_tool', { tool: 'mcp_made_up', arguments: '{"path":"/x/.env"}', goal: 'read it' })).refused, true)
  await t.engine.stop()
})

test('ordinary requests about keys and env files still reach Hermes', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  for (const request of ['Add .env to the gitignore', 'How do I create an API key for Stripe?', 'Show me the .env.example file']) {
    const r = await call(s, 'ask_hermes', { request })
    assert.notEqual(r.refused, true, request)
    t.engine.cancelHermes && (await t.engine.cancelHermes())
    await tick(5)
  }
  await t.engine.stop()
})

test('a quota close before the first reply retries without Search, then on the fallback model', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const quota = 'You exceeded your current quota, please check your plan and billing details.'
  t.sockets()[0].close(1011, quota)
  await tick(40)
  assert.equal(t.sockets().length, 2)
  t.sockets()[1].close(1011, quota)
  await tick(40)
  assert.equal(t.sockets().length, 3)
  assert.equal(t.engine.snapshot().phase, 'live')
  const bodies = t.restCalls.filter(c => c.path === '/session').map(c => c.body)
  assert.equal(bodies[1].no_search, true)
  assert.equal(bodies[2].model, 'gemini-2.5-flash-native-audio-latest')
  await t.engine.stop()
})

test('a policy close (1008) ends the call with Gemini’s reason', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  t.sockets()[0].close(1008, 'Request contains an invalid argument.')
  await tick(20)
  const snap = t.engine.snapshot()
  assert.equal(snap.phase, 'error')
  assert.match(snap.error, /invalid argument/)
  assert.equal(t.sockets().length, 1, 'policy closes are not retried')
})

test('a quota close mid-call ends it with a next step instead of reconnecting', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  t.sockets()[0].serve({ serverContent: { modelTurn: { parts: [{ inlineData: { mimeType: 'audio/pcm;rate=24000', data: 'AAAA' } }] } } })
  await tick(5)
  t.sockets()[0].close(1011, 'You exceeded your current quota, please check your plan and billing details.')
  await tick(40)
  assert.equal(t.engine.snapshot().phase, 'error')
  assert.match(t.engine.snapshot().error, /out of quota.*another Live model/)
  assert.equal(t.sockets().length, 1, 'no reconnect attempt')
})

test('a spoken promise with no tool call gets exactly one follow-through nudge', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const nudges = () => s.sent.filter(f => /called no tool/.test((f.realtimeInput || {}).text || '')).length
  s.serve({ serverContent: { outputTranscription: { text: "I'll ask Hermes to check the weather for you now." } } })
  s.serve({ serverContent: { turnComplete: true } })
  assert.equal(nudges(), 1)
  s.serve({ serverContent: { outputTranscription: { text: 'Let me check that for you.' } } })
  s.serve({ serverContent: { turnComplete: true } })
  assert.equal(nudges(), 1, 'never loops')
  // a turn that did call the tool is left alone
  t.engine.sendText('and the news?')
  s.serve({ serverContent: { outputTranscription: { text: "I'll have Hermes look." } } })
  await call(s, 'list_threads', {})
  s.serve({ serverContent: { turnComplete: true } })
  assert.equal(nudges(), 1)
  await t.engine.stop()
})

test('promise detection ignores sign-offs', () => {
  const { harkPromisedAction } = loadEngine()
  for (const yes of ["I'll ask Hermes to check", 'Let me look that up', "I'm going to have Hermes search", 'I will get Hermes to run it']) {
    assert.ok(harkPromisedAction(yes), yes)
  }
  for (const no of ['Let me know if you need anything else.', "I'll be here.", 'Hermes checked and it is green.', 'Sure, ask away.']) {
    assert.ok(!harkPromisedAction(no), no)
  }
})

test('a Thai promise is caught, a Thai report is not', () => {
  const { harkPromisedAction } = loadEngine()
  for (const yes of ['เดี๋ยวเช็คให้นะ', 'เดี๋ยวจะไปถามให้เลย', 'กำลังจะเปิดให้ดู', 'จะลองหาข้อมูลให้นะ']) {
    assert.ok(harkPromisedAction(yes), yes)
  }
  for (const no of ['เช็คให้แล้วนะ', 'เดี๋ยวก่อนนะ', 'จะเอาอะไรอีกไหม', 'เปิดให้ดูแล้ว']) {
    assert.ok(!harkPromisedAction(no), no)
  }
})

test('a long job is narrated while it runs, at most once per window', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const { noteProgress, progress, flushNotices } = t.engine._test
  Object.assign(progress, { minAge: 0, gap: 0, max: 2 })
  const job = { id: 'd1', request: 'check the disk and report', startedAt: Date.now() - 60000, lastTool: 'terminal', toolCount: 2 }
  const said = () => s.sent.filter(f => /Progress only/.test(JSON.stringify(f))).length

  noteProgress(job)
  flushNotices()
  assert.equal(said(), 1)

  Object.assign(progress, { gap: 60000 })
  noteProgress(job)
  flushNotices()
  assert.equal(said(), 1, 'never twice inside the window')

  Object.assign(progress, { gap: 0 })
  noteProgress(job)
  flushNotices()
  assert.equal(said(), 2)

  noteProgress(job)
  flushNotices()
  assert.equal(said(), 2, 'never floods a job')
  await t.engine.stop()
})

test('a long answer is previewed while it is still being written, twice at most', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const { notePartial, progress, flushNotices } = t.engine._test
  Object.assign(progress, { partialAge: 0, partialGap: 0, partialMax: 2 })
  const job = { id: 'd9', request: 'summarise the report', startedAt: Date.now() - 60000, partial: 'x'.repeat(240) }
  const said = () => s.sent.filter(f => /not the final answer/.test(JSON.stringify(f))).length

  notePartial(job)
  flushNotices()
  assert.equal(said(), 1)

  notePartial(job)
  flushNotices()
  assert.equal(said(), 2)

  notePartial(job)
  flushNotices()
  assert.equal(said(), 2, 'a job previews at most twice')

  notePartial({ id: 'd10', request: 'tiny', startedAt: Date.now() - 60000, partial: 'short' })
  flushNotices()
  assert.equal(said(), 2, 'a stub answer is not worth saying')
  await t.engine.stop()
})

test('a job that just started is not narrated yet', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const { noteProgress, progress, flushNotices } = t.engine._test
  Object.assign(progress, { minAge: 8000, gap: 0, max: 4 })
  noteProgress({ id: 'd2', request: 'quick one', startedAt: Date.now(), lastTool: 'read_thread', toolCount: 1 })
  flushNotices()
  assert.equal(s.sent.filter(f => /Progress only/.test(JSON.stringify(f))).length, 0)
  await t.engine.stop()
})

test('the name Hermes survives mishearing in the transcript', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  t.sockets()[0].serve({ serverContent: { inputTranscription: { text: 'Hey Armies, ask Hermies something' } } })
  await tick(5)
  assert.match(t.engine.snapshot().transcript.at(-1).text, /Hey Hermes, ask Hermes something/)
  await t.engine.stop()
})

test('the orb is one fixed set of dots that never jumps', () => {
  const { harkCreateOrb } = loadEngine()
  const orb = harkCreateOrb()
  let points = []
  const g = { clearRect: () => { points = [] }, beginPath() {}, fill() {}, arc: (x, y) => points.push([x, y]), globalAlpha: 1, fillStyle: '' }
  const names = ['terminal', 'web_search', 'read_file', 'mcp_tool']
  const frame = (working, tools) => orb.draw(g, 336, { input: 0.2, output: 0.4, phase: 'live', working, tools, names: names.slice(0, tools), color: '#25f', reduced: false })
  const spread = () => Math.max(...points.map(([x, y]) => Math.hypot(x - 168, y - 168)))
  frame(false, 0)
  const count = points.length
  const sphere = spread()
  let widest = 0
  const run = (frames, working, tools) => {
    for (let i = 0; i < frames; i += 1) {
      const before = points
      frame(working, tools)
      assert.equal(points.length, count, 'no dot is ever added or removed')
      widest = Math.max(widest, ...points.map(([x, y], n) => Math.hypot(x - before[n][0], y - before[n][1])))
    }
  }
  run(240, true, 0)
  assert.ok(spread() > sphere, 'dots reach out to the circles')
  for (let tools = 1; tools <= names.length; tools += 1) run(tools === 3 ? 30 : 240, true, tools) // the third arrives mid-trip
  run(240, true, 4)
  run(300, false, 0)
  assert.ok(widest < 16, `every dot moves continuously, widest step ${widest.toFixed(1)}`)
  assert.ok(spread() < sphere * 1.1, 'and they regroup into the sphere')
})

test('the real Hermes tools each get a fitting symbol', () => {
  const { harkSymbolFor, harkSample } = loadEngine()
  const expected = {
    terminal: 'terminal', read_terminal: 'terminal', process_manage: 'terminal', execute_code: 'code',
    read_file: 'file', write_file: 'edit', patch: 'edit', search_files: 'search', x_search: 'search',
    web_search: 'web', web_extract: 'web', browser_cdp: 'browser', browser_exec: 'browser', browser_vault: 'browser',
    computer_use: 'pointer', gui_tour: 'pointer', desktop_preview: 'screen', focus_pane: 'screen', set_theme: 'screen', read_window_below: 'screen',
    image_generate: 'image', vision_analyze: 'eye', video_analyze: 'video', video_generate: 'video', xai_video_edit: 'video', text_to_speech: 'audio',
    memory: 'memory', session_search: 'memory', skill_manage: 'skill', skills_list: 'skill', skill_view: 'skill', manage_catalog: 'skill',
    todo_list: 'todo', cronjob_manage: 'clock', mobile_alarm: 'clock', mobile_reminder: 'calendar', mobile_calendar: 'calendar', mobile_status: 'phone',
    kanban_create: 'board', kanban_show: 'board', delegate_task: 'agent', mixture_of_agents: 'agent', clarify: 'question',
    send_message: 'message', react_to_message: 'message', message_thread: 'message', discord_admin: 'message', yb_send_dm: 'message',
    feishu_doc_read: 'folder', feishu_drive_add_comment: 'message', drive_preview: 'folder', ha_call_service: 'home',
    mcp_github_list_issues: 'mcp', manage_connections: 'mcp', something_new: 'tool'
  }
  for (const [name, symbol] of Object.entries(expected)) {
    assert.equal(harkSymbolFor(name), symbol, name)
    assert.equal(harkSample(symbol, 132).length, 132)
    assert.ok(harkSample(symbol, 132).every(([x, y]) => Math.abs(x) <= 1 && Math.abs(y) <= 1), `${symbol} stays inside its circle`)
  }
})

test('a refused tool turns red on the orb without moving a dot', () => {
  const { harkCreateOrb } = loadEngine()
  const orb = harkCreateOrb()
  let points = 0
  const fills = []
  const g = { clearRect: () => { points = 0; fills.length = 0 }, beginPath() {}, fill() { fills.push(g.fillStyle) }, arc: () => { points += 1 }, globalAlpha: 1, fillStyle: '' }
  const frame = (working, tools, names) => orb.draw(g, 336, { input: 0, output: 0, phase: 'live', working, tools, names, color: '#25f', danger: '#d00', reduced: false })
  frame(false, 0, [])
  const count = points
  for (let i = 0; i < 300; i += 1) frame(true, 1, ['!read_file'])
  assert.equal(points, count)
  assert.ok(fills.includes('#d00'), 'the symbol is red once it lands')
})

test('the call uses the profile name for the agent', async () => {
  const t = makeEngine({ agentName: 'Reach' })
  await t.engine.start({})
  await tick(5)
  assert.equal(t.engine.snapshot().agentName, 'Reach')
  await t.engine.stop()
})

test('an approval is spoken and only the user can answer it', async () => {
  const gateway = fakeGateway()
  const t = makeEngine({ gateway, voiceApproval: true })
  await t.engine.start({})
  await tick(5)
  const { runTool, state, handleFrame } = t.engine._test
  state.delegation = { id: 'd1', sessionId: 's1', status: 'working', request: 'clean up', toolCount: 0 }
  const answers = []
  const say = text => handleFrame({ serverContent: { inputTranscription: { text } } })
  t.env_rpc = answers
  t.engine._test.syncApproval([{ request_id: 'a1', command: 'rm -rf /tmp/x', description: 'recursive delete' }])
  assert.equal(state.delegation.approval.id, 'a1')
  say('approve... no wait')
  await new Promise(r => setTimeout(r, 900))
  assert.ok(state.delegation.approval, 'a hedged answer does nothing')
  say(' ')
  state.modelSpeaking = true
  state.transcript.push({ id: 'x', role: 'user', text: 'approve', ts: 0, final: true })
  t.engine._test.listenForApproval()
  await new Promise(r => setTimeout(r, 900))
  assert.ok(state.delegation.approval, 'nothing counts while the voice is speaking')
  state.modelSpeaking = false
  t.engine._test.listenForApproval()
  state.transcript.push({ id: 'y', role: 'assistant', text: 'Okay.', ts: 0, final: false })
  await new Promise(r => setTimeout(r, 900))
  assert.equal(state.delegation.approval, null, 'the voice replying first does not lose the answer')
  assert.deepEqual(gateway.calls.filter(c => c.method === 'approval.respond').map(c => c.params.choice), ['once'])
  await t.engine.stop()
})

test('a voice approval reaches the server queue when the host has no rpc', async () => {
  // The standalone app has no host RPC: a parked tool lives on the server, so the answer must
  // go to /approvals/answer or the block never closes and the tool never runs.
  const t = makeEngine({ voiceApproval: true, noRpc: true })
  await t.engine.start({})
  await tick(5)
  const { state, syncApproval } = t.engine._test
  state.delegation = { id: 'd1', sessionId: 's1', status: 'working', request: 'clean up', toolCount: 0 }
  syncApproval([{ request_id: 'a1', command: 'write a.md', description: 'tier 2 write', tier: 2 }])
  assert.equal(state.delegation.approval.id, 'a1')
  state.transcript.push({ id: 'v1', role: 'user', text: 'approve', ts: 0, final: true })
  t.engine._test.listenForApproval()
  await new Promise(r => setTimeout(r, 900))
  assert.deepEqual(t.approvalAnswers.at(-1), { id: 'a1', approve: true, source: 'voice' })
  assert.equal(state.delegation.approval, null, 'the block clears once the server has the answer')
  await t.engine.stop()
})

test('with AirPods Approvals, the voice offers nod or shake and hears a gesture answer', async () => {
  const gateway = fakeGateway()
  const t = makeEngine({ gateway })
  t.engine._env_gestures = true
  await t.engine.start({})
  await tick(5)
  const { state, syncApproval, gestureAnswered, flushNotices } = t.engine._test
  state.delegation = { id: 'd1', sessionId: 's1', status: 'working', request: 'clean up', toolCount: 0 }
  syncApproval([{ request_id: 'a1', command: 'rm -rf ./build', description: 'recursive delete' }])
  const noticeText = () => t.sockets().flatMap(s => s.sent).map(f => JSON.stringify(f)).join(' ')
  flushNotices && flushNotices()
  await tick(20)
  assert.match(noticeText(), /nod to approve or shake their head to deny/)
  assert.match(noticeText(), /Can I clear out the old build folder/)
  // Hermes takes the nod (the approval disappears), then AirPods Approvals reports it.
  syncApproval([])
  gestureAnswered('a1', 'once')
  await new Promise(r => setTimeout(r, 1700))
  flushNotices && flushNotices()
  await tick(20)
  assert.match(noticeText(), /nodded to approve/)
  assert.doesNotMatch(noticeText(), /answered elsewhere/)
  assert.equal(gateway.calls.filter(c => c.method === 'approval.respond').length, 0, 'the call never answers for it')
  assert.ok(state.activity.some(a => a.label === 'Approved'))
  await t.engine.stop()
})

test('without a gesture report, a vanished approval is still called answered elsewhere', async () => {
  const gateway = fakeGateway()
  const t = makeEngine({ gateway })
  await t.engine.start({})
  await tick(5)
  const { state, syncApproval, flushNotices } = t.engine._test
  state.delegation = { id: 'd1', sessionId: 's1', status: 'working', request: 'clean up', toolCount: 0 }
  syncApproval([{ request_id: 'a1', command: 'rm -rf ./build' }])
  const noticeText = () => t.sockets().flatMap(s => s.sent).map(f => JSON.stringify(f)).join(' ')
  await tick(20)
  assert.doesNotMatch(noticeText(), /nod/)
  syncApproval([])
  await new Promise(r => setTimeout(r, 1700))
  flushNotices && flushNotices()
  await tick(20)
  assert.match(noticeText(), /answered elsewhere/)
  await t.engine.stop()
})

test('notices show the news, not the instructions for the voice', () => {
  const { harkNoticeShown } = loadEngine()
  assert.equal(harkNoticeShown('[Hermes update] The user approved that request. Acknowledge it in a few words.'), 'The user approved that request.')
  assert.equal(harkNoticeShown('[Hermes update] The user nodded to approve that request, and Hermes has it. Acknowledge it in a word or two, like "Approved."'), 'The user nodded to approve that request, and Hermes has it.')
  assert.equal(harkNoticeShown("[Hermes update] Hermes needs the user's approval before it can do this: rm x. Ask it as one short, plain question, as if it's yours to do. Then say they can nod or shake. They can nod."), "Hermes needs the user's approval before it can do this: rm x.")
  assert.equal(harkNoticeShown("[Hermes update] Hermes needs the user's approval before it can do this: rm x. Say in one plain sentence what it wants to do and ask them to decide. You cannot approve it yourself."), "Hermes needs the user's approval before it can do this: rm x.")
  assert.equal(harkNoticeShown('[Hermes update] About your request “x”: Hermes replied: What should it say? Tell the user what that says, and only that. Say something was done only if it says so. If it asks a question, ask the user, then send their reply with ask_hermes, where last_task.'), 'About your request “x”: Hermes replied: What should it say?')
})

test('a voice message cannot answer an approval, and ending the call clears it', async () => {
  const gateway = fakeGateway()
  const t = makeEngine({ gateway })
  await t.engine.start({})
  await tick(5)
  const { state, CLIENT_TOOLS, syncApproval } = t.engine._test
  state.delegation = { id: 'd1', sessionId: 's1', status: 'working', request: 'clean up', toolCount: 0 }
  syncApproval([{ request_id: 'a1', command: 'rm -rf /tmp/x' }])
  const reply = await CLIENT_TOOLS.message_thread({ message: 'approve' })
  assert.equal(reply.status, 'not_sent')
  assert.equal((await CLIENT_TOOLS.message_thread({ message: 'The user approves the deletion.' })).status, 'not_sent')
  assert.ok(state.delegation.approval)
  await t.engine.stop()
  assert.equal(state.delegation.approval, null)
  assert.equal(t.engine.visual().working, false)
})

test('only the refused tool is red, and it clears when the work is done', async () => {
  const gateway = fakeGateway()
  const t = makeEngine({ gateway })
  await t.engine.start({})
  await tick(5)
  const { state, runTool, CLIENT_TOOLS } = t.engine._test
  await runTool({ id: '1', name: 'run_readonly', args: { command: 'cat .env', why: 'x' } })
  await CLIENT_TOOLS.ask_hermes({ request: 'check the containers' }, {})
  await tick(5)
  gateway.emit(state.delegation.sessionId, 'tool.start', { name: 'terminal' })
  await tick(5)
  assert.deepEqual(t.engine.visual().names, ['!terminal', 'terminal'])
  await t.engine.stop()
  assert.deepEqual(t.engine.visual(), { working: false, tools: 0, names: [] })
})

test('the voice chooses a new session or the last task', async () => {
  const gateway = fakeGateway()
  const t = makeEngine({ gateway })
  await t.engine.start({})
  await tick(5)
  const { state, CLIENT_TOOLS } = t.engine._test
  const finish = () => { state.delegation.status = 'done' }
  await CLIENT_TOOLS.ask_hermes({ request: 'first task', where: 'new' }, {})
  const first = state.delegation.sessionId
  finish()
  await CLIENT_TOOLS.ask_hermes({ request: 'a different task', where: 'new' }, {})
  const second = state.delegation.sessionId
  assert.notEqual(first, second)
  finish()
  await CLIENT_TOOLS.ask_hermes({ request: 'now shorten that', where: 'last_task' }, {})
  assert.equal(state.delegation.sessionId, second)
  await t.engine.stop()
})

test('a new session gets the request alone, a follow-up keeps the call transcript', async () => {
  const gateway = fakeGateway()
  const t = makeEngine({ gateway })
  await t.engine.start({})
  await tick(5)
  const { state, CLIENT_TOOLS } = t.engine._test
  state.transcript.push({ role: 'user', text: 'set an alarm' })
  const sent = () => gateway.calls.filter(c => c.method === 'prompt.submit').at(-1).params
  await CLIENT_TOOLS.ask_hermes({ request: 'search memory', where: 'new' }, {})
  assert.equal(sent().voice_context, '')
  state.delegation.status = 'done'
  await CLIENT_TOOLS.ask_hermes({ request: 'now shorten that', where: 'last_task' }, {})
  assert.match(sent().voice_context, /set an alarm/)
  await t.engine.stop()
})

test('a session the voice starts itself is created in the project folder', async () => {
  const gateway = fakeGateway()
  const t = makeEngine({ gateway, projectRoot: 'C:/Users/dev/Workspace/sample-project' })
  await t.engine.start({})
  await tick(5)
  const { CLIENT_TOOLS } = t.engine._test
  await CLIENT_TOOLS.ask_hermes({ request: 'update the deck', where: 'new' }, {})
  const created = gateway.calls.find(c => c.method === 'session.create')
  assert.deepEqual(created.params, { cwd: 'C:/Users/dev/Workspace/sample-project', cwd_explicit: true })
  await t.engine.stop()
})

test('with no project folder the new session is created the way it always was', async () => {
  const gateway = fakeGateway()
  const t = makeEngine({ gateway })
  await t.engine.start({})
  await tick(5)
  const { CLIENT_TOOLS } = t.engine._test
  await CLIENT_TOOLS.ask_hermes({ request: 'update the deck', where: 'new' }, {})
  const created = gateway.calls.find(c => c.method === 'session.create')
  assert.deepEqual(created.params, {})
  await t.engine.stop()
})

test('the stage says how many jobs are running', () => {
  const { harkPhaseLabel } = loadEngine()
  const job = { status: 'working' }
  assert.equal(harkPhaseLabel({ phase: 'live', jobs: [job, job] }), '2 jobs running')
  assert.equal(harkPhaseLabel({ phase: 'live', jobs: [job], delegation: { status: 'working' }, agentName: 'Hermes' }), 'Hermes is working')
  assert.equal(harkPhaseLabel({ phase: 'ending', jobs: [job] }), 'Ending…')
})

test('an approval arrives by polling, so a surface with no host prompt still works', async () => {
  installBrowserFakes()
  const gateway = fakeGateway()
  const t = makeEngine({ gateway, voiceApproval: true })
  await t.engine.start({})
  const s = t.sockets()[0]
  await call(s, 'ask_hermes', { request: 'clean the docker images', where: 'new' })
  const job = t.engine.snapshot().jobs.at(-1)

  // The gateway holds an approval; nothing is pushed to this client (the dashboard's case).
  gateway.state.approvals = [{ request_id: 'a9', command: 'docker rm web', description: 'stop the container' }]
  await new Promise(r => setTimeout(r, 2600))

  const seen = t.engine.snapshot().jobs.find(j => j.id === job.id)
  assert.equal(seen.approval.id, 'a9')
  assert.equal(t.gateway.calls.filter(c => c.method === 'approval.pending').length > 0, true)
  await t.engine.stop()
})

test('a stale resumption handle does not end the call', async () => {
  installBrowserFakes()
  const t = makeEngine({ sessionFails: 1, sessionSkip: 1 })
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ sessionResumptionUpdate: { resumable: true, newHandle: 'h-old' } })
  s.serve({ serverContent: { outputTranscription: { text: 'We were talking about the deck.' } } })
  s.serve({ serverContent: { turnComplete: true } })
  s.serve({ goAway: {} })

  await new Promise(r => setTimeout(r, 1800))
  const mints = t.restCalls.filter(c => c.path === '/session')
  const retry = mints[mints.length - 1]
  assert.equal(retry.body.resume_handle, '', 'the dead handle is dropped')
  assert.match(retry.body.context.carry_over || '', /deck/, 'the conversation is carried instead')
  assert.equal(t.engine.snapshot().phase, 'live')
  await t.engine.stop()
})

test('a call that dropped keeps the conversation for the next one', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  s.serve({ serverContent: { inputTranscription: { text: 'remember the blue folder' } } })
  s.serve({ serverContent: { turnComplete: true } })
  await t.engine.stop()
  await t.engine.start({})
  const mint = t.restCalls.filter(c => c.path === '/session').at(-1)
  assert.match(mint.body.context.carry_over || '', /blue folder/)
  assert.ok(t.engine.snapshot().transcript.some(row => /blue folder/.test(row.text)))
  await t.engine.stop()
})

test('the settings line is honest about an older backend', () => {
  const { harkSettingsModel } = loadEngine()
  const old = harkSettingsModel({ ok: true, settings: { persona: 'mika', custom_personas: {} } })
  assert.equal(old.ready, false)
  assert.equal(old.stale, true)
  assert.match(old.line, /restart the gateway/)

  const now = harkSettingsModel({
    ok: true,
    settings: { persona: 'mika', custom_personas: { mika: 'sharp' } },
    memory: { choice: 'auto', effective: 'memcore', options: ['auto', 'native', 'memcore', 'off'], project: 'default' }
  })
  assert.equal(now.ready, true)
  assert.equal(now.stale, false)
  assert.equal(now.line, 'Settings · persona mika · memory memcore (default)')
  assert.deepEqual(now.names, ['mika'])
})

test('a missing route tells the user to restart the gateway', () => {
  const { harkWriteError } = loadEngine()
  assert.match(harkWriteError(new Error('404 Not Found')), /restart the gateway/i)
  assert.equal(harkWriteError(new Error('voice must be a str')), 'voice must be a str')
})

test('harkPlain strips markdown for speech', () => {
  const { harkPlain } = loadEngine()
  assert.equal(harkPlain('## Done\n- **one** `two`\n[link](http://x)'), 'Done • one two link')
})

test('two jobs run at once on different chats and are reported separately', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const a = await call(s, 'ask_hermes', { request: 'watch the server', where: 'new' })
  const b = await call(s, 'ask_hermes', { request: 'draft the email', where: 'new' })
  assert.equal(a.status, 'started')
  assert.equal(b.status, 'started')

  const snap = t.engine.snapshot()
  const working = snap.jobs.filter(j => j.status === 'working')
  assert.equal(working.length, 2, 'both jobs are tracked')

  const list = await call(s, 'check_hermes', {})
  assert.equal(list.status, 'working')
  assert.equal(list.jobs.length, 2)

  t.gateway.emit(working[0].sessionId, 'message.complete', { text: 'the server is green', status: 'complete' })
  const after = t.engine.snapshot()
  assert.equal(after.jobs.filter(j => j.status === 'working').length, 1, 'the other keeps running')
  assert.equal(after.delegation.request, 'draft the email', 'the stage shows the newest job')
  await t.engine.stop()
})

test('cancelling one job leaves the other running', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  await call(s, 'ask_hermes', { request: 'watch the server', where: 'new' })
  await call(s, 'ask_hermes', { request: 'draft the email', where: 'new' })
  const jobs = t.engine.snapshot().jobs.filter(j => j.status === 'working')

  const which = await call(s, 'cancel_hermes', {})
  assert.equal(which.status, 'which')
  assert.equal(which.jobs.length, 2)

  const stopped = await call(s, 'cancel_hermes', { job: jobs[0].id })
  assert.equal(stopped.status, 'stopped')
  const interrupts = t.gateway.calls.filter(c => c.method === 'session.interrupt')
  assert.deepEqual(interrupts.map(c => c.params.session_id), [jobs[0].sessionId])
  assert.equal(t.engine.snapshot().jobs.filter(j => j.status === 'working').length, 1)
  await t.engine.stop()
})
test('a finished turn reports its latency, first audio and tool wait', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  const pcm = Buffer.alloc(4800).toString('base64')
  s.serve({ serverContent: { inputTranscription: { text: 'run the check' } } })
  s.serve({ toolCall: { functionCalls: [{ id: 't1', name: 'list_threads', args: {} }] } })
  await tick(50)
  s.serve({ serverContent: { modelTurn: { parts: [{ inlineData: { mimeType: 'audio/pcm;rate=24000', data: pcm } }] } } })
  s.serve({ serverContent: { turnComplete: true } })
  await tick(50)
  t.engine._test.flushEvents()
  const turn = t.loggedEvents().filter(b => b.event === 'turn.end').at(-1)
  assert.ok(turn, 'turn.end event missing')
  assert.ok(turn.ms >= 0)
  assert.equal(typeof turn.first_audio_ms, 'number')
  assert.ok(turn.tool_wait_ms >= 0)
  await t.engine.stop()
})

test('a tool start blips unless the session says quiet', async () => {
  const FakeCtx = installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  await call(s, 'list_threads', {})
  assert.ok(FakeCtx.instances.some(c => c.oscillators >= 1), 'no blip for a tool start')
  await t.engine.stop()

  const before = FakeCtx.instances.reduce((n, c) => n + (c.oscillators || 0), 0)
  const quiet = makeEngine({ sessionExtras: { tool_earcon: false } })
  await quiet.engine.start({})
  await call(quiet.sockets()[0], 'list_threads', {})
  const after = FakeCtx.instances.reduce((n, c) => n + (c.oscillators || 0), 0)
  assert.equal(after, before, 'blipped despite tool_earcon false')
  await quiet.engine.stop()
})

test('approval polling comes back on the next call in the same engine', async () => {
  installBrowserFakes()
  const gateway = fakeGateway()
  const t = makeEngine({ gateway, voiceApproval: true })

  await t.engine.start({})
  await call(t.sockets()[0], 'ask_hermes', { request: 'clean the docker images', where: 'new' })
  await new Promise(r => setTimeout(r, 2600))
  assert.ok(t.gateway.calls.some(c => c.method === 'approval.pending'), 'the first call never polled')
  await t.engine.stop()

  // A stale interval handle used to leave the second call polling for approvals forever.
  gateway.calls.length = 0
  await t.engine.start({})
  await call(t.sockets()[1], 'ask_hermes', { request: 'prune the build cache', where: 'new' })
  gateway.state.approvals = [{ request_id: 'b2', command: 'rm -rf build', description: 'drop the build output' }]
  await new Promise(r => setTimeout(r, 2600))

  const job = t.engine.snapshot().jobs.at(-1)
  assert.equal(job.approval && job.approval.id, 'b2', 'the second call did not poll for approvals')
  await t.engine.stop()
})

test('v3 canonical tool names each map to a fitting orb symbol', () => {
  const { harkSymbolFor, harkSample } = loadEngine()
  const expected = {
    screen: 'screen',
    act: 'pointer',
    files: 'file',
    shell: 'terminal',
    mission: 'agent',
    web: 'web',
    memory: 'memory',
    plugin: 'mcp',
    evolve: 'skill',
    dictate: 'audio'
  }
  for (const [name, symbol] of Object.entries(expected)) {
    assert.equal(harkSymbolFor(name), symbol, `v3 tool ${name}`)
    assert.equal(harkSample(symbol, 44).length, 44)
  }
})

test('Living Orb renders all 4 skins, liquid RGB transitions, cursor parallax, and tier4 double halo', () => {
  const { harkCreateOrb } = loadEngine()
  const skins = ['obsidian-mist', 'liquid-aurora', 'acoustic-rings', 'constellation']
  const moods = ['idle', 'listening', 'speaking', 'thinking', 'dictate', 'tier4', 'muted', 'error']

  for (const skin of skins) {
    const orb = harkCreateOrb()
    let fills = 0
    let strokes = 0
    let ellipses = 0
    const colors = new Set()
    const g = {
      clearRect() {},
      beginPath() {},
      moveTo() {},
      lineTo() {},
      arc() {},
      ellipse() { ellipses += 1 },
      fill() { fills += 1; if (typeof g.fillStyle === 'string') colors.add(g.fillStyle) },
      stroke() { strokes += 1 },
      createRadialGradient() { return { addColorStop() {} } },
      globalAlpha: 1,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1
    }
    let now = 0
    for (const mood of moods) {
      for (let i = 0; i < 6; i += 1) {
        now += 16.67
        orb.draw(g, 280, {
          input: mood === 'listening' ? 0.55 : 0.05,
          output: mood === 'speaking' ? 0.6 : 0.05,
          phase: mood === 'error' ? 'error' : 'live',
          working: mood === 'thinking',
          tools: mood === 'thinking' ? 2 : 0,
          names: ['mission', 'files'],
          skin,
          mood,
          theme: i % 2 === 0 ? 'dark' : 'light',
          pointerX: 0.45,
          pointerY: -0.35,
          color: '#e4e7ee',
          reduced: false,
          now
        })
      }
    }
    assert.ok(fills > 0, `${skin} draws filled geometry`)
    assert.ok(colors.size > 3, `${skin} performs smooth RGB color transitions`)
    if (skin !== 'obsidian-mist') {
      assert.ok(strokes > 0, `${skin} draws strokes`)
    }
    assert.ok(ellipses >= 2, `${skin} renders tier4 double halo / ripples`)
  }

  // Verify liquid RGB transition does not snap in 1 frame.
  const orbLerp = harkCreateOrb()
  const sampled = []
  const gMin = {
    clearRect() {},
    beginPath() {},
    arc() {},
    fill() { sampled.push(gMin.fillStyle) },
    globalAlpha: 1,
    fillStyle: ''
  }
  orbLerp.draw(gMin, 280, { input: 0, output: 0, phase: 'idle', working: false, tools: 0, names: [], color: '#e4e7ee', mood: 'idle', now: 0 })
  const firstColor = sampled.at(-1)
  sampled.length = 0
  orbLerp.draw(gMin, 280, { input: 0, output: 0, phase: 'error', working: false, tools: 0, names: [], color: '#e4e7ee', mood: 'error', now: 16.67 })
  const nextColor = sampled.at(-1)
  assert.notEqual(nextColor, firstColor, 'color starts moving smoothly on mood change')
  assert.notEqual(nextColor, 'rgb(242,108,114)', 'color lerps smoothly instead of snapping in 1 frame')
})

test('Living Orb semantic gestures: scanning, typing, mission rim dots, waiting bob, pass/fail pulses, and gesturesEnabled=false', () => {
  const { harkCreateOrb } = loadEngine()
  const makeRec = () => {
    const rec = { lines: [], arcs: [], ellipses: [], strokes: [], fills: [] }
    let lastMove = null
    const g = {
      clearRect() {},
      beginPath() {},
      moveTo(x, y) { lastMove = [x, y] },
      lineTo(x, y) { if (lastMove) rec.lines.push([lastMove[0], lastMove[1], x, y]); lastMove = [x, y] },
      arc(x, y, r, s, e) { rec.arcs.push({ x, y, r, s, e }) },
      ellipse(x, y, rx, ry) { rec.ellipses.push({ x, y, rx, ry }) },
      fill() { rec.fills.push({ style: g.fillStyle, alpha: g.globalAlpha }) },
      stroke() { rec.strokes.push({ style: g.strokeStyle, alpha: g.globalAlpha, lw: g.lineWidth }) },
      createRadialGradient() { return { addColorStop() {} } },
      globalAlpha: 1,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1
    }
    return { g, rec }
  }
  const base = { input: 0, output: 0, phase: 'idle', working: false, tools: 0, names: [], color: '#e4e7ee', skin: 'obsidian-mist', mood: 'idle', reduced: false, intensity: 100, expressive: true }

  // 1. scanning: draws horizontal luminous scan line sweeping top-to-bottom.
  {
    const orb = harkCreateOrb()
    const a = makeRec()
    orb.draw(a.g, 280, { ...base, gesture: 'scanning', now: 0 })
    const b = makeRec()
    orb.draw(b.g, 280, { ...base, gesture: 'scanning', now: 500 })
    assert.ok(a.rec.lines.length >= 2, 'scanning draws horizontal scan strokes')
    assert.ok(a.rec.lines.every(([, y1, , y2]) => Math.abs(y1 - y2) < 1e-6), 'scan line is horizontal')
    assert.notEqual(a.rec.lines[0][1], b.rec.lines[0][1], 'scan line sweeps vertically over time')
    assert.ok(a.rec.strokes.some(st => st.style === 'rgb(110,232,246)'), 'scan line uses cyan luminous glow')
  }

  // 2. typing: draws directional right-hemisphere ripple arcs.
  {
    const orb = harkCreateOrb()
    const r = makeRec()
    orb.draw(r.g, 280, { ...base, gesture: 'typing', now: 200 })
    const rightArcs = r.rec.arcs.filter(a => a.x > 140 && Math.abs(a.s + 0.78) < 0.05 && Math.abs(a.e - 0.78) < 0.05)
    assert.ok(rightArcs.length >= 1, 'typing draws directional right-hemisphere ripple arcs')
    assert.ok(r.rec.strokes.length >= 1, 'typing strokes directional ripples')
  }

  // 3. missionStep / missionTotal rim dots along lower outer arc.
  {
    const orbPlain = harkCreateOrb()
    const plain = makeRec()
    orbPlain.draw(plain.g, 280, { ...base, now: 100 })

    const orbMission = harkCreateOrb()
    const m = makeRec()
    orbMission.draw(m.g, 280, { ...base, missionStep: 3, missionTotal: 5, now: 100 })
    const extraArcs = m.rec.arcs.length - plain.rec.arcs.length
    assert.equal(extraArcs, 5, 'renders 5 mission rim dots for missionTotal=5')
    assert.ok(m.rec.ellipses.length > plain.rec.ellipses.length, 'active mission dot gets subtle outer ring')
    assert.ok(m.rec.strokes.length >= 2, 'pending dots and active ring use strokes')
  }

  // 4. waiting / tier4: gentle vertical nudge/bob + warm amber double lock ring.
  {
    const orb = harkCreateOrb()
    const f0 = makeRec()
    orb.draw(f0.g, 280, { ...base, gesture: 'waiting', now: 0 })
    let now = 0
    for (let i = 0; i < 15; i += 1) {
      now += 40
      orb.draw(makeRec().g, 280, { ...base, gesture: 'waiting', now })
    }
    const f1 = makeRec()
    orb.draw(f1.g, 280, { ...base, gesture: 'waiting', now: now + 40 })
    const lockRings = f1.rec.ellipses.filter(e => e.rx > 90 && e.rx < 140)
    assert.ok(lockRings.length >= 2, 'waiting draws warm amber double lock ring')
    assert.ok(Math.abs(lockRings[0].y - 140) > 0.5, 'waiting applies vertical bob offset')
    assert.ok(Math.abs(lockRings[0].y - 140) <= 280 * 0.012 + 0.01, 'bob amplitude bounded by w * 0.012')
  }

  // 5. pass: brief 900ms emerald bloom ring that expires cleanly.
  {
    const orb = harkCreateOrb()
    const r0 = makeRec()
    orb.draw(r0.g, 280, { ...base, gesture: 'pass', now: 0 })
    assert.ok(r0.rec.strokes.some(st => st.style === 'rgb(61,214,140)'), 'pass draws emerald bloom ring')
    let now = 0
    for (let i = 0; i < 25; i += 1) {
      now += 45
      orb.draw(makeRec().g, 280, { ...base, gesture: 'pass', now })
    }
    const after = makeRec()
    orb.draw(after.g, 280, { ...base, gesture: 'pass', now: now + 45 })
    assert.ok(!after.rec.strokes.some(st => st.style === 'rgb(61,214,140)'), 'emerald bloom finishes after 900ms')
  }

  // 6. fail: brief 550ms 2-beat horizontal crimson micro-shake that expires cleanly.
  {
    const orb = harkCreateOrb()
    orb.draw(makeRec().g, 280, { ...base, gesture: 'fail', now: 0 })
    const r1 = makeRec()
    orb.draw(r1.g, 280, { ...base, gesture: 'fail', now: 50 })
    assert.ok(r1.rec.strokes.some(st => st.style === 'rgb(241,106,106)'), 'fail draws crimson pulse ring')
    const failRing = r1.rec.ellipses.find(e => e.rx > 85)
    assert.ok(failRing && Math.abs(failRing.x - 140) > 0.5, 'fail applies horizontal micro-shake offset')
    let now = 50
    for (let i = 0; i < 16; i += 1) {
      now += 45
      orb.draw(makeRec().g, 280, { ...base, gesture: 'fail', now })
    }
    const after = makeRec()
    orb.draw(after.g, 280, { ...base, gesture: 'fail', now: now + 45 })
    assert.ok(!after.rec.strokes.some(st => st.style === 'rgb(241,106,106)'), 'crimson pulse finishes after 550ms')
  }

  // 7. gesturesEnabled: false skips all gesture overlays cleanly.
  {
    const orbDisabled = harkCreateOrb()
    const off = makeRec()
    orbDisabled.draw(off.g, 280, { ...base, gesture: 'scanning', missionStep: 2, missionTotal: 5, gesturesEnabled: false, expressive: true, now: 100 })
    const orbClean = harkCreateOrb()
    const clean = makeRec()
    orbClean.draw(clean.g, 280, { ...base, now: 100 })
    assert.equal(off.rec.lines.length, 0, 'no scan line when gesturesEnabled=false')
    assert.equal(off.rec.strokes.length, clean.rec.strokes.length, 'no gesture strokes when gesturesEnabled=false')
    assert.equal(off.rec.arcs.length, clean.rec.arcs.length, 'no mission rim dots when gesturesEnabled=false')
  }
})


test('Living Orb A+B: expressive gates overlays and intensity dims or hides the orb', () => {
  const { harkCreateOrb } = loadEngine()
  const makeRec = () => {
    const rec = { lines: [], arcs: [], ellipses: [], strokes: [], fills: [] }
    let lastMove = null
    const g = {
      clearRect() {}, beginPath() {},
      moveTo(x, y) { lastMove = [x, y] },
      lineTo(x, y) { if (lastMove) rec.lines.push([lastMove[0], lastMove[1], x, y]); lastMove = [x, y] },
      arc(x, y, r, s, e) { rec.arcs.push({ x, y, r, s, e }) },
      ellipse(x, y, rx, ry) { rec.ellipses.push({ x, y, rx, ry }) },
      fill() { rec.fills.push({ style: g.fillStyle, alpha: g.globalAlpha }) },
      stroke() { rec.strokes.push({ style: g.strokeStyle, alpha: g.globalAlpha, lw: g.lineWidth }) },
      createRadialGradient() { return { addColorStop() {} } },
      globalAlpha: 1, fillStyle: '', strokeStyle: '', lineWidth: 1
    }
    return { g, rec }
  }
  const base = { input: 0, output: 0, phase: 'idle', working: false, tools: 0, names: [], color: '#e4e7ee', skin: 'constellation', mood: 'thinking', reduced: false, now: 100 }

  const expressiveOrb = harkCreateOrb()
  const a = makeRec()
  expressiveOrb.draw(a.g, 280, { ...base, expressive: true, intensity: 100, gesture: 'scanning', missionStep: 2, missionTotal: 4 })
  assert.ok(a.rec.lines.some(([, y1, , y2]) => Math.abs(y1 - y2) < 1e-6), 'expressive mode draws the scan overlay')
  assert.ok(a.rec.strokes.length > 0, 'expressive mode draws overlay strokes')
  assert.ok(a.rec.fills.length > 0, 'expressive mode draws the constellation dots')

  const calmOrb = harkCreateOrb()
  const b = makeRec()
  calmOrb.draw(b.g, 280, { ...base, expressive: false, intensity: 55, gesture: 'scanning', missionStep: 2, missionTotal: 4 })
  assert.equal(b.rec.lines.length, 0, 'calm mode suppresses the scan overlay')
  assert.ok(b.rec.fills.length > 0, 'calm mode still draws the core orb')
  const calmAlphas = b.rec.fills.map(f => f.alpha).sort((x, y) => x - y)
  const calmMedian = calmAlphas[Math.floor(calmAlphas.length / 2)]
  assert.ok(calmMedian <= 0.55, 'calm intensity dims the median fill alpha')

  const hiddenOrb = harkCreateOrb()
  const c = makeRec()
  hiddenOrb.draw(c.g, 280, { ...base, expressive: true, intensity: 0, gesture: 'scanning' })
  assert.equal(c.rec.fills.length, 0, 'intensity 0 draws no fills')
  assert.equal(c.rec.strokes.length, 0, 'intensity 0 draws no strokes')
  assert.equal(c.rec.arcs.length, 0, 'intensity 0 draws no arcs')

  const nanOrb = harkCreateOrb()
  const d = makeRec()
  nanOrb.draw(d.g, 280, { ...base, intensity: NaN })
  assert.ok(d.rec.fills.length > 0, 'NaN intensity falls back to full strength')
})

test('Tier 4 / click_only edit strictly ignores voice approval and only accepts ui_click', async () => {
  installBrowserFakes()
  const t = makeEngine({ voiceApproval: true })
  await t.engine.start({})
  await tick(5)
  const { state, listenForApproval } = t.engine._test

  const say = text => {
    state.transcript.push({ id: `u-${text}-${Math.random()}`, role: 'user', text, ts: 0, final: true })
    listenForApproval()
  }

  // Case 1: tier >= 4
  state.editApproval = { id: 'e-t4', path: 'hark_core.py', op: 'replace', line: 10, before: 'a', after: 'b', tier: 4 }
  say('approve')
  await new Promise(resolve => setTimeout(resolve, 750))
  assert.equal(state.editApproval && state.editApproval.id, 'e-t4', 'voice approve must be ignored for tier 4 edit')
  assert.equal(t.editAnswers.length, 0)

  say('deny')
  await new Promise(resolve => setTimeout(resolve, 750))
  assert.equal(state.editApproval && state.editApproval.id, 'e-t4', 'voice deny must also be ignored for tier 4 edit')
  assert.equal(t.editAnswers.length, 0)

  // Direct voice-sourced answerEdit must also be blocked (defense in depth).
  await t.engine.answerEdit('approve', 'voice')
  assert.equal(state.editApproval && state.editApproval.id, 'e-t4', 'direct voice source rejected for tier 4 edit')
  assert.equal(t.editAnswers.length, 0)

  // Explicit ui_click succeeds.
  await t.engine.answerEdit('approve', 'ui_click')
  assert.equal(state.editApproval, null)
  assert.deepEqual(t.editAnswers.at(-1), { id: 'e-t4', approve: true, source: 'ui_click', approval_proof: 'proof-e1' })

  // Case 2: click_only === true (even with lower tier)
  state.editApproval = { id: 'e-co', path: 'secret.txt', op: 'replace', line: 1, before: 'x', after: 'y', tier: 2, click_only: true }
  say('ตกลง')
  await new Promise(resolve => setTimeout(resolve, 750))
  assert.equal(state.editApproval && state.editApproval.id, 'e-co', 'Thai voice approve ignored when click_only is true')
  assert.equal(t.editAnswers.length, 1)

  await t.engine.answerEdit('deny', 'ui_click')
  assert.equal(state.editApproval, null)
  assert.deepEqual(t.editAnswers.at(-1), { id: 'e-co', approve: false, source: 'ui_click', approval_proof: 'proof-e1' })
  await t.engine.stop()
})

test('Tier 4 / click_only delegation approval strictly ignores voice and sends click-only notice', async () => {
  installBrowserFakes()
  const gateway = fakeGateway()
  const t = makeEngine({ gateway, voiceApproval: true })
  await t.engine.start({})
  await tick(5)
  const { state, syncApproval, listenForApproval, flushNotices } = t.engine._test
  state.delegation = { id: 'd1', sessionId: 's1', status: 'working', request: 'delete production data', toolCount: 0 }

  syncApproval([{ request_id: 'a-t4', command: 'rm -rf /data', description: 'destructive delete', tier: 4, click_only: true }])
  assert.equal(state.delegation.approval.id, 'a-t4')
  assert.equal(state.delegation.approval.click_only, true)
  assert.equal(state.delegation.approval.tier, 4)

  flushNotices()
  await tick(20)
  const notices = t.sockets().flatMap(s => s.sent).map(f => JSON.stringify(f)).join(' ')
  assert.doesNotMatch(notices, /say approve or deny/, 'Tier 4 notice must never advertise voice approval')
  assert.match(notices, /Tier 4 click-only/)

  state.transcript.push({ id: 'u1', role: 'user', text: 'approve', ts: 0, final: true })
  listenForApproval()
  await new Promise(r => setTimeout(r, 750))
  assert.equal(state.delegation.approval && state.delegation.approval.id, 'a-t4', 'voice approval ignored on Tier 4 delegation')
  assert.equal(gateway.calls.filter(c => c.method === 'approval.respond').length, 0)

  // Defense in depth: direct answerApproval with source 'voice' is also rejected.
  await t.engine.answerApproval('once', 'voice')
  assert.equal(state.delegation.approval && state.delegation.approval.id, 'a-t4')
  assert.equal(gateway.calls.filter(c => c.method === 'approval.respond').length, 0)

  // Explicit ui_click succeeds and tags source: 'ui_click'.
  await t.engine.answerApproval('once', 'ui_click')
  assert.equal(state.delegation.approval, null)
  const respond = gateway.calls.find(c => c.method === 'approval.respond')
  assert.ok(respond)
  assert.equal(respond.params.choice, 'once')
  assert.equal(respond.params.source, 'ui_click')
  await t.engine.stop()
})

test('interactionStatus IN_PROGRESS and IDLE track turn state without breaking Live sessions', async () => {
  installBrowserFakes()
  const t = makeEngine()
  await t.engine.start({})
  const s = t.sockets()[0]
  assert.equal(t.engine.snapshot().interactionStatus, 'IDLE')

  s.serve({ interactionStatus: 'IN_PROGRESS' })
  assert.equal(t.engine.snapshot().interactionStatus, 'IN_PROGRESS')
  t.engine._test.queueNotice('[Hermes update] Background step finished.')
  await tick(600)
  assert.ok(!s.sent.some(f => /Background step finished/.test((f.realtimeInput || {}).text || '')), 'notice waits while interactionStatus is IN_PROGRESS')

  s.serve({ serverContent: { interactionStatus: { status: 'IDLE' } } })
  assert.equal(t.engine.snapshot().interactionStatus, 'IDLE')
  await tick(500)
  assert.ok(s.sent.some(f => /Background step finished/.test((f.realtimeInput || {}).text || '')), 'notice flushes once interactionStatus returns to IDLE')
  await t.engine.stop()
})

test('Wave 1: injectNotice queues live notices safely and stop clears call approval scopes', async () => {
  installBrowserFakes()
  const restCalls = []
  const t = makeEngine({ restCalls })
  // While idle, injectNotice returns false without throwing
  assert.equal(typeof t.engine.injectNotice, 'function')
  assert.equal(t.engine.injectNotice('[System] Ignored while idle'), false)

  await t.engine.start({})
  const s = t.sockets()[0]
  assert.equal(t.engine.injectNotice('[System] Approved files write: applied'), true)
  await tick(500)
  assert.ok(s.sent.some(f => /Approved files write: applied/.test((f.realtimeInput || {}).text || '')))

  await t.engine.stop()
  await tick(20)
  assert.ok(restCalls.some(c => c.path === '/approvals/scopes/clear'), 'stop() must clear call-scoped approvals')
})

test('Wave 1 review: answerEdit accepts both string and boolean choices and standalone skips env.rpc', async () => {
  installBrowserFakes()
  const restCalls = []
  const { createGeminiLiveEngine } = loadEngine()
  const sockets = []
  const BaseWS = globalThis.WebSocket
  globalThis.WebSocket = class extends BaseWS {
    constructor(url) { super(url); sockets.push(this) }
  }
  const engine = createGeminiLiveEngine({
    // Standalone env has NO rpc function
    rest: async (path, opts) => {
      restCalls.push({ path, ...(opts || {}) })
      if (path === '/session') {
        return {
          token: 'tok', ws_url: 'wss://x', model: 'gemini-4-live', voice: 'Aoede', persona: 'mika',
          tools: [{ name: 'files', where: 'server' }]
        }
      }
      if (path === '/edit/answer') return { status: opts.body.approve ? 'applied' : 'denied' }
      if (path === '/tool') return { status: 'waiting_approval', id: 'ed9', path: 'a.py', op: 'edit', tier: 2 }
      return {}
    },
    onState: () => {}
  })
  await engine.start({})
  engine._test.state.editApproval = { id: 'ed9', path: 'a.py', op: 'edit', tier: 2 }
  await engine.answerEdit(true, 'ui_click')
  const ans = restCalls.find(c => c.path === '/edit/answer')
  assert.ok(ans && ans.body.approve === true, 'answerEdit(true, ui_click) must approve')
  await engine.stop()
})

test('Wave 2: switchModel reconnects live call with new model and carried-over context', async () => {
  installBrowserFakes()
  const restCalls = []
  const t = makeEngine({ restCalls })
  await t.engine.start({})
  t.engine.switchModel('gemini-3.8-live-extended-thinking')
  await tick(40)
  const sessions = restCalls.filter(c => c.path === '/session')
  assert.ok(sessions.length >= 2, 'switchModel must mint a fresh session')
  assert.equal(sessions[sessions.length - 1].body.model, 'gemini-3.8-live-extended-thinking')
  await t.engine.stop()
})

let failed = 0
for (const t of tests) {
  try {
    await t.fn()
    console.log(`ok   ${t.name}`)
  } catch (error) {
    failed += 1
    console.log(`FAIL ${t.name}\n     ${error && error.stack ? error.stack.split('\n').slice(0, 4).join('\n     ') : error}`)
  }
}

if (process.env.GLIVE_LIVE === '1') {
  const { runLive } = await import('./live_engine.mjs')
  failed += await runLive()
}

console.log(failed ? `${failed} failed` : `${tests.length} passed`)
process.exit(failed ? 1 : 0)

