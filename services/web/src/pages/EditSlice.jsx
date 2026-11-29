// Editar un slice desplegado (R1B-I-13): agregar o quitar VMs y enlaces, y cambiar reglas de tráfico.
// Trabaja sobre la especificación vigente; el platform-manager aplica solo las diferencias.
import { useEffect, useMemo, useState } from 'react'
import { Api } from '../api.js'
import { TrafficRules } from '../TrafficRules.jsx'

const NAME = /^[a-z][a-z0-9-]{0,31}$/
const CIDR = /^\d{1,3}(\.\d{1,3}){3}(\/\d{1,2})?$/

// Errores que el platform-manager rechazaría: se muestran antes de enviar, junto al botón.
function problems(spec) {
  const out = []
  for (const vm of spec.vms) {
    if (vm.nics.length === 0) out.push(`${vm.name} quedó sin enlaces: conéctala o quítala.`)
    for (const [field, label] of [['inbound_rules', 'entrada'], ['outbound_rules', 'salida']]) {
      (vm[field] || []).forEach((r, i) => {
        if (!CIDR.test((r.cidr || '').trim())) out.push(`Regla de ${label} ${i + 1} de ${vm.name}: falta o es inválido el ${label === 'entrada' ? 'origen' : 'destino'} (CIDR, p. ej. 10.100.10.0/24).`)
      })
    }
  }
  return out
}
const clone = (value) => JSON.parse(JSON.stringify(value))
const members = (spec, net) => spec.vms.filter((vm) => vm.nics.some((nic) => nic.network === net)).map((vm) => vm.name)

function withoutNetworks(spec, names) {
  return {
    ...spec,
    networks: spec.networks.filter((n) => !names.includes(n.name)),
    vms: spec.vms.map((vm) => ({ ...vm, nics: vm.nics.filter((nic) => !names.includes(nic.network)) })),
  }
}

function withLink(spec, a, b, cidr) {
  const used = new Set(spec.networks.map((n) => n.name))
  let i = spec.networks.length + 1
  while (used.has('link' + i)) i += 1
  const name = 'link' + i
  return {
    ...spec,
    networks: [...spec.networks, cidr ? { name, cidr } : { name }],
    vms: spec.vms.map((vm) => ([a, b].includes(vm.name) ? { ...vm, nics: [...vm.nics, { network: name }] } : vm)),
  }
}

function changes(before, after) {
  const names = (list) => new Set(list.map((x) => x.name))
  const [vb, va, nb, na] = [names(before.vms), names(after.vms), names(before.networks), names(after.networks)]
  const rules = after.vms.filter((vm) => {
    const old = before.vms.find((o) => o.name === vm.name)
    return old && JSON.stringify([old.inbound_rules, old.outbound_rules]) !== JSON.stringify([vm.inbound_rules, vm.outbound_rules])
  })
  return [
    ...[...va].filter((n) => !vb.has(n)).map((n) => 'Agregar VM ' + n + (after.vms.find((v) => v.name === n).internet ? ' (con Internet)' : '')),
    ...[...vb].filter((n) => !va.has(n)).map((n) => 'Quitar VM ' + n),
    ...[...na].filter((n) => !nb.has(n)).map((n) => `Agregar enlace ${n} (${members(after, n).join(' – ')})`),
    ...[...nb].filter((n) => !na.has(n)).map((n) => `Quitar enlace ${n} (${members(before, n).join(' – ')})`),
    ...rules.map((vm) => 'Cambiar reglas de ' + vm.name),
  ]
}

export default function EditSlice({ slice, onSaved, onClose }) {
  const original = useMemo(() => clone(slice.spec), [slice.spec])
  const [spec, setSpec] = useState(() => clone(slice.spec))
  const [catalog, setCatalog] = useState(null)
  const [vm, setVm] = useState({ name: '', image: '', size: '', connect: '', internet: false, inbound: [], outbound: [{ protocol: 'all', cidr: '0.0.0.0/0' }] })
  const [link, setLink] = useState({ a: '', b: '', cidr: '' })
  const [rulesOf, setRulesOf] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    // Imágenes: las del catálogo de imágenes (importadas) más las del catálogo de topologías.
    Promise.all([Api.catalog(), Api.images().catch(() => [])]).then(([cat, imported]) => {
      const images = [...new Set([...imported.map((i) => i.name), ...(cat.images || [])])]
      setCatalog({ ...cat, images })
      setVm((v) => ({ ...v, image: images[0] || '', size: cat.sizes?.[0]?.id || '' }))
    }).catch((err) => setError(err.message))
  }, [])

  const pending = changes(original, spec)
  const invalid = problems(spec)
  const closed = spec.vms.filter((v) => !original.vms.some((o) => o.name === v.name) && (v.inbound_rules || []).length === 0)
  const names = spec.vms.map((v) => v.name)

  function removeVm(name) {
    const nets = spec.vms.find((v) => v.name === name).nics.map((n) => n.network)
    const next = { ...spec, vms: spec.vms.filter((v) => v.name !== name) }
    setSpec(withoutNetworks(next, nets.filter((n) => members(next, n).length < 2)))   // enlace sin su otro extremo
  }

  function addVm() {
    setError('')
    if (!NAME.test(vm.name) || names.includes(vm.name)) return setError('Nombre de VM inválido o repetido (minúsculas, números y guiones).')
    if (!vm.connect) return setError('Elige a qué VM se conecta la nueva VM.')
    const size = catalog.sizes.find((s) => s.id === vm.size)
    const added = { name: vm.name, image: vm.image, vcpus: size.vcpus, memory_mb: size.memory_mb, disk_gb: size.disk_gb,
                    nics: [], inbound_rules: vm.inbound, outbound_rules: vm.outbound, ...(vm.internet ? { internet: true } : {}) }
    setSpec(withLink({ ...spec, vms: [...spec.vms, added] }, vm.name, vm.connect))
    setVm({ ...vm, name: '', connect: '', internet: false })
  }

  function addLink() {
    setError('')
    const { a, b, cidr } = link
    if (!a || !b || a === b) return setError('Elige dos VMs distintas para el enlace.')
    if (spec.networks.some((n) => { const m = members(spec, n.name); return m.includes(a) && m.includes(b) })) {
      return setError(`${a} y ${b} ya están enlazadas.`)
    }
    setSpec(withLink(spec, a, b, cidr.trim()))
    setLink({ a: '', b: '', cidr: '' })
  }

  function setRules(name, field, rules) {
    setSpec({ ...spec, vms: spec.vms.map((v) => (v.name === name ? { ...v, [field]: rules } : v)) })
  }

  async function apply() {
    setBusy(true)
    setError('')
    try {
      const clean = { ...spec, vms: spec.vms.map((v) => ({
        ...v,
        ...(v.inbound_rules ? { inbound_rules: v.inbound_rules.map((r) => ({ ...r, cidr: r.cidr.trim() })) } : {}),
        ...(v.outbound_rules ? { outbound_rules: v.outbound_rules.map((r) => ({ ...r, cidr: r.cidr.trim() })) } : {}),
      })) }
      await Api.updateSlice(slice.id, clean)
      onSaved()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const editing = spec.vms.find((v) => v.name === rulesOf)
  return (
    <section className="panel edit-slice">
      <h2>Editar slice desplegado</h2>
      <p className="hint">
        Las VMs existentes conservan su servidor, imagen y capacidad. Las VMs nuevas las ubica el VM Placement.
        Una NIC agregada a una VM que ya existía se configura dentro de la VM (IP o puerto del bridge).
      </p>
      {error && <p className="error" role="alert">{error}</p>}

      <h3>Máquinas virtuales</h3>
      <table className="table compact">
        <thead><tr><th>VM</th><th>Servidor</th><th>Enlaces</th><th></th></tr></thead>
        <tbody>
          {spec.vms.map((v) => (
            <tr key={v.name}>
              <td><strong>{v.name}</strong></td>
              <td>{v.host || <span className="muted">nueva</span>}</td>
              <td className="mono small">{v.nics.map((n) => n.network).join(' · ') || '—'}</td>
              <td className="actions">
                {'inbound_rules' in v && <button className="ghost" type="button" onClick={() => setRulesOf(rulesOf === v.name ? '' : v.name)}>Reglas</button>}
                <button className="ghost" type="button" disabled={spec.vms.length <= 1} onClick={() => removeVm(v.name)}>Quitar</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {editing && (
        <div className="rules-box">
          <h3>Reglas de {editing.name}</h3>
          <p className="hint">Entrada: qué tráfico puede llegar a {editing.name} (para recibir ping, ICMP). Salida: qué puede enviar.</p>
          <TrafficRules direction="inbound" rules={editing.inbound_rules || []} onChange={(r) => setRules(editing.name, 'inbound_rules', r)} />
          <TrafficRules direction="outbound" rules={editing.outbound_rules || []} onChange={(r) => setRules(editing.name, 'outbound_rules', r)} />
        </div>
      )}

      <h3>Enlaces</h3>
      <ul className="plain">
        {spec.networks.map((n) => (
          <li key={n.name}>
            <span className="mono">{n.name}</span> {members(spec, n.name).join(' – ')} {n.cidr ? <span className="muted">({n.cidr})</span> : <span className="muted">(sin IP)</span>}
            {' '}<button className="chip" type="button" onClick={() => setSpec(withoutNetworks(spec, [n.name]))}>Quitar</button>
          </li>
        ))}
      </ul>
      <div className="form-row">
        <label>VM A<select value={link.a} onChange={(e) => setLink({ ...link, a: e.target.value })}>
          <option value="">—</option>{names.map((n) => <option key={n}>{n}</option>)}</select></label>
        <label>VM B<select value={link.b} onChange={(e) => setLink({ ...link, b: e.target.value })}>
          <option value="">—</option>{names.map((n) => <option key={n}>{n}</option>)}</select></label>
        <label>Subred (opcional)<input value={link.cidr} placeholder="sin IP" onChange={(e) => setLink({ ...link, cidr: e.target.value })} /></label>
        <button type="button" onClick={addLink}>Agregar enlace</button>
      </div>

      <h3>Agregar VM</h3>
      {catalog && (
        <>
          <div className="form-row">
            <label>Nombre<input value={vm.name} placeholder="vm4" onChange={(e) => setVm({ ...vm, name: e.target.value })} /></label>
            <label>Imagen<select value={vm.image} onChange={(e) => setVm({ ...vm, image: e.target.value })}>
              {catalog.images.map((i) => <option key={i}>{i}</option>)}</select></label>
            <label>Tamaño<select value={vm.size} onChange={(e) => setVm({ ...vm, size: e.target.value })}>
              {catalog.sizes.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}</select></label>
            <label>Conectar a<select value={vm.connect} onChange={(e) => setVm({ ...vm, connect: e.target.value })}>
              <option value="">—</option>{names.map((n) => <option key={n}>{n}</option>)}</select></label>
          </div>
          <label className="check">
            <input type="checkbox" checked={vm.internet} onChange={(e) => setVm({ ...vm, internet: e.target.checked })} />
            Salida a Internet (NIC extra en la red externa, con DHCP). Solo al crear la VM: no se activa en una VM existente.
          </label>
          {vm.internet && <p className="hint">Para entrar por SSH desde fuera, agrega una regla de entrada TCP 22 con el origen permitido: el historial mostrará la dirección y el puerto.</p>}
          <p className="hint">Reglas de la VM nueva (las de una VM existente se cambian con su botón «Reglas»):</p>
          <TrafficRules direction="inbound" rules={vm.inbound} onChange={(r) => setVm({ ...vm, inbound: r })} />
          <TrafficRules direction="outbound" rules={vm.outbound} onChange={(r) => setVm({ ...vm, outbound: r })} />
          <button type="button" onClick={addVm}>Agregar VM</button>
        </>
      )}

      <h3>Cambios</h3>
      {pending.length === 0 ? <p className="muted">Sin cambios todavía.</p> : <ul>{pending.map((c) => <li key={c}>{c}</li>)}</ul>}
      {closed.map((v) => (
        <p key={v.name} className="notice">{v.name} no tiene reglas de entrada: bloqueará todo lo entrante, incluido el ping. Agrega una regla ICMP si la vas a probar con ping.</p>
      ))}
      {invalid.length > 0 && <ul className="error">{invalid.map((m) => <li key={m}>{m}</li>)}</ul>}
      {error && <p className="error" role="alert">No se aplicó la edición: {error}</p>}
      <div className="dialog-actions">
        <button className="ghost" type="button" onClick={onClose} disabled={busy}>Cancelar</button>
        <button type="button" onClick={apply} disabled={busy || pending.length === 0 || invalid.length > 0}>{busy ? 'Enviando…' : 'Aplicar cambios'}</button>
      </div>
    </section>
  )
}
