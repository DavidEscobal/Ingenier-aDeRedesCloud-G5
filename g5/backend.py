"""Adaptador SSH real y doble explícito para pruebas sin infraestructura."""
import copy
import json
import subprocess
import threading
import time
from pathlib import Path
from .model import Fault, require, canonical


class RemoteError(Exception):
    pass


def add_computes(nodes, config):
    """Computes de OpenStack con agente G5 (solo limitan las VLAN de su uplink; Neutron sigue administrándolos)."""
    for name, node in config.get('openstack', {}).get('computes', {}).items():
        require(name not in nodes, 'Nombre de compute duplicado: ' + name)
        nodes[name] = dict(node, name=name, role='compute')


def add_edge(nodes, config):
    """Puerta del grupo (gateway): reenvía puertos propios hacia las VMs publicadas por SSH (EX2-R5-I-05)."""
    if config.get('edge'):
        require(config['edge']['name'] not in nodes, 'Nombre de la puerta duplicado')
        nodes[config['edge']['name']] = dict(config['edge'], role='edge')
    if config.get('linux_switch'):  # ovs1: solo limita las VLAN de cada puerto (EX2-R5-I-06 en Linux)
        require(config['linux_switch']['name'] not in nodes, 'Nombre del switch Linux duplicado')
        nodes[config['linux_switch']['name']] = dict(config['linux_switch'], role='switch')


class SSHBackend:
    simulated = False

    def __init__(self, config):
        self.config = config
        self.nodes = dict(config['workers'])
        self.nodes[config['gateway']['name']] = config['gateway']
        if config.get('switch'):  # fase 2: el switch lo administra el laboratorio (ya transporta VLAN)
            self.nodes[config['switch']['name']] = config['switch']
        for switch in config.get('central_fabric', {}).values():
            require(switch['name'] not in self.nodes, 'Nombre de switch central duplicado')
            self.nodes[switch['name']] = switch
        add_computes(self.nodes, config)
        add_edge(self.nodes, config)

    def ssh(self, node):
        cfg = self.nodes[node]
        # Un nodo puede tener su propia llave (la puerta del grupo: llave restringida a ejecutar el agente).
        return ['ssh', '-T', '-i', str(Path(cfg.get('ssh_key', self.config['ssh_key'])).expanduser()),
                '-p', str(cfg.get('ssh_port', 22)), '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
                '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=8',
                '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=3',
                cfg.get('ssh_user', 'ubuntu') + '@' + cfg['host']]

    def call_timeout(self, action):
        # guest_setup espera el arranque del invitado dentro del agente (guest_boot_timeout, 420 s por defecto):
        # cortar antes repetía la llamada y duplicaba la espera (452 s en la prueba del 2026-11-13).
        if action == 'guest_setup':
            return int(self.config.get('common', {}).get('guest_boot_timeout', 420)) + 60
        if action == 'metrics':            # telemetría: una muestra vieja no sirve, mejor fallar rápido
            return 30
        return 300

    def call(self, node, action, **params):
        payload = canonical(dict(params, action=action)) + '\n'
        try:
            p = subprocess.run(self.ssh(node) + ['sudo -n /usr/local/sbin/g5-cluster-agent'],
                               input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               universal_newlines=True, timeout=self.call_timeout(action))
        except subprocess.TimeoutExpired:
            raise RemoteError('%s/%s: timeout; se consultará el recurso antes de repetir' % (node, action))
        return self.decode(p.returncode, p.stdout, p.stderr, node, action)

    def decode(self, rc, stdout, stderr, node, action):
        try:
            data = json.loads(stdout)
        except ValueError:
            raise RemoteError('%s/%s: SSH o respuesta inválida: %s' % (node, action, stderr[-1200:]))
        if rc or not data.get('ok'):
            raise RemoteError('%s/%s: %s' % (node, action, data.get('error', stderr[-1200:])))
        return data['result']

    def transfer(self, node, image, path):
        if self.call(node, 'image_status', image=image)['cached']:
            return {'cached': True, 'reused': True}
        p = subprocess.Popen(self.ssh(node) + ['sudo -n /usr/local/sbin/g5-cluster-agent'],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        timeout = threading.Timer(900, p.kill)
        timeout.start()
        try:
            try:
                p.stdin.write((canonical({'action': 'image_receive', 'image': image, 'size': path.stat().st_size}) + '\n').encode())
                with path.open('rb') as source:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        p.stdin.write(chunk)
                p.stdin.close()
            except BrokenPipeError:
                pass
            p.stdin = None
            out, err = p.communicate()
            return self.decode(p.returncode, out.decode(), err.decode(), node, 'image_receive')
        finally:
            timeout.cancel()
            if p.poll() is None:
                p.kill(); p.wait()

    def tunnel(self, node, local_port, vnc_port, ttl=120):
        command = self.ssh(node)
        target = command.pop()
        command += ['-N', '-o', 'ExitOnForwardFailure=yes', '-L',
                    '127.0.0.1:%s:127.0.0.1:%s' % (local_port, vnc_port), target]
        # El límite sobrevive a una caída del proceso API: coreutils supervisa el SSH.
        p = subprocess.Popen(['timeout', '--signal=TERM', '--kill-after=2', str(ttl)] + command,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.4)
        if p.poll() is not None:
            raise RemoteError('No se pudo abrir el túnel VNC')
        return p


class MemoryBackend:
    """Nunca se presenta como prueba de QEMU/OVS. Activar solo con --simulate."""
    simulated = True

    def __init__(self, config):
        self.config = config
        self.nodes = dict(config['workers'])
        self.nodes[config['gateway']['name']] = config['gateway']
        if config.get('switch'):  # fase 2: el switch lo administra el laboratorio (ya transporta VLAN)
            self.nodes[config['switch']['name']] = config['switch']
        for switch in config.get('central_fabric', {}).values():
            require(switch['name'] not in self.nodes, 'Nombre de switch central duplicado')
            self.nodes[switch['name']] = switch
        add_computes(self.nodes, config)
        add_edge(self.nodes, config)
        self.resources = {}
        self.images = set()
        self.calls = []
        self.failures = {}
        self.guard = threading.RLock()

    def call(self, node, action, **params):
        with self.guard:
            self.calls.append((node, action, copy.deepcopy(params)))
            failure = (node, action)
            if self.failures.get(failure, 0):
                self.failures[failure] -= 1
                raise RemoteError('Fallo inyectado: ' + node + '/' + action)
            sid = params.get('sid', params.get('plan', {}).get('id'))
            key = (node, sid)
            if action in ('doctor', 'bootstrap'):
                return {'ok': True, 'simulated': True, 'node': node, 'timestamp': time.time(),
                        'memory_available_mb': 65536, 'memory_total_mb': 65536, 'disk_free_gb': 2048, 'cpus': 64, 'problems': []}
            if action == 'prepare':
                old = self.resources.setdefault(key, {'plan': params['plan'], 'vms': {}, 'network': False})
                require(old['plan'] == params['plan'], 'Plan ya existe', 409)
            elif action == 'network':
                self.resources[key]['network'] = True
                fabric = self.resources[key]['plan'].get('fabric')
                if fabric:
                    return {'transport': 'central', 'simulated': True,
                            'circuits': [a['vlan'] for a in fabric['attachments'] if a['host'] == node]}
            elif action == 'vm_ensure':
                self.resources[key]['vms'][params['vm_name']] = {'running': True, 'simulated': True}
            elif action == 'vm_stop':
                self.resources[key]['vms'][params['vm_name']] = {'running': False}
            elif action == 'delete':
                old = self.resources.pop(key, None)
                if old and self.config['common'].get('gc_on_delete', True):
                    candidates = {v['image'] for v in old['plan']['vms'] if v['worker'] == node}
                    pinned = {v['image'] for (n, _), obj in self.resources.items() if n == node for v in obj['plan']['vms'] if v['worker'] == node}
                    self.images -= {(node, im) for im in candidates - pinned}
            elif action == 'inspect':
                obj = self.resources.get(key)
                return {'ok': bool(obj and obj['network']), 'vms': obj['vms'] if obj else {}, 'simulated': True}
            elif action == 'metrics':
                vms = [{'sid': sid_, 'vm': v['name'], 'pid': 1000 + n, 'rss_mb': v['memory_mb'] // 2, 'cpu_cent': 5}
                       for n, ((n_, sid_), obj) in enumerate(sorted(self.resources.items())) if n_ == node
                       for v in obj['plan']['vms'] if v['worker'] == node]
                return {'node': node, 'simulated': True, 'timestamp': time.time(), 'interval_s': 1.0, 'cpu_cores': 4,
                        'cpu_real_cent': 10 + sum(v['cpu_cent'] for v in vms), 'memory_total_mb': 3936,
                        'memory_available_mb': 3000, 'disk_total_mb': 20000, 'disk_free_mb': 15000,
                        'load': [0.1, 0.1, 0.1], 'vms': vms}
            elif action == 'cache_gc':
                pinned = {v['image'] for (n, _), obj in self.resources.items() if n == node for v in obj['plan']['vms'] if v['worker'] == node}
                removed = [im for n, im in self.images if n == node and im not in pinned] if params.get('all_unused') else []
                self.images -= {(node, im) for im in removed}
                return {'removed': removed, 'pinned': sorted(pinned), 'simulated': True}
            return {'ok': True, 'simulated': True}

    def transfer(self, node, image, path):
        with self.guard:
            self.images.add((node, image))
        return {'simulated': True}
