// Conversión entre el documento del Topology Manager (schema_version 1) y el lienzo de React Flow.
// - VM  → nodo tipo 'vm'.
// - Segmento 'link' (2 VMs) → arista directa VM–VM.
// - Segmento 'bus' (N VMs)   → nodo tipo 'bus' + una arista por VM miembro.

export const IDENT = /^[a-z][a-z0-9-]{0,31}$/ // nodos y segmentos
export const NAME = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/ // nombre visible: Ex2_G5_test

export function trafficRules(vm) {
  return {
    inbound_rules: vm.inbound_rules ?? [],
    outbound_rules: vm.outbound_rules ?? [{ protocol: 'all', cidr: '0.0.0.0/0' }],
  }
}

export function toFlow(topology) {
  const nodes = topology.nodes.map((n, i) => ({
    id: n.id,
    type: 'vm',
    position: n.position || { x: 80 + (i % 6) * 170, y: 80 + Math.floor(i / 6) * 150 },
    data: { image: n.image, vcpus: n.vcpus, memory_mb: n.memory_mb, disk_gb: n.disk_gb, ovs_bridge: !!n.ovs_bridge, internet: !!n.internet, host: n.host || '', ...trafficRules(n) },
  }))
  const edges = []
  for (const s of topology.segments || []) {
    if (s.kind === 'link') {
      edges.push({ id: s.id, source: s.members[0], target: s.members[1], type: 'straight',
        data: { segment: s.id, addressed: s.addressed !== false },
        ...(s.addressed === false ? { style: { strokeDasharray: '6 4' } } : {}) })
    } else {
      const xs = s.members.map((m) => nodes.find((n) => n.id === m)?.position.x || 0)
      nodes.push({ id: s.id, type: 'bus', position: s.position || { x: xs.reduce((a, b) => a + b, 0) / xs.length, y: 40 },
        data: { addressed: s.addressed !== false, label: s.label } })
      for (const m of s.members) edges.push({ id: `${s.id}:${m}`, source: m, target: s.id, type: 'straight', data: { bus: s.id } })
    }
  }
  return { nodes, edges }
}

// El detalle conserva la pertenencia a redes, pero no las posiciones ni el tipo original de segmento.
export function sliceToFlow(vms) {
  const networks = new Map()
  for (const vm of vms) {
    for (const network of new Set(vm.networks || [])) {
      if (!networks.has(network)) networks.set(network, [])
      networks.get(network).push(vm.name)
    }
  }
  const pairs = new Set()
  const segments = Array.from(networks, ([name, members]) => {
    const pair = JSON.stringify(members)
    const direct = members.length === 2 && !pairs.has(pair)
    if (direct) pairs.add(pair)
    return { id: 'net:' + name, label: name, kind: direct ? 'link' : 'bus', members }
  })
  const graph = toFlow({ nodes: vms.map((vm) => ({ ...vm, id: vm.name })), segments })
  const count = graph.nodes.length
  graph.nodes.forEach((node, i) => {
    const angle = count === 2 ? Math.PI * (i - 1) : 2 * Math.PI * (i - 1) / count - Math.PI / 2
    node.position = { x: Math.round(Math.cos(angle) * Math.max(180, count * 45)),
      y: Math.round(Math.sin(angle) * Math.max(100, count * 27)) }
  })
  return graph
}

export function fromFlow(nodes, edges, name, description = '') {
  const vms = nodes.filter((n) => n.type === 'vm')
  const buses = nodes.filter((n) => n.type === 'bus')
  const isBus = new Set(buses.map((b) => b.id))
  const segments = []
  for (const e of edges) {
    if (isBus.has(e.source) || isBus.has(e.target)) continue
    segments.push({ id: e.data?.segment || e.id, kind: 'link', members: [e.source, e.target],
      ...(e.data?.addressed === false ? { addressed: false } : {}) })
  }
  for (const b of buses) {
    const members = edges.filter((e) => e.source === b.id || e.target === b.id)
      .map((e) => (e.source === b.id ? e.target : e.source))
    segments.push({ id: b.id, kind: 'bus', members, position: round(b.position),
      ...(b.data?.addressed === false ? { addressed: false } : {}) })
  }
  return {
    schema_version: 1,
    name,
    description,
    nodes: vms.map((n) => ({ id: n.id, image: n.data.image, vcpus: n.data.vcpus, memory_mb: n.data.memory_mb,
      disk_gb: n.data.disk_gb, ...trafficRules(n.data), ...(n.data.internet ? { internet: true } : {}),
      ...(n.data.ovs_bridge ? { ovs_bridge: true } : {}),
      ...(n.data.host ? { host: n.data.host } : {}), position: round(n.position) })),
    segments,
  }
}

// Enlaces "flotantes": cada enlace sale del punto del borde que mira hacia el otro nodo (no de un punto fijo).
// box = { x, y, width, height, round }: VM = círculo inscrito arriba (round), bus = rectángulo.
export function borderPoint(box, toward) {
  const cx = box.x + box.width / 2
  const cy = box.y + (box.round ? box.width / 2 : box.height / 2)
  const dx = toward.x - cx
  const dy = toward.y - cy
  if (!dx && !dy) return { x: cx, y: cy }
  if (box.round) {
    const r = box.width / 2
    const d = Math.hypot(dx, dy)
    return { x: cx + (dx / d) * r, y: cy + (dy / d) * r }
  }
  const scale = Math.min(Math.abs((box.width / 2) / (dx || 1e-9)), Math.abs((box.height / 2) / (dy || 1e-9)))
  return { x: cx + dx * scale, y: cy + dy * scale }
}

export function boxCenter(box) {
  return { x: box.x + box.width / 2, y: box.y + (box.round ? box.width / 2 : box.height / 2) }
}

// Extremos del enlace entre dos nodos, de borde a borde.
export function floatingEnds(a, b) {
  return [borderPoint(a, boxCenter(b)), borderPoint(b, boxCenter(a))]
}

// Nombre visible de un enlace: la red del slice (sin el prefijo interno net:) o el id del segmento.
export function linkLabel(edge) {
  if (edge.data?.bus) return ''
  return String(edge.data?.label || edge.data?.segment || edge.id).replace(/^net:/, '')
}

function round(p) {
  return { x: Math.round(p.x), y: Math.round(p.y) }
}

function validIPv4Network(value) {
  const parts = String(value).split('/')
  const bytes = parts[0].split('.')
  if (parts.length > 2 || bytes.length !== 4 || bytes.some(b => !/^(0|[1-9]\d{0,2})$/.test(b) || Number(b) > 255)) return false
  const prefix = parts[1] ?? '32'
  if (!/^(0|[1-9]\d?)$/.test(prefix) || Number(prefix) > 32) return false
  const ip = bytes.reduce((n, b) => n * 256 + Number(b), 0)
  return ip % 2 ** (32 - Number(prefix)) === 0
}

// Comprobaciones locales rápidas; el Topology Manager vuelve a validar todo al guardar o compilar.
export function localProblems(topology) {
  const problems = []
  if (topology.cluster === '') problems.push('Elige el clúster de la topología.')
  if (!NAME.test(topology.name)) problems.push('Nombre: empieza con letra; letras, números, _ o - (máx. 64). Ej.: Ex2_G5_test')
  if (topology.nodes.length === 0) problems.push('Agrega al menos una VM.')
  if (topology.nodes.length > 16) problems.push('Máximo 16 VMs por topología.')
  for (const vm of topology.nodes) {
    for (const [field, rules] of Object.entries(trafficRules(vm))) {
      rules.forEach((rule, i) => {
        const label = `${vm.id}, regla de ${field === 'inbound_rules' ? 'entrada' : 'salida'} ${i + 1}`
        if (!validIPv4Network(rule.cidr)) problems.push(`${label}: indica una IP o una dirección de red IPv4 con su prefijo.`)
        const { port_min: low, port_max: high } = rule
        if ((low != null || high != null) && !(Number.isInteger(low) && Number.isInteger(high) && low >= 1 && low <= high && high <= 65535)) {
          problems.push(`${label}: indica ambos puertos entre 1 y 65535 en orden, o deja ambos vacíos.`)
        }
      })
    }
  }
  for (const s of topology.segments) {
    if (s.kind === 'bus' && s.members.length < 2) problems.push(`El bus ${s.id} necesita al menos 2 VMs conectadas.`)
  }
  const connected = new Set(topology.segments.flatMap((s) => s.members))
  const lonely = topology.nodes.filter((n) => !connected.has(n.id)).map((n) => n.id)
  if (lonely.length) problems.push(`VMs sin conexión (no se pueden desplegar): ${lonely.join(', ')}.`)
  return problems
}

export function freeId(used, base) {
  if (!used.has(base)) return base
  let i = 2
  while (used.has(`${base}-${i}`)) i += 1
  return `${base}-${i}`
}

export function download(topology) {
  const blob = new Blob([JSON.stringify(topology, null, 2) + '\n'], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${topology.name}.topology.json`
  a.click()
  URL.revokeObjectURL(url)
}
