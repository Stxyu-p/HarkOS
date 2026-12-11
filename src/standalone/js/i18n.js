/* hark Wave 1 — Lightweight Zero-Bundler i18n (TH / EN) */

export const LANG_KEY = 'hark.standalone.uiLang'

const DICT = {
  th: {
    brand_sub: 'ผู้ช่วยเสียง',
    cmd_trigger: 'คำสั่งด่วน…',
    nav_workspace: 'พื้นที่ทำงาน',
    nav_studio: 'สตูดิโอ',
    nav_dictate: 'พิมพ์ด้วยเสียง',
    nav_activity: 'กิจกรรม',
    nav_plugins: 'การเชื่อมต่อ',
    nav_settings: 'ตั้งค่า',
    mode_assistant: 'ผู้ช่วย',
    mode_dictate: 'พิมพ์เสียง',
    btn_start_call: 'เริ่มคุย',
    btn_end_call: 'วางสาย',
    btn_transcript: 'บทสนทนา',
    btn_hide_transcript: 'ซ่อนบทสนทนา',
    theme_light: 'สว่าง',
    theme_dark: 'มืด',
    lang_badge: 'TH',
    studio_ready: 'พร้อมคุย',
    studio_subtitle: 'กดเริ่มคุย หรือ Alt+Shift+H เพื่อสั่งงานด้วยเสียง',
    mic_test: 'ทดสอบไมค์',
    mic_retry: 'ลองใหม่',
    mic_ok: 'ไมค์ใช้ได้ ✓ พูดสั่งงานได้เลย',
    mic_denied: 'ไมค์ถูกปฏิเสธ — อนุญาตไมโครโฟนในเบราว์เซอร์/ระบบ แล้วลองใหม่',
    mic_none: 'ไม่พบไมโครโฟน — เสียบไมค์หรือเปิดไมค์ในระบบ แล้วลองใหม่',
    mic_busy: 'ไมค์ถูกแอปอื่นใช้อยู่ — ปิดแอปที่อัดเสียงอยู่ แล้วลองใหม่',
    mic_timeout: 'ไมค์ไม่ตอบสนอง — ลองใหม่ หรือพิมพ์สั่งงานในช่องด้านล่าง',
    mic_checking: 'กำลังทดสอบไมค์… พูดอะไรสักอย่าง',
    mic_heard: 'ได้ยินเสียงคุณแล้ว ✓ พูดสั่งงานได้เลย',
    say_placeholder: 'พิมพ์สั่งงาน หรือถามอะไรก็ได้… (Enter)',
    approve_confirm: 'ยืนยัน',
    approve_scope: 'อนุญาตแบบนี้ทั้งสาย',
    approve_deny: 'ยกเลิก',
    mutating_click_only: 'การกระทำนี้ต้องกดยืนยันในหน้าจอเท่านั้น',
    approve_details: 'ดูรายละเอียด',
    approve_hide_details: 'ซ่อนรายละเอียด',
    approve_voice_hint: 'พูด "ยืนยัน" หรือกดปุ่ม',
    mutating_approval: 'งานนี้จะเปลี่ยนสถานะ — รอยืนยันในโหมด Confirm',
    approval_mode_confirm: 'ยืนยันก่อน',
    approval_mode_yolo: 'YOLO (รันเลย)',
    approval_more: '+{n} รายการรออนุมัติ',
    settings_quick: 'ตั้งค่าใช้ประจำ',
    settings_advanced: 'ตั้งค่าขั้นสูง'
  },
  en: {
    brand_sub: 'Voice Secretary',
    cmd_trigger: 'Command…',
    nav_workspace: 'Workspace',
    nav_studio: 'Studio',
    nav_dictate: 'Dictate',
    nav_activity: 'Activity',
    nav_plugins: 'Integrations',
    nav_settings: 'Settings',
    mode_assistant: 'Assistant',
    mode_dictate: 'Dictate',
    btn_start_call: 'Start call',
    btn_end_call: 'End call',
    btn_transcript: 'Transcript',
    btn_hide_transcript: 'Hide Transcript',
    theme_light: 'Light',
    theme_dark: 'Dark',
    lang_badge: 'EN',
    studio_ready: 'Ready',
    studio_subtitle: 'Press Start call or Alt+Shift+H to speak hands-free.',
    say_placeholder: 'Ask or type… (Enter)',
    approve_confirm: 'Confirm',
    approve_scope: 'Allow all like this',
    approve_deny: 'Cancel',
    mutating_click_only: 'This action requires an on-screen click to confirm',
    approve_details: 'Details',
    approve_hide_details: 'Hide details',
    approve_voice_hint: 'Say "approve" or click',
    mutating_approval: 'This action changes state — parked for approval in Confirm mode',
    approval_mode_confirm: 'Confirm first',
    approval_mode_yolo: 'YOLO (run everything)',
    approval_more: '+{n} more pending',
    settings_quick: 'Quick Settings',
    settings_advanced: 'Advanced'
  }
}

let currentLang = 'th'
try {
  const saved = localStorage.getItem(LANG_KEY)
  if (saved === 'en' || saved === 'th') currentLang = saved
} catch {}

export function getLang() {
  return currentLang
}

export function setLang(lang) {
  const next = lang === 'en' ? 'en' : 'th'
  currentLang = next
  try {
    document.documentElement.lang = next
    localStorage.setItem(LANG_KEY, next)
  } catch {}
  return next
}

export function t(key, vars = null) {
  const table = DICT[currentLang] || DICT.en
  let str = table[key] != null ? table[key] : (DICT.en[key] != null ? DICT.en[key] : key)
  if (vars && typeof vars === 'object') {
    for (const [k, v] of Object.entries(vars)) {
      str = str.replaceAll(`{${k}}`, String(v))
    }
  }
  return str
}

export function applyI18n(root = document) {
  if (!root || !root.querySelectorAll) return
  root.querySelectorAll('[data-i18n]').forEach(el => {
    const key = el.getAttribute('data-i18n')
    if (key) el.textContent = t(key)
  })
  root.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
    const key = el.getAttribute('data-i18n-placeholder')
    if (key) el.setAttribute('placeholder', t(key))
  })
}
