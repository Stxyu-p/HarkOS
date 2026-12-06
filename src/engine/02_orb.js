const GL_TAU = Math.PI * 2

function harkArc(x, y, rx, ry, from, to) {
  const points = []
  for (let i = 0; i <= 40; i += 1) {
    const a = from + ((to - from) * i) / 40
    points.push([x + Math.cos(a) * rx, y + Math.sin(a) * ry])
  }

  return points
}

function harkBox(l, t, r, b, c) {
  const q = Math.PI / 2

  return [...harkArc(r - c, t + c, c, c, -q, 0), ...harkArc(r - c, b - c, c, c, 0, q), ...harkArc(l + c, b - c, c, c, q, q * 2), ...harkArc(l + c, t + c, c, c, q * 2, q * 3), [r - c, t]]
}

function harkGear() {
  const points = []
  for (let i = 0; i <= 160; i += 1) {
    const a = (i / 160) * GL_TAU
    points.push([Math.cos(a), Math.sin(a)].map(v => v * (0.72 + 0.22 * Math.max(-1, Math.min(1, Math.sin(a * 8) * 3)))))
  }

  return points
}

const GL_SYMBOLS = {
  ring: [harkArc(0, 0, 0.8, 0.8, 0, GL_TAU)],
  idle: [harkArc(0, 0, 0.26, 0.26, 0, GL_TAU)],
  terminal: [harkBox(-0.92, -0.74, 0.92, 0.74, 0.16), [[-0.52, -0.32], [-0.12, 0], [-0.52, 0.32]], [[0.04, 0.34], [0.52, 0.34]]],
  web: [harkArc(0, 0, 0.94, 0.94, 0, GL_TAU), harkArc(0, 0, 0.4, 0.94, 0, GL_TAU), [[-0.94, 0], [0.94, 0]]],
  file: [[[0.2, -0.94], [-0.68, -0.94], [-0.68, 0.94], [0.68, 0.94], [0.68, -0.46], [0.2, -0.94], [0.2, -0.46], [0.68, -0.46]], [[-0.36, 0.06], [0.36, 0.06]], [[-0.36, 0.48], [0.36, 0.48]]],
  search: [harkArc(-0.16, -0.16, 0.66, 0.66, 0, GL_TAU), [[0.31, 0.31], [0.92, 0.92]]],
  memory: [harkArc(0, -0.62, 0.78, 0.3, 0, GL_TAU), [[-0.78, -0.62], [-0.78, 0.62]], [[0.78, -0.62], [0.78, 0.62]], harkArc(0, 0.62, 0.78, 0.3, 0, Math.PI), harkArc(0, 0, 0.78, 0.3, 0, Math.PI)],
  mcp: [[[-0.3, -0.96], [-0.3, -0.42]], [[0.3, -0.96], [0.3, -0.42]], [[-0.64, -0.42], [0.64, -0.42]], harkArc(0, -0.42, 0.64, 0.98, 0, Math.PI), [[0, 0.56], [0, 0.96]]],
  phone: [harkBox(-0.52, -0.96, 0.52, 0.96, 0.18), [[-0.16, -0.72], [0.16, -0.72]], [[-0.2, 0.72], [0.2, 0.72]]],
  agent: [harkArc(0, -0.46, 0.44, 0.44, 0, GL_TAU), harkArc(0, 0.94, 0.84, 0.92, Math.PI, GL_TAU), [[-0.84, 0.94], [0.84, 0.94]]],
  code: [[[-0.36, -0.62], [-0.94, 0], [-0.36, 0.62]], [[0.36, -0.62], [0.94, 0], [0.36, 0.62]], [[0.18, -0.8], [-0.18, 0.8]]],
  edit: [[[-0.8, 0.8], [-0.62, 0.2], [0.38, -0.8], [0.8, -0.38], [-0.2, 0.62], [-0.8, 0.8]], [[0.16, -0.58], [0.58, -0.16]]],
  browser: [harkBox(-0.94, -0.76, 0.94, 0.76, 0.14), [[-0.94, -0.34], [0.94, -0.34]], [[-0.5, 0.06], [0.5, 0.06]], [[-0.5, 0.38], [0.18, 0.38]]],
  screen: [harkBox(-0.94, -0.76, 0.94, 0.4, 0.1), [[0, 0.4], [0, 0.82]], [[-0.42, 0.82], [0.42, 0.82]]],
  pointer: [[[-0.5, -0.92], [-0.5, 0.6], [-0.12, 0.24], [0.14, 0.88], [0.42, 0.76], [0.14, 0.14], [0.62, 0.14], [-0.5, -0.92]]],
  image: [harkBox(-0.94, -0.76, 0.94, 0.76, 0.12), [[-0.94, 0.52], [-0.3, -0.1], [0.1, 0.3], [0.4, 0], [0.94, 0.52]], harkArc(0.42, -0.36, 0.16, 0.16, 0, GL_TAU)],
  eye: [harkArc(0, 0, 0.96, 0.54, 0, GL_TAU), harkArc(0, 0, 0.26, 0.26, 0, GL_TAU)],
  video: [harkBox(-0.94, -0.76, 0.94, 0.76, 0.14), [[-0.26, -0.38], [0.42, 0], [-0.26, 0.38], [-0.26, -0.38]]],
  audio: [[-0.8, 0.26], [-0.48, 0.6], [-0.16, 0.92], [0.16, 0.5], [0.48, 0.76], [0.8, 0.3]].map(([x, h]) => [[x, -h], [x, h]]),
  skill: [[[0, -0.6], [-0.4, -0.82], [-0.94, -0.72], [-0.94, 0.7], [-0.4, 0.6], [0, 0.82], [0.4, 0.6], [0.94, 0.7], [0.94, -0.72], [0.4, -0.82], [0, -0.6], [0, 0.82]]],
  todo: [-0.62, 0, 0.62].flatMap(y => [[[-0.88, y], [-0.7, y + 0.18], [-0.42, y - 0.2]], [[-0.16, y], [0.92, y]]]),
  clock: [harkArc(0, 0, 0.94, 0.94, 0, GL_TAU), [[0, -0.58], [0, 0], [0.4, 0.26]]],
  calendar: [harkBox(-0.84, -0.74, 0.84, 0.9, 0.12), [[-0.84, -0.3], [0.84, -0.3]], [[-0.42, -0.96], [-0.42, -0.54]], [[0.42, -0.96], [0.42, -0.54]], [[-0.42, 0.14], [0.42, 0.14]], [[-0.42, 0.5], [0.1, 0.5]]],
  board: [harkBox(-0.94, -0.84, -0.38, 0.84, 0.1), harkBox(-0.28, -0.84, 0.28, 0.3, 0.1), harkBox(0.38, -0.84, 0.94, 0.56, 0.1)],
  message: [harkBox(-0.94, -0.78, 0.94, 0.44, 0.24), [[-0.42, 0.44], [-0.52, 0.92], [0.04, 0.44]]],
  question: [harkArc(0, -0.42, 0.48, 0.48, Math.PI, Math.PI * 2.5), [[0, 0.06], [0, 0.34]], harkArc(0, 0.72, 0.1, 0.1, 0, GL_TAU)],
  folder: [[[-0.94, -0.64], [-0.34, -0.64], [-0.14, -0.38], [0.94, -0.38], [0.94, 0.76], [-0.94, 0.76], [-0.94, -0.64]]],
  home: [[[-0.94, -0.04], [0, -0.9], [0.94, -0.04]], [[-0.66, -0.24], [-0.66, 0.86], [0.66, 0.86], [0.66, -0.24]], [[-0.2, 0.86], [-0.2, 0.28], [0.2, 0.28], [0.2, 0.86]]],
  tool: [harkGear(), harkArc(0, 0, 0.3, 0.3, 0, GL_TAU)]
}

// First match wins, so the more specific names come first.
const GL_TOOL_SYMBOLS = [
  ['mcp', /mcp|connection/],
  ['calendar', /calendar|reminder/],
  ['clock', /alarm|cron|schedule|timer/],
  ['phone', /mobile|phone/],
  ['home', /^ha_|home/],
  ['board', /kanban/],
  ['todo', /todo|task_list/],
  ['agent', /delegate|subagent|agent/],
  ['skill', /skill|catalog/],
  ['memory', /memory|recall|session_search/],
  ['question', /clarify/],
  ['message', /message|discord|^yb_|slack|telegram|whatsapp|email|comment|send_/],
  ['folder', /drive|feishu_doc|folder/],
  ['video', /video/],
  ['eye', /vision/],
  ['image', /image/],
  ['audio', /speech|tts|audio|transcri/],
  ['pointer', /computer_use|gui_tour/],
  ['browser', /browser/],
  ['web', /web|fetch|http/],
  ['search', /search|grep|find/],
  ['terminal', /terminal|shell|bash|process/],
  ['code', /execute_code|python|code/],
  ['screen', /desktop|window|pane|preview|theme|tip/],
  ['edit', /patch|edit|write/],
  ['file', /file|(^|_)read/]
]

function harkSymbolFor(name) {
  const n = String(name || '').toLowerCase()
  const match = GL_TOOL_SYMBOLS.find(([, pattern]) => pattern.test(n))

  return match ? match[0] : 'tool'
}

// Easing for the messenger's hop. All take 0..1 and clamp outside it.
const harkSmooth = x => (x <= 0 ? 0 : x >= 1 ? 1 : x * x * (3 - 2 * x))
const harkSpring = x => (x <= 0 ? 0 : x >= 1 ? 1 : 1 - Math.exp(-6 * x) * Math.cos(7 * x))


// The one wording for the call's phase, shared by both shells so they cannot drift.
function harkTaskQueue(call) {
  if (!call) {
    return []
  }

  const rows = []
  const jobs = call.jobs || []
  const activities = call.activity || []

  jobs.forEach(job => {
    rows.push({
      id: `job:${job.id}`,
      ts: job.startedAt,
      title: job.request || 'Hermes task',
      detail: job.status === 'working' && job.lastTool ? `Using ${job.lastTool}` : job.result || '',
      status: job.status === 'working' ? 'working' : job.status === 'failed' ? 'failed' : 'done'
    })
  })

  activities.forEach(item => rows.push({
    id: `activity:${item.id}`,
    ts: item.ts,
    title: item.label || item.name || 'Tool call',
    detail: item.detail || '',
    status: item.status === 'running' ? 'working' : item.status === 'error' ? 'failed' : 'done'
  }))

  ;((call.toolQueue && call.toolQueue.waiting) || []).forEach((name, index) => rows.push({
    id: `queued:${index}:${name}`,
    title: name,
    detail: 'Waiting to run',
    status: 'queued'
  }))

  const sorted = rows.sort((a, b) => Number(b.ts || b.startedAt || 0) - Number(a.ts || a.startedAt || 0))
  const retained = { working: 0, failed: 0, done: 0 }

  return sorted.filter(row => {
    if (row.status === 'queued' || row.status === 'working') {
      return true
    }

    retained[row.status] += 1
    return retained[row.status] <= 2
  })
}

function harkPhaseLabel(call) {
  if (!call) {
    return 'Ready'
  }
  switch (call.phase) {
    case 'connecting':
      return 'Connecting…'
    case 'reconnecting':
      return 'Reconnecting…'
    case 'error':
      return 'Call failed'
    case 'ending':
      return 'Ending…'
    case 'live': {
      if (call.muted) {
        return call.pausedUntil ? 'Paused' : 'Muted'
      }
      const running = (call.jobs || []).filter(j => j.status === 'working').length
      if (running > 1) {
        return `${running} jobs running`
      }
      if (call.modelSpeaking) {
        return 'Speaking'
      }
      if (call.delegation && call.delegation.approval) {
        return `${call.agentName} needs you`
      }
      if (call.delegation && call.delegation.status === 'working') {
        return `${call.agentName} is working`
      }
      return call.userSpeaking ? 'Hearing you' : 'Listening'
    }
    default:
      return 'Ready'
  }
}

// `n` points spaced evenly along a symbol's lines.
function harkSample(kind, n) {
  const segments = []
  let total = 0
  for (const path of GL_SYMBOLS[kind]) {
    for (let i = 1; i < path.length; i += 1) {
      const length = Math.hypot(path[i][0] - path[i - 1][0], path[i][1] - path[i - 1][1])
      if (length > 0) {
        segments.push({ a: path[i - 1], b: path[i], length, start: total })
        total += length
      }
    }
  }
  const points = []
  let k = 0
  for (let i = 0; i < n; i += 1) {
    const at = ((i + 0.5) * total) / n
    while (k < segments.length - 1 && segments[k].start + segments[k].length < at) {
      k += 1
    }
    const { a, b, length, start } = segments[k]
    const f = (at - start) / length
    points.push([a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f])
  }

  return points
}

// The call's visual, drawn with one fixed set of dots that are never added or removed. They form a
// sphere that follows both voices. While Hermes works the sphere opens into a ring of six circles
// around a still disc of dots. Six shapes spin through that disc, swelling the dots they pass over,
// and every few seconds swap places through the middle. One group of dots, the messenger, draws
// each tool's symbol: on the next tool it breathes in and flies to the centre as a ball, where it
// sinks into one of the six shapes. That shape swells and swings round, widening like a rider on a
// roundabout, and flings the ball out to the next circle, where it opens and leaves a sparse echo
// behind. The circles turn slowly, each rim bounces when the messenger lands, and a tool the safety
// layers refused turns red where it lands.
function harkCreateOrb() {
  const NODES = 6
  const BLOBS = 6
  const NODE_AT = 0.345
  const NODE_SIZE = 0.118
  const CORE_AT = 0.122
  const CORE_SPAN = 0.195
  const TURN = GL_TAU / 5.4 // radians a second
  const SPINNING = 6
  const SWAPPING = 3.2
  const HOP = 2.7 // seconds for the messenger's whole trip, from leaving one circle to opening in the next
  const SCATTER = 0.1 // seconds of difference between its dots, so it moves as a loose group
  const LANDS = 2.4 // seconds until a symbol has opened
  let dots = []
  let plan = { carry: 0, echo: 0, rim: 0, core: 0 }
  let clock = 0
  let t = 0
  let sphereTurn = 0
  let ringTurn = 0
  let morph = 0
  let mic = 0
  let voice = 0
  let seen = 0
  let slots = []
  let active = 0
  let carryCells = []
  let order = [0, 1, 2, 3, 4, 5]
  let cycle = 0
  let tails = []
  let relayTurn = 0
  let sent = -9
  let rider = 0 // the shape that takes the messenger round
  let sweep = 0
  let seat = 0 // the rider's place on the ring when the trip began; swaps mustn't move the ball

  function layout(small) {
    plan = small ? { carry: 30, echo: 12, rim: 6, core: 60 } : { carry: 132, echo: 44, rim: 22, core: 520 }
    const count = plan.carry + (plan.echo + plan.rim) * NODES + plan.core
    carryCells = harkSample('ring', plan.carry)
    dots = []
    for (let i = 0; i < count; i += 1) {
      const y = 1 - (2 * (i + 0.5)) / count
      const r = Math.sqrt(1 - y * y)
      const a = i * 2.39996
      const d = { x: Math.cos(a) * r, y, z: Math.sin(a) * r, delay: ((i * 7) % 23) / 23, rx: null, ry: 0, qx: 0, qy: 0, swell: 0, k: 0, strength: 0.16, flight: null }
      // Roles are spread evenly over the sphere so it looks the same whichever dots end up where.
      const role = (i * 223) % count
      if (role < plan.carry) {
        d.role = 'carry'
        d.k = role
      } else if (role < plan.carry + plan.echo * NODES) {
        d.role = 'echo'
        d.node = (role - plan.carry) % NODES
        d.k = Math.floor((role - plan.carry) / NODES)
      } else if (role < plan.carry + (plan.echo + plan.rim) * NODES) {
        const n = role - plan.carry - plan.echo * NODES
        d.role = 'rim'
        d.node = n % NODES
        d.around = (Math.floor(n / NODES) / plan.rim) * GL_TAU
      } else {
        const n = role - plan.carry - (plan.echo + plan.rim) * NODES
        const pack = Math.sqrt((n + 0.5) / plan.core) * CORE_SPAN
        d.role = 'core'
        d.rx = Math.cos(n * 2.39996) * pack
        d.ry = Math.sin(n * 2.39996) * pack
        // Most of these sit on an inner shell of the sphere, so it keeps its airy look.
        d.x *= 0.6
        d.y *= 0.6
        d.z *= 0.6
      }
      dots.push(d)
    }
  }

  const nodeAt = n => {
    const a = (n / NODES) * GL_TAU - Math.PI / 2 + relayTurn

    return [Math.cos(a) * NODE_AT, Math.sin(a) * NODE_AT]
  }

  // Calls the messenger back through the orb from wherever each dot is, so nothing jumps. (hx, hy)
  // is the middle of the shape it is leaving.
  function send(hx, hy) {
    sent = t
    // The shape about two thirds of a lap behind the next circle takes it, so every ride is similar.
    const [nx, ny] = nodeAt(active)
    const start = Math.atan2(ny, nx) - 4
    rider = order.reduce((best, _, b) => (Math.abs(wrap(ringAngle(b) - start)) < Math.abs(wrap(ringAngle(best) - start)) ? b : best), 0)
    seat = (order[rider] / BLOBS) * GL_TAU
    sweep = (((Math.atan2(ny, nx) - ringAngle(rider)) % GL_TAU) + GL_TAU) % GL_TAU
    for (const d of dots) {
      if (d.role === 'carry' && d.rx !== null) {
        d.flight = { hx, hy, ox: d.rx, oy: d.ry, start: t + (((d.k * 37) % 41) / 41) * SCATTER }
      }
    }
  }

  const ringAngle = b => ringTurn + (order[b] / BLOBS) * GL_TAU
  const wrap = a => Math.atan2(Math.sin(a), Math.cos(a))
  // How far the messenger has sunk into its shape, `raw` 0..1 through the trip.
  const carried = raw => harkSmooth((raw - 0.24) / 0.09) * (1 - harkSmooth((raw - 0.66) / 0.07))

  // The ball's path to the circle at (nx, ny): it meets its shape on the ring, swings round with it,
  // widening, and leaves on the curve at that circle's angle.
  function ballAt(raw, nx, ny) {
    const exit = Math.atan2(ny, nx)
    const from = ringTurn + seat
    const x = Math.min(1, Math.max(0, (raw - 0.3) / 0.46))
    const a = from + (sweep + wrap(exit - from - sweep)) * harkSmooth(x ** 1.25)
    const ride = CORE_AT * (1 + 0.28 * harkSmooth((raw - 0.42) / 0.3))
    const r = ride + (NODE_AT - ride) * harkSpring((raw - 0.71) / 0.2)

    return [Math.cos(a) * r, Math.sin(a) * r, a, Math.sin(x * Math.PI)]
  }

  // Where a messenger dot is, `raw` 0..1 through its trip out to (tx, ty) in the circle at (nx, ny).
  function journey(f, raw, tx, ty, nx, ny, cx, cy) {
    const breath = 1 - 0.13 * Math.sin(Math.min(1, Math.max(0, raw / 0.12)) * Math.PI)
    const leftX = f.hx + (f.ox - f.hx) * breath
    const leftY = f.hy + (f.oy - f.hy) * breath
    const gather = harkSmooth((raw - 0.07) / 0.25)
    const [bx, by, a, speed] = ballAt(raw, nx, ny)
    // The ball tightens just before it is flung, and stretches along its path as it rides.
    const ball = 0.026 * (1 - 0.35 * Math.sin(Math.min(1, Math.max(0, (raw - 0.6) / 0.08)) * Math.PI))
    const pull = (cy * Math.cos(a) - cx * Math.sin(a)) * ball * 1.8 * speed
    const ix = bx + cx * ball - Math.sin(a) * pull
    const iy = by + cy * ball + Math.cos(a) * pull
    const heldX = leftX + (ix - leftX) * gather
    const heldY = leftY + (iy - leftY) * gather
    const open = harkSpring((raw - 0.83) / 0.17)

    return [heldX + (tx - bx - cx * ball) * open, heldY + (ty - by - cy * ball) * open]
  }

  function record(s) {
    if (s.tools < seen) {
      const [hx, hy] = nodeAt(active)
      seen = 0
      slots = []
      active = 0
      carryCells = harkSample('ring', plan.carry)
      send(hx, hy)
    }
    // Tools can fire faster than the messenger travels: it finishes its trip, then takes the latest.
    if (s.tools === seen || t - sent < HOP * 0.92) {
      return
    }
    const names = s.names || []
    for (let n = seen; n < s.tools; n += 1) {
      const name = String(names[names.length - (s.tools - n)] || '')
      const old = slots[n % NODES]
      slots[n % NODES] = { kind: harkSymbolFor(name.replace('!', '')), blocked: name.startsWith('!'), was: old ? old.kind : 'ring', order: n, ready: t + LANDS }
    }
    const last = (s.tools - 1) % NODES
    const [hx, hy] = seen ? nodeAt(active) : [0, 0]
    active = last
    carryCells = harkSample(slots[last].kind, plan.carry)
    seen = s.tools
    send(hx, hy)
  }

  const crossing = n => [[n % BLOBS, (n + 3) % BLOBS, 0], [(n + 1) % BLOBS, (n + 4) % BLOBS, 0.3]]
  const partner = (pairs, place) => pairs.find(p => p[0] === place || p[1] === place)

  // Where the six blobs are now: { x, y, r } in fractions of the canvas.
  function blobs(swapping, u) {
    const size = a => 0.02 + 0.026 * Math.pow(0.5 + 0.5 * Math.cos(a - ringTurn * 1.3), 1.5)
    const radius = CORE_AT * (1 + voice * 0.1 - mic * 0.07 - (swapping ? 0.16 * Math.sin(u * Math.PI) : 0))
    const spot = n => {
      const a = ringTurn + (n / BLOBS) * GL_TAU

      return { x: Math.cos(a) * radius, y: Math.sin(a) * radius, r: size(a) }
    }
    // Two opposite pairs cross per swap, the second a beat behind; the pairs move round each time.
    const pairs = crossing(cycle)

    return order.map(place => {
      const here = spot(place)
      const pair = swapping && partner(pairs, place)
      if (!pair) {
        return here
      }
      const there = spot(pair[0] === place ? pair[1] : pair[0])
      const k = Math.min(1, Math.max(0, (u - pair[2]) / 0.7))
      const e = k * k * k * (k * (6 * k - 15) + 10)
      const bow = Math.sin(e * Math.PI) * 0.17 // pairs pass side by side, not through each other

      return {
        x: here.x + (there.x - here.x) * e - (there.y - here.y) * bow,
        y: here.y + (there.y - here.y) * e + (there.x - here.x) * bow,
        r: (here.r + (there.r - here.r) * e) * (1 + 0.3 * Math.sin(e * Math.PI))
      }
    })
  }

  // The shapes as a field: each has a lagging tail, which stretches it along its path, and shapes
  // that come close neck together.
  // Returns [strength, pullX, pullY] at a point on the disc.
  function fieldOf(at, grow, follow) {
    const sources = []
    at.forEach((b, i) => {
      const tail = tails[i] || (tails[i] = { x: b.x, y: b.y })
      tail.x += (b.x - tail.x) * follow
      tail.y += (b.y - tail.y) * follow
      const stretch = Math.hypot(tail.x - b.x, tail.y - b.y)
      if (stretch > b.r * 1.3) {
        tail.x = b.x + ((tail.x - b.x) * b.r * 1.3) / stretch
        tail.y = b.y + ((tail.y - b.y) * b.r * 1.3) / stretch
      }
      const reach = (b.r * grow * 1.6) ** 2
      sources.push([b.x, b.y, reach], [tail.x, tail.y, reach])
    })

    return (x, y) => {
      let v = 0
      let px = 0
      let py = 0
      for (const [sx, sy, reach] of sources) {
        const q = 1 - ((x - sx) ** 2 + (y - sy) ** 2) / (reach || 1e-6)
        if (q > 0) {
          v += q * q
          px += (sx - x) * q * q
          py += (sy - y) * q * q
        }
      }

      return [v, px, py]
    }
  }

  // `s` is { input, output, phase, working, tools, names, color, reduced, now }; `now` is the
  // animation frame's timestamp in ms, so the motion keeps the same pace on 60 and 120 Hz screens.
  function draw(g, w, s) {
    const small = w < 140
    if (!dots.length || small !== (plan.blob === 6)) {
      layout(small)
    }
    const now = Number.isFinite(s.now) ? s.now / 1000 : clock + 1 / 60
    const dt = Math.min(0.05, Math.max(0, now - clock))
    clock = now
    t += dt
    const step = k => 1 - Math.pow(1 - k, dt * 60)
    const pace = s.reduced ? 0.25 : 1
    const live = s.phase === 'live'
    const waiting = s.phase === 'connecting' || s.phase === 'reconnecting'
    mic += ((live ? s.input : 0) - mic) * step(0.1)
    voice += ((live ? s.output : 0) - voice) * step(0.07)
    morph += ((s.working ? 1 : 0) - morph) * step(0.028)
    sphereTurn += dt * pace * (waiting ? 0.5 : 0.22)
    record(s)

    // Spin, then swap. The ring eases almost to a stop for the swap, as the iPhone's does.
    const period = SPINNING + SWAPPING
    const nextCycle = s.reduced ? cycle : Math.floor(t / period)
    if (nextCycle !== cycle) {
      const pairs = crossing(cycle)
      order = order.map(place => {
        const pair = partner(pairs, place)

        return pair ? (pair[0] === place ? pair[1] : pair[0]) : place
      })
      cycle = nextCycle
    }
    const into = t % period
    const swapping = !s.reduced && into > SPINNING
    const u = swapping ? (into - SPINNING) / SWAPPING : 0
    ringTurn += dt * TURN * pace * (swapping ? 1 - 0.75 * Math.sin(u * Math.PI) : 1)
    const grown = Math.min(1, Math.max(0, (morph - 0.5) / 0.45))
    const trip = (t - sent) / HOP
    const [targetX, targetY] = nodeAt(active)
    // The carrying shape swells as the ball sinks in, then slides back to its place once it's gone.
    const shapes = blobs(swapping, u)
    const [ballX, ballY] = ballAt(Math.min(trip, 0.7), targetX, targetY)
    const holding = harkSmooth((trip - 0.24) / 0.09) * (1 - harkSmooth((trip - 0.7) / 0.28))
    const full = carried(trip)
    const shape = shapes[rider]
    shapes[rider] = { x: shape.x + (ballX - shape.x) * holding, y: shape.y + (ballY - shape.y) * holding, r: shape.r + (0.045 - shape.r) * Math.max(full, holding * 0.4) }
    const field = fieldOf(shapes, grown * grown * (3 - 2 * grown), step(0.1))

    const c = w / 2
    const unit = w / 280
    const radius = w * 0.31 * (1 - mic * 0.1 + voice * 0.07 + (waiting ? 0.02 * Math.sin(t * 2.5) : 0))
    const cos = Math.cos(sphereTurn)
    const sin = Math.sin(sphereTurn)
    relayTurn += dt * pace * 0.07
    // Before the first tool the messenger waits inside the orb.
    const [ax, ay] = seen ? nodeAt(active) : [0, 0]
    const carrySize = seen ? NODE_SIZE : 0.024
    const cells = {}
    const echoCells = kind => cells[kind] || (cells[kind] = harkSample(kind, plan.echo))
    g.clearRect(0, 0, w, w)
    g.fillStyle = s.color

    for (const d of dots) {
      const px = d.x * cos + d.z * sin
      const pz = -d.x * sin + d.z * cos
      const wave = s.reduced ? 1 : 1 + voice * 0.07 * Math.sin(d.y * 5 - t * 3) - mic * 0.07 * Math.sin(d.y * 4 + t * 2.4)
      const depth = (pz + 1) / 2
      const sx = c + px * radius * wave
      const sy = c + d.y * radius * wave
      const k = Math.min(1, Math.max(0, morph * 1.5 - d.delay * 0.5))
      const m = k * k * (3 - 2 * k)
      let size
      let alpha
      let wobble = 0
      // A refused tool lands blue, then turns red with a short shiver.
      const owner = d.role === 'carry' ? slots[active] : d.role === 'core' ? null : slots[d.node]
      const refused = owner && owner.blocked ? harkSmooth((t - owner.ready) / 0.4) : 0
      const shiver = refused > 0 && refused < 1 ? 0.004 * Math.sin(t * 46) : 0

      if (d.role === 'core') {
        // Dots lean towards a passing shape and swell and fade gradually, so the shape flows through
        // the disc instead of stepping from dot to dot.
        const [v, pullX, pullY] = field(d.rx, d.ry)
        d.swell += (harkSmooth((v - 0.12) / 0.6) - d.swell) * step(0.14)
        d.qx += (pullX * 0.26 - d.qx) * step(0.14)
        d.qy += (pullY * 0.26 - d.qy) * step(0.14)
        size = 0.5 + d.swell * 1.85
        alpha = 0.13 + d.swell * 0.82
      } else if (d.role === 'echo') {
        const slot = slots[d.node]
        const kind = !slot ? 'idle' : t >= slot.ready ? slot.kind : slot.was === 'ring' ? 'idle' : slot.was
        const [nx, ny] = nodeAt(d.node)
        const [cx, cy] = echoCells(kind)[d.k]
        wobble = 1
        const tx = nx + cx * NODE_SIZE
        const ty = ny + cy * NODE_SIZE
        if (d.rx === null) {
          d.rx = tx
          d.ry = ty
        }
        d.rx += (tx - d.rx) * step(0.05)
        d.ry += (ty - d.ry) * step(0.05)
        const fresh = slot && t >= slot.ready ? Math.max(0.24, 0.8 - (seen - 1 - slot.order) * 0.12) : 0.2
        d.strength += (fresh - d.strength) * step(0.03)
        size = 0.86
        alpha = d.strength
      } else if (d.role === 'rim') {
        // A small wave always runs round the rim; the landing adds a bounce that dies away.
        const slot = slots[d.node]
        const since = slot ? t - slot.ready : -1
        const kick = since > 0 ? 0.2 * Math.exp(-2.4 * since) * Math.cos(8 * since) : 0
        const live = d.node === active && s.working
        const a = d.around + t * (d.node % 2 ? -0.16 : 0.16)
        const bounce = (live ? 0.05 : 0.025) * Math.sin(d.around * 3 - t * 2.6) + kick
        const [nx, ny] = nodeAt(d.node)
        d.rx = nx + Math.cos(a) * NODE_SIZE * (1.12 + bounce)
        d.ry = ny + Math.sin(a) * NODE_SIZE * (1.12 + bounce)
        d.strength += ((live ? 0.8 : slot ? 0.42 : 0.24) - d.strength) * step(0.04)
        size = 0.95
        alpha = d.strength
      } else {
        const [cx, cy] = carryCells[d.k]
        const tx = ax + cx * carrySize
        const ty = ay + cy * carrySize
        const f = d.flight
        const raw = f ? (t - f.start) / HOP : 1
        if (raw >= 1) {
          d.flight = null
        }
        if (!d.flight || d.rx === null) {
          d.rx = tx
          d.ry = ty
        } else if (raw > 0) {
          [d.rx, d.ry] = journey(f, raw, tx, ty, ax, ay, cx, cy)
        }
        const sunk = f ? carried(raw) : 0
        size = 0.92 * (1 - 0.6 * sunk)
        alpha = 0.95 * (1 - 0.96 * sunk)
        wobble = 1
      }

      // Symbols are never quite still: each one floats gently as a whole.
      const home = d.role === 'echo' ? d.node : active
      const driftX = d.qx + wobble * 0.0065 * Math.sin(t * 0.9 + home * 1.7)
      const driftY = d.qy + wobble * 0.0065 * Math.cos(t * 0.75 + home * 2.3)
      const inner = d.role === 'core' ? 0.22 : 1
      const r = (0.7 + depth * 1.9) * inner * (1 - m) + size * m
      g.globalAlpha = Math.max(0.04, Math.min(1, (0.14 + depth * 0.8) * inner * (1 - m) + alpha * m))
      g.beginPath()
      g.arc(sx + (c + (d.rx + driftX + shiver) * w - sx) * m, sy + (c + (d.ry + driftY) * w - sy) * m, Math.max(0.3, r) * unit, 0, GL_TAU)
      g.fill()
      if (refused > 0) {
        g.fillStyle = s.danger || '#d23a44'
        g.globalAlpha *= refused * m
        g.fill()
        g.fillStyle = s.color
      }
    }
    g.globalAlpha = 1
  }

  return { draw }
}

// ── tools: everything the voice model can call ──────────────────────────────────────────────────

