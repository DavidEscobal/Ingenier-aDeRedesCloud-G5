"""Pruebas ejecutables sin SSH/KVM; NO sustituyen la aceptación en el laboratorio."""
import concurrent.futures
import copy
import hashlib
import http.client
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from g5.agent import Agent, AgentError
from g5.api import Application, Server
from g5.backend import MemoryBackend, RemoteError, SSHBackend
from g5.console import ExpiringToken
from g5.model import Fault, validate
from g5.store import Store

ROOT = Path(__file__).resolve().parents[1]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cfg = json.loads((ROOT / 'config/cluster.example.json').read_text())
        self.cfg['retry_delay'] = 0
        self.image = hashlib.sha256(b'fake-test-image').hexdigest()
        self.spec = json.loads((ROOT / 'tests/fixtures/two-vms.json').read_text())
        for vm in self.spec['vms']:
            vm['image'] = self.image
        self.backend = MemoryBackend(self.cfg)
        self.keys = [{'subject': 'profesor', 'role': 'admin', 'sha256': hashlib.sha256(b'admin-token').hexdigest()},
                     {'subject': 'alumno', 'role': 'user', 'sha256': hashlib.sha256(b'user-token').hexdigest()}]
        self.app = Application(self.cfg, self.temp.name, self.keys, backend=self.backend)
        self.store = self.app.store
        with self.store.tx() as db:
            db.execute('INSERT INTO images VALUES(?,?,?,?,?)', (self.image, 'test', 100, 1024**3, time.time()))
        (self.store.directory / 'images' / (self.image + '.qcow2')).write_bytes(b'fake-test-image')

    def tearDown(self):
        self.app.close()
        self.temp.cleanup()

    def create(self, spec=None, owner='profesor', key='create-key-0001'):
        return self.store.create(owner, key, validate(spec or self.spec, self.cfg))

    def ready(self):
        job = self.create()
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(job['slice_id'])['status'], 'READY')
        return job


class AdmissionTests(Fixture):
    def test_duplicate_request_returns_same_operation(self):
        first = self.create()
        self.assertEqual(first['id'], self.create()['id'])
        self.assertEqual(len(self.store.rows('SELECT * FROM allocations')), 2)

    def test_conflicting_idempotency_payload_is_rejected(self):
        self.create()
        spec = copy.deepcopy(self.spec); spec['name'] = 'other'
        with self.assertRaises(Fault):
            self.create(spec)

    def test_invalid_node(self):
        self.spec['vms'][0]['worker'] = 'server9'
        with self.assertRaises(Fault):
            self.create()

    def test_injection_names(self):
        self.spec['vms'][0]['name'] = 'vm;touch /tmp/pwned'
        with self.assertRaises(Fault):
            self.create()

    def test_unknown_fields(self):
        self.spec['command'] = 'id'
        with self.assertRaises(Fault):
            self.create()

    def test_duplicate_ip_rejected(self):
        self.spec['vms'][1]['nics'][0]['ip'] = self.spec['vms'][0]['nics'][0]['ip']
        with self.assertRaises(Fault):
            self.create()

    def test_management_and_transit_overlap_rejected(self):
        for cidr in ('10.0.10.0/24', '172.30.0.0/24'):
            spec = copy.deepcopy(self.spec); spec['networks'][0]['cidr'] = cidr
            with self.assertRaises(Fault):
                validate(spec, self.cfg)

    def test_bad_publication_rejected(self):
        self.spec['publications'][0]['external_port'] = 22
        with self.assertRaises(Fault):
            self.create()

    def test_no_bool_resource(self):
        self.spec['vms'][0]['vcpus'] = True
        with self.assertRaises(Fault):
            self.create()

    def test_missing_image_and_no_partial_reservations(self):
        self.spec['vms'][1]['image'] = 'a' * 64
        with self.assertRaises(Fault):
            self.create()
        self.assertEqual(self.store.rows('SELECT * FROM allocations'), [])
        self.assertEqual(self.store.rows('SELECT * FROM leases'), [])

    def test_capacity_failure_rolls_back_entire_request(self):
        self.spec['vms'][1]['memory_mb'] = 4096
        with self.assertRaises(Fault):
            self.create()
        self.assertEqual(self.store.rows('SELECT * FROM allocations'), [])

    def test_concurrent_admission_cannot_overcommit(self):
        spec = copy.deepcopy(self.spec); spec['publications'] = []
        def submit(i):
            try:
                return self.create(spec, key='parallel-%04d' % i)
            except Fault:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            jobs = list(pool.map(submit, range(12)))
        self.assertEqual(sum(x is not None for x in jobs), 2)
        usage = self.store.rows('SELECT worker,SUM(cpu) AS cpu FROM allocations GROUP BY worker')
        self.assertTrue(all(r['cpu'] == 2 for r in usage))

    def test_concurrent_same_idempotency_key(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            jobs = list(pool.map(lambda _: self.create(), range(12)))
        self.assertEqual(len({x['id'] for x in jobs}), 1)

    def test_reuse_inner_vlan_and_cidr_isolated_by_outer_vlan(self):
        self.spec['publications'] = []
        a = self.create(key='slice-key-1'); b = self.create(key='slice-key-2')
        pa = self.store.get_slice(a['slice_id'])['plan']; pb = self.store.get_slice(b['slice_id'])['plan']
        self.assertNotEqual(pa['svid'], pb['svid'])
        self.assertNotEqual(pa['transit'], pb['transit'])
        strip = lambda nets: [{k: v for k, v in n.items() if k != 'svid'} for n in nets]
        self.assertEqual(strip(pa['networks']), strip(pb['networks']))
        self.assertFalse({n['svid'] for n in pa['networks']} & {n['svid'] for n in pb['networks']})

    def test_duplicate_public_port_rejected_atomically(self):
        self.create()
        with self.assertRaises(Fault):
            self.create(key='slice-key-2')
        self.assertEqual(len(self.store.rows('SELECT * FROM allocations')), 2)

    def test_drain_worker_blocks_new_requests(self):
        self.app.route('PATCH', '/v1/nodes/server1', {'enabled': False}, 'profesor', True, '')
        with self.assertRaises(Fault):
            self.create()


class WorkflowTests(Fixture):
    def test_full_lifecycle_removes_unused_bases_and_own_resources(self):
        job = self.ready(); sid = job['slice_id']
        delete = self.store.mutate(sid, 'profesor', True, 'delete-key-1', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(sid)['status'], 'DELETED')
        self.assertEqual(self.store.rows('SELECT * FROM allocations'), [])
        self.assertFalse(self.backend.resources)
        self.assertFalse(self.backend.images)
        self.assertEqual(self.store.rows('SELECT status FROM jobs WHERE id=?', (delete['id'],))[0]['status'], 'SUCCEEDED')

    def test_phase2_without_managed_switch_skips_fabric(self):
        """Fase 2: el switch del laboratorio ya transporta VLAN; sin 'switch' no hay fabric_add/fabric_delete."""
        self.app.close()
        self.cfg.pop('switch')
        self.backend = MemoryBackend(self.cfg)
        self.assertNotIn('ofs', self.backend.nodes)
        self.app = Application(self.cfg, self.temp.name, self.keys, backend=self.backend)
        self.store = self.app.store
        job = self.ready(); sid = job['slice_id']
        self.store.mutate(sid, 'profesor', True, 'delete-key-sw', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(sid)['status'], 'DELETED')
        actions = {a for _, a, _ in self.backend.calls}
        self.assertTrue({'prepare', 'gateway', 'delete'} <= actions)
        self.assertFalse(actions & {'fabric_add', 'fabric_delete'})
        self.assertFalse(self.backend.resources)

    def test_temporary_failure_retries_successfully(self):
        self.backend.failures[('server1', 'network')] = 1
        self.ready()
        self.assertTrue(self.store.rows("SELECT * FROM events WHERE event='RETRY'"))

    def test_permanent_create_failure_compensates(self):
        self.backend.failures[('server2', 'vm_ensure')] = 10
        job = self.create(); self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(job['slice_id'])['status'], 'FAILED_CLEANED')
        self.assertFalse(self.backend.resources)
        self.assertEqual(self.store.rows('SELECT * FROM allocations'), [])

    def test_unknown_cleanup_holds_reservations_until_retry(self):
        self.backend.failures[('server2', 'vm_ensure')] = 10
        self.backend.failures[('server2', 'delete')] = 10
        job = self.create(); self.app.engine.process_one(); sid = job['slice_id']
        self.assertEqual(self.store.get_slice(sid)['status'], 'ERROR_CLEANUP')
        self.assertEqual(len(self.store.rows('SELECT * FROM allocations')), 2)
        self.backend.failures.clear()
        self.store.mutate(sid, 'profesor', True, 'retry-delete-key', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.rows('SELECT * FROM allocations'), [])

    def test_restart_replays_running_job_without_duplicate_vms(self):
        job = self.create(); claimed = self.store.claim()
        self.app.engine.deploy(self.store.get_slice(job['slice_id'])['plan'], claimed['id'])
        self.store.recover(); self.app.engine.process_one()
        vms = sum(len(x['vms']) for x in self.backend.resources.values())
        self.assertEqual(vms, 2)
        self.assertEqual(self.store.rows('SELECT status FROM jobs')[0]['status'], 'SUCCEEDED')

    def test_lost_response_after_vm_creation_is_idempotent(self):
        original = self.backend.call
        raised = [False]
        def lost(node, action, **params):
            result = original(node, action, **params)
            if action == 'vm_ensure' and not raised[0]:
                raised[0] = True; raise RemoteError('Respuesta perdida DESPUÉS del efecto')
            return result
        self.backend.call = lost
        self.ready()
        self.assertEqual(sum(len(x['vms']) for x in self.backend.resources.values()), 2)

    def test_delete_one_slice_preserves_other(self):
        self.spec['publications'] = []
        a = self.create(key='create-slice-a'); b = self.create(key='create-slice-b')
        self.app.engine.process_one(); self.app.engine.process_one()
        self.store.mutate(a['slice_id'], 'profesor', True, 'delete-slice-a', 'delete')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(b['slice_id'])['status'], 'READY')
        self.assertEqual(len(self.store.rows('SELECT * FROM allocations')), 2)

    def test_simultaneous_delete_and_reconcile_are_exclusive(self):
        job = self.ready(); sid = job['slice_id']
        self.store.mutate(sid, 'profesor', True, 'delete-key-1', 'delete')
        with self.assertRaises(Fault):
            self.store.mutate(sid, 'profesor', True, 'reconcile-key', 'reconcile')

    def test_reconcile_failure_does_not_destroy_existing_disks(self):
        job = self.ready(); sid = job['slice_id']
        self.backend.failures[('server2', 'network')] = 10
        self.store.mutate(sid, 'profesor', True, 'reconcile-key', 'reconcile')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(sid)['status'], 'ERROR')
        self.assertEqual(len(self.store.rows('SELECT * FROM allocations')), 2)
        self.assertTrue(self.backend.resources)

    def test_stop_start_keeps_disks_networks_and_reservations(self):
        job = self.ready(); sid = job['slice_id']
        self.store.mutate(sid, 'profesor', True, 'stop-key-0001', 'stop')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(sid)['status'], 'STOPPED')
        self.assertEqual(len(self.store.rows('SELECT * FROM allocations')), 2)
        self.store.mutate(sid, 'profesor', True, 'start-key-001', 'start')
        self.app.engine.process_one()
        self.assertEqual(self.store.get_slice(sid)['status'], 'READY')

    def test_smart_image_deletion_rejects_referenced_base(self):
        self.ready()
        with self.assertRaises(Fault):
            self.app.route('DELETE', '/v1/images/' + self.image, {}, 'profesor', True, '')

    def test_gc_preserves_pinned_image_then_removes_unused(self):
        job = self.ready()
        gc = self.backend.call('server1', 'cache_gc', all_unused=True)
        self.assertEqual(gc['removed'], [])
        self.store.mutate(job['slice_id'], 'profesor', True, 'delete-key-1', 'delete')
        self.app.engine.process_one()
        gc = self.backend.call('server1', 'cache_gc', all_unused=True)
        self.assertEqual(gc['removed'], [])
        self.assertNotIn(('server1', self.image), self.backend.images)

    def test_bad_image_hash_never_enters_catalog(self):
        with self.assertRaises(Fault):
            self.app.upload('b' * 64, 'mal', 3, io.BytesIO(b'bad'))
        self.assertFalse((self.store.directory / 'images' / ('b' * 64 + '.qcow2')).exists())

    def test_readding_store_cannot_remove_reserved_worker(self):
        self.create()
        cfg = copy.deepcopy(self.cfg); del cfg['workers']['server1']
        with self.assertRaises(Fault):
            Store(self.temp.name, cfg)


class SecurityAndHTTPTests(Fixture):
    def test_user_cannot_read_another_slice(self):
        job = self.ready()
        with self.assertRaises(Fault) as error:
            self.app.route('GET', '/v1/slices/' + job['slice_id'], {}, 'alumno', False, '')
        self.assertEqual(error.exception.status, 404)

    def test_detail_shows_catalog_image_name_not_hash(self):
        # Observación del JP: el detalle de un slice Linux mostraba el SHA-256 de la imagen en vez de su nombre.
        job = self.ready()
        status, row = self.app.route('GET', '/v1/slices/' + job['slice_id'], {}, 'profesor', True, '')
        self.assertEqual(status, 200)
        self.assertEqual({v['image_name'] for v in row['spec']['vms']}, {'test'})
        self.assertEqual({v['image'] for v in row['spec']['vms']}, {self.image})          # la spec guardada no cambia
        self.assertNotIn('image_name', json.dumps(self.store.get_slice(job['slice_id'])['spec']))

    def test_metrics_for_monitoring(self):
        job = self.ready()
        with self.assertRaises(Fault) as error:
            self.app.route('GET', '/v1/metrics', {}, 'alumno', False, '')
        self.assertEqual(error.exception.status, 403)
        data = self.app.route('GET', '/v1/metrics', {}, 'svc', True, '')[1]
        self.assertEqual([r['node'] for r in data['linux']], sorted(self.cfg['workers']))
        used = [r for r in data['linux'] if r['allocated']['vms']]
        self.assertTrue(used)
        for row in used:
            self.assertEqual(row['metrics']['cpu_cores'], 4)
            self.assertEqual({v['sid'] for v in row['metrics']['vms']}, {job['slice_id']})
        self.backend.failures[('server1', 'metrics')] = 1
        data = self.app.route('GET', '/v1/metrics', {}, 'svc', True, '')[1]
        self.assertIn('Fallo inyectado', data['linux'][0]['error'])
        # Observabilidad: slices por estado, trabajos activos y totales de eventos (contadores para Prometheus)
        platform = data['platform']
        self.assertIn({'provider': 'linux', 'status': 'READY', 'n': 1}, platform['slices'])
        self.assertEqual((platform['jobs_active'], platform['oldest_active_job_s']), (0, 0))
        self.assertEqual(platform['events']['READY'], 1)
        self.assertEqual(platform['events']['FAILED'], 0)

    def test_user_cannot_administer_nodes(self):
        with self.assertRaises(Fault) as error:
            self.app.route('PATCH', '/v1/nodes/server1', {'enabled': False}, 'alumno', False, '')
        self.assertEqual(error.exception.status, 403)

    def test_console_token_expiration_revocation_and_slice_state(self):
        job = self.ready(); sid = job['slice_id']; token = 'secret-console-test'
        h = hashlib.sha256(token.encode()).hexdigest()
        with self.store.tx() as db:
            db.execute('INSERT INTO tokens(hash,slice_id,vm,port,expires) VALUES(?,?,?,?,?)', (h, sid, 'vm1', 61234, time.time() + 60))
        resolver = ExpiringToken(self.store.path)
        self.assertEqual(resolver.lookup(token), ['127.0.0.1', '61234'])
        self.assertIsNone(resolver.lookup('not-the-token'))
        with self.store.tx() as db:
            db.execute('UPDATE tokens SET expires=?', (time.time()-1,))
        self.assertIsNone(resolver.lookup(token))
        with self.store.tx() as db:
            db.execute('UPDATE tokens SET expires=?,revoked=1', (time.time()+60,))
        self.assertIsNone(resolver.lookup(token))

    def test_token_never_stored_in_plaintext(self):
        self.assertNotIn('admin-token', json.dumps(self.keys))
        with self.assertRaises(Fault):
            self.app.identity('Bearer invalid')

    def test_real_http_auth_create_poll_and_diagnostics(self):
        server = Server(('127.0.0.1', 0), self.app)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        port = server.server_address[1]
        def call(method, path, body=None, token='admin-token'):
            c = http.client.HTTPConnection('127.0.0.1', port)
            c.request(method, path, json.dumps(body or {}), {'Authorization': 'Bearer ' + token, 'Idempotency-Key': 'http-create-key', 'Content-Type': 'application/json'})
            r = c.getresponse(); code, value = r.status, json.loads(r.read()); c.close()
            return code, value
        try:
            self.assertEqual(call('GET', '/v1/slices', token='bad')[0], 401)
            code, job = call('POST', '/v1/slices', self.spec)
            self.assertEqual(code, 202)
            self.app.engine.process_one()
            self.assertEqual(call('GET', '/v1/operations/' + job['id'])[1]['status'], 'SUCCEEDED')
            self.assertEqual(call('GET', '/v1/slices/' + job['slice_id'] + '/diagnostics')[0], 200)
            self.assertEqual(call('GET', '/v1/capabilities')[1]['simulated'], True)
        finally:
            server.shutdown(); server.server_close(); thread.join()


class AgentTests(Fixture):
    def agent(self, role='gateway'):
        cfg = dict(self.cfg['common'], **(self.cfg['gateway'] if role == 'gateway' else self.cfg['workers']['server1']))
        cfg['state_dir'] = self.temp.name + '/node'
        return Agent(cfg)

    def test_metrics_cpu_real_por_host_y_vm(self):
        agent = self.agent('worker'); proc = Path(self.temp.name) / 'proc'
        sid = 'a' * 32
        vm = proc / '4242'; other = proc / '77'
        for d in (vm, other):
            d.mkdir(parents=True)
        (vm / 'cmdline').write_bytes(b'qemu-system-x86_64\0-name\0g5-' + sid.encode() + b'-vm1\0-m\0512\0')
        (other / 'cmdline').write_bytes(b'sshd\0')
        (vm / 'status').write_text('Name:\tqemu\nVmRSS:\t  262144 kB\n')
        (proc / 'meminfo').write_text('MemTotal:  4000000 kB\nMemFree: 100 kB\nMemAvailable: 2048000 kB\n')

        def sample(total_busy, idle, vm_ticks):
            (proc / 'stat').write_text('cpu  %d 0 0 %d 0 0 0 0 0 0\ncpu0 1 1 1 1\n' % (total_busy, idle))
            (vm / 'stat').write_text('4242 (qemu system) S ' + ' '.join(['0'] * 10) + ' %d 0 0 0\n' % vm_ticks)
        sample(1000, 9000, 500)
        agent.proc_root = str(proc)
        # En 1 s: 200 ticks ocupados de 400 (50 %) y la VM usa 50 ticks (0,5 CPU con 100 Hz).
        with mock.patch('g5.agent.time.sleep', side_effect=lambda s: sample(1200, 9200, 550)), \
                mock.patch('g5.agent.time.monotonic', side_effect=[0.0, 1.0]), \
                mock.patch('g5.agent.os.cpu_count', return_value=4), \
                mock.patch('g5.agent.os.sysconf', create=True, return_value=100):
            m = agent.metrics(interval=1)
        self.assertEqual(m['cpu_cores'], 4)
        self.assertEqual(m['cpu_real_cent'], 200)
        self.assertEqual(m['memory_available_mb'], 2000)
        self.assertEqual(m['vms'], [{'sid': sid, 'vm': 'vm1', 'pid': 4242, 'rss_mb': 256, 'cpu_cent': 50}])
        with self.assertRaises(AgentError):
            agent.metrics(interval=60)

    def test_each_link_gets_its_own_outer_vlan_and_patch_pair(self):
        # Ex2 15b–e: una VM que hace de switch entre dos enlaces. Con una S-VLAN por slice, br-int y el switch
        # físico aprendían la MAC de la VM remota en el servidor de la VM switch y descartaban la respuesta.
        self.spec['publications'] = []
        self.spec['networks'].append({'name': 'l2', 'cvid': 101})
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        svids = [n['svid'] for n in plan['networks']]
        self.assertEqual(len(set(svids)), len(svids))
        self.assertEqual(plan['svid'], svids[0])
        self.assertEqual(len(self.store.rows('SELECT svid FROM link_svids WHERE slice_id=?', (plan['id'],))), len(svids) - 1)
        agent = self.agent('worker'); agent.manifest_path(plan['id']).write_text(json.dumps(plan))
        commands = []
        def fake(*args, **kw):
            commands.append(' '.join(map(str, args))); return ''
        with mock.patch.object(agent, 'fabric_add') as fabric, mock.patch.object(agent, 'owned_ovs'),                 mock.patch('g5.agent.output', side_effect=fake):
            agent.network(plan['id'])
        self.assertEqual(fabric.call_args.kwargs['svids'], sorted(svids))
        for i, net in enumerate(plan['networks']):
            customer, provider = agent.link_names(plan, i)
            self.assertLessEqual(len(provider), 15)
            self.assertTrue(any('add-port br-int ' + provider in c and 'tag=%d' % net['svid'] in c
                                and 'cvlans=%d' % net['cvid'] in c and 'dot1q-tunnel' in c for c in commands))
            self.assertTrue(any('add-port ' in c and customer in c and 'trunks=%d' % net['cvid'] in c for c in commands))
        self.store.release(plan['id'], 'DELETED')
        self.assertFalse(self.store.rows('SELECT svid FROM link_svids WHERE slice_id=?', (plan['id'],)))

    def test_vxlan_transport_builds_a_star_through_the_gateway(self):
        # Con VXLAN el switch físico solo ve las MAC de los servidores (la VM switch del Ex2 15e entre servidores).
        self.cfg['transport'] = 'vxlan'
        self.spec['publications'] = []
        self.spec['networks'].append({'name': 'l2', 'cvid': 101})
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        self.assertEqual(plan['transport'], 'vxlan')
        self.assertEqual(plan['tunnel']['hub'], 'server4')
        self.assertEqual(plan['tunnel']['endpoints']['server4'], '10.0.10.4')
        for role, peers in (('worker', ['server4']), ('gateway', sorted(set(plan['tunnel']['endpoints']) - {'server4'}))):
            agent = self.agent(role); agent.manifest_path(plan['id']).write_text(json.dumps(plan))
            commands = []
            with mock.patch.object(agent, 'fabric_add') as fabric, mock.patch.object(agent, 'owned_ovs'),                     mock.patch('g5.agent.output', side_effect=lambda *a, **k: commands.append(' '.join(map(str, a))) or ''):
                result = agent.network(plan['id'])
            fabric.assert_not_called()                      # sin S-VLAN en el switch ni en br-int
            self.assertFalse(any('br-int' in c for c in commands))
            self.assertEqual(len(result['tunnels']), len(plan['networks']) * len(peers))
            self.assertEqual({x['peer'] for x in result['tunnels']}, set(peers))
            for net in plan['networks']:
                self.assertTrue(any('type=vxlan' in c and 'options:key=%d' % net['svid'] in c
                                    and 'tag=%d' % net['cvid'] in c for c in commands))
            self.assertTrue(all(len(x['port']) <= 15 for x in result['tunnels']))

    def test_fabric_records_from_before_per_link_svids_are_still_removed(self):
        agent = self.agent('worker'); sid = 'a' * 32
        path = agent.root / 'switch' / (sid + '.json'); path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'svid': 1000, 'added': ['ens4']}))
        commands = []
        with mock.patch('g5.agent.output', side_effect=lambda *a, **k: commands.append(' '.join(map(str, a))) or ''),                 mock.patch('g5.agent.atomic'):
            agent.fabric_delete(sid)
        self.assertIn('ovs-vsctl remove Port ens4 trunks 1000', commands)

    def test_real_qinq_command_builder(self):
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        agent = self.agent('worker'); agent.manifest_path(plan['id']).write_text(json.dumps(plan))
        commands = []
        def fake(*args, **kw):
            commands.append(args); return ''
        with mock.patch.object(agent, 'fabric_add'), mock.patch.object(agent, 'owned_ovs'), mock.patch('g5.agent.output', side_effect=fake):
            agent.network(plan['id'])
        flattened = [' '.join(map(str, c)) for c in commands]
        self.assertTrue(any('vlan_mode=dot1q-tunnel' in c and 'tag=1000' in c and 'cvlans=100' in c and 'qinq-ethtype=802.1ad' in c for c in flattened))
        self.assertTrue(any('vlan_mode=trunk trunks=100' in c for c in flattened))
        self.assertFalse(any('del-br br-int' in c for c in flattened))

    def test_dot1q_transport_uses_one_plain_vlan_per_link_like_lab3(self):
        # LAB3: TAP en modo access con la VLAN del enlace y br-int como troncal 802.1Q (sin 802.1ad).
        self.cfg['transport'] = 'dot1q'
        self.spec['publications'] = []
        self.spec['networks'].append({'name': 'l2', 'cvid': 101})
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        self.assertEqual(plan['transport'], 'dot1q')
        svids = [n['svid'] for n in plan['networks']]
        self.assertEqual(len(set(svids)), len(svids))
        agent = self.agent('worker'); agent.manifest_path(plan['id']).write_text(json.dumps(plan))
        commands = []
        with mock.patch.object(agent, 'fabric_add') as fabric, mock.patch.object(agent, 'owned_ovs'), \
                mock.patch('g5.agent.output', side_effect=lambda *a, **k: commands.append(' '.join(map(str, a))) or ''):
            result = agent.network(plan['id'])
        self.assertEqual(result['transport'], 'dot1q')
        self.assertEqual(fabric.call_args.kwargs['svids'], sorted(svids))
        self.assertFalse(any('dot1q-tunnel' in c or '802.1ad' in c for c in commands))
        for i, net in enumerate(plan['networks']):
            customer, provider = agent.link_names(plan, i)
            self.assertTrue(any('add-port br-int ' + provider in c and 'vlan_mode=trunk trunks=%d' % net['svid'] in c
                                for c in commands))
            self.assertTrue(any('add-port ' in c and customer in c and 'trunks=%d' % net['svid'] in c for c in commands))
            self.assertEqual(agent.vlan(plan, net), net['svid'])

    def test_vlan_scope_removes_and_restores_only_its_vlans(self):
        agent = self.agent('worker'); sid = 'c' * 32
        agent.cfg['data_ports'] = ['ens3']
        trunks = set()
        commands = []

        def fake(*args, **kw):
            commands.append(' '.join(map(str, args)))
            if args[:3] == ('ovs-vsctl', 'set', 'Port'):
                trunks.update(range(4096))
            elif args[:3] == ('ovs-vsctl', 'remove', 'Port'):
                trunks.discard(int(args[-1]))
            elif args[:3] == ('ovs-vsctl', 'add', 'Port'):
                trunks.add(int(args[-1]))
            return ''
        write = mock.patch('g5.agent.atomic', side_effect=lambda path, value: Path(path).write_text(json.dumps(value)))
        ports = lambda: {'ens3': ('trunk', set(), set(trunks))}
        with mock.patch('g5.agent.output', side_effect=fake), mock.patch('g5.agent.port_vlans', side_effect=ports), write:
            agent.vlan_scope(sid, {'uplink': [150, 151]})
            self.assertEqual(set(range(4096)) - trunks, {150, 151})   # troncal sin lista → explícita sin 150/151
            agent.vlan_scope(sid, {'uplink': [150]})                  # repetir no duplica
            self.assertEqual(agent.vlan_unscope(sid), {'restored': 2})
        self.assertEqual(trunks, set(range(4096)))
        self.assertEqual(sum('remove Port ens3 trunks' in c for c in commands), 2)
        with self.assertRaises(AgentError):
            agent.vlan_scope(sid, {'worker9': [150]})                  # un servidor solo limita su propio uplink

    def test_mac_alias_rewrites_remote_neighbor_macs_on_the_uplink_and_undoes_it(self):
        # Caso D: las MAC de vecinas remotas salen con alias 06:.. y se restauran al volver.
        agent = self.agent('worker'); sid = 'd' * 32
        agent.cfg.update(role='compute', bridge='br-vlan', data_ports=['ens3'])
        calls = []

        def fake(*args, **kw):
            calls.append((args, kw.get('input')))
            return {('ovs-vsctl', 'port-to-br', 'ens3'): 'br-vlan',
                    ('ovs-vsctl', 'get', 'Interface', 'phy-br-vlan', 'ofport'): '2',
                    ('ovs-vsctl', 'get', 'Interface', 'ens3', 'ofport'): '1'}.get(args, '')
        write = mock.patch('g5.agent.atomic', side_effect=lambda path, value: Path(path).write_text(json.dumps(value)))
        with mock.patch('g5.agent.output', side_effect=fake), write:
            self.assertEqual(agent.mac_alias(sid, ['fa:16:3e:00:00:01', 'fa:16:3e:00:00:03']), {'aliased': 2})
            flows = next(i for a, i in calls if 'add-flows' in a).splitlines()
            self.assertEqual(len(flows), 8)
            self.assertTrue(all(f.startswith('cookie=0x' + 'd' * 16 + ',table=0,') for f in flows))
            self.assertIn('in_port=2,arp,dl_src=fa:16:3e:00:00:01,actions=set_field:06:16:3e:00:00:01->eth_src,'
                          'set_field:06:16:3e:00:00:01->arp_sha,resubmit(,0)', flows[0])
            self.assertIn('in_port=1,dl_dst=06:16:3e:00:00:03,actions=set_field:fa:16:3e:00:00:03->eth_dst,output:2', flows[-1])
            self.assertEqual(agent.mac_unalias(sid), {'removed': 2})
            self.assertEqual(agent.mac_unalias(sid), {'removed': 0})
        self.assertEqual(sum(a == ('ovs-ofctl', 'del-flows', 'br-vlan', 'cookie=0x' + 'd' * 16 + '/-1') for a, _ in calls), 2)
        for bad in (['06:16:3e:00:00:01'], ['fb:16:3e:00:00:01'], ['fa:16:3e:00:00:01', 'fe:16:3e:00:00:01'], ['FA:16']):
            with self.assertRaises(AgentError):
                agent.mac_alias(sid, bad)
        agent.cfg['role'] = 'gateway'          # solo computes de OpenStack y workers Linux
        with self.assertRaises(AgentError):
            agent.mac_alias(sid, ['fa:16:3e:00:00:01'])

    def test_edge_forwards_gateway_ports_to_published_vms_in_its_own_chains(self):
        # R5-I-05 (DNAT del LAB6): solo cadenas G5EDGE*; los enganches apuntan a la IP pública y no hay DROP.
        agent = self.agent('worker'); sid, other = 'e' * 32, 'f' * 32
        agent.cfg.update(role='edge', name='gateway', public_ip='10.20.11.245', port_range=[2200, 2299],
                         targets=['10.60.9.0/24', '10.60.10.0/24'])
        (agent.root / 'edge').mkdir(exist_ok=True)
        commands, restores = [], []

        def fake(*args, **kw):
            commands.append(args)
            if 'input' in kw:
                restores.append(kw['input'])
            return ''
        forward = {'protocol': 'tcp', 'port': 2200, 'to_ip': '10.60.10.106', 'to_port': 22, 'sources': ['10.8.0.0/16']}
        write = mock.patch('g5.agent.atomic', side_effect=lambda path, value: Path(path).write_text(json.dumps(value)))
        with mock.patch('g5.agent.output', side_effect=fake), write, \
                mock.patch('g5.agent.run', return_value=(1, '')), mock.patch.object(Agent, 'ip_forward', return_value=True):
            self.assertEqual(agent.edge_publish(sid, [forward]), {'published': 1, 'public_ip': '10.20.11.245'})
            nat, filt = restores[-2], restores[-1]
            self.assertIn('-A G5EDGE -s 10.8.0.0/16 -p tcp --dport 2200 -j DNAT --to-destination 10.60.10.106:22', nat)
            self.assertIn('-A G5EDGE-S -d 10.60.10.106 -p tcp --dport 22 -m conntrack --ctstate DNAT -j MASQUERADE', nat)
            self.assertIn('-A G5EDGE-F -d 10.60.10.106 -p tcp --dport 22 -m conntrack --ctstate DNAT -j ACCEPT', filt)
            self.assertNotIn('DROP', nat + filt)
            self.assertIn(('iptables', '-w', '10', '-t', 'nat', '-I', 'PREROUTING', '1', '-d', '10.20.11.245', '-j', 'G5EDGE'),
                          commands)
            with self.assertRaises(AgentError):            # otro slice no puede tomar el mismo puerto
                agent.edge_publish(other, [forward])
            for bad in (dict(forward, port=5821), dict(forward, to_ip='192.168.201.4'), dict(forward, sources=['10.8.0.1/16']),
                        dict(forward, protocol='icmp'), dict(forward, extra=1)):
                with self.assertRaises(AgentError):
                    agent.edge_publish(other, [bad])
            self.assertEqual(agent.edge_unpublish(sid), {'removed': 1})
            self.assertNotIn('DNAT', restores[-2])          # cadenas vacías: el acceso quedó cerrado
            # Linux: hacia server4 sin enmascarar (filtra por el origen real y responde por el gateway)
            linux = dict(forward, to_ip='10.60.9.4', to_port=20000, masquerade=False)
            agent.edge_publish(other, [linux])
            self.assertIn('--to-destination 10.60.9.4:20000', restores[-2])
            self.assertNotIn('MASQUERADE', restores[-2])
            with self.assertRaises(AgentError):
                agent.edge_publish(other, [dict(linux, masquerade='no')])
            agent.edge_unpublish(other)
        agent.cfg.update(role='switch', scope_ports={'server1': 'ens4'})
        self.assertEqual(agent.scope_port('server1'), 'ens4')
        with self.assertRaises(AgentError):
            agent.scope_port('server9')
        agent.cfg.update(role='edge')
        del agent.cfg['scope_ports']
        with mock.patch('g5.agent.output', side_effect=fake), write, \
                mock.patch('g5.agent.run', return_value=(1, '')), mock.patch.object(Agent, 'ip_forward', return_value=True):
            self.assertEqual(agent.edge_unpublish(sid), {'removed': 0})
            self.assertEqual(agent.edge_unpublish(sid), {'removed': 0})
        with mock.patch.object(Agent, 'ip_forward', return_value=False), write:
            with self.assertRaises(AgentError):            # no se cambia la configuración del gateway
                agent.edge_publish(sid, [forward])
        agent.cfg['role'] = 'compute'
        with self.assertRaises(AgentError):
            agent.edge_publish(sid, [forward])

    def test_filtered_slice_with_internet_uses_data_egress_only_when_server4_has_one(self):
        # 29/11: en el VNRT la salida de server4 es MPLink1 (no hay data_mac); gateway_data fallaba siempre.
        self.cfg['transport'] = 'dot1q'
        for vm in self.spec['vms']:
            vm.update(inbound_rules=[{'protocol': 'icmp', 'cidr': '192.168.50.0/24'}],
                      outbound_rules=[{'protocol': 'all', 'cidr': '0.0.0.0/0'}])
        self.create(); self.app.engine.process_one()
        actions = [a for n, a, _ in self.backend.calls if n == self.cfg['gateway']['name'] and a.startswith('gateway')]
        self.assertEqual(actions, ['gateway'])
        self.cfg['gateway']['data_mac'] = 'fa:16:3e:00:00:04'
        self.create(dict(self.spec, name='con-salida-de-datos', publications=[]), key='create-key-0002')
        self.app.engine.process_one()
        actions = [a for n, a, _ in self.backend.calls if n == self.cfg['gateway']['name'] and a.startswith('gateway')]
        self.assertEqual(actions[-1], 'gateway_data')

    def test_linux_dot1q_scopes_ovs1_and_publishes_ssh_on_the_group_gateway(self):
        # R5-I-06 y R5-I-05 en Linux: ovs1 solo lleva la VLAN del enlace a server1, server2 y server4 (puerta del
        # slice); el SSH publicado en server4 queda además en el gateway del grupo, sin enmascarar el origen.
        self.cfg['transport'] = 'dot1q'
        self.cfg['linux_switch'] = {'name': 'ovs1', 'host': '10.20.11.245', 'ssh_port': 5815,
                                    'ports': {'server1': 'ens4', 'server2': 'ens5', 'server3': 'ens6',
                                              'server4': 'ens7', 'mplink1': 'ens8', 'gateway': 'ens9'}}
        self.cfg['edge'] = {'name': 'gateway', 'host': '10.20.11.245', 'public_ip': '10.20.11.245', 'port_range': [2200, 2201]}
        job = self.create(); self.app.engine.process_one()
        row = self.store.get_slice(job['slice_id'])
        self.assertEqual(row['status'], 'READY', self.store.rows('SELECT * FROM events'))
        svid = row['plan']['networks'][0]['svid']
        calls = [(n, a, p) for n, a, p in self.backend.calls]
        [scope] = [p for n, a, p in calls if n == 'ovs1' and a == 'vlan_scope']
        self.assertEqual(scope['blocked'], {'server3': [svid], 'mplink1': [svid], 'gateway': [svid]})
        self.assertFalse([1 for n, a, _ in calls if a == 'vlan_scope' and n.startswith('server')])  # enlace compartido
        [publish] = [p for n, a, p in calls if n == 'gateway' and a == 'edge_publish']
        pub = row['plan']['publications'][0]
        self.assertEqual(publish['forwards'], [{'protocol': 'tcp', 'port': 2200, 'to_ip': self.cfg['gateway']['external_ip'],
                                                'to_port': pub['external_port'], 'sources': pub['allowed_sources'],
                                                'masquerade': False}])
        events = self.store.rows("SELECT detail FROM events WHERE slice_id=? AND event IN ('SSH','SCOPE')", (job['slice_id'],))
        self.assertTrue(any(e['detail'].startswith('vm1 → 10.20.11.245:2200') for e in events))
        self.store.mutate(job['slice_id'], 'profesor', True, 'linux-del', 'delete'); self.app.engine.process_one()
        actions = [(n, a) for n, a, _ in self.backend.calls]
        self.assertIn(('gateway', 'edge_unpublish'), actions)
        self.assertIn(('ovs1', 'vlan_unscope'), actions)
        self.assertFalse(self.store.rows("SELECT * FROM ports WHERE protocol='edge/tcp'"))

        # Enlace con todas sus VMs en un servidor: no sale de su br-int (uplink) ni llega a otro puerto de ovs1.
        from g5.drivers.linux import LinuxDriver
        driver = LinuxDriver(self.cfg)
        plan = {'networks': [{'name': 'l1', 'svid': 1000}, {'name': 'l2', 'svid': 1001}],
                'vms': [{'name': 'a', 'worker': 'server1', 'nics': [{'network': 'l1'}, {'network': 'l2'}]},
                        {'name': 'b', 'worker': 'server1', 'nics': [{'network': 'l1'}]},
                        {'name': 'c', 'worker': 'server2', 'nics': [{'network': 'l2'}]}]}
        switch, uplinks = driver.scope_plan(plan)
        self.assertEqual(uplinks, {'server1': [1000]})
        self.assertEqual(switch['server1'], [1000])
        self.assertEqual(switch['server3'], [1000, 1001])

    def test_linux_switch_vm_gets_mac_alias_for_remote_neighbors_on_its_server(self):
        # MS-32: vm1 (server1) - vm2 switch (server2) - vm3 (server3); el alias va en server2 para vm1 y vm3.
        from g5.drivers.linux import LinuxDriver
        plan = {'vms': [
            {'name': 'vm1', 'worker': 'server1', 'nics': [{'network': 'l12', 'mac': '02:00:00:00:00:01'}]},
            {'name': 'vm2', 'worker': 'server2', 'ovs_bridge': True,
             'nics': [{'network': 'inet', 'mac': '02:00:00:00:00:20'}, {'network': 'l12', 'mac': '02:00:00:00:00:21'},
                      {'network': 'l23', 'mac': '02:00:00:00:00:22'}]},
            {'name': 'vm3', 'worker': 'server3', 'nics': [{'network': 'l23', 'mac': '02:00:00:00:00:03'}]},
            {'name': 'vm4', 'worker': 'server2', 'nics': [{'network': 'l23', 'mac': '02:00:00:00:00:04'}]}]}
        plan['networks'] = [{'name': 'inet', 'cidr': '10.200.2.0/27'}, {'name': 'l12'}, {'name': 'l23'}]
        self.assertEqual(LinuxDriver.alias_plan(plan), {'server2': ['02:00:00:00:00:01', '02:00:00:00:00:03']})
        self.assertEqual(LinuxDriver.alias_plan(dict(plan, vms=plan['vms'][:1])), {})
        # Sin la marca ovs_bridge (OVS a mano, Ex2 paso 15.b): vm2 tiene dos enlaces sin IP y recibe el mismo alias
        manual = dict(plan, vms=[dict(v, ovs_bridge=False) for v in plan['vms']])
        self.assertEqual(LinuxDriver.alias_plan(manual), {'server2': ['02:00:00:00:00:01', '02:00:00:00:00:03']})
        self.assertEqual(LinuxDriver.switch_capable(manual), {'vm2': ['l12', 'l23']})

        agent = self.agent('worker'); sid = 'c' * 32
        agent.cfg.update(bridge='br-int', data_ports=['ens3'])
        calls = []

        def fake(*args, **kw):
            calls.append((args, kw.get('input')))
            return {('ovs-vsctl', 'port-to-br', 'ens3'): 'br-int',
                    ('ovs-vsctl', 'get', 'Interface', 'ens3', 'ofport'): '1'}.get(args, '')
        write = mock.patch('g5.agent.atomic', side_effect=lambda path, value: Path(path).write_text(json.dumps(value)))
        with mock.patch('g5.agent.output', side_effect=fake), write:
            self.assertEqual(agent.mac_alias(sid, ['02:00:00:00:00:01']), {'aliased': 1})
            flows = next(i for a, i in calls if 'add-flows' in a).splitlines()
            self.assertEqual(len(flows), 5)
            self.assertIn('priority=29,in_port=1,dl_dst=06:00:00:00:00:01,actions=set_field:02:00:00:00:00:01->eth_dst,NORMAL', flows[1])
            self.assertIn('priority=20,in_port=1,dl_src=02:00:00:00:00:01,actions=NORMAL', flows[2])
            self.assertIn('priority=18,dl_src=02:00:00:00:00:01,actions=set_field:06:00:00:00:00:01->eth_src,NORMAL', flows[4])
            self.assertFalse(any('phy-br-int' in ' '.join(a) for a, _ in calls))
            with mock.patch.object(agent, 'manifest_path', return_value=Path(self.temp.name) / 'no-existe'), \
                    mock.patch.object(agent, 'fabric_delete'), mock.patch.object(agent, 'cache_gc', return_value={}):
                agent.delete(sid)                                  # el borrado del slice quita el alias
        self.assertIn((('ovs-ofctl', 'del-flows', 'br-int', 'cookie=0x' + 'c' * 16 + '/-1'), None), calls[-1:])

    def test_dot1q_rules_become_a_two_port_filter_bridge_per_tap(self):
        self.cfg['transport'] = 'dot1q'
        self.spec['publications'] = []
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        vm = dict(plan['vms'][0], inbound_rules=[{'protocol': 'icmp', 'cidr': '10.100.10.0/24'}],
                  outbound_rules=[{'protocol': 'all', 'cidr': '0.0.0.0/0'}])
        net = next(n for n in plan['networks'] if n['name'] == vm['nics'][0]['network'])
        agent = self.agent('worker'); tap = agent.tap(plan, vm, 0)
        commands, flows = [], []

        def fake(*args, **kw):
            commands.append(' '.join(map(str, args)))
            if 'input' in kw:
                flows.append(kw['input'])
            return ('1' if args[-2].startswith('g5t') else '2') if args[-1] == 'ofport' else ''
        write = mock.patch('g5.agent.atomic', side_effect=lambda path, value: Path(path).write_text(json.dumps(value)))
        with mock.patch.object(agent, 'owned_ovs'), mock.patch('g5.agent.output', side_effect=fake), write:
            agent.tap_filter(plan['id'], vm, 0, tap, 'g5bslice', net)
            agent.tap_filter(plan['id'], dict(vm, name='otra'), 1, 'g5t' + 'b' * 11, 'g5bslice', net)
        fbridge, near, far = agent.filter_names(tap)
        self.assertTrue(all(len(x) <= 15 for x in (fbridge, near, far)))
        self.assertTrue(any('add-br ' + fbridge in c and 'fail_mode=secure' in c for c in commands))
        self.assertTrue(any('add-port ' + fbridge + ' ' + tap in c and 'ofport_request=1' in c for c in commands))
        self.assertTrue(any('add-port g5bslice ' + far in c and 'tag=%d' % net['svid'] in c for c in commands))
        self.assertIn('icmp,nw_src=10.100.10.0/24', flows[0])
        zones = json.loads((agent.root / 'filter-zones.json').read_text())
        self.assertEqual(sorted(zones.values()), [1, 2])     # zona conntrack exclusiva por TAP
        self.assertIn('zone=1', flows[0])
        # VM switch: sus NIC de enlace sin IP no se filtran; su NIC de Internet (con IP) sí (caso real del 29/11)
        switch = dict(vm, ovs_bridge=True)
        self.assertFalse(agent.filtered(plan, switch, {'name': 'l12'}))
        self.assertTrue(agent.filtered(plan, switch, {'name': 'inet', 'cidr': '10.200.2.0/27'}))
        self.assertTrue(agent.filtered(plan, vm, {'name': 'l12'}))
        self.assertFalse(agent.filtered(dict(plan, transport='qinq'), vm, {'name': 'l12'}))
        # Ex2 paso 15.b: sin marca, una VM con dos enlaces sin IP no filtra esos enlaces (OVS a mano); un enlace con IP sí
        manual = dict(plan, networks=[{'name': 'l12'}, {'name': 'l23'}, {'name': 'lan', 'cidr': '192.168.50.0/24'}])
        vm4 = dict(vm, nics=[{'network': 'l12'}, {'network': 'l23'}, {'network': 'lan'}])
        self.assertFalse(agent.filtered(manual, vm4, {'name': 'l12'}))
        self.assertTrue(agent.filtered(manual, vm4, {'name': 'lan', 'cidr': '192.168.50.0/24'}))
        self.assertTrue(agent.filtered(manual, dict(vm, nics=[{'network': 'l12'}]), {'name': 'l12'}))   # un solo enlace
        # inspect: el TAP filtrado cuelga del bridge de filtro, no del bridge del slice (caso real del 29/11)
        with mock.patch('g5.agent.output', side_effect=lambda *a, **k: tap if a[-1] == fbridge else ''):
            self.assertTrue(agent.tap_attached(tap, ['g5bslice-x', far]))
            self.assertFalse(agent.tap_attached(tap, ['g5bslice-x']))           # sin el patch hacia el slice
            self.assertTrue(agent.tap_attached(tap, [tap]))                     # TAP directo (sin reglas)
        with mock.patch('g5.agent.output', return_value=''):
            self.assertFalse(agent.tap_attached(tap, [far]))                    # filtro sin el TAP
        with write:
            agent.filter_zone(tap, release=True)
        self.assertEqual(list(json.loads((agent.root / 'filter-zones.json').read_text()).values()), [2])

    def test_diag_datapath_builds_slice_encapsulation_and_always_cleans_up(self):
        agent = self.agent('worker'); commands = []
        def fake_run(*args, **kw):
            commands.append(' '.join(map(str, args)))
            if args[0] == 'ping':
                raise AgentError('fallo inyectado')
            return 0, ''
        with mock.patch('g5.agent.run', side_effect=fake_run), mock.patch('g5.agent.output', side_effect=lambda *a, **k: fake_run(*a, **k)[1]):
            with self.assertRaises(AgentError):
                agent.diag_datapath(mode='ping', svid=4001, cvid=112, index=2, peer='172.31.96.1')
        self.assertTrue(any('add-port br-int g5diag' in c and 'type=internal' in c and 'vlan_mode=dot1q-tunnel' in c
                            and 'tag=4001' in c and 'cvlans=112' in c and 'qinq-ethtype=802.1ad' in c for c in commands))
        self.assertTrue(any(c.endswith('type vlan id 112') for c in commands))
        self.assertIn('ip addr add 172.31.96.2/24 dev g5diag.112', commands)
        self.assertEqual(commands[-2:], ['ip link del g5diag.112', 'ovs-vsctl --if-exists del-port br-int g5diag'])

    def test_diag_datapath_rejects_slice_range_and_foreign_peer(self):
        agent = self.agent('worker')
        with mock.patch('g5.agent.run') as run_mock, mock.patch('g5.agent.output') as out_mock:
            for kwargs in ({'svid': 1500}, {'svid': 4000, 'mode': 'ping', 'peer': '10.0.10.1'},
                           {'svid': 4000, 'hold': 600}, {'svid': 4000, 'mode': 'rm -rf'}):
                with self.assertRaises(AgentError):
                    agent.diag_datapath(**kwargs)
            run_mock.assert_not_called(); out_mock.assert_not_called()

    def test_cirros_setup_stops_dhcpcd_and_udhcpc(self):
        """CirrOS 0.6.x usa dhcpcd: si queda vivo pelea con la IP fija (bucle de MLD y ARP sin respuesta en fase 2)."""
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        vm = next(v for v in plan['vms'] if v['worker'] == 'server1')
        vm['guest'] = {'os': 'cirros'}
        agent = self.agent('worker'); sent = []
        stat = ' '.join(['0'] * 30)
        with mock.patch.object(agent, 'load', return_value=plan), mock.patch.object(agent, 'process', return_value=4242),                 mock.patch('g5.agent.Path.read_text', return_value=stat), mock.patch('g5.agent.atomic'),                 mock.patch('g5.agent.serial_execute', side_effect=lambda path, cmd, *a, **k: sent.append(cmd) or (0, '')):
            agent.guest_setup(plan['id'], vm['name'])
        self.assertIn('killall udhcpc', sent[0])
        self.assertIn('killall dhcpcd', sent[0])
        self.assertLess(sent[0].index('dhcpcd'), sent[0].index('ip addr flush'))
        self.assertIn('disable_ipv6', sent[0])
        self.assertLess(sent[0].index('disable_ipv6'), sent[0].index('ip addr flush'))

    def test_vm_tap_is_rate_limited(self):
        agent = self.agent('worker')
        self.assertEqual(agent.police('g5tabc'), ('ovs-vsctl', 'set', 'Interface', 'g5tabc',
                                                   'ingress_policing_rate=10000', 'ingress_policing_burst=1000'))
        agent.cfg['vm_rate_kbps'] = 10 ** 9
        with self.assertRaises(AgentError):
            agent.police('g5tabc')
        source = (ROOT / 'g5/agent.py').read_text(encoding='utf-8')
        self.assertIn('output(*self.police(tap))', source[source.index('def vm_ensure'):source.index('def cloud_seed')])

    def test_cirros_gets_minimal_nocloud_seed(self):
        """Sin metadatos, CirrOS 0.6 reintenta EC2 por minutos y guest_setup agota su plazo (MS-14: 391 s)."""
        from g5.agent import cirros_documents
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        vm = dict(plan['vms'][0], guest={'os': 'cirros'})
        docs = cirros_documents(plan, vm)
        self.assertEqual(sorted(docs), ['meta-data', 'user-data'])
        meta = json.loads(docs['meta-data'])  # CirrOS 0.6 exige JSON (json2fstree)
        self.assertEqual(meta, {'instance-id': plan['id'] + '-' + vm['name'], 'local-hostname': vm['name']})
        source = (ROOT / 'g5/agent.py').read_text(encoding='utf-8')
        self.assertIn("in ('ubuntu', 'alpine', 'cirros') else None", source)
        self.assertIn('virtio-rng-pci', source, 'entropía para no esperar ~60 s en el arranque')
        self.assertIn("guest_boot_timeout', 420", source, 'un solo intento cubre el arranque completo')

    def test_guest_setup_call_outlasts_agent_boot_wait(self):
        backend = SSHBackend(self.cfg)
        self.assertGreater(backend.call_timeout('guest_setup'), 420)
        self.assertEqual(backend.call_timeout('doctor'), 300)

    def test_diag_console_returns_tail_of_vm_serial_log(self):
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        agent = self.agent('worker')
        vm = next(v for v in plan['vms'] if v['worker'] == 'server1')
        with mock.patch.object(agent, 'load', return_value=plan):
            with self.assertRaisesRegex(AgentError, 'Sin registro'):
                agent.diag_console(plan['id'], vm['name'])
            directory = agent.vm_dir(plan['id'], vm['name']); directory.mkdir(parents=True)
            (directory / 'console.log').write_bytes(b'\x1b[0mboot\r\n' + b'linea\n' * 50 + b'cirros login: ')
            out = agent.diag_console(plan['id'], vm['name'], lines=3)
            self.assertEqual(out['stdout'].splitlines(), ['linea', 'linea', 'cirros login: '])
            with self.assertRaises(AgentError):
                agent.diag_console(plan['id'], 'otra-vm')
        source = (ROOT / 'g5/agent.py').read_text(encoding='utf-8')
        self.assertIn("logfile=%s,logappend=on", source)

    def test_shell_ready_rejects_boot_line_that_looks_like_a_prompt(self):
        """Un "#" al final de una línea del arranque no es un shell: solo vale si responde G5RDY42."""
        import socket as socketmod
        from g5.agent import shell_ready

        class Console:
            def __init__(self, replies):
                self.replies, self.sent = list(replies), []
            def sendall(self, data):
                self.sent.append(data)
            def recv(self, n):
                if self.replies:
                    return self.replies.pop(0)
                raise socketmod.timeout()
        booting = Console([b'echo G5RDY$((6*7))\r\n'])          # eco del tecleo, sin resultado
        self.assertFalse(shell_ready(booting, wait=0.3))
        shell = Console([b'echo G5RDY$((6*7))\r\n', b'G5RDY42\r\n$ '])
        self.assertTrue(shell_ready(shell, wait=2))
        source = (ROOT / 'g5/agent.py').read_text(encoding='utf-8')
        self.assertIn("not action.startswith('diag_')", source, 'diagnósticos sin candado del slice')

    def test_console_link_is_relative_to_the_novnc_page(self):
        from urllib.parse import parse_qs, urlsplit
        from g5.console import console_link
        web = urlsplit(console_link('/lconsole', 'TOK'))
        self.assertEqual(web.path, '/lconsole/vnc.html')
        self.assertEqual(parse_qs(web.query)['path'], ['websockify?token=TOK'], 'relativo a la página: sin repetir prefijo')
        ex1 = urlsplit(console_link('http://127.0.0.1:6080', 'TOK'))   # EX1: sin prefijo, igual que antes
        self.assertEqual((ex1.netloc, ex1.path, parse_qs(ex1.query)['path']), ('127.0.0.1:6080', '/vnc.html', ['websockify?token=TOK']))

    def test_unaddressed_nic_is_raised_without_ip_and_gateway_skips_it(self):
        """Ex2 15b: la VM switch recibe sus puertos arriba y sin IP; la puerta del slice no se conecta a ese enlace."""
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        vm = next(v for v in plan['vms'] if v['worker'] == 'server1')
        vm['guest'] = {'os': 'cirros'}
        for net in plan['networks']:
            net.pop('cidr', None); net.pop('gateway', None); net['dhcp'] = False
        plan['publications'] = []  # publicar exige IP (lo rechaza el validador)
        for v in plan['vms']:
            v['internet'] = False
            for nic in v['nics']:
                nic.pop('ip', None)
        agent = self.agent('worker'); sent = []
        with mock.patch.object(agent, 'load', return_value=plan), mock.patch.object(agent, 'process', return_value=4242),                 mock.patch('g5.agent.Path.read_text', return_value=' '.join(['0'] * 30)), mock.patch('g5.agent.atomic'),                 mock.patch('g5.agent.serial_execute', side_effect=lambda path, cmd, *a, **k: sent.append(cmd) or (0, '')):
            agent.guest_setup(plan['id'], vm['name'])
        self.assertNotIn('ip addr add', sent[0])
        self.assertIn('mtu 1450 up', sent[0])
        gw = self.agent('gateway')
        gw.manifest_path(plan['id']).write_text(json.dumps(plan))
        commands = []
        with mock.patch('g5.agent.output', side_effect=lambda *a, **k: commands.append(' '.join(map(str, a))) or ''),                 mock.patch('g5.agent.run', return_value=(0, '')), mock.patch.object(gw, 'owned_ovs'),                 mock.patch.object(gw, 'ensure_veth'), mock.patch.object(gw, 'ipt'), mock.patch.object(gw, 'stop_process'), \
                mock.patch.object(gw, 'ip_forward', return_value=False):
            gw.gateway(plan['id'])
        self.assertFalse(any(' addr replace ' in c and 'lan' in c for c in commands), 'sin IP en enlaces L2')
        self.assertIn('sysctl -w net.ipv4.ip_forward=1', commands)   # servidor que pasa a ser puerta (29/11: server1)

    def test_diag_ovs_is_read_only(self):
        agent = self.agent('worker'); commands = []
        def fake_run(*args, **kw):
            commands.append(args); return 0, 'br-int' if args[:2] == ('ovs-vsctl', 'list-br') else ''
        with mock.patch('g5.agent.run', side_effect=fake_run), mock.patch('g5.agent.output', side_effect=lambda *a, **k: fake_run(*a, **k)[1]):
            result = agent.diag_ovs()
        self.assertIn('br-int', result['fdb'])
        self.assertEqual({c[:2] for c in commands}, {('ovs-vsctl', 'show'), ('ovs-vsctl', 'list-br'), ('ovs-appctl', 'fdb/show')})

    def test_firewall_targets_exact_public_port_and_source(self):
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        agent = self.agent()
        _, wan, _, hooks, rules = agent.firewall_plan(plan)
        dnat = rules['nat'][0]
        self.assertIn('10.0.10.4/32', dnat)
        self.assertIn('22022', dnat)
        self.assertIn(wan + ':22022', dnat)
        self.assertEqual(rules['filter'][-1], ['-j', 'DROP'])
        self.assertTrue(any('-i' in rule and 'DROP' in rule for table, chain, rule in hooks if chain == 'INPUT'))

    def test_cache_real_files_only_unused_removed(self):
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        agent = self.agent('worker')
        agent.manifest_path(plan['id']).write_text(json.dumps(plan))
        pinned = agent.root / 'images' / (self.image + '.qcow2'); pinned.write_bytes(b'base')
        unused = agent.root / 'images' / ('a' * 64 + '.qcow2'); unused.write_bytes(b'unused')
        result = agent.cache_gc(all_unused=True)
        self.assertTrue(pinned.exists()); self.assertFalse(unused.exists())
        self.assertEqual(result['removed'], ['a' * 64])

    def test_cache_protects_orphan_overlay_backing_file(self):
        agent = self.agent('worker')
        base = agent.root / 'images' / ('a' * 64 + '.qcow2'); base.write_bytes(b'base')
        vm = agent.root / 'vms' / 'orphan'; vm.mkdir(); (vm / 'disk.qcow2').write_bytes(b'overlay')
        with mock.patch('g5.agent.output', return_value=json.dumps({'full-backing-filename': str(base)})):
            agent.cache_gc(all_unused=True)
        self.assertTrue(base.exists())

    def test_ssh_checks_host_key_and_never_uses_shell_flag(self):
        argv = SSHBackend(self.cfg).ssh('server1')
        self.assertIn('StrictHostKeyChecking=yes', argv)
        self.assertIn('BatchMode=yes', argv)
        self.assertEqual(argv[-1], 'ubuntu@10.0.10.1')
        self.cfg['edge'] = {'name': 'gateway', 'host': '10.20.11.245', 'ssh_key': '/k/edge'}
        argv = SSHBackend(self.cfg).ssh('gateway')
        self.assertEqual((argv[argv.index('-i') + 1], argv[-1]), (str(Path('/k/edge')), 'ubuntu@10.20.11.245'))

    def test_path_traversal_rejected_by_privileged_agent(self):
        agent = self.agent()
        with self.assertRaises(AgentError):
            agent.manifest_path('../../etc/shadow')

    def test_existing_unmarked_ovs_resource_is_not_adopted(self):
        agent = self.agent()
        with mock.patch('g5.agent.run', side_effect=[(0, 'existing-row'), (1, '')]):
            with self.assertRaises(AgentError):
                agent.owned_ovs('Bridge', 'g5bexample', 'a' * 32)

    def test_tombstone_blocks_late_work_after_delete(self):
        job = self.create(); plan = self.store.get_slice(job['slice_id'])['plan']
        agent = self.agent('worker')
        agent.manifest_path(plan['id']).write_text(json.dumps(plan))
        (agent.root / 'tombstones' / (plan['id'] + '.json')).write_text('{}')
        with self.assertRaises(AgentError):
            agent.prepare(plan)
        with self.assertRaises(AgentError):
            agent.network(plan['id'])
        self.assertEqual(agent.load(plan['id'], allow_deleted=True)['id'], plan['id'])

    def test_remote_corrupt_image_not_published(self):
        agent = self.agent('worker')
        with self.assertRaises(AgentError):
            agent.image_receive(self.image, 3, stream=io.BytesIO(b'bad'))
        self.assertEqual(list((agent.root / 'images').iterdir()), [])

    def test_openapi_routes_available_over_authenticated_api(self):
        schema = json.loads((ROOT / 'api/openapi.json').read_text())
        self.assertEqual(schema['openapi'], '3.0.3')
        for action in ('start', 'stop', 'reconcile'):
            self.assertIn('/v1/slices/{slice_id}/' + action, schema['paths'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
