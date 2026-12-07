import { api } from './api.js'
import { toast } from './state.js'

const SKIP_KEY = 'hark_setup_skipped_v1'

function wasSkipped() {
  try { return sessionStorage.getItem(SKIP_KEY) === '1' } catch { return false }
}

function markSkipped() {
  try { sessionStorage.setItem(SKIP_KEY, '1') } catch {}
}

export function createSetupWizard({ onConfigured } = {}) {
  const $ = id => document.getElementById(id)
  const modal = $('setupModal')
  const openBtn = $('setupOpenBtn')
  const form = $('setupKeyForm')
  const input = $('setupApiKey')
  const saveBtn = $('setupSaveBtn')
  const testBtn = $('setupTestBtn')
  const status = $('setupStatus')
  const fallback = $('setupFallback')
  const storeHint = $('setupStoreHint')

  function report(message, kind = '') {
    if (!status) return
    status.textContent = String(message || '')
    status.className = 'setup-dialog__status' + (kind ? ' setup-dialog__status--' + kind : '')
  }

  function open() {
    if (!modal) return
    modal.classList.remove('hidden')
    window.setTimeout(() => input && input.focus(), 0)
  }

  function close(markForSession = false) {
    if (modal) modal.classList.add('hidden')
    if (markForSession) markSkipped()
  }

  function render(info = {}) {
    const needed = info.host_mode === 'standalone' && info.configured !== true
    if (openBtn) openBtn.classList.toggle('hidden', !needed)
    const store = info.credential_store || {}
    const available = store.available === true
    if (form) form.classList.toggle('hidden', !available)
    if (fallback) fallback.classList.toggle('hidden', available || !needed)
    if (storeHint && store.backend) storeHint.textContent = 'Secure storage: ' + store.backend + '. The key is not written to HARK config or browser storage.'
    const reason = $('setupFallbackReason')
    if (reason && store.reason) reason.textContent = store.reason + ' HARK will not fall back to plain-text storage.'
    if (!needed) {
      close(false)
      return
    }
    if (!wasSkipped()) open()
  }

  async function refresh(statusSnapshot) {
    let info
    try {
      info = await api.setupStatus()
    } catch {
      info = {
        host_mode: statusSnapshot && statusSnapshot.host_mode || '',
        configured: Boolean(statusSnapshot && statusSnapshot.configured),
        credential_store: { available: false, reason: 'Could not inspect the OS credential manager.' }
      }
    }
    render(info)
    return info
  }

  if (openBtn) openBtn.addEventListener('click', () => open())
  const laterBtn = $('setupLaterBtn')
  if (laterBtn) laterBtn.addEventListener('click', () => close(true))

  if (form) form.addEventListener('submit', async event => {
    event.preventDefault()
    const value = String(input && input.value || '').trim()
    if (!value) return report('Paste a Gemini API key first.', 'error')
    saveBtn.disabled = true
    report('Saving to the OS credential manager…')
    try {
      await api.saveLiveKey(value)
      if (input) input.value = ''
      report('Saved securely. Run the connection test before starting a call.', 'ok')
      toast('Gemini key stored in the OS credential manager')
    } catch (err) {
      report(err.message || 'Could not store the credential.', 'error')
    } finally {
      saveBtn.disabled = false
    }
  })

  if (testBtn) testBtn.addEventListener('click', async () => {
    testBtn.disabled = true
    report('Checking Gemini Live access…')
    try {
      const result = await api.models()
      const models = result && Array.isArray(result.models) ? result.models : []
      if (result && result.ok === false) throw new Error(result.reason || 'Gemini did not accept the configured key.')
      if (!models.length) throw new Error('The key was accepted, but no compatible Live models were returned.')
      report('Connected. ' + models.length + ' Live models are available.', 'ok')
      toast('Gemini connection verified')
      close(false)
      if (typeof onConfigured === 'function') await onConfigured()
    } catch (err) {
      report(err.message || 'Connection test failed.', 'error')
    } finally {
      testBtn.disabled = false
    }
  })

  return { refresh, open, close }
}
