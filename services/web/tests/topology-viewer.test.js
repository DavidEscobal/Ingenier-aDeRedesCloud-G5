import assert from 'node:assert/strict'
import test from 'node:test'
import { floatingEnds, fromFlow, linkLabel, sliceToFlow, toFlow } from '../src/topology.js'

test('las reglas de cada VM sobreviven al editor, incluido bloquear toda la salida', () => {
  const inbound_rules = [{ protocol: 'tcp', cidr: '192.0.2.1/32', port_min: 22, port_max: 22 }]
  const graph = toFlow({ nodes: [{ id: 'a', inbound_rules, outbound_rules: [] }, { id: 'b' }] })
  const [a, b] = fromFlow(graph.nodes, graph.edges, 'reglas').nodes
  assert.deepEqual(a.inbound_rules, inbound_rules)
  assert.deepEqual(a.outbound_rules, [])
  assert.deepEqual(b.inbound_rules, [])
  assert.deepEqual(b.outbound_rules, [{ protocol: 'all', cidr: '0.0.0.0/0' }])
})

test('el detalle conserva las VMs aisladas, recursos y enlaces compartidos por dos VMs', () => {
  const { nodes, edges } = sliceToFlow([
    { name: 'n1', host: 'worker1', disk_gb: 2.5, networks: ['a', 'a'] },
    { name: 'n2', networks: ['a', 'b'] }, { name: 'n3', networks: ['b'] }, { name: 'aislada' },
  ])
  assert.equal(nodes.length, 4)
  assert.equal(nodes[0].data.host, 'worker1')
  assert.equal(nodes[0].data.disk_gb, 2.5)
  assert.deepEqual(edges.map(({ source, target }) => [source, target]), [['n1', 'n2'], ['n2', 'n3']])
})

test('una red de uno o varios miembros tiene identidad propia aunque coincida con una VM', () => {
  const { nodes, edges } = sliceToFlow([
    { name: 'n1', networks: ['n1', 'solo'] }, { name: 'n2', networks: ['n1'] }, { name: 'n3', networks: ['n1'] },
  ])
  assert.deepEqual(nodes.filter((n) => n.type === 'bus').map((n) => n.data.label), ['n1', 'solo'])
  assert.equal(new Set(nodes.map((n) => n.id)).size, nodes.length)
  assert.deepEqual(edges.map((e) => e.target), ['net:n1', 'net:n1', 'net:n1', 'net:solo'])
})

test('dos VMs conectadas por dos redes conservan ambos caminos', () => {
  const { nodes, edges } = sliceToFlow(['a', 'b'].map((name) => ({ name, networks: ['x', 'y'] })))
  assert.equal(nodes.length, 3)
  assert.deepEqual(edges.map((e) => [e.source, e.target]), [['a', 'b'], ['a', 'net:y'], ['b', 'net:y']])
})

test('la vista previa conserva posiciones, bus de dos miembros y enlace sin IP del editor', () => {
  const position = { x: 0, y: 100 }
  const { nodes, edges } = toFlow({
    nodes: [{ id: 'a', position }, { id: 'b' }],
    segments: [{ id: 'lan', kind: 'bus', members: ['a', 'b'], position },
      { id: 'l2', kind: 'link', members: ['a', 'b'], addressed: false }],
  })
  assert.deepEqual(nodes[0].position, position)
  assert.deepEqual(nodes[2].position, position)
  assert.equal(nodes[2].type, 'bus')
  assert.ok(edges.find((e) => e.id === 'l2').style.strokeDasharray)
})

test('los enlaces van de borde a borde: círculo de la VM y rectángulo del bus', () => {
  const vm = (x, y) => ({ x, y, width: 60, height: 80, round: true })   // el círculo es el cuadrado superior 60x60
  const [p, q] = floatingEnds(vm(0, 0), vm(200, 0))
  assert.deepEqual([p, q], [{ x: 60, y: 30 }, { x: 200, y: 30 }])
  const [d1] = floatingEnds(vm(0, 0), vm(100, 100))
  assert.ok(Math.abs(Math.hypot(d1.x - 30, d1.y - 30) - 30) < 1e-9, 'sobre la circunferencia')
  const bus = { x: 0, y: 200, width: 220, height: 30, round: false }
  const [top] = floatingEnds(bus, vm(150, 0))                            // centro de la VM: (180, 30)
  assert.ok(Math.abs(top.x - (110 + 70 * 15 / 185)) < 1e-9 && Math.abs(top.y - 200) < 1e-9, JSON.stringify(top))
})

test('el nombre del enlace es la red del slice o el segmento; los miembros de un bus no llevan nombre', () => {
  assert.equal(linkLabel({ id: 'net:l12', data: { segment: 'net:l12' } }), 'l12')
  assert.equal(linkLabel({ id: 'n1-n2', data: { segment: 'n1-n2' } }), 'n1-n2')
  assert.equal(linkLabel({ id: 'lan:a', data: { bus: 'lan' } }), '')
})
