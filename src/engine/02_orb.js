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
  ['mcp', /mcp|connection|plugin/],
  ['calendar', /calendar|reminder/],
  ['clock', /alarm|cron|schedule|timer/],
  ['phone', /mobile|phone/],
  ['home', /^ha_|home/],
  ['board', /kanban/],
  ['todo', /todo|task_list/],
  ['agent', /delegate|subagent|agent|mission/],
  ['skill', /skill|catalog|evolve/],
  ['memory', /memory|recall|session_search/],
  ['question', /clarify/],
  ['message', /message|discord|^yb_|slack|telegram|whatsapp|email|comment|send_/],
  ['folder', /drive|feishu_doc|folder/],
  ['video', /video/],
  ['eye', /vision/],
  ['image', /image/],
  ['audio', /speech|tts|audio|transcri|dictate/],
  ['pointer', /computer_use|gui_tour|(^|_)act($|_)/],
  ['browser', /browser/],
  ['web', /web|fetch|http/],
  ['search', /search|grep|find/],
  ['terminal', /terminal|shell|bash|process/],
  ['code', /execute_code|python|code/],
  ['screen', /desktop|window|pane|preview|theme|tip|screen/],
  ['edit', /patch|edit|write/],
  ['file', /file|(^|_)read/]
]

const GL_ORB_SKINS = ['obsidian-mist', 'liquid-aurora', 'acoustic-rings', 'constellation']

const GL_ORB_PALETTES = {
  dark: {
    idle: { front: [232, 236, 244], back: [74, 86, 128], glow: [180, 194, 228] },
    listening: { front: [246, 206, 128], back: [224, 126, 98], glow: [244, 184, 108] },
    speaking: { front: [106, 232, 182], back: [124, 224, 244], glow: [92, 228, 198] },
    thinking: { front: [148, 152, 250], back: [52, 92, 212], glow: [114, 132, 246] },
    dictate: { front: [94, 236, 212], back: [34, 148, 144], glow: [78, 228, 206] },
    tier4: { front: [248, 196, 86], back: [186, 118, 36], glow: [245, 178, 64] },
    muted: { front: [212, 172, 98], back: [110, 96, 76], glow: [188, 150, 86] },
    error: { front: [242, 108, 114], back: [166, 46, 62], glow: [235, 88, 98] }
  },
  light: {
    idle: { front: [26, 29, 36], back: [112, 124, 146], glow: [72, 84, 110] },
    listening: { front: [196, 134, 28], back: [188, 86, 56], glow: [212, 144, 44] },
    speaking: { front: [18, 152, 108], back: [26, 148, 178], glow: [24, 164, 128] },
    thinking: { front: [88, 82, 204], back: [36, 68, 178], glow: [76, 86, 214] },
    dictate: { front: [14, 148, 132], back: [22, 108, 112], glow: [22, 156, 142] },
    tier4: { front: [194, 124, 18], back: [146, 84, 18], glow: [202, 132, 24] },
    muted: { front: [148, 114, 52], back: [102, 92, 78], glow: [142, 110, 56] },
    error: { front: [204, 48, 58], back: [142, 28, 42], glow: [208, 56, 66] }
  }
}

const GL_GESTURE_EMERALD = [61, 214, 140]
const GL_GESTURE_CRIMSON = [241, 106, 106]
const GL_GESTURE_SCAN = [110, 232, 246]
const GL_GESTURE_AMBER = [248, 196, 86]

function harkParseRgb(str) {
  const s = String(str || '').trim()
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(s)
  if (hex) {
    const h = hex[1]
    if (h.length === 3) {
      return [parseInt(h[0] + h[0], 16), parseInt(h[1] + h[1], 16), parseInt(h[2] + h[2], 16)]
    }
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]
  }
  const rgb = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i.exec(s)
  if (rgb) {
    return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])]
  }
  return null
}

function harkIsLightTheme(s) {
  if (s && (s.theme === 'light' || s.light === true)) {
    return true
  }
  if (s && (s.theme === 'dark' || s.light === false)) {
    return false
  }
  if (typeof document !== 'undefined' && document.documentElement && document.documentElement.dataset && document.documentElement.dataset.theme === 'light') {
    return true
  }
  const parsed = harkParseRgb(s && s.color)
  if (parsed) {
    const lum = (0.2126 * parsed[0] + 0.7152 * parsed[1] + 0.0722 * parsed[2]) / 255
    return lum < 0.22
  }
  return false
}

function harkRgb(c, a) {
  const r = Math.max(0, Math.min(255, Math.round(c[0])))
  const g = Math.max(0, Math.min(255, Math.round(c[1])))
  const b = Math.max(0, Math.min(255, Math.round(c[2])))
  return a === undefined ? `rgb(${r},${g},${b})` : `rgba(${r},${g},${b},${a})`
}

function harkMixRgb(back, front, f) {
  const k = f <= 0 ? 0 : f >= 1 ? 1 : f
  const r = Math.round(back[0] + (front[0] - back[0]) * k)
  const g = Math.round(back[1] + (front[1] - back[1]) * k)
  const b = Math.round(back[2] + (front[2] - back[2]) * k)
  return `rgb(${r},${g},${b})`
}

function harkStrokeCircle(g, cx, cy, r) {
  if (r <= 0) {
    return
  }
  g.beginPath()
  if (typeof g.ellipse === 'function') {
    g.ellipse(cx, cy, r, r, 0, 0, GL_TAU)
  } else if (typeof g.moveTo === 'function' && typeof g.lineTo === 'function') {
    const segs = 36
    for (let i = 0; i <= segs; i += 1) {
      const a = (i / segs) * GL_TAU
      const x = cx + Math.cos(a) * r
      const y = cy + Math.sin(a) * r
      if (i === 0) {
        g.moveTo(x, y)
      } else {
        g.lineTo(x, y)
      }
    }
  } else {
    return
  }
  g.stroke()
}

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
  let lastSmall = null
  let clock = 0
  let t = 0
  let sphereTurn = 0
  let ringTurn = 0
  let morph = 0
  let mic = 0
  let voice = 0
  let ptrX = 0
  let ptrY = 0
  let curFront = null
  let curBack = null
  let curGlow = null
  let prevMood = 'idle'
  let prevGesture = ''
  let passAge = -1
  let failAge = -1
  let ripples = []
  let lastRippleAt = -9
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
    lastSmall = small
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

  function resolveMood(s, live) {
    const explicit = s && s.mood
    if (explicit && GL_ORB_PALETTES.dark[explicit]) {
      return explicit
    }
    if (s && s.phase === 'error') {
      return 'error'
    }
    if (s && s.muted) {
      return 'muted'
    }
    if (s && s.working) {
      return 'thinking'
    }
    if ((s && s.modelSpeaking) || (live && voice > 0.12)) {
      return 'speaking'
    }
    if ((s && s.userSpeaking) || (live && mic > 0.14)) {
      return 'listening'
    }
    return 'idle'
  }

  function spawnRipple(r0, speed, rgb) {
    if (ripples.length >= 5) {
      ripples.shift()
    }
    ripples.push({ r0, age: 0, speed, rgb: rgb.slice() })
    lastRippleAt = t
  }

  function drawHalosAndRipples(g, cx, cy, radius, unit, mood, gesture, reduced, canStroke, intensity) {
    if (!canStroke) {
      return
    }
    // Expanding acoustic & state ripples (respects reduced motion).
    if (!reduced && ripples.length) {
      for (let i = 0; i < ripples.length; i += 1) {
        const rp = ripples[i]
        const fade = (1 - rp.age) * (1 - rp.age)
        if (fade <= 0.01) {
          continue
        }
        g.strokeStyle = harkRgb(rp.rgb)
        g.lineWidth = Math.max(0.6, 1.15 * unit * (1 - rp.age * 0.4))
        g.globalAlpha = 0.28 * fade * intensity
        harkStrokeCircle(g, cx, cy, rp.r0 + rp.age * radius * 0.62)
      }
    }
    // Calm pulsing amber-gold double halo ring for Tier 4 click-only lock or waiting gesture.
    if (mood === 'tier4' || gesture === 'waiting') {
      const pulse = reduced ? 0 : 0.5 + 0.5 * Math.sin(t * 2.6)
      const innerRgb = mood === 'tier4' ? curFront : GL_GESTURE_AMBER
      const outerRgb = mood === 'tier4' ? curGlow : GL_GESTURE_AMBER
      g.strokeStyle = harkRgb(innerRgb)
      g.lineWidth = Math.max(0.9, 1.4 * unit)
      g.globalAlpha = (0.34 + pulse * 0.24) * intensity
      harkStrokeCircle(g, cx, cy, radius * (1.16 + pulse * 0.035))
      g.strokeStyle = harkRgb(outerRgb)
      g.lineWidth = Math.max(0.6, 0.85 * unit)
      g.globalAlpha = (0.18 + (1 - pulse) * 0.18) * intensity
      harkStrokeCircle(g, cx, cy, radius * (1.28 + (1 - pulse) * 0.04))
    }
  }

  function drawSemanticGestures(g, cx, cy, radius, unit, gesture, mStep, mTotal, reduced, canStroke, intensity) {
    // 1. Scanning: clean horizontal luminous scan line sweeping top-to-bottom across the sphere.
    if (gesture === 'scanning' && canStroke && typeof g.moveTo === 'function' && typeof g.lineTo === 'function') {
      const scanNorm = reduced ? 0 : Math.sin(t * 2.4)
      const scanY = cy + scanNorm * radius * 0.86
      const halfW = Math.sqrt(Math.max(0.08, 1 - scanNorm * scanNorm * 0.74)) * radius * 0.96
      g.strokeStyle = harkRgb(GL_GESTURE_SCAN)
      g.lineWidth = Math.max(2.0, 4.0 * unit)
      g.globalAlpha = 0.22 * intensity
      g.beginPath()
      g.moveTo(cx - halfW, scanY)
      g.lineTo(cx + halfW, scanY)
      g.stroke()
      g.strokeStyle = harkRgb(curFront)
      g.lineWidth = Math.max(0.9, 1.35 * unit)
      g.globalAlpha = 0.8 * intensity
      g.beginPath()
      g.moveTo(cx - halfW, scanY)
      g.lineTo(cx + halfW, scanY)
      g.stroke()
    }

    // 2. Typing: subtle rhythmic directional ripple pulse on the right/front hemisphere.
    if (gesture === 'typing' && canStroke && typeof g.arc === 'function') {
      for (let k = 0; k < 2; k += 1) {
        const p = reduced ? 0.32 + k * 0.32 : (t * 2.6 + k * 0.5) % 1
        const rArc = radius * (0.74 + p * 0.54)
        const alpha = (1 - p) * (1 - p) * 0.54
        if (alpha <= 0.02) {
          continue
        }
        g.strokeStyle = harkRgb(k === 0 ? curFront : curGlow)
        g.lineWidth = Math.max(0.85, (1.45 - p * 0.45) * unit)
        g.globalAlpha = alpha * intensity
        g.beginPath()
        g.arc(cx + radius * 0.14, cy, rArc, -0.78, 0.78)
        g.stroke()
      }
    }

    // 3. Thinking: subtle orbital focus arc around perimeter.
    if (gesture === 'thinking' && canStroke && typeof g.arc === 'function') {
      const a0 = reduced ? -0.6 : t * 1.4
      g.strokeStyle = harkRgb(curGlow)
      g.lineWidth = Math.max(0.8, 1.2 * unit)
      g.globalAlpha = 0.38 * intensity
      g.beginPath()
      g.arc(cx, cy, radius * 1.12, a0, a0 + 1.15)
      g.stroke()
    }

    // 4. Pass: brief 900ms emerald bloom ring.
    if (passAge >= 0 && passAge < 0.9 && canStroke) {
      const p = passAge / 0.9
      const ease = 1 - (1 - p) * (1 - p)
      const fade = Math.sin((0.12 + p * 0.88) * Math.PI)
      g.strokeStyle = harkRgb(GL_GESTURE_EMERALD)
      g.lineWidth = Math.max(1.2, (2.5 - p * 1.3) * unit)
      g.globalAlpha = Math.max(0.04, fade * 0.78 * intensity)
      harkStrokeCircle(g, cx, cy, radius * (0.96 + ease * 0.4))
      g.lineWidth = Math.max(0.7, 1.0 * unit)
      g.globalAlpha = Math.max(0.02, fade * 0.36 * intensity)
      harkStrokeCircle(g, cx, cy, radius * (1.02 + ease * 0.22))
    }

    // 5. Fail: brief 550ms crimson flash ring (paired with 2-beat horizontal micro-shake).
    if (failAge >= 0 && failAge < 0.55 && canStroke) {
      const p = failAge / 0.55
      const fade = 1 - p
      g.strokeStyle = harkRgb(GL_GESTURE_CRIMSON)
      g.lineWidth = Math.max(1.1, (2.2 - p * 0.9) * unit)
      g.globalAlpha = Math.max(0.04, fade * 0.74 * intensity)
      harkStrokeCircle(g, cx, cy, radius * (1.04 + p * 0.14))
    }

    // 6. Mission Progress Rim Dots along the lower/outer arc (zero array allocations).
    if (mTotal > 0 && typeof g.arc === 'function') {
      const rimR = radius * 1.24
      const span = mTotal === 1 ? 0 : Math.min(1.48, (mTotal - 1) * 0.21)
      const startA = Math.PI / 2 + span / 2
      const stepA = mTotal === 1 ? 0 : span / (mTotal - 1)
      for (let i = 0; i < mTotal; i += 1) {
        const a = startA - i * stepA
        const dx = cx + Math.cos(a) * rimR
        const dy = cy + Math.sin(a) * rimR
        const done = i < mStep
        const current = i === mStep && mStep < mTotal
        if (done) {
          g.fillStyle = harkRgb(curFront)
          g.globalAlpha = 0.92 * intensity
          g.beginPath()
          g.arc(dx, dy, Math.max(1.8, 2.5 * unit), 0, GL_TAU)
          g.fill()
        } else if (current) {
          const pulse = reduced ? 0 : 0.5 + 0.5 * Math.sin(t * 4.2)
          g.fillStyle = harkRgb(curGlow)
          g.globalAlpha = (0.72 + pulse * 0.26) * intensity
          g.beginPath()
          g.arc(dx, dy, Math.max(2.0, (2.6 + pulse * 0.55) * unit), 0, GL_TAU)
          g.fill()
          if (canStroke) {
            g.strokeStyle = harkRgb(curFront)
            g.lineWidth = Math.max(0.7, 0.95 * unit)
            g.globalAlpha = (0.45 + pulse * 0.35) * intensity
            harkStrokeCircle(g, dx, dy, Math.max(3.2, (4.4 + pulse * 0.7) * unit))
          }
        } else {
          g.globalAlpha = 0.42 * intensity
          if (canStroke) {
            g.strokeStyle = harkRgb(curBack)
            g.lineWidth = Math.max(0.8, 1.05 * unit)
            g.beginPath()
            g.arc(dx, dy, Math.max(1.6, 2.1 * unit), 0, GL_TAU)
            g.stroke()
          } else {
            g.fillStyle = harkRgb(curBack)
            g.beginPath()
            g.arc(dx, dy, Math.max(1.4, 1.9 * unit), 0, GL_TAU)
            g.fill()
          }
        }
      }
    }
  }

  function drawCoreAura(g, cx, cy, radius, alphaScale) {
    if (typeof g.createRadialGradient !== 'function' || radius < 20 || alphaScale <= 0.02) {
      return
    }
    const grad = g.createRadialGradient(cx, cy, radius * 0.06, cx, cy, radius * 1.18)
    grad.addColorStop(0, harkRgb(curGlow, 0.22))
    grad.addColorStop(0.55, harkRgb(curBack, 0.08))
    grad.addColorStop(1, harkRgb(curBack, 0))
    g.globalAlpha = Math.max(0, Math.min(1, alphaScale))
    g.fillStyle = grad
    g.beginPath()
    if (typeof g.ellipse === 'function') {
      g.ellipse(cx, cy, radius * 1.18, radius * 1.18, 0, 0, GL_TAU)
      g.fill()
    }
  }

  function drawFilaments(g, pts, maxDist, maxLinks, lineWidth, alphaScale, unit) {
    if (!pts.length || alphaScale <= 0.02 || typeof g.stroke !== 'function' || typeof g.moveTo !== 'function' || typeof g.lineTo !== 'function') {
      return
    }
    const limitSq = maxDist * maxDist
    g.strokeStyle = harkRgb(curFront)
    g.lineWidth = Math.max(0.45, lineWidth * unit)
    for (let i = 0; i < pts.length; i += 1) {
      const a = pts[i]
      let links = 0
      for (let j = i + 1; j < pts.length && links < maxLinks; j += 1) {
        const b = pts[j]
        const dx = a.x - b.x
        const dy = a.y - b.y
        const d2 = dx * dx + dy * dy
        if (d2 > 0.01 && d2 < limitSq) {
          const proximity = 1 - Math.sqrt(d2) / maxDist
          g.globalAlpha = Math.min(0.48, proximity * ((a.depth + b.depth) * 0.5) * 0.42 * alphaScale)
          g.beginPath()
          g.moveTo(a.x, a.y)
          g.lineTo(b.x, b.y)
          g.stroke()
          links += 1
        }
      }
    }
  }

  function drawLiquidAuroraSkin(g, cx, cy, radius, unit, reduced, vis) {
    if (vis <= 0.02) {
      return
    }
    const canPath = typeof g.moveTo === 'function' && typeof g.lineTo === 'function'
    const canStroke = typeof g.stroke === 'function' && canPath
    const pxOff = reduced ? 0 : ptrX * radius * 0.14
    const pyOff = reduced ? 0 : ptrY * radius * 0.14

    // Soft metaball radial lobes orbiting an organic core.
    if (typeof g.createRadialGradient === 'function' && typeof g.ellipse === 'function') {
      const lobeCount = 3
      for (let i = 0; i < lobeCount; i += 1) {
        const ang = t * (0.48 + i * 0.16) * (reduced ? 0.25 : 1) + (i * GL_TAU) / lobeCount
        const dist = radius * (0.24 + voice * 0.12 - mic * 0.06)
        const lx = cx + pxOff * 0.7 + Math.cos(ang) * dist
        const ly = cy + pyOff * 0.7 + Math.sin(ang * 1.15) * dist
        const lr = radius * (0.76 + 0.12 * Math.sin(t * 1.4 + i * 2.1))
        const col = i === 0 ? curFront : i === 1 ? curGlow : curBack
        const grad = g.createRadialGradient(lx, ly, lr * 0.05, lx, ly, lr)
        grad.addColorStop(0, harkRgb(col, 0.38 * vis))
        grad.addColorStop(0.58, harkRgb(curBack, 0.14 * vis))
        grad.addColorStop(1, harkRgb(curBack, 0))
        g.globalAlpha = 1
        g.fillStyle = grad
        g.beginPath()
        g.ellipse(lx, ly, lr, lr, 0, 0, GL_TAU)
        g.fill()
      }
    }

    // Layered translucent fluid sine-ribbons wrapping the core.
    if (canPath) {
      const ribbons = 5
      const segs = 56
      for (let rIdx = 0; rIdx < ribbons; rIdx += 1) {
        const ratio = rIdx / (ribbons - 1)
        const baseR = radius * (0.58 + ratio * 0.42)
        const phase = t * (0.65 + rIdx * 0.19) * (reduced ? 0.2 : 1) + rIdx * 1.25
        const freqA = 2 + (rIdx % 3)
        const freqB = 3 + ((rIdx + 1) % 3)
        const amp = reduced ? 0.03 : 0.075 + voice * 0.11 + mic * 0.05
        const ox = cx + pxOff * (0.4 + ratio * 0.6)
        const oy = cy + pyOff * (0.4 + ratio * 0.6)
        g.beginPath()
        for (let k = 0; k <= segs; k += 1) {
          const a = (k / segs) * GL_TAU
          const wobble = 1 + amp * Math.sin(a * freqA + phase) + amp * 0.55 * Math.cos(a * freqB - phase * 0.8)
          const rx = ox + Math.cos(a) * baseR * wobble
          const ry = oy + Math.sin(a) * baseR * wobble * (0.86 + 0.14 * Math.sin(t * 0.45 + rIdx))
          if (k === 0) {
            g.moveTo(rx, ry)
          } else {
            g.lineTo(rx, ry)
          }
        }
        g.fillStyle = harkMixRgb(curBack, curFront, ratio)
        g.globalAlpha = (0.1 + ratio * 0.08) * vis
        g.fill()
        if (canStroke) {
          g.strokeStyle = harkMixRgb(curGlow, curFront, ratio)
          g.lineWidth = Math.max(0.7, (1.1 + ratio * 0.5) * unit)
          g.globalAlpha = (0.28 + ratio * 0.34) * vis
          g.stroke()
        }
      }
    }
  }

  function drawAcousticRingsSkin(g, cx, cy, radius, unit, reduced, vis) {
    if (vis <= 0.02) {
      return
    }
    const canPath = typeof g.moveTo === 'function' && typeof g.lineTo === 'function'
    const canStroke = typeof g.stroke === 'function' && canPath
    const pxOff = reduced ? 0 : ptrX * radius * 0.16
    const pyOff = reduced ? 0 : ptrY * radius * 0.16
    const rings = 6
    const segs = 72

    // Precision concentric harmonic rings deforming cleanly with voice & mic.
    if (canStroke) {
      for (let i = 0; i < rings; i += 1) {
        const f = i / (rings - 1)
        const ringR = radius * (0.28 + f * 0.82)
        const ox = cx + pxOff * (0.25 + f * 0.75)
        const oy = cy + pyOff * (0.25 + f * 0.75)
        const harm = 2 + (i % 4)
        const deform = reduced ? 0 : (voice * 0.095 + mic * 0.055 + 0.012) * (0.45 + f * 0.7)
        const spin = t * (i % 2 === 0 ? 0.55 : -0.42) * (reduced ? 0.2 : 1) + i * 0.9
        g.beginPath()
        for (let k = 0; k <= segs; k += 1) {
          const a = (k / segs) * GL_TAU
          const mod = 1 + deform * Math.sin(a * harm + spin) + deform * 0.4 * Math.cos(a * (harm + 2) - spin * 1.3)
          const rx = ox + Math.cos(a) * ringR * mod
          const ry = oy + Math.sin(a) * ringR * mod
          if (k === 0) {
            g.moveTo(rx, ry)
          } else {
            g.lineTo(rx, ry)
          }
        }
        g.strokeStyle = harkMixRgb(curBack, curFront, f)
        g.lineWidth = Math.max(0.65, (i === rings - 1 ? 1.5 : 0.95) * unit)
        g.globalAlpha = (0.24 + f * 0.54) * vis
        g.stroke()

        // Precision orbital dots riding each ring.
        const orbitCount = i < 2 ? 2 : 3
        for (let o = 0; o < orbitCount; o += 1) {
          const oa = spin * 1.45 + (o * GL_TAU) / orbitCount + i * 0.618
          const oMod = 1 + deform * Math.sin(oa * harm + spin)
          const dx = ox + Math.cos(oa) * ringR * oMod
          const dy = oy + Math.sin(oa) * ringR * oMod
          g.fillStyle = harkMixRgb(curGlow, curFront, 0.55 + f * 0.45)
          g.globalAlpha = (0.45 + f * 0.5) * vis
          g.beginPath()
          g.arc(dx, dy, Math.max(1.1, (1.45 + f * 0.9 + voice * 0.8) * unit), 0, GL_TAU)
          g.fill()
        }
      }
    }

    // Precision central acoustic core dot.
    g.fillStyle = harkRgb(curFront)
    g.globalAlpha = 0.9 * vis
    g.beginPath()
    g.arc(cx + pxOff * 0.2, cy + pyOff * 0.2, Math.max(2.2, (3.8 + voice * 3.2 - mic * 1.2) * unit), 0, GL_TAU)
    g.fill()
  }

  // `s` is { input, output, phase, working, tools, names, color, reduced, now, skin, mood,
  //          pointerX, pointerY, userSpeaking, modelSpeaking, muted, theme }; `now` is the
  // animation frame's timestamp in ms, so the motion keeps the same pace on 60 and 120 Hz screens.
  function draw(g, w, s) {
    const small = w < 140
    if (!dots.length || small !== lastSmall) {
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
    mic += ((live ? s.input || 0 : 0) - mic) * step(0.1)
    voice += ((live ? s.output || 0 : 0) - voice) * step(0.07)
    morph += ((s.working ? 1 : 0) - morph) * step(0.028)

    // Smooth cursor gravity parallax (-1..1 normalized relative to orb center).
    const rawPtrX = Number.isFinite(s.pointerX) ? Math.max(-1, Math.min(1, s.pointerX)) : 0
    const rawPtrY = Number.isFinite(s.pointerY) ? Math.max(-1, Math.min(1, s.pointerY)) : 0
    ptrX += (rawPtrX - ptrX) * step(0.08)
    ptrY += (rawPtrY - ptrY) * step(0.08)

    const mood = resolveMood(s, live)
    const light = harkIsLightTheme(s)
    const paletteSet = light ? GL_ORB_PALETTES.light : GL_ORB_PALETTES.dark
    const target = paletteSet[mood] || paletteSet.idle
    if (!curFront) {
      curFront = target.front.slice()
      curBack = target.back.slice()
      curGlow = target.glow.slice()
    } else {
      const cStep = step(0.06)
      for (let i = 0; i < 3; i += 1) {
        curFront[i] += (target.front[i] - curFront[i]) * cStep
        curBack[i] += (target.back[i] - curBack[i]) * cStep
        curGlow[i] += (target.glow[i] - curGlow[i]) * cStep
      }
    }

    sphereTurn += dt * pace * (waiting ? 0.5 : mood === 'dictate' ? 0.34 : 0.22)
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

    // Semantic gestures (scan/typing/pass/fail/waiting/mission) only appear when expressive is on.
    const gesturesOn = s.gesturesEnabled !== false
    const expressive = s.expressive === true && gesturesOn
    const rawIntensity = Number(s.intensity)
    const intensity = s.intensity === undefined || !Number.isFinite(rawIntensity) ? 1 : Math.max(0, Math.min(1, rawIntensity / 100))
    if (intensity === 0) {
      g.clearRect(0, 0, w, w)
      return
    }
    const gesture = expressive && typeof s.gesture === 'string' ? s.gesture : ''
    const mTotal = expressive ? Math.min(24, Math.max(0, Math.floor(Number(s.missionTotal) || 0))) : 0
    const mStep = expressive ? Math.min(mTotal, Math.max(0, Math.floor(Number(s.missionStep) || 0))) : 0
    if (!gesturesOn) {
      passAge = -1
      failAge = -1
      prevGesture = ''
    } else {
      if (gesture === 'pass' && prevGesture !== 'pass') {
        passAge = 0
      } else if (passAge >= 0) {
        passAge += dt
        if (passAge >= 0.9) {
          passAge = -1
        }
      }
      if (gesture === 'fail' && prevGesture !== 'fail') {
        failAge = 0
      } else if (failAge >= 0) {
        failAge += dt
        if (failAge >= 0.55) {
          failAge = -1
        }
      }
      prevGesture = gesture
    }

    let cx = c
    let cy = c
    if (gesturesOn && (expressive || gesture === 'waiting') && !s.reduced) {
      if (gesture === 'waiting' || mood === 'tier4') {
        cy += Math.sin(t * 2.1) * w * 0.012
      }
      if (failAge >= 0 && failAge < 0.55) {
        const failP = failAge / 0.55
        cx += Math.sin(failP * GL_TAU * 2) * (1 - failP) * w * 0.022
      }
    }

    // Gentle 4.5s tidal breathing + mood-responsive radius modulation.
    const calmScale = s.reduced ? 0 : (expressive ? 1 : 0.35)
    const breathe = Math.sin(t * (GL_TAU / 4.5)) * 0.022 * calmScale
    const listenPull = mood === 'listening' ? 0.025 : 0
    const dictatePulse = mood === 'dictate' && !s.reduced ? Math.sin(t * 4.2) * 0.03 * (expressive ? 1 : 0.3) : 0
    const radius = w * 0.31 * (1 + breathe - mic * 0.1 - listenPull + voice * 0.07 + dictatePulse + (waiting ? 0.02 * Math.sin(t * 2.5) : 0))

    // Advance & trigger subtle acoustic ripples (respecting reduced motion).
    for (let i = ripples.length - 1; i >= 0; i -= 1) {
      ripples[i].age += dt * ripples[i].speed
      if (ripples[i].age >= 1) {
        ripples.splice(i, 1)
      }
    }
    if (!s.reduced && w >= 70) {
      const peak = Math.max(mic, voice)
      if (mood === 'error' && prevMood !== 'error') {
        spawnRipple(radius * 0.96, 1.15, target.front)
      } else if (mood === 'dictate' && t - lastRippleAt > 1.15) {
        spawnRipple(radius * 0.92, 0.85, curFront)
      } else if (peak > 0.22 && t - lastRippleAt > 0.55) {
        spawnRipple(radius * 0.96, 0.72 + peak * 0.35, curGlow)
      }
    }
    prevMood = mood

    // Zero-gravity dual-axis precession + cursor gravity tilt.
    const tiltY = sphereTurn + (s.reduced ? 0 : ptrX * 0.38)
    const tiltX = s.reduced ? 0 : Math.sin(t * 0.31) * 0.28 + ptrY * 0.32
    const cosY = Math.cos(tiltY)
    const sinY = Math.sin(tiltY)
    const cosX = Math.cos(tiltX)
    const sinX = Math.sin(tiltX)
    const hasPointer = !s.reduced && Math.hypot(ptrX, ptrY) > 0.01

    relayTurn += dt * pace * 0.07
    // Before the first tool the messenger waits inside the orb.
    const [ax, ay] = seen ? nodeAt(active) : [0, 0]
    const carrySize = seen ? NODE_SIZE : 0.024
    const cells = {}
    const echoCells = kind => cells[kind] || (cells[kind] = harkSample(kind, plan.echo))

    const skin = GL_ORB_SKINS.includes(s.skin) ? s.skin : 'obsidian-mist'
    const canStroke = typeof g.stroke === 'function'
    g.clearRect(0, 0, w, w)

    if (w >= 80 && (skin === 'obsidian-mist' || skin === 'constellation')) {
      drawCoreAura(g, cx, cy, radius, (1 - morph * 0.7) * (mood === 'muted' ? 0.55 : 1) * intensity)
    }
    drawHalosAndRipples(g, cx, cy, radius, unit, mood, gesture, Boolean(s.reduced), canStroke, intensity)

    if (skin === 'liquid-aurora') {
      drawLiquidAuroraSkin(g, cx, cy, radius, unit, Boolean(s.reduced), (1 - morph) * intensity)
    } else if (skin === 'acoustic-rings') {
      drawAcousticRingsSkin(g, cx, cy, radius, unit, Boolean(s.reduced), (1 - morph) * intensity)
    }

    const particleSkin = skin === 'obsidian-mist' || skin === 'constellation'
    const drawDots = particleSkin || morph > 0.02
    const filamentPts = []
    const collectFilaments = expressive && !small && canStroke && (
      (skin === 'constellation' && morph < 0.85) ||
      (skin === 'obsidian-mist' && mood === 'thinking' && morph < 0.78)
    )
    const filamentStride = skin === 'constellation' ? 4 : 7
    let frontIdx = 0

    for (const d of dots) {
      const rx1 = d.x * cosY + d.z * sinY
      const rz1 = -d.x * sinY + d.z * cosY
      const py = d.y * cosX - rz1 * sinX
      const pz = d.y * sinX + rz1 * cosX
      const px = rx1
      let wave = s.reduced ? 1 : 1 + voice * 0.075 * Math.sin(py * 5.2 - t * 3.4) - mic * 0.07 * Math.sin(py * 4 + t * 2.4)
      if (!s.reduced && mood === 'speaking') {
        wave += voice * 0.028 * Math.cos(px * 4.5 + t * 2.8)
      }
      let ptrBoost = 0
      if (hasPointer && pz > 0) {
        const dist = Math.hypot(px - ptrX * 0.88, py - ptrY * 0.88)
        if (dist < 0.58) {
          const fall = 1 - dist / 0.58
          wave += Math.sin(dist * 10 - t * 5) * fall * 0.032
          ptrBoost = fall
        }
      }
      const depth = Math.max(0, Math.min(1, (pz + 1) / 2))
      const sx = cx + px * radius * wave
      const sy = cy + py * radius * wave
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
        const liveNode = d.node === active && s.working
        const a = d.around + t * (d.node % 2 ? -0.16 : 0.16)
        const bounce = (liveNode ? 0.05 : 0.025) * Math.sin(d.around * 3 - t * 2.6) + kick
        const [nx, ny] = nodeAt(d.node)
        d.rx = nx + Math.cos(a) * NODE_SIZE * (1.12 + bounce)
        d.ry = ny + Math.sin(a) * NODE_SIZE * (1.12 + bounce)
        d.strength += ((liveNode ? 0.8 : slot ? 0.42 : 0.24) - d.strength) * step(0.04)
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

      if (!drawDots) {
        continue
      }

      // Symbols are never quite still: each one floats gently as a whole.
      const home = d.role === 'echo' ? d.node : active
      const driftX = d.qx + wobble * 0.0065 * Math.sin(t * 0.9 + home * 1.7)
      const driftY = d.qy + wobble * 0.0065 * Math.cos(t * 0.75 + home * 2.3)
      const fx = sx + (cx + (d.rx + driftX + shiver) * w - sx) * m
      const fy = sy + (cy + (d.ry + driftY) * w - sy) * m

      if (collectFilaments && d.role !== 'core' && pz > (skin === 'constellation' ? 0.14 : 0.3)) {
        frontIdx += 1
        if (frontIdx % filamentStride === 0 && filamentPts.length < (skin === 'constellation' ? 72 : 44)) {
          filamentPts.push({ x: fx, y: fy, depth })
        }
      }

      const inner = d.role === 'core' ? 0.22 : 1
      const starScale = skin === 'constellation' ? 0.82 : 1
      const r = ((0.7 + depth * 1.9) * starScale + ptrBoost * 0.65) * inner * (1 - m) + size * m
      const moodDim = mood === 'muted' ? 0.72 : 1
      const dotOpacity = particleSkin ? 1 : m
      const baseAlpha = ((0.14 + depth * 0.8 + ptrBoost * 0.18) * inner * (1 - m) + alpha * m) * moodDim * dotOpacity * intensity
      g.fillStyle = harkMixRgb(curBack, curFront, depth * (1 - m) + 0.85 * m)
      g.globalAlpha = Math.max(0.04, Math.min(1, baseAlpha))
      g.beginPath()
      g.arc(fx, fy, Math.max(0.3, r) * unit, 0, GL_TAU)
      g.fill()
      if (refused > 0) {
        g.fillStyle = s.danger || '#d23a44'
        g.globalAlpha *= refused * m
        g.fill()
      }
    }

    if (filamentPts.length > 1) {
      drawFilaments(
        g,
        filamentPts,
        skin === 'constellation' ? radius * 0.44 : radius * 0.36,
        skin === 'constellation' ? 3 : 2,
        (skin === 'constellation' ? 0.65 : 0.5) * intensity,
        1 - morph,
        unit
      )
    }
    if (expressive) {
      drawSemanticGestures(g, cx, cy, radius, unit, gesture, mStep, mTotal, Boolean(s.reduced), canStroke, intensity)
    }
    g.globalAlpha = 1
  }

  return { draw }
}

// ── tools: everything the voice model can call ──────────────────────────────────────────────────

