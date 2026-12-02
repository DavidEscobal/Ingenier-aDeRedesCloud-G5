// Auditoría (tipo CloudTrail): quién hizo qué y con qué resultado, desde el registro del IAM. Solo administrador.
import { useCallback, useEffect, useState } from 'react'
import { Api } from '../api.js'
import { formatDate } from '../components.jsx'

const OUTCOME = { allowed: ['Permitido', 'ok'], denied: ['Denegado', 'bad'], rate_limited: ['Bloqueado (límite)', 'bad'] }
const PAGE = 100

export default function Audit() {
  const [rows, setRows] = useState(null)
  const [users, setUsers] = useState({})
  const [offset, setOffset] = useState(0)
  const [only, setOnly] = useState('todos')
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    try {
      setRows(await Api.audit(PAGE, offset))
      setError('')
    } catch (e) {
      setError(e.message)
    }
  }, [offset])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    Api.users().then((list) => setUsers(Object.fromEntries(list.map((u) => [u.id, u.username])))).catch(() => {})
  }, [])

  const shown = (rows || []).filter((r) => only === 'todos' || (only === 'rechazos' ? r.outcome !== 'allowed'
    : r.action === 'login'))

  return (
    <section>
      <div className="page-head">
        <div>
          <h1>Auditoría</h1>
          <p className="sub">
            Registro del IAM: inicios de sesión, autorizaciones y operaciones de administración, con su resultado.
            Los rechazos repetidos generan alertas de seguridad.
          </p>
        </div>
        <button className="ghost" onClick={load}>Actualizar</button>
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, marginBottom: 12, alignItems: 'center' }}>
        <label className="small">Mostrar{' '}
          <select value={only} onChange={(e) => setOnly(e.target.value)}>
            <option value="todos">Todo</option>
            <option value="rechazos">Solo rechazos</option>
            <option value="login">Solo inicios de sesión</option>
          </select>
        </label>
        <span style={{ marginLeft: 'auto' }} />
        <button className="ghost" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
          Más recientes
        </button>
        <button className="ghost" disabled={!rows || rows.length < PAGE} onClick={() => setOffset(offset + PAGE)}>
          Anteriores
        </button>
      </div>

      {error && <p className="error" role="alert">{error}</p>}
      {!rows && !error && <p className="muted">Cargando…</p>}
      {rows && shown.length === 0 && <p className="muted">Sin registros.</p>}
      {shown.length > 0 && (
        <table className="table compact">
          <thead><tr><th>Fecha</th><th>Usuario</th><th>Acción</th><th>Recurso</th><th>Resultado</th></tr></thead>
          <tbody>
            {shown.map((r) => {
              const [label, tone] = OUTCOME[r.outcome] || [r.outcome, 'off']
              return (
                <tr key={r.id}>
                  <td className="small">{formatDate(r.at)}</td>
                  <td>{r.actor_id ? (users[r.actor_id] || <span className="muted small">{r.actor_id}</span>)
                    : <span className="muted">anónimo</span>}</td>
                  <td><code>{r.action}</code></td>
                  <td className="small">{r.resource_id || '—'}</td>
                  <td><span className={'badge badge-' + tone}>{label}</span></td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </section>
  )
}
