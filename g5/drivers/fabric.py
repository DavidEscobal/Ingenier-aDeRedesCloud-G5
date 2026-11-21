"""Circuitos de acceso 802.1Q preaprovisionados entre hosts y el OVS central.

Cada NIC tiene su propia VLAN de transporte. Únicamente el bridge central une
los extremos de un segmento, incluso si dos NIC pertenecen al mismo compute.
"""
from ..model import Fault, require
from ..traffic_rules import validate_rules


def check_policy(vm, config):
    if config.get('require_central_fabric') or 'inbound_rules' in vm or 'outbound_rules' in vm:
        vm.setdefault('inbound_rules', [])
        vm.setdefault('outbound_rules', [dict(protocol='all', cidr='0.0.0.0/0')])
        try:
            validate_rules(vm)
        except ValueError as error:
            raise Fault(str(error))


def reserve(config, db, sid, plan, provider):
    fabrics = config.get('central_fabric', {})
    require(provider in fabrics or not config.get('require_central_fabric'),
            'Falta el inventario de circuitos para ' + provider, 503)
    if provider not in fabrics:
        require(not any('inbound_rules' in vm for vm in plan['vms']),
                'Las reglas de VM requieren circuitos en el OVS central', 503)
        return
    cfg = fabrics[provider]
    switch = cfg['name']
    slots = cfg['circuits']
    lo, hi = cfg['segment_range']
    expected = {'linux': 'ovs1', 'openstack': 'ovs2'}[provider]
    require(switch == expected and cfg.get('role') == 'switch' and
            1 <= lo <= hi < 4095 and slots, 'Inventario central incompleto para ' + expected, 503)
    wires = [s['vlan'] for s in slots]
    ports = [s['port'] for s in slots]
    require(len(set(wires)) == len(wires) and len(set(ports)) == len(ports) and
            all(s.get('host') and s.get('uplink') and s['port'] for s in slots) and
            all(type(v) is int and 1 <= v <= 4094 and not lo <= v <= hi for v in wires),
            'Circuitos o etiquetas de aislamiento inválidos', 503)
    external = cfg.get('external_tag')
    if external is not None:
        require(cfg.get('external_port') and type(external) is int and 1 <= external <= 4094 and
                not lo <= external <= hi and external not in wires, 'VLAN externa en conflicto', 503)
    if cfg.get('external_circuit'):
        static = cfg['external_circuit']
        wire = static['vlan']
        require(provider == 'openstack' and external is not None and static['port'] == cfg['external_port'] and
                static['port'] not in ports and type(wire) is int and 1 <= wire <= 4094 and wire not in wires
                and wire != external and not lo <= wire <= hi, 'Circuito permanente de Internet inválido', 503)
    if provider == 'linux':
        legacy_lo, legacy_hi = config['svid_range']
        require(all(not legacy_lo <= wire <= legacy_hi for wire in wires),
                'Las VLAN de transporte deben quedar fuera del pool QinQ', 503)
    used = {r[0] for r in db.execute('SELECT tag FROM fabric_leases WHERE switch=?', (switch,))}
    free = iter(t for t in range(lo, hi + 1) if t not in used)
    segments = {}
    for net in plan['networks']:
        tag = next(free, None)
        require(tag is not None, 'Sin VLAN lógica en ' + switch, 409)
        segments[net['name']] = tag
        db.execute('INSERT INTO fabric_leases VALUES(?,?,?)', (switch, tag, sid))
    attachments = []

    def allocate(host, segment, vm=None, dhcp=False):
        slot = next((s for s in slots if s['host'] == host and s['vlan'] not in used), None)
        require(slot is not None, 'Falta un circuito libre para ' + str(host), 409)
        wire = slot['vlan']
        used.add(wire)
        attachments.append(dict(host=host, port=slot['port'], vlan=wire, segment=segment))
        if vm and 'inbound_rules' in vm:
            attachments[-1].update(inbound_rules=vm['inbound_rules'], outbound_rules=vm['outbound_rules'], dhcp_client=dhcp)
        db.execute('INSERT INTO fabric_leases VALUES(?,?,?)', (switch, wire, sid))
        return wire

    for vm in plan['vms']:
        host = vm.get('worker') if provider == 'linux' else vm.get('host')
        require(host, 'La VM requiere un servidor resuelto por VM Placement', 409)
        for index, nic in enumerate(vm['nics']):
            dhcp = provider == 'linux' and index == 0 and vm.get('internet', False) and any(
                n['name'] == nic['network'] and n.get('dhcp') for n in plan['networks'])
            nic['wire_vlan'] = allocate(host, segments[nic['network']], vm, dhcp)
        if provider == 'openstack' and vm.get('internet'):
            require(external is not None, 'Falta VLAN externa validada', 503)
            vm['external_vlan'] = allocate(host, external, vm, True)
    if provider == 'linux':
        for net in plan['networks']:
            if 'cidr' in net:
                net['gateway_vlan'] = allocate(config['gateway']['name'], segments[net['name']])
    else:
        require(cfg.get('physnet'), 'Falta el physnet verificado de los circuitos', 503)
        plan['fabric_physnet'] = cfg['physnet']
    plan['fabric'] = {'switch': switch, 'attachments': attachments}


def connect(backend, plan):
    fabric = plan['fabric']
    filtered = any('inbound_rules' in a for a in fabric['attachments'])
    # Un agente antiguo debe rechazar la operación antes de conectar el primer circuito.
    action = 'circuit_connect_filtered' if filtered else 'circuit_connect'
    backend.call(fabric['switch'], action, sid=plan['id'], attachments=fabric['attachments'])


def disconnect(backend, plan):
    if plan.get('fabric'):
        backend.call(plan['fabric']['switch'], 'circuit_disconnect', sid=plan['id'])
