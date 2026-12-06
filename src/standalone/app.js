/* hark v3 — Standalone Web App ES Module Entrypoint
   Wires /engine.js globals (createGeminiLiveEngine, harkCreateOrb) into ./js/main.js */

import { bootApp } from './js/main.js'

bootApp({
  createGeminiLiveEngine: window.createGeminiLiveEngine,
  harkCreateOrb: window.harkCreateOrb
})
