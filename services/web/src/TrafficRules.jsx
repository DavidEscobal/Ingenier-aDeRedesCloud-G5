export function TrafficRules({ direction, rules, onChange }) {
  const inbound = direction === 'inbound'
  function update(index, changes) {
    onChange(rules.map((rule, i) => {
      if (i !== index) return rule
      const next = { ...rule, ...changes }
      if (!['tcp', 'udp'].includes(next.protocol)) {
        delete next.port_min
        delete next.port_max
      }
      return next
    }))
  }
  return (
    <fieldset className="traffic-rules">
      <legend>{inbound ? 'Reglas de entrada (Inbound rules)' : 'Reglas de salida (Outbound rules)'}</legend>
      {rules.length === 0 && <p className="hint">Se bloquean las conexiones IPv4 nuevas de {inbound ? 'entrada' : 'salida'}.</p>}
      {rules.map((rule, i) => (
        <div className="traffic-rule" key={i}>
          <label>Protocolo
            <select value={rule.protocol} onChange={e => update(i, { protocol: e.target.value })}>
              <option value="all">Todo IPv4</option><option value="tcp">TCP</option>
              <option value="udp">UDP</option><option value="icmp">ICMP</option>
            </select>
          </label>
          <label>{inbound ? 'Origen' : 'Destino'} (CIDR IPv4)
            <input value={rule.cidr} onChange={e => update(i, { cidr: e.target.value })} placeholder="192.168.1.0/24" />
          </label>
          {['tcp', 'udp'].includes(rule.protocol) && <>
            <span className="hint">Puertos de destino · vacíos para permitir todos</span>
            <div className="rule-ports">
              {['port_min', 'port_max'].map((field, n) => (
                <label key={field}>{n ? 'Hasta' : 'Desde'}
                  <input type="number" min="1" max="65535" value={rule[field] ?? ''} onChange={e =>
                    update(i, { [field]: e.target.value === '' ? undefined : Number(e.target.value) })} />
                </label>
              ))}
            </div>
          </>}
          <button className="chip" type="button" onClick={() => onChange(rules.filter((_, j) => i !== j))}>Quitar regla</button>
        </div>
      ))}
      <button className="chip" type="button" disabled={rules.length >= 32}
        onClick={() => onChange([...rules, { protocol: 'tcp', port_min: 22, port_max: 22, cidr: '' }])}>
        Agregar regla de {inbound ? 'entrada' : 'salida'}
      </button>
    </fieldset>
  )
}
