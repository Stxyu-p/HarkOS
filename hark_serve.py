#!/usr/bin/env python3
"""Lightweight Standalone Server for hark (no Hermes Desktop required).

    python hark_serve.py                 # starts on http://127.0.0.1:7865
    python hark_serve.py --port 8765     # custom port
    python hark_serve.py --open          # open the voice console in your default browser

Runs in Standalone mode by default (``~/.hark/config.json`` + 10-key pool from
``~/.config/gemini-api/keys.json``), exposing the exact same ``/api/plugins/hark/*`` REST
API and ``src/ui.css`` design system used by Hermes Desktop and the web dashboard.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import sys
import webbrowser

ROOT = Path(__file__).resolve().parent
DEVDEPS = ROOT / ".devdeps"
if DEVDEPS.is_dir() and str(DEVDEPS) not in sys.path:
    sys.path.insert(0, str(DEVDEPS))

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse


def _load_hotkey_mod():
    path = ROOT / "hark_hotkey.py"
    spec = importlib.util.spec_from_file_location("hark_hotkey", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_HOTKEY_MOD = _load_hotkey_mod()
COMMAND_BUS = _HOTKEY_MOD.CommandBus()


def _load_plugin_api():
    path = ROOT / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("hark_standalone_api", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _engine_source() -> str:
    parts = sorted((ROOT / "src" / "engine").glob("*.js"))
    return "".join(p.read_text(encoding="utf-8") for p in parts)


def _style_source() -> str:
    return (ROOT / "src" / "ui.css").read_text(encoding="utf-8")


_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="8" fill="#14161b"/>'
    '<circle cx="16" cy="16" r="10.5" fill="none" stroke="#8f97a6" stroke-width="1.6" stroke-opacity="0.45"/>'
    '<circle cx="16" cy="16" r="6.5" fill="none" stroke="#eef0f4" stroke-width="1.8" stroke-opacity="0.82"/>'
    '<circle cx="16" cy="16" r="2.8" fill="#eef0f4"/>'
    '</svg>'
)


_INDEX_HTML = """<!doctype html>
<html lang="th" data-theme="dark">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>hark · Voice Secretary</title>
<link id="favicon" rel="icon" type="image/svg+xml" href="/favicon.svg" />
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Thai:wght@400;500;600&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap" />
<link rel="stylesheet" href="/style.css" />
<style>
  :root, [data-theme="dark"] {
    color-scheme: dark;
    --ui-bg-primary: #111214;
    --ui-bg-secondary: #17181c;
    --ui-bg-tertiary: #1e2026;
    --ui-bg-quaternary: rgba(255, 255, 255, 0.05);
    --ui-text-primary: #eef0f4;
    --ui-text-secondary: #a1a8b5;
    --ui-text-tertiary: #767d8b;
    --ui-stroke-tertiary: rgba(255, 255, 255, 0.09);
    --ui-accent: #eef0f4;
    --ui-on-accent: #111214;
    --ui-green: #45b97c;
    --ui-red: #e56363;
    --ui-yellow: #d9a441;
  }
  [data-theme="light"] {
    color-scheme: light;
    --ui-bg-primary: #f6f7f9;
    --ui-bg-secondary: #ffffff;
    --ui-bg-tertiary: #eceff3;
    --ui-bg-quaternary: rgba(15, 23, 42, 0.045);
    --ui-text-primary: #14171f;
    --ui-text-secondary: #4b5563;
    --ui-text-tertiary: #6b7280;
    --ui-stroke-tertiary: rgba(15, 23, 42, 0.1);
    --ui-accent: #14171f;
    --ui-on-accent: #ffffff;
    --ui-green: #16874e;
    --ui-red: #c93737;
    --ui-yellow: #b07a16;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; }
  body {
    font: 13px/1.55 "Inter", "IBM Plex Sans Thai", -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
    background: var(--ui-bg-primary);
    color: var(--ui-text-primary);
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .hark-kbd, .sa-edit-pre {
    font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  .sa-brand__mark {
    width: 22px;
    height: 22px;
    flex: none;
  }
  @media (max-width: 800px) { body { overflow: auto; } }

  .sa-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    height: 48px;
    padding: 0 16px;
    border-bottom: 1px solid var(--ui-stroke-tertiary);
    background: var(--ui-bg-secondary);
    flex: none;
  }
  .sa-brand {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }
  .sa-brand__name {
    font-size: 14px;
    font-weight: 600;
    letter-spacing: -0.01em;
  }
  .sa-brand__sub {
    font-size: 12px;
    color: var(--ui-text-tertiary);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .sa-header__right {
    display: flex;
    align-items: center;
    gap: 8px;
    flex: none;
  }
  .sa-hotkey-hint {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 11px;
    color: var(--ui-text-tertiary);
  }
  @media (max-width: 720px) { .sa-hotkey-hint { display: none; } }

  .sa-shell {
    flex: 1;
    min-height: 0;
    max-width: 1280px;
    width: 100%;
    margin: 0 auto;
  }

  .sa-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
    min-height: 36px;
    padding: 0 16px;
    border-radius: 8px;
    border: 1px solid var(--ui-stroke-tertiary);
    background: var(--ui-bg-tertiary);
    color: var(--ui-text-primary);
    font: inherit;
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    transition: opacity 150ms ease, background-color 150ms ease, border-color 150ms ease;
  }
  .sa-btn:hover:not(:disabled) { border-color: color-mix(in srgb, var(--ui-text-primary) 24%, transparent); }
  .sa-btn:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 2px; }
  .sa-btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .sa-btn--primary {
    background: var(--ui-accent);
    color: var(--ui-on-accent);
    border-color: transparent;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.22);
    min-width: 136px;
  }
  .sa-btn--primary:hover:not(:disabled) { opacity: 0.9; }
  .sa-btn--danger {
    background: transparent;
    color: var(--ui-red);
    border-color: color-mix(in srgb, var(--ui-red) 42%, transparent);
  }
  .sa-btn--danger:hover:not(:disabled) { background: color-mix(in srgb, var(--ui-red) 12%, transparent); }
  .sa-btn--icon {
    min-height: 32px;
    width: 32px;
    padding: 0;
    background: transparent;
  }
  .sa-btn--sm { min-height: 30px; padding: 0 12px; font-size: 12px; }

  .sa-icon {
    width: 15px;
    height: 15px;
    flex: none;
    stroke: currentColor;
    fill: none;
    stroke-width: 1.75;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .sa-edit-pre {
    margin: 4px 0 0;
    padding: 8px 10px;
    border-radius: 6px;
    background: var(--ui-bg-primary);
    border: 1px solid var(--ui-stroke-tertiary);
    font: 12px/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    overflow: auto;
    max-height: 140px;
    white-space: pre-wrap;
    color: var(--ui-text-secondary);
  }
  .sa-type-row {
    display: flex;
    align-items: center;
    gap: 8px;
  }
</style>
</head>
<body>
<header class="sa-header">
  <div class="sa-brand">
    <svg class="sa-brand__mark" viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="8" fill="currentColor" fill-opacity="0.08" />
      <circle cx="16" cy="16" r="10.5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-opacity="0.32" />
      <circle cx="16" cy="16" r="6.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-opacity="0.72" />
      <circle id="brandCore" cx="16" cy="16" r="2.8" fill="currentColor" />
    </svg>
    <span class="sa-brand__name">hark</span>
    <span id="hdrDot" class="hark-dot hark-dot--idle" aria-hidden="true" style="margin-top:0"></span>
    <span id="hdrMeta" class="sa-brand__sub">Connecting…</span>
  </div>
  <div class="sa-header__right">
    <span class="sa-hotkey-hint" title="Global Windows hotkeys">
      <kbd class="hark-kbd">Alt+Shift+H</kbd> call
      <kbd class="hark-kbd">Alt+Shift+M</kbd> mute
    </span>
    <button id="btnTheme" class="sa-btn sa-btn--icon" type="button" aria-label="Toggle color theme" title="Toggle theme"></button>
  </div>
</header>

<div class="sa-shell">
  <div class="hark-page">
    <section id="stage" class="hark-stage" aria-label="Voice controls">
      <div class="hark-stage__hero">
        <div class="hark-orb-stage">
          <canvas id="orb" class="hark-orb" width="408" height="408" style="width:204px;height:204px"></canvas>
        </div>
        <div id="meter" class="hark-meter" aria-hidden="true"></div>
        <div id="phase" class="hark-stage__phase">Ready</div>
        <div id="stageMeta" class="hark-stage__meta">Standalone voice secretary</div>
      </div>

      <div id="caps" class="hark-caps" aria-label="Quick capabilities"></div>
      <div id="errBox" class="hark-error" style="display:none"></div>

      <div class="hark-controls">
        <button id="btnCall" class="sa-btn sa-btn--primary" type="button"></button>
        <button id="btnMute" class="sa-btn" type="button" style="display:none"></button>
      </div>

      <div id="editCard" class="hark-card" style="display:none;width:100%"></div>

      <div class="hark-pickers">
        <label class="hark-field">
          <span class="hark-field__label">Model</span>
          <select id="selModel" class="hark-native-select" aria-label="Live model"></select>
        </label>
        <label class="hark-field">
          <span class="hark-field__label">Voice</span>
          <select id="selVoice" class="hark-native-select" aria-label="Voice"></select>
        </label>
        <label class="hark-field">
          <span class="hark-field__label">Persona</span>
          <select id="selPersona" class="hark-native-select" aria-label="Persona"></select>
        </label>
      </div>

      <form id="typeForm" class="hark-type" style="display:none">
        <div class="sa-type-row">
          <input id="typeInput" class="hark-input" type="text" placeholder="Type a message to the voice…" autocomplete="off" />
          <kbd class="hark-kbd">Enter</kbd>
        </div>
      </form>
    </section>

    <section class="hark-side" aria-label="Console panel">
      <div class="hark-tabs" role="tablist">
        <button class="hark-tab hark-tab--on" data-tab="transcript" role="tab" aria-selected="true" type="button">Transcript</button>
        <button class="hark-tab" data-tab="activity" role="tab" aria-selected="false" type="button">Activity</button>
        <button class="hark-tab" data-tab="settings" role="tab" aria-selected="false" type="button">Settings</button>
      </div>
      <div id="panelTranscript" class="hark-scroll" role="tabpanel"></div>
      <div id="panelActivity" class="hark-scroll" role="tabpanel" style="display:none"></div>
      <div id="panelSettings" class="hark-scroll" role="tabpanel" style="display:none"></div>
    </section>
  </div>
</div>
<div id="toast" class="hark-toast" role="status" aria-live="polite"></div>

<script src="/engine.js"></script>
<script>
(function () {
  'use strict'
  const API = '/api/plugins/hark'

  const ICONS = {
    mic: '<svg class="sa-icon" viewBox="0 0 24 24"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" x2="12" y1="19" y2="22"/></svg>',
    micOff: '<svg class="sa-icon" viewBox="0 0 24 24"><line x1="2" x2="22" y1="2" y2="22"/><path d="M18.89 13.23A7.12 7.12 0 0 0 19 12v-2"/><path d="M5 10v2a7 7 0 0 0 12 5"/><path d="M15 9.34V5a3 3 0 0 0-5.68-1.33"/><path d="M9 9v3a3 3 0 0 0 5.12 2.12"/><line x1="12" x2="12" y1="19" y2="22"/></svg>',
    phoneOff: '<svg class="sa-icon" viewBox="0 0 24 24"><path d="M10.68 13.31a16 16 0 0 0 3.41 2.6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7 2 2 0 0 1 1.72 2v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.42 19.42 0 0 1-3.33-2.67m-2.67-3.34a19.79 19.79 0 0 1-3.07-8.63A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91"/><line x1="22" x2="2" y1="2" y2="22"/></svg>',
    sun: '<svg class="sa-icon" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>',
    moon: '<svg class="sa-icon" viewBox="0 0 24 24"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>',
    check: '<svg class="sa-icon" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>',
    x: '<svg class="sa-icon" viewBox="0 0 24 24"><line x1="18" x2="6" y1="6" y2="18"/><line x1="6" x2="18" y1="6" y2="18"/></svg>',
    clock: '<svg class="sa-icon" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>'
  }

  async function rest(path, opts) {
    const init = opts && opts.method ? { method: opts.method } : {}
    if (opts && opts.body !== undefined) {
      init.body = JSON.stringify(opts.body)
      init.headers = { 'Content-Type': 'application/json' }
    }
    const r = await fetch(API + path, init)
    const data = await r.json().catch(() => ({}))
    if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status))
    return data
  }

  // Theme toggle (persisted)
  const btnTheme = document.getElementById('btnTheme')
  function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme)
    btnTheme.innerHTML = theme === 'dark' ? ICONS.sun : ICONS.moon
    try { localStorage.setItem('hark.theme', theme) } catch {}
  }
  applyTheme((() => { try { return localStorage.getItem('hark.theme') || 'dark' } catch { return 'dark' } })())
  btnTheme.onclick = () => applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark')

  const engine = createGeminiLiveEngine({
    rest,
    rpc: async () => { throw new Error('Hermes gateway is offline (standalone mode)') }
  })

  const $ = id => document.getElementById(id)
  const stageEl = $('stage')
  const hdrDot = $('hdrDot')
  const hdrMeta = $('hdrMeta')
  const phaseEl = $('phase')
  const stageMeta = $('stageMeta')
  const capsEl = $('caps')
  const errBox = $('errBox')
  const btnCall = $('btnCall')
  const btnMute = $('btnMute')
  const editCard = $('editCard')
  const selModel = $('selModel')
  const selVoice = $('selVoice')
  const selPersona = $('selPersona')
  const typeForm = $('typeForm')
  const typeInput = $('typeInput')
  const panelTranscript = $('panelTranscript')
  const panelActivity = $('panelActivity')
  const panelSettings = $('panelSettings')
  const meterEl = $('meter')
  const toastEl = $('toast')
  const faviconEl = $('favicon')
  const brandCoreEl = $('brandCore')
  const canvas = $('orb')
  const orb = harkCreateOrb()

  // Build 16 live audio meter bars once
  const meterBars = []
  for (let i = 0; i < 16; i += 1) {
    const bar = document.createElement('span')
    bar.className = 'hark-meter__bar'
    meterEl.appendChild(bar)
    meterBars.push(bar)
  }

  let toastTimer = 0
  function showToast(msg) {
    if (!msg) return
    toastEl.textContent = msg
    toastEl.className = 'hark-toast hark-toast--show'
    window.clearTimeout(toastTimer)
    toastTimer = window.setTimeout(() => { toastEl.className = 'hark-toast' }, 2200)
  }

  let lastFavState = ''
  function updateFavicon(mode) {
    if (mode === lastFavState) return
    lastFavState = mode
    const map = {
      idle:  { ring: '#eef0f4', outer: '#8f97a6', core: '#eef0f4', slash: false, title: 'hark · Voice Secretary' },
      live:  { ring: '#45b97c', outer: '#45b97c', core: '#45b97c', slash: false, title: '● Live · hark' },
      muted: { ring: '#d9a441', outer: '#d9a441', core: '#d9a441', slash: true,  title: 'Muted · hark' },
      error: { ring: '#e56363', outer: '#e56363', core: '#e56363', slash: false, title: '! Error · hark' }
    }
    const cfg = map[mode] || map.idle
    const slash = cfg.slash ? `<line x1="7" y1="7" x2="25" y2="25" stroke="${cfg.core}" stroke-width="2.2" stroke-linecap="round"/>` : ''
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="#14161b"/><circle cx="16" cy="16" r="10.5" fill="none" stroke="${cfg.outer}" stroke-width="1.6" stroke-opacity="0.45"/><circle cx="16" cy="16" r="6.5" fill="none" stroke="${cfg.ring}" stroke-width="1.8" stroke-opacity="0.88"/><circle cx="16" cy="16" r="2.8" fill="${cfg.core}"/>${slash}</svg>`
    faviconEl.href = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg)
    document.title = cfg.title
    if (brandCoreEl) brandCoreEl.setAttribute('fill', mode === 'idle' ? 'currentColor' : cfg.core)
  }

  let snap = engine.snapshot()
  let statusData = null
  let modelsData = []
  let activeTab = 'transcript'
  let openSection = 'voice'
  let settingsNote = ''
  let personaDraft = { name: '', style: '' }
  let pendingPrompt = ''

  function isLive(s) {
    return s && (s.phase === 'live' || s.phase === 'connecting' || s.phase === 'reconnecting')
  }

  function formatElapsed(since) {
    if (!since) return '00:00'
    const sec = Math.max(0, Math.floor((Date.now() - since) / 1000))
    return `${String(Math.floor(sec / 60)).padStart(2, '0')}:${String(sec % 60).padStart(2, '0')}`
  }

  function populateSelect(sel, options, current) {
    sel.innerHTML = ''
    for (const o of options) {
      const opt = document.createElement('option')
      opt.value = o.id
      opt.textContent = o.label
      if (o.id === current) opt.selected = true
      sel.appendChild(opt)
    }
  }

  function renderCaps() {
    const s = (statusData && statusData.settings) || {}
    const poolKeys = (statusData && statusData.pool && statusData.pool.keys) || 0
    const list = [
      { label: poolKeys > 1 ? `${poolKeys} keys` : '1 key', on: Boolean(statusData && statusData.configured), key: '' },
      { label: 'Vision', on: s.screen_look !== false, key: 'screen_look' },
      { label: 'Desktop', on: s.desktop_tools !== false, key: 'desktop_tools' },
      { label: 'Voice approve', on: Boolean(s.voice_approval), key: 'voice_approval' },
      { label: 'Web', on: s.google_search !== false, key: 'google_search' }
    ]
    capsEl.innerHTML = ''
    for (const c of list) {
      const el = document.createElement(c.key ? 'button' : 'span')
      el.className = c.on ? 'hark-cap hark-cap--on' : 'hark-cap'
      el.innerHTML = `<span class="hark-cap__dot"></span><span>${c.label}</span>`
      if (c.key) {
        el.type = 'button'
        el.title = `Toggle ${c.label} (applies next call)`
        el.onclick = () => void writeSetting({ [c.key]: !c.on }, `${c.label} ${!c.on ? 'on' : 'off'}`)
      }
      capsEl.appendChild(el)
    }
  }

  function renderPickers() {
    if (!statusData) return
    const s = statusData.settings || {}
    const curModel = snap.model || s.model || 'gemini-4-live'
    const curVoice = snap.voice || s.voice || 'Laomedeia'
    const curPersona = snap.persona || s.persona || 'hermes'

    const mOpts = modelsData.length ? modelsData.map(m => ({ id: m.id, label: m.label })) : [{ id: curModel, label: curModel }]
    if (!mOpts.some(o => o.id === curModel)) mOpts.unshift({ id: curModel, label: curModel })
    const vOpts = (statusData.voices || [curVoice]).map(v => ({ id: v, label: v }))
    const pOpts = (statusData.personas || [{ id: curPersona, label: curPersona }]).map(p => ({ id: p.id, label: p.label }))

    populateSelect(selModel, mOpts, curModel)
    populateSelect(selVoice, vOpts, curVoice)
    populateSelect(selPersona, pOpts, curPersona)
    selModel.disabled = isLive(snap)
  }

  const QUICK_PROMPTS = [
    'ดูหน้าจอนี้ให้หน่อย',
    'เปิดเพลงฟังสบายๆ',
    'อากาศกรุงเทพวันนี้',
    'เช็กสิ่งที่ก๊อปไว้ให้หน่อย'
  ]

  function renderTranscript() {
    const rows = (snap.transcript || []).slice(-100)
    if (!rows.length) {
      panelTranscript.innerHTML = ''
      const empty = document.createElement('div')
      empty.className = 'hark-empty'
      const msg = document.createElement('div')
      msg.textContent = 'Start a call and speak naturally, or try a quick action below.'
      const chips = document.createElement('div')
      chips.className = 'hark-prompts'
      for (const q of QUICK_PROMPTS) {
        const b = document.createElement('button')
        b.type = 'button'
        b.className = 'hark-prompt'
        b.textContent = q
        b.onclick = () => {
          if (isLive(snap)) {
            engine.sendText(q)
          } else {
            pendingPrompt = q
            engine.start({ model: selModel.value, voice: selVoice.value, persona: selPersona.value })
          }
        }
        chips.appendChild(b)
      }
      empty.append(msg, chips)
      panelTranscript.appendChild(empty)
      return
    }
    panelTranscript.innerHTML = ''
    for (const row of rows) {
      const div = document.createElement('div')
      div.className = `hark-line hark-line--${row.role || 'system'}`
      const who = document.createElement('span')
      who.className = 'hark-line__who'
      who.textContent = row.role === 'user' ? 'You' : row.role === 'assistant' ? (snap.agentName || 'Hermes') : 'Update'
      const txt = document.createElement('span')
      txt.className = 'hark-line__text'
      txt.textContent = row.text || ''
      div.append(who, txt)
      panelTranscript.appendChild(div)
    }
    panelTranscript.scrollTop = panelTranscript.scrollHeight
  }

  function renderActivity() {
    const queue = harkTaskQueue(snap)
    const items = (snap.activity || []).slice(-20).reverse()
    if (!queue.length && !items.length) {
      panelActivity.innerHTML = '<div class="hark-empty">Tool calls and background tasks appear here.</div>'
      return
    }
    panelActivity.innerHTML = ''
    if (queue.length) {
      const box = document.createElement('div')
      box.className = 'hark-task-queue'
      const head = document.createElement('div')
      head.className = 'hark-task-queue__head'
      head.innerHTML = `<span class="hark-strong">Task queue</span><span class="hark-dim hark-small hark-mono">${queue.length}</span>`
      box.appendChild(head)
      for (const row of queue) {
        const el = document.createElement('div')
        el.className = `hark-task${row.status === 'failed' ? ' hark-task--failed' : ''}`
        const ico = row.status === 'failed' ? ICONS.x : row.status === 'done' ? ICONS.check : ICONS.clock
        el.innerHTML = `${ico}<div class="hark-task__body"><span class="hark-strong"></span><span class="hark-dim hark-small"></span></div><span class="hark-task__status hark-task__status--${row.status}">${row.status}</span>`
        el.querySelector('.hark-strong').textContent = row.title
        el.querySelector('.hark-dim').textContent = row.detail || ''
        box.appendChild(el)
      }
      panelActivity.appendChild(box)
    }
    for (const item of items) {
      const el = document.createElement('div')
      el.className = `hark-act${item.status === 'error' ? ' hark-act--error' : ''}`
      const ico = item.status === 'error' ? ICONS.x : item.status === 'done' ? ICONS.check : ICONS.clock
      el.innerHTML = `${ico}<span class="hark-strong"></span><span class="hark-dim hark-ellipsis"></span>`
      el.querySelector('.hark-strong').textContent = item.label || item.name
      el.querySelector('.hark-dim').textContent = item.detail || ''
      panelActivity.appendChild(el)
    }
  }

  async function writeSetting(patch, toastLabel) {
    settingsNote = ''
    try {
      await rest('/settings', { method: 'POST', body: patch })
      showToast(toastLabel ? `Saved · ${toastLabel}` : 'Saved · applies next call')
      await refreshStatus()
    } catch (err) {
      settingsNote = harkWriteError(err)
      showToast(settingsNote)
      renderSettings()
    }
  }

  const PRESETS = [
    { name: 'Hands-Free', desc: 'Vision, desktop, voice approve', patch: { screen_look: true, desktop_tools: true, voice_approval: true, google_search: true } },
    { name: 'Coding', desc: 'Files, edits, vision, concise', patch: { file_tools: true, file_edits: true, screen_look: true, persona: 'concise' } },
    { name: 'Private', desc: 'Voice only, no screen or desktop', patch: { screen_look: false, desktop_tools: false, voice_approval: false } }
  ]

  function renderSettings() {
    panelSettings.innerHTML = ''
    if (!statusData) {
      panelSettings.innerHTML = '<div class="hark-empty">Loading settings…</div>'
      return
    }
    const model = harkSettingsSections(statusData)
    const personas = harkSettingsModel(statusData)
    const wrap = document.createElement('div')
    wrap.className = 'hark-settings'

    const presetGrid = document.createElement('div')
    presetGrid.className = 'hark-presets'
    for (const p of PRESETS) {
      const pb = document.createElement('button')
      pb.type = 'button'
      pb.className = 'hark-preset'
      pb.innerHTML = `<span class="hark-preset__name"></span><span class="hark-preset__desc"></span>`
      pb.querySelector('.hark-preset__name').textContent = p.name
      pb.querySelector('.hark-preset__desc').textContent = p.desc
      pb.onclick = () => void writeSetting(p.patch, `${p.name} preset`)
      presetGrid.appendChild(pb)
    }
    wrap.appendChild(presetGrid)

    for (const sec of model.sections) {
      const isOpen = openSection === sec.id
      const box = document.createElement('div')
      box.className = isOpen ? 'hark-set hark-set--open' : 'hark-set'
      const btn = document.createElement('button')
      btn.type = 'button'
      btn.className = 'hark-set__title'
      btn.innerHTML = `<span>${sec.title}</span><span class="hark-set__chev">${isOpen ? '▾' : '▸'}</span>`
      btn.onclick = () => { openSection = isOpen ? '' : sec.id; renderSettings() }
      box.appendChild(btn)

      if (isOpen) {
        const body = document.createElement('div')
        body.className = 'hark-set__body'
        for (const f of sec.fields) {
          const row = document.createElement('label')
          if (f.kind === 'toggle') {
            row.className = 'hark-row'
            const cb = document.createElement('input')
            cb.type = 'checkbox'
            cb.checked = Boolean(f.value)
            cb.onchange = () => void writeSetting({ [f.key]: cb.checked })
            const meta = document.createElement('span')
            meta.className = 'hark-row__body'
            meta.innerHTML = `<span class="hark-row__label"></span>${f.hint ? '<span class="hark-dim hark-small"></span>' : ''}`
            meta.querySelector('.hark-row__label').textContent = f.label
            if (f.hint) meta.querySelector('.hark-dim').textContent = f.hint
            row.append(cb, meta)
          } else if (f.kind === 'select') {
            row.className = 'hark-row hark-row--select'
            const meta = document.createElement('span')
            meta.className = 'hark-row__body'
            meta.innerHTML = `<span class="hark-row__label"></span>`
            meta.querySelector('.hark-row__label').textContent = f.label
            const sel = document.createElement('select')
            sel.className = 'hark-native-select'
            populateSelect(sel, f.choices || [], f.value)
            sel.onchange = () => void writeSetting({ [f.key]: sel.value })
            row.append(meta, sel)
          } else {
            row.className = 'hark-row hark-row--stack'
            const meta = document.createElement('span')
            meta.className = 'hark-row__body'
            meta.innerHTML = `<span class="hark-row__label"></span>${f.hint ? '<span class="hark-dim hark-small"></span>' : ''}`
            meta.querySelector('.hark-row__label').textContent = f.label
            if (f.hint) meta.querySelector('.hark-dim').textContent = f.hint
            const inp = document.createElement('input')
            inp.className = f.kind === 'number' ? 'hark-input hark-input--num' : 'hark-input'
            inp.type = f.kind === 'number' ? 'number' : 'text'
            if (f.min != null) inp.min = String(f.min)
            if (f.max != null) inp.max = String(f.max)
            inp.value = String(f.value == null ? '' : f.value)
            const commit = () => {
              const val = f.kind === 'number' ? Number(inp.value) : inp.value
              if (val !== f.value) void writeSetting({ [f.key]: val })
            }
            inp.onblur = commit
            inp.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); commit() } }
            row.append(meta, inp)
          }
          body.appendChild(row)
        }
        box.appendChild(body)
      }
      wrap.appendChild(box)
    }

    // Custom personas section
    const pOpen = openSection === 'personas'
    const pBox = document.createElement('div')
    pBox.className = pOpen ? 'hark-set hark-set--open' : 'hark-set'
    const pBtn = document.createElement('button')
    pBtn.type = 'button'
    pBtn.className = 'hark-set__title'
    pBtn.innerHTML = `<span>Your personas</span><span class="hark-set__chev">${pOpen ? '▾' : '▸'}</span>`
    pBtn.onclick = () => { openSection = pOpen ? '' : 'personas'; renderSettings() }
    pBox.appendChild(pBtn)
    if (pOpen) {
      const body = document.createElement('div')
      body.className = 'hark-set__body'
      for (const name of personas.names) {
        const row = document.createElement('div')
        row.className = 'hark-row'
        const lbl = document.createElement('span')
        lbl.className = 'hark-row__body'
        lbl.textContent = name === personas.persona ? `${name} · in use` : name
        const ed = document.createElement('button')
        ed.type = 'button'; ed.className = 'hark-link'; ed.textContent = 'Edit'
        ed.onclick = () => { personaDraft = { name, style: personas.custom[name] }; renderSettings() }
        const del = document.createElement('button')
        del.type = 'button'; del.className = 'hark-link'; del.textContent = 'Delete'
        del.onclick = async () => {
          await rest(`/persona/${encodeURIComponent(name)}`, { method: 'DELETE' }).catch(() => {})
          await refreshStatus()
        }
        row.append(lbl, ed, del)
        body.appendChild(row)
      }
      const nInp = document.createElement('input')
      nInp.className = 'hark-input'; nInp.placeholder = 'Persona name'; nInp.value = personaDraft.name
      nInp.oninput = () => { personaDraft.name = nInp.value }
      const sInp = document.createElement('textarea')
      sInp.className = 'hark-input'; sInp.rows = 3; sInp.placeholder = 'Speaking style instructions'; sInp.value = personaDraft.style
      sInp.oninput = () => { personaDraft.style = sInp.value }
      const saveBtn = document.createElement('button')
      saveBtn.type = 'button'; saveBtn.className = 'sa-btn sa-btn--sm'; saveBtn.textContent = 'Save persona'
      saveBtn.onclick = async () => {
        if (!personaDraft.name.trim() || !personaDraft.style.trim()) return
        await rest('/persona', { method: 'POST', body: personaDraft }).catch(e => { settingsNote = harkWriteError(e) })
        personaDraft = { name: '', style: '' }
        await refreshStatus()
      }
      body.append(nInp, sInp, saveBtn)
      pBox.appendChild(body)
    }
    wrap.appendChild(pBox)

    if (settingsNote) {
      const noteEl = document.createElement('div')
      noteEl.className = 'hark-dim hark-small'
      noteEl.style.paddingTop = '8px'
      noteEl.textContent = settingsNote
      wrap.appendChild(noteEl)
    }
    panelSettings.appendChild(wrap)
  }

  function render() {
    const live = isLive(snap)
    const err = snap.phase === 'error'
    stageEl.className = ['hark-stage', live ? 'hark-stage--live' : '', live && snap.muted ? 'hark-stage--muted' : '', err ? 'hark-stage--error' : ''].filter(Boolean).join(' ')
    hdrDot.className = live ? (snap.muted ? 'hark-dot hark-dot--muted' : 'hark-dot') : 'hark-dot hark-dot--idle'
    updateFavicon(err ? 'error' : live ? (snap.muted ? 'muted' : 'live') : 'idle')
    if (snap.phase === 'live' && pendingPrompt) {
      const q = pendingPrompt
      pendingPrompt = ''
      window.setTimeout(() => engine.sendText(q), 350)
    }
    phaseEl.textContent = harkPhaseLabel(snap)
    stageMeta.textContent = live
      ? `${snap.model} · ${snap.voice} · ${snap.personaLabel || snap.persona} · ${formatElapsed(snap.startedAt)}`
      : 'Standalone voice secretary'

    btnCall.innerHTML = live ? `${ICONS.phoneOff}<span>End call</span>` : `${ICONS.mic}<span>Start call</span>`
    btnCall.className = live ? 'sa-btn sa-btn--danger' : 'sa-btn sa-btn--primary'
    btnMute.style.display = live ? 'inline-flex' : 'none'
    btnMute.innerHTML = snap.muted ? `${ICONS.micOff}<span>Unmute</span>` : `${ICONS.mic}<span>Mute</span>`
    typeForm.style.display = live ? 'block' : 'none'
    selModel.disabled = live

    if (snap.phase === 'error' && snap.error) {
      errBox.style.display = 'block'
      errBox.textContent = snap.error
    } else {
      errBox.style.display = 'none'
    }

    if (snap.editApproval) {
      const e = snap.editApproval
      editCard.style.display = 'flex'
      editCard.innerHTML = `<div class="hark-card__head"><span class="hark-strong">Approve edit</span><span class="hark-dim hark-small">${e.path} · line ${e.line}</span></div><pre class="sa-edit-pre"></pre><div class="hark-card__actions"><button id="edYes" class="sa-btn sa-btn--primary sa-btn--sm" type="button">Approve</button><button id="edNo" class="sa-btn sa-btn--danger sa-btn--sm" type="button">Deny</button></div>`
      editCard.querySelector('.sa-edit-pre').textContent = `${e.before || '(append)'}\n→\n${e.after || ''}`
      $('edYes').onclick = () => engine.answerEdit(true)
      $('edNo').onclick = () => engine.answerEdit(false)
    } else {
      editCard.style.display = 'none'
    }

    renderTranscript()
    renderActivity()
  }

  // Tabs
  document.querySelectorAll('.hark-tab').forEach(btn => {
    btn.onclick = () => {
      activeTab = btn.dataset.tab
      document.querySelectorAll('.hark-tab').forEach(b => {
        const on = b.dataset.tab === activeTab
        b.className = on ? 'hark-tab hark-tab--on' : 'hark-tab'
        b.setAttribute('aria-selected', String(on))
      })
      panelTranscript.style.display = activeTab === 'transcript' ? 'flex' : 'none'
      panelActivity.style.display = activeTab === 'activity' ? 'flex' : 'none'
      panelSettings.style.display = activeTab === 'settings' ? 'flex' : 'none'
      if (activeTab === 'settings') renderSettings()
    }
  })

  // Controls & pickers
  btnCall.onclick = () => {
    if (isLive(snap)) engine.stop()
    else engine.start({ model: selModel.value, voice: selVoice.value, persona: selPersona.value })
  }
  btnMute.onclick = () => engine.setMuted(!snap.muted)
  selModel.onchange = () => void writeSetting({ model: selModel.value })
  selVoice.onchange = () => {
    void writeSetting({ voice: selVoice.value })
    if (isLive(snap)) engine.switchVoice(selVoice.value)
  }
  selPersona.onchange = () => {
    void writeSetting({ persona: selPersona.value })
    if (isLive(snap)) engine.switchPersona(selPersona.value)
  }
  typeForm.onsubmit = e => {
    e.preventDefault()
    if (engine.sendText(typeInput.value)) typeInput.value = ''
  }

  engine.subscribe(next => { snap = next; render() })

  // Elapsed timer tick while live
  window.setInterval(() => {
    if (isLive(snap)) {
      stageMeta.textContent = `${snap.model} · ${snap.voice} · ${snap.personaLabel || snap.persona} · ${formatElapsed(snap.startedAt)}`
    }
  }, 1000)

  // Orb + live audio meter animation loop
  function tick(now) {
    const g = canvas.getContext('2d')
    const lv = (engine.levels && engine.levels()) || { input: 0, output: 0 }
    const vis = (engine.visual && engine.visual()) || {}
    orb.draw(g, canvas.width, Object.assign({}, snap, lv, vis))
    const energy = isLive(snap) ? Math.max(lv.input || 0, lv.output || 0) : 0
    const t = (now || 0) * 0.006
    for (let i = 0; i < meterBars.length; i += 1) {
      const dist = Math.abs(i - 7.5) / 7.5
      const shape = 1 - dist * 0.65
      const wave = 0.55 + 0.45 * Math.sin(t + i * 0.7)
      const h = energy > 0.01 ? Math.max(4, Math.min(18, Math.round(4 + energy * 14 * shape * wave))) : 4
      meterBars[i].style.height = h + 'px'
    }
    requestAnimationFrame(tick)
  }
  requestAnimationFrame(tick)

  async function refreshStatus() {
    try {
      statusData = await rest('/status')
      const keys = (statusData.pool && statusData.pool.keys) || 0
      hdrMeta.textContent = `${statusData.host_mode || 'standalone'} · ${statusData.model} · ${keys} keys`
      renderCaps()
      renderPickers()
      if (activeTab === 'settings') renderSettings()
    } catch {
      hdrMeta.textContent = 'offline'
    }
  }

  refreshStatus().then(() => {
    if (statusData && statusData.configured) {
      rest('/models').then(m => { modelsData = (m && m.models) || []; renderPickers() }).catch(() => {})
    }
  })

  // Global hotkey / remote command bus polling
  let cmdSeq = 0
  function handleCommand(action) {
    const live = isLive(snap)
    if (action === 'toggle_call') {
      if (live) engine.stop(); else engine.start({ model: selModel.value, voice: selVoice.value, persona: selPersona.value })
    } else if (action === 'start_call' && !live) {
      engine.start({ model: selModel.value, voice: selVoice.value, persona: selPersona.value })
    } else if (action === 'stop_call' && live) {
      engine.stop()
    } else if (action === 'toggle_mute' && live) {
      engine.setMuted(!snap.muted)
    }
  }
  async function pollCommands() {
    try {
      const res = await rest('/commands?since=' + cmdSeq)
      if (res && typeof res.seq === 'number') cmdSeq = res.seq
      for (const item of (res && res.commands) || []) handleCommand(item.action)
    } catch {}
  }
  rest('/commands?since=0').then(r => { if (r && typeof r.seq === 'number') cmdSeq = r.seq }).catch(() => {})
  window.setInterval(pollCommands, 350)
  render()
})()
</script>
</body>
</html>
"""


def create_app() -> FastAPI:
    """Build the standalone FastAPI application sharing dashboard/plugin_api.py."""
    os.environ.setdefault("HARK_STANDALONE", "1")
    api = _load_plugin_api()
    app = FastAPI(title="hark standalone", docs_url=None, redoc_url=None)
    app.include_router(api.router, prefix="/api/plugins/hark")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return _INDEX_HTML

    @app.get("/engine.js")
    async def engine_js() -> PlainTextResponse:
        return PlainTextResponse(_engine_source(), media_type="application/javascript; charset=utf-8")

    @app.get("/style.css")
    async def style_css() -> PlainTextResponse:
        return PlainTextResponse(_style_source(), media_type="text/css; charset=utf-8")

    @app.get("/favicon.svg")
    async def favicon_svg() -> PlainTextResponse:
        return PlainTextResponse(_FAVICON_SVG, media_type="image/svg+xml; charset=utf-8")

    @app.get("/api/plugins/hark/commands")
    async def get_commands(since: int = 0) -> dict:
        seq, items = COMMAND_BUS.poll(since)
        return {"ok": True, "seq": seq, "commands": items}

    @app.post("/api/plugins/hark/commands")
    async def post_command(body: dict) -> dict:
        try:
            item = COMMAND_BUS.push(str((body or {}).get("action") or ""), source="api")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, "command": item}

    return app


def _run_stdlib_server(host: str, port: int) -> None:
    """Zero-dependency ThreadingHTTPServer fallback when uvicorn is not installed."""
    import asyncio
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    import urllib.parse

    api = _load_plugin_api()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data: dict) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _read_body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except ValueError:
                return {}

        def _dispatch(self, method: str) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if method == "GET" and path == "/":
                self._send(200, _INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if method == "GET" and path == "/engine.js":
                self._send(200, _engine_source().encode("utf-8"), "application/javascript; charset=utf-8")
                return
            if method == "GET" and path == "/style.css":
                self._send(200, _style_source().encode("utf-8"), "text/css; charset=utf-8")
                return
            if method == "GET" and path == "/favicon.svg":
                self._send(200, _FAVICON_SVG.encode("utf-8"), "image/svg+xml; charset=utf-8")
                return
            prefix = "/api/plugins/hark"
            if not path.startswith(prefix):
                self._json(404, {"detail": "Not found"})
                return
            sub = path[len(prefix):] or "/"
            qs = urllib.parse.parse_qs(parsed.query)
            body = self._read_body() if method == "POST" else {}
            try:
                if method == "GET" and sub == "/status":
                    out = asyncio.run(api.get_status())
                elif method == "GET" and sub == "/models":
                    out = asyncio.run(api.get_models(all=qs.get("all", [""])[0].lower() in ("1", "true")))
                elif method == "GET" and sub == "/journal":
                    out = asyncio.run(api.get_journal())
                elif method == "GET" and sub == "/look":
                    out = asyncio.run(api.get_look())
                elif method == "GET" and sub == "/memory":
                    out = asyncio.run(api.get_memory())
                elif method == "GET" and sub == "/commands":
                    since = int(qs.get("since", ["0"])[0] or 0)
                    seq, items = COMMAND_BUS.poll(since)
                    out = {"ok": True, "seq": seq, "commands": items}
                elif method == "POST" and sub == "/commands":
                    try:
                        item = COMMAND_BUS.push(str(body.get("action") or ""), source="api")
                    except ValueError as exc:
                        self._json(400, {"detail": str(exc)})
                        return
                    out = {"ok": True, "command": item}
                elif method == "POST" and sub == "/session":
                    out = asyncio.run(api.create_session(body))
                elif method == "POST" and sub == "/tool":
                    out = asyncio.run(api.run_tool(body))
                elif method == "POST" and sub == "/log":
                    out = asyncio.run(api.log_tool_call(body))
                elif method == "POST" and sub == "/journal/note":
                    out = asyncio.run(api.post_journal_note(body))
                elif method == "POST" and sub == "/edit/answer":
                    out = asyncio.run(api.post_edit_answer(body))
                elif method == "POST" and sub == "/settings":
                    out = asyncio.run(api.post_settings(body))
                elif method == "POST" and sub == "/persona":
                    out = asyncio.run(api.post_persona(body))
                elif method == "DELETE" and sub.startswith("/persona/"):
                    out = asyncio.run(api.remove_persona(sub[len("/persona/"):]))
                else:
                    self._json(404, {"detail": f"Unknown route {method} {sub}"})
                    return
                self._json(200, out)
            except Exception as exc:
                code = int(getattr(exc, "status_code", 500) or 500)
                detail = str(getattr(exc, "detail", exc))
                self._json(code, {"detail": detail})

        def do_GET(self) -> None: self._dispatch("GET")
        def do_POST(self) -> None: self._dispatch("POST")
        def do_DELETE(self) -> None: self._dispatch("DELETE")

    server = ThreadingHTTPServer((host, port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run hark as a lightweight standalone voice server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("HARK_PORT", "7865")), help="Port (default 7865)")
    parser.add_argument("--open", action="store_true", help="Open the voice console in your default browser")
    parser.add_argument("--hotkey", default="alt+shift+h", help="Global call toggle hotkey (default alt+shift+h)")
    parser.add_argument("--mute-hotkey", default="alt+shift+m", help="Global mute toggle hotkey (default alt+shift+m)")
    parser.add_argument("--no-hotkey", action="store_true", help="Disable Windows global hotkeys")
    args = parser.parse_args(argv)

    os.environ.setdefault("HARK_STANDALONE", "1")
    url = f"http://{args.host}:{args.port}"
    listener = None
    if not args.no_hotkey and os.name == "nt":
        listener = _HOTKEY_MOD.GlobalHotkeyListener(
            {"toggle_call": args.hotkey, "toggle_mute": args.mute_hotkey},
            lambda act: COMMAND_BUS.push(act, source="hotkey"),
        )
        bound = listener.start()
        if bound:
            desc = ", ".join(f"{k}={v}" for k, v in bound.items())
            print(f"hark global hotkeys active: {desc}")
    print(f"hark standalone listening on {url} (Ctrl+C to stop)")
    if args.open:
        webbrowser.open(url, new=2)
    try:
        try:
            import uvicorn
            uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")
        except ImportError:
            _run_stdlib_server(args.host, args.port)
    finally:
        if listener is not None:
            listener.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
