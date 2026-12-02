"""Driver Linux: QEMU/KVM, QCOW2, TAP, OVS y QinQ mediante el agente SSH de cada nodo.

Código trasladado sin cambios de comportamiento desde model.validate, Store.create y Engine
(EX1); solo se adaptó para recibir config/backend/contexto en lugar de leerlos de Store/Engine.
"""
import concurrent.futures
import copy
import ipaddress
import re
from ..backend import RemoteError
from ..model import Fault, require, integer, disk_bytes, slug, display_name, digest, fields, fingerprint
from .base import ProviderDriver
from . import fabric


def link_svids(plan):
    """S-VLAN de cada enlace (planes nuevos) o la única del slice (planes anteriores al cambio)."""
    return sorted({n.get('svid', plan['svid']) for n in plan['networks']})


def validate_spec(spec, config):
    fields(spec, ('name', 'provider', 'networks', 'vms', 'publications'), ('name', 'networks', 'vms'))
    spec = copy.deepcopy(spec)
    display_name(spec['name'])
    nets, vms = spec['networks'], spec['vms']
    require(isinstance(nets, list) and 1 <= len(nets) <= 64, 'Se requieren 1..64 redes')
    require(isinstance(vms, list) and 1 <= len(vms) <= 64, 'Se requieren 1..64 VMs')
    networks, ranges, cvlans = {}, [], set()
    for n in nets:
        fields(n, ('name', 'cidr', 'cvid', 'dhcp'), ('name', 'cvid'))
        slug(n['name'])
        require(n['name'] not in networks, 'Nombre de red repetido')
        integer(n['cvid'], 1, 4094, 'cvid')
        require(n['cvid'] not in cvlans, 'C-VLAN repetida dentro del slice')
        cvlans.add(n['cvid'])
        if 'cidr' not in n:  # enlace L2 sin IP: la puerta del slice no se conecta a él (Ex2 15b)
            n.setdefault('dhcp', False)
            require(n['dhcp'] is False, 'Una red sin CIDR no puede tener DHCP')
            networks[n['name']] = n
            continue
        try:
            net = ipaddress.IPv4Network(n['cidr'], strict=True)
        except (ValueError, TypeError):
            raise Fault('CIDR IPv4 de red inválido')
        private = [ipaddress.ip_network(x) for x in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]
        require(20 <= net.prefixlen <= 27 and any(net.network_address in p and net.broadcast_address in p for p in private),
                'Red privada RFC1918 con prefijo /20../27 requerida')
        forbidden = [ipaddress.ip_network(config['transit_pool'])] + [ipaddress.ip_network(x) for x in config['management_networks']]
        require(not any(net.overlaps(r) for r in ranges + forbidden), 'Subred superpuesta en slice, tránsito o gestión')
        n['cidr'] = str(net)
        n.setdefault('dhcp', True)
        require(type(n['dhcp']) is bool, 'dhcp debe ser booleano')
        networks[n['name']] = n
        ranges.append(net)
    ids, addresses = set(), set()
    for vm in vms:
        fields(vm, ('name', 'worker', 'image', 'vcpus', 'memory_mb', 'disk_gb', 'nics', 'internet', 'guest', 'ovs_bridge', 'inbound_rules', 'outbound_rules'),
               ('name', 'worker', 'image', 'vcpus', 'memory_mb', 'disk_gb', 'nics'))
        fabric.check_policy(vm, config)
        slug(vm['name'])
        require(vm['name'] not in ids, 'VM repetida')
        ids.add(vm['name'])
        require(vm['worker'] in config['workers'], 'Worker no registrado')
        digest(vm['image'])
        integer(vm['vcpus'], 1, 64, 'vcpus')
        integer(vm['memory_mb'], 128, 524288, 'memory_mb')
        disk_bytes(vm['disk_gb'], config.get('disk_unit', 'GiB'))
        vm.setdefault('internet', False)
        require(type(vm['internet']) is bool, 'internet debe ser booleano')
        require(isinstance(vm['nics'], list) and 1 <= len(vm['nics']) <= 8, 'Se requieren 1..8 NICs')
        guest = vm.get('guest')
        if guest is not None:
            fields(guest, ('os', 'username', 'password_hash', 'ssh_authorized_keys'), ('os',))
            require(guest['os'] in ('ubuntu', 'alpine', 'cirros'), 'SO invitado no admitido')
            if guest['os'] in ('ubuntu', 'alpine'):
                require(isinstance(guest.get('username'), str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,30}', guest['username']), 'Usuario Ubuntu requerido')
                require(isinstance(guest.get('password_hash'), str) and re.fullmatch(r'\$6\$[a-zA-Z0-9./]{1,16}\$[a-zA-Z0-9./]{86}', guest['password_hash']), 'Hash SHA512 crypt requerido para consola Ubuntu')
                keys = guest.get('ssh_authorized_keys', [])
                require(isinstance(keys, list) and len(keys) <= 8, 'Hasta 8 claves SSH públicas')  # 0: solo contraseña (Ex2)
                for key in keys:
                    require(isinstance(key, str) and len(key) < 8192 and '\n' not in key and re.match(r'^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)) [A-Za-z0-9+/]+={0,3}(?: |$)', key), 'Clave SSH pública inválida')
        require(type(vm.get('ovs_bridge', False)) is bool, 'ovs_bridge debe ser booleano')
        if vm.get('ovs_bridge'):
            data_nics = vm['nics'][1:] if vm['internet'] else vm['nics']
            require(guest and guest['os'] == 'ubuntu' and len(data_nics) >= 2 and
                    all(isinstance(nic, dict) and 'cidr' not in networks.get(nic.get('network'), {}) for nic in data_nics),
                    'VM OVS requiere Ubuntu y al menos dos enlaces internos sin IP')
        nic_names = [n.get('name') for n in vm['nics'] if isinstance(n, dict) and n.get('name')]
        require(len(nic_names) == len(set(nic_names)), 'Nombre de NIC repetido')
        attached = set()
        for nic in vm['nics']:
            fields(nic, ('network', 'ip', 'name'), ('network',))
            if 'name' in nic:
                require(isinstance(nic['name'], str) and re.fullmatch(r'[a-z][a-z0-9-]{0,14}', nic['name']), 'Nombre de NIC inválido')
            require(nic['network'] in networks and nic['network'] not in attached, 'Red inexistente o NIC duplicada')
            attached.add(nic['network'])
            if 'cidr' not in networks[nic['network']]:
                require('ip' not in nic, 'IP fija en una red sin CIDR')
                continue
            require('ip' in nic, 'IP requerida en una red con CIDR')
            net = ipaddress.ip_network(networks[nic['network']]['cidr'])
            try:
                addr = ipaddress.IPv4Address(nic['ip'])
            except (ValueError, TypeError):
                raise Fault('IP de VM inválida')
            require(net.network_address + 9 < addr < net.broadcast_address, 'IP fuera del rango de hosts .10..último')
            pair = (nic['network'], str(addr))
            require(pair not in addresses, 'IP repetida en el segmento')
            addresses.add(pair)
            nic['ip'] = str(addr)
    for vm in vms:
        if vm['internet']:
            require('cidr' in networks[vm['nics'][0]['network']], 'Internet requiere que la primera NIC tenga IP')
    eligible = {v['nics'][0]['network'] for v in vms if v['internet']}
    for net in networks.values():
        net['dhcp'] = net['dhcp'] and net['name'] in eligible
    spec.setdefault('publications', [])
    require(isinstance(spec['publications'], list) and len(spec['publications']) <= 128, 'Máximo 128 publicaciones')
    ports = set()
    for pub in spec['publications']:
        fields(pub, ('vm', 'network', 'protocol', 'external_port', 'guest_port', 'allowed_sources'),
               ('vm', 'network', 'protocol', 'external_port', 'guest_port', 'allowed_sources'))
        require(pub['vm'] in ids, 'VM publicada inexistente')
        vm = next(v for v in vms if v['name'] == pub['vm'])
        require(pub['network'] == vm['nics'][0]['network'], 'Publicar por la NIC primaria (ruta de retorno)')
        require('cidr' in networks[pub['network']], 'No se puede publicar por un enlace sin IP')
        require(pub['protocol'] in ('tcp', 'udp'), 'Protocolo TCP o UDP requerido')
        integer(pub['external_port'], *config['public_port_range'], name='external_port')
        integer(pub['guest_port'], 1, 65535, 'guest_port')
        key = (pub['protocol'], pub['external_port'])
        require(key not in ports, 'Puerto publicado duplicado')
        ports.add(key)
        require(isinstance(pub['allowed_sources'], list) and 1 <= len(pub['allowed_sources']) <= 16, 'Indique 1..16 CIDR de origen')
        try:
            pub['allowed_sources'] = [str(ipaddress.IPv4Network(x, strict=True)) for x in pub['allowed_sources']]
        except (ValueError, TypeError):
            raise Fault('CIDR de origen inválido')
    return spec


class LinuxDriver(ProviderDriver):
    """Ejecución recuperable: planes inmutables, IDs estables, compensación selectiva."""
    name = 'linux'

    def __init__(self, config, backend=None):
        self.cfg, self.backend = config, backend

    def validate(self, spec):
        return validate_spec(spec, self.cfg)

    def switch(self):
        """Nombre del switch administrado, o None si el transporte de VLAN lo provee el laboratorio (fase 2)."""
        return (self.cfg.get('switch') or {}).get('name')

    def capabilities(self):
        network = {'dot1q': '802.1q-vlan-por-enlace', 'vxlan': 'vxlan'}.get(self.cfg.get('transport'), '802.1ad-qinq')
        return {'network': [network], 'images': ['qcow2'], 'console': 'novnc-token',
                'topologies': ['ex1', 'lineal', 'anillo'], 'placement': 'worker explícito en la solicitud'}

    def preflight(self, spec):
        targets = {v['worker'] for v in spec['vms']} | {self.cfg['gateway']['name']} | ({self.switch()} if self.switch() else set())
        for node in sorted(targets):
            report = self.backend.call(node, 'doctor')
            require(report['ok'], 'Preflight falló en ' + node + ': ' + '; '.join(report.get('problems', [])), 503)

    def inspect(self, plan, store):
        results = {}
        for node in self.participants(plan):
            try:
                results[node] = self.backend.call(node, 'inspect', sid=plan['id'])
            except Exception as exc:
                results[node] = {'ok': False, 'error': str(exc)}
        return {'nodes': results, 'simulated': self.backend.simulated}

    def reserve(self, db, sid, plan):
        # Una S-VLAN por enlace: los switches (br-int de cada servidor y el físico) aprenden MAC por VLAN externa.
        # Con una sola S-VLAN por slice, una VM que hace de switch entre enlaces (Ex2 15b–e) reinyecta la MAC de
        # una VM remota desde su propio servidor y la respuesta hacia esa VM se descarta.
        used = {r[0] for r in db.execute('SELECT svid FROM leases UNION SELECT svid FROM link_svids')}
        free = (v for v in range(self.cfg['svid_range'][0], self.cfg['svid_range'][1] + 1) if v not in used)
        svids = [next(free, None) for _ in plan['networks']]
        require(svids and None not in svids, 'Pool de S-VLAN agotado', 409)
        svid = svids[0]
        for network, link_svid in zip(plan['networks'], svids):
            network['svid'] = link_svid
        used_slots = {r[0] for r in db.execute('SELECT slot FROM leases')}
        pool = ipaddress.ip_network(self.cfg['transit_pool'])
        slot = next((x for x in range(pool.num_addresses // 4) if x not in used_slots), None)
        require(slot is not None, 'Pool de tránsito agotado', 409)
        plan.update(svid=svid, transit=str(ipaddress.ip_network((int(pool.network_address) + slot * 4, 30))))
        for network in plan['networks']:
            if 'cidr' in network:
                network['gateway'] = str(ipaddress.ip_network(network['cidr']).network_address + 1)
        for vm in plan['vms']:
            worker = vm['worker']
            require(db.execute('SELECT enabled FROM nodes WHERE id=?', (worker,)).fetchone()[0], 'Worker en mantenimiento', 409)
            image = db.execute('SELECT * FROM images WHERE id=?', (vm['image'],)).fetchone()
            require(image is not None, 'Imagen no registrada: ' + vm['image'], 404)
            vm['disk_bytes'] = disk_bytes(vm['disk_gb'], self.cfg.get('disk_unit', 'GiB'))
            require(image['virtual_size'] <= vm['disk_bytes'], 'Disco menor que la imagen base', 409)
            vm['image_bytes'] = image['size']
            used_r = db.execute('SELECT COALESCE(SUM(cpu),0),COALESCE(SUM(mem),0),COALESCE(SUM(disk),0) FROM allocations WHERE worker=?', (worker,)).fetchone()
            capacity = self.cfg['workers'][worker]['capacity']
            require(all(used_r[i] + vm[k] <= capacity[k] for i, k in enumerate(('vcpus', 'memory_mb', 'disk_gb'))),
                    'Capacidad reservable insuficiente en ' + worker, 409)
            used_vnc = {r[0] for r in db.execute('SELECT vnc FROM allocations WHERE worker=?', (worker,))}
            vnc = next((p for p in range(5900, 6900) if p not in used_vnc), None)
            require(vnc is not None, 'Puertos VNC agotados', 409)
            vm['vnc'] = vnc
            for idx, nic in enumerate(vm['nics']):
                h = fingerprint([sid, vm['name'], idx])
                nic['mac'] = '02:' + ':'.join(h[i:i+2] for i in range(0, 10, 2))
            db.execute('INSERT INTO allocations VALUES(?,?,?,?,?,?,?,?)',
                       (sid, vm['name'], worker, vm['vcpus'], vm['memory_mb'], vm['disk_gb'], vm['image'], vnc))
        self.reserve_ssh_ports(db, plan)
        for pub in plan['publications']:
            require(not db.execute('SELECT 1 FROM ports WHERE protocol=? AND port=?', (pub['protocol'], pub['external_port'])).fetchone(),
                    'Puerto externo reservado', 409)
            db.execute('INSERT INTO ports VALUES(?,?,?)', (pub['protocol'], pub['external_port'], sid))
        self.reserve_edge(db, sid, plan)
        db.execute('INSERT INTO leases VALUES(?,?,?)', (svid, sid, slot))
        self.plan_transport(plan)
        if self.cfg.get('central_fabric', {}).get('linux'):
            require(plan['transport'] == 'qinq' and not self.switch(),
                    'La red central requiere circuitos VLAN dedicados y excluye switch EX1/VXLAN')
        if plan['transport'] != 'dot1q':  # 802.1Q (LAB3): reglas por TAP en el worker, sin circuitos centrales
            fabric.reserve(self.cfg, db, sid, plan, 'linux')
        for link_svid in svids[1:]:
            db.execute('INSERT INTO link_svids VALUES(?,?)', (link_svid, sid))

    # ---- acceso desde fuera por la puerta del grupo (EX2-R5-I-05, igual que OpenStack) ----------------------------
    def reserve_edge(self, db, sid, plan):
        """Cada SSH publicado en server4 (<external_ip>:<external_port>) recibe además un puerto en el gateway del
        grupo, que es la IP visible desde la VPN: 10.20.11.245:22xx -> server4 -> VM:22."""
        edge = self.cfg.get('edge')
        if not edge:
            return
        used = {r[0] for r in db.execute("SELECT port FROM ports WHERE protocol='edge/tcp'")}
        low, high = edge['port_range']
        for pub in plan['publications']:
            if pub['protocol'] != 'tcp' or pub['guest_port'] != 22:
                continue
            port = next((p for p in range(low, high + 1) if p not in used), None)
            require(port is not None, 'Sin puerto libre en la puerta del grupo para SSH', 409)
            used.add(port)
            db.execute("INSERT INTO ports VALUES('edge/tcp',?,?)", (port, sid))
            pub['edge_port'] = port

    def publish_edge(self, ctx, plan):
        edge = self.cfg.get('edge')
        forwards = [{'protocol': 'tcp', 'port': p['edge_port'], 'to_ip': self.cfg['gateway']['external_ip'],
                     'to_port': p['external_port'], 'sources': p['allowed_sources'],
                     # sin enmascarar: server4 filtra por el origen real y responde por su ruta por defecto (el gateway)
                     'masquerade': False} for p in plan['publications'] if p.get('edge_port')]
        if edge and forwards:
            self.retry(edge['name'], 'edge_publish', ctx, sid=plan['id'], forwards=forwards)
        return {p['vm']: p['edge_port'] for p in plan['publications'] if p.get('edge_port')}

    # ---- límite de broadcasts (EX2-R5-I-06) ----------------------------------------------------------------------
    def scope_plan(self, plan):
        """VLAN que cada puerto de ovs1 y cada uplink de servidor deja de transportar para este slice.

        Un enlace solo llega a los servidores con VMs en él (y a server4 si tiene subred: puerta del slice). Si
        todo el enlace está en un servidor, no sale de su br-int. Los puertos de ovs1 que no son de servidores
        (MPLink1, gateway) no transportan ninguna VLAN de slices."""
        hosts = {n['name']: set() for n in plan['networks']}
        for vm in plan['vms']:
            for nic in vm['nics']:
                hosts[nic['network']].add(vm['worker'])
        for n in plan['networks']:
            if 'cidr' in n:
                hosts[n['name']].add(self.cfg['gateway']['name'])
        vlan = {n['name']: n['svid'] for n in plan['networks']}
        switch = {}
        for key in self.cfg['linux_switch']['ports']:
            switch[key] = sorted(vlan[n] for n, hs in hosts.items() if key not in hs or len(hs) == 1)
        uplinks = {w: sorted(vlan[n] for n, hs in hosts.items() if hs == {w}) for w in {v['worker'] for v in plan['vms']}}
        return switch, {w: v for w, v in uplinks.items() if v}

    def scope(self, ctx, plan):
        switch, uplinks = self.scope_plan(plan)
        self.retry(self.cfg['linux_switch']['name'], 'vlan_scope', ctx, sid=plan['id'],
                   blocked={k: v for k, v in switch.items() if v})
        for worker, vlans in sorted(uplinks.items()):
            self.retry(worker, 'vlan_scope', ctx, sid=plan['id'], blocked={'uplink': vlans})
        reach = {}
        for n in plan['networks']:
            reach[n['name']] = '+'.join(sorted(k for k, v in switch.items() if n['svid'] not in v)) or 'local'
        ctx.event('SCOPE', '; '.join('%s (VLAN %d): %s' % (n['name'], n['svid'], reach[n['name']]) for n in plan['networks']))

    @staticmethod
    def switch_capable(plan):
        """VMs que pueden conmutar (Ex2 paso 15.b, OVS a mano) y sus enlaces sin IP: dos o más enlaces sin IP, o la
        marca ovs_bridge (que además instala OVS). Igual que en OpenStack; el agente aplica la misma regla al filtro."""
        l2 = {n['name'] for n in plan['networks'] if 'cidr' not in n}
        capable = {}
        for vm in plan['vms']:
            nets = sorted({nic['network'] for nic in vm['nics'] if nic['network'] in l2})
            if vm.get('ovs_bridge') or len(nets) >= 2:
                capable[vm['name']] = nets
        return capable

    @staticmethod
    def alias_plan(plan):
        """Caso D en Linux (MS-32): una VM switch reenvía tramas de vecinas de otros servidores y las devuelve por
        el mismo enlace de su servidor con ovs1. El enlace virtual del laboratorio descarta la MAC que ve en ambos
        sentidos; el servidor de la VM switch les pone un alias al salir y lo quita al volver (como en OpenStack)."""
        by_worker = {}
        capable = LinuxDriver.switch_capable(plan)
        for switch in (vm for vm in plan['vms'] if vm['name'] in capable):
            nets = set(capable[switch['name']])
            for vm in plan['vms']:
                if vm['worker'] != switch['worker']:
                    by_worker.setdefault(switch['worker'], set()).update(
                        nic['mac'] for nic in vm['nics'] if nic['network'] in nets)
        return {w: sorted(m) for w, m in by_worker.items() if m}

    def reserve_ssh_ports(self, db, plan):
        """La puerta Linux comparte una IP externa. Cada VM con SSH autorizado necesita un puerto DNAT distinto."""
        ports = plan['publications']
        used = {row[0] for row in db.execute("SELECT port FROM ports WHERE protocol='tcp'")}
        used.update(p['external_port'] for p in ports if p['protocol'] == 'tcp')
        first, last = self.cfg['public_port_range']
        free = (p for p in range(first, last + 1) if p not in used)
        for vm in plan['vms']:
            if not vm['internet'] or any(p['vm'] == vm['name'] and p['protocol'] == 'tcp' and p['guest_port'] == 22 for p in ports):
                continue
            sources = sorted({r['cidr'] for r in vm.get('inbound_rules', [])
                              if r['protocol'] in ('tcp', 'all') and r.get('port_min', 1) <= 22 <= r.get('port_max', 65535)})
            if sources:
                port = next(free, None)
                require(port is not None, 'Sin puerto externo libre para SSH', 409)
                ports.append(dict(vm=vm['name'], network=vm['nics'][0]['network'], protocol='tcp',
                                  guest_port=22, external_port=port, allowed_sources=sources))

    def plan_transport(self, plan):
        """QinQ (por defecto), 802.1Q o VXLAN entre servidores.

        Con 802.1Q (modelo del LAB3) cada enlace usa su propia VLAN, tomada del pool svid_range: el TAP de la VM
        queda en modo access con esa VLAN y el br-int del servidor la lleva como troncal al switch del laboratorio
        (ovs1). Dos VMs del mismo enlace en un servidor se conmutan en el propio servidor.

        Con VXLAN el switch físico solo ve las MAC de los servidores: las de las VMs viajan dentro del túnel. Así
        una VM que hace de switch entre VMs de distintos servidores (Ex2 15b–e) ya no confunde a un switch que
        aprende las MAC sin separar por VLAN. Topología en estrella con centro en el gateway (participa en todos
        los slices): sin lazos y sin depender de que los workers se vean entre sí. La S-VLAN de cada enlace se usa
        como VNI."""
        transport = self.cfg.get('transport', 'qinq')
        require(transport in ('qinq', 'dot1q', 'vxlan'), 'transport debe ser qinq, dot1q o vxlan')
        plan['transport'] = transport
        if transport == 'vxlan':
            hosts = {name: w['host'] for name, w in self.cfg['workers'].items()}
            hosts[self.cfg['gateway']['name']] = self.cfg['gateway']['host']
            plan['tunnel'] = {'hub': self.cfg['gateway']['name'],
                              'endpoints': {n: hosts[n] for n in self.participants(plan)}}

    def participants(self, plan):
        return sorted({v['worker'] for v in plan['vms']} | {self.cfg['gateway']['name']})

    def retry(self, node, action, ctx, **params):
        for attempt in range(self.cfg['remote_retries']):
            try:
                return self.backend.call(node, action, **params)
            except RemoteError as exc:
                ctx.event('RETRY', '%s/%s intento %s: %s' % (node, action, attempt + 1, exc))
                if attempt + 1 == self.cfg['remote_retries']:
                    raise
                ctx.wait(min(2**attempt, 8) * self.cfg.get('retry_delay', 1))

    def parallel(self, functions):
        # Esperar a TODOS antes de compensar: una tarea tardía no debe recrear recursos borrados.
        errors = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.cfg['parallel_nodes']) as pool:
            futures = [pool.submit(fn) for fn in functions]
            for future in futures:
                try:
                    future.result()
                except Exception as exc:
                    errors.append(exc)
        if errors:
            raise RemoteError('; '.join(str(x) for x in errors))

    def deploy(self, plan, ctx):
        sid = plan['id']
        switch = self.switch()
        nodes = self.participants(plan)
        if plan.get('fabric'):
            fabric.connect(self.backend, plan)
        if switch and plan.get('transport', 'qinq') == 'qinq':
            self.retry(switch, 'fabric_add', ctx, sid=sid, svids=link_svids(plan))
        for node in nodes:
            self.retry(node, 'prepare', ctx, plan=plan)
        ctx.event('PREPARED', ','.join(nodes))

        def worker(node):
            for image in sorted({v['image'] for v in plan['vms'] if v['worker'] == node}):
                for attempt in range(self.cfg['remote_retries']):
                    try:
                        self.backend.transfer(node, image, ctx.store.directory / 'images' / (image + '.qcow2'))
                        break
                    except RemoteError as exc:
                        ctx.event('RETRY', '%s/image_receive intento %s: %s' % (node, attempt + 1, exc))
                        if attempt + 1 == self.cfg['remote_retries']:
                            raise
                        ctx.wait(min(2**attempt, 8) * self.cfg.get('retry_delay', 1))
            result = self.retry(node, 'network', ctx, sid=sid)
            if plan.get('fabric'):
                expected = sorted(a['vlan'] for a in plan['fabric']['attachments'] if a['host'] == node)
                require(result.get('transport') == 'central' and sorted(result.get('circuits', [])) == expected,
                        'El agente no confirmó los circuitos centrales en ' + node, 503)
        self.parallel([lambda node=node: worker(node) for node in nodes])
        filtered = any('inbound_rules' in vm for vm in plan['vms'])
        uses_wan = any(vm['internet'] for vm in plan['vms']) or bool(plan['publications'])
        # gateway_data exige que la salida de server4 vaya por su enlace de datos (data_mac). En el VNRT el único
        # router hacia Internet es el gateway del grupo por MPLink1, como el headnode de OpenStack por MPLink2.
        data_egress = bool(self.cfg['gateway'].get('data_mac'))
        action = 'gateway_data' if filtered and uses_wan and data_egress else 'gateway'
        self.retry(self.cfg['gateway']['name'], action, ctx, sid=sid)
        if plan.get('transport') == 'dot1q':
            for worker, macs in sorted(self.alias_plan(plan).items()):
                self.retry(worker, 'mac_alias', ctx, sid=sid, macs=macs)
                ctx.event('MAC_ALIAS', '%s: %d MAC de vecinas remotas' % (worker, len(macs)))
            if self.cfg.get('linux_switch'):
                self.scope(ctx, plan)
        edge = self.publish_edge(ctx, plan)
        for p in plan['publications']:
            if p['protocol'] == 'tcp' and p['guest_port'] == 22:
                if p['vm'] in edge:
                    ctx.event('SSH', '%s → %s:%d (desde %s)' % (p['vm'], self.cfg['edge']['public_ip'], edge[p['vm']],
                                                                 ', '.join(p['allowed_sources'])))
                else:
                    ctx.event('SSH', '%s → %s:%d' % (p['vm'], self.cfg['gateway']['external_ip'], p['external_port']))
        ctx.event('NETWORK_READY', 'Transporte %s y política IPv4 aplicados' %
                  (plan['fabric']['switch'] if plan.get('fabric') else plan.get('transport', 'qinq')))

        def start(node):
            # Primero se encienden todas las VMs del worker y después se configura cada invitado: así arrancan a la
            # vez y solo la primera espera el arranque completo (el agente serializa las acciones de un slice; antes
            # cada VM esperaba su arranque antes de encender la siguiente: ~200 s por VM con CirrOS 0.4, MS-17).
            local = [vm for vm in plan['vms'] if vm['worker'] == node]
            for vm in local:
                self.retry(node, 'vm_ensure', ctx, sid=sid, vm_name=vm['name'])
            for vm in local:
                if vm.get('guest', {}).get('os') == 'cirros':
                    self.retry(node, 'guest_setup', ctx, sid=sid, vm_name=vm['name'])
        self.parallel([lambda node=node: start(node) for node in sorted({v['worker'] for v in plan['vms']})])
        for node in nodes:
            result = self.retry(node, 'inspect', ctx, sid=sid)
            require(result['ok'], 'Estado real inconsistente en ' + node, 503)
        return 'QEMU y red creados; no implica que el SO invitado haya terminado de arrancar'

    def cleanup(self, plan, ctx):
        sid = plan['id']
        if self.cfg.get('edge'):          # primero se cierra el acceso desde fuera (idempotente)
            self.retry(self.cfg['edge']['name'], 'edge_unpublish', ctx, sid=sid)
        self.parallel([lambda node=node: self.retry(node, 'delete', ctx, sid=sid) for node in self.participants(plan)])
        if self.cfg.get('linux_switch'):  # devuelve a ovs1 las VLAN que este slice retiró de sus puertos
            self.retry(self.cfg['linux_switch']['name'], 'vlan_unscope', ctx, sid=sid)
        fabric.disconnect(self.backend, plan)
        if self.switch():
            self.retry(self.switch(), 'fabric_delete', ctx, sid=sid)

    def stop(self, plan, ctx):
        sid = plan['id']
        self.parallel([lambda v=v: self.retry(v['worker'], 'vm_stop', ctx, sid=sid, vm_name=v['name']) for v in plan['vms']])
