import { createContext, useContext, useMemo, useState } from 'react'
import {
  Background, BaseEdge, ConnectionMode, Controls, EdgeLabelRenderer, Handle, MiniMap, Position, ReactFlow,
  useInternalNode,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { floatingEnds, linkLabel } from './topology.js'

// Nodo enfocado (cursor encima o seleccionado) y enlace bajo el cursor: resaltan sus enlaces y atenúan el resto.
const Focus = createContext({ node: null, neighbors: null, edge: null })

function Ports({ isConnectable }) {
  // Editor: puntos para dibujar enlaces arriba y abajo. Vista: un punto oculto (el enlace se dibuja de borde a borde).
  if (!isConnectable) return <Handle type="source" position={Position.Top} className="port-hidden" isConnectable={false} />
  return [Position.Top, Position.Bottom].map((position) => (
    <Handle key={position} type="source" position={position} isConnectable />
  ))
}

function dimmed(focus, id) {
  return focus.node && focus.node !== id && !focus.neighbors.has(id)
}

function VmNode({ id, data, selected, isConnectable }) {
  const focus = useContext(Focus)
  const details = [
    data.image,
    data.vcpus != null && `${data.vcpus} vCPU`,
    data.memory_mb != null && `${data.memory_mb} MB`,
    data.disk_gb != null && `${data.disk_gb} GB`,
    data.host,
  ].filter(Boolean)
  return (
    <div className={'vm-node' + (selected ? ' selected' : '') + (dimmed(focus, id) ? ' dim' : '')
                    + (focus.node === id ? ' focus' : '')}>
      <Ports isConnectable={isConnectable} />
      <div className="vm-circle" title={[id, ...details].join(' · ')}>
        <span className="vm-name">{id}</span>
      </div>
      {(data.ovs_bridge || data.internet) && (
        <div className="vm-tags">
          {data.ovs_bridge && <span className="vm-tag tag-ovs" title="Switch OVS">OVS</span>}
          {data.internet && <span className="vm-tag tag-inet" title="Salida a Internet">Internet</span>}
        </div>
      )}
      <div className="vm-card" role="tooltip">
        <strong>{id}</strong>
        {details.map((d) => <span key={d}>{d}</span>)}
      </div>
    </div>
  )
}

function BusNode({ id, data, selected, isConnectable }) {
  const focus = useContext(Focus)
  return (
    <div className={'bus-node' + (selected ? ' selected' : '') + (dimmed(focus, id) ? ' dim' : '')}>
      <Ports isConnectable={isConnectable} />
      <span>bus · {data.label || id}</span>
    </div>
  )
}

function box(node) {
  return {
    x: node.internals.positionAbsolute.x, y: node.internals.positionAbsolute.y,
    width: node.measured?.width || 0, height: node.measured?.height || 0, round: node.type === 'vm',
  }
}

// Enlace de borde a borde, con su nombre visible cuando está resaltado, seleccionado o bajo el cursor.
function FloatingEdge({ id, source, target, data, selected, style, markerEnd }) {
  const focus = useContext(Focus)
  const a = useInternalNode(source)
  const b = useInternalNode(target)
  if (!a?.measured?.width || !b?.measured?.width) return null
  const [p, q] = floatingEnds(box(a), box(b))
  const lit = focus.edge === id || (focus.node && (focus.node === source || focus.node === target))
  const faded = !lit && (focus.node || focus.edge)
  const label = linkLabel({ id, data })
  const path = `M ${p.x},${p.y} L ${q.x},${q.y}`
  return (
    <>
      <BaseEdge id={id} path={path} markerEnd={markerEnd} interactionWidth={16}
                className={(lit ? 'edge-lit' : '') + (faded ? ' edge-faded' : '')} style={style} />
      {label && (lit || selected) && (
        <EdgeLabelRenderer>
          <div className={'edge-label' + (selected ? ' selected' : '')}
               style={{ transform: `translate(-50%, -50%) translate(${(p.x + q.x) / 2}px, ${(p.y + q.y) / 2}px)` }}>
            {label}{data?.addressed === false ? ' · sin IP' : ''}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  )
}

const NODE_TYPES = { vm: VmNode, bus: BusNode }
// Los enlaces guardados son de tipo 'straight': se dibujan con el enlace flotante.
const EDGE_TYPES = { straight: FloatingEdge, floating: FloatingEdge }

export function TopologyCanvas({ nodes, edges, ...props }) {
  const [hoverNode, setHoverNode] = useState(null)
  const [hoverEdge, setHoverEdge] = useState(null)
  const selectedNode = nodes.find((n) => n.selected)?.id || null
  const node = hoverNode || selectedNode
  const focus = useMemo(() => {
    const neighbors = new Set()
    if (node) {
      for (const e of edges) {
        if (e.source === node) neighbors.add(e.target)
        if (e.target === node) neighbors.add(e.source)
      }
    }
    return { node, neighbors, edge: hoverEdge }
  }, [node, hoverEdge, edges])
  return (
    <Focus.Provider value={focus}>
      <ReactFlow nodes={nodes} edges={edges} nodeTypes={NODE_TYPES} edgeTypes={EDGE_TYPES}
                 connectionMode={ConnectionMode.Loose} fitView proOptions={{ hideAttribution: true }}
                 onNodeMouseEnter={(_, n) => setHoverNode(n.id)} onNodeMouseLeave={() => setHoverNode(null)}
                 onEdgeMouseEnter={(_, e) => setHoverEdge(e.id)} onEdgeMouseLeave={() => setHoverEdge(null)}
                 {...props}>
        <Background gap={20} />
        <MiniMap pannable zoomable nodeBorderRadius={28} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </Focus.Provider>
  )
}

export function TopologyViewer({ nodes, edges }) {
  // React Flow ajusta el encuadre inicial al montar. Conservar el zoom durante el sondeo del detalle.
  const layout = JSON.stringify(nodes.map(({ id, position }) => [id, position.x, position.y]))
  return (
    <div className="canvas topology-viewer" role="region" aria-label="Topología del slice">
      <TopologyCanvas key={layout} nodes={nodes} edges={edges} minZoom={0.05}
                      fitViewOptions={{ padding: 0.2, maxZoom: 1.25 }}
                      nodesDraggable={false} nodesConnectable={false} elementsSelectable={false}
                      edgesReconnectable={false} deleteKeyCode={null} />
    </div>
  )
}
