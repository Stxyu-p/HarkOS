function harkToolOutcome(result) {
  // A non-ok row must say why in the log, or a real call cannot be diagnosed afterwards.
  const verified = result && result.verification && typeof result.verification === 'object'
    ? Boolean(result.verification.changed)
    : undefined
  if (!result) {
    return { status: 'ok', detail: undefined, verified }
  }
  if (result.refused) {
    return { status: 'refused', detail: harkClip(String(result.reason || result.note || 'refused'), 200), verified }
  }
  if (result.error) {
    return { status: 'error', detail: harkClip(String(result.error), 200), verified }
  }

  return { status: 'ok', detail: undefined, verified }
}

function harkTools(env, store, link, wire) {
  const { state, set, log, nextId, addTranscript, addActivity, finishActivity, emit } = store
  const { send, queueNotice, session: sessionInfo } = link

  let mcpCache = null
  let mcpBrief = []

  let pauseTimer = 0
  const threadIndex = new Map() // thread id → { liveId, storedId, profile, title, kind }

  // Tools for the orb, in the order they happened. A leading ! marks one the safety layers refused.
  const orbTools = []
  let approvalWait = 0
  let refusedAt = 0

  function visual() {
    const d = state.delegation
    const working = Boolean(d && d.status === 'working')
    const active = state.phase === 'live' && (working || Date.now() - refusedAt < 5500)
    if (!active) {
      orbTools.length = 0 // the orb is a clean sphere again, ready for the next job
    }

    return { working: active, tools: orbTools.length, names: orbTools.slice(-6) }
  }

  async function loadMcpCatalog(force) {
    if (typeof env.rpc !== 'function') {
      return []
    }
    if (!force && mcpCache && harkNow() - mcpCache.at < 60000) {
      return mcpCache.servers
    }

    const sid = (env.focus && env.focus().sessionId) || ''
    const [shown, status] = await Promise.all([
      env.rpc('tools.show', sid ? { session_id: sid } : {}, 15000),
      env.rpc('mcp.servers.status', {}, 10000).catch(() => null)
    ])
    const states = new Map(((status && status.servers) || []).map(row => [row.name, row]))
    const servers = ((shown && shown.sections) || [])
      .filter(section => String(section.name || '').startsWith('mcp-'))
      .map(section => {
        const name = section.name.slice(4)
        const row = states.get(name)

        return {
          server: name,
          status: row ? row.status : 'connected',
          tools: (section.tools || []).map(t => ({ name: t.name, description: harkClip(t.description || '', 160) }))
        }
      })

    // Configured servers that are not exposed right now (failed, needs sign-in, disabled).
    for (const [name, row] of states) {
      if (!servers.some(s => s.server === name)) {
        servers.push({ server: name, status: row.needs_auth ? 'needs sign-in' : row.status, tools: [] })
      }
    }

    mcpCache = { at: harkNow(), servers }

    return servers
  }

  function mcpToolKnown(name) {
    return Boolean(mcpCache && mcpCache.servers.some(s => s.tools.some(t => t.name === name)))
  }

  // ── tools ────────────────────────────────────────────────────────────────────────────────────

  const cancelledCalls = new Set()
  // One job id reports one end, even if the journal hands us a second object for it.
  const finishedJobIds = new Set()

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

  function jobCap() {
    const n = Number(((sessionInfo && sessionInfo()) || {}).job_history)

    return n > 0 ? Math.floor(n) : 5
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

    return ((hit && hit.label) || TOOL_LABELS[name] || name).replace('Hermes', state.agentName)
  }

  function asyncOf(name) {
    const tools = (sessionInfo() && sessionInfo().tools) || []
    const hit = tools.find(t => t.name === name)

    return Boolean(hit && hit.async)
  }

  function formatAsyncNotice(name, result) {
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
      args,
      job: (state.delegation && state.delegation.id) || '',
      session: (state.delegation && state.delegation.sessionId) || ''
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
              const outcome = harkToolOutcome(finalResult)
              finishActivity(item, outcome.status === 'ok' ? 'done' : 'error',
                             outcome.status === 'ok' ? item.detail : outcome.detail)
              harkEvent(env, {
                event: 'tool.end',
                tool: name,
                status: outcome.status,
                detail: outcome.detail,
                verified: outcome.verified,
                ms: harkNow() - startedAt,
                job: (state.delegation && state.delegation.id) || ''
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
      detail: outcome.detail,
      verified: outcome.verified,
      ms: harkNow() - startedAt,
      job: (state.delegation && state.delegation.id) || ''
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
    if (name === 'ask_hermes') {
      return harkClip(args.request || '', 140)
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
    return args.thread_id ? `thread ${String(args.thread_id).slice(0, 12)}` : ''
  }

  const TOOL_LABELS = {
    look: 'Looked at the screen',
    ask_hermes: 'Asked Hermes',
    check_hermes: 'Checked progress',
    cancel_hermes: 'Stopped Hermes',
    list_threads: 'Listed threads',
    read_thread: 'Read a thread',
    message_thread: 'Messaged a thread',
    stop_thread: 'Stopped a thread',
    list_subagents: 'Listed subagents',
    steer_subagent: 'Steered a subagent',
    recall_memory: 'Searched memory',
    search_conversations: 'Searched past chats',
    system_check: 'System check',
    run_readonly: 'Ran a read-only command',
    mobile_alarm_create: 'Set an alarm',
    mobile_timer_start: 'Started a timer',
    mobile_alarms_list: 'Listed alarms',
    mobile_alarm_cancel: 'Cancelled an alarm',
    mobile_reminder_create: 'Created a reminder',
    mobile_reminders_list: 'Read reminders',
    mobile_reminder_complete: 'Completed a reminder',
    mobile_request_result: 'Checked with the phone',
    list_mcp_tools: 'Listed MCP tools',
    use_mcp_tool: 'Used an MCP tool',
    agents_overview: 'Looked at your agents',
    end_call: 'Ending call',
    pause_listening: 'Paused listening',
    switch_persona: 'Switching persona',
    change_voice: 'Changing voice'
  }

  // ── Hermes delegation ────────────────────────────────────────────────────────────────────────

  async function resolveTarget(threadId) {
    if (threadId) {
      const known = threadIndex.get(String(threadId))
      if (known && known.liveId) {
        return { sessionId: known.liveId, viaComposer: false }
      }
      if (known && known.storedId && !known.profile) {
        const resumed = await env.rpc('session.resume', { session_id: known.storedId, omit_messages: true, inline_images: false }, 60000)
        const liveId = resumed && resumed.session_id
        if (liveId) {
          known.liveId = liveId

          return { sessionId: liveId, viaComposer: false }
        }
      }

      return { sessionId: String(threadId), viaComposer: false }
    }

    const focus = (env.focus && env.focus()) || {}

    if (focus.sessionId) {
      return { sessionId: focus.sessionId, viaComposer: Boolean(env.submitToChat) }
    }

    if (env.ensureSession) {
      const created = await env.ensureSession()

      if (created) {
        return { sessionId: created, viaComposer: false }
      }
    }

    return { sessionId: '', viaComposer: Boolean(env.submitToChat) }
  }

  async function voiceContext() {
    return state.transcript
      .filter(t => t.role !== 'system')
      .slice(-10)
      .map(t => `${t.role === 'user' ? 'User' : 'Voice'}: ${harkSquash(t.text)}`)
      .join('\n')
  }

  // The voice chooses: the chat the call started from, a new session, or the last task's session.
  async function taskTarget(args, previous) {
    if (args.thread_id) {
      return resolveTarget(args.thread_id)
    }
    if (args.where === 'last_task' && previous && previous.sessionId) {
      return { sessionId: previous.sessionId, viaComposer: false }
    }
    const focus = (env.focus && env.focus()) || {}
    if (args.where !== 'new' && focus.sessionId) {
      return resolveTarget()
    }
    // A session the voice starts itself runs in the user's project folder when one is set, so
    // project memory and relative paths resolve the same way they do in the chat they came from.
    const cwd = sessionInfo() && sessionInfo().project_root
    const created = await env.rpc('session.create', cwd ? { cwd, cwd_explicit: true } : {}, 30000).catch(() => null)

    return created && created.session_id ? { sessionId: created.session_id, viaComposer: false, fresh: true } : resolveTarget()
  }

  async function submitToHermes(sessionId, text, viaComposer, fresh) {
    if (viaComposer && env.submitToChat && env.submitToChat(sessionId || null, text)) {
      return sessionId || (await waitForFocusedSession())
    }

    if (!sessionId) {
      throw new Error('Open a chat first, then ask again.')
    }

    // A new session stands on its own request; the call's transcript would also become its title.
    const context = fresh ? '' : await voiceContext()
    await env.rpc('prompt.submit', { session_id: sessionId, text, surface: 'voice-live', voice_context: context }, 30000)

    return sessionId
  }

  async function waitForFocusedSession() {
    for (let i = 0; i < 40; i += 1) {
      const focus = (env.focus && env.focus()) || {}
      if (focus.sessionId) {
        return focus.sessionId
      }
      await new Promise(r => window.setTimeout(r, 150))
    }

    return ''
  }

  function isClickOnlyApproval(item) {
    return Boolean(item && (item.click_only === true || Number(item.tier) >= 4))
  }

  // Approvals stay Hermes': this only surfaces a waiting request and passes on the user's answer.
  // The voice model has no tool for it. A button or, if voice_approval is on, the user's own words
  // answer it, matched here on the microphone transcript and never while the voice is speaking.
  function syncApproval(pending) {
    const d = state.delegation
    if (!d || d.status !== 'working' || state.phase !== 'live') {
      return
    }
    const next = pending[0]
    if (!next) {
      if (d.approval) {
        const gone = d.approval
        d.approval = null
        d.lastApproval = gone
        emit()
        // AirPods Approvals reports a nod or shake just after Hermes takes it; give that a moment to
        // arrive so the voice can say what happened instead of "answered elsewhere".
        window.setTimeout(() => {
          if (!gone.settled) {
            gone.settled = true
            queueNotice('[Hermes update] That approval request was answered elsewhere or timed out. Say so briefly if the user is still deciding.')
          }
        }, 1500)
      }
      return
    }
    if (d.approval && d.approval.id === next.request_id) {
      return
    }
    const action = harkClip(next.command || next.description || 'a protected action', 200)
    const tier = Number(next.tier || 0)
    const clickOnly = Boolean(next.click_only === true || tier >= 4)
    d.approval = {
      id: next.request_id,
      action,
      reason: harkClip(next.description || '', 200),
      after: state.transcript.length,
      tier,
      click_only: clickOnly
    }
    emit()
    const gestures = !clickOnly && Boolean(env.gestures && env.gestures())
    const ways = clickOnly
      ? ['click the buttons on screen (Tier 4 click-only; voice approval is disabled)']
      : [gestures && 'nod to approve or shake their head to deny', link.voiceApproval() && 'say approve or deny', 'use the buttons on screen'].filter(Boolean)
    const how = `They can ${ways.length > 1 ? `${ways.slice(0, -1).join(', ')} or ${ways[ways.length - 1]}` : ways[0]}.`
    const ask = gestures
      ? "Ask it as one short, plain question, as if it's yours to do, like \"Can I clear out the old build folder?\" Assume they know what the task is for. Then say they can nod or shake."
      : 'Say in one plain sentence what it wants to do and ask them to decide.'
    queueNotice(`[Hermes update] ${state.agentName} needs the user's approval before it can do this: ${action}. ${ask} ${how} You cannot approve it yourself.`)
  }

  async function answerApproval(choice, source) {
    const d = state.delegation
    const asked = d && d.approval
    if (!asked) {
      return
    }
    const resolvedSource = source === 'voice' ? 'voice' : 'ui_click'
    // HARD INVARIANT: Tier 4 / click_only approvals MUST NEVER be answered by voice.
    if (isClickOnlyApproval(asked) && resolvedSource !== 'ui_click') {
      return
    }
    const approved = choice === 'once'
    asked.settled = true
    d.approval = null
    emit()
    finishActivity(addActivity('approval', approved ? 'Approved' : 'Denied', 'running', asked.action), 'done', asked.action)
    try {
      if (typeof env.rpc === 'function') {
        await env.rpc('approval.respond', { session_id: d.sessionId, request_id: asked.id, choice: approved ? 'once' : 'deny', source: resolvedSource }, 300000)
      } else {
        // Standalone has no host RPC: the parked tool lives on the server, so answer it there.
        await env.rest('/approvals/answer', { method: 'POST', body: { id: asked.id, approve: approved, source: resolvedSource } })
      }
      queueNotice(`[Hermes update] The user ${approved ? 'approved' : 'denied'} that request. Acknowledge it in a few words.`)
    } catch (error) {
      addTranscript('system', `Could not send that approval: ${harkClip((error && error.message) || String(error), 160)}`, true)
    }
  }

  // AirPods Approvals answered with a nod or shake and Hermes has already taken it: only update the
  // call and let the voice acknowledge it. This sends nothing to Hermes.
  function gestureAnswered(requestId, choice) {
    const d = state.delegation
    if (!d || !requestId) {
      return
    }
    const asked = [d.approval, d.lastApproval].find(a => a && a.id === requestId)
    if (!asked || asked.settled) {
      return
    }
    asked.settled = true
    if (d.approval === asked) {
      d.approval = null
      d.lastApproval = asked
    }
    emit()
    const approved = choice === 'once'
    finishActivity(addActivity('approval', approved ? 'Approved' : 'Denied', 'running', asked.action), 'done', asked.action)
    queueNotice(`[Hermes update] The user ${approved ? 'nodded to approve' : 'shook their head to deny'} that request, and ${state.agentName} has it. Acknowledge it in a word or two, like "Approved."`)
  }

  // Judges the user's line as heard: by the time the timer fires the voice may have replied, and
  // anything heard while it was speaking could be its own words coming back through the speakers.
  function listenForApproval() {
    clearTimeout(approvalWait)
    const index = state.transcript.length - 1
    const line = state.transcript[index]
    if (!link.voiceApproval() || state.modelSpeaking || !line || line.role !== 'user') {
      return
    }
    // A file edit waiting on screen is answered by the same whole-utterance rule,
    // EXCEPT Tier 4 / click_only items which strictly ignore voice approval.
    const edit = state.editApproval
    if (edit) {
      if (isClickOnlyApproval(edit)) {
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

      return
    }
    const d = state.delegation
    const asked = d && d.approval
    if (!asked || index < asked.after || isClickOnlyApproval(asked)) {
      return
    }
    approvalWait = setTimeout(() => {
      if (d.approval !== asked || isClickOnlyApproval(asked)) {
        return
      }
      if (GL_APPROVE.test(line.text)) {
        void answerApproval('once', 'voice')
      } else if (GL_DENY.test(line.text)) {
        void answerApproval('deny', 'voice')
      }
    }, 600)
  }

  // ── tracking: every job on this call, not only the newest one ───────────────────────────────
  let unsubscribeEvents = null
  let pollTimer = 0
  let approvalPoll = 0

  function activeJobs() {
    return (state.jobs || []).filter(j => j.status === 'working')
  }

  function newestJob() {
    const list = activeJobs()

    return list.length ? list[list.length - 1] : null
  }

  // The stage and the orb read `delegation`; it points at the newest job, finished or not, so a
  // result stays on screen. Steering and the busy check look at the active jobs instead.
  function syncDelegationPointer() {
    const list = state.jobs || []
    state.delegation = list.length ? list[list.length - 1] : null
    emit()
  }

  // Work that takes a while should be audible while it happens, not only at the end. The notice
  // queue already waits for a quiet moment, so this only decides *whether* there is something to say.
  function noteProgress(d) {
    const now = harkNow()
    d.progressAt = d.progressAt || 0
    d.progressCount = d.progressCount || 0
    if (d.progressCount >= GL_PROGRESS.max || now - d.startedAt < GL_PROGRESS.minAge || now - d.progressAt < GL_PROGRESS.gap) {
      return
    }
    d.progressAt = now
    d.progressCount += 1
    queueNotice(`[Hermes update] Progress only, do not repeat it word for word: ${state.agentName} is using `
      + `${d.lastTool} on “${harkClip(d.request, 90)}”, step ${d.toolCount || 1}. `
      + 'Tell the user in one short sentence what is happening now, then keep listening.')
  }

  // A long job that is writing an answer can say what it has so far, without pretending it is done.
  function notePartial(d) {
    const now = harkNow()
    const said = String((d && d.partial) || '').trim()
    d.partialAt = d.partialAt || 0
    d.partialCount = d.partialCount || 0
    if (d.partialCount >= GL_PROGRESS.partialMax || !said || said.length < 200
      || now - d.startedAt < GL_PROGRESS.partialAge || now - d.partialAt < GL_PROGRESS.partialGap) {
      return
    }
    d.partialAt = now
    d.partialCount += 1
    queueNotice(`[Hermes update] Progress only, not the final answer. So far: “${harkClip(said.slice(-240), 240)}”. `
      + 'Tell the user in one short sentence what has been found so far. Do not read it out word for word, '
      + 'and do not say it is finished.')
  }

  function handleJobEvent(event) {
    if (!event) {
      return
    }
    const job = (state.jobs || []).find(j => j.sessionId && j.sessionId === event.session_id && j.status === 'working')
    if (!job) {
      return
    }
    const payload = event.payload || {}

    switch (event.type) {
      case 'message.start':
        job.status = 'working'
        break
      case 'message.delta':
        if (typeof payload.text === 'string') {
          job.partial = harkClip((job.partial || '') + payload.text, 6000)
          notePartial(job)
        }
        break
      case 'tool.start':
        job.lastTool = payload.name || job.lastTool
        job.toolCount = (job.toolCount || 0) + 1
        orbTools.push(job.lastTool)
        noteProgress(job)
        break
      case 'message.complete':
        finishDelegation(job, payload)
        return
      default:
        return
    }

    emit()
  }

  async function pollJob(job) {
    // A job carried over from the last call is not ours to wait on forever.
    if (job.resumed && harkNow() - job.resumedAt > GL_RESUME_DEADLINE) {
      finishDelegation(job, { status: 'failed',
        note: `${state.agentName} is still working on “${harkClip(job.request, 120)}” in its own chat; open that chat to see it.` })

      return
    }

    const live = await env.rpc('session.active_list', {}, 10000)
    const row = ((live && live.sessions) || []).find(s => s.id === job.sessionId)

    if (row && GL_BUSY_STATUSES[row.status]) {
      job.seenWorking = true
      job.status = 'working'

      return
    }

    if ((row && row.status === 'idle' && job.seenWorking) || harkNow() - job.startedAt > 20000) {
      const history = await env.rpc('session.history', { session_id: job.sessionId }, 15000)
      const msgs = (history && history.messages) || []
      const probe = harkSquash(job.request).slice(0, 40)
      let anchor = -1

      msgs.forEach((m, i) => {
        if (m.role === 'user' && harkSquash(m.text).includes(probe)) {
          anchor = i
        }
      })

      const reply = anchor < 0 ? null : msgs.slice(anchor + 1).filter(m => m.role === 'assistant' && harkSquash(m.text)).pop()

      if (reply && (!row || row.status === 'idle')) {
        finishDelegation(job, { text: reply.text, status: 'complete' })
      }
    }
  }

  // Poll as the fallback: events can be missed across reconnects, and some transports deliver only
  // the focused session's stream.
  function pollJobs() {
    for (const job of activeJobs()) {
      pollJob(job).catch(error => log('debug', `delegation poll: ${error && error.message}`))
    }
  }

  function pollApprovals() {
    for (const job of activeJobs()) {
      env.rpc('approval.pending', { session_id: job.sessionId }, 5000)
        .then(reply => syncApproval((reply && reply.approvals) || []))
        .catch(() => {})
    }
  }

  // Started once per call; every job is picked up by the same listener and poller.
  function startTracking() {
    if (!unsubscribeEvents) {
      unsubscribeEvents = env.onEvent(handleJobEvent)
    }
    if (!pollTimer) {
      pollTimer = window.setInterval(pollJobs, 3000)
    }
    if (!approvalPoll) {
      approvalPoll = window.setInterval(pollApprovals, 2000)
    }
  }

  function dropApproval() {
    let changed = false
    for (const job of [...(state.jobs || []), state.delegation]) {
      if (job && job.approval) {
        job.approval = null
        changed = true
      }
    }
    if (changed) {
      emit()
    }
  }

  function stopTracking() {
    clearInterval(approvalPoll)
    // Without the reset the next call sees a stale handle and never polls for approvals again.
    approvalPoll = 0
    clearTimeout(approvalWait)
    if (unsubscribeEvents) {
      unsubscribeEvents()
      unsubscribeEvents = null
    }

    if (pollTimer) {
      window.clearInterval(pollTimer)
      pollTimer = 0
    }
  }

  function finishDelegation(d, payload) {
    if (d.status === 'done' || d.status === 'failed' || finishedJobIds.has(d.id)) {
      return
    }

    finishedJobIds.add(d.id)
    harkEvent(env, { event: 'job.end', job: d.id, session: d.sessionId || '', status: (payload && payload.status) || 'complete', ms: harkNow() - d.startedAt })
    const status = String(payload.status || 'complete')
    const failed = status === 'error' || status === 'failed' || Boolean(payload.error)
    const interrupted = status === 'interrupted' || status === 'cancelled'
    const text = harkPlain(typeof payload.text === 'string' ? payload.text : d.partial || '')
    d.status = failed ? 'failed' : 'done'
    d.result = harkClip(text, GL_RESULT_CLIP)
    d.finishedAt = harkNow()
    syncDelegationPointer()

    const what = harkClip(d.request, 160)
    const outcome = payload.note
      ? payload.note
      : interrupted
      ? `${state.agentName} stopped before finishing.`
      : failed
        ? `${state.agentName} hit a problem: ${harkClip(payload.error || payload.failure_reason || text || 'unknown error', 400)}`
        : text
          ? `${state.agentName} replied: ${d.result}`
          : `${state.agentName} finished without a written answer.`
    queueNotice(`[Hermes update] About your request “${what}”: ${outcome} Tell the user what that says, and only that. Say something was done only if it says so. If it asks a question, ask the user, then send their reply with ask_hermes, where last_task.`)
  }

  // ── client tools ─────────────────────────────────────────────────────────────────────────────

  async function listThreads(args) {
    const scope = args.scope || 'all'
    const focus = (env.focus && env.focus()) || {}
    const out = {}

    if (scope === 'active' || scope === 'all') {
      const live = await env.rpc('session.active_list', { current_session_id: focus.sessionId || null }, 10000)
      out.active = ((live && live.sessions) || []).slice(0, 15).map(s => {
        threadIndex.set(s.id, { liveId: s.id, storedId: s.session_key, title: s.title, kind: 'live' })

        return {
          thread_id: s.id,
          title: harkClip(s.title || 'Untitled', 80),
          status: s.status,
          on_screen: Boolean(s.current),
          working: Boolean(GL_BUSY_STATUSES[s.status]),
          last_active_min_ago: Math.max(0, Math.round((harkNow() / 1000 - (s.last_active || 0)) / 60)),
          latest: harkClip(s.preview || '', 160)
        }
      })
    }

    if (scope === 'recent' || scope === 'all') {
      const stored = await env.rpc('session.list', { limit: 10 }, 10000)
      const liveKeys = new Set([...threadIndex.values()].map(v => v.storedId).filter(Boolean))
      out.recent = ((stored && stored.sessions) || [])
        .filter(s => !liveKeys.has(s.id))
        .slice(0, 10)
        .map(s => {
          threadIndex.set(s.id, { storedId: s.id, title: s.title, kind: 'stored' })

          return { thread_id: s.id, title: harkClip(s.title || s.preview || 'Untitled', 80), messages: s.message_count, latest: harkClip(s.preview || '', 140) }
        })
    }

    if (scope === 'bots' || scope === 'all') {
      try {
        const roster = await env.rpc('profiles.list', { include_sessions: true }, 15000)
        const liveByKey = new Map([...threadIndex.values()].filter(v => v.liveId && v.storedId).map(v => [v.storedId, v.liveId]))
        out.bots = ((roster && roster.profiles) || [])
          .filter(p => !p.is_default && p.canonical_session)
          .slice(0, 12)
          .map(p => {
            const chat = p.canonical_session
            const storedId = chat.resolved_id || chat.id
            const liveId = liveByKey.get(storedId) || ''
            const id = liveId || `bot:${p.name}`
            threadIndex.set(id, { liveId, storedId, profile: p.name, title: p.display_name || p.name, kind: 'bot', preview: chat.preview })

            return {
              thread_id: id,
              bot: p.display_name || p.name,
              live: Boolean(liveId),
              last_active_min_ago: chat.last_active ? Math.max(0, Math.round((harkNow() / 1000 - chat.last_active) / 60)) : null,
              latest: harkClip(chat.preview || '', 180)
            }
          })
      } catch (error) {
        out.bots_error = harkClip(error && error.message, 160)
      }
    }

    return out
  }

  async function readThread(args) {
    const raw = String(args.thread_id || '')
    // A job id is a fair thing for the voice to hold: check_hermes reports one, so resolve it.
    const job = (state.jobs || []).find(j => j.id === raw)
    const id = (job && job.sessionId) || raw
    const limit = Math.max(1, Math.min(Number(args.messages) || 8, 20))
    const known = threadIndex.get(id) || {}

    if (known.kind === 'bot' && !known.liveId) {
      return {
        thread_id: id,
        bot: known.title,
        note: 'This bot chat is not running right now; this is its latest message.',
        latest: harkClip(known.preview || '', 1200)
      }
    }

    const liveId = known.liveId || (known.kind ? '' : id)

    if (liveId) {
      try {
        const [history, live] = await Promise.all([
          env.rpc('session.history', { session_id: liveId }, 15000),
          env.rpc('session.active_list', {}, 10000).catch(() => null)
        ])
        const row = ((live && live.sessions) || []).find(s => s.id === liveId)
        const messages = (history && history.messages) || []

        // An id nobody knows, with nothing behind it, is a wrong id: say so instead of an empty read.
        if (!row && !known.kind && !messages.length) {
          return { error: `No thread called “${harkClip(id, 40)}”. list_threads gives the ids that exist; check_hermes gives a job's thread_id.` }
        }

        return {
          thread_id: id,
          title: (row && row.title) || known.title || '',
          status: row ? row.status : 'unknown',
          messages: harkCondense(messages, limit)
        }
      } catch (error) {
        log('debug', `live history for ${liveId} failed (${error && error.message}); trying the stored transcript`)
      }
    }

    const storedId = known.storedId || id
    try {
      const stored = await env.rest(`/thread/${encodeURIComponent(storedId)}?limit=${limit}`)

      return { thread_id: id, title: stored.title, status: 'not running', messages: stored.messages }
    } catch (error) {
      return { error: `No thread called “${harkClip(id, 40)}”. list_threads gives the ids that exist; check_hermes gives a job's thread_id.` }
    }
  }

  async function liveIdFor(threadId) {
    const id = String(threadId || '')
    if (!id) {
      const focus = (env.focus && env.focus()) || {}

      return focus.sessionId || ''
    }

    const known = threadIndex.get(id)
    if (known && known.liveId) {
      return known.liveId
    }

    if (known && known.storedId && !known.profile) {
      const target = await resolveTarget(id)

      return target.sessionId
    }

    return known ? '' : id
  }

  const CLIENT_TOOLS = {
    async look() {
      const shot = await env.rest('/look')

      if (!shot || shot.error || !shot.image) {
        return { error: (shot && shot.error) || 'The screenshot did not come back.' }
      }

      send({ realtimeInput: { video: { data: shot.image, mimeType: shot.mime || 'image/jpeg' } } })
      // Let the frame land before the model is told to describe it.
      await new Promise(resolve => setTimeout(resolve, 250))

      return { status: 'sent',
        note: 'The screenshot is in front of you now. Say what matters in one or two sentences, not the whole screen.' }
    },

    async list_mcp_tools(args) {
      const servers = await loadMcpCatalog(true)
      const want = String(args.server || '').trim().toLowerCase()
      const picked = want ? servers.filter(s => s.server.toLowerCase() === want) : servers

      if (want && !picked.length) {
        return { error: `No MCP server named ${args.server}.`, servers: servers.map(s => s.server) }
      }

      return {
        servers: picked.map(s => ({
          server: s.server,
          status: s.status,
          tools: want ? s.tools : s.tools.slice(0, 40).map(t => t.name),
          more: want ? undefined : Math.max(0, s.tools.length - 40) || undefined
        }))
      }
    },

    async use_mcp_tool(args, item) {
      if (harkSecretRequest(`read ${args.arguments || ''} ${args.goal || ''}`)) {
        return GL_SECRET_REFUSAL
      }
      const tool = String(args.tool || '').trim()
      if (!mcpToolKnown(tool)) {
        await loadMcpCatalog(true).catch(() => undefined)
      }
      if (!mcpToolKnown(tool)) {
        return { error: `${tool || 'That tool'} is not one of this profile's MCP tools. Call list_mcp_tools first.` }
      }

      const goal = harkSquash(args.goal || '')
      const input = typeof args.arguments === 'string' ? args.arguments.trim() : ''
      // A one-tool Hermes turn: Hermes' MCP trust gate, credentials and approvals stay in charge.
      const request =
        `Call the MCP tool \`${tool}\` once${input ? ` with these arguments: ${harkClip(input, 1500)}` : ''}.` +
        (goal ? ` Purpose: ${harkClip(goal, 300)}.` : '') +
        ' Use no other tools unless that call needs a required value you can look up. Reply with a short plain summary of its result.'

      return CLIENT_TOOLS.ask_hermes({ request, thread_id: args.thread_id, where: args.where }, item)
    },

    async agents_overview() {
      const roster = await env.rpc('profiles.list', { include_sessions: true }, 15000)
      const nowS = harkNow() / 1000
      const ago = ts => (ts ? Math.max(0, Math.round((nowS - ts) / 60)) : null)
      const profiles = ((roster && roster.profiles) || []).slice(0, 24).map(p => {
        const bot = p.canonical_session
        const worker = p.worker_session

        return {
          profile: p.name,
          name: p.display_name || p.name,
          default: Boolean(p.is_default),
          description: harkClip(p.description || '', 200) || undefined,
          model: p.model || 'not set',
          provider: p.provider || 'not set',
          skills: p.skill_count || 0,
          bot_chat: bot ? { latest: harkClip(bot.preview || '', 160), last_active_min_ago: ago(bot.last_active) } : undefined,
          last_chat: !bot && p.last_session ? { title: harkClip(p.last_session.title || '', 80), last_active_min_ago: ago(p.last_session.last_active) } : undefined,
          working_on: worker ? harkClip(worker.title || worker.source || 'a background job', 100) : undefined
        }
      })

      return { count: profiles.length, profiles }
    },

    async ask_hermes(args, item) {
      const request = harkSquash(args.request)

      if (!request) {
        return { error: 'request is empty' }
      }

      if (harkSecretRequest(request)) {
        return GL_SECRET_REFUSAL
      }

      const previous = (state.jobs || []).slice(-1)[0] || null
      const target = await taskTarget(args, previous)

      // One job per chat: a second request for the same chat would fight the first one. Another
      // chat runs alongside, which is how the voice keeps working while it talks.
      const clash = (state.jobs || []).find(j => j.status === 'working' && j.sessionId && j.sessionId === target.sessionId)
      if (clash && !args.thread_id) {
        return {
          status: 'busy',
          working_on: harkClip(clash.request, 160),
          note: routeOf('message_thread')
            ? `Nothing was sent and the running job continues. If this changes that job, call message_thread with no thread_id. If it is separate, send it to a new session (where new) or tell the user ${state.agentName} is busy with that chat.`
            : `Nothing was sent and the running job continues. Tell the user ${state.agentName} is busy with that chat.`
        }
      }

      if (target.sessionId) {
        const live = await env.rpc('session.active_list', {}, 10000).catch(() => null)
        const row = ((live && live.sessions) || []).find(s => s.id === target.sessionId)

        if (row && GL_BUSY_STATUSES[row.status]) {
          return {
            status: 'busy',
            note: 'That chat is in the middle of other work. Ask the user whether to steer it with this request (message_thread mode steer), stop it first, or wait.'
          }
        }
      }

      const sessionId = await submitToHermes(target.sessionId, request, target.viaComposer, target.fresh)
      const delegation = { id: nextId('d'), request, sessionId, status: 'working', lastTool: '', partial: '', result: '', startedAt: harkNow(), toolCount: 0 }
      harkEvent(env, { event: 'job.start', job: delegation.id, session: sessionId || '', args: { request, where: args.where || 'open_chat' } })
      // How many jobs the stage and the tools keep is a setting, not a code decision.
      state.jobs = [...(state.jobs || []), delegation].slice(-jobCap())
      set({ delegation })

      if (sessionId) {
        startTracking()
      }

      item.detail = harkClip(request, 140)

      return { status: 'started', note: `${state.agentName} is working on it in the background. Its result will arrive as a [Hermes update] message; keep talking with the user meanwhile.` }
    },

    async check_hermes(args) {
      const jobs = state.jobs || []
      const active = activeJobs()
      const pick = args && args.job ? jobs.find(j => j.id === args.job) : null
      const one = pick || (active.length === 1 ? active[0] : null)

      const detail = d => ({
        job: d.id,
        thread_id: d.sessionId || undefined,
        status: d.status,
        request: harkClip(d.request, 200),
        seconds_running: Math.round(((d.finishedAt || harkNow()) - d.startedAt) / 1000),
        current_tool: d.lastTool || null,
        tools_used: d.toolCount || 0,
        partial_answer: d.status === 'working' ? harkClip(harkPlain(d.partial), 600) : undefined,
        result: d.status !== 'working' ? d.result : undefined
      })

      if (one) {
        return detail(one)
      }
      if (active.length > 1) {
        return {
          status: 'working',
          jobs: active.map(d => ({
            job: d.id,
            thread_id: d.sessionId || undefined,
            request: harkClip(d.request, 120),
            current_tool: d.lastTool || null,
            seconds_running: Math.round((harkNow() - d.startedAt) / 1000)
          })),
          note: 'Several jobs are running. Say what each one is doing, and ask which one the user means when it matters.'
        }
      }
      const last = jobs.slice(-1)[0]
      if (!last) {
        return { status: 'idle', note: 'Nothing has been delegated in this call.' }
      }

      return detail(last)
    },

    async cancel_hermes(args) {
      const active = activeJobs()
      const d = args && args.job
        ? (state.jobs || []).find(j => j.id === args.job && j.status === 'working')
        : (active.length === 1 ? active[0] : null)

      if (!d) {
        if (active.length > 1) {
          return {
            status: 'which',
            jobs: active.map(j => ({ job: j.id, request: harkClip(j.request, 120) })),
            note: 'More than one job is running. Ask the user which one to stop, then call this again with its job id.'
          }
        }

        return { status: 'nothing to cancel' }
      }

      const response = await env.rpc('session.interrupt', { session_id: d.sessionId }, 10000)
      d.status = 'failed'
      d.finishedAt = harkNow()
      d.result = 'Stopped by the user.'
      if (!activeJobs().length) {
        stopTracking()
      }
      syncDelegationPointer()

      return { status: response && response.interrupted === false ? 'was not running' : 'stopped' }
    },

    list_threads: listThreads,
    read_thread: readThread,

    async message_thread(args) {
      const message = harkSquash(args.message)

      if (harkSecretRequest(message)) {
        return GL_SECRET_REFUSAL
      }

      if (state.delegation && state.delegation.approval && GL_APPROVAL_WORDS.test(message)) {
        return { status: 'not_sent', note: 'Messages cannot answer an approval. Nothing was sent. Tell the user to answer it themselves.' }
      }

      const job = newestJob()
      const sessionId = args.thread_id ? await liveIdFor(args.thread_id) : job && job.sessionId

      if (!sessionId) {
        return { error: args.thread_id ? 'That thread is not running in this app, so it cannot be messaged from here.' : 'Nothing was sent, because Hermes is not working on anything for this call. For a follow-up to its last answer, call ask_hermes with where last_task.' }
      }
      if (!message) {
        return { error: 'message is empty' }
      }

      const live = await env.rpc('session.active_list', {}, 10000).catch(() => null)
      const row = ((live && live.sessions) || []).find(s => s.id === sessionId)
      const running = row ? Boolean(GL_BUSY_STATUSES[row.status]) : false
      const mode = args.mode || 'auto'

      if ((mode === 'steer' || mode === 'auto') && running) {
        const response = await env.rpc('session.steer', { session_id: sessionId, text: message }, 15000)

        return { delivered_as: 'steer', status: response && response.status }
      }

      if (mode === 'steer') {
        return { error: 'That thread is idle, so there is no running turn to steer. Use new_turn instead.' }
      }

      await env.rpc('prompt.submit', { session_id: sessionId, text: message }, 30000)

      return { delivered_as: 'new_turn', status: 'started' }
    },

    async stop_thread(args) {
      const sessionId = await liveIdFor(args.thread_id)
      if (!sessionId) {
        return { error: 'That thread is not running in this app.' }
      }

      const response = await env.rpc('session.interrupt', { session_id: sessionId }, 10000)

      return { status: response && response.status }
    },

    async list_subagents(args) {
      const sessionId = await liveIdFor(args.thread_id)
      if (!sessionId) {
        return { error: 'That thread is not running in this app.' }
      }

      const roster = await env.rpc('subagent.list', { session_id: sessionId }, 10000)
      const subagents = ((roster && roster.subagents) || []).slice(0, 8)
      const detailed = []

      for (const child of subagents) {
        const row = {
          subagent_id: child.subagent_id || child.id,
          goal: harkClip(child.goal || child.title || '', 200),
          status: child.status,
          last_tool: child.last_tool || null
        }

        if (detailed.length < 3 && row.subagent_id && !GL_TERMINAL_STATUSES[String(child.status || '')]) {
          try {
            const tail = await env.rpc('subagent.tail', { session_id: sessionId, subagent_id: row.subagent_id }, 10000)
            if (tail && tail.available) {
              row.latest_output = harkClip(harkPlain(String(tail.text || '').slice(-1200)), 600)
            }
          } catch {
            // tail is best-effort
          }
        }

        detailed.push(row)
      }

      return { thread_id: args.thread_id || sessionId, subagents: detailed, count: subagents.length }
    },

    async steer_subagent(args) {
      if (harkSecretRequest(args.message || args.guidance || args.text)) {
        return GL_SECRET_REFUSAL
      }
      const sessionId = await liveIdFor(args.thread_id)
      const response = await env.rpc('subagent.steer', { session_id: sessionId, subagent_id: String(args.subagent_id || ''), text: harkSquash(args.message) }, 15000)

      return { status: response && response.status }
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

  // The profile's MCP tools, shaped small enough to ride into the call's instructions.
  async function refreshBrief() {
    const servers = await loadMcpCatalog(true)
    mcpBrief = servers
      .filter(s => s.tools.length)
      .slice(0, 12)
      .map(s => ({ server: s.server, tools: s.tools.slice(0, 30).map(t => t.name) }))
  }

  // A pause belongs to pause_listening; a call that ends cancels it.
  function cancelPause() {
    if (pauseTimer) {
      window.clearTimeout(pauseTimer)
      pauseTimer = 0
    }
  }

  return {
    loadMcpCatalog,
    cancelPause,
    refreshBrief,
    runTool,
    listenForApproval,
    cancelledCalls,
    syncApproval,
    answerApproval,
    gestureAnswered,
    startTracking,
    stopTracking,
    finishDelegation,
    dropApproval,
    visual,
    noteProgress,
    notePartial,
    threadIndex,
    CLIENT_TOOLS,
    enqueueTool,
    cancelQueuedTool,
    clearToolQueue,
    jobCap,
    pollJob,
    mcpBrief: () => mcpBrief
  }
}

