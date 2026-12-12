function harkToolOutcome(result) {
  // A non-ok row must say why in the log, or a real call cannot be diagnosed afterwards.
  const verified = result && result.verification && typeof result.verification === 'object'
    ? Boolean(result.verification.changed)
    : undefined
  if (!result) {
    return { status: 'ok', detail: undefined, code: undefined, verified }
  }
  if (result.refused) {
    return { status: 'refused', detail: harkClip(String(result.reason || result.note || 'refused'), 200), code: String(result.code || 'refused').slice(0, 40), verified }
  }
  if (result.error) {
    return { status: 'error', detail: harkClip(String(result.error), 200), code: String(result.code || '').slice(0, 40) || undefined, verified }
  }
  if (result.ok === false) {
    return { status: 'error', detail: harkClip(String(result.error || result.reason || result.note || 'tool failed'), 200), code: String(result.code || '').slice(0, 40) || undefined, verified }
  }
  return { status: 'ok', detail: undefined, code: undefined, verified }
}

function harkTools(env, store, link, wire) {
  const { state, set, log, nextId, addTranscript, addActivity, finishActivity, emit } = store
  const { send, queueNotice, session: sessionInfo } = link

  let pauseTimer = 0

  // Tools for the orb, in the order they happened. A leading ! marks one the safety layers refused.
  const orbTools = []
  let approvalWait = 0
  let refusedAt = 0

  function visual() {
    const active = state.phase === 'live' && (toolRunning || toolQueue.length > 0 || Date.now() - refusedAt < 5500)
    if (!active) {
      orbTools.length = 0 // the orb is a clean sphere again, ready for the next tool
    }

    return { working: active, tools: orbTools.length, names: orbTools.slice(-6) }
  }

  // ── tools ────────────────────────────────────────────────────────────────────────────────────

  const cancelledCalls = new Set()

  // ── tool queue ───────────────────────────────────────────────────────────────────────────────
  // Gemini sends several calls in one frame and more while one runs. Running them in arrival
  // order is what makes a check made right after a request see it.
  const toolQueue = []
  let toolRunning = false
  let queueGen = 0

  function queueConfig() {
    const cfg = (sessionInfo && sessionInfo()) || {}
    const depth = Number(cfg.tool_queue_depth)

    return { on: cfg.tool_queue !== false, max: depth > 0 ? Math.floor(depth) : 8 }
  }

  function queueSnapshot() {
    return { running: toolRunning, depth: toolQueue.length, waiting: toolQueue.map(c => c.name) }
  }

  function queueChanged() {
    set({ toolQueue: queueSnapshot() })
  }

  function enqueueTool(call) {
    const { on, max } = queueConfig()

    if (!on) {
      void runTool(call)

      return
    }

    if (toolQueue.length >= max) {
      harkEvent(env, { event: 'tool.queued', tool: call.name, status: 'refused', depth: toolQueue.length })
      send({ toolResponse: { functionResponses: [{ id: call.id, name: call.name,
        response: { error: `The tool queue is full (${max} waiting). Nothing ran; try again when it drains.` } }] } })

      return
    }

    toolQueue.push(call)
    queueChanged()
    harkEvent(env, { event: 'tool.queued', tool: call.name, depth: toolQueue.length })
    void drainTools()
  }

  async function drainTools() {
    if (toolRunning) {
      return
    }

    const gen = queueGen
    toolRunning = true
    try {
      while (toolQueue.length && gen === queueGen) {
        const call = toolQueue.shift()
        queueChanged()
        try {
          await runTool(call)
        } catch (error) {
          log('warn', `tool ${call.name} failed: ${(error && error.message) || error}`)
        }
      }
    } finally {
      if (gen === queueGen) {
        toolRunning = false
        queueChanged()
      }
    }
  }

  // A cancelled call that has not started yet leaves the queue silently: Gemini expects no
  // response for a cancelled call.
  function cancelQueuedTool(id) {
    const at = toolQueue.findIndex(c => c.id === id)

    if (at < 0) {
      return false
    }

    toolQueue.splice(at, 1)
    queueChanged()

    return true
  }

  // A reconnect starts a new socket: calls queued for the old one can never be answered, and a
  // running one must not leave the queue believing it is still busy.
  function clearToolQueue() {
    queueGen += 1
    toolQueue.length = 0
    toolRunning = false
    queueChanged()
  }

  function routeOf(name) {
    const tools = (sessionInfo() && sessionInfo().tools) || []
    const hit = tools.find(t => t.name === name)

    return hit ? hit.where : ''
  }

  function labelOf(name) {
    const tools = (sessionInfo() && sessionInfo().tools) || []
    const hit = tools.find(t => t.name === name)

    return (hit && hit.label) || TOOL_LABELS[name] || name
  }

  function asyncOf(name) {
    const tools = (sessionInfo() && sessionInfo().tools) || []
    const hit = tools.find(t => t.name === name)

    return Boolean(hit && hit.async)
  }

  function formatAsyncNotice(name, result) {
    if (result && result.status === 'needs_approval') {
      return `[System] ${name} needs approval (Tier ${result.tier || 2}): ${harkClip(result.summary || result.action || '', 240)}. Wait for approval.`
    }
    if (result && result.error) {
      return `[System] ${name} failed: ${harkClip(String(result.error), 260)}. Tell the user briefly.`
    }
    if (result && result.answer) {
      return `[System] ${name} result: ${harkClip(String(result.answer), 1400)}. Tell the user in plain speech.`
    }
    if (result && result.text) {
      return `[System] ${name} ready (${result.title || 'passage'} ${result.chunk || 1}/${result.total_chunks || 1}): ${harkClip(String(result.text), 1600)}`
    }
    return `[System] ${name} finished: ${harkClip(JSON.stringify(result || {}), 600)}. Tell the user briefly.`
  }

  async function runTool(call) {
    const name = call.name
    const args = call.args || {}
    const label = labelOf(name)
    const item = addActivity(name, label, 'running', summariseArgs(name, args))
    const startedAt = harkNow()
    const call_session = sessionInfo && sessionInfo()
    if ((!call_session || call_session.tool_earcon !== false) && wire.cue) {
      wire.cue()
    }
    // Every routing decision is recorded, on the host's log and as one JSON line, so a real call
    // can be measured afterwards against bench/cases.json instead of being judged by ear.
    log('info', `tool ${name} ${harkClip(JSON.stringify(args || {}), 200)}`)
    harkEvent(env, {
      event: 'tool.start',
      tool: name,
      args
    })
    let result

    try {
      const where = routeOf(name)

      if (where === 'server') {
        const body = { name, args }
        if (name === 'run_readonly') {
          // The reviewer judges the command against what was actually said on this call.
          body.context = {
            transcript: state.transcript.slice(-16).map(t => ({ role: t.role, text: harkClip(t.text, 400) }))
          }
        }
        if (asyncOf(name)) {
          const work = env.rest('/tool', { method: 'POST', body })
            .then(r => (r && r.result) || { error: 'no result' })
            .catch(error => ({ error: harkClip((error && error.message) || String(error), 300) }))
          const PENDING = Symbol('pending')
          let timer = 0
          const race = await Promise.race([
            work,
            new Promise(resolve => { timer = window.setTimeout(() => resolve(PENDING), 700) })
          ])
          window.clearTimeout(timer)
          if (race === PENDING) {
            if (!cancelledCalls.has(call.id)) {
              send({
                toolResponse: {
                  functionResponses: [{
                    id: call.id,
                    name,
                    response: {
                      status: 'working',
                      note: 'Still working in the background. Say briefly that you are checking and keep talking; the result will arrive as a [System] update.'
                    }
                  }]
                }
              })
            }
            void work.then(finalResult => {
              if (finalResult && finalResult.edit_approval) {
                set({ editApproval: finalResult.edit_approval })
              }
              const outcome = harkToolOutcome(finalResult)
              finishActivity(item, outcome.status === 'ok' ? 'done' : 'error',
                             outcome.status === 'ok' ? item.detail : outcome.detail)
              harkEvent(env, {
                event: 'tool.end',
                tool: name,
                status: outcome.status,
                code: outcome.code,
                detail: outcome.detail,
                verified: outcome.verified,
                ms: harkNow() - startedAt
              })
              if (cancelledCalls.has(call.id)) {
                cancelledCalls.delete(call.id)
                return
              }
              queueNotice(formatAsyncNotice(name, finalResult))
            })
            return
          }
          result = race
        } else {
          const response = await env.rest('/tool', { method: 'POST', body })
          result = (response && response.result) || { error: 'no result' }
        }
      } else if (where === 'client' || where === 'call') {
        const handler = CLIENT_TOOLS[name]
        result = handler ? await handler(args, item) : { error: `${name} is not available here` }
      } else {
        result = { error: `Unknown tool ${name}` }
      }
    } catch (error) {
      result = { error: harkClip((error && error.message) || String(error), 300) }
    }

    if (result && result.edit_approval) {
      set({ editApproval: result.edit_approval })
    }

    const outcome = harkToolOutcome(result)
    if (result && result.refused) {
      orbTools.push(name === 'run_readonly' ? '!terminal' : '!read_file')
      refusedAt = Date.now()
      // A refused command is a safety outcome, not a crash: show which layer said no and why.
      finishActivity(item, 'error', `Refused (${result.layer === 'review' ? 'safety review' : 'rules'}): ${harkClip(result.reason || '', 160)}`)
    } else {
      finishActivity(item, outcome.status === 'ok' ? 'done' : 'error',
                     outcome.status === 'ok' ? item.detail : outcome.detail)
    }

    if (cancelledCalls.has(call.id)) {
      cancelledCalls.delete(call.id)

      return
    }

    harkEvent(env, {
      event: 'tool.end',
      tool: name,
      status: outcome.status,
      code: outcome.code,
      detail: outcome.detail,
      verified: outcome.verified,
      ms: harkNow() - startedAt
    })
    if (wire.noteToolWait) {
      wire.noteToolWait(harkNow() - startedAt)
    }
    send({ toolResponse: { functionResponses: [{ id: call.id, name, response: limitResult(result) }] } })
  }

  function limitResult(result) {
    const json = JSON.stringify(result == null ? {} : result)

    if (json.length <= 7000) {
      return typeof result === 'object' && result !== null ? result : { result }
    }

    return { result: `${json.slice(0, 7000)} …[truncated]` }
  }

  function summariseArgs(name, args) {
    if (args.command) {
      return harkClip(args.command, 120)
    }
    if (args.tool) {
      return harkClip(`${args.tool}${args.goal ? ` · ${args.goal}` : ''}`, 120)
    }
    if (args.query) {
      return harkClip(args.query, 120)
    }
    if (args.message) {
      return harkClip(args.message, 120)
    }
    if (args.persona) {
      return String(args.persona)
    }
    if (args.voice) {
      return String(args.voice)
    }
    if (args.check) {
      return String(args.check)
    }
    if (args.url) {
      return harkClip(args.url, 120)
    }
    if (args.source) {
      return harkClip(args.source, 120)
    }
    if (args.action) {
      return String(args.action)
    }
    return args.request ? harkClip(args.request, 140) : ''
  }

  const TOOL_LABELS = {
    look: 'Looked at the screen',
    ask_web: 'Searched the web',
    read_aloud: 'Read aloud',
    local_mcp: 'Used a local MCP tool',
    set_timer: 'Set a timer',
    files: 'Files',
    shell: 'Shell',
    act: 'Desktop action',
    browser: 'Browser',
    screen: 'Screen',
    mission: 'Mission',
    self_inspect: 'Inspected Hark',
    forge: 'Forge',
    recall_memory: 'Searched memory',
    remember: 'Remembered',
    system_check: 'System check',
    run_readonly: 'Ran a read-only command',
    end_call: 'Ending call',
    pause_listening: 'Paused listening',
    switch_persona: 'Switching persona',
    change_voice: 'Changing voice'
  }

  function isClickOnlyApproval(item) {
    return Boolean(item && (item.click_only === true || Number(item.tier) >= 4))
  }

  // Only a parked file edit is answered by voice; Tier 4 / click_only strictly ignores it.
  function listenForApproval() {
    clearTimeout(approvalWait)
    const line = state.transcript[state.transcript.length - 1]
    if (!link.voiceApproval() || state.modelSpeaking || !line || line.role !== 'user') {
      return
    }
    const edit = state.editApproval
    if (!edit || isClickOnlyApproval(edit)) {
      return
    }
    approvalWait = setTimeout(() => {
      if (state.editApproval !== edit || isClickOnlyApproval(edit)) {
        return
      }
      if (GL_APPROVE.test(line.text)) {
        void wire.answerEdit('approve', 'voice')
      } else if (GL_DENY.test(line.text)) {
        void wire.answerEdit('deny', 'voice')
      }
    }, 600)
  }

  function stopTracking() {
    clearTimeout(approvalWait)
  }

  // ── client tools ─────────────────────────────────────────────────────────────────────────────

  const CLIENT_TOOLS = {
    async look() {
      const shot = await env.rest('/look')
      if (!shot || shot.error || !shot.image) {
        return { error: (shot && shot.error) || 'The screenshot did not come back.' }
      }
      send({ realtimeInput: { video: { data: shot.image, mimeType: shot.mime || 'image/jpeg' } } })
      await new Promise(resolve => setTimeout(resolve, 250))
      return { status: 'sent',
        note: 'The screenshot is in front of you now. Say what matters in one or two sentences, not the whole screen.' }
    },

    async end_call() {
      link.hangupAfterGoodbye()
      return { status: 'ending after your goodbye' }
    },

    async pause_listening(args) {
      const seconds = Math.max(5, Math.min(Number(args.seconds) || 60, 600))
      wire.setMuted(true)
      state.pausedUntil = harkNow() + seconds * 1000
      if (pauseTimer) {
        window.clearTimeout(pauseTimer)
      }
      pauseTimer = window.setTimeout(() => {
        state.pausedUntil = 0
        wire.setMuted(false)
      }, seconds * 1000)
      return { status: `microphone paused for ${seconds} seconds` }
    },

    async switch_persona(args) {
      link.swapLater({ persona: String(args.persona || ''), voice: state.voice })
      return { status: 'switching after this reply' }
    },

    async change_voice(args) {
      link.swapLater({ persona: state.persona, voice: String(args.voice || '') })
      return { status: 'switching after this reply' }
    }
  }

  // A pause belongs to pause_listening; a call that ends cancels it.
  function cancelPause() {
    if (pauseTimer) {
      window.clearTimeout(pauseTimer)
      pauseTimer = 0
    }
  }

  return {
    cancelPause,
    runTool,
    listenForApproval,
    cancelledCalls,
    stopTracking,
    visual,
    CLIENT_TOOLS,
    enqueueTool,
    cancelQueuedTool,
    clearToolQueue
  }
}
