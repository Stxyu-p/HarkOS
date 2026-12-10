// Orb visual skin, gesture, halo, aura, and filament canvas renderers.

function harkDrawHalosAndRipples(g, cx, cy, radius, unit, mood, gesture, reduced, canStroke, intensity, st) {
  if (!canStroke) {
    return
  }
  const { ripples, t, curFront, curGlow } = st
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

function harkDrawSemanticGestures(g, cx, cy, radius, unit, gesture, mStep, mTotal, reduced, canStroke, intensity, st) {
  const { t, curFront, curGlow, curBack, passAge, failAge } = st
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

function harkDrawCoreAura(g, cx, cy, radius, alphaScale, st) {
  if (typeof g.createRadialGradient !== 'function' || radius < 20 || alphaScale <= 0.02) {
    return
  }
  const { curGlow, curBack } = st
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

function harkDrawFilaments(g, pts, maxDist, maxLinks, lineWidth, alphaScale, unit, st) {
  if (!pts.length || alphaScale <= 0.02 || typeof g.stroke !== 'function' || typeof g.moveTo !== 'function' || typeof g.lineTo !== 'function') {
    return
  }
  const limitSq = maxDist * maxDist
  g.strokeStyle = harkRgb(st.curFront)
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

function harkDrawLiquidAuroraSkin(g, cx, cy, radius, unit, reduced, vis, st) {
  if (vis <= 0.02) {
    return
  }
  const { ptrX, ptrY, t, voice, mic, curFront, curGlow, curBack } = st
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

function harkDrawAcousticRingsSkin(g, cx, cy, radius, unit, reduced, vis, st) {
  if (vis <= 0.02) {
    return
  }
  const { ptrX, ptrY, voice, mic, t, curBack, curFront, curGlow } = st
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
