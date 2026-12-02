// Vista previa del VM Placement (R4): con el monitoreo de este momento, dónde quedaría cada VM y por qué se
// descarta cada servidor. No reserva ni despliega; el despliegue vuelve a planificar con datos frescos.
const PROVIDER = { linux: 'Linux', openstack: 'OpenStack' }
const STATUS = {
  PLAN_FOUND: ['badge-ok', 'Plan encontrado'],
  HEURISTIC_NO_PLAN: ['badge-bad', 'Sin plan'],
  PLANNING_TIMEOUT: ['badge-bad', 'Tiempo agotado'],
  INVALID_OR_ERROR: ['badge-bad', 'Error'],
  UNAVAILABLE: ['badge-off', 'No disponible'],
}

function Bar({ used, total, unit, digits = 0 }) {
  const p = total > 0 ? Math.min(100, Math.round((100 * used) / total)) : 100
  const level = p >= 100 ? 'bad' : p >= 85 ? 'wait' : 'ok'
  const fmt = (x) => (x == null ? '—' : Number(x).toFixed(digits))
  return (
    <div className="meter" title={`${fmt(used)} / ${fmt(total)} ${unit} (${p} %)`}>
      <div className="meter-track"><div className={'meter-fill meter-' + level} style={{ width: p + '%' }} /></div>
      <span className="small">{fmt(used)} / {fmt(total)} {unit}</span>
    </div>
  )
}

function Option({ option, chosen }) {
  const [cls, label] = STATUS[option.status] || ['badge-off', option.status]
  const discarded = Object.fromEntries(option.discarded_hosts.map((d) => [d.host, d.reason]))
  const perHost = {}
  for (const [vm, h] of Object.entries(option.plan)) (perHost[h] ||= []).push(vm)
  return (
    <div className="placement-option">
      <h3>
        {PROVIDER[option.provider] || option.provider} <span className={'badge ' + cls}>{label}</span>
        {chosen && <span className="badge badge-busy">Elegido</span>}
      </h3>
      {option.status === 'PLAN_FOUND' ? (
        <p className="small">
          Servidores usados: <strong>{option.hosts_used.join(', ')}</strong> · servidores vacíos que se abren (Z):
          {' '}<strong>{option.hosts_opened}</strong>{option.elapsed_ms != null && ` · ${option.elapsed_ms} ms`}
        </p>
      ) : <p className="error small">{option.reason}</p>}
      {option.hosts.length > 0 && (
        <table className="table compact">
          <thead><tr><th>Servidor</th><th>CPU real (límite 85 %)</th><th>vCPU</th><th>RAM</th><th>Disco</th><th>Resultado</th></tr></thead>
          <tbody>
            {option.hosts.map((h) => (
              <tr key={h.id}>
                <td><strong>{h.id}</strong><div className="muted small">{h.zone}{h.occupied ? ' · con VMs' : ' · vacío'}</div></td>
                <td>
                  <Bar used={h.cpu_used_cent / 100} total={h.cpu_limit_cent / 100} unit="CPU" digits={2} />
                  {h.cpu_real_estimated && <div className="muted small" title="Sin medición: 100 % por vCPU comprometida">estimada</div>}
                </td>
                <td><Bar used={h.vcpus_used} total={h.vcpus_cap} unit="" /></td>
                <td><Bar used={h.ram_used_mb / 1024} total={h.ram_mb / 1024} unit="GB" digits={1} /></td>
                <td><Bar used={h.disk_used_mb / 1024} total={h.disk_mb / 1024} unit="GB" digits={1} /></td>
                <td className="small">
                  {discarded[h.id] ? <span className="badge badge-bad">Descartado: {discarded[h.id]}</span>
                    : perHost[h.id] ? <strong>{perHost[h.id].join(', ')}</strong>
                      : <span className="muted">no recibe VMs</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}

export default function PlacementPreview({ result }) {
  return (
    <div className="panel placement-preview">
      <h2>Ubicación prevista (VM Placement · BCDP v2)</h2>
      <p className="muted small">
        Calculada con el monitoreo de este momento{result.zone ? `, zona ${result.zone}` : ''}. Las barras son lo que ya
        usa cada servidor, antes de este slice. No reserva recursos: al desplegar se vuelve a planificar, así que si la
        carga cambia (por ejemplo, con stress-ng) el resultado puede variar.
        {result.mode === 'auto' && ' Modo automático: gana el proveedor que abre menos servidores vacíos; luego el que usa menos servidores; en empate, Linux.'}
      </p>
      {result.options.map((o) => <Option key={o.provider} option={o} chosen={result.mode === 'auto' && o.provider === result.provider} />)}
    </div>
  )
}
