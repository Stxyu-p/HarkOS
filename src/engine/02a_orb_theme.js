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
  const activities = call.activity || []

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

  const sorted = rows.sort((a, b) => Number(b.ts || 0) - Number(a.ts || 0))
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
      if (call.modelSpeaking) {
        return 'Speaking'
      }
      if (call.editApproval) {
        return `${call.agentName || 'Hark'} needs you`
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
