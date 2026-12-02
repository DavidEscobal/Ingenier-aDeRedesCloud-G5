"""Driver OpenStack de punta a punta contra un OpenStack falso con estado."""
import base64
import copy
import os
import hashlib
import http.client
import importlib.util
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from g5.api import Application, Server
from g5.backend import MemoryBackend
from g5.drivers.openstack.session import Session, load_env_file
from g5.model import Fault, validate
from openstack_fake import FakeCloud, FakeOpenStack, USER

ROOT = Path(__file__).resolve().parents[1]
LINEAL = {'name': 'lineal-os', 'provider': 'openstack',
          'networks': [{'name': 'link1', 'cidr': '192.168.11.0/28'}, {'name': 'link2', 'cidr': '192.168.12.0/28'}],
          'vms': [{'name': 'vm1', 'image': 'cirros', 'vcpus': 1, 'memory_mb': 512, 'disk_gb': 1, 'nics': [{'network': 'link1'}]},
                  {'name': 'vm2', 'image': 'cirros', 'vcpus': 1, 'memory_mb': 512, 'disk_gb': 1,
                   'nics': [{'network': 'link1'}, {'network': 'link2'}]},
                  {'name': 'vm3', 'image': 'cirros', 'vcpus': 1, 'memory_mb': 512, 'disk_gb': 1,
                   'nics': [{'network': 'link2', 'ip': '192.168.12.5'}]}]}


class OpenStackFixture(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOpenStack()
        self.cloud = FakeCloud(self.fake)
        self.temp = tempfile.TemporaryDirectory()
        self.cfg = json.loads((ROOT / 'config/cluster.example.json').read_text())
        self.cfg['retry_delay'] = 0
        self.cfg['openstack'] = self.fake.config(poll_interval=0, server_timeout=5, create_flavors=True,
                                                 console_map={'http://controller:6080': 'http://127.0.0.1:56080'})
        self.app = Application(self.cfg, self.temp.name, [], backend=MemoryBackend(self.cfg))
        self.store = self.app.store
        self.driver = self.store.drivers['openstack']
        self.driver._session = Session(self.cfg['openstack'], environ=USER)

    def tearDown(self):
        self.app.close(); self.temp.cleanup(); self.fake.close()

    def create(self, spec=None, key='os-create-0001'):
        return self.store.create('profesor', key, validate(spec or LINEAL, self.cfg))

    def run_job(self, job):
        self.app.engine.process_one()
        return self.store.get_slice(job['slice_id'])

    def counts(self):
        c = self.cloud
        return (len(c.projects), len(c.networks), len(c.subnets), len(c.ports), len(c.servers))


class OpenStackDriverTests(OpenStackFixture):
    def test_switch_guest_receives_only_internal_macs(self):
        spec = json.loads((ROOT / 'templates/ovs-15b.json').read_text())
        self.cloud.images.append(dict(id='img-ubuntu', name=spec['vms'][0]['image'], status='active'))
        self.cloud.add_external()
        spec['guest'] = {'username': 'alumno', 'password_hash': '$6$testsalt$' + 'b' * 86}
        vm = next(v for v in spec['vms'] if v['name'] == 'vm4')
        vm['ovs_bridge'] = True
        row = self.run_job(self.create(spec))
        self.assertEqual(row['status'], 'READY', row)
        server = next(s for s in self.cloud.servers.values() if s['name'].endswith('-vm4'))
        data = json.loads(base64.b64decode(server['user_data']).split(b'\n', 1)[1])
        ports = [self.cloud.ports[p] for p in server['ports']]
        bridged = [c[-1] for c in data['runcmd'] if c[0] == 'sh']
        self.assertEqual(bridged, [p['mac_address'] for p in ports if p['network_id'] != 'net-ext'])
        self.assertEqual(len(bridged), 3)
        self.assertIn('openvswitch-switch', data['packages'])

    def test_central_circuits_same_worker_with_external_dhcp(self):
        self.cfg['require_central_fabric'] = True
        spec = copy.deepcopy(LINEAL)
        for vm in spec['vms']:
            vm['host'] = 'worker1'
        spec['vms'][1]['internet'] = True
        spec['vms'][1].update(inbound_rules=[dict(protocol='tcp', cidr='192.0.2.10/32', port_min=443, port_max=443)], outbound_rules=[])
        self.cloud.add_external()
        with self.assertRaisesRegex(Fault, 'inventario'):
            self.create(spec)
        self.cfg['central_fabric'] = {'openstack': {
            'name': 'ovs2', 'role': 'switch', 'physnet': 'testnet', 'external_tag': 700,
            'segment_range': [501, 510], 'external_port': 'test-ext',
            'circuits': [dict(host='worker1', uplink='test-trunk', port='p%d' % v, vlan=v) for v in range(701, 706)]}}
        slots = self.cfg['central_fabric']['openstack']['circuits']
        last = slots.pop()
        with self.assertRaisesRegex(Fault, 'circuito libre'):
            self.create(spec)
        self.assertFalse(self.store.rows('SELECT * FROM fabric_leases'))
        slots.append(last)
        with self.assertRaisesRegex(Fault, 'physnet'):
            self.driver.preflight(spec)
        self.cfg['central_fabric']['openstack']['physnet'] = 'physnet1'
        self.driver.preflight(spec)
        row = self.run_job(self.create(spec))
        self.assertEqual(row['status'], 'READY', self.store.rows('SELECT * FROM events'))
        attachments = row['plan']['fabric']['attachments']
        self.assertEqual([a['segment'] for a in attachments], [501, 501, 502, 700, 502])
        self.assertEqual(len({a['vlan'] for a in attachments}), 5)
        nets = [n for n in self.cloud.networks.values() if n['id'] != 'net-ext']
        self.assertEqual({n['provider:segmentation_id'] for n in nets}, {a['vlan'] for a in attachments})
        self.assertTrue(all(n['provider:physical_network'] == 'physnet1' for n in nets))
        self.assertTrue(all(not n['enable_dhcp'] for n in self.cloud.subnets.values() if n['id'] != 'sub-ext'))
        [reservation] = [p for p in self.cloud.ports.values() if p['network_id'] == 'net-ext']
        self.assertFalse(reservation['device_id'])
        matches = [p for p in self.cloud.ports.values() if p['device_id'] and p['mac_address'] == reservation['mac_address']]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]['fixed_ips'][0]['ip_address'], reservation['fixed_ips'][0]['ip_address'])
        [attached] = [params['attachments'] for node, action, params in self.app.backend.calls
                      if node == 'ovs2' and action == 'circuit_connect_filtered']
        self.assertTrue(all('inbound_rules' in a for a in attached))
        filtered = [a for a in attached if a['inbound_rules']]
        self.assertEqual(len(filtered), len(spec['vms'][1]['nics']) + 1)
        self.assertEqual([a['segment'] for a in filtered if a['dhcp_client']], [700])
        self.assertTrue(all(a['inbound_rules'] == spec['vms'][1]['inbound_rules'] and not a['outbound_rules'] for a in filtered))
        outer_rules = list(self.cloud.security_group_rules.values())
        self.assertTrue(any(r['direction'] == 'ingress' and not r.get('protocol') for r in outer_rules))
        self.store.mutate(row['id'], 'profesor', True, 'central-delete', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(row['id'])['status'], 'DELETED')
        self.assertFalse(self.store.rows('SELECT * FROM fabric_leases'))
        self.assertTrue(any(node == 'ovs2' and action == 'circuit_disconnect' for node, action, _ in self.app.backend.calls))
        self.assertEqual(set(self.cloud.networks), {'net-ext'})

    def test_hypervisors_inventory_with_zones(self):
        rows = self.driver.hypervisors()
        self.assertEqual([r['node'] for r in rows], ['worker1', 'worker2', 'worker3'])
        self.assertEqual([r['zone'] for r in rows], ['zona-a', 'zona-a', 'nova'])
        self.assertEqual(rows[2]['vcpus_used'], 3)
        self.assertEqual(rows[0]['disk_available_least'], 5)
        metrics = self.app.route('GET', '/v1/metrics', {}, 'svc', True, '')[1]
        self.assertEqual(len(metrics['openstack']['hosts']), 3)

    def test_vm_usage_from_nova_diagnostics_and_compute_load(self):
        # Ex2 pasos 4–5 en OpenStack: CPU real de cada VM de G5 (incremento del tiempo de CPU) y carga del compute.
        row = self.run_job(self.create())
        self.assertEqual(row['status'], 'READY', row)
        first = {r['node']: r for r in self.driver.hypervisors()}
        self.assertEqual(first['worker2']['load'], [0.2, 0.2, 0.1])
        vms = [v for r in first.values() for v in r['vm_usage']]
        self.assertEqual(sorted(v['vm'] for v in vms), ['vm1', 'vm2', 'vm3'])
        self.assertTrue(all(v['cpu_cent'] is None and v['rss_mb'] == 300 for v in vms), 'la primera muestra no tiene CPU')
        for server in self.cloud.servers.values():
            self.cloud.cpu_ns[server['id']] += 2_000_000_000            # la VM gastó 2 s más de CPU
        self.driver._cpu_samples = {k: (ns, t - 10) for k, (ns, t) in self.driver._cpu_samples.items()}
        again = [v for r in self.driver.hypervisors() for v in r['vm_usage']]
        self.assertTrue(all(24 <= v['cpu_cent'] <= 26 for v in again), again)   # 2,5 s en 10 s = 0,25 CPU
        hosts = {r['node']: {v['vm'] for v in r['vm_usage']} for r in self.driver.hypervisors()}
        placed = {s['host']: s['name'].rsplit('-', 1)[-1] for s in self.cloud.servers.values()}
        for host, vm in placed.items():
            self.assertIn(vm, hosts[host], 'cada VM se informa en su compute')

    def test_placement_host_and_zone_force_the_compute(self):
        spec = copy.deepcopy(LINEAL)
        spec['vms'][0].update(host='worker2', zone='zona-a')
        spec['vms'][1].update(host='worker3')
        slice_ = self.run_job(self.create(spec))
        self.assertEqual(slice_['status'], 'READY', slice_)
        zones = {s['name'].rsplit('-', 1)[-1]: (s['availability_zone'], s['host']) for s in self.cloud.servers.values()}
        self.assertEqual(zones['vm1'], ('zona-a:worker2', 'worker2'))
        self.assertEqual(zones['vm2'], ('nova:worker3', 'worker3'))
        self.assertIsNone(zones['vm3'][0])
        bad = copy.deepcopy(LINEAL); bad['vms'][0]['zone'] = 'zona-a'
        with self.assertRaises(Fault):
            validate(bad, self.cfg)

    def test_guest_credentials_go_as_user_data_with_config_drive(self):
        plain = self.run_job(self.create())
        self.assertEqual(plain['status'], 'READY', plain)
        self.assertTrue(all(s['user_data'] is None and s['config_drive'] is None for s in self.cloud.servers.values()),
                        'sin credenciales no cambia el arranque de CirrOS')
        spec = copy.deepcopy(LINEAL)
        spec['name'] = 'ubuntu-os'
        spec['guest'] = {'username': 'alumno', 'password_hash': '$6$testsalt$' + 'b' * 86}
        slice_ = self.run_job(self.create(spec, 'os-create-ubuntu'))
        self.assertEqual(slice_['status'], 'READY', slice_)
        mine = [s for s in self.cloud.servers.values() if s['user_data']]
        self.assertEqual(len(mine), 3)
        for server in mine:
            self.assertIs(server['config_drive'], True)
            text = base64.b64decode(server['user_data']).decode()
            self.assertTrue(text.startswith('#cloud-config\n'))
            data = json.loads(text.split('\n', 1)[1])
            self.assertEqual(data['users'][0]['name'], 'alumno')
            self.assertEqual(data['users'][0]['passwd'], spec['guest']['password_hash'])
            self.assertTrue(data['ssh_pwauth'])
            self.assertEqual(data['hostname'], server['name'].rsplit('-', 1)[-1])
        for bad in ({'username': 'alumno', 'password': 'claro'}, {'username': 'alumno', 'password_hash': 'x'}):
            with self.assertRaises(Fault):
                validate(dict(LINEAL, guest=bad), self.cfg)

    def test_per_link_limits_each_link_vlan_to_the_computes_that_use_it(self):
        # EX2-R5-I-06 (topología B): link1 solo vive en worker1 → su VLAN no sale de worker1 ni llega a otros puertos.
        self.cfg['central_fabric'] = {'openstack': {'name': 'ovs2', 'role': 'switch', 'segment_range': [501, 510],
                                                    'circuits': []}}
        self.cfg['openstack'].update(network_model='per_link', broadcast_scope=True,
                                     computes={'worker1': {'host': '10.0.0.1'}, 'worker2': {'host': '10.0.0.2'}})
        spec = copy.deepcopy(LINEAL)
        for vm, host in zip(spec['vms'], ('worker1', 'worker1', 'worker2')):
            vm['host'] = host
        row = self.run_job(self.store.create('profesor', 'os-scope-01', validate(spec, self.cfg)))
        self.assertEqual(row['status'], 'READY', self.store.rows('SELECT * FROM events'))
        seg = {n['name'].rsplit('-', 1)[-1]: n['provider:segmentation_id'] for n in self.cloud.networks.values()}
        calls = [(node, params) for node, action, params in self.app.backend.calls if action == 'vlan_scope']
        self.assertEqual(calls, [('ovs2', {'sid': row['id'], 'blocked': {'worker1': [seg['link1']], 'worker2': [seg['link1']]}}),
                                 ('worker1', {'sid': row['id'], 'blocked': {'uplink': [seg['link1']]}})])
        self.store.mutate(row['id'], 'profesor', True, 'os-scope-del', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(row['id'])['status'], 'DELETED')
        undone = sorted(node for node, action, _ in self.app.backend.calls if action == 'vlan_unscope')
        self.assertEqual(undone, ['ovs2', 'worker1', 'worker2'])

    def test_edit_deployed_slice_adds_and_removes_vms_and_links(self):
        # R1B-I-13: quitar vm3 y su enlace; agregar vm4 colgada de vm2 (NIC nueva en caliente en una VM existente).
        # vm4 tiene Internet: su NIC sale por un circuito propio de ovs2 hacia g5ext (VLAN 902 al headnode).
        self.cfg['central_fabric'] = {'openstack': {
            'name': 'ovs2', 'role': 'switch', 'segment_range': [2000, 2099], 'physnet': 'physnet1',
            'external_tag': 2100, 'external_port': 'g5ext',
            'external_circuit': {'host': 'headnode', 'uplink': 'aa', 'vlan': 902, 'port': 'g5ext'},
            'circuits': [dict(host=h, uplink='u' + h, port='p%d' % v, vlan=v)
                         for h, base in (('worker1', 700), ('worker2', 716)) for v in range(base, base + 3)]}}
        self.cfg['openstack'].update(network_model='per_link', broadcast_scope=True,
                                     computes={'worker1': {'host': '10.0.0.1'}, 'worker2': {'host': '10.0.0.2'}})
        spec = copy.deepcopy(LINEAL)
        for vm, host in zip(spec['vms'], ('worker1', 'worker1', 'worker2')):
            vm['host'] = host
        row = self.run_job(self.store.create('profesor', 'os-edit-0001', validate(spec, self.cfg)))
        self.assertEqual(row['status'], 'READY')
        servers = lambda: {s['name'].rsplit('-', 1)[-1]: s for s in self.cloud.servers.values()}
        vm2_ports = len(servers()['vm2']['ports'])

        edited = copy.deepcopy(spec)
        edited['networks'] = [spec['networks'][0], {'name': 'link3', 'cidr': '192.168.13.0/28'}]
        edited['vms'] = [edited['vms'][0], edited['vms'][1],
                         {'name': 'vm4', 'image': 'cirros', 'vcpus': 1, 'memory_mb': 512, 'disk_gb': 1,
                          'host': 'worker2', 'internet': True, 'nics': [{'network': 'link3'}]}]
        edited['vms'][1]['nics'] = [{'network': 'link1'}, {'network': 'link3'}]
        self.cloud.add_external()                                         # vm4 nueva con salida a Internet
        job = self.store.update(row['id'], 'profesor', False, 'os-edit-0002', validate(edited, self.cfg))
        self.assertEqual(self.store.get_slice(row['id'])['status'], 'UPDATING')
        self.app.engine.process_one()
        row = self.store.get_slice(row['id'])
        self.assertEqual(row['status'], 'READY', self.store.rows('SELECT * FROM events'))
        now = servers()
        self.assertEqual(sorted(now), ['vm1', 'vm2', 'vm4'])
        self.assertEqual(len(now['vm2']['ports']), vm2_ports)            # perdió link2 y ganó link3
        names = {self.cloud.ports[p]['name'] for p in now['vm2']['ports']}
        self.assertTrue(any(n.endswith('vm2.link3') for n in names) and not any(n.endswith('vm2.link2') for n in names))
        self.assertEqual(sorted(n['name'].rsplit('-', 1)[-1] for n in self.cloud.networks.values()
                                if n['name'].startswith('g5-')), ['c716', 'link1', 'link3'])
        self.assertFalse([p for p in self.cloud.ports.values() if p['name'].endswith(('vm3.link2', 'vm2.link2'))])
        events = [e['event'] for e in self.store.rows('SELECT event FROM events WHERE slice_id=?', (row['id'],))]
        self.assertIn('OS_NIC_ATTACHED', events)
        self.assertIn('OS_INTERNET_CIRCUIT', events)
        circuit = self.store.get_slice(row['id'])['plan']['vms'][2]['inet_circuit']
        self.assertEqual(circuit['attachment'], {'host': 'worker2', 'port': 'p716', 'vlan': 716, 'segment': 2100})
        connects = [p for _, a, p in self.app.backend.calls if a == 'circuit_connect']
        self.assertEqual(connects, [{'sid': circuit['id'], 'attachments': [circuit['attachment']]}])
        inet = next(p for p in self.cloud.ports.values() if p['name'].endswith('vm4-' + 'inet'))
        lease = next(p for p in self.cloud.ports.values() if p['network_id'] == 'net-ext')
        net = self.cloud.networks[inet['network_id']]
        self.assertEqual((net['provider:physical_network'], net['provider:segmentation_id']), ('physnet1', 716))
        # 01/12: la subred del circuito lleva el gateway de external; así toda VM (también CirrOS) recibe su ruta
        circuit_subnet = next(x for x in self.cloud.subnets.values() if x['network_id'] == inet['network_id'])
        self.assertEqual(circuit_subnet['gateway_ip'], '10.60.10.1')
        self.assertEqual(circuit_subnet['dns_nameservers'], ['8.8.8.8'])   # 02/12: DNS para Alpine (config drive)
        self.assertEqual(inet['mac_address'], lease['mac_address'])        # el DHCP del headnode reconoce la MAC
        self.assertIn(inet['id'], servers()['vm4']['ports'][:1])            # primera NIC: ruta por defecto
        self.assertIn('OS_PARALLEL', events)
        self.assertEqual(job['action'], 'update')

        bigger = copy.deepcopy(edited)
        bigger['vms'][0]['vcpus'] = 2
        with self.assertRaises(Fault):
            self.store.update(row['id'], 'profesor', False, 'os-edit-0003', validate(bigger, self.cfg))
        self.store.mutate(row['id'], 'profesor', True, 'os-edit-del', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(row['id'])['status'], 'DELETED')
        self.assertFalse([n for n in self.cloud.networks.values() if n['name'].startswith('g5-')])
        self.assertEqual([p['sid'] for _, a, p in self.app.backend.calls if a == 'circuit_disconnect'], [circuit['id']])
        self.assertFalse(self.store.rows('SELECT * FROM fabric_leases'))
        self.assertFalse(self.cloud.servers)

    def test_edit_removes_and_readds_internet_vm_with_a_fresh_circuit_and_no_stray_ports(self):
        # Caso real del 28/11: quitar d (con un puerto de Internet viejo fuera del diario) y volver a agregarla.
        self.cfg['central_fabric'] = {'openstack': {
            'name': 'ovs2', 'role': 'switch', 'segment_range': [2000, 2099], 'physnet': 'physnet1',
            'external_tag': 2100, 'external_port': 'g5ext',
            'external_circuit': {'host': 'headnode', 'uplink': 'aa', 'vlan': 902, 'port': 'g5ext'},
            'circuits': [dict(host='worker1', uplink='u1', port='p%d' % v, vlan=v) for v in (700, 701)]}}
        self.cfg['openstack'].update(network_model='per_link', broadcast_scope=True,
                                     computes={'worker1': {'host': '10.0.0.1'}})
        self.cloud.add_external()
        rules = dict(inbound_rules=[dict(protocol='icmp', cidr='0.0.0.0/0')],
                     outbound_rules=[dict(protocol='all', cidr='0.0.0.0/0')])
        base = {'name': 'inet-edit', 'provider': 'openstack', 'networks': [{'name': 'l1', 'cidr': '192.168.11.0/28'}],
                'vms': [dict(name='a', image='cirros', vcpus=1, memory_mb=512, disk_gb=1, host='worker1',
                             nics=[{'network': 'l1'}], **rules),
                        dict(name='d', image='cirros', vcpus=1, memory_mb=512, disk_gb=1, host='worker1',
                             internet=True, nics=[{'network': 'l1'}], **rules)]}
        row = self.run_job(self.store.create('profesor', 'os-inet-0001', validate(base, self.cfg)))
        self.assertEqual(row['status'], 'READY', self.store.rows('SELECT * FROM events'))
        first = row['plan']['vms'][1]['inet_circuit']['id']
        d = next(s for s in self.cloud.servers.values() if s['name'].endswith('-d'))
        group = next(g['id'] for g in self.cloud.security_groups.values() if g['name'].endswith('rules-d'))
        stray = self.cloud.new("por")   # NIC de Internet de un cableado anterior, ya fuera del diario
        self.cloud.ports[stray] = dict(id=stray, name='g5-%s-d-inet' % row['id'][:8], network_id='net-ext',
                                       project_id=d['project_id'], device_id=d['id'], security_groups=[group],
                                       fixed_ips=[], status='ACTIVE')
        alone = dict(base, vms=base['vms'][:1])
        self.store.update(row['id'], 'profesor', False, 'os-inet-0002', validate(alone, self.cfg))
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(row['id'])['status'], 'READY', self.store.rows('SELECT * FROM events'))
        self.assertNotIn(stray, self.cloud.ports)
        self.store.update(row['id'], 'profesor', False, 'os-inet-0003', validate(base, self.cfg))
        self.app.engine.process_one()
        row = self.store.get_slice(row['id'])
        self.assertEqual(row['status'], 'READY', self.store.rows('SELECT * FROM events'))
        again = row['plan']['vms'][1]['inet_circuit']['id']
        self.assertNotEqual(first, again)              # ovs2 deja lápida al liberar: un id nuevo por conexión
        calls = [(a, p['sid']) for _, a, p in self.app.backend.calls if a.startswith('circuit_')]
        self.assertEqual(calls, [('circuit_connect', first), ('circuit_disconnect', first), ('circuit_connect', again)])

    def test_ssh_from_outside_is_published_on_the_group_gateway_only_for_vms_that_allow_it(self):
        # R5-I-05: como en el testbed del curso (ssh -p 58xx al gateway), la VM con Internet y regla TCP 22 desde
        # fuera del slice queda en <public_ip>:<puerto>. La regla desde el propio enlace no publica nada.
        self.cfg['central_fabric'] = {'openstack': {
            'name': 'ovs2', 'role': 'switch', 'segment_range': [2000, 2099], 'physnet': 'physnet1',
            'external_tag': 2100, 'external_port': 'g5ext',
            'external_circuit': {'host': 'headnode', 'uplink': 'aa', 'vlan': 902, 'port': 'g5ext'},
            'circuits': [dict(host='worker1', uplink='u1', port='p%d' % v, vlan=v) for v in (700, 701, 702)]}}
        self.cfg['openstack'].update(network_model='per_link', computes={'worker1': {'host': '10.0.0.1'}})
        self.cfg['edge'] = {'name': 'gateway', 'host': '10.20.11.245', 'public_ip': '10.20.11.245',
                            'port_range': [2200, 2201], 'source_ip': '192.168.202.10'}
        self.cloud.add_external()
        out = [dict(protocol='all', cidr='0.0.0.0/0')]
        ssh = [dict(protocol='tcp', port_min=22, port_max=22, cidr='10.8.0.0/16'), dict(protocol='icmp', cidr='0.0.0.0/0')]
        inside = [dict(protocol='tcp', port_min=22, port_max=22, cidr='192.168.11.0/28')]
        vm = lambda name, rules: dict(name=name, image='cirros', vcpus=1, memory_mb=512, disk_gb=1, host='worker1',
                                      internet=True, nics=[{'network': 'l1'}], inbound_rules=rules, outbound_rules=out)
        base = {'name': 'ssh-fuera', 'provider': 'openstack', 'networks': [{'name': 'l1', 'cidr': '192.168.11.0/28'}],
                'vms': [vm('a', ssh), vm('b', inside)]}
        row = self.run_job(self.store.create('profesor', 'os-edge-0001', validate(base, self.cfg)))
        self.assertEqual(row['status'], 'READY', self.store.rows('SELECT * FROM events'))
        lease = lambda name: next(p for p in self.cloud.ports.values()
                                  if p['name'] == 'g5-%s-%s..external' % (row['id'][:8], name))['fixed_ips'][0]['ip_address']
        [publish] = [(n, p) for n, a, p in self.app.backend.calls if a == 'edge_publish']
        self.assertEqual(publish, ('gateway', {'sid': row['id'], 'forwards': [
            {'protocol': 'tcp', 'port': 2200, 'to_ip': lease('a'), 'to_port': 22, 'sources': ['10.8.0.0/16']}]}))
        group = lambda name: next(g['id'] for g in self.cloud.security_groups.values() if g['name'].endswith('rules-' + name))
        ingress = lambda name: {(r.get('protocol'), r.get('port_range_min'), r['remote_ip_prefix'])
                                for r in self.cloud.security_group_rules.values()
                                if r['security_group_id'] == group(name) and r['direction'] == 'ingress'}
        self.assertIn(('tcp', 22, '192.168.202.10/32'), ingress('a'))    # el gateway enmascara el origen
        self.assertNotIn(('tcp', 22, '192.168.202.10/32'), ingress('b'))
        events = self.store.rows("SELECT detail FROM events WHERE slice_id=? AND event='SSH'", (row['id'],))
        self.assertEqual([e['detail'] for e in events], ['a → 10.20.11.245:2200 (desde 10.8.0.0/16)'])

        # Edición: b pasa a permitir SSH desde fuera (puerto nuevo) y a conserva el suyo.
        edited = dict(base, vms=[vm('a', ssh), vm('b', ssh)])
        self.store.update(row['id'], 'profesor', False, 'os-edge-0002', validate(edited, self.cfg))
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(row['id'])['status'], 'READY', self.store.rows('SELECT * FROM events'))
        forwards = [p['forwards'] for _, a, p in self.app.backend.calls if a == 'edge_publish'][-1]
        self.assertEqual([(f['port'], f['to_ip']) for f in forwards], [(2200, lease('a')), (2201, lease('b'))])
        self.assertIn(('tcp', 22, '192.168.202.10/32'), ingress('b'))

        # Otro slice no consigue puerto: el rango de la puerta está lleno.
        other = dict(base, name='ssh-otro', vms=[vm('c', ssh)])
        with self.assertRaises(Fault):
            self.store.create('profesor', 'os-edge-0003', validate(other, self.cfg))

        # Sin reglas SSH desde fuera ya no se publica nada; al borrar no queda puerto reservado.
        self.store.update(row['id'], 'profesor', False, 'os-edge-0004', validate(dict(base, vms=[vm('a', out[:0] + inside)]), self.cfg))
        self.app.engine.process_one()
        self.assertEqual([a for _, a, _ in self.app.backend.calls if a.startswith('edge_')][-1], 'edge_unpublish')
        self.store.mutate(row['id'], 'profesor', True, 'os-edge-del', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(row['id'])['status'], 'DELETED')
        self.assertFalse(self.store.rows("SELECT * FROM ports WHERE protocol='edge/tcp'"))
        self.assertEqual(sum(a == 'edge_unpublish' for _, a, _ in self.app.backend.calls), 1)   # ya estaba cerrado

    def test_per_link_aliases_remote_neighbor_macs_on_the_switch_vm_compute(self):
        # Caso D: vm1 y vm3 en worker1, la VM switch vm2 sola en worker2.
        self.cfg['central_fabric'] = {'openstack': {'name': 'ovs2', 'role': 'switch', 'segment_range': [501, 510],
                                                    'circuits': []}}
        self.cfg['openstack'].update(network_model='per_link', broadcast_scope=True,
                                     computes={'worker1': {'host': '10.0.0.1'}, 'worker2': {'host': '10.0.0.2'}})
        self.cloud.images.append(dict(id='img-ubuntu', name='ubuntu-24.04-minimal-cloudimg-amd64', status='active'))
        spec = copy.deepcopy(LINEAL)
        spec['guest'] = {'username': 'alumno', 'password_hash': '$6$testsalt$' + 'b' * 86}
        for net in spec['networks']:
            del net['cidr']
        for vm, host in zip(spec['vms'], ('worker1', 'worker2', 'worker1')):
            vm['host'] = host
            for nic in vm['nics']:
                nic.pop('ip', None)
        spec['vms'][1].update(image='ubuntu-24.04-minimal-cloudimg-amd64', ovs_bridge=True)
        row = self.run_job(self.store.create('profesor', 'os-alias-01', validate(spec, self.cfg)))
        self.assertEqual(row['status'], 'READY', self.store.rows('SELECT * FROM events'))
        macs = sorted(self.cloud.ports[p]['mac_address'] for s in self.cloud.servers.values()
                      if s['name'].endswith(('-vm1', '-vm3')) for p in s['ports'])
        calls = [(node, params) for node, action, params in self.app.backend.calls if action == 'mac_alias']
        self.assertEqual(calls, [('worker2', {'sid': row['id'], 'macs': macs})])
        self.assertEqual(len(macs), 2)
        self.store.mutate(row['id'], 'profesor', True, 'os-alias-del', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(row['id'])['status'], 'DELETED')
        undone = sorted(node for node, action, _ in self.app.backend.calls if action == 'mac_unalias')
        self.assertEqual(undone, ['worker1', 'worker2'])

    def test_any_vm_with_two_unaddressed_links_is_ready_to_switch_without_marking_it(self):
        # Ex2 paso 15.b: el alumno arma OVS a mano en VM4. Sin marca ovs_bridge, vm2 (dos enlaces sin IP) queda con
        # sus puertos de enlace sin antispoofing y con alias en su compute; los extremos conservan sus reglas.
        self.cfg['central_fabric'] = {'openstack': {'name': 'ovs2', 'role': 'switch', 'segment_range': [501, 510],
                                                    'circuits': []}}
        self.cfg['openstack'].update(network_model='per_link', broadcast_scope=True,
                                     computes={'worker1': {'host': '10.0.0.1'}, 'worker2': {'host': '10.0.0.2'}})
        spec = copy.deepcopy(LINEAL)
        for net in spec['networks']:
            del net['cidr']
        for vm, host in zip(spec['vms'], ('worker1', 'worker2', 'worker1')):
            vm.update(host=host, inbound_rules=[dict(protocol='icmp', cidr='10.100.10.0/24')],
                      outbound_rules=[dict(protocol='all', cidr='0.0.0.0/0')])
            for nic in vm['nics']:
                nic.pop('ip', None)
        row = self.run_job(self.store.create('profesor', 'os-manual-01', validate(spec, self.cfg)))
        self.assertEqual(row['status'], 'READY', self.store.rows('SELECT * FROM events'))
        ports = {p['name'].rsplit('-', 1)[-1]: p for p in self.cloud.ports.values() if p['name'].startswith('g5-')}
        self.assertFalse(ports['vm2.link1']['port_security_enabled'])
        self.assertFalse(ports['vm2.link2']['port_security_enabled'])
        self.assertTrue(ports['vm1.link1']['port_security_enabled'])          # el extremo sigue filtrado
        self.assertTrue(ports['vm3.link2']['port_security_enabled'])
        macs = sorted(ports[k]['mac_address'] for k in ('vm1.link1', 'vm3.link2'))
        calls = [(node, params) for node, action, params in self.app.backend.calls if action == 'mac_alias']
        self.assertEqual(calls, [('worker2', {'sid': row['id'], 'macs': macs})])
        self.assertEqual(self.driver.switch_capable(row['plan']), {'vm2': ['link1', 'link2']})

    def test_per_link_model_ignores_circuits_and_maps_rules_to_security_groups(self):
        # Modelo LAB3/LAB5: aunque exista el inventario de OVS2, una red Neutron por enlace y reglas en security groups.
        self.cfg['central_fabric'] = {'openstack': {
            'name': 'ovs2', 'role': 'switch', 'physnet': 'physnet1', 'segment_range': [501, 510],
            'circuits': [dict(host='worker1', uplink='t', port='p%d' % v, vlan=v) for v in range(701, 706)]}}
        self.cfg['openstack']['network_model'] = 'per_link'
        spec = copy.deepcopy(LINEAL)
        for vm in spec['vms']:
            vm['host'] = 'worker1'
        for vm in spec['vms']:
            vm.update(inbound_rules=[dict(protocol='icmp', cidr='10.100.10.0/24')],
                      outbound_rules=[dict(protocol='all', cidr='0.0.0.0/0')])
        spec = validate(spec, self.cfg)
        self.driver.preflight(spec)
        row = self.run_job(self.store.create('profesor', 'os-perlink-01', spec))
        self.assertEqual(row['status'], 'READY', self.store.rows('SELECT * FROM events'))
        self.assertNotIn('fabric', row['plan'])
        self.assertFalse(self.store.rows('SELECT * FROM fabric_leases'))
        self.assertFalse([a for _, a, _ in self.app.backend.calls if a.startswith('circuit_')])
        self.assertEqual(sorted(n['name'].rsplit('-', 1)[-1] for n in self.cloud.networks.values()), ['link1', 'link2'])
        servers = {s['name'].rsplit('-', 1)[-1]: s for s in self.cloud.servers.values()}
        groups = {g['name'].rsplit('-', 1)[-1]: g['id'] for g in self.cloud.security_groups.values()}
        self.assertEqual(set(groups), {'vm1', 'vm2', 'vm3'})
        for name in ('vm1', 'vm2', 'vm3'):
            for port in [self.cloud.ports[p] for p in servers[name]['ports']]:
                self.assertEqual((port['port_security_enabled'], port['security_groups']), (True, [groups[name]]))
                self.assertEqual(port['allowed_address_pairs'], [{'ip_address': '0.0.0.0/0'}])
        rules = {(r['direction'], r.get('protocol'), r['remote_ip_prefix'])
                 for r in self.cloud.security_group_rules.values() if r['security_group_id'] == groups['vm1']}
        self.assertEqual(rules, {('ingress', 'icmp', '10.100.10.0/24'), ('egress', None, '0.0.0.0/0')})
        self.store.mutate(row['id'], 'profesor', True, 'os-perlink-del', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(row['id'])['status'], 'DELETED')
        self.assertEqual((self.cloud.networks, self.cloud.security_groups), ({}, {}))

    def test_internet_vm_gets_external_provider_port_with_slice_security_group(self):
        # R5: salida y acceso por la red provider external (10.60.10.0/24), sin routers; solo SSH e ICMP de entrada.
        spec = copy.deepcopy(LINEAL)
        spec['vms'][0]['internet'] = True
        with self.assertRaisesRegex(Fault, 'red provider external'):
            self.driver.preflight(validate(spec, self.cfg))
        self.cloud.add_external()
        slice_ = self.run_job(self.create(spec, 'os-internet-0001'))
        self.assertEqual(slice_['status'], 'READY', slice_)
        servers = {s['name'].rsplit('-', 1)[-1]: s for s in self.cloud.servers.values()}
        first = self.cloud.ports[servers['vm1']['ports'][0]]
        self.assertEqual((first['network_id'], first['port_security_enabled']), ('net-ext', True), 'NIC de salida primero')
        self.assertTrue(first['name'].endswith('-vm1-inet'))
        self.assertEqual(len(servers['vm1']['ports']), 2)
        [group] = self.cloud.security_groups.values()
        self.assertEqual(first['security_groups'], [group['id']])
        rules = {(r['protocol'], r.get('port_range_min'), r['remote_ip_prefix'], r['direction'])
                 for r in self.cloud.security_group_rules.values()}
        self.assertEqual(rules, {('tcp', 22, '0.0.0.0/0', 'ingress'), ('icmp', None, '0.0.0.0/0', 'ingress')})
        for name in ('vm2', 'vm3'):
            self.assertTrue(all(self.cloud.ports[p]['network_id'] != 'net-ext' for p in servers[name]['ports']),
                            'solo la VM marcada sale a Internet')
            self.assertTrue(all(self.cloud.ports[p]['port_security_enabled'] is False for p in servers[name]['ports']))
        self.store.mutate(slice_['id'], 'profesor', True, 'os-internet-del', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(slice_['id'])['status'], 'DELETED')
        self.assertEqual(self.cloud.security_groups, {})
        self.assertEqual([p for p in self.cloud.ports.values() if p['network_id'] == 'net-ext'], [])
        self.assertIn('net-ext', self.cloud.networks, 'la red provider compartida no se toca')

    def test_internet_nic_gets_lower_mtu_by_cloud_init(self):
        # La red provider anuncia 1500 y el camino a Internet no lo soporta (apt: «Waiting for headers»).
        self.cloud.add_external()
        spec = copy.deepcopy(LINEAL)
        spec['vms'][0]['internet'] = True
        spec['guest'] = {'username': 'alumno', 'password_hash': '$6$testsalt$' + 'b' * 86}
        slice_ = self.run_job(self.create(spec, 'os-internet-mtu'))
        self.assertEqual(slice_['status'], 'READY', slice_)
        servers = {s['name'].rsplit('-', 1)[-1]: s for s in self.cloud.servers.values()}
        data = {n: json.loads(base64.b64decode(s['user_data']).decode().split('\n', 1)[1]) for n, s in servers.items()}
        [command] = data['vm1']['bootcmd']
        mac = self.cloud.ports[servers['vm1']['ports'][0]]['mac_address']
        self.assertEqual(command[:2], ['python3', '-c'])
        self.assertEqual(command[3:], [mac, '1400'])
        self.assertIn("config['dhcp4'] = True", command[2])
        self.assertIn("['use-mtu'] = False", command[2])
        self.assertNotIn('bootcmd', data['vm2'], 'sin NIC de salida no se toca el MTU')

    def test_size_without_flavor_is_rejected_before_admission(self):
        """Sin create_flavors, un tamaño sin flavor se rechaza en el preflight: nada se crea en OpenStack."""
        self.driver.os_cfg['create_flavors'] = False
        spec = copy.deepcopy(LINEAL)
        spec['vms'][0].update(vcpus=2, memory_mb=2048, disk_gb=4)
        before = self.counts()
        with self.assertRaisesRegex(Fault, '2 vCPU · 2048 MB · 4 GB'):
            self.driver.preflight(spec)
        self.assertEqual(self.counts(), before)
        self.cloud.flavors.append({'id': 'f-x', 'name': 'g5-2c-2048m-4g', 'vcpus': 2, 'ram': 2048, 'disk': 4})
        self.cloud.flavors.append({'id': 'f-s', 'name': 'g5-1c-512m-1g', 'vcpus': 1, 'ram': 512, 'disk': 1})
        self.driver.preflight(spec)  # con los flavors presentes, se admite

    def test_unaddressed_network_gets_placeholder_subnet_and_ubuntu_flushes_it(self):
        # Ex2 15b: Nova exige IP fija por puerto; la red «sin IP» lleva una subred de relleno sin DHCP ni gateway
        # y, en Ubuntu, cloud-init borra esa IPv4 al arrancar.
        spec = copy.deepcopy(LINEAL)
        spec['networks'][0] = {'name': spec['networks'][0]['name']}
        for vm in spec['vms']:
            for nic in vm['nics']:
                if nic['network'] == spec['networks'][0]['name']:
                    nic.pop('ip', None)
        spec['guest'] = {'username': 'alumno', 'password_hash': '$6$testsalt$' + 'b' * 86}
        job = self.create(spec, key='os-l2-0001'); self.run_job(job)
        self.assertEqual(self.store.get_slice(job['slice_id'])['status'], 'READY')
        l2 = next(n for n in self.cloud.networks.values() if n['name'].endswith('-' + spec['networks'][0]['name']))
        [filler] = [sn for sn in self.cloud.subnets.values() if sn['network_id'] == l2['id']]
        self.assertEqual((filler['cidr'], filler['enable_dhcp'], filler['gateway_ip']), ('10.255.0.0/28', False, None))
        servers = {s['name'].rsplit('-', 1)[-1]: s for s in self.cloud.servers.values()}
        for name, flushed in (('vm1', True), ('vm2', True), ('vm3', False)):
            data = json.loads(base64.b64decode(servers[name]['user_data']).decode().split('\n', 1)[1])
            macs = [self.cloud.ports[p]['mac_address'] for p in servers[name]['ports']
                    if self.cloud.ports[p]['network_id'] == l2['id']]
            commands = ' '.join(' '.join(c) for c in data.get('bootcmd', []))
            self.assertEqual('UNADDRESS' in commands or "'addr', 'flush'" in commands, flushed, name)
            for mac in macs:
                self.assertIn(mac, commands)
            if name == 'vm2':
                kept = [self.cloud.ports[p]['mac_address'] for p in servers[name]['ports'] if p not in macs
                        and self.cloud.ports[p]['network_id'] != l2['id']]
                self.assertTrue(kept and all(mac not in commands for mac in kept), 'la NIC con IP no se toca')
        [event] = self.store.rows("SELECT detail FROM events WHERE event='OS_UNADDRESSED'")
        self.assertIn('relleno 10.255.0.0/28', event['detail'])

    @unittest.skipUnless(importlib.util.find_spec('yaml'), 'PyYAML (viene en las imágenes Ubuntu, no en el núcleo)')
    def test_unaddress_script_removes_placeholder_from_netplan(self):
        # El script de bootcmd quita del netplan la IP, rutas y DNS de relleno, y deja intacta la NIC de salida.
        import tempfile, yaml
        from unittest import mock
        from g5.guest import UNADDRESS_SCRIPT, flush_commands
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, 'netplan')); os.makedirs(os.path.join(tmp, 'net', 'ens4'))
            with open(os.path.join(tmp, 'net', 'ens4', 'address'), 'w') as f:
                f.write('fa:16:3e:00:00:02\n')
            plan = {'network': {'version': 2, 'ethernets': {
                'ens3': {'match': {'macaddress': 'fa:16:3e:00:00:01'}, 'dhcp4': True, 'set-name': 'ens3'},
                'ens4': {'match': {'macaddress': 'fa:16:3e:00:00:02'}, 'addresses': ['10.255.0.6/28'], 'set-name': 'ens4',
                         'nameservers': {'addresses': ['8.8.8.8']}, 'mtu': 1500}}}}
            path = os.path.join(tmp, 'netplan', '50-cloud-init.yaml')
            with open(path, 'w') as f:
                yaml.safe_dump(plan, f)
            script = UNADDRESS_SCRIPT.replace('/etc/netplan', os.path.join(tmp, 'netplan').replace('\\', '/'))
            script = script.replace('/sys/class/net', os.path.join(tmp, 'net').replace('\\', '/'))
            command = flush_commands(['fa:16:3e:00:00:02'])
            with mock.patch('subprocess.call') as call, mock.patch('sys.argv', ['x'] + command[3:]):
                exec(compile(script, 'unaddress', 'exec'), {})
            with open(path) as f:
                result = yaml.safe_load(f)['network']['ethernets']
            self.assertEqual(result['ens4'], {'match': {'macaddress': 'fa:16:3e:00:00:02'}, 'set-name': 'ens4', 'mtu': 1500})
            self.assertEqual(result['ens3'], plan['network']['ethernets']['ens3'])
            calls = [c.args[0] for c in call.call_args_list]
            self.assertIn(['netplan', 'generate'], calls)
            self.assertEqual(calls[-1][:4], ['ip', '-4', 'addr', 'flush'])

    def test_placeholder_cidrs_avoid_the_slice_subnets(self):
        from g5.drivers.openstack.driver import placeholder_cidrs
        nets = [{'name': 'a'}, {'name': 'b', 'cidr': '10.255.0.16/28'}, {'name': 'c'}]
        self.assertEqual(placeholder_cidrs(nets), {'a': '10.255.0.0/28', 'c': '10.255.0.32/28'})

    @unittest.skipUnless(importlib.util.find_spec('yaml'), 'PyYAML se incluye en las imágenes Ubuntu')
    def test_external_netplan_enables_dhcp_only_for_reserved_mac(self):
        from unittest import mock
        import yaml
        from g5.guest import mtu_commands
        external_mac = 'fa:16:3e:00:01:01'
        with tempfile.TemporaryDirectory() as tmp:
            sysnet, netplan = Path(tmp, 'net'), Path(tmp, 'netplan')
            sysnet.mkdir(); netplan.mkdir()
            nic = sysnet / 'ens3'
            nic.mkdir()
            (nic / 'address').write_text(external_mac)
            path = netplan / '50-cloud-init.yaml'
            data = {'addresses': ['192.168.1.11/24'], 'dhcp4': False}
            path.write_text(yaml.safe_dump({'network': {'version': 2, 'ethernets': {
                'internal': data, 'port0': {'match': {'macaddress': external_mac}, 'addresses': ['10.60.10.11/24']}}}}))
            command = mtu_commands(external_mac, 1400, '10.60.10.1')
            script = command[2].replace('/sys/class/net', sysnet.as_posix()).replace('/etc/netplan', netplan.as_posix())
            with mock.patch('sys.argv', ['guest'] + command[3:]), mock.patch('subprocess.run') as run:
                exec(compile(script, 'internet-netplan', 'exec'), {})
            result = yaml.safe_load(path.read_text())['network']['ethernets']
            self.assertEqual(result['internal'], data)
            self.assertTrue(result['port0']['dhcp4'])
            self.assertNotIn('addresses', result['port0'])
            self.assertEqual(result['port0']['mtu'], 1400)
            # 29/11 (n2): la ruta por defecto queda explícita y se aplica ya, aunque networkd no esté listo
            self.assertEqual(result['port0']['routes'], [{'to': 'default', 'via': '10.60.10.1'}])
            run.assert_any_call(['networkctl', 'reconfigure', 'ens3'], check=False)
            run.assert_called_with(['ip', 'route', 'replace', 'default', 'via', '10.60.10.1', 'dev', 'ens3'], check=False)
        self.assertEqual(len(mtu_commands(external_mac, 1400)), 5)         # sin gateway: como antes
        with self.assertRaises(Fault):
            mtu_commands(external_mac, 1400, '10.60.10.999')

    def test_validation_is_provider_specific(self):
        spec = validate(LINEAL, self.cfg)
        self.assertEqual(spec['networks'][0]['dhcp'], False)
        for mutate in (lambda s: s['vms'][0].update(worker='server1'), lambda s: s.update(publications=[]),
                       lambda s: s['vms'][2]['nics'][0].update(ip='192.168.12.15'), lambda s: s['networks'][1].update(cidr='192.168.11.8/29')):
            bad = copy.deepcopy(LINEAL); mutate(bad)
            with self.assertRaises(Fault):
                validate(bad, self.cfg)
        cfg = dict(self.cfg); del cfg['openstack']
        with self.assertRaises(Fault):
            validate(LINEAL, cfg)

    def test_create_and_delete_without_leftovers(self):
        job = self.create()
        row = self.run_job(job)
        self.assertEqual((row['status'], row['provider']), ('READY', 'openstack'))
        self.assertEqual(self.counts(), (2, 2, 2, 4, 3))
        project = next(p for p in self.cloud.projects.values() if p['name'] == LINEAL['name'])
        self.assertTrue(all(s['project_id'] == project['id'] and s['status'] == 'ACTIVE' for s in self.cloud.servers.values()))
        self.assertIn((project['id'], 'u-cloud-admin', 'r-admin'), self.cloud.assignments)
        self.assertTrue(all(n['port_security_enabled'] is False for n in self.cloud.networks.values()))
        fixed = [p for p in self.cloud.ports.values() if p['fixed_ips'][0]['ip_address'] == '192.168.12.5']
        self.assertEqual(len(fixed), 1)
        journal = self.store.resources(job['slice_id'])
        self.assertEqual(len(journal), 1 + 2 + 2 + 4 + 3)
        self.assertTrue(all(r['external_id'] and r['status'] in ('CREATED', 'ACTIVE') for r in journal))
        placed = self.store.rows("SELECT detail FROM events WHERE event='OS_PLACED'")[0]['detail']
        self.assertIn('vm1@worker', placed)
        self.store.mutate(job['slice_id'], 'profesor', True, 'os-delete-0001', 'delete')
        self.assertEqual(self.run_job(job)['status'], 'DELETED')
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))
        self.assertIn('p-cloud-admin', self.cloud.projects)
        self.assertTrue(all(r['status'] == 'DELETED' for r in self.store.resources(job['slice_id'])))

    def test_collision_preserves_foreign_project_during_rollback(self):
        self.cloud.projects['foreign'] = {'id': 'foreign', 'name': LINEAL['name'], 'domain_id': 'd-cloud'}
        row = self.run_job(self.create())
        self.assertEqual(row['status'], 'FAILED_CLEANED')
        self.assertIn('foreign', self.cloud.projects)
        self.assertFalse(self.cloud.servers)
        self.assertFalse(any(p == 'foreign' for p, _, _ in self.cloud.assignments))

    def test_replayed_deploy_does_not_duplicate_resources(self):
        job = self.create()
        self.run_job(job)
        before = self.counts()
        plan = self.store.get_slice(job['slice_id'])['plan']
        self.app.engine.deploy(plan, job['id'])
        self.assertEqual(self.counts(), before)

    def test_nova_error_is_compensated(self):
        self.cloud.error_names.add('-vm2')
        job = self.create()
        self.assertEqual(self.run_job(job)['status'], 'FAILED_CLEANED')
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))
        failed = self.store.rows("SELECT detail FROM events WHERE event='FAILED'")[0]['detail']
        self.assertIn('No valid host', failed)

    def test_missing_flavor_without_permission_fails_cleanly(self):
        self.driver.os_cfg['create_flavors'] = False
        job = self.create()
        self.assertEqual(self.run_job(job)['status'], 'FAILED_CLEANED')
        self.assertIn('create_flavors', self.store.rows("SELECT error FROM jobs")[0]['error'])
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))

    def test_stop_and_start_keep_resources(self):
        job = self.create(); self.run_job(job); before = self.counts()
        self.store.mutate(job['slice_id'], 'profesor', True, 'os-stop-00001', 'stop')
        self.assertEqual(self.run_job(job)['status'], 'STOPPED')
        self.assertTrue(all(s['status'] == 'SHUTOFF' for s in self.cloud.servers.values()))
        self.store.mutate(job['slice_id'], 'profesor', True, 'os-start-0001', 'start')
        self.assertEqual(self.run_job(job)['status'], 'READY')
        self.assertTrue(all(s['status'] == 'ACTIVE' for s in self.cloud.servers.values()))
        self.assertEqual(self.counts(), before)

    def test_cleanup_finds_resources_missing_from_journal(self):
        job = self.create(); self.run_job(job)
        with self.store.tx() as db:
            db.execute("UPDATE resources SET external_id=NULL, status='PENDING' WHERE kind IN ('network','port')")
        self.store.mutate(job['slice_id'], 'profesor', True, 'os-delete-0002', 'delete')
        self.assertEqual(self.run_job(job)['status'], 'DELETED')
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))

    def test_console_url_goes_through_tunnel(self):
        job = self.create(); self.run_job(job)
        console = self.driver.console(self.store, job['slice_id'], 'vm1')
        self.assertTrue(console['url'].startswith('http://127.0.0.1:56080/vnc_auto.html'))

    def test_linux_and_openstack_slices_share_the_same_core(self):
        image = hashlib.sha256(b'img').hexdigest()
        with self.store.tx() as db:
            db.execute('INSERT INTO images VALUES(?,?,?,?,?)', (image, 'test', 100, 1024**3, time.time()))
        (self.store.directory / 'images' / (image + '.qcow2')).write_bytes(b'img')
        linux = json.loads((ROOT / 'tests/fixtures/two-vms.json').read_text())
        for vm in linux['vms']:
            vm['image'] = image
        jobs = [self.create(linux, 'linux-create-1'), self.create(key='os-create-0002')]
        self.app.engine.process_one(); self.app.engine.process_one()
        rows = [self.store.get_slice(j['slice_id']) for j in jobs]
        self.assertEqual([(r['provider'], r['status']) for r in rows], [('linux', 'READY'), ('openstack', 'READY')])


class OpenStackAPITests(OpenStackFixture):
    """Mismo flujo, ahora por la API HTTP real del orquestador (paso 7)."""
    def setUp(self):
        super().setUp()
        self.app.keys = [{'subject': 'profesor', 'role': 'admin', 'sha256': hashlib.sha256(b'admin-token').hexdigest()},
                         {'subject': 'alumno', 'role': 'user', 'sha256': hashlib.sha256(b'user-token').hexdigest()}]
        self.server = Server(('127.0.0.1', 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()
        super().tearDown()

    def call(self, method, path, body=None, token='admin-token', key='http-key-0001'):
        c = http.client.HTTPConnection('127.0.0.1', self.server.server_address[1])
        c.request(method, path, json.dumps(body or {}), {'Authorization': 'Bearer ' + token, 'Idempotency-Key': key,
                                                          'Content-Type': 'application/json'})
        r = c.getresponse(); code, value = r.status, json.loads(r.read()); c.close()
        return code, value

    def test_template_lifecycle_over_http(self):
        spec = json.loads((ROOT / 'templates/os-lineal.json').read_text())
        code, job = self.call('POST', '/v1/slices', spec)
        self.assertEqual(code, 202)
        self.app.engine.process_one()
        sid = job['slice_id']
        listing = self.call('GET', '/v1/slices')[1]
        self.assertEqual([(x['provider'], x['status']) for x in listing], [('openstack', 'READY')])
        self.assertEqual(self.counts(), (2, 2, 2, 4, 3))
        self.assertEqual(len(self.cloud.flavors), 1)  # reutilizó el flavor de LAB5 (1 vCPU, 512 MB, 4 GB)
        diagnostics = self.call('GET', '/v1/slices/%s/diagnostics' % sid)[1]
        self.assertTrue(diagnostics['ok'])
        self.assertEqual(set(diagnostics['servers']), {'vm1', 'vm2', 'vm3'})
        code, console = self.call('POST', '/v1/slices/%s/vms/vm2/console' % sid)
        self.assertEqual(code, 201)
        self.assertTrue(console['url'].startswith('http://127.0.0.1:56080/'))
        self.assertEqual(self.call('GET', '/v1/slices/' + sid, token='user-token')[0], 404)
        self.assertEqual(self.call('POST', '/v1/slices/%s/vms/vm1/probe' % sid, {'kind': 'addresses'})[0], 409)
        self.assertIn('openstack', self.call('GET', '/v1/capabilities')[1]['providers'])
        code, delete = self.call('DELETE', '/v1/slices/' + sid, key='http-delete-1')
        self.assertEqual(code, 202)
        self.app.engine.process_one()
        self.assertEqual(self.call('GET', '/v1/operations/' + delete['id'])[1]['status'], 'SUCCEEDED')
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))

    def test_unknown_image_is_rejected_before_admission(self):
        spec = copy.deepcopy(LINEAL)
        spec['vms'][0]['image'] = 'ubuntu-que-no-existe'
        code, error = self.call('POST', '/v1/slices', spec)
        self.assertEqual(code, 409)
        self.assertIn('ubuntu-que-no-existe', error['error'])
        self.assertEqual(self.store.rows('SELECT * FROM slices'), [])

    def test_openrc_loader_keeps_only_os_variables(self):
        path = Path(self.temp.name) / 'openstack.env'
        path.write_text('# comentario\nexport OS_USERNAME=cloud_admin\nexport OS_PASSWORD="x y"\nexport PATH=/tmp\n')
        self.assertEqual(load_env_file(path), {'OS_USERNAME': 'cloud_admin', 'OS_PASSWORD': 'x y'})


if __name__ == '__main__':
    unittest.main()
