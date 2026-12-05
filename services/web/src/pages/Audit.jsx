// Auditoría (tipo CloudTrail): quién hizo qué y con qué resultado, desde el registro del IAM. Solo administrador.
// Cada evento crudo (acción + recurso) se traduce a una frase; los ids se resuelven a nombres de usuario y de slice.
// La clave técnica original queda en el tooltip de cada fila.
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Api } from '../api.js'

const PAGE = 200
const OUTCOME = { allowed: ['Permitido', 'ok'], denied: ['Denegado', 'bad'], rate_limited: ['Bloqueado', 'bad'] }
const KINDS = { sesion: 'Sesiones', slices: 'Slices y consolas', usuarios: 'Usuarios y cursos', sistema: 'Sistema' }
// Lecturas automáticas que la web hace al navegar: ocultas por defecto para que se vea lo importante.
const TECHNICAL = new Set(['identity.read', 'users.list', 'courses.list', 'membership.read', 'audit.read',
  'resources.list_metadata', 'course.students', 'platform.read', 'template.read', 'resource.register_metadata',
  'resource.register_slice', 'resource.retire_slice', 'slice.read', 'slice.metrics'])
// Rutas que aparecen en los rechazos sin sesión válida («GET /v1/iam/audit»).
const ROUTES = [
  [/^\/v1\/auth\/me$/, 'consultar su perfil'], [/^\/v1\/auth\/logout$/, 'cerrar sesión'],
  [/^\/v1\/auth\/password$/, 'cambiar su contraseña'], [/^\/v1\/iam\/audit$/, 'ver la auditoría'],
  [/^\/v1\/iam\/users/, 'gestionar usuarios'], [/^\/v1\/iam\/courses/, 'gestionar cursos'],
  [/^\/v1\/iam\/authorize$/, 'operar la plataforma (slices, consolas…)'], [/^\/v1\/iam\/resources/, 'ver recursos'],
]
const SLICE_VERBS = {
  'slice.create': 'crear un slice', 'slice.read': 'ver el slice', 'slice.metrics': 'ver las métricas del slice',
  'slice.update': 'modificar el slice', 'slice.delete': 'borrar el slice', 'slice.start': 'encender el slice',
  'slice.stop': 'apagar el slice', 'slice.assign': 'asignar alumnos al slice', 'template.read': 'ver plantillas',
  'template.write': 'guardar una plantilla', 'image.manage': 'gestionar imágenes',
  'infrastructure.manage': 'gestionar la infraestructura', 'platform.read': 'ver el estado de la plataforma',
}

function dayLabel(seconds) {
  const d = new Date(seconds * 1000)
  const today = new Date(); today.setHours(0, 0, 0, 0)
  const diff = Math.round((today - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000)
  const date = d.toLocaleDateString('es-PE', { weekday: 'long', day: 'numeric', month: 'long' })
  return diff === 0 ? 'Hoy · ' + date : diff === 1 ? 'Ayer · ' + date : date[0].toUpperCase() + date.slice(1)
}
const time = (s) => new Date(s * 1000).toLocaleTimeString('es-PE', { hour: '2-digit', minute: '2-digit' })

// Traduce un evento a { text, kind }. names: { user(id), slice(id), vm(resourceId) }.
function describe(r, names) {
  const res = r.resource_id || ''
  const [left, right] = res.split(':')
  const verb = SLICE_VERBS[r.action]
  switch (r.action) {
    case 'login':
      if (r.outcome === 'allowed') return { text: 'Inició sesión', kind: 'sesion' }
      if (r.outcome === 'rate_limited') return { text: 'Bloqueado 1 min por demasiados intentos de inicio de sesión', kind: 'sesion' }
      return { text: r.actor_id ? 'Intento de inicio de sesión fallido (contraseña incorrecta o cuenta desactivada)'
        : 'Intento de inicio de sesión con un usuario que no existe', kind: 'sesion' }
    case 'logout': return { text: 'Cerró sesión', kind: 'sesion' }
    case 'session.expired':
      return { text: `Su sesión había vencido (dura 15 min) al ${routeText(res)}; debe volver a entrar`, kind: 'sesion' }
    case 'session.closed':
      return { text: `Usó una sesión ya cerrada (salida o contraseña restablecida) al ${routeText(res)}`, kind: 'sesion' }
    case 'identity.read': return { text: 'Consultó su perfil', kind: 'sesion' }
    case 'password.change': return { text: 'Cambió su contraseña', kind: 'sesion' }
    case 'password.reset': return { text: `Restableció la contraseña de ${names.user(res)}`, kind: 'usuarios' }
    case 'users.list': return { text: 'Consultó la lista de usuarios', kind: 'usuarios' }
    case 'user.create': return { text: `Creó al usuario ${names.user(res)}`, kind: 'usuarios' }
    case 'user.update': return { text: `Modificó al usuario ${names.user(res)}`, kind: 'usuarios' }
    case 'courses.list': return { text: 'Consultó los cursos', kind: 'usuarios' }
    case 'course.create': return { text: `Creó el curso ${res}`, kind: 'usuarios' }
    case 'course.students': return { text: `Consultó los alumnos del curso ${res}`, kind: 'usuarios' }
    case 'membership.set': return { text: `Inscribió a ${names.user(right)} en el curso ${left}`, kind: 'usuarios' }
    case 'membership.remove': return { text: `Retiró a ${names.user(right)} del curso ${left}`, kind: 'usuarios' }
    case 'membership.read': return { text: `Consultó la inscripción de ${names.user(right)} en ${left}`, kind: 'usuarios' }
    case 'assignment.set': return { text: `Asignó ${names.vm(left)} a ${names.user(right)}`, kind: 'slices' }
    case 'assignment.remove': return { text: `Quitó ${names.vm(left)} a ${names.user(right)}`, kind: 'slices' }
    case 'audit.read': return { text: 'Consultó la auditoría', kind: 'sistema' }
    case 'resources.list_metadata': return { text: 'Consultó los recursos visibles', kind: 'sistema' }
    case 'resource.register_metadata': return { text: `Registró el recurso ${names.vm(res)}`, kind: 'sistema' }
    case 'resource.register_slice': return { text: `Registró el slice ${names.slice(res)} en el IAM`, kind: 'sistema' }
    case 'resource.retire_slice': return { text: `Retiró el slice ${names.slice(res)} del IAM`, kind: 'sistema' }
    case 'bootstrap': return { text: 'Creó el administrador inicial', kind: 'sistema' }
    case 'vm.console': return { text: `Pidió abrir la consola de ${names.vm(res)}`, kind: 'slices' }
    default:
      if (verb) {   // decisión de la política (POST /v1/iam/authorize): se pidió permiso para una operación
        const target = r.action === 'slice.create' ? (res ? ' en el curso ' + res : '')
          : r.action.startsWith('slice.') && res ? ' ' + names.slice(res) : ''
        return { text: 'Pidió ' + verb + target, kind: r.action.startsWith('slice.') ? 'slices' : 'sistema' }
      }
      if (/^[A-Z]+ \//.test(r.action)) {   // rechazo antes de entrar a la operación: sin sesión válida o sin rol
        const what = routeText(r.action)
        return { text: r.actor_id ? `Intentó ${what} sin permiso` : `Intentó ${what} sin sesión válida`, kind: 'sesion' }
      }
      return { text: r.action + (res ? ' · ' + res : ''), kind: 'sistema' }
  }
}

function routeText(raw) {
  const path = (raw || '').split(' ')[1] || raw || ''
  const hit = ROUTES.find(([re]) => re.test(path))
  return hit ? hit[1] : 'usar ' + (path || 'la plataforma')
}

export default function Audit() {
  const [rows, setRows] = useState(null)
  const [more, setMore] = useState(false)
  const [users, setUsers] = useState({})
  const [slices, setSlices] = useState({})
  const [error, setError] = useState('')
  const [who, setWho] = useState('')
  const [kind, setKind] = useState('')
  const [result, setResult] = useState('')
  const [text, setText] = useState('')
  const [technical, setTechnical] = useState(false)

  const load = useCallback(async (offset = 0) => {
    try {
      const page = await Api.audit(PAGE, offset)
      setRows((old) => (offset ? [...(old || []), ...page] : page))
      setMore(page.length === PAGE)
      setError('')
    } catch (e) {
      setError(e.message)
    }
  }, [])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    Api.users().then((list) => setUsers(Object.fromEntries(list.map((u) => [u.id, u])))).catch(() => {})
    Api.slices().then((list) => setSlices(Object.fromEntries(list.map((s) => [s.id, s.name])))).catch(() => {})
  }, [])

  const names = useMemo(() => {
    const user = (id) => (users[id] ? users[id].display_name || users[id].username : 'un usuario borrado')
    const slice = (id) => (slices[id] ? `«${slices[id]}»` : id ? `«${id.slice(0, 8)}» (ya borrado)` : '')
    const vm = (id) => {   // recursos VM del IAM: «<uuid del slice>-<vm>»; los slices son el uuid solo
      if (!id) return 'un recurso'
      if (id.length > 37 && id[36] === '-') return `${id.slice(37)} del slice ${slice(id.slice(0, 36))}`
      return 'el slice ' + slice(id)
    }
    return { user, slice, vm }
  }, [users, slices])

  const actorOf = (r) => {
    if (r.actor_id?.startsWith('service:')) return { name: 'Sistema', detail: r.actor_id.slice(8), key: 'service' }
    if (r.actor_id) {
      const u = users[r.actor_id]
      return u ? { name: u.display_name || u.username, detail: u.username + ' · ' + u.role, key: r.actor_id }
        : { name: 'Usuario borrado', detail: r.actor_id.slice(0, 8), key: r.actor_id }
    }
    if (r.action === 'login' && r.resource_id) return { name: `«${r.resource_id}»`, detail: 'usuario inexistente', key: '-' }
    return { name: 'Sin identificar', detail: 'sin sesión válida', key: '-' }
  }

  // Filtra, agrupa por día y junta repeticiones seguidas (mismo actor, acción, recurso y resultado) en «×N».
  const { days, people, hidden } = useMemo(() => {
    const people = new Map()
    const days = []
    let hidden = 0
    const q = text.trim().toLowerCase()
    for (const r of rows || []) {
      const actor = actorOf(r)
      people.set(actor.key, actor.key === '-' ? 'Sin identificar / usuario inexistente' : actor.name)
      const d = describe(r, names)
      if (!technical && TECHNICAL.has(r.action) && r.outcome === 'allowed') { hidden++; continue }
      if (who !== '' && actor.key !== who) continue
      if (kind && d.kind !== kind) continue
      if (result && (result === 'allowed') !== (r.outcome === 'allowed')) continue
      if (q && !(d.text + ' ' + actor.name + ' ' + actor.detail + ' ' + r.action).toLowerCase().includes(q)) continue
      const label = dayLabel(r.at)
      let day = days[days.length - 1]
      if (!day || day.label !== label) days.push(day = { label, items: [] })
      const last = day.items[day.items.length - 1]
      const same = last && last.r.actor_id === r.actor_id && last.r.action === r.action
        && last.r.resource_id === r.resource_id && last.r.outcome === r.outcome
      if (same) { last.count++; last.first = r.at; last.ids.push(r.id) } else {
        day.items.push({ r, d, actor, count: 1, first: r.at, ids: [r.id] })
      }
    }
    return { days, people: [...people.entries()].sort((a, b) => a[1].localeCompare(b[1])), hidden }
  }, [rows, names, technical, who, kind, result, text, users])

  const clear = () => { setWho(''); setKind(''); setResult(''); setText('') }
  const filtered = who !== '' || kind || result || text

  return (
    <section>
      <div className="page-head">
        <div>
          <h1>Auditoría</h1>
          <p className="sub">
            Quién hizo qué en la plataforma, del más reciente al más antiguo. Los rechazos se marcan en rojo y,
            si se repiten, generan alertas de seguridad. Pase el ratón sobre una fila para ver el registro técnico.
          </p>
        </div>
        <button className="ghost" onClick={() => load(0)}>Actualizar</button>
      </div>

      <div className="audit-filters">
        <label className="small">Usuario
          <select value={who} onChange={(e) => setWho(e.target.value)}>
            <option value="">Todos</option>
            {people.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
          </select>
        </label>
        <label className="small">Tipo
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">Todos</option>
            {Object.entries(KINDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <label className="small">Resultado
          <select value={result} onChange={(e) => setResult(e.target.value)}>
            <option value="">Todos</option>
            <option value="allowed">Permitidos</option>
            <option value="rejected">Rechazados o bloqueados</option>
          </select>
        </label>
        <label className="small">Buscar
          <input type="search" value={text} placeholder="slice, usuario, consola…" onChange={(e) => setText(e.target.value)} />
        </label>
        <label className="small audit-check">
          <input type="checkbox" checked={technical} onChange={(e) => setTechnical(e.target.checked)} />
          Mostrar consultas automáticas{hidden > 0 && !technical ? ` (${hidden} ocultas)` : ''}
        </label>
        {filtered && <button className="ghost" onClick={clear}>Quitar filtros</button>}
      </div>

      {error && <p className="error" role="alert">{error}</p>}
      {!rows && !error && <p className="muted">Cargando…</p>}
      {rows && days.length === 0 && <p className="muted">No hay eventos con estos filtros.</p>}
      {days.length > 0 && (
        <table className="table compact audit-table">
          <thead><tr><th>Hora</th><th>Quién</th><th>Qué pasó</th><th>Resultado</th></tr></thead>
          {days.map((day) => (
            <tbody key={day.label}>
              <tr className="audit-day"><td colSpan={4}>{day.label}</td></tr>
              {day.items.map(({ r, d, actor, count, first, ids }) => {
                const [label, tone] = OUTCOME[r.outcome] || [r.outcome, 'off']
                const span = count > 1 && time(first) !== time(r.at) ? time(first) + '–' + time(r.at) : time(r.at)
                return (
                  <tr key={r.id} className={r.outcome === 'allowed' ? '' : 'audit-denied'}
                    title={`${r.action}${r.resource_id ? ' · ' + r.resource_id : ''} · evento #${ids.join(', #')}`}>
                    <td className="small nowrap">{span}</td>
                    <td><div>{actor.name}</div><div className="muted small">{actor.detail}</div></td>
                    <td>{d.text}{count > 1 && <span className="audit-count">×{count}</span>}
                      <div className="muted small">{KINDS[d.kind]}</div></td>
                    <td><span className={'badge badge-' + tone}>{label}</span></td>
                  </tr>
                )
              })}
            </tbody>
          ))}
        </table>
      )}
      {more && <p><button className="ghost" onClick={() => load(rows.length)}>Cargar eventos más antiguos</button></p>}
    </section>
  )
}
