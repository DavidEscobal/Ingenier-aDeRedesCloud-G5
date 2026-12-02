"""Driver OpenStack: un proyecto Keystone por slice, una red/subred Neutron por enlace,
un puerto por NIC y una instancia Nova por VM (secuencia de LAB6 §3.5, automatizada).

Recuperación: cada recurso se anota PENDING en el diario `resources` antes del POST y se
busca por nombre antes de crearlo, así un reintento o un reinicio no duplica nada.
La segmentación la asigna Neutron (tenant_network_types vlan sobre physnet1): sin túneles.

R5: la NIC de Internet recibe DHCP de external. Con circuitos centrales, ovs2 filtra cada NIC según la política
de su VM. En el puerto externo, Neutron conserva anti-spoofing y el límite de orígenes del operador. Los planes
anteriores mantienen su grupo de entrada SSH/ICMP.
"""
import concurrent.futures
import copy
import hashlib
import json
import re
import ipaddress
import time
import urllib.parse
import uuid
from ...guest import is_alpine, is_ubuntu, user_data, validate_access
from ...model import Fault, require, integer, slug, display_name, fields
from ..base import ProviderDriver
from .. import fabric
from .session import OpenStackError, Session

PRIVATE = [ipaddress.ip_network(x) for x in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]
NOVA_CONSOLE = {'OpenStack-API-Version': 'compute 2.6', 'X-OpenStack-Nova-API-Version': '2.6'}
LOAD = re.compile(r'load average:\s*([0-9.]+),\s*([0-9.]+),\s*([0-9.]+)')
DELETE_ORDER = ('server', 'port', 'security_group', 'subnet', 'network', 'project')
EXTERNAL_NIC = 'inet'       # nombre de la NIC de salida (puerto g5-<slice>-<vm>-inet)
INGRESS = (('tcp', 22), ('icmp', None))
PLACEHOLDER_POOL = '10.255.0.0/16'   # subredes de relleno para enlaces «sin IP» (Nova exige IP fija por puerto)


def placeholder_cidrs(networks, pool=PLACEHOLDER_POOL, vms=()):
    """Reserva subredes de relleno con espacio para todos los miembros de los segmentos sin IP."""
    used = [ipaddress.ip_network(n['cidr']) for n in networks if 'cidr' in n]
    result = {}
    for net in networks:
        if 'cidr' in net:
            continue
        count = sum(n['network'] == net['name'] for vm in vms for n in vm['nics'])
        prefix = min(28, 32 - (count + 1).bit_length())
        subnet = next((c for c in ipaddress.ip_network(pool).subnets(new_prefix=prefix)
                       if not any(c.overlaps(u) for u in used)), None)
        require(subnet is not None, 'Sin espacio en el pool de subredes de relleno', 409)
        used.append(subnet)
        result[net['name']] = str(subnet)
    return result
IMAGE_NAME = re.compile(r'[a-z0-9][a-z0-9._-]{0,62}')
DISK_FORMATS = {'qcow2': b'QFI\xfb', 'raw': None}


class CountingReader:
    """Envuelve el cuerpo de la petición: limita a `size` bytes, calcula SHA-256 y guarda la cabecera."""

    def __init__(self, stream, size):
        self.stream, self.remaining, self.sha = stream, size, hashlib.sha256()
        self.head, self.total = b'', 0

    def read(self, n=-1):
        if self.remaining <= 0:
            return b''
        n = self.remaining if n is None or n < 0 else min(n, self.remaining)
        data = self.stream.read(min(n, 1024 * 1024))
        if not data:
            raise Fault('Subida incompleta: el cliente cortó la transferencia', 400)
        self.remaining -= len(data)
        self.total += len(data)
        self.sha.update(data)
        if len(self.head) < 16:
            self.head += data[:16 - len(self.head)]
        return data


def validate_spec(spec, config):
    require('openstack' in config, 'El proveedor OpenStack no está configurado en cluster.json')
    fields(spec, ('name', 'provider', 'networks', 'vms', 'guest'), ('name', 'provider', 'networks', 'vms'))
    spec = copy.deepcopy(spec)
    if 'guest' in spec:  # credenciales de las VMs Ubuntu (cloud-init por config drive)
        spec['guest'] = validate_access(spec['guest'])
    display_name(spec['name'])
    nets, vms = spec['networks'], spec['vms']
    require(isinstance(nets, list) and 1 <= len(nets) <= 64, 'Se requieren 1..64 redes')
    require(isinstance(vms, list) and 1 <= len(vms) <= 64, 'Se requieren 1..64 VMs')
    networks, ranges = {}, []
    for n in nets:
        fields(n, ('name', 'cidr', 'dhcp'), ('name',))
        slug(n['name'])
        require(n['name'] not in networks, 'Nombre de red repetido')
        if 'cidr' not in n:  # red L2 sin subred: sus puertos no reciben IP (VM que hará de switch, Ex2 15b)
            n.setdefault('dhcp', False)
            require(n['dhcp'] is False, 'Una red sin CIDR no puede tener DHCP')
            networks[n['name']] = n
            continue
        try:
            net = ipaddress.IPv4Network(n['cidr'], strict=True)
        except (ValueError, TypeError):
            raise Fault('CIDR IPv4 de red inválido')
        require(16 <= net.prefixlen <= 29 and any(net.subnet_of(p) for p in PRIVATE),
                'Red privada RFC1918 con prefijo /16../29 requerida')
        require(not any(net.overlaps(r) for r in ranges), 'Subred superpuesta dentro del slice')
        n['cidr'] = str(net)
        n.setdefault('dhcp', False)
        require(type(n['dhcp']) is bool, 'dhcp debe ser booleano')
        n['dhcp'] = False  # Solo la NIC externa de una VM con Internet recibe DHCP.
        networks[n['name']] = n
        ranges.append(net)
    ids, addresses = set(), set()
    for vm in vms:
        fields(vm, ('name', 'image', 'vcpus', 'memory_mb', 'disk_gb', 'nics', 'host', 'zone', 'internet', 'ovs_bridge', 'inbound_rules', 'outbound_rules'),
               ('name', 'image', 'vcpus', 'memory_mb', 'disk_gb', 'nics'))
        fabric.check_policy(vm, config)
        vm.setdefault('internet', False)
        require(type(vm['internet']) is bool, 'internet debe ser booleano')
        slug(vm['name'])
        if 'host' in vm:  # compute fijo: elegido a mano (paso 3 del Ex2) o por el VM Placement de G5 (R4)
            slug(vm['host'])
        if 'zone' in vm:  # zona de disponibilidad del host (agregado de Nova); solo junto con host
            require('host' in vm, 'zone requiere host')
            require(isinstance(vm['zone'], str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', vm['zone']),
                    'Zona de disponibilidad inválida')
        require(vm['name'] not in ids, 'VM repetida')
        ids.add(vm['name'])
        require(isinstance(vm['image'], str) and 1 <= len(vm['image']) <= 255, 'Nombre de imagen Glance requerido')
        integer(vm['vcpus'], 1, 64, 'vcpus')
        integer(vm['memory_mb'], 64, 524288, 'memory_mb')
        integer(vm['disk_gb'], 1, 2048, 'disk_gb')
        require(isinstance(vm['nics'], list) and 1 <= len(vm['nics']) <= 8, 'Se requieren 1..8 NICs')
        require(type(vm.get('ovs_bridge', False)) is bool, 'ovs_bridge debe ser booleano')
        if vm.get('ovs_bridge'):
            require(spec.get('guest') and is_ubuntu(vm['image']) and len(vm['nics']) >= 2 and
                    all(isinstance(nic, dict) and 'cidr' not in networks.get(nic.get('network'), {}) for nic in vm['nics']),
                    'VM OVS requiere Ubuntu con credenciales y al menos dos enlaces internos sin IP')
        attached = set()
        for nic in vm['nics']:
            fields(nic, ('network', 'ip'), ('network',))
            require(nic['network'] in networks and nic['network'] not in attached, 'Red inexistente o NIC duplicada')
            attached.add(nic['network'])
            if 'ip' in nic:
                require('cidr' in networks[nic['network']], 'IP fija en una red sin CIDR')
                net = ipaddress.ip_network(networks[nic['network']]['cidr'])
                try:
                    addr = ipaddress.IPv4Address(nic['ip'])
                except (ValueError, TypeError):
                    raise Fault('IP de VM inválida')
                require(net.network_address < addr < net.broadcast_address, 'IP fuera de la subred')
                require((nic['network'], addr) not in addresses, 'IP repetida en el segmento')
                addresses.add((nic['network'], addr))
                nic['ip'] = str(addr)
    return spec


class OpenStackDriver(ProviderDriver):
    name = 'openstack'

    def __init__(self, config, session=None, backend=None):
        self.backend = backend
        self.cfg = config
        self.os_cfg = config.get('openstack', {})
        self._session = session

    @property
    def session(self):
        if self._session is None:
            self._session = Session(self.os_cfg)
        return self._session

    def validate(self, spec):
        return validate_spec(spec, self.cfg)

    def capabilities(self):
        return {'network': ['neutron-vlan'], 'images': ['glance'], 'console': 'nova-novnc',
                'isolation': 'un proyecto Keystone por slice', 'placement': 'Nova Scheduler (VM Placement G5 en F3)'}

    def preflight(self, spec):
        # Antes de admitir: Keystone responde, cada imagen existe en Glance y cada tamaño tiene flavor en Nova
        # (rechazo sin efectos; antes un tamaño sin flavor fallaba a mitad del despliegue).
        central = None if self.per_link else self.cfg.get('central_fabric', {}).get('openstack')
        require(central or self.per_link or not self.cfg.get('require_central_fabric'),
                'Falta el inventario de circuitos para openstack', 503)
        if central:
            physnet = central.get('physnet')
            agents = self.call('GET', 'network', '/v2.0/agents?agent_type=Open%20vSwitch%20agent')['agents']
            mappings = {a['host']: a.get('configurations', {}).get('bridge_mappings', {}) for a in agents
                        if a.get('alive') and a.get('admin_state_up')}
            for host in {v.get('host') for v in spec['vms']}:
                require(host and mappings.get(host, {}).get(physnet),
                        'Neutron no confirma el physnet del circuito en ' + str(host), 503)
        for name in sorted({vm['image'] for vm in spec['vms']}):
            self.image(name)
        if not self.os_cfg.get('create_flavors', False):
            existing = {(f['vcpus'], f['ram'], f['disk']) for f in self.call('GET', 'compute', '/flavors/detail')['flavors']}
            missing = sorted({(v['vcpus'], v['memory_mb'], v['disk_gb']) for v in spec['vms']} - existing)
            require(not missing, 'Tamaño no disponible en OpenStack (falta su flavor): ' +
                    ', '.join('%d vCPU · %d MB · %d GB' % m for m in missing), 409)
        if any(vm.get('internet') for vm in spec['vms']):
            name = self.os_cfg.get('external_network', 'external')
            external = self.find('network', '/v2.0/networks', 'networks', name=name)
            require(external, 'Salida a Internet no disponible: falta la red provider %s en Neutron' % name, 409)
            if central and central.get('external_circuit'):
                gateway = mappings.get(central['external_circuit']['host'], {})
                require(gateway.get(physnet) and gateway.get(external.get('provider:physical_network')) and
                        external.get('provider:network_type') == 'flat' and external.get('router:external'),
                        'Neutron no confirma ambos bridges y la red externa flat en el headnode', 503)

    def hypervisors(self):
        """Inventario de los workers (monitoreo D-13 y R4-I-01): lo que Nova tiene comprometido por host y su
        zona de disponibilidad (agregados; si el usuario no puede leerlos, la zona es 'nova')."""
        zones = {}
        try:
            for agg in self.call('GET', 'compute', '/os-aggregates').get('aggregates', []):
                for h in agg.get('hosts') or []:
                    if agg.get('availability_zone'):
                        zones[h] = agg['availability_zone']
        except OpenStackError:
            pass
        rows = []
        try:
            usage = self.vm_usage()
        except OpenStackError:
            usage = []
        by_host = {}
        for row in usage:
            by_host.setdefault(row.pop('host'), []).append(row)
        for hv in self.call('GET', 'compute', '/os-hypervisors/detail')['hypervisors']:
            host = (hv.get('service') or {}).get('host') or hv.get('hypervisor_hostname')
            load = None
            try:   # carga del compute completo (incluye VMs ajenas a G5); Nova la saca de `uptime`
                match = LOAD.search(self.call('GET', 'compute', '/os-hypervisors/%s/uptime' % hv['id'])['hypervisor'].get('uptime') or '')
                load = [float(x) for x in match.groups()] if match else None
            except (OpenStackError, KeyError, TypeError):
                pass
            rows.append({'node': host, 'hypervisor': hv.get('hypervisor_hostname'), 'zone': zones.get(host, 'nova'),
                         'state': hv.get('state'), 'status': hv.get('status'),
                         'vcpus': hv.get('vcpus'), 'vcpus_used': hv.get('vcpus_used'),
                         'memory_mb': hv.get('memory_mb'), 'memory_mb_used': hv.get('memory_mb_used'),
                         'local_gb': hv.get('local_gb'), 'local_gb_used': hv.get('local_gb_used'),
                         'disk_available_least': hv.get('disk_available_least'),
                         'running_vms': hv.get('running_vms'), 'load': load,
                         'vm_usage': by_host.get(host, [])})
        return sorted(rows, key=lambda r: r['node'] or '')

    def vm_usage(self):
        """Uso medido de las VMs de G5 con los diagnósticos de Nova (monitoreo, Ex2 pasos 4–5): CPU real en centésimas
        de CPU, como incremento del tiempo de CPU entre dos muestras, y RAM usada por el invitado (balloon).

        Solo VMs de G5 (nombre g5-<slice>-<vm>): el compute es compartido con otros grupos. La primera muestra de cada
        VM no tiene CPU (falta el punto anterior)."""
        now = time.monotonic()
        previous, current, rows = getattr(self, '_cpu_samples', {}), {}, []
        servers = self.call('GET', 'compute', '/servers/detail?' + urllib.parse.urlencode(
            {'all_tenants': 1, 'name': '^g5-[0-9a-f]{8}-', 'status': 'ACTIVE'}))['servers']
        for server in servers:
            match = re.fullmatch(r'g5-([0-9a-f]{8})-(.+)', server.get('name') or '')
            if not match or server.get('status') != 'ACTIVE':
                continue
            try:   # formato clásico de libvirt (KiB): el estándar 2.48 da la RAM en GiB enteros, sin resolución
                diag = self.call('GET', 'compute', '/servers/%s/diagnostics' % server['id'])
            except OpenStackError:
                continue
            cpu_ns = sum(int(v) for k, v in diag.items() if re.fullmatch(r'cpu\d+_time', k))
            if 'memory-available' in diag and 'memory-usable' in diag:   # vista del invitado (balloon)
                used = (diag['memory-available'] - diag['memory-usable']) // 1024
            else:
                used = diag['memory-rss'] // 1024 if 'memory-rss' in diag else None
            memory = {'used': used, 'maximum': diag['memory'] // 1024 if 'memory' in diag else None}
            current[server['id']] = (cpu_ns, now)
            cent, before = None, previous.get(server['id'])
            if before and now > before[1] and cpu_ns >= before[0]:
                cent = round(100 * (cpu_ns - before[0]) / 1e9 / (now - before[1]))
            rows.append({'host': server.get('OS-EXT-SRV-ATTR:host'), 'sid': match.group(1), 'vm': match.group(2),
                         'pid': server['id'], 'cpu_cent': cent, 'rss_mb': memory.get('used'),
                         'memory_mb': memory.get('maximum')})
        self._cpu_samples = current
        return rows

    def inspect(self, plan, store):
        servers = {}
        for row in store.resources(plan['id']):
            if row['kind'] != 'server' or not row['external_id'] or row['status'] == 'DELETED':
                continue
            try:
                s = self.call('GET', 'compute', '/servers/' + row['external_id'])['server']
                servers[row['name']] = {'id': s['id'], 'status': s['status'], 'host': s.get('OS-EXT-SRV-ATTR:host')}
            except OpenStackError as exc:
                servers[row['name']] = {'status': 'UNKNOWN', 'error': str(exc)}
        ok = bool(servers) and all(s['status'] == 'ACTIVE' for s in servers.values())
        return {'servers': servers, 'ok': ok, 'project': plan.get('project_name'), 'simulated': False}

    # ---- admisión -------------------------------------------------------------------------
    def reserve(self, db, sid, plan):
        # Sin llamadas de red dentro de la transacción SQLite: solo se fijan nombres estables.
        if not self.per_link:
            fabric.reserve(self.cfg, db, sid, plan, 'openstack')
        elif any(vm.get('internet') for vm in plan['vms']):
            self.reserve_internet(db, sid, plan)
        self.reserve_edge(db, sid, plan)
        short = sid[:8]
        name = plan['name']
        in_use = db.execute("SELECT 1 FROM slices WHERE provider='openstack' AND reserved=1 AND id<>? "
                            "AND json_extract(plan, '$.project_name')=?", (sid, name)).fetchone()
        require(not in_use, 'Ya existe un proyecto OpenStack con ese nombre', 409)
        plan['project_name'] = name
        plan['project_marker'] = 'G5 slice id=' + sid
        for net in plan['networks']:
            net['os_name'] = 'g5-%s-%s' % (short, net['name'])
        for vm in plan['vms']:
            vm['os_name'] = 'g5-%s-%s' % (short, vm['name'])
            for nic in vm['nics']:
                nic['os_name'] = 'g5-%s-%s.%s' % (short, vm['name'], nic['network'])
            if vm.get('internet'):
                vm['inet_os_name'] = 'g5-%s-%s-%s' % (short, vm['name'], EXTERNAL_NIC)
        if any(vm.get('internet') for vm in plan['vms']):
            plan['security_group'] = 'g5-%s-internet' % short

    def reserve_internet(self, db, sid, plan):
        """Modelo per_link: la NIC de Internet de cada VM usa un circuito de ovs2 hacia el puerto g5ext (VLAN 902 al
        headnode), donde están la red external y su DHCP. La red flat directa ya no llega al headnode.

        Cada VM tiene su propio registro de circuito en ovs2 (id derivado del slice, la VM y el circuito): una edición
        conecta o libera solo el de la VM agregada o quitada. Una VM que ya tenía Internet conserva su circuito."""
        cfg = (self.cfg.get('central_fabric') or {}).get('openstack') or {}
        external = cfg.get('external_tag')
        require(cfg.get('name') and external and cfg.get('external_circuit') and cfg.get('physnet') and cfg.get('circuits'),
                'Internet en el modelo per_link requiere el circuito externo de ovs2 (g5ext)', 503)
        switch = cfg['name']
        row = db.execute('SELECT plan FROM slices WHERE id=?', (sid,)).fetchone()
        before = {vm['name']: vm for vm in json.loads(row[0])['vms']} if row else {}
        db.execute('DELETE FROM fabric_leases WHERE slice_id=?', (sid,))
        used = {r[0] for r in db.execute('SELECT tag FROM fabric_leases WHERE switch=?', (switch,))}
        for vm in plan['vms']:
            if not vm.get('internet'):
                continue
            require(vm.get('host'), 'La VM con Internet requiere un servidor resuelto por VM Placement', 409)
            old = before.get(vm['name'], {})
            keep = old.get('external_vlan') if old.get('host') == vm['host'] and old.get('internet') else None
            slot = next((s for s in cfg['circuits'] if s['host'] == vm['host'] and s['vlan'] not in used and
                         (keep is None or s['vlan'] == keep)), None)
            require(slot is not None, 'Falta un circuito libre hacia Internet en ' + vm['host'], 409)
            used.add(slot['vlan'])
            db.execute('INSERT INTO fabric_leases VALUES(?,?,?)', (switch, slot['vlan'], sid))
            vm['external_vlan'] = slot['vlan']
            # ovs2 deja una lápida al liberar un circuito: cada conexión nueva necesita un id nuevo.
            previous = old.get('inet_circuit') or {}
            connected = db.execute("SELECT 1 FROM resources WHERE slice_id=? AND kind='circuit' AND name=? "
                                   "AND external_id=? AND status='CREATED'", (sid, vm['name'], previous.get('id'))).fetchone()
            same = keep == slot['vlan'] and previous.get('attachment', {}).get('vlan') == slot['vlan'] and connected
            vm['inet_circuit'] = {'id': previous['id'] if same else uuid.uuid4().hex,
                                  'attachment': dict(host=vm['host'], port=slot['port'], vlan=slot['vlan'],
                                                     segment=external)}
        plan['fabric_physnet'] = cfg['physnet']

    def external_dns(self, subnet):
        """DNS de la red external para la subred del circuito (02/12: Alpine toma la IP fija del config drive y,
        sin DNS en esa subred, quedaba sin /etc/resolv.conf). Si external no tiene, el de la configuración."""
        return list((subnet or {}).get('dns_nameservers') or self.os_cfg.get('external_dns', ['8.8.8.8']))

    def connect_internet(self, ctx, plan):
        switch = self.cfg['central_fabric']['openstack']['name']
        for vm in plan['vms']:
            if vm.get('inet_circuit'):
                circuit = vm['inet_circuit']
                ctx.store.resource_pending(ctx.sid, 'circuit', vm['name'])
                self.backend.call(switch, 'circuit_connect', sid=circuit['id'], attachments=[circuit['attachment']])
                ctx.store.resource_set(ctx.sid, 'circuit', vm['name'], 'CREATED', circuit['id'])
        ctx.event('OS_INTERNET_CIRCUIT', ', '.join('%s: VLAN %d' % (vm['name'], vm['external_vlan'])
                                                   for vm in plan['vms'] if vm.get('inet_circuit')))

    def disconnect_internet(self, ctx, plan=None):
        """Libera los circuitos de Internet del diario que el plan ya no usa (todos si plan es None)."""
        keep = {vm['name']: vm['inet_circuit']['id'] for vm in (plan or {}).get('vms', []) if vm.get('inet_circuit')}
        rows = [r for r in ctx.store.resources(ctx.sid) if r['kind'] == 'circuit' and r['status'] != 'DELETED'
                and r['external_id'] and keep.get(r['name']) != r['external_id']]
        if rows:
            switch = self.cfg['central_fabric']['openstack']['name']
            for row in rows:
                self.backend.call(switch, 'circuit_disconnect', sid=row['external_id'])
                ctx.store.resource_set(ctx.sid, 'circuit', row['name'], 'DELETED')

    # ---- acceso desde fuera (EX2-R5-I-05) ---------------------------------------------------------
    @property
    def edge(self):
        return self.cfg.get('edge') or {}

    @staticmethod
    def ssh_sources(plan, vm):
        """Orígenes externos de las reglas de entrada de la VM que permiten TCP 22 (los de sus propios enlaces no)."""
        inside = [ipaddress.ip_network(n['cidr']) for n in plan['networks'] if n.get('cidr')]
        found = set()
        for r in vm.get('inbound_rules', []):
            if r['protocol'] in ('tcp', 'all') and r.get('port_min', 1) <= 22 <= r.get('port_max', 65535):
                net = ipaddress.ip_network(r['cidr'])
                if not any(net.subnet_of(i) for i in inside):
                    found.add(str(net))
        return sorted(found)

    def reserve_edge(self, db, sid, plan):
        """Una VM con Internet y una regla de entrada TCP 22 desde fuera del slice queda publicada por SSH en la
        puerta del grupo (<public_ip>:<puerto>), como en el testbed del curso (ssh -p 58xx al gateway).

        Cada VM conserva su puerto al editar el slice. Puertos únicos entre slices (tabla ports, protocolo edge/tcp)."""
        if not self.edge:
            return
        row = db.execute('SELECT plan FROM slices WHERE id=?', (sid,)).fetchone()
        before = {vm['name']: vm.get('edge_ssh', {}).get('port') for vm in json.loads(row[0])['vms']} if row else {}
        db.execute("DELETE FROM ports WHERE slice_id=? AND protocol='edge/tcp'", (sid,))
        used = {r[0] for r in db.execute("SELECT port FROM ports WHERE protocol='edge/tcp'")}
        low, high = self.edge['port_range']
        for vm in plan['vms']:
            vm.pop('edge_ssh', None)
            sources = self.ssh_sources(plan, vm) if vm.get('internet') else []
            if not sources:
                continue
            port = before.get(vm['name'])
            if port is None or port in used or not low <= port <= high:
                port = next((p for p in range(low, high + 1) if p not in used), None)
            require(port is not None, 'Sin puerto libre en la puerta del grupo para SSH', 409)
            used.add(port)
            db.execute("INSERT INTO ports VALUES('edge/tcp',?,?)", (port, sid))
            vm['edge_ssh'] = {'port': port, 'sources': sources}

    def publish_edge(self, ctx, plan, addresses):
        """Aplica en la puerta el conjunto completo de reenvíos del slice (o los quita si ya no hay)."""
        if not self.edge:
            return
        forwards = [{'protocol': 'tcp', 'port': vm['edge_ssh']['port'], 'to_ip': addresses[vm['name']], 'to_port': 22,
                     'sources': vm['edge_ssh']['sources']} for vm in plan['vms'] if vm.get('edge_ssh')]
        if not forwards:
            self.unpublish_edge(ctx)
            return
        ctx.store.resource_pending(ctx.sid, 'edge', 'ssh')
        self.backend.call(self.edge['name'], 'edge_publish', sid=ctx.sid, forwards=forwards)
        ctx.store.resource_set(ctx.sid, 'edge', 'ssh', 'CREATED', self.edge['name'])
        for f, vm in zip(forwards, [v for v in plan['vms'] if v.get('edge_ssh')]):
            ctx.event('SSH', '%s → %s:%d (desde %s)' % (vm['name'], self.edge['public_ip'], f['port'],
                                                         ', '.join(f['sources'])))

    def unpublish_edge(self, ctx):
        if any(r['kind'] == 'edge' and r['status'] != 'DELETED' for r in ctx.store.resources(ctx.sid)):
            require(self.edge, 'Falta la puerta del grupo en cluster.json para cerrar el acceso SSH', 503)
            self.backend.call(self.edge['name'], 'edge_unpublish', sid=ctx.sid)
            ctx.store.resource_set(ctx.sid, 'edge', 'ssh', 'DELETED')

    # ---- utilidades -----------------------------------------------------------------------
    @property
    def per_link(self):
        """Modelo LAB3/LAB5: una red Neutron por enlace (VLAN del rango tenant), sin circuitos en OVS2.

        Dos VMs del mismo enlace en un compute se conmutan en su br-int; en computes distintos
        la VLAN de la red cruza el switch entre workers. Las reglas por VM pasan a security groups.
        """
        return self.os_cfg.get('network_model') == 'per_link'

    def scope_nodes(self):
        switch = (self.cfg.get('central_fabric', {}).get('openstack') or {}).get('name')
        require(switch, 'Falta el switch central de OpenStack para limitar broadcasts', 503)
        return switch, sorted(self.os_cfg.get('computes', {}))

    def scope(self, ctx, plan, placed, subnets, macs):
        """EX2-R5-I-06: la VLAN de cada enlace solo llega a los computes que tienen VMs en él.

        En un compute, la VLAN de un enlace sin VMs en otros computes no sale por su uplink. En el switch central,
        el puerto de cada compute solo transporta las VLAN de enlaces que ese compute comparte con otro. Así el
        broadcast de un enlace no cruza enlaces físicos que no lo necesitan (y no confunde su aprendizaje de MAC)."""
        switch, computes = self.scope_nodes()
        hosts = {}
        for vm in plan['vms']:
            for nic in vm['nics']:
                hosts.setdefault(nic['network'], set()).add(placed[vm['name']])
        segment = {}
        for name in hosts:
            net = self.call('GET', 'network', '/v2.0/networks/' + subnets[name][0])['network']
            require(net.get('provider:network_type') == 'vlan' and net.get('provider:segmentation_id'),
                    'Neutron no informó la VLAN del enlace ' + name, 503)
            segment[name] = net['provider:segmentation_id']
        require(set().union(*hosts.values()) <= set(computes), 'Hay VMs en computes sin agente G5', 503)
        on_switch = {c: sorted(segment[n] for n, hs in hosts.items() if c not in hs or len(hs) == 1) for c in computes}
        on_compute = {c: sorted(segment[n] for n, hs in hosts.items() if hs == {c}) for c in computes}
        self.backend.call(switch, 'vlan_scope', sid=ctx.sid, blocked=on_switch)
        if self.os_cfg.get('mac_alias', True):
            self.alias(ctx, plan, placed, macs)
        for c in computes:
            if on_compute[c]:
                self.backend.call(c, 'vlan_scope', sid=ctx.sid, blocked={'uplink': on_compute[c]})
        ctx.event('OS_SCOPE', '; '.join('%s: %s' % (n, '+'.join(sorted(hs))) for n, hs in sorted(hosts.items())))

    @staticmethod
    def switch_capable(plan):
        """VMs que pueden conmutar y sus enlaces «sin IP» (Ex2 paso 15.b: el alumno arma OVS a mano en VM4).

        No hace falta marcar la VM: toda VM con dos o más enlaces sin IP queda preparada (sin antispoofing en esos
        puertos y con alias de MAC en su compute). La marca ovs_bridge solo agrega la instalación automática."""
        l2 = {n['name'] for n in plan['networks'] if 'cidr' not in n}
        capable = {}
        for vm in plan['vms']:
            nets = sorted({nic['network'] for nic in vm['nics'] if nic['network'] in l2})
            if vm.get('ovs_bridge') or len(nets) >= 2:
                capable[vm['name']] = nets
        return capable

    def alias(self, ctx, plan, placed, macs):
        """Caso D: una VM que conmuta reenvía tramas de vecinas ubicadas en otro compute.

        Esas tramas salen otra vez por el uplink del compute de esa VM, y la red física (que aprende MAC sin
        separar VLAN) vería la misma MAC en dos puertos. El agente de ese compute les pone un alias al salir y
        lo quita al volver. Si la VM no llega a conmutar, el alias no se usa: solo afecta a tramas que ella reenvía."""
        by_host = {}
        capable = self.switch_capable(plan)
        for switch in (vm for vm in plan['vms'] if vm['name'] in capable):
            host, nets = placed[switch['name']], set(capable[switch['name']])
            for vm in plan['vms']:
                if placed[vm['name']] != host:
                    by_host.setdefault(host, set()).update(
                        macs[vm['name'], nic['network']] for nic in vm['nics']
                        if nic['network'] in nets and (vm['name'], nic['network']) in macs)
        for host, found in sorted(by_host.items()):
            if found:
                self.backend.call(host, 'mac_alias', sid=ctx.sid, macs=sorted(found))
                ctx.event('OS_MAC_ALIAS', '%s: %d MAC de vecinas remotas' % (host, len(found)))

    # ---- edición de un slice desplegado (R1B-I-13) ----------------------------------------------------
    supports_update = True
    FIXED = ('image', 'vcpus', 'memory_mb', 'disk_gb', 'host', 'zone', 'internet', 'ovs_bridge')

    def check_update(self, old_plan, spec):
        """Se pueden agregar y quitar VMs y enlaces, y cambiar reglas. Una VM existente conserva su capacidad,
        imagen, servidor, salida a Internet y rol de switch (cambiarlos exige recrearla: quitarla y agregarla)."""
        require(self.per_link, 'Editar slices desplegados requiere network_model per_link', 409)
        require(spec['name'] == old_plan['name'], 'No se puede cambiar el nombre de un slice desplegado', 409)
        require(spec.get('guest') == old_plan.get('guest'), 'Las credenciales de las VMs no se cambian al editar', 409)
        old_vms = {vm['name']: vm for vm in old_plan['vms']}
        for vm in spec['vms']:
            before = old_vms.get(vm['name'])
            if before:
                changed = [f for f in self.FIXED if vm.get(f) != before.get(f) and not (f == 'host' and not vm.get(f))]
                require(not changed, 'La VM %s ya existe: no se puede cambiar %s (quítela y agréguela con otro nombre)'
                        % (vm['name'], ', '.join(changed)), 409)
        old_nets = {n['name']: n for n in old_plan['networks']}
        for net in spec['networks']:
            if net['name'] in old_nets:
                require(net.get('cidr') == old_nets[net['name']].get('cidr'),
                        'El enlace %s ya existe: no se puede cambiar su subred' % net['name'], 409)

    def expected(self, plan):
        """Claves del diario que el plan necesita, por tipo de recurso."""
        inet = '..inet' if 'project_marker' in plan else '.inet'
        keys = {'server': {vm['name'] for vm in plan['vms']},
                'port': {'%s.%s' % (vm['name'], nic['network']) for vm in plan['vms'] for nic in vm['nics']} |
                        {vm['name'] + inet for vm in plan['vms'] if vm.get('internet')} |
                        {vm['name'] + '..external' for vm in plan['vms'] if vm.get('external_vlan')},
                'network': {n['name'] for n in plan['networks']} |
                           {'c%d' % vm['external_vlan'] for vm in plan['vms'] if vm.get('external_vlan')},
                'security_group': {'rules-' + vm['name'] for vm in plan['vms'] if 'inbound_rules' in vm} |
                                  {'filtered' if 'inbound_rules' in vm else 'internet' for vm in plan['vms'] if vm.get('internet')}}
        keys['subnet'] = keys['network']
        return keys

    def prune(self, plan, ctx, kinds):
        """Borra los recursos del diario que el plan ya no usa (en el orden de DELETE_ORDER)."""
        keys = self.expected(plan)
        journal = [r for r in ctx.store.resources(ctx.sid) if r['status'] != 'DELETED' and r['kind'] in kinds
                   and r['name'] not in keys[r['kind']]]
        servers = {r['name']: r['external_id'] for r in ctx.store.resources(ctx.sid)
                   if r['kind'] == 'server' and r['status'] != 'DELETED'}
        project = next((r['external_id'] for r in ctx.store.resources(ctx.sid) if r['kind'] == 'project'), None)
        mine = 'g5-%s-' % ctx.sid[:8]

        def stray_ports(**query):
            # Puertos del slice fuera del diario (p. ej. una NIC de Internet reemplazada): se borran con su VM o grupo.
            found = self.call('GET', 'network', '/v2.0/ports?' + urllib.parse.urlencode(query))['ports']
            return [x for x in found if x.get('name', '').startswith(mine)]

        def drop(port_ids):
            for port_id in port_ids:
                try:
                    self.call('DELETE', 'network', '/v2.0/ports/' + port_id)
                except OpenStackError as exc:
                    if exc.status != 404:
                        raise
        paths = {'server': ('compute', '/servers/'), 'port': ('network', '/v2.0/ports/'),
                 'security_group': ('network', '/v2.0/security-groups/'),
                 'subnet': ('network', '/v2.0/subnets/'), 'network': ('network', '/v2.0/networks/')}
        for kind in DELETE_ORDER:
            for row in (r for r in journal if r['kind'] == kind):
                rid = row['external_id']
                if rid and kind == 'port':
                    owner = servers.get(row['name'].split('.', 1)[0])
                    if owner and row['name'].split('.', 1)[0] in keys['server']:
                        try:   # la VM sigue: primero se desconecta la NIC en Nova
                            self.call('DELETE', 'compute', '/servers/%s/os-interface/%s' % (owner, rid))
                        except OpenStackError as exc:
                            if exc.status != 404:
                                raise
                if rid:
                    service, path = paths[kind]
                    attached = [x['id'] for x in stray_ports(device_id=rid)] if kind == 'server' else []
                    try:
                        self.call('DELETE', service, path + rid)
                    except OpenStackError as exc:
                        if exc.status == 409 and kind == 'security_group' and project:
                            drop([x['id'] for x in stray_ports(project_id=project)
                                  if rid in (x.get('security_groups') or []) and not x.get('device_id')])
                            self.call('DELETE', service, path + rid)
                        elif exc.status != 404:
                            raise
                    if kind == 'server':
                        self.wait_gone(ctx, rid)
                        drop(attached)
                ctx.store.resource_set(ctx.sid, kind, row['name'], 'DELETED')
                ctx.event('OS_DELETED', '%s %s' % (kind, row['name']))

    def update(self, plan, ctx):
        self.unscope(plan)   # el límite de broadcasts y los alias se recalculan con la ubicación nueva
        self.prune(plan, ctx, ('server', 'port'))
        self.disconnect_internet(ctx, plan)
        detail = self.deploy(plan, ctx, update=True)
        self.prune(plan, ctx, ('security_group', 'subnet', 'network'))
        return 'Edición aplicada. ' + detail

    def unscope(self, plan):
        if self.per_link and self.os_cfg.get('broadcast_scope'):
            switch, computes = self.scope_nodes()
            for node in [switch] + computes:
                self.backend.call(node, 'vlan_unscope', sid=plan['id'])
            if self.os_cfg.get('mac_alias', True):
                for node in computes:
                    self.backend.call(node, 'mac_unalias', sid=plan['id'])

    def call(self, method, service, path, body=None, project_id=None, headers=None):
        return self.session.request(method, service, path, body, project_id, headers)[1]

    def find(self, service, path, key, scope=None, **query):
        """Busca por filtros de query; `scope` es el proyecto del token, `project_id` un filtro más."""
        items = self.call('GET', service, path + '?' + urllib.parse.urlencode(query), project_id=scope)[key]
        require(len(items) <= 1, 'Más de un recurso %s con %s' % (key, query), 409)
        return items[0] if items else None

    def ensure(self, ctx, kind, name, lookup, create):
        """Crea un recurso una sola vez: diario PENDING -> búsqueda por nombre -> POST -> CREATED."""
        row = ctx.store.resource_pending(ctx.sid, kind, name)
        found = lookup()
        if found is None:
            found = create()
            ctx.event('OS_CREATED', '%s %s' % (kind, name))
        if row['external_id'] != found['id'] or row['status'] == 'PENDING':
            ctx.store.resource_set(ctx.sid, kind, name, 'CREATED', found['id'])
        return found

    @staticmethod
    def owns_project(plan, project):
        if 'project_marker' in plan:
            return project.get('description') == plan['project_marker']
        # Plan anterior: el nombre de Keystone incluía el UUID del slice.
        return project['name'] == 'g5-' + plan['id']

    def domain_id(self):
        domain = self.find('identity', '/domains', 'domains', name=self.os_cfg.get('domain', 'Cloud'))
        require(domain, 'Dominio Keystone inexistente', 503)
        return domain['id']

    def flavor(self, vm):
        for f in self.call('GET', 'compute', '/flavors/detail')['flavors']:
            if (f['vcpus'], f['ram'], f['disk']) == (vm['vcpus'], vm['memory_mb'], vm['disk_gb']):
                return f['id']
        name = 'g5-%dc-%dm-%dg' % (vm['vcpus'], vm['memory_mb'], vm['disk_gb'])
        require(self.os_cfg.get('create_flavors', False),
                'No existe flavor %s y create_flavors está deshabilitado' % name, 409)
        body = {'flavor': {'name': name, 'vcpus': vm['vcpus'], 'ram': vm['memory_mb'], 'disk': vm['disk_gb']}}
        return self.call('POST', 'compute', '/flavors', body)['flavor']['id']

    def image(self, name):
        images = [i for i in self.call('GET', 'image', '/v2/images?' + urllib.parse.urlencode({'name': name}))['images']
                  if i['status'] == 'active']
        require(len(images) == 1, 'Imagen Glance inexistente o ambigua: ' + name, 409)
        return images[0]['id']

    def parallel(self, functions):
        errors = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.os_cfg.get('parallel_servers', 3)) as pool:
            for future in [pool.submit(fn) for fn in functions]:
                try:
                    future.result()
                except Exception as exc:
                    errors.append(exc)
        if errors:
            raise OpenStackError('; '.join(str(x) for x in errors))

    def wait_server(self, ctx, server_id, project_id, wanted):
        deadline = time.monotonic() + self.os_cfg.get('server_timeout', 300)
        while True:
            server = self.call('GET', 'compute', '/servers/' + server_id, project_id=project_id)['server']
            if server['status'] == wanted:
                return server
            require(server['status'] != 'ERROR', 'Nova marcó ERROR en %s: %s' % (
                server['name'], server.get('fault', {}).get('message', 'sin detalle')), 503)
            require(time.monotonic() < deadline, 'Timeout esperando %s en %s' % (wanted, server['name']), 503)
            ctx.wait(self.os_cfg.get('poll_interval', 2))

    # ---- despliegue -----------------------------------------------------------------------
    def deploy(self, plan, ctx, update=False):
        admin = self.session.user()
        domain = self.domain_id()
        def lookup():
            existing = self.find('identity', '/projects', 'projects', name=plan['project_name'], domain_id=domain)
            if existing:
                require(self.owns_project(plan, existing), 'El nombre de proyecto OpenStack ya está ocupado', 409)
            return existing

        project = self.ensure(ctx, 'project', plan['project_name'],
                              lookup,
                              lambda: self.call('POST', 'identity', '/projects', {'project': {
                                  'name': plan['project_name'], 'domain_id': domain, 'description': plan.get('project_marker', 'G5 slice ' + plan['name'])}})['project'])
        pid = project['id']
        role = self.find('identity', '/roles', 'roles', name=self.os_cfg.get('role', 'admin'))
        require(role, 'Rol Keystone inexistente', 503)
        self.call('PUT', 'identity', '/projects/%s/users/%s/roles/%s' % (pid, admin['id'], role['id']))
        ctx.event('OS_PROJECT', plan['project_name'])

        filler = placeholder_cidrs(plan['networks'], self.os_cfg.get('placeholder_pool', PLACEHOLDER_POOL), plan['vms'])
        external, groups = (self.external_access(ctx, plan, pid) if any(v.get('internet') for v in plan['vms'])
                            else (None, {}))
        subnets = {}
        def network(key, cidr, vlan=None, gateway=None, dns=()):
            name = 'g5-%s-%s' % (ctx.sid[:8], key)
            body = {'name': name, 'port_security_enabled': False}
            if vlan is not None:
                body.update({'provider:network_type': 'vlan', 'provider:physical_network': plan['fabric_physnet'],
                             'provider:segmentation_id': vlan})
            n = self.ensure(ctx, 'network', key,
                            lambda: self.find('network', '/v2.0/networks', 'networks', pid, name=name, project_id=pid),
                            lambda: self.call('POST', 'network', '/v2.0/networks', {'network': body}, pid)['network'])
            if vlan is not None:
                require(n.get('provider:segmentation_id') == vlan and n.get('provider:physical_network') == plan['fabric_physnet'],
                        'Neutron no confirmó el circuito VLAN solicitado', 503)
            subnet = self.ensure(ctx, 'subnet', key,
                                 lambda: self.find('network', '/v2.0/subnets', 'subnets', pid, name=name, network_id=n['id']),
                                 lambda: self.call('POST', 'network', '/v2.0/subnets', {'subnet': {
                                     'name': name, 'network_id': n['id'], 'ip_version': 4, 'cidr': cidr,
                                     'gateway_ip': gateway, 'enable_dhcp': False,
                                     **({'dns_nameservers': list(dns)} if dns else {})}}, pid)['subnet'])
            return n['id'], subnet['id']

        cidrs = {n['name']: n.get('cidr') or filler[n['name']] for n in plan['networks']}
        circuit_ips = {}
        external_subnet = None
        if plan.get('fabric'):
            # Una red provider por NIC: br-int del compute nunca tiene dos VMs en la misma red.
            # Neutron ve subredes independientes: reservar IPs únicas en el segmento lógico completo.
            reserved = {name: {nic['ip'] for vm in plan['vms'] for nic in vm['nics']
                               if nic['network'] == name and 'ip' in nic} for name in cidrs}
            candidates_by_net = {name: (str(ip) for ip in ipaddress.ip_network(cidr).hosts()) for name, cidr in cidrs.items()}
            external_subnet = None
            if external:
                candidates = self.call('GET', 'network', '/v2.0/subnets?network_id=' + external)['subnets']
                available = [s for s in candidates if s.get('enable_dhcp') and ':' not in s['cidr']]
                require(len(available) == 1, 'Se requiere una subred IPv4 con DHCP en la red externa', 503)
                external_subnet = available[0]
            for vm in plan['vms']:
                for nic in vm['nics']:
                    v = nic['wire_vlan']
                    key = nic['network']
                    address = nic.get('ip') or next((ip for ip in candidates_by_net[key] if ip not in reserved[key]), None)
                    require(address, 'Sin IP disponible en ' + key, 409)
                    circuit_ips[v] = address
                    subnets[v] = network('c%d' % v, cidrs[key], v)
                if vm.get('internet'):
                    v = vm['external_vlan']
                    subnets[v] = network('c%d' % v, external_subnet['cidr'], v, external_subnet.get('gateway_ip'), self.external_dns(external_subnet))
            fabric.connect(self.backend, plan)
        else:
            for key, cidr in cidrs.items():
                subnets[key] = network(key, cidr)
            if any(vm.get('inet_circuit') for vm in plan['vms']):   # per_link: Internet por circuito hacia g5ext
                candidates = self.call('GET', 'network', '/v2.0/subnets?network_id=' + external)['subnets']
                available = [s for s in candidates if s.get('enable_dhcp') and ':' not in s['cidr']]
                require(len(available) == 1, 'Se requiere una subred IPv4 con DHCP en la red externa', 503)
                external_subnet = available[0]
                for vm in plan['vms']:
                    if vm.get('inet_circuit'):
                        v = vm['external_vlan']
                        subnets[v] = network('c%d' % v, external_subnet['cidr'], v, external_subnet.get('gateway_ip'), self.external_dns(external_subnet))
                self.connect_internet(ctx, plan)
        ctx.event('OS_NETWORKS', ', '.join(sorted(cidrs)))
        if filler:
            ctx.event('OS_UNADDRESSED', ', '.join('%s (relleno %s)' % kv for kv in sorted(filler.items())))

        def server(vm):
            ports, inet_mtu, unaddressed = [], None, []
            rules = self.rules_group(ctx, pid, vm) if self.per_link and 'inbound_rules' in vm else None
            if vm.get('internet'):  # primera NIC: DHCP de la red provider, ruta por defecto y acceso por la VPN
                inet_net = external
                inet_body = {'name': vm['inet_os_name'], 'port_security_enabled': True,
                             'security_groups': [rules or groups['inbound_rules' in vm]]}
                if vm.get('external_vlan'):
                    # IPAM y DHCP siguen en la red external compartida. La reserva no se conecta a Nova.
                    lease_key = vm['name'] + '..external'
                    lease_name = 'g5-%s-%s' % (ctx.sid[:8], lease_key)
                    lease = self.ensure(ctx, 'port', lease_key,
                                        lambda: self.find('network', '/v2.0/ports', 'ports', pid, name=lease_name,
                                                          network_id=external),
                                        lambda: self.call('POST', 'network', '/v2.0/ports', {'port': {
                                            'name': lease_name, 'network_id': external, 'fixed_ips': [
                                                {'subnet_id': external_subnet['id']}]}}, pid)['port'])
                    inet_net, subnet_id = subnets[vm['external_vlan']]
                    inet_body.update(mac_address=lease['mac_address'], fixed_ips=[
                        {'ip_address': lease['fixed_ips'][0]['ip_address'], 'subnet_id': subnet_id}])
                inet_body['network_id'] = inet_net
                inet_key = vm['name'] + ('..inet' if 'project_marker' in plan else '.inet')
                port = self.ensure(ctx, 'port', inet_key,
                                   lambda: self.find('network', '/v2.0/ports', 'ports', pid, name=vm['inet_os_name'], network_id=inet_net),
                                   lambda: self.call('POST', 'network', '/v2.0/ports', {'port': inet_body}, pid)['port'])
                if vm.get('external_vlan'):
                    require(port['mac_address'].lower() == lease['mac_address'].lower() and
                            any(f['ip_address'] == lease['fixed_ips'][0]['ip_address'] for f in port['fixed_ips']),
                            'El puerto de Internet no coincide con su reserva DHCP', 503)
                ports.append({'port': port['id']})
                if port.get('fixed_ips'):
                    addresses[vm['name']] = port['fixed_ips'][0]['ip_address']
                if vm.get('external_vlan') or (self.os_cfg.get('external_mtu', 1400) and port.get('mac_address')):
                    # Ubuntu: la red del circuito no tiene gateway; la ruta por defecto va explícita (29/11, n2)
                    gateway = (external_subnet or {}).get('gateway_ip') if vm.get('external_vlan') else None
                    inet_mtu = (port['mac_address'].lower(), int(self.os_cfg.get('external_mtu', 1400)), gateway,
                                (self.external_dns(external_subnet) if gateway else [None])[0])
            switching = set(self.switch_capable(plan).get(vm['name'], ()))
            for nic in vm['nics']:
                net_id, subnet_id = subnets[nic.get('wire_vlan', nic['network'])]
                body = {'port': {'name': nic['os_name'], 'network_id': net_id, 'port_security_enabled': False}}
                if rules and nic['network'] not in switching:
                    # Las IPs de enlaces sin direccionar las pone el alumno: se filtra por regla, no por IP fija.
                    # Un enlace sin IP de una VM que puede conmutar reenvía MACs ajenas: sin anti-spoofing.
                    body['port'].update(port_security_enabled=True, security_groups=[rules],
                                        allowed_address_pairs=[{'ip_address': '0.0.0.0/0'}])
                address = circuit_ips.get(nic.get('wire_vlan'), nic.get('ip'))
                if address:
                    body['port']['fixed_ips'] = [{'subnet_id': subnet_id, 'ip_address': address}]
                port = self.ensure(ctx, 'port', '%s.%s' % (vm['name'], nic['network']),
                                   lambda: self.find('network', '/v2.0/ports', 'ports', pid, name=nic['os_name'], network_id=net_id),
                                   lambda: self.call('POST', 'network', '/v2.0/ports', body, pid)['port'])
                if update:   # una VM existente pudo ganar o perder sus reglas: el puerto adopta las del plan nuevo
                    want = body['port']
                    now = (bool(port.get('port_security_enabled')), sorted(port.get('security_groups') or []))
                    if now != (want['port_security_enabled'], sorted(want.get('security_groups', []))):
                        port = self.call('PUT', 'network', '/v2.0/ports/' + port['id'], {'port': {
                            'port_security_enabled': want['port_security_enabled'],
                            'security_groups': want.get('security_groups', []),
                            'allowed_address_pairs': want.get('allowed_address_pairs', [])}}, pid)['port']
                ports.append({'port': port['id']})
                if port.get('mac_address'):
                    macs[vm['name'], nic['network']] = port['mac_address'].lower()
                if nic['network'] in filler and port.get('mac_address'):
                    unaddressed.append(port['mac_address'].lower())
            if vm.get('ovs_bridge'):
                require(len(unaddressed) == len(vm['nics']), 'Falta la MAC de un puerto OVS', 503)
            image, flavor = self.image(vm['image']), self.flavor(vm)
            # Con credenciales: cloud-init crea el usuario y, desde el config drive, configura todas las NICs
            # (sin router no hay servicio de metadatos; la IP fija del puerto llega en network_data.json).
            # La NIC de salida usa un MTU menor que el anunciado por la red provider (ver guest.mtu_commands).
            boot = ({'user_data': user_data(plan['guest'], vm['name'], inet_mtu, unaddressed,
                                              vm.get('ovs_bridge', False), vm.get('internet', False),
                                              is_alpine(vm['image'])), 'config_drive': True}
                    if plan.get('guest') else {})
            created = self.ensure(ctx, 'server', vm['name'],
                                  lambda: self.find('compute', '/servers', 'servers', pid, name='^%s$' % vm['os_name']),
                                  lambda: self.call('POST', 'compute', '/servers', {'server': dict({
                                      'name': vm['os_name'], 'imageRef': image, 'flavorRef': flavor, 'networks': ports},
                                      **boot,
                                      # host forzado: "<zona>:<compute>" (requiere rol admin en el proyecto)
                                      **({'availability_zone': vm.get('zone', 'nova') + ':' + vm['host']} if vm.get('host') else {}))}, pid)['server'])
            current = self.call('GET', 'compute', '/servers/' + created['id'], project_id=pid)['server']
            if current['status'] == 'SHUTOFF':  # 'start' reutiliza deploy sobre VMs detenidas
                self.call('POST', 'compute', '/servers/%s/action' % created['id'], {'os-start': None}, pid)
            active = self.wait_server(ctx, created['id'], pid, 'ACTIVE')
            if update:   # enlaces nuevos de una VM que ya existía: se conectan en caliente
                attached = {i['port_id'] for i in self.call('GET', 'compute', '/servers/%s/os-interface' % created['id'],
                                                            project_id=pid)['interfaceAttachments']}
                for item in ports:
                    if item['port'] not in attached:
                        self.call('POST', 'compute', '/servers/%s/os-interface' % created['id'],
                                  {'interfaceAttachment': {'port_id': item['port']}}, pid)
                        ctx.event('OS_NIC_ATTACHED', '%s: NIC nueva (configurarla dentro de la VM)' % vm['name'])
            ctx.store.resource_set(ctx.sid, 'server', vm['name'], 'ACTIVE')
            placed[vm['name']] = active.get('OS-EXT-SRV-ATTR:host', '?')
            if plan.get('fabric'):
                require(placed[vm['name']] == vm['host'], 'Nova ubicó la VM fuera del circuito reservado', 503)
        placed, macs, addresses = {}, {}, {}
        started = time.monotonic()
        self.parallel([lambda vm=vm: server(vm) for vm in plan['vms']])
        detail = ', '.join('%s@%s' % (k, placed[k]) for k in sorted(placed))
        ctx.event('OS_PLACED', detail)
        # R3-I-04: las VMs se crean en paralelo (hasta parallel_servers a la vez).
        ctx.event('OS_PARALLEL', '%d VMs en %.1f s, hasta %d en paralelo' % (
            len(plan['vms']), time.monotonic() - started, self.os_cfg.get('parallel_servers', 3)))
        if self.per_link and self.os_cfg.get('broadcast_scope'):
            self.scope(ctx, plan, placed, subnets, macs)
        self.publish_edge(ctx, plan, addresses)
        return 'Instancias ACTIVE en Nova: ' + detail

    def external_access(self, ctx, plan, pid):
        """Conserva anti-spoofing y el límite de orígenes del operador en la NIC externa."""
        name = self.os_cfg.get('external_network', 'external')
        sources = self.os_cfg.get('external_allowed_sources', ['0.0.0.0/0'])
        network = self.find('network', '/v2.0/networks', 'networks', name=name)
        require(network, 'No existe la red provider %s para la salida a Internet (R5)' % name, 409)
        groups = {}
        for filtered in sorted({'inbound_rules' in vm for vm in plan['vms'] if vm.get('internet')}):
            key = 'filtered' if filtered else 'internet'
            group_name = 'g5-%s-%s' % (ctx.sid[:8], key) if filtered else plan['security_group']
            groups[filtered] = self.external_group(ctx, pid, key, group_name, sources, filtered)
        ctx.event('OS_INTERNET', '%s: %s' % (name, ', '.join(v['name'] for v in plan['vms'] if v.get('internet'))))
        return network['id'], groups

    def rules_group(self, ctx, pid, vm):
        """Security group con exactamente las reglas inbound/outbound de la VM (modelo per_link)."""
        key = 'rules-' + vm['name']
        name = 'g5-%s-%s' % (ctx.sid[:8], key)
        group = self.ensure(ctx, 'security_group', key,
                            lambda: self.find('network', '/v2.0/security-groups', 'security_groups', pid,
                                              name=name, project_id=pid),
                            lambda: self.call('POST', 'network', '/v2.0/security-groups', {'security_group': {
                                'name': name, 'description': 'G5 reglas de ' + vm['name']}}, pid)['security_group'])
        wanted = {}
        for direction, field in (('ingress', 'inbound_rules'), ('egress', 'outbound_rules')):
            for r in vm[field]:
                protocol = None if r['protocol'] == 'all' else r['protocol']
                wanted[(direction, 'IPv4', protocol, r.get('port_min'), r.get('port_max'), r['cidr'])] = r
        if vm.get('edge_ssh') and self.edge.get('source_ip'):
            # La puerta enmascara el origen: la VM ve la IP interna del gateway, que ya filtró por origen.
            wanted[('ingress', 'IPv4', 'tcp', 22, 22, self.edge['source_ip'] + '/32')] = None
        rules = self.call('GET', 'network', '/v2.0/security-group-rules?security_group_id=' + group['id'],
                          project_id=pid)['security_group_rules']
        present = set()
        for r in rules:
            prefix = r.get('remote_ip_prefix') or ('0.0.0.0/0' if r.get('ethertype') == 'IPv4' else '::/0')
            k = (r.get('direction'), r.get('ethertype'), r.get('protocol'), r.get('port_range_min'),
                 r.get('port_range_max'), prefix)
            if k in wanted and not r.get('remote_group_id'):
                present.add(k)
            else:  # p. ej. las reglas egress por defecto que Neutron agrega al grupo
                self.call('DELETE', 'network', '/v2.0/security-group-rules/' + r['id'], project_id=pid)
        for (direction, ethertype, protocol, low, high, cidr) in sorted(set(wanted) - present, key=str):
            rule = {'security_group_id': group['id'], 'direction': direction, 'ethertype': ethertype,
                    'remote_ip_prefix': cidr}
            if protocol:
                rule['protocol'] = protocol
            if low is not None:
                rule.update(port_range_min=low, port_range_max=high)
            self.call('POST', 'network', '/v2.0/security-group-rules', {'security_group_rule': rule}, pid)
        return group['id']

    def external_group(self, ctx, pid, key, group_name, sources, filtered):
        group = self.ensure(ctx, 'security_group', key,
                            lambda: self.find('network', '/v2.0/security-groups', 'security_groups', pid,
                                              name=group_name, project_id=pid),
                            lambda: self.call('POST', 'network', '/v2.0/security-groups', {'security_group': {
                                'name': group_name, 'description': 'G5 acceso externo ' + key}},
                                pid)['security_group'])
        rules = self.call('GET', 'network', '/v2.0/security-group-rules?security_group_id=' + group['id'],
                          project_id=pid)['security_group_rules']
        if filtered and not any(r.get('direction') == 'egress' and r.get('ethertype') == 'IPv4' and
                                not r.get('protocol') and not r.get('remote_group_id') and
                                not r.get('remote_address_group_id') and r.get('remote_ip_prefix') in (None, '0.0.0.0/0')
                                for r in rules):
            self.call('POST', 'network', '/v2.0/security-group-rules', {'security_group_rule': {
                'security_group_id': group['id'], 'direction': 'egress', 'ethertype': 'IPv4',
                'remote_ip_prefix': '0.0.0.0/0'}}, pid)
        present = {(r.get('protocol'), r.get('port_range_min'), r.get('remote_ip_prefix') or '0.0.0.0/0')
                   for r in rules if r.get('direction') == 'ingress' and r.get('ethertype') == 'IPv4'
                   and not r.get('remote_group_id') and not r.get('remote_address_group_id')}
        for source in sources:
            # En circuitos filtrados, OVS2 ya aplica la política individual de cada VM.
            for protocol, port in ([(None, None)] if filtered else INGRESS):
                if (protocol, port, source) in present:
                    continue
                rule = {'security_group_id': group['id'], 'direction': 'ingress', 'ethertype': 'IPv4',
                                'remote_ip_prefix': source}
                if protocol:
                    rule['protocol'] = protocol
                if port:
                    rule.update(port_range_min=port, port_range_max=port)
                self.call('POST', 'network', '/v2.0/security-group-rules', {'security_group_rule': rule}, pid)
        return group['id']

    # ---- borrado ------------------------------------------------------------------------------
    def cleanup(self, plan, ctx):
        self.unpublish_edge(ctx)   # primero se cierra el acceso desde fuera
        journal = {(r['kind'], r['name']): r for r in ctx.store.resources(ctx.sid)}
        project = journal.get(('project', plan['project_name']))
        pid = project and project['external_id']
        if not pid:
            found = self.find('identity', '/projects', 'projects', name=plan['project_name'], domain_id=self.domain_id())
            pid = found['id'] if found and self.owns_project(plan, found) else None
        if not pid:
            fabric.disconnect(self.backend, plan)
            self.disconnect_internet(ctx)
            self.unscope(plan)
            for key, row in journal.items():
                ctx.store.resource_set(ctx.sid, key[0], key[1], 'DELETED')
            return
        port_names = {v['name'] + '.' + n['network']: n['os_name'] for v in plan['vms'] for n in v['nics']}
        for vm in plan['vms']:
            if vm.get('internet'):
                port_names[vm['name'] + ('..inet' if 'project_marker' in plan else '.inet')] = vm['inet_os_name']
                key = vm['name'] + '..external'
                port_names[key] = 'g5-%s-%s' % (ctx.sid[:8], key)
        lookups = {
            'server': lambda r: self.find('compute', '/servers', 'servers', name='^g5-%s-%s$' % (ctx.sid[:8], r['name']),
                                          all_tenants=1, project_id=pid),
            'port': lambda r: self.find('network', '/v2.0/ports', 'ports', name=port_names[r['name']], project_id=pid),
            'subnet': lambda r: self.find('network', '/v2.0/subnets', 'subnets', name='g5-%s-%s' % (ctx.sid[:8], r['name']), project_id=pid),
            'network': lambda r: self.find('network', '/v2.0/networks', 'networks', name='g5-%s-%s' % (ctx.sid[:8], r['name']), project_id=pid),
            'security_group': lambda r: self.find('network', '/v2.0/security-groups', 'security_groups',
                                                  name='g5-%s-%s' % (ctx.sid[:8], r['name']), project_id=pid),
        }
        paths = {'server': ('compute', '/servers/'), 'port': ('network', '/v2.0/ports/'),
                 'security_group': ('network', '/v2.0/security-groups/'),
                 'subnet': ('network', '/v2.0/subnets/'), 'network': ('network', '/v2.0/networks/'),
                 'project': ('identity', '/projects/')}
        for kind in DELETE_ORDER:
            if kind == 'network':
                fabric.disconnect(self.backend, plan)
                self.disconnect_internet(ctx)
                self.unscope(plan)
                # Puertos del slice fuera del diario (p. ej. una NIC de Internet reemplazada al editar).
                for stray in self.call('GET', 'network', '/v2.0/ports?project_id=' + pid)['ports']:
                    if stray.get('name', '').startswith('g5-%s-' % ctx.sid[:8]) and not stray.get('device_id'):
                        try:
                            self.call('DELETE', 'network', '/v2.0/ports/' + stray['id'])
                        except OpenStackError as exc:
                            if exc.status != 404:
                                raise
            rows = [r for (k, _), r in journal.items() if k == kind and r['status'] != 'DELETED']
            if kind == 'project' and not rows:
                rows = [{'kind': 'project', 'name': plan['project_name'], 'external_id': pid}]
                ctx.store.resource_pending(ctx.sid, 'project', plan['project_name'])
            for row in rows:
                rid = row['external_id']
                if not rid and kind in lookups:
                    found = lookups[kind](row)
                    rid = found and found['id']
                if rid:
                    service, path = paths[kind]
                    try:
                        self.call('DELETE', service, path + rid)
                    except OpenStackError as exc:
                        if exc.status != 404:
                            raise
                    if kind == 'server':
                        self.wait_gone(ctx, rid)
                ctx.store.resource_set(ctx.sid, kind, row['name'], 'DELETED')
        leftovers = (self.call('GET', 'network', '/v2.0/ports?project_id=' + pid)['ports'] +
                     self.call('GET', 'network', '/v2.0/networks?project_id=' + pid)['networks'])
        require(not leftovers, 'Quedan %d recursos Neutron del proyecto %s' % (len(leftovers), pid), 503)
        ctx.event('OS_DELETED', plan['project_name'])

    def wait_gone(self, ctx, server_id):
        deadline = time.monotonic() + self.os_cfg.get('server_timeout', 300)
        while True:
            try:
                self.call('GET', 'compute', '/servers/' + server_id)
            except OpenStackError as exc:
                if exc.status == 404:
                    return
                raise
            require(time.monotonic() < deadline, 'Timeout esperando la eliminación de ' + server_id, 503)
            ctx.wait(self.os_cfg.get('poll_interval', 2))

    # ---- ciclo de vida y consola ------------------------------------------------------------
    def stop(self, plan, ctx):
        servers = {r['name']: r['external_id'] for r in ctx.store.resources(ctx.sid) if r['kind'] == 'server'}

        def stop_one(vm):
            sid = servers[vm['name']]
            if self.call('GET', 'compute', '/servers/' + sid)['server']['status'] != 'SHUTOFF':
                self.call('POST', 'compute', '/servers/%s/action' % sid, {'os-stop': None})
            self.wait_server(ctx, sid, None, 'SHUTOFF')
        self.parallel([lambda vm=vm: stop_one(vm) for vm in plan['vms']])

    def console(self, store, sid, vm_name):
        rows = [r for r in store.resources(sid) if r['kind'] == 'server' and r['name'] == vm_name]
        require(rows and rows[0]['external_id'], 'VM inexistente', 404)
        body = {'remote_console': {'protocol': 'vnc', 'type': 'novnc'}}
        url = self.call('POST', 'compute', '/servers/%s/remote-consoles' % rows[0]['external_id'], body,
                        headers=NOVA_CONSOLE)['remote_console']['url']
        for prefix, target in self.os_cfg.get('console_map', {}).items():
            if url.startswith(prefix):
                url = target.rstrip('/') + url[len(prefix):]
        return {'url': url, 'provider': 'openstack'}


    # --- Imágenes (D-15): el catálogo de G5 las importa aquí; Glance las guarda.
    def list_images(self):
        images = self.call('GET', 'image', '/v2/images?limit=200')['images']
        return [{k: i.get(k) for k in ('id', 'name', 'status', 'size', 'disk_format', 'visibility', 'created_at')}
                for i in images]

    def download_image(self, name, sink, limit):
        """Copia el contenido de una imagen activa de Glance (por nombre) hacia `sink`. Para materializarla en Linux."""
        require(isinstance(name, str) and IMAGE_NAME.fullmatch(name), 'Nombre de imagen inválido', 400)
        found = [i for i in self.call('GET', 'image', '/v2/images?' + urllib.parse.urlencode({'name': name}))['images']
                 if i.get('status') == 'active']
        require(len(found) == 1, 'Imagen %s no encontrada (o ambigua) en Glance' % name, 404)
        require(found[0].get('disk_format') == 'qcow2', 'Linux requiere imágenes qcow2', 409)
        total = self.session.download('image', '/v2/images/%s/file' % found[0]['id'], sink, limit)
        return {'id': found[0]['id'], 'size': total}

    def import_image(self, name, disk_format, size, stream):
        require(isinstance(name, str) and IMAGE_NAME.fullmatch(name), 'Nombre de imagen inválido (minúsculas, números, . _ -)')
        require(disk_format in DISK_FORMATS, 'Formato no soportado: use qcow2 o raw', 400)
        require(size > 0, 'Archivo vacío', 400)
        existing = self.call('GET', 'image', '/v2/images?' + urllib.parse.urlencode({'name': name}))['images']
        require(not existing, 'Ya existe una imagen con ese nombre en Glance', 409)
        image = self.call('POST', 'image', '/v2/images', {'name': name, 'disk_format': disk_format,
                                                         'container_format': 'bare', 'visibility': 'public'})
        reader = CountingReader(stream, size)
        try:
            self.session.upload('image', '/v2/images/%s/file' % image['id'], reader, size)
            require(reader.total == size, 'Subida incompleta', 400)
            magic = DISK_FORMATS[disk_format]
            require(magic is None or reader.head.startswith(magic), 'El archivo no es un %s válido' % disk_format, 400)
            final = self.call('GET', 'image', '/v2/images/' + image['id'])
            require(final.get('status') == 'active', 'Glance no activó la imagen (estado %s)' % final.get('status'), 502)
        except BaseException:
            # Compensación: no dejar imágenes a medias en Glance.
            try:
                self.call('DELETE', 'image', '/v2/images/' + image['id'])
            except OpenStackError:
                pass
            raise
        return {'id': image['id'], 'name': name, 'disk_format': disk_format, 'size': size,
                'sha256': reader.sha.hexdigest(), 'status': 'active', 'provider': 'openstack'}
