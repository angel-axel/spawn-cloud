// Spawn Cloud: página (SPA sin librerías).
// Login con la página administrada de Cognito (Authorization Code + PKCE). Los tokens se guardan en sessionStorage (se borran al cerrar la pestaña).

const $ = (id) => document.getElementById(id)
const REDIRECT_URI = `${window.location.origin}/`
let config

// ---------- utilidades PKCE ----------
function randomString(bytes = 32) {
  const arr = crypto.getRandomValues(new Uint8Array(bytes))
  return base64Url(arr)
}

function base64Url(buffer) {
  return btoa(String.fromCharCode(...new Uint8Array(buffer)))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

async function sha256(text) {
  return crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
}

function decodeJwt(token) {
  const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')
  return JSON.parse(decodeURIComponent(escape(atob(payload))))
}

// ---------- flujo de login ----------
async function login(signup = false) {
  const verifier = randomString(48)
  const state = randomString(16)
  sessionStorage.setItem('pkce_verifier', verifier)
  sessionStorage.setItem('oauth_state', state)

  const params = new URLSearchParams({
    response_type: 'code',
    client_id: config.clientId,
    redirect_uri: REDIRECT_URI,
    scope: 'openid email profile',
    state,
    code_challenge_method: 'S256',
    code_challenge: base64Url(await sha256(verifier)),
    lang: 'es',
  })
  // /signup abre directo el formulario de registro del login administrado
  window.location.assign(`https://${config.loginDomain}/${signup ? 'signup' : 'oauth2/authorize'}?${params}`)
}

// Cognito regresa a esta página con ?code=...&state=...
async function handleCallback() {
  const url = new URL(window.location.href)
  const code = url.searchParams.get('code')
  if (!code) return

  const state = url.searchParams.get('state')
  if (state !== sessionStorage.getItem('oauth_state')) {
    throw new Error('El parámetro state no coincide. Intenta iniciar sesión de nuevo.')
  }

  const res = await fetch(`https://${config.loginDomain}/oauth2/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      grant_type: 'authorization_code',
      client_id: config.clientId,
      code,
      redirect_uri: REDIRECT_URI,
      code_verifier: sessionStorage.getItem('pkce_verifier'),
    }),
  })
  if (!res.ok) throw new Error(`No se pudo obtener el token (${res.status})`)

  const tokens = await readJson(res)
  sessionStorage.setItem('id_token', tokens.id_token)
  sessionStorage.removeItem('pkce_verifier')
  sessionStorage.removeItem('oauth_state')

  // Limpia ?code=... de la barra de direcciones
  window.history.replaceState({}, '', REDIRECT_URI)
}

function getIdToken() {
  const token = sessionStorage.getItem('id_token')
  if (!token) return null
  const { exp } = decodeJwt(token)
  if (Date.now() / 1000 > exp - 30) {  // expirado (o por expirar)
    sessionStorage.removeItem('id_token')
    return null
  }
  return token
}

function logout() {
  sessionStorage.clear()
  const params = new URLSearchParams({ client_id: config.clientId, logout_uri: REDIRECT_URI })
  window.location.assign(`https://${config.loginDomain}/logout?${params}`)
}

// ---------- llamadas a la API ----------
// Lee una respuesta como JSON. Si llega HTML (p. ej. una página de error de CloudFront
// o del WAF), el JSON.parse del navegador truena con "Unexpected token '<'": aquí se
// convierte en un mensaje entendible
async function readJson(res, fallback) {
  const text = await res.text()
  try {
    return JSON.parse(text)
  } catch {
    if (fallback !== undefined) return fallback
    throw new Error('El servidor respondió algo inesperado. Espera unos segundos y recarga la página.')
  }
}

async function loadConfig() {
  // Dos reintentos: justo durante un despliegue o un bloqueo breve puede no llegar el JSON
  for (let i = 0; ; i++) {
    try {
      const res = await fetch('/config.json', { cache: 'no-store' })
      if (!res.ok) throw new Error(`Error ${res.status}`)
      return await readJson(res)
    } catch (err) {
      if (i >= 2) throw err
      await new Promise((r) => setTimeout(r, 1500 * (i + 1)))
    }
  }
}

async function api(path, options = {}) {
  const token = getIdToken()
  if (!token) { render(); throw new Error('Tu sesión expiró, inicia sesión de nuevo.') }
  const res = await fetch(`${config.apiUrl}${path}`, {
    ...options,
    headers: { Authorization: token, 'Content-Type': 'application/json', ...(options.headers || {}) },
  })
  if (!res.ok) {
    const data = await readJson(res, {})
    throw new Error(data.error || `Error ${res.status}`)
  }
  return readJson(res)
}


// Descarga un archivo de la API (con el token) y lo guarda con el nombre indicado
async function downloadFile(path, fileName) {
  const token = getIdToken()
  if (!token) { render(); throw new Error('Tu sesión expiró, inicia sesión de nuevo.') }
  const res = await fetch(`${config.apiUrl}${path}`, { headers: { Authorization: token } })
  if (!res.ok) {
    const data = await readJson(res, {})
    throw new Error(data.error || `Error ${res.status}`)
  }
  const url = URL.createObjectURL(await res.blob())
  const a = el('a', { href: url, download: fileName })
  document.body.append(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10000)
}
const packFileName = (name) => `${name.replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '') || 'modpack'}.mrpack`
const MRPACK_HELP = 'Ábrelo con Modrinth App o Prism Launcher: instala Forge y todos los mods de una vez.'

// ---------- utilidades de interfaz ----------
// Dinero siempre igual en toda la página: $1,000.00MXN (pesos mexicanos)
const money = (n) => `$${Number(n).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}MXN`

// Confirmación con el estilo de la página (en lugar del confirm() del navegador).
// Regresa una promesa: true si eligió la acción, false si canceló o cerró.
function ask({ title, text, ok = 'Aceptar', icon: ico = 'warning', danger = false }) {
  const dlg = $('confirm')
  $('confirm-title').textContent = title
  $('confirm-text').textContent = text || ''
  $('confirm-text').hidden = !text
  $('confirm-icon').src = `img/icons/${ico}.png`
  $('confirm-field').hidden = true
  Object.assign($('confirm-ok'), { textContent: ok, className: danger ? 'danger solid' : 'primary', disabled: false })
  dlg.returnValue = ''
  dlg.showModal()
  $('confirm-cancel').focus()  // lo seguro por defecto: Enter no borra nada
  return new Promise((resolve) => dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok'), { once: true }))
}

// Pedir un texto con el estilo de la página (en lugar del prompt() del navegador).
// Regresa el texto (sin espacios a los lados) o null si canceló.
function askText({ title, label, value = '', placeholder = '', ok = 'Guardar', icon: ico = 'warning', required = false }) {
  const dlg = $('confirm')
  const input = $('confirm-input')
  $('confirm-title').textContent = title
  $('confirm-text').hidden = true
  $('confirm-icon').src = `img/icons/${ico}.png`
  $('confirm-label').textContent = label
  $('confirm-field').hidden = false
  Object.assign(input, { value, placeholder })
  const okBtn = $('confirm-ok')
  Object.assign(okBtn, { textContent: ok, className: 'primary' })
  const sync = () => { okBtn.disabled = required && !input.value.trim() }
  input.oninput = sync
  // Enter guarda (el primer botón del formulario es Cancelar)
  input.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); if (!okBtn.disabled) dlg.close('ok') } }
  sync()
  dlg.returnValue = ''
  dlg.showModal()
  input.focus()
  input.select()
  return new Promise((resolve) => dlg.addEventListener('close',
    () => resolve(dlg.returnValue === 'ok' ? input.value.trim() : null), { once: true }))
}
// Menos de 1 GB se muestra en MB: un mundo nuevo pesa pocos MB y "0 GB" parecía un error
const gb = (n) => {
  if (n > 0 && n < 1) return n * 1024 < 1 ? 'menos de 1 MB' : `${Math.round(n * 1024).toLocaleString('es-MX')} MB`
  return `${(n || 0).toLocaleString('es-MX', { maximumFractionDigits: 2 })} GB`
}
const fmtDate = (t) => new Date(t * 1000).toLocaleString('es-MX', { dateStyle: 'medium', timeStyle: 'short' })

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag)
  const { dataset, style, ...rest } = props
  Object.assign(node, rest)
  if (dataset) Object.assign(node.dataset, dataset)
  if (style) node.style.cssText = style
  for (const c of children) if (c !== null && c !== undefined && c !== false) node.append(c)
  return node
}

const icon = (name, size = 36) =>
  el('img', { className: 'ico', src: `img/icons/${name}.png`, width: size, height: size, alt: '' })

function selectOf(options, value) {
  const sel = el('select')
  for (const [v, label] of options) {
    const opt = el('option', { value: v, textContent: label })
    if (String(v) === String(value)) opt.selected = true
    sel.append(opt)
  }
  return sel
}

let toastTimer = null
function toast(message, ok = false) {
  $('toast-text').textContent = message
  $('toast').classList.toggle('ok', ok)
  $('toast').hidden = false
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { $('toast').hidden = true }, ok ? 4000 : 9000)
}
const showError = (err) => toast(err.message || String(err))

// ---------- navegación por pestañas (#servidor, #mundos, #plantillas, #saldo) ----------
const VIEWS = ['servidor', 'mundos', 'modpacks', 'plantillas', 'saldo', 'discord']
function route() {
  const view = VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'servidor'
  for (const s of document.querySelectorAll('[data-view]')) s.hidden = s.dataset.view !== view
  for (const a of document.querySelectorAll('[data-tab]')) a.classList.toggle('active', a.dataset.tab === view)
  // En celular las pestañas no caben: la activa se desliza a la vista
  document.querySelector(`[data-tab="${view}"]`)?.scrollIntoView({ block: 'nearest', inline: 'center' })
  window.scrollTo({ top: 0 })
}

// ---------- saldo ----------
async function loadBalance() {
  const { balance, codiPhone } = await api('saldo')
  $('balance').textContent = money(balance)
  if (codiPhone && !$('pay-phone').value) $('pay-phone').value = codiPhone
}

// ---------- bot de Discord ----------
let discordTimer = null
async function loadDiscord() {
  if (!config?.discordInviteUrl) return  // el bot no está configurado en este despliegue
  const d = await api('discord')
  $('tab-discord').hidden = false
  $('discord-invite').href = config.discordInviteUrl
  $('discord-unlinked').hidden = d.linked
  $('discord-guide').hidden = d.linked  // ya vinculado, la guía sobra
  $('discord-linked').hidden = !d.linked
  $('discord-name').textContent = d.discordName || 'tu cuenta'
  if (d.linked) $('discord-code-box').hidden = true
}

async function newDiscordCode() {
  const { code } = await api('discord/codigo', { method: 'POST' })
  $('discord-code').textContent = code
  $('discord-cmd').textContent = `/vincular codigo:${code}`
  $('discord-code-box').hidden = false
  // Mientras el código sirve, revisar si ya se usó para mostrar el vínculo sin recargar
  const until = Date.now() + 10 * 60 * 1000
  clearInterval(discordTimer)
  discordTimer = setInterval(() => {
    if (Date.now() > until || !$('discord-linked').hidden) return clearInterval(discordTimer)
    loadDiscord().catch(() => {})
  }, 5000)
}

async function unlinkDiscord() {
  if (!await ask({ title: '¿Desvincular Discord?', icon: 'chat', ok: 'Desvincular', danger: true,
    text: 'El bot ya no podrá ver ni controlar tu servidor. Puedes volver a vincularlo cuando quieras.' })) return
  await api('discord', { method: 'DELETE' })
  await loadDiscord()
}

// ---------- servidor ----------
const SERVER_LABEL = {
  STOPPED: 'Apagado',
  STARTING: 'Encendiendo…',
  BOOTING: 'Iniciando Minecraft…',
  RUNNING: 'Encendido',
  STOPPING: 'Guardando y apagando…',
}
const SIZE_WARNING = 'Advertencia: estás por llegar al máximo de tamaño de mundo que se te permite actualmente. ' +
  'Si el próximo guardado supera el máximo, el mundo no se guardará y te quedarás con la versión actualmente guardada.'
let serverTimer = null
let plansLoaded = false

let worldsById = {}
let storageState = {}

// Cada mundo tiene su versión de Minecraft fija (se elige al crearlo); con Forge,
// además, no se puede abrir con el plan Básico
let vanillaVersions = []
function updateStartForm() {
  const w = worldsById[$('srv-world').value]
  const forge = w?.loader === 'forge'
  const fixed = w?.gameVersion
  $('srv-version').disabled = !!fixed
  if (fixed && ![...$('srv-version').options].some((o) => o.value === fixed)) {
    $('srv-version').append(el('option', { value: fixed, textContent: fixed }))
  }
  if (fixed) $('srv-version').value = fixed
  else if ($('srv-version').dataset.fixed) $('srv-version').value = 'latest'
  $('srv-version').dataset.fixed = fixed ? '1' : ''
  const basic = document.querySelector('input[name=plan][value=basico]')
  if (basic) {
    basic.disabled = forge
    basic.closest('.pick').classList.toggle('disabled', forge)
    if (forge && basic.checked) document.querySelector('input[name=plan][value=medio]').checked = true
  }
  $('srv-forge-note').hidden = !forge
  if (forge) {
    $('srv-forge-note').textContent = `Mundo con Forge ${w.forgeVersion} para Minecraft ${w.gameVersion} y ` +
      `${w.mods.length} mod${w.mods.length === 1 ? '' : 's'}. Necesita el plan Medio o Alto. ` +
      'Cada jugador debe tener los mismos mods y Forge en su launcher.'
  }
}

const MODES = {
  estable: { name: 'Estable', icon: 'shield',
    info: 'Una máquina reservada para ti: nadie la interrumpe. Pagas el precio normal del plan.' },
  economico: { name: 'Económico', icon: 'coin',
    info: 'Mitad de precio usando capacidad ociosa disponible. Si deja de estar disponible, tu servidor se apaga ' +
      'con 2 minutos de aviso y guardamos tu mundo. Si en ese momento no hay capacidad, no se puede encender: ' +
      'intenta más tarde o usa el modo estable.' },
}
let plansData = {}
const selectedMode = () => document.querySelector('input[name=mode]:checked')?.value || 'estable'

function renderModes() {
  const box = $('srv-modes')
  box.replaceChildren()
  Object.entries(MODES).forEach(([id, m], i) => {
    const input = el('input', { type: 'radio', name: 'mode', value: id, checked: i === 0 })
    input.onchange = () => { renderPlans(plansData); updateStartForm() }
    box.append(el('label', { className: 'pick' }, input, icon(m.icon, 64), m.name,
      el('small', { className: id === 'economico' ? 'eco' : '', textContent: id === 'economico' ? 'Mitad de precio' : 'Sin interrupciones' }),
      infoButton(`Modo ${m.name.toLowerCase()}`, m.info)))
  })
}

function renderPlans(plans) {
  plansData = plans
  const box = $('srv-plans')
  const prev = document.querySelector('input[name=plan]:checked')?.value
  const eco = selectedMode() === 'economico'
  box.replaceChildren()
  const icons = { basico: 'pc_basico', medio: 'pc_medio', alto: 'pc_alto' }
  Object.entries(plans).forEach(([id, p], i) => {
    const price = eco ? p.economyPricePerHour : p.pricePerHour
    const min = eco ? p.economyMinBalance : p.minBalance
    box.append(el('label', { className: 'pick' },
      el('input', { type: 'radio', name: 'plan', value: id, checked: prev ? id === prev : i === 0 }),
      icon(icons[id] || 'server', 64), p.name,
      el('span', { className: 'price', textContent: `${money(price)}/h` }),
      el('small', { textContent: `${p.ramGb} GB RAM · mínimo ${money(min)}` })))
  })
}

async function loadServer() {
  const srv = await api('servidor')
  $('srv-status').textContent = SERVER_LABEL[srv.status] || srv.status
  for (const id of ['srv-dot', 'nav-dot']) $(id).className = `dot ${srv.status}`
  if (srv.balance !== undefined) $('balance').textContent = money(srv.balance)

  if (!plansLoaded && srv.plans) {
    renderModes()
    renderPlans(srv.plans)
    for (let m = 5; m <= 60; m += 5) {
      $('srv-idle').append(el('option', { value: m, textContent: `${m} minutos`, selected: m === 30 }))
    }
    plansLoaded = true
    updateStartForm()
  }
  // Versiones oficiales de Mojang con servidor (igual que la lista de Forge)
  if (srv.versions?.length && !vanillaVersions.length) {
    vanillaVersions = srv.versions
    fillNewWorldVersions()
  }
  if (srv.status === 'STOPPED' && srv.versions?.length && !$('srv-version').dataset.loaded) {
    const keep = $('srv-version').value
    $('srv-version').replaceChildren(
      el('option', { value: 'latest', textContent: `Más reciente (${srv.versions[0]})` }),
      ...srv.versions.map((v) => el('option', { value: v, textContent: v })))
    $('srv-version').value = keep
    $('srv-version').dataset.loaded = '1'
    updateStartForm()
  }

  $('srv-start-form').hidden = srv.status !== 'STOPPED'
  // "Encendido" solo cuando Minecraft ya responde (la API manda la dirección hasta entonces)
  const running = srv.status === 'RUNNING' && srv.address
  $('srv-running').hidden = !running
  $('srv-busy').hidden = running || srv.status === 'STOPPED'
  $('btn-cancel').hidden = !['STARTING', 'BOOTING'].includes(srv.status)
  $('srv-busy-title').textContent = SERVER_LABEL[srv.status] || ''
  $('srv-busy-text').textContent = {
    STOPPING: srv.interrupted
      ? 'La capacidad ociosa dejó de estar disponible (modo económico): guardando tu mundo y apagando.'
      : 'Guardando tu mundo y apagando el servidor. Tarda menos de un minuto.',
    STARTING: 'Encendiendo la máquina de tu servidor.',
    BOOTING: (srv.forgeVersion
      ? 'Descargando e iniciando Forge con tus mods. Con muchos mods puede tardar varios minutos; '
      : 'Descargando e iniciando Minecraft y cargando tu mundo; ') +
      'te avisamos aquí en cuanto se pueda entrar. ' +
      `Si tarda más de ${srv.idleMinutes} min (tu tiempo de inactividad), se apagará solo.`,
  }[srv.status] || ''
  $('srv-boot-error').hidden = !(srv.status === 'STOPPED' && srv.bootError)
  $('srv-boot-error-text').textContent = srv.bootError || ''
  $('srv-interrupted').hidden = !(srv.status === 'STOPPED' && srv.interrupted)
  if (running) {
    $('srv-address').textContent = srv.address
    $('st-world').textContent = srv.worldName || '—'
    $('st-version').textContent = (srv.version || '—') + (srv.forgeVersion ? ` · Forge ${srv.forgeVersion}` : '')
    $('st-template').textContent = srv.templateName || '—'
    $('st-session').textContent = `${money(srv.sessionCost)} (${money(srv.pricePerHour)}/h` +
      `${srv.mode === 'economico' ? ' · económico' : ''})`
    $('st-hours').textContent = srv.minutesLeft != null ? `~${(srv.minutesLeft / 60).toFixed(1)} horas` : '—'
    $('st-idle').textContent = `${srv.idleMinutes} min sin jugadores`
    // Mientras se juega es cuando importa: el próximo guardado podría no caber
    $('srv-size-warning').hidden = !(srv.worldSizeWarning || srv.saveRejected)
    $('srv-size-warning').classList.toggle('error', !!srv.saveRejected)
    $('srv-size-text').textContent = srv.saveRejected
      ? `Advertencia: el último guardado superó el máximo de ${gb(srv.worldMaxGb)} y no se guardó. ` +
        'Si apagas ahora te quedarás con la versión guardada anteriormente. Reserva más GB para que se guarde.'
      : SIZE_WARNING
  }

  clearTimeout(serverTimer)
  const fast = ['STARTING', 'BOOTING', 'STOPPING'].includes(srv.status)
  serverTimer = setTimeout(() => loadServer().catch(showError), fast ? 5000 : 30000)
  return srv
}

// Versiones para un mundo vanilla nuevo: las oficiales de Mojang (llegan con el estado del servidor)
function fillNewWorldVersions() {
  if ($('new-world-loader').value !== 'vanilla') return
  const latest = vanillaVersions[0]
  $('new-world-version').replaceChildren(
    el('option', { value: 'latest', textContent: latest ? `Más reciente (${latest})` : 'Más reciente' }),
    ...vanillaVersions.map((v) => el('option', { value: v, textContent: v })))
}

async function startServer(event) {
  event.preventDefault()
  const worldId = $('srv-world').value
  const templateId = $('srv-template').value
  const version = $('srv-version').value
  const plan = document.querySelector('input[name=plan]:checked')?.value
  if (!worldId) { location.hash = '#mundos'; return toast('Primero crea un mundo.') }
  if (!templateId) { location.hash = '#plantillas'; return toast('Primero crea una plantilla de configuración.') }
  if (!version) return toast('Elige una versión de Minecraft.')
  $('btn-start').disabled = true
  try {
    await api('servidor/encender', {
      method: 'POST',
      body: JSON.stringify({ plan, mode: selectedMode(), idleMinutes: Number($('srv-idle').value), version,
        worldId, templateId }),
    })
    await loadServer()
    loadWorlds().catch(showError)
  } finally {
    $('btn-start').disabled = false
  }
}

async function stopServer(booting = false) {
  const q = booting
    ? { title: '¿Cancelar el arranque?', text: 'Tu mundo queda como estaba.',
        ok: 'Cancelar arranque', icon: 'power_off', danger: true }
    : { title: '¿Apagar el servidor?', text: 'Antes de apagar se guarda tu mundo. Los jugadores conectados saldrán del juego.',
        ok: 'Apagar y guardar', icon: 'power_off', danger: true }
  if (!await ask(q)) return
  await api('servidor/apagar', { method: 'POST' })
  await loadServer()
}

// ---------- mundos y copias ----------
const intervalLabel = (m) => (m === 0 ? 'Desactivadas' : m === 60 ? 'Cada hora' : `Cada ${m} minutos`)

async function loadWorlds() {
  const data = await api('mundos')
  const st = data.storage
  $('st-used').textContent = gb(st.usedGb)
  $('st-limit').textContent = gb(st.limitGb)
  $('st-detail').textContent = st.extraGb
    ? `1 GB gratis + ${st.extraGb} GB reservados hasta el ${fmtDate(st.periodEnd)}`
    : 'Solo el GB gratis'
  const ratio = st.usedGb / st.limitGb
  $('st-bar').style.width = `${Math.min(100, ratio * 100)}%`
  $('st-bar-wrap').className = `bar${ratio >= 1 ? ' full' : ratio >= 0.75 ? ' warn' : ''}`
  $('st-reserve-gb').max = Math.max(1, st.maxExtraGb - st.extraGb)
  storageState = st
  if (!$('st-price-info').children.length) {
    $('st-price-info').append(infoButton('Reservar GB adicionales', () => storageState.extraGb
      ? `Cada GB más cuesta ahora ${money(storageState.priceNextGb)} (proporcional a los días que faltan) y vence el ` +
        `${fmtDate(storageState.periodEnd)}, junto con los que ya tienes. Se descuenta de tu saldo al reservar.`
      : `Cada GB cuesta ${money(storageState.pricePerGbMonth)} y queda reservado 30 días. Se descuenta de tu saldo al reservar.`))
    $('st-renew-help').append(infoButton('GB a renovar al vencer', () => {
      const s = storageState
      // Lo que de verdad se cobrará: lo elegido o lo que ocupa, lo que sea mayor
      const charge = s.renewGb
        ? `Al vencer se cobrarán ${money(s.renewCost)} por ${s.renewGb} GB` +
          (s.renewGb > s.renewChosenGb ? ` (lo que ocupas; elegiste ${s.renewChosenGb}). ` : '. ')
        : 'Al vencer regresas al GB gratis, sin cobro (lo que usas ya cabe ahí). '
      return charge +
        `Se cobra otro periodo de 30 días con los GB que elijas aquí; si para entonces ocupas más, se ` +
        `renueva lo que ocupas (ahora mismo, mínimo ${s.minRenewGb} GB) para no borrar nada. ` +
        'Si el saldo no alcanza, se aplica la limpieza de los términos y condiciones.'
    }))
  }
  $('renew-form').hidden = !st.extraGb
  if (st.extraGb) {
    $('st-renew-gb').max = st.extraGb
    $('st-renew-gb').min = st.minRenewGb
    if (document.activeElement !== $('st-renew-gb')) $('st-renew-gb').value = st.renewChosenGb
  }

  // Selector de mundo del formulario de encendido
  worldsById = Object.fromEntries(data.worlds.map((w) => [w.worldId, w]))
  const current = $('srv-world').value
  $('srv-world').replaceChildren(...data.worlds.map((w) =>
    el('option', { value: w.worldId, textContent: `${w.name}${w.version ? ` (Minecraft ${w.version})` : ' (nuevo)'}` })))
  if (!data.worlds.length) $('srv-world').append(el('option', { value: '', textContent: 'Crea un mundo primero' }))
  if (current) $('srv-world').value = current
  updateStartForm()

  const box = $('worlds')
  box.replaceChildren(...data.worlds.map((w) => worldCard(w, data.options)))
  if (!data.worlds.length) {
    box.append(el('div', { className: 'card notice info' }, icon('world', 32),
      el('div', { textContent: 'Todavía no tienes mundos. Crea uno y se genera la primera vez que enciendas el servidor.' })))
  }
  $('new-world-form').hidden = data.worlds.length >= data.options.maxWorlds
}

function worldCard(w, options) {
  const card = el('article', { className: 'card stack' })
  const forge = w.loader === 'forge'
  card.append(el('div', { className: 'world-head' },
    icon('world', 48),
    el('div', { className: 'meta' },
      el('h3', {}, w.name, ' ', w.inUse ? el('span', { className: 'badge live', textContent: 'EN USO' }) : null,
        forge ? el('span', { className: 'badge forge', textContent: `FORGE ${w.forgeVersion} · ${w.gameVersion}` }) : null),
      el('div', { className: 'muted small', textContent:
        `${w.gameVersion || w.version ? `Minecraft ${w.gameVersion || w.version}` : 'Minecraft más reciente'}` +
        `${w.version ? '' : ' · nunca se ha jugado'} · ${gb(w.sizeGb)} de máximo ${gb(w.maxSizeGb)}` +
        (w.lastSavedAt ? ` · guardado ${fmtDate(w.lastSavedAt)}` : '') }))))

  if (w.lastSaveRejectedAt) {
    card.append(el('div', { className: 'notice error' }, icon('warning', 28), el('div', { textContent:
      `El guardado del ${fmtDate(w.lastSaveRejectedAt)} (${gb(w.lastSaveRejectedGb)}) no cupo y se descartó: ` +
      'tienes la versión guardada anterior. Reserva más GB o libera espacio.' })))
  } else if (w.sizeWarning) {
    card.append(el('div', { className: 'notice warn' }, icon('warning', 28), el('div', { textContent: SIZE_WARNING })))
  }

  // Slot de seguridad: el último autoguardado de la partida. El mundo principal solo
  // cambia cuando el servidor termina bien.
  if (w.liveSavedAt && w.inUse) {
    card.append(el('div', { className: 'notice info' }, icon('chest', 28), el('div', { textContent:
      `Partida en curso: último autoguardado ${fmtDate(w.liveSavedAt)}. Tu mundo se actualiza al apagar el servidor.` })))
  } else if (w.liveSavedAt) {
    const recover = el('button', { type: 'button', className: 'primary' }, 'Recuperar partida')
    recover.onclick = () => ask({ title: '¿Recuperar tu última partida?', icon: 'chest', ok: 'Recuperar',
      text: `Tu mundo pasa a ser el autoguardado del ${fmtDate(w.liveSavedAt)}. Antes guardamos una copia de ` +
        'como está ahora, por si quieres regresar.' })
      .then((yes) => yes && api(`mundos/${w.worldId}/recuperar`, { method: 'POST' })
        .then(() => { toast('Partida recuperada.', true); return loadWorlds() })).catch(showError)
    const discard = el('button', { type: 'button', className: 'danger' }, 'Descartar')
    discard.onclick = () => ask({ title: '¿Descartar el autoguardado?', icon: 'warning', ok: 'Descartar', danger: true,
      text: 'Te quedas con tu mundo como se guardó la última vez que el servidor se apagó bien. No se puede deshacer.' })
      .then((yes) => yes && api(`mundos/${w.worldId}/recuperar`, { method: 'DELETE' }).then(loadWorlds)).catch(showError)
    card.append(el('div', { className: 'notice warn' }, icon('warning', 28), el('div', { className: 'stack' },
      el('div', {}, el('b', { textContent: 'Tu última partida no terminó bien' }),
        el('div', { textContent: `Tenemos su último autoguardado (${fmtDate(w.liveSavedAt)}, ${gb(w.liveSizeGb)}). ` +
          'Recupéralo para seguir donde te quedaste, o descártalo. Hasta entonces no puedes encender este mundo.' })),
      el('div', { className: 'row' }, recover, discard))))
  }

  if (forge) card.append(modsSection(w))

  // Copias automáticas
  const interval = selectOf(options.intervalsMinutes.map((m) => [m, intervalLabel(m)]), w.backupIntervalMinutes)
  // Solo se puede guardar si cambió: "Desactivadas" sobre desactivadas no registra nada
  const save = el('button', { type: 'button', textContent: 'Guardar', disabled: true })
  interval.onchange = () => { save.disabled = Number(interval.value) === w.backupIntervalMinutes }
  save.onclick = () => api(`mundos/${w.worldId}`, { method: 'PATCH',
    body: JSON.stringify({ backupIntervalMinutes: Number(interval.value) }) })
    .then(() => { toast('Configuración de copias guardada.', true); return loadWorlds() }).catch(showError)
  card.append(el('div', { className: 'row' },
    el('label', {}, el('span', {}, 'Copias automáticas ', infoButton('Copias automáticas',
      'Se guarda solo la copia automática más reciente: cada nueva reemplaza a la anterior. ' +
      'Si el mundo no cambió desde la última, no se hace otra. Las copias manuales no se tocan.')), interval), save))
  if (w.nextBackupAt && w.backupIntervalMinutes) {
    card.append(el('p', { className: 'muted small', style: 'margin:0', textContent: `Próxima copia: ${fmtDate(w.nextBackupAt)} (si el mundo cambió)` }))
  }
  if (w.lastBackupError) {
    card.append(el('div', { className: 'notice error' }, icon('chest', 28), el('div', { textContent: `Última copia fallida: ${w.lastBackupError}` })))
  }

  // Copias existentes
  const list = el('ul', { className: 'backups' })
  for (const b of w.backups) {
    const restore = el('button', { type: 'button', textContent: 'Restaurar', disabled: w.inUse })
    restore.onclick = () => ask({ title: `¿Restaurar "${b.label}"?`, icon: 'chest', ok: 'Restaurar',
      text: 'Antes se guarda una copia del mundo actual, por si quieres regresar.' })
      .then((yes) => yes && api(`mundos/${w.worldId}/copias/${b.backupId}/restaurar`, { method: 'POST' })
        .then(() => { toast('Mundo restaurado.', true); return loadWorlds() })).catch(showError)
    const del = el('button', { type: 'button', className: 'danger', textContent: 'Borrar' })
    del.onclick = () => ask({ title: `¿Borrar la copia "${b.label}"?`, text: 'No se puede deshacer.', ok: 'Borrar', danger: true })
      .then((yes) => yes && api(`mundos/${w.worldId}/copias/${b.backupId}`, { method: 'DELETE' }).then(loadWorlds)).catch(showError)
    list.append(el('li', {}, icon('chest', 28),
      el('div', { className: 'meta' }, el('b', { textContent: b.label }),
        el('div', { className: 'muted small', textContent: `${b.kind === 'auto' ? 'Automática' : 'Manual'} · ${gb(b.sizeGb)} · ${fmtDate(b.createdAt)}` })),
      restore, del))
  }
  card.append(w.backups.length ? list : el('p', { className: 'muted small', style: 'margin:0', textContent: 'Sin copias de seguridad.' }))

  // Copias manuales: solo con el servidor encendido en este mundo (copian el último autoguardado)
  const now = el('button', { type: 'button', disabled: !w.running }, icon('chest', 20), 'Hacer copia ahora')
  now.title = w.running ? 'Copia el último autoguardado de tu partida (se guarda cada 5 minutos).'
    : 'Enciende el servidor con este mundo para hacer una copia manual.'
  now.onclick = async () => {
    const label = await askText({ title: 'Hacer copia de seguridad', icon: 'chest', ok: 'Hacer copia',
      label: 'Nombre de la copia (opcional)', placeholder: 'p. ej: Antes del dragón' })
    if (label === null) return
    api(`mundos/${w.worldId}/copias`, { method: 'POST', body: JSON.stringify({ label }) })
      .then(() => { toast('Copia creada.', true); return loadWorlds() }).catch(showError)
  }
  const delWorld = el('button', { type: 'button', className: 'danger', textContent: 'Borrar mundo', disabled: w.inUse })
  delWorld.onclick = () => ask({ title: `¿Borrar "${w.name}"?`, icon: 'world', ok: 'Borrar mundo', danger: true,
    text: 'Se borran el mundo y todas sus copias de seguridad. No se puede deshacer.' })
    .then((yes) => yes && api(`mundos/${w.worldId}`, { method: 'DELETE' }).then(loadWorlds)).catch(showError)
  card.append(el('div', { className: 'row' }, now, delWorld))
  if (!w.running) {
    card.append(el('div', { className: 'muted small', textContent:
      'Las copias manuales se hacen con el servidor encendido en este mundo.' }))
  }
  return card
}

// ---------- mods (mundos con Forge) ----------
const MODRINTH_PAGE = (slug) => `https://modrinth.com/mod/${encodeURIComponent(slug)}`

// Editor de una lista de mods (lo usan los mundos Forge y los modpacks)
function modsEditor({ key, title, subtitle, mods, version, disabled, basePath, onChange }) {
  const box = el('details', { className: 'mods', open: openMods.has(key) })
  box.ontoggle = () => { box.open ? openMods.add(key) : openMods.delete(key) }
  box.append(el('summary', {}, el('div', { className: 'world-head' }, icon('modpack', 36),
    el('div', { className: 'meta' }, el('b', { textContent: `${title} (${mods.length})` }),
      el('div', { className: 'muted small', textContent: subtitle })),
    // Viñeta que gira al abrir; el texto cambia entre Ver y Ocultar (CSS)
    el('span', { className: 'btn toggle' }, el('span', { className: 'chev', ariaHidden: 'true' }),
      el('span', { className: 'when-closed', textContent: 'Ver' }),
      el('span', { className: 'when-open', textContent: 'Ocultar' })))))

  const list = el('ul', { className: 'backups' })
  for (const m of mods) {
    const del = el('button', { type: 'button', className: 'danger', textContent: 'Quitar', disabled })
    del.onclick = () => ask({ title: `¿Quitar ${m.title}?`, icon: 'modpack', ok: 'Quitar', danger: true,
      text: 'También se quitan los mods que solo estaban por él.' })
      .then((yes) => yes && api(`${basePath}/mods/${m.projectId}`, { method: 'DELETE' }).then(onChange)).catch(showError)
    const parent = mods.find((x) => x.projectId === m.dependencyOf)
    list.append(el('li', {},
      m.iconUrl ? el('img', { src: m.iconUrl, width: 32, height: 32, alt: '', className: 'mod-icon' }) : icon('modpack', 32),
      el('div', { className: 'meta' },
        el('a', { href: MODRINTH_PAGE(m.slug), target: '_blank', rel: 'noopener', textContent: m.title }),
        el('div', { className: 'muted small', textContent: [m.versionNumber,
          parent ? `requerido por ${parent.title}` : null,
          m.clientSide === 'required' ? 'los jugadores también lo necesitan' : null].filter(Boolean).join(' · ') })),
      del))
  }
  box.append(mods.length ? list : el('p', { className: 'muted small', textContent: 'Todavía no hay mods.' }))

  // Buscador de Modrinth, filtrado por Forge y la versión de Minecraft
  const installed = new Set(mods.map((m) => m.projectId))
  const q = el('input', { type: 'search', placeholder: 'p. ej: JourneyMap', 'aria-label': `Buscar mods para Forge ${version}` })
  const results = el('ul', { className: 'backups' })
  const search = el('form', { className: 'row' }, el('label', {}, 'Agregar mods', q),
    el('button', { type: 'submit', textContent: 'Buscar', disabled }))
  search.onsubmit = (e) => {
    e.preventDefault()
    results.replaceChildren(el('li', { className: 'muted', textContent: 'Buscando en Modrinth…' }))
    api(`mods/buscar?${new URLSearchParams({ version, q: q.value.trim() })}`).then((data) => {
      results.replaceChildren(...data.results.map((h) => {
        const have = installed.has(h.projectId)
        const add = el('button', { type: 'button', className: 'primary', textContent: have ? 'Agregado' : 'Agregar',
          disabled: have || disabled })
        add.onclick = () => {
          add.disabled = true
          api(`${basePath}/mods`, { method: 'POST', body: JSON.stringify({ projectId: h.projectId }) })
            .then((r) => { toast(`Agregado: ${r.added.join(', ')}`, true); return onChange() })
            .catch((err) => { add.disabled = false; showError(err) })
        }
        return el('li', {},
          h.iconUrl ? el('img', { src: h.iconUrl, width: 32, height: 32, alt: '', className: 'mod-icon' }) : icon('modpack', 32),
          el('div', { className: 'meta' }, el('b', { textContent: h.title }),
            el('div', { className: 'muted small', textContent: h.description })), add)
      }))
      if (!data.results.length) results.append(el('li', { className: 'muted', textContent: 'Sin resultados para esta versión.' }))
    }).catch((err) => { results.replaceChildren(); showError(err) })
  }
  box.append(search, results)
  return box
}
const openMods = new Set()

function modsSection(w) {
  const box = modsEditor({
    key: w.worldId, title: 'Mods', mods: w.mods, version: w.gameVersion, disabled: w.inUse,
    subtitle: w.inUse ? 'Apaga el servidor para cambiar los mods.' : 'Toca para agregar o quitar mods de Modrinth.',
    basePath: `mundos/${w.worldId}`, onChange: loadWorlds,
  })
  const clientMods = w.mods.filter((m) => m.clientSide !== 'unsupported')
  if (clientMods.length) {
    const dl = el('button', { type: 'button', className: 'primary' }, icon('download', 22), 'Descargar modpack')
    dl.onclick = () => downloadFile(`mundos/${w.worldId}/modpack`, packFileName(w.name))
      .then(() => toast(`Descargado. ${MRPACK_HELP}`, true)).catch(showError)
    box.append(el('div', { className: 'notice info' }, icon('players', 28), el('div', { className: 'stack' },
      el('div', { textContent: 'Para entrar, todos los jugadores deben tener los mismos mods y la misma versión ' +
        `(Minecraft ${w.gameVersion} con Forge ${w.forgeVersion}). Descarga el modpack y ábrelo con Modrinth App o Prism Launcher.` }),
      el('div', {}, dl))))
  }
  return box
}

// ---------- modpacks ----------
let modpacksCache = []

// ---------- modpacks con IA ----------
let aiPoll = null
let aiLoaded = false
let aiPrices = {}

async function loadAi(full) {
  const o = await api('modpacks/ia')
  const form = $('ai-form')
  form.hidden = false
  aiPrices = Object.fromEntries(o.sizes.map((s) => [s.size, s.price]))
  if (!aiLoaded) {
    $('ai-help').append(infoButton('Cómo arma el modpack la IA',
      'Solo agrega mods populares (100,000+ descargas) con versión estable para tu versión de Minecraft. ' +
      'Las dependencias se agregan y revisan solas, y no junta mods incompatibles. ' +
      `Se cobra solo si sale bien (mínimo ${o.minMods} mods); si encuentra menos mods de los que pediste, ` +
      'pagas el paquete menor.'))
    $('ai-sizes').replaceChildren(...o.sizes.map((s, i) => el('label', { className: 'pick' },
      el('input', { type: 'radio', name: 'ai-size', value: s.size, checked: i === 0 }),
      icon('modpack', 48), `Hasta ${s.size} mods`, el('span', { className: 'price', textContent: money(s.price) }))))
    $('ai-version').replaceChildren(...o.versions.map((v) => el('option', { value: v, textContent: v })))
    aiLoaded = true
  }
  $('ai-rules').replaceChildren(
    icon('shield', 20),
    ` Protección contra uso indebido: ${o.strikes}/${o.maxStrikes} puntos hoy `,
    infoButton('Protección contra uso indebido',
      `Suma un punto cada intento en el que la IA no encuentra suficientes mods, y cada pedido rechazado ` +
      `por tener groserías, contenido sexual o instrucciones para el agente (no se cobran). ` +
      `Con ${o.maxStrikes} puntos ya no puedes usarla hasta mañana. Los modpacks que salen bien no suman. ` +
      'El contador se reinicia cada día.'))
  const busy = Boolean(o.activeJobId)
  $('ai-submit').disabled = busy || full || o.strikes >= o.maxStrikes
  if (full) $('ai-rules').textContent = 'Ya tienes 5 modpacks: borra uno para crear otro con IA.'
  if (busy && !aiPoll) watchAi(o.activeJobId)
}

function watchAi(jobId) {
  $('ai-progress').hidden = false
  $('ai-submit').disabled = true
  const tick = async () => {
    let job
    try { job = await api(`modpacks/ia/${jobId}`) } catch { return }  // se reintenta en el siguiente tick
    $('ai-progress-title').textContent = job.status === 'PENDING' ? 'En espera…' : `Armando tu modpack · ${job.modCount}/${job.size} mods`
    $('ai-progress-text').textContent = job.message || ''
    if (job.status === 'DONE' || job.status === 'FAILED') {
      clearInterval(aiPoll); aiPoll = null
      $('ai-progress').hidden = true
      if (job.status === 'DONE') {
        toast(`${job.message} Se cobraron ${money(job.charged)}.`, true)
        $('ai-prompt').value = ''
        loadBalance()
      } else {
        toast(job.error || 'No se pudo crear el modpack. No se te cobró nada.')
      }
      loadModpacks()
    }
  }
  aiPoll = setInterval(tick, 2500)
  tick()
}

async function loadModpacks() {
  const data = await api('modpacks')
  modpacksCache = data.modpacks
  if (!$('new-modpack-version').children.length) {
    $('new-modpack-version').replaceChildren(...data.versions.map((v) => el('option', { value: v, textContent: v })))
  }
  const box = $('modpacks')
  box.replaceChildren(...data.modpacks.map((p) => {
    const card = el('article', { className: 'card stack' })
    const rename = el('button', { type: 'button', textContent: 'Renombrar' })
    rename.onclick = async () => {
      const name = await askText({ title: 'Renombrar modpack', icon: 'modpack', label: 'Nuevo nombre',
        value: p.name, placeholder: 'p. ej: Navidad mágica', required: true })
      if (name && name !== p.name) {
        api(`modpacks/${p.modpackId}`, { method: 'PATCH', body: JSON.stringify({ name }) }).then(loadModpacks).catch(showError)
      }
    }
    const dl = el('button', { type: 'button', className: 'primary', disabled: !p.mods.length,
      title: MRPACK_HELP }, icon('download', 22), 'Descargar modpack')
    dl.onclick = () => downloadFile(`modpacks/${p.modpackId}/descargar`, packFileName(p.name))
      .then(() => toast(`Descargado. ${MRPACK_HELP}`, true)).catch(showError)
    const del = el('button', { type: 'button', className: 'danger', textContent: 'Borrar' })
    del.onclick = () => ask({ title: `¿Borrar el modpack "${p.name}"?`, icon: 'modpack', ok: 'Borrar', danger: true,
      text: 'Los mundos creados con él no cambian.' })
      .then((yes) => yes && api(`modpacks/${p.modpackId}`, { method: 'DELETE' }).then(loadModpacks)).catch(showError)
    card.append(
      el('div', { className: 'world-head' }, icon('forge', 48),
        el('div', { className: 'meta' }, el('h3', {}, p.name, p.aiPrompt ? el('span', { className: 'badge ai', textContent: ' IA ' }) : null),
          el('div', { className: 'muted small', textContent: `Forge · Minecraft ${p.gameVersion} · ${p.mods.length} mods` }),
          p.aiPrompt ? el('div', { className: 'muted small', textContent: `Pedido: “${p.aiPrompt}”` }) : null),
        dl, rename, del),
      modsEditor({ key: p.modpackId, title: 'Mods del modpack', mods: p.mods, version: p.gameVersion, disabled: false,
        subtitle: 'Toca para agregar o quitar mods.', basePath: `modpacks/${p.modpackId}`, onChange: loadModpacks }))
    return card
  }))
  if (!data.modpacks.length) {
    box.append(el('div', { className: 'card notice info' }, icon('modpack', 32), el('div', { textContent:
      'Arma un modpack una vez y úsalo al crear mundos con Forge, sin agregar los mods uno por uno.' })))
  }
  $('new-modpack-form').hidden = data.modpacks.length >= data.maxModpacks
  loadAi(data.modpacks.length >= data.maxModpacks)
  // Selector del formulario de nuevo mundo
  const sel = $('new-world-modpack')
  const current = sel.value
  sel.replaceChildren(el('option', { value: '', textContent: 'Sin modpack (agregar mods después)' }),
    ...data.modpacks.map((p) => el('option', { value: p.modpackId, textContent: `${p.name} · ${p.gameVersion} · ${p.mods.length} mods` })))
  sel.value = current
}

// ---------- plantillas de configuración ----------
// Íconos propios para cada opción (tools/build_icons.py)
const OPTION_ICON = {
  motd: 'chat', 'max-players': 'players', 'force-gamemode': 'pin', pvp: 'pvp', 'allow-flight': 'wing',
  'allow-nether': 'flame', 'enable-command-block': 'terminal', 'spawn-protection': 'shield',
  'view-distance': 'telescope', 'simulation-distance': 'gear', 'player-idle-timeout': 'hourglass',
  'online-mode': 'lock', 'white-list': 'scroll', 'enforce-whitelist': 'door', 'generate-structures': 'tower',
  'level-seed': 'seed', 'level-type': 'mountain', ops: 'crown', whitelist: 'scroll',
}
const GROUPS = [
  ['Partida', ['motd', 'max-players', 'pvp', 'allow-flight', 'force-gamemode', 'player-idle-timeout']],
  ['Mundo', ['allow-nether', 'generate-structures', 'level-type', 'level-seed', 'spawn-protection',
    'view-distance', 'simulation-distance', 'enable-command-block']],
  ['Acceso', ['online-mode', 'white-list', 'enforce-whitelist', 'ops', 'whitelist']],
]
// Dificultad: las cuatro de Minecraft + extremo (hardcore = difícil sin reaparecer)
const DIFFICULTIES = [
  ['peaceful', 'Pacífico', 'Sin monstruos'],
  ['easy', 'Fácil', 'Monstruos débiles'],
  ['normal', 'Normal', 'El clásico'],
  ['hard', 'Difícil', 'Más daño y hambre'],
  ['hardcore', 'Extremo', 'Una sola vida'],
]
const GAMEMODES = [
  ['survival', 'Supervivencia', 'survival'],
  ['creative', 'Creativo', 'creative'],
  ['adventure', 'Aventura', 'adventure'],
  ['spectator', 'Espectador', 'spectator'],
]
const CHOICE_LABEL = { normal: 'Normal', flat: 'Plano', large_biomes: 'Biomas grandes', amplified: 'Amplificado' }

async function loadTemplates() {
  const data = await api('plantillas')
  const current = $('srv-template').value
  $('srv-template').replaceChildren(...data.templates.map((tp) => el('option', { value: tp.templateId, textContent: tp.name })))
  if (!data.templates.length) $('srv-template').append(el('option', { value: '', textContent: 'Crea una plantilla primero' }))
  if (current) $('srv-template').value = current

  const box = $('templates')
  const open = new Set([...box.querySelectorAll('details[open]')].map((d) => d.dataset.template))
  box.replaceChildren()
  for (const tp of data.templates) {
    const diff = tp.settings.hardcore ? 'hardcore' : tp.settings.difficulty
    const label = (list, id) => (list.find(([v]) => v === id) || [])[1] || id
    const details = el('details', { open: open.has(tp.templateId), dataset: { template: tp.templateId } },
      el('summary', {}, el('div', { className: 'tpl-head' },
        icon(diff, 44),
        el('div', { className: 'meta' }, el('h3', { textContent: tp.name }),
          el('div', { className: 'muted small',
            textContent: `${label(DIFFICULTIES, diff)} · ${label(GAMEMODES, tp.settings.gamemode)}` })),
        el('span', { className: 'btn', textContent: 'Editar' }))),
      settingsForm(tp, data.schema))
    box.append(el('article', { className: 'card' }, details))
  }
  if (!data.templates.length) {
    box.append(el('div', { className: 'card notice info' }, icon('scroll', 32),
      el('div', { textContent: 'Crea tu primera plantilla: dificultad, modo de juego, lista blanca y más.' })))
  }
  $('new-template-form').hidden = data.templates.length >= data.maxTemplates
}

// Botón ⓘ: muestra la explicación de la opción en un globo (clic o tecla; funciona en celular)
// text puede ser una función, para textos que cambian (precios del almacenamiento)
function infoButton(title, text) {
  const b = el('button', { type: 'button', className: 'info', textContent: 'i' })
  b.setAttribute('aria-label', `Información: ${title}`)
  const body = () => (typeof text === 'function' ? text() : text)
  b.onclick = (e) => {
    e.preventDefault()  // dentro de una tarjeta seleccionable no debe cambiar la selección
    e.stopPropagation()
    b.dataset.pinned = b.dataset.pinned ? '' : '1'
    if (b.dataset.pinned) showTip(b, title, body(), true)
    else hideTip()
  }
  // Con mouse basta pasar el cursor; en celular se toca
  b.onmouseenter = () => showTip(b, title, body(), true)
  b.onmouseleave = () => { if (!b.dataset.pinned) hideTip() }
  return b
}

function showTip(anchor, title, text, force = false) {
  const tip = $('tip')
  if (!force && !tip.hidden && tip.dataset.for === title) { tip.hidden = true; return }
  tip.dataset.for = title
  tip.replaceChildren(el('b', { textContent: title }), el('p', { textContent: text }))
  tip.hidden = false
  const r = anchor.getBoundingClientRect()
  const w = tip.offsetWidth
  const left = Math.min(Math.max(8, r.left + r.width / 2 - w / 2), window.innerWidth - w - 8)
  const below = r.bottom + 8 + tip.offsetHeight < window.innerHeight
  tip.style.left = `${left}px`
  tip.style.top = `${below ? r.bottom + 8 : r.top - tip.offsetHeight - 8}px`
}
const hideTip = () => {
  $('tip').hidden = true
  for (const b of document.querySelectorAll('button.info[data-pinned="1"]')) b.dataset.pinned = ''
}

function pickGroup(name, items, value) {
  const box = el('div', { className: 'picks' })
  for (const [v, label, hint, ico, help] of items) {
    // El radio va primero: una <label> activa su primer control, y si fuera el
    // botón ⓘ, picarle a la tarjeta abriría la ayuda en vez de seleccionarla
    box.append(el('label', { className: 'pick' },
      el('input', { type: 'radio', name, value: v, checked: v === value }),
      help ? infoButton(label, help) : null,
      icon(ico || v, 60), label, hint ? el('small', { textContent: hint }) : null))
  }
  return box
}

// Ejemplos de los campos de texto de las plantillas
const TEXT_EXAMPLE = {
  motd: 'p. ej: Bienvenidos al servidor de la familia',
  'level-seed': 'p. ej: 1234567890 (vacía = aleatoria)',
}

function settingsForm(tp, schema) {
  const spec = Object.fromEntries(schema.map((s) => [s.key, s]))
  const uid = tp.templateId
  const form = el('form', { className: 'stack', style: 'margin-top:16px' })
  const nameInput = el('input', { type: 'text', maxLength: 40, value: tp.name, placeholder: 'p. ej: Supervivencia difícil', required: true })
  form.append(el('label', {}, 'Nombre de la plantilla', nameInput))

  const diffValue = tp.settings.hardcore ? 'hardcore' : tp.settings.difficulty
  const diffHelp = { ...(spec.difficulty?.optionHelp || {}), hardcore: spec.hardcore?.help }
  const modeHelp = spec.gamemode?.optionHelp || {}
  form.append(el('div', { className: 'opt-group' }, el('h4', { textContent: 'Dificultad' }),
    pickGroup(`diff-${uid}`, DIFFICULTIES.map(([v, l, h]) => [v, l, h, v, diffHelp[v]]), diffValue),
    el('p', { className: 'muted small', textContent: 'Extremo solo aplica al crear un mundo nuevo.' })))
  form.append(el('div', { className: 'opt-group' }, el('h4', { textContent: 'Modo de juego' }),
    pickGroup(`mode-${uid}`, GAMEMODES.map(([v, l, i]) => [v, l, '', i, modeHelp[v]]), tp.settings.gamemode)))

  const inputs = {}
  for (const [title, keys] of GROUPS) {
    const grid = el('div', { className: 'opts' })
    for (const key of keys) {
      const s = spec[key]
      if (!s) continue
      const value = tp.settings[key]
      let input
      let wide = false
      if (s.type === 'bool') {
        input = el('input', { type: 'checkbox', checked: value })
      } else if (s.type === 'int') {
        input = el('input', { type: 'number', min: s.min, max: s.max, step: 1, value, placeholder: `p. ej: ${s.default}`, required: true })
      } else if (s.type === 'choice') {
        input = selectOf(s.options.map((o) => [o, CHOICE_LABEL[o] || o]), value)
      } else if (s.type === 'text') {
        input = el('input', { type: 'text', maxLength: s.max, value, placeholder: TEXT_EXAMPLE[key] || `p. ej: ${s.default}` })
        wide = true
      } else if (s.type === 'players') {
        input = el('textarea', { rows: 3, value: value.join('\n'), placeholder: 'p. ej:\nSteve\nAlex\n(un jugador por línea)' })
        wide = true
      }
      inputs[key] = input
      const note = s.newWorld ? 'Solo mundos nuevos' : (s.type === 'int' ? `${s.min} a ${s.max}` : '')
      const control = s.type === 'bool' ? el('label', { className: 'switch' }, input, el('span')) : input
      grid.append(el('div', { className: `opt${wide ? ' wide' : ''}` }, icon(OPTION_ICON[key] || 'gear', 40),
        el('div', { className: 'meta' }, el('span', { className: 'opt-title' }, s.label, s.help ? infoButton(s.label, s.help) : null),
          note ? el('small', { textContent: note }) : null,
          wide ? control : null),
        wide ? null : control))
    }
    form.append(el('div', { className: 'opt-group' }, el('h4', { textContent: title }), grid))
  }
  form.append(el('div', { className: 'notice warn' }, icon('lock', 28), el('div', { textContent:
    'Si desactivas "Verificar cuentas", cualquiera podría entrar con el nombre de otro jugador, incluso de un administrador.' })))

  const read = () => {
    // Solo se manda lo que es distinto del valor por defecto de Minecraft
    const out = {}
    const set = (key, v) => { if (spec[key] && JSON.stringify(v) !== JSON.stringify(spec[key].default)) out[key] = v }
    const diff = form.querySelector(`input[name="diff-${uid}"]:checked`).value
    set('difficulty', diff === 'hardcore' ? 'hard' : diff)
    set('hardcore', diff === 'hardcore')
    set('gamemode', form.querySelector(`input[name="mode-${uid}"]:checked`).value)
    for (const [key, input] of Object.entries(inputs)) {
      const s = spec[key]
      if (s.type === 'bool') set(key, input.checked)
      else if (s.type === 'int') set(key, Number(input.value))
      else if (s.type === 'players') set(key, input.value.split(/[\s,]+/).filter(Boolean))
      else set(key, input.value)
    }
    return out
  }
  const put = (settings) => api(`plantillas/${tp.templateId}`, {
    method: 'PUT', body: JSON.stringify({ name: nameInput.value.trim(), settings }) })
  form.onsubmit = (e) => {
    e.preventDefault()
    put(read()).then((r) => { toast(r.message, true); return loadTemplates() }).catch(showError)
  }
  const reset = el('button', { type: 'button', textContent: 'Valores por defecto' })
  reset.onclick = () => ask({ title: '¿Regresar a los valores por defecto?', icon: 'gear', ok: 'Regresar',
    text: 'Todas las opciones de la plantilla vuelven a los valores por defecto de Minecraft.' })
    .then((yes) => yes && put({}).then(loadTemplates)).catch(showError)
  const del = el('button', { type: 'button', className: 'danger', textContent: 'Borrar plantilla' })
  del.onclick = () => ask({ title: `¿Borrar la plantilla "${tp.name}"?`, icon: 'scroll', ok: 'Borrar', danger: true,
    text: 'No se puede deshacer.' })
    .then((yes) => yes && api(`plantillas/${tp.templateId}`, { method: 'DELETE' }).then(loadTemplates)).catch(showError)
  form.append(el('div', { className: 'row' }, el('button', { type: 'submit', className: 'primary', textContent: 'Guardar plantilla' }), reset, del))
  return form
}

// ---------- recargas ----------
const STATUS_LABEL = { PAID: 'Pagada', PENDING: 'Pendiente', EXPIRED: 'Expirada' }
let historyNextToken = null
let pollTimer = null

async function loadHistory(append = false) {
  const qs = new URLSearchParams({ limit: '10' })
  if (append && historyNextToken) qs.set('nextToken', historyNextToken)
  const { items, nextToken } = await api(`recargas?${qs}`)
  const tbody = $('history').querySelector('tbody')
  if (!append) tbody.replaceChildren()
  for (const r of items) {
    tbody.append(el('tr', {},
      el('td', { textContent: fmtDate(r.createdAt) }),
      el('td', { className: 'num', textContent: money(r.amount) }),
      el('td', {}, el('span', { className: `badge${r.status === 'PAID' ? ' live' : ''}`, textContent: STATUS_LABEL[r.status] || r.status }))))
  }
  historyNextToken = nextToken
  $('btn-more').hidden = !nextToken
  $('history-empty').hidden = tbody.children.length > 0
  $('history').hidden = tbody.children.length === 0
}

const payMethod = () => document.querySelector('input[name=pay-method]:checked')?.value || 'qr'

function updatePayMethod() {
  const phone = payMethod() === 'phone'
  $('phone-field').hidden = !phone
  $('pay-phone').required = phone
  $('btn-recharge').textContent = phone ? 'Enviar cobro a mi celular' : 'Generar QR de pago'
}

// Muestra un cobro pendiente (recién creado, o recuperado al volver a la página)
function showCharge(charge) {
  clearInterval(pollTimer)
  const phone = charge.method === 'phone'
  $('charge').hidden = false
  $('charge-title').textContent = phone ? 'Acepta el cobro en tu celular' : 'Escanea para pagar'
  $('qr-image').hidden = $('qr-help').hidden = phone || !charge.qrImage
  if (!phone && charge.qrImage) {
    $('qr-image').src = charge.qrImage.startsWith('data:') ? charge.qrImage : `data:image/png;base64,${charge.qrImage}`
  }
  $('charge-status').textContent = phone
    ? `Te enviamos un cobro por ${money(charge.amount)} al celular que termina en ${charge.phoneLast4}. ` +
      'Ábrelo en la app de tu banco (CoDi) y acéptalo.'
    : `Paga ${money(charge.amount)}.`
  $('charge-waiting').hidden = false
  $('phone-help').hidden = !phone
  pollTimer = setInterval(() => checkRecharge(charge.rechargeId).catch(showError), 3000)
}

let creatingCharge = false
async function createRecharge(event) {
  event.preventDefault()
  // Un clic a la vez: el botón se bloquea mientras se crea el cobro (el backend además
  // tiene un enfriamiento de 15 s, por si el clic llega por otro lado)
  if (creatingCharge) return
  creatingCharge = true
  $('btn-recharge').disabled = true
  try {
    const body = { amount: Number($('amount').value), method: payMethod() }
    if (body.method === 'phone') body.phoneNumber = $('pay-phone').value
    const charge = await api('recargas', { method: 'POST', body: JSON.stringify(body) })
    loadHistory().catch(showError)  // aparece como "Pendiente"
    showCharge(charge)
  } finally {
    creatingCharge = false
    setTimeout(() => { $('btn-recharge').disabled = false }, 3000)
  }
}

// Al entrar a Saldo: si la recarga más reciente sigue pendiente, se vuelve a mostrar
async function resumePendingCharge() {
  const { items } = await api('recargas?limit=1')
  const last = items[0]
  if (!last || last.status !== 'PENDING' || pollTimer) return
  const r = await api(`recargas/${last.rechargeId}`)
  if (r.status === 'PENDING') showCharge(r)
}

async function checkRecharge(rechargeId) {
  const r = await api(`recargas/${rechargeId}`)
  if (r.status === 'PAID') {
    clearInterval(pollTimer)
    pollTimer = null
    $('qr-image').hidden = $('qr-help').hidden = true
    $('charge-status').textContent = `¡Pago recibido! Se agregaron ${money(r.amount)} a tu saldo.`
    $('charge-waiting').hidden = $('phone-help').hidden = true
    $('balance').textContent = money(r.balance)
    toast('¡Recarga acreditada!', true)
    loadHistory().catch(showError)
  } else if (r.status === 'EXPIRED') {
    clearInterval(pollTimer)
    pollTimer = null
    $('qr-image').hidden = $('qr-help').hidden = true
    $('charge-status').textContent = 'El cobro expiró. Genera uno nuevo.'
    $('charge-waiting').hidden = true
    loadHistory().catch(showError)
  }
}

// ---------- arranque ----------
function render() {
  const token = getIdToken()
  $('signed-in').hidden = !token
  $('signed-out').hidden = !!token
  if (token) $('user-email').textContent = decodeJwt(token).email
}

async function main() {
  try {
    config = await loadConfig()
    await handleCallback()
  } catch (err) {
    showError(err)
  }
  for (const b of document.querySelectorAll('[data-login]')) b.onclick = () => login().catch(showError)
  for (const b of document.querySelectorAll('[data-signup]')) b.onclick = () => login(true).catch(showError)
  $('btn-logout').onclick = logout
  $('btn-storage-terms').onclick = () => $('storage-terms').showModal()
  $('toast-close').onclick = () => { $('toast').hidden = true }
  $('recharge-form').onsubmit = (e) => createRecharge(e).catch(showError)
  for (const r of document.querySelectorAll('input[name=pay-method]')) r.onchange = updatePayMethod
  $('btn-more').onclick = () => loadHistory(true).catch(showError)
  $('srv-start-form').onsubmit = (e) => startServer(e).catch(showError)
  $('btn-stop').onclick = () => stopServer().catch(showError)
  $('btn-cancel').onclick = () => stopServer(true).catch(showError)
  $('btn-copy').onclick = () => navigator.clipboard.writeText($('srv-address').textContent)
    .then(() => toast('Dirección copiada. Pégala en Multijugador → Agregar servidor.', true))
  $('reserve-form').onsubmit = async (e) => {
    e.preventDefault()
    const n = Number($('st-reserve-gb').value)
    const price = (storageState?.priceNextGb ?? storageState?.pricePerGbMonth ?? 2) * n
    if (!await ask({ title: `¿Reservar ${n} GB?`, icon: 'box', ok: 'Reservar',
      text: `Se descuentan ${money(price)} de tu saldo ahora.` })) return
    api('almacenamiento/reservar', { method: 'POST', body: JSON.stringify({ gb: n }) })
      .then((r) => { toast(`Listo: ${n} GB reservados por ${money(r.charged)}.`, true); return Promise.all([loadWorlds(), loadBalance()]) })
      .catch(showError)
  }
  $('renew-form').onsubmit = (e) => {
    e.preventDefault()
    api('almacenamiento/renovacion', { method: 'PUT', body: JSON.stringify({ renewGb: Number($('st-renew-gb').value) }) })
      .then(() => { toast('Renovación actualizada.', true); return loadWorlds() }).catch(showError)
  }
  $('ai-form').onsubmit = async (e) => {
    e.preventDefault()
    const size = Number(document.querySelector('input[name="ai-size"]:checked').value)
    const price = aiPrices[size]
    if (!await ask({ title: `¿Crear un modpack de hasta ${size} mods?`, icon: 'ai', ok: 'Crear con IA',
      text: `Cuesta hasta ${money(price)} y solo se cobra si sale bien. Este proceso puede demorar un tiempo.` })) return
    api('modpacks/ia', { method: 'POST', body: JSON.stringify({
      prompt: $('ai-prompt').value, size, version: $('ai-version').value }) })
      .then((r) => watchAi(r.jobId)).catch(showError)
  }
  $('new-modpack-form').onsubmit = (e) => {
    e.preventDefault()
    api('modpacks', { method: 'POST', body: JSON.stringify({ name: $('new-modpack-name').value.trim(),
      version: $('new-modpack-version').value }) })
      .then(() => { $('new-modpack-name').value = ''; return loadModpacks() }).catch(showError)
  }
  $('new-template-form').onsubmit = (e) => {
    e.preventDefault()
    api('plantillas', { method: 'POST', body: JSON.stringify({ name: $('new-template-name').value.trim(), settings: {} }) })
      .then(() => { $('new-template-name').value = ''; return loadTemplates() }).catch(showError)
  }
  $('new-world-modpack').onchange = () => {
    // Con modpack, la versión es la del modpack
    const pack = modpacksCache.find((p) => p.modpackId === $('new-world-modpack').value)
    if (pack) $('new-world-version').value = pack.gameVersion
    $('new-world-version').disabled = !!pack
  }
  $('new-world-loader').onchange = () => {
    const forge = $('new-world-loader').value === 'forge'
    $('new-world-modpack-wrap').hidden = $('new-world-forge-help').hidden = !forge
    $('new-world-vanilla-help').hidden = forge
    $('new-world-version').disabled = false
    if (forge) {
      $('new-world-modpack').value = ''
      api('mods/versiones').then(({ versions }) => {
        $('new-world-version').replaceChildren(...versions.map((v) => el('option', { value: v, textContent: v })))
      }).catch(showError)
    } else {
      fillNewWorldVersions()
    }
  }
  $('new-world-form').onsubmit = (e) => {
    e.preventDefault()
    const body = { name: $('new-world-name').value, loader: $('new-world-loader').value }
    if (body.loader === 'forge' && $('new-world-modpack').value) body.modpackId = $('new-world-modpack').value
    else body.version = $('new-world-version').value
    api('mundos', { method: 'POST', body: JSON.stringify(body) })
      .then(() => { $('new-world-name').value = ''; return loadWorlds() }).catch(showError)
  }
  $('srv-world').onchange = updateStartForm
  $('btn-discord-code').onclick = () => newDiscordCode().catch(showError)
  $('btn-discord-unlink').onclick = () => unlinkDiscord().catch(showError)

  // Montos permitidos (vienen de cdk.json) y botones rápidos
  const min = config?.minRechargeMxn ?? 10
  const max = config?.maxRechargeMxn ?? 1000
  Object.assign($('amount'), { min, max, value: min })
  $('amount-range').textContent = `De ${money(min)} a ${money(max)}`
  for (const v of [10, 50, 100, 500, 1000].filter((v) => v >= min && v <= max)) {
    const b = el('button', { type: 'button', textContent: money(v) })
    b.onclick = () => { $('amount').value = v }
    $('amount-chips').append(b)
  }

  document.addEventListener('click', (e) => { if (!e.target.closest('#tip')) hideTip() })
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hideTip() })
  window.addEventListener('scroll', hideTip, { passive: true })
  window.addEventListener('hashchange', () => { hideTip(); route() })
  route()
  render()
  if (getIdToken()) {
    loadBalance().catch(showError)
    loadHistory().catch(showError)
    resumePendingCharge().catch(() => {})  // si recargó la página con un cobro sin pagar
    loadServer().catch(showError)
    loadWorlds().catch(showError)
    loadTemplates().catch(showError)
    loadModpacks().catch(showError)
    loadDiscord().catch(showError)
  }
}

main()
