// ── link: the socket, the session token, and when it is safe to speak ──────────────────────────

function harkLink(env, store, audio, wire) {
  const { state, set, log, addTranscript, sealTranscript } = store
  const { playPcm, flushPlayback, clock, idle: audioIdle } = audio

  let ws = null
  let wsGen = 0
  let session = null // last /session response
  let resumeHandle = ''
  let reconnecting = false
  let reconnectAttempts = 0
  let ending = false
  let noticesSince = 0
  let turnOpen = false
  let turnStartedAt = 0
  let turnFirstAudioMs = null
  let turnToolWaitMs = 0
  let turnToolCount = 0
  // Follow-through guard: what the model said this turn, whether it called a tool, and whether
  // it was already nudged since the user last spoke (one nudge per user turn, never a loop).
  let turnSpeech = ''
  let turnTools = 0
  let nudged = false
  const pendingNotices = []
  let noticeTimer = 0
  let pendingSwap = null // { persona, voice } — reconnect after the current answer
  let endAfterTurn = false
  let endRequestedAt = 0
  let goodbyeNudged = false
  let quotaStep = 0
  let noSearch = false
  let freshContext = {}
  let voiceApproval = false

  // Follow-through guard: what the model said this turn, whether it called a tool, and whether
  // it was already nudged since the user last spoke (one nudge per user turn, never a loop).

  // ── socket ───────────────────────────────────────────────────────────────────────────────────

  function send(frame) {
    if (ws && ws.readyState === 1) {
      ws.send(JSON.stringify(frame))

      return true
    }

    return false
  }

  async function mintSession(overrides) {
    const context = {
      ...(overrides.context || {}),
      ...(wire.mcpBrief && wire.mcpBrief().length ? { mcp: wire.mcpBrief() } : {}),
      time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone
    }
    const response = await env.rest('/session', {
      method: 'POST',
      body: {
        model: overrides.model || state.model || undefined,
        voice: overrides.voice || state.voice || undefined,
        persona: overrides.persona || state.persona || undefined,
        resume_handle: overrides.resumeHandle || '',
        no_search: noSearch || undefined,
        noise: audio.noiseLevel ? audio.noiseLevel() : undefined,
        context
      }
    })

    if (!response || !response.token) {
      throw new Error((response && (response.detail || response.error)) || 'The plugin backend did not return a session.')
    }

    return response
  }

  function openSocket(minted, { fresh }) {
    return new Promise((resolve, reject) => {
      const gen = (wsGen += 1)
      const socket = new WebSocket(`${minted.ws_url}?access_token=${encodeURIComponent(minted.token)}`)
      socket.binaryType = 'arraybuffer'
      let ready = false
      const timeout = window.setTimeout(() => {
        if (!ready) {
          try {
            socket.close()
          } catch {
            // ignore
          }
          reject(new Error('Gemini did not answer the call setup in time.'))
        }
      }, 15000)

      socket.onopen = () => {
        socket.send(JSON.stringify({ setup: { model: `models/${minted.model}` } }))
      }

      socket.onmessage = event => {
        let frame
        try {
          const text = typeof event.data === 'string' ? event.data : new TextDecoder().decode(event.data)
          frame = JSON.parse(text)
        } catch {
          return
        }

        if (!ready && frame.setupComplete) {
          ready = true
          window.clearTimeout(timeout)
          const old = ws
          ws = socket
          if (old && old !== socket) {
            try {
              old.close(1000, 'replaced')
            } catch {
              // ignore
            }
          }
          resolve({ fresh })

          return
        }

        if (gen === wsGen || socket === ws) {
          handleFrame(frame)
        }
      }

      socket.onerror = () => {
        if (!ready) {
          window.clearTimeout(timeout)
          reject(new Error('Could not connect to hark.'))
        }
      }

      socket.onclose = event => {
        window.clearTimeout(timeout)

        if (!ready) {
          reject(new Error(event.reason ? harkCloseInfo(event).message : 'Gemini closed the call during setup.'))

          return
        }

        if (socket !== ws || ending) {
          return
        }

        ws = null
        log('warn', `socket closed ${event.code} ${event.reason || ''}`)

        // 1000 with a reason after goAway is routine; anything else is retried while resumable.
        const info = harkCloseInfo(event)
        if (info.quota && recoverFromQuota()) {
          return
        }
        if (info.final) {
          wire.fail(info.message)

          return
        }

        void reconnect('dropped')
      }
    })
  }

  // The default setup can be over a free key's quota when a lighter one is not: drop Search, then
  // fall back to the 2.5 model. Only before Gemini has spoken, so a live call never changes silently.
  function recoverFromQuota() {
    if (clock().lastAudioAt >= state.startedAt || quotaStep >= 2 || ending) {
      return false
    }
    quotaStep += 1
    noSearch = true
    const model = quotaStep === 2 && state.model !== GL_FALLBACK_MODEL ? GL_FALLBACK_MODEL : undefined
    if (model) {
      addTranscript('system', `Out of quota on ${state.model}, so this call uses ${model}.`, true)
    }
    log('warn', `quota close before the first reply: retrying (step ${quotaStep})`)
    connect({ model, context: freshContext })
      .then(() => set({ phase: 'live' }))
      .catch(error => {
        if (!(/quota/i.test(String(error && error.message)) && recoverFromQuota())) {
          wire.fail((error && error.message) || String(error))
        }
      })

    return true
  }

  async function connect(overrides) {
    const minted = await mintSession(overrides)
    session = minted
    freshContext = overrides.context || {}
    voiceApproval = Boolean(minted.voice_approval)
    set({ agentName: minted.agent_name || state.agentName, model: minted.model, voice: minted.voice, persona: minted.persona, personaLabel: minted.persona_label || minted.persona })
    await openSocket(minted, { fresh: !overrides.resumeHandle })

    return minted
  }

  function carryOver() {
    return state.transcript
      .filter(t => t.role === 'user' || t.role === 'assistant')
      .slice(-24)
      .map(t => `${t.role === 'user' ? 'User' : 'You'}: ${harkSquash(t.text)}`)
      .join('\n')
  }

  async function reconnect(reason, swap) {
    if (reconnecting || ending) {
      return
    }

    reconnecting = true
    turnOpen = false
    set({ phase: 'reconnecting', interactionStatus: 'IDLE' })
    flushPlayback()
    wire.clearToolQueue()

    try {
      while (reconnectAttempts < GL_RECONNECT_ATTEMPTS && !ending) {
        reconnectAttempts += 1

        try {
          if (swap) {
            // A persona/voice/model change needs a new system instruction or Live model, so it is a new session
            // that carries the conversation over as context instead of a resumed one.
            await connect({ model: swap.model || state.model, persona: swap.persona, voice: swap.voice, context: { carry_over: carryOver() } })
          } else {
            await connect({ resumeHandle: resumeHandle, context: resumeHandle ? {} : { carry_over: carryOver() } })
          }

          reconnectAttempts = 0
          set({ phase: 'live', error: '' })
          addTranscript('system', swap ? `Switched to ${state.personaLabel} · ${state.voice}` : 'Reconnected', true)
          if (swap) {
            send({ realtimeInput: { text: '[System] The voice settings just changed. Say one short sentence in the new style to confirm.' } })
          }

          return
        } catch (error) {
          log('warn', `reconnect (${reason}) failed: ${error && error.message}`)
          if (resumeHandle) {
            // A resumption handle that expired fails the setup itself. Drop it and carry the
            // conversation over as context instead, so a long call survives its own socket.
            resumeHandle = ''
          }
          await new Promise(r => window.setTimeout(r, 600 * reconnectAttempts))
        }
      }

      wire.fail('Lost the connection to hark.')
    } finally {
      reconnecting = false
    }
  }

  function handleFrame(frame) {
    if (frame.sessionResumptionUpdate) {
      const update = frame.sessionResumptionUpdate
      if (update.resumable && update.newHandle) {
        resumeHandle = update.newHandle
      }
    }

    if (frame.goAway) {
      // The socket is about to rotate (~10 min lifetime). Resume on a fresh token now.
      void reconnect('goAway')
    }

    if (frame.toolCall && Array.isArray(frame.toolCall.functionCalls)) {
      for (const call of frame.toolCall.functionCalls) {
        turnTools += 1
        wire.enqueueTool(call)
      }
    }

    if (frame.toolCallCancellation && Array.isArray(frame.toolCallCancellation.ids)) {
      for (const id of frame.toolCallCancellation.ids) {
        wire.cancelledCalls.add(id)
        wire.cancelQueuedTool(id)
      }
    }

    const rawInteraction = frame.interactionStatus || (frame.serverContent && frame.serverContent.interactionStatus)
    const interactionVal = typeof rawInteraction === 'string'
      ? rawInteraction
      : rawInteraction && typeof rawInteraction.status === 'string'
        ? rawInteraction.status
        : ''
    if (interactionVal === 'IN_PROGRESS' || interactionVal === 'IDLE') {
      if (state.interactionStatus !== interactionVal) {
        set({ interactionStatus: interactionVal })
      }
      if (interactionVal === 'IN_PROGRESS') {
        turnOpen = true
      } else {
        turnOpen = false
        scheduleNotices(clock().playing ? 0 : 350)
      }
    }

    const content = frame.serverContent

    if (!content) {
      return
    }

    if (content.interrupted) {
      flushPlayback()
      sealTranscript('assistant')
    }

    if (content.inputTranscription && content.inputTranscription.text) {
      sealTranscript('assistant')
      addTranscript('user', harkFixName(content.inputTranscription.text), false)
      nudged = false
      turnStartedAt = harkNow()
      turnFirstAudioMs = null
      turnToolWaitMs = 0
      turnToolCount = 0
      set({ userSpeaking: true })
      wire.listenForApproval()
    }

    if (content.modelTurn && Array.isArray(content.modelTurn.parts)) {
      turnOpen = true
      sealTranscript('user')
      if (state.userSpeaking) {
        set({ userSpeaking: false })
      }

      for (const part of content.modelTurn.parts) {
        if (part.inlineData && part.inlineData.data && String(part.inlineData.mimeType || '').startsWith('audio/pcm')) {
          if (turnStartedAt && turnFirstAudioMs === null) {
            turnFirstAudioMs = harkNow() - turnStartedAt
          }
          playPcm(part.inlineData.data)
        }
      }
    }

    if (content.outputTranscription && content.outputTranscription.text) {
      sealTranscript('user')
      const spoken = content.outputTranscription.text.replace(/<no speech>(\{[^}]*\})?/gi, '')
      addTranscript('assistant', spoken, false)
      turnSpeech += spoken
    }

    if (content.turnComplete) {
      if (turnStartedAt) {
        harkEvent(env, {
          event: 'turn.end',
          ms: harkNow() - turnStartedAt,
          first_audio_ms: turnFirstAudioMs === null ? undefined : turnFirstAudioMs,
          tool_wait_ms: turnToolCount > 0 ? turnToolWaitMs : undefined
        })
        if (turnFirstAudioMs !== null && typeof env.rest === 'function') {
          void env.rest('/telemetry', { method: 'POST', body: { kind: 'first_audio_ms', ms: turnFirstAudioMs } }).catch(() => undefined)
        }
        if (turnToolCount > 0 && turnToolWaitMs > 0 && typeof env.rest === 'function') {
          void env.rest('/telemetry', { method: 'POST', body: { kind: 'tool_wait_ms', ms: turnToolWaitMs } }).catch(() => undefined)
        }
        turnStartedAt = 0
        turnFirstAudioMs = null
        turnToolWaitMs = 0
        turnToolCount = 0
      }
      turnOpen = false
      sealTranscript('assistant')
      if (state.userSpeaking) {
        set({ userSpeaking: false })
      }
      scheduleNotices(clock().playing ? 0 : 350)
      checkFollowThrough()

      if (endAfterTurn && !goodbyeNudged && clock().lastAudioAt < endRequestedAt - 4000) {
        // The model hung up without speaking: give it one turn to say goodbye (the timer still ends it).
        goodbyeNudged = true
        send({ realtimeInput: { text: '[System] Say a short goodbye out loud now.' } })
      } else if (endAfterTurn) {
        endAfterTurn = false
        afterPlayback(() => void wire.stop('goodbye'))
      } else if (pendingSwap) {
        const swap = pendingSwap
        pendingSwap = null
        afterPlayback(() => void reconnect('swap', swap))
      }
    }
  }

  // Native-audio models sometimes announce an action ("I'll ask Hermes to check") and end the
  // turn without calling the tool, so nothing happens. Catch that once and make it act or own up.
  function checkFollowThrough() {
    const spoke = turnSpeech
    const tools = turnTools
    turnSpeech = ''
    turnTools = 0

    const working = state.delegation && state.delegation.status === 'working'

    // While Hermes is already on it, "I'll check on that" is about the running work, not a new job.
    if (nudged || tools > 0 || working || endAfterTurn || pendingSwap || !harkPromisedAction(spoke)) {
      return
    }

    nudged = true
    log('info', 'model promised an action without a tool call; nudging')
    send({
      realtimeInput: {
        text:
          '[System] You just said you would do something, but you called no tool, so nothing is happening. ' +
          'Call the matching tool now (or mission for multi-step work) and do not repeat what you already said. ' +
          'If you can answer it yourself, just answer.'
      }
    })
  }

  function afterPlayback(fn) {
    const wait = () => {
      if (audioIdle()) {
        fn()
      } else {
        window.setTimeout(wait, 150)
      }
    }

    window.setTimeout(wait, 150)
  }

  // ── system updates into the conversation ─────────────────────────────────────────────────────
  // Injected text interrupts a model that is mid-answer, so updates wait for a quiet moment:
  // the model finished its turn and its audio, and the user is not talking.

  function queueNotice(text) {
    if (!pendingNotices.length) {
      noticesSince = harkNow()
    }
    pendingNotices.push(text)
    scheduleNotices(0)
  }

  function scheduleNotices(delay) {
    if (noticeTimer) {
      window.clearTimeout(noticeTimer)
    }

    noticeTimer = window.setTimeout(flushNotices, delay)
  }

  function flushNotices() {
    noticeTimer = 0

    if (!pendingNotices.length || state.phase !== 'live') {
      return
    }

    const now = harkNow()
    const speaking = clock()
    const modelBusy = turnOpen || speaking.playing > 0 || now - speaking.lastAudioAt < 600
    // After 8 s an update stops waiting for the user to go quiet (a noisy room never does); it
    // still never talks over the model.
    const userBusy = now - noticesSince < 8000 && (state.userSpeaking || now - speaking.lastUserVoiceAt < 900)

    if (modelBusy || userBusy) {
      scheduleNotices(500)

      return
    }

    const text = pendingNotices.splice(0, pendingNotices.length).join('\n\n')
    send({ realtimeInput: { text } })
    addTranscript('system', harkClip(harkNoticeShown(text), 400), true)
  }

  // ── lifecycle ────────────────────────────────────────────────────────────────────────────────

  function begin() {
    ending = false
    turnOpen = false
    reconnectAttempts = 0
    resumeHandle = ''
    pendingSwap = null
    endAfterTurn = false
    endRequestedAt = 0
    goodbyeNudged = false
    quotaStep = 0
    noSearch = false
    freshContext = {}
    pendingNotices.length = 0
  }

  function end() {
    ending = true
  }

  function teardown() {
    if (ws) {
      try {
        ws.close(1000, 'call ended')
      } catch {
        // ignore
      }
      ws = null
    }

    if (noticeTimer) {
      window.clearTimeout(noticeTimer)
      noticeTimer = 0
    }
  }

  function live() {
    return Boolean(ws && ws.readyState === 1)
  }

  function resetNudge() {
    nudged = false
  }

  // A persona or voice change waits for the answer to finish, then reconnects with it.
  function swapLater(swap) {
    pendingSwap = swap
  }

  // The goodbye turn gets 9 s; if the model stays silent, hang up anyway.
  function hangupAfterGoodbye() {
    endAfterTurn = true
    endRequestedAt = harkNow()
    window.setTimeout(() => {
      if (endAfterTurn) {
        void wire.stop('goodbye')
      }
    }, 9000)
  }

  return {
    begin,
    end,
    teardown,
    live,
    resetNudge,
    swapLater,
    hangupAfterGoodbye,
    send,
    connect,
    reconnect,
    handleFrame,
    queueNotice,
    scheduleNotices,
    flushNotices,
    afterPlayback,
    checkFollowThrough,
    recoverFromQuota,
    carryOver,
    session: () => session,
    voiceApproval: () => voiceApproval,
    noteToolWait: ms => { turnToolWaitMs += ms; turnToolCount += 1 }
  }
}

// ── audio: the microphone, the speaker, and their levels ────────────────────────────────────────

