function harkAudio(env, store, wire) {
  const { state, set, log } = store
  const send = frame => wire.send(frame)
  const live = () => Boolean(wire.live && wire.live())

  let micStream = null
  let micCtx = null
  let micNode = null
  let micSource = null
  let micSink = null
  let deviceChangeHandler = null
  let deviceChangeTimer = 0
  let outCtx = null
  let outGain = null
  let outAnalyser = null
  let playHead = 0
  const playing = new Set()
  let inLevel = 0
  let lastUserVoiceAt = 0
  // Background level the mic settles to (fans, music, a fake test device). "The user is talking"
  // means clearly above it, so steady noise cannot hold updates back.
  let noiseFloor = 0.01
  let ambientPeak = 0
  let lastModelAudioAt = 0

  function ensureOutput() {
    if (outCtx) {
      return
    }

    const Ctx = window.AudioContext || window.webkitAudioContext
    outCtx = new Ctx({ sampleRate: GL_OUTPUT_RATE })
    outGain = outCtx.createGain()
    outAnalyser = outCtx.createAnalyser()
    outAnalyser.fftSize = 512
    outGain.connect(outAnalyser)
    outAnalyser.connect(outCtx.destination)
    playHead = 0
  }

  function playPcm(b64) {
    ensureOutput()
    const bytes = harkBytesFromBase64(b64)
    const samples = new Int16Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 2))
    const buffer = outCtx.createBuffer(1, samples.length, GL_OUTPUT_RATE)
    const channel = buffer.getChannelData(0)

    for (let i = 0; i < samples.length; i += 1) {
      channel[i] = samples[i] / 0x8000
    }

    const node = outCtx.createBufferSource()
    node.buffer = buffer
    node.connect(outGain)
    const start = Math.max(outCtx.currentTime + 0.04, playHead)
    node.start(start)
    playHead = start + buffer.duration
    playing.add(node)
    node.onended = () => {
      playing.delete(node)

      if (!playing.size) {
        set({ modelSpeaking: false })
        if (wire.scheduleNotices) {
          wire.scheduleNotices(450)
        }
      }
    }
    lastModelAudioAt = harkNow()

    if (!state.modelSpeaking) {
      set({ modelSpeaking: true })
    }
  }

  function flushPlayback() {
    playing.forEach(node => {
      try {
        node.stop()
      } catch {
        // already stopped
      }
    })
    playing.clear()
    playHead = 0

    if (state.modelSpeaking) {
      set({ modelSpeaking: false })
    }
  }

  async function startMic() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error('This window has no microphone access.')
    }

    // A second start (a reconnect, a repeated click) must not leak the first context and stream.
    stopMic()

    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
    })
    const Ctx = window.AudioContext || window.webkitAudioContext

    try {
      micCtx = new Ctx({ sampleRate: GL_INPUT_RATE })
    } catch {
      micCtx = new Ctx()
    }

    micSource = micCtx.createMediaStreamSource(micStream)
    // ScriptProcessor, not AudioWorklet: Chromium loads no worklet module on the Desktop file:// origin
    // (blob: and data: both fail there). Measured mic cost per frame is 0.036 ms of a 64 ms budget.
    micNode = micCtx.createScriptProcessor(GL_CHUNK, 1, 1)
    micSink = micCtx.createGain()
    micSink.gain.value = 0
    micNode.onaudioprocess = event => {
      const input = event.inputBuffer.getChannelData(0)
      const level = harkRms(input)
      inLevel = inLevel * 0.6 + level * 0.4

      // A muted or dead call must not train the noise floor or count as the user speaking.
      if (state.muted || !live() || state.phase !== 'live') {
        return
      }

      noiseFloor = level < noiseFloor ? noiseFloor * 0.9 + level * 0.1 : noiseFloor * 0.998 + level * 0.002
      ambientPeak = Math.max(level, ambientPeak * 0.95)

      if (level > Math.max(0.02, noiseFloor * 3)) {
        lastUserVoiceAt = harkNow()
      }

      const pcm = harkFloatToPcm16(harkResample(input, micCtx.sampleRate, GL_INPUT_RATE))
      send({
        realtimeInput: {
          audio: { data: harkBase64FromBytes(new Uint8Array(pcm.buffer)), mimeType: `audio/pcm;rate=${GL_INPUT_RATE}` }
        }
      })
    }
    micSource.connect(micNode)
    micNode.connect(micSink)
    micSink.connect(micCtx.destination)

    if (navigator.mediaDevices && typeof navigator.mediaDevices.addEventListener === 'function' && !deviceChangeHandler) {
      deviceChangeHandler = () => {
        if (deviceChangeTimer) window.clearTimeout(deviceChangeTimer)
        deviceChangeTimer = window.setTimeout(() => {
          deviceChangeTimer = 0
          if (state.phase === 'live' && live()) {
            log('info', 'audio device changed; rebinding microphone')
            startMic().catch(err => log('warn', `mic rebind failed: ${(err && err.message) || err}`))
          }
        }, 400)
      }
      navigator.mediaDevices.addEventListener('devicechange', deviceChangeHandler)
    }
  }

  function stopMic() {
    if (deviceChangeTimer) {
      window.clearTimeout(deviceChangeTimer)
      deviceChangeTimer = 0
    }
    if (deviceChangeHandler && navigator.mediaDevices && typeof navigator.mediaDevices.removeEventListener === 'function') {
      try {
        navigator.mediaDevices.removeEventListener('devicechange', deviceChangeHandler)
      } catch {
        // ignore
      }
      deviceChangeHandler = null
    }
    // Each node is torn down on its own: one failure must not leave the others connected.
    const drop = (node, before) => {
      if (!node) {
        return
      }
      try {
        if (before) {
          before(node)
        }
        node.disconnect()
      } catch {
        // already disconnected
      }
    }

    drop(micNode, node => { node.onaudioprocess = null })
    drop(micSource)
    drop(micSink)

    if (micStream) {
      micStream.getTracks().forEach(track => track.stop())
    }

    if (micCtx) {
      micCtx.close().catch(() => undefined)
    }

    micStream = micCtx = micNode = micSource = micSink = null
    inLevel = 0
  }

  function levels() {
    let out = 0

    if (outAnalyser && playing.size) {
      const data = new Uint8Array(outAnalyser.fftSize)
      outAnalyser.getByteTimeDomainData(data)
      let sum = 0

      for (let i = 0; i < data.length; i += 1) {
        const v = (data[i] - 128) / 128
        sum += v * v
      }

      out = Math.sqrt(sum / data.length)
    }

    return { input: state.muted ? 0 : Math.min(1, inLevel * 4), output: Math.min(1, out * 3) }
  }

  // The mic and the speakers need the click's user activation: start both in one go.
  // Audio must never strand the call in `connecting`: a context that will not resume (no user
  // activation, OS blocks it, headless test browser) or a mic that will not open is logged and
  // skipped so the text/tool path can still go live; the user sees the reason instead of a hang.
  async function begin() {
    ensureOutput()
    try {
      await Promise.race([
        outCtx.resume(),
        new Promise((_, reject) => window.setTimeout(() => reject(new Error('AudioContext resume timed out.')), 2500))
      ])
    } catch (error) {
      log('warn', `audio output unavailable: ${(error && error.message) || error}`)
    }
    try {
      await Promise.race([
        startMic(),
        new Promise((_, reject) => window.setTimeout(() => reject(new Error('Microphone did not open in time.')), 4000))
      ])
    } catch (error) {
      if (error && error.name === 'NotAllowedError') throw error
      log('warn', `microphone unavailable: ${(error && error.message) || error}`)
    }
  }

  // What the notice queue needs to know about speaking, without reaching into the device state.
  function clock() {
    return { playing: playing.size, lastAudioAt: lastModelAudioAt, lastUserVoiceAt }
  }

  function idle() {
    return !playing.size || !outCtx || outCtx.currentTime >= playHead
  }

  // Recent loudest mic reading (~1 s window): how noisy the room is right now.
  function noiseLevel() {
    return ambientPeak
  }

  function cue() {
    if (!outCtx) {
      return
    }
    try {
      const osc = outCtx.createOscillator()
      const gain = outCtx.createGain()
      osc.frequency.value = 880
      gain.gain.setValueAtTime(0.12, outCtx.currentTime)
      gain.gain.exponentialRampToValueAtTime(0.0001, outCtx.currentTime + 0.08)
      osc.connect(gain)
      gain.connect(outGain)
      osc.start()
      osc.stop(outCtx.currentTime + 0.09)
    } catch {
      // A silent tool blip beats a broken call.
    }
  }

  function teardown() {
    stopMic()
    flushPlayback()

    if (outCtx) {
      outCtx.close().catch(() => undefined)
      outCtx = outGain = outAnalyser = null
    }
  }

  return { begin, playPcm, flushPlayback, levels, clock, idle, teardown, ensureOutput, startMic, stopMic, noiseLevel, cue }
}

// ── store: the one place the call's state lives ─────────────────────────────────────────────────

function harkStore(env) {
  const listeners = new Set()
  const state = {
    phase: 'idle', // idle | connecting | live | reconnecting | ending | error
    error: '',
    muted: false,
    pausedUntil: 0,
    modelSpeaking: false,
    userSpeaking: false,
    interactionStatus: 'IDLE',
    model: '',
    voice: '',
    persona: '',
    personaLabel: '',
    agentName: 'Hermes', // this profile's display name, from the backend
    startedAt: 0,
    transcript: [], // { id, role: 'user'|'assistant'|'system', text, ts, final }
    activity: [], // { id, name, label, status: 'running'|'done'|'error', detail, ts }
    jobs: [], // { id, request, sessionId, status, lastTool, partial, result, startedAt, finishedAt }
    toolQueue: { running: false, depth: 0, waiting: [] }, // voice tool calls waiting their turn
    journal: { running: [], finished: [] }, // what the previous call left behind
    editApproval: null, // { id, path, op, line, before, after } waiting for the user's click
    delegation: null // the newest job that is still working, for the stage and the orb
  }
  let seq = 0
  let emitQueued = false

  function emit() {
    if (emitQueued) {
      return
    }

    emitQueued = true
    Promise.resolve().then(() => {
      emitQueued = false
      const snap = snapshot()
      listeners.forEach(fn => {
        try {
          fn(snap)
        } catch (error) {
          log('warn', `listener failed: ${error}`)
        }
      })
    })
  }

  function snapshot() {
    return {
      ...state,
      transcript: state.transcript.slice(),
      activity: state.activity.slice(),
      jobs: (state.jobs || []).map(j => ({ ...j })),
      delegation: state.delegation ? { ...state.delegation } : null
    }
  }

  function set(patch) {
    Object.assign(state, patch)
    emit()
  }

  function log(level, message) {
    if (env.log) {
      env.log(level, message)
    }
  }

  function nextId(prefix) {
    seq += 1

    return `${prefix}${seq}`
  }

  function addTranscript(role, text, final) {
    const clean = String(text || '')
    const last = state.transcript[state.transcript.length - 1]

    if (last && last.role === role && !last.final) {
      last.text += clean
      last.final = Boolean(final)
      last.ts = harkNow()
    } else if (clean.trim()) {
      state.transcript.push({ id: nextId('t'), role, text: clean, ts: harkNow(), final: Boolean(final) })

      if (state.transcript.length > GL_MAX_TRANSCRIPT) {
        state.transcript.splice(0, state.transcript.length - GL_MAX_TRANSCRIPT)
      }
    }

    emit()
  }

  function sealTranscript(role) {
    const last = state.transcript[state.transcript.length - 1]

    if (last && (!role || last.role === role)) {
      last.final = true
    }
  }

  function addActivity(name, label, status, detail) {
    const item = { id: nextId('a'), name, label, status, detail: detail || '', ts: harkNow() }
    state.activity.push(item)

    if (state.activity.length > GL_MAX_ACTIVITY) {
      state.activity.splice(0, state.activity.length - GL_MAX_ACTIVITY)
    }

    emit()

    return item
  }

  function finishActivity(item, status, detail) {
    item.status = status
    if (detail !== undefined) {
      item.detail = detail
    }
    emit()
  }

  function subscribe(fn) {
    listeners.add(fn)
    fn(snapshot())

    return () => listeners.delete(fn)
  }

  return { state, set, emit, snapshot, log, nextId, addTranscript, sealTranscript, addActivity, finishActivity, subscribe }
}

function createGeminiLiveEngine(env) {
  const store = harkStore(env)
  const wire = {}
  const audio = harkAudio(env, store, wire)
  const { state, set, snapshot, log, addTranscript, subscribe } = store
  const { levels, teardown: teardownAudio } = audio
  const link = harkLink(env, store, audio, wire)
  const {
    send, connect, reconnect, handleFrame, queueNotice, scheduleNotices, flushNotices, recoverFromQuota, carryOver
  } = link
  const tools = harkTools(env, store, link, wire)
  const {
    refreshBrief, stopTracking, dropApproval, answerApproval, gestureAnswered,
    syncApproval, listenForApproval, runTool, visual, noteProgress, notePartial, CLIENT_TOOLS, threadIndex, finishDelegation,
    enqueueTool, cancelQueuedTool, clearToolQueue, jobCap, startTracking, pollJob
  } = tools
  // Every factory reaches the others through wire, and only through wire.
  wire.send = link.send
  wire.live = link.live
  wire.scheduleNotices = delay => link.scheduleNotices(delay)
  wire.mcpBrief = tools.mcpBrief
  wire.runTool = call => runTool(call)
  wire.answerEdit = (choice, source) => answerEdit(choice, source)
  wire.enqueueTool = call => enqueueTool(call)
  wire.cancelQueuedTool = id => cancelQueuedTool(id)
  wire.clearToolQueue = () => clearToolQueue()
  wire.listenForApproval = () => listenForApproval()
  wire.cancelledCalls = tools.cancelledCalls
  wire.cue = () => audio.cue()
  wire.noteToolWait = ms => link.noteToolWait(ms)
  wire.fail = message => fail(message)
  wire.stop = reason => stop(reason)
  wire.setMuted = muted => setMuted(muted)
  // ── lifecycle ────────────────────────────────────────────────────────────────────────────────

  function fail(message) {
    link.end()
    stopTracking()
    teardown()
    dropApproval()
    set({ phase: 'error', error: message, modelSpeaking: false, userSpeaking: false, interactionStatus: 'IDLE' })
  }

  function teardown() {
    teardownAudio()
    link.teardown()
    tools.cancelPause()
  }

  async function start(options) {
    if (state.phase === 'connecting' || state.phase === 'live' || state.phase === 'reconnecting') {
      return
    }

    link.begin()
    // The transcript is the call's memory: a dropped call must not take it away. A new call
    // continues the same conversation, and the first connect carries it over as context.
    const before = state.transcript.slice()
    set({
      phase: 'connecting',
      error: '',
      muted: false,
      pausedUntil: 0,
      interactionStatus: 'IDLE',
      startedAt: harkNow(),
      transcript: before,
      activity: [],
      delegation: null,
      model: (options && options.model) || '',
      voice: (options && options.voice) || '',
      persona: (options && options.persona) || ''
    })

    try {
      // The mic prompt and the AudioContexts need the click's user activation: start them first.
      await audio.begin()
      const [context] = await Promise.all([
        env.chatContext ? env.chatContext().catch(() => ({})) : {},
        refreshBrief().catch(error => log('warn', `MCP catalog unavailable: ${(error && error.message) || error}`)),
        loadJournal()
      ])
      const carried = before.some(row => row.role === 'user' || row.role === 'assistant')
      await connect({
        ...(options || {}),
        context: carried ? { ...context, carry_over: carryOver() } : context
      })
      if (carried) {
        addTranscript('system', 'Call resumed with the conversation so far', true)
      }
      set({ phase: 'live' })
    } catch (error) {
      if (/quota/i.test(String(error && error.message)) && recoverFromQuota()) {
        return
      }
      const name = (error && error.name) || ''
      const message =
        name === 'NotAllowedError' || name === 'PermissionDeniedError'
          ? 'ไมค์ถูกปฏิเสธ — อนุญาตไมโครโฟนในเบราว์เซอร์/ระบบ แล้วลองใหม่'
          : name === 'NotFoundError' || name === 'OverconstrainedError'
            ? 'ไม่พบไมโครโฟน — เสียบไมค์หรือเปิดไมค์ในระบบ แล้วลองใหม่'
            : name === 'NotReadableError' || name === 'AbortError'
              ? 'ไมค์ถูกแอปอื่นใช้อยู่ — ปิดแอปที่อัดเสียงอยู่ แล้วลองใหม่'
              : ((error && error.message) || String(error))
      fail(message)
    }
  }

  async function loadJournal() {
    try {
      const out = await env.rest('/journal')
      const running = (out && out.running) || []
      const finished = (out && out.finished) || []

      set({ journal: { running, finished } })
      if (!running.length) {
        return
      }

      // Only a session that still exists is worth tracking again (Hermes host only; standalone skips env.rpc).
      if (typeof env.rpc !== 'function') {
        return
      }
      const live = await env.rpc('session.active_list', {}, 10000).catch(() => null)
      const ids = new Set(((live && live.sessions) || []).map(s => s.id))
      const tracked = new Set((state.jobs || []).map(j => j.id))
      const attach = running
        .filter(j => j.session && (!live || ids.has(j.session)) && !tracked.has(j.job))
        .slice(-jobCap())
        .map(j => ({
          id: j.job, request: j.request || '', sessionId: j.session, status: 'working',
          lastTool: '', partial: '', result: '', toolCount: 0, resumed: true, resumedAt: harkNow(),
          startedAt: harkNow() - (Number(j.minutes_ago) || 0) * 60000
        }))

      if (!attach.length) {
        return
      }

      state.jobs = [...(state.jobs || []), ...attach].slice(-jobCap())
      set({ delegation: attach[attach.length - 1] })
      startTracking()
    } catch (error) {
      log('warn', `journal unavailable: ${(error && error.message) || error}`)
    }
  }

  // One line into the journal project, so the next call knows what this one was about.
  function noteJournal() {
    const jobs = state.jobs || []
    const asked = jobs.map(j => j.request).filter(Boolean).slice(-5)
    const running = jobs.filter(j => j.status === 'working').map(j => j.request).filter(Boolean).slice(-5)

    if (!asked.length && !running.length) {
      return
    }

    void env.rest('/journal/note', { method: 'POST', body: { asked, running } }).catch(() => undefined)
  }

  // One parked file edit waits on screen; Tier 4 / click_only items require explicit UI click.
  async function answerEdit(choice, source) {
    const pending = state.editApproval

    if (!pending) {
      return
    }

    const resolvedSource = source === 'voice' ? 'voice' : 'ui_click'
    // HARD INVARIANT: Tier 4 / click_only edits MUST NEVER be answered by voice.
    if ((pending.click_only === true || Number(pending.tier) >= 4) && resolvedSource !== 'ui_click') {
      return
    }

    const approved = choice === true || choice === 'approve'
    try {
      let approval_proof
      if (resolvedSource === 'ui_click') {
        const issued = await env.rest('/edit/proof', {
          method: 'POST', body: { id: pending.id, approve: approved }, headers: { 'X-Hark-UI-Action': 'click' }
        })
        approval_proof = issued.approval_proof
      }
      const answerBody = { id: pending.id, approve: approved, source: resolvedSource }
      if (approval_proof) answerBody.approval_proof = approval_proof
      const out = await env.rest('/edit/answer', { method: 'POST', body: answerBody })
      set({ editApproval: null })
      const said = out && out.status === 'applied'
        ? `The user approved the change to ${pending.path}; it is written.`
        : out && out.status === 'denied'
          ? 'The user denied the change; nothing was written.'
          : 'That change could not be applied.'
      addTranscript('system', said, true)
      send({ realtimeInput: { text: `[System] ${said} Say it in one short sentence.` } })
    } catch (error) {
      log('warn', `edit answer failed: ${(error && error.message) || error}`)
    }
  }

  async function stop() {
    if (state.phase === 'idle') {
      return
    }

    link.end()
    noteJournal()
    flushEvents()
    void env.rest('/approvals/scopes/clear', { method: 'POST' }).catch(() => undefined)
    set({ phase: 'ending' })
    stopTracking()
    teardown()
    dropApproval()
    set({ phase: 'idle', modelSpeaking: false, userSpeaking: false, interactionStatus: 'IDLE' })
  }

  function setMuted(muted) {
    const next = Boolean(muted)

    if (next && !state.muted) {
      send({ realtimeInput: { audioStreamEnd: true } })
    }

    if (!next) {
      state.pausedUntil = 0
    }

    set({ muted: next })
  }

  function switchPersona(persona) {
    if (state.phase !== 'live') {
      set({ persona })

      return
    }

    void reconnect('swap', { persona, voice: state.voice })
  }

  function switchVoice(voice) {
    if (state.phase !== 'live') {
      set({ voice })

      return
    }

    void reconnect('swap', { model: state.model, persona: state.persona, voice })
  }

  function switchModel(model) {
    const clean = String(model || '').trim()
    if (!clean) {
      return
    }
    if (state.phase !== 'live') {
      set({ model: clean })

      return
    }

    void reconnect('swap', { model: clean, persona: state.persona, voice: state.voice })
  }

  function sendText(text) {
    const clean = harkSquash(text)

    if (!clean || state.phase !== 'live') {
      return false
    }

    addTranscript('user', clean, true)

    link.resetNudge()

    return send({ realtimeInput: { text: clean } })
  }

  function injectNotice(text) {
    const clean = harkSquash(text)
    if (!clean || state.phase !== 'live') {
      return false
    }
    queueNotice(clean)
    return true
  }

  return {
    start,
    stop,
    setMuted,
    toggleMute: () => setMuted(!state.muted),
    switchPersona,
    switchVoice,
    switchModel,
    sendText,
    injectNotice,
    subscribe,
    snapshot,
    levels,
    visual,
    cancelHermes: () => CLIENT_TOOLS.cancel_hermes(),
    answerEdit: (choice, source) => answerEdit(choice, source),
    answerApproval: (choice, source) => answerApproval(choice, source),
    gestureAnswered,
    _test: {
      syncApproval, gestureAnswered, listenForApproval, handleFrame, runTool, CLIENT_TOOLS, threadIndex, state,
      enqueueTool, cancelQueuedTool, clearToolQueue, pollJob, startTracking, harkEvent, flushEvents,
      queueNotice, flushNotices, finishDelegation, noteProgress, notePartial, progress: GL_PROGRESS
    }
  }
}
