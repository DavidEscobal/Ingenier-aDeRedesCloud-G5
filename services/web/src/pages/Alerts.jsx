// Alertas (observabilidad): las que Prometheus/Alertmanager detectan y entregan al servicio monitoring.
// Solo administrador. Las gráficas detalladas están en Grafana (/grafana/).
import { useCallback, useEffect, useState } from 'react'
import { Api } from '../api.js'
import { usePolling } from '../components.jsx'

const SEVERITY = { critical: ['Crítica', 'bad'], warning: ['Aviso', 'wait'], info: ['Info', 'off'] }
const CATEGORY = { seguridad: 'Seguridad', plataforma: 'Plataforma', capacidad: 'Capacidad' }

function when(iso) {
  if (!iso || iso.startsWith('0001')) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString('es-PE', { dateStyle: 'short', timeStyle: 'medium' })
}

export default function Alerts() {
  const [all, setAll] = useState(false)
  const [alerts, setAlerts] = useState(null)
  const [error, setError] = useState('')
  const load = useCallback(async () => {
    try {
      const data = await Api.alerts(all ? 'all' : 'active')
      setAlerts(data.alerts || [])
      setError('')
    } catch (e) {
      setError(e.status === 503 ? 'El servicio de monitoreo no está disponible.' : e.message)
    }
  }, [all])
  useEffect(() => { load() }, [load])
  usePolling(load, 15000, true)

  const firing = (alerts || []).filter((a) => a.status === 'firing')
  const count = (sev) => firing.filter((a) => a.severity === sev).length

  return (
    <section>
      <div className="page-head">
        <div>
          <h1>Alertas</h1>
          <p className="sub">
            Eventos de riesgo detectados por Prometheus y agrupados por Alertmanager: seguridad (fuerza bruta,
            accesos denegados), plataforma (slices fallidos, servicios caídos) y capacidad (servidores saturados).
            Se actualiza cada 15 s.
          </p>
        </div>
        <a className="button" href="/grafana/" target="_blank" rel="noopener noreferrer">Abrir Grafana</a>
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, marginBottom: 12, alignItems: 'center' }}>
        <span className="badge badge-bad">{count('critical')} críticas</span>
        <span className="badge badge-wait">{count('warning')} avisos</span>
        <label className="small" style={{ marginLeft: 'auto' }}>
          <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> Incluir resueltas
        </label>
      </div>

      {error && <p className="error" role="alert">{error}</p>}
      {!alerts && !error && <p className="muted">Cargando…</p>}
      {alerts && alerts.length === 0 && <p className="muted">Sin alertas {all ? 'registradas' : 'activas'}.</p>}
      {alerts && alerts.length > 0 && (
        <table className="table">
          <thead>
            <tr><th>Severidad</th><th>Categoría</th><th>Alerta</th><th>Detalle</th><th>Desde</th><th>Estado</th></tr>
          </thead>
          <tbody>
            {alerts.map((a) => {
              const [label, tone] = SEVERITY[a.severity] || [a.severity, 'off']
              return (
                <tr key={a.fingerprint}>
                  <td><span className={'badge badge-' + tone}>{label}</span></td>
                  <td>{CATEGORY[a.category] || a.category}</td>
                  <td><strong>{a.alertname}</strong></td>
                  <td>{a.summary}<div className="muted small">{a.description}</div></td>
                  <td className="small">{when(a.starts_at)}</td>
                  <td>{a.status === 'firing'
                    ? <span className="badge badge-bad">Activa</span>
                    : <span className="badge badge-ok" title={'Resuelta: ' + when(a.ends_at)}>Resuelta</span>}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </section>
  )
}
