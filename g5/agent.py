#!/usr/bin/env python3
"""Agente root de acciones cerradas. Compatible con Python 3.6 / OVS 2.9.5.

Entrada: una línea JSON; image_receive añade bytes binarios inmediatamente.
No expone un servidor ni ejecuta comandos arbitrarios recibidos por la API.
"""
import base64
import uuid
import contextlib
import fcntl
import hashlib
import ipaddress
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

if __package__:
    from .traffic_rules import circuit_flows
else:  # El wrapper usa python -I; el instalador coloca ambos módulos en este directorio de root.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from traffic_rules import circuit_flows

EXTERNAL_ISOLATION = '0x6735657874'   # 'g5ext': flujos que aíslan los circuitos de Internet en ovs2


class AgentError(Exception):
    pass


def ensure(condition, message):
    if not condition:
        raise AgentError(message)


def run(*args, **kw):
    p = subprocess.run([str(x) for x in args], input=kw.get('input'), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=kw.get('timeout', 60), universal_newlines=True,
                       env=dict(os.environ, LC_ALL='C'), close_fds=True)
    if p.returncode and not kw.get('optional'):
        raise AgentError('%s: %s' % (' '.join(str(x) for x in args[:5]), p.stderr.strip()[-1800:]))
    return p.returncode, p.stdout.strip()


def output(*args, **kw):
    return run(*args, **kw)[1]


def atomic(path, value):
    path = Path(path)
    tmp = path.with_suffix('.part')
    with tmp.open('w') as f:
        json.dump(value, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(str(tmp), str(path))
    fd = os.open(str(path.parent), os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ident(s, pattern=r'[a-z][a-z0-9-]{0,31}'):
    ensure(isinstance(s, str) and re.fullmatch(pattern, s), 'Identificador inválido')
    return s


def tag(s):
    ensure(type(s) is int and 1 <= s <= 4094, 'VLAN inválida')
    return s


def inspect_image(path):
    info = json.loads(output('qemu-img', 'info', '--output=json', '-f', 'qcow2', path))
    ensure(info.get('format') == 'qcow2', 'Solo se admite QCOW2')
    ensure(not info.get('backing-filename'), 'Importar una base autónoma sin backing file')
    specific = info.get('format-specific', {}).get('data', {})
    ensure(not specific.get('data-file') and not info.get('data-file'), 'No se admiten discos con data-file externo')
    ensure(not info.get('encrypted') and not specific.get('encrypt'), 'Imagen cifrada no admitida')
    output('qemu-img', 'check', '-f', 'qcow2', path, timeout=300)
    return info


def qmp(path, command):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    try:
        s.connect(str(path))
        f = s.makefile('rwb')
        json.loads(f.readline().decode())
        for cmd in ('qmp_capabilities', command):
            f.write((json.dumps({'execute': cmd}) + '\n').encode()); f.flush()
            while True:
                line = f.readline()
                ensure(bool(line), 'QMP desconectado')
                response = json.loads(line.decode())
                if 'return' in response:
                    break
                ensure('error' not in response, str(response.get('error')))
        return response['return']
    finally:
        s.close()


def shell_ready(sock, wait=6):
    sock.sendall(b'echo G5RDY$((6*7))\n')
    seen=''; end=time.monotonic()+wait
    while time.monotonic()<end:
        try:data=sock.recv(65536)
        except socket.timeout:continue
        if not data:return False
        seen+=data.decode(errors='replace').replace('\r','')
        if re.search(r'(?m)^G5RDY42\s*$',seen):
            return True
    return False


def serial_execute(path, command, username, password, timeout=180):
    sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    sock.settimeout(1)
    sock.connect(path)
    deadline=time.monotonic()+timeout
    buf=''; last=time.monotonic(); auth=0
    sock.sendall(b'\n')
    try:
        while time.monotonic()<deadline:
            try:data=sock.recv(65536)
            except socket.timeout:data=b''
            if data:buf+=data.decode(errors='replace').replace('\r','')
            if re.search(r'(?m)^[^\n]*login:\s*$',buf):
                if auth>=3:raise RuntimeError('No se pudo autenticar en la consola.')
                sock.sendall((username+'\n').encode());buf='';auth+=1
            elif re.search(r'(?im)^password:\s*$',buf):
                sock.sendall((password+'\n').encode());buf=''
            elif re.search(r'(?m)^[^\n$#]*[$#][ \t]*$',buf):
                # Un "$"/"#" al final de una línea del arranque no garantiza un shell: se confirma con una
                # orden cuyo resultado difiere de lo tecleado (G5RDY42). Sin esto, el payload se escribía
                # durante el arranque, se perdía y guest_setup agotaba su plazo (consola, 2026-11-13).
                if shell_ready(sock):
                    break
                buf=''
            if time.monotonic()-last>8:
                sock.sendall(b'\n');last=time.monotonic()
        else:raise RuntimeError('Consola no reconocida. Ultima respuesta: ' + repr(buf[-3000:]))
        token=uuid.uuid4().hex
        begin='BEGIN_'+token; end='END_'+token
        encoded=base64.b64encode(command.encode()).decode()
        remote='/tmp/tel141-'+token+'.b64'
        tag='PAYLOAD_'+token
        lines=[f"cat > {remote} <<'{tag}'"]
        lines += [encoded[i:i+120] for i in range(0,len(encoded),120)]
        lines += [tag, f'echo; echo {begin}; base64 -d {remote} | sh; rc=$?; rm -f {remote}; echo; echo "{end}=$rc"']
        for line in lines:
            sock.sendall((line+'\n').encode())
            time.sleep(0.03)
        buf=''
        while time.monotonic()<deadline:
            try:data=sock.recv(65536)
            except socket.timeout:continue
            if not data:raise RuntimeError('QEMU cerro la consola.')
            buf+=data.decode(errors='replace').replace('\r','')
            match=re.search(r'(?m)^'+end+r'=(\d+)\s*$',buf)
            start=re.search(r'(?m)^'+begin+r'\s*\n',buf)
            if match and start:
                return int(match.group(1)),buf[start.end():match.start()]
        raise RuntimeError('La orden del invitado no termino dentro del plazo. Ultima salida: ' + repr(buf[-6000:]))
    finally:sock.close()


def cloud_documents(plan, vm, mtu):
    guest = vm['guest']
    user = {'name': guest['username'], 'shell': '/bin/bash', 'groups': ['sudo'],
            'sudo': 'ALL=(ALL) NOPASSWD:ALL', 'lock_passwd': False,
            'passwd': guest['password_hash'], 'ssh_authorized_keys': guest.get('ssh_authorized_keys', [])}
    data = {'hostname': vm['name'], 'manage_etc_hosts': True, 'users': [user],
            'ssh_pwauth': not user['ssh_authorized_keys'],  # sin clave SSH, la contraseña (Ex2) 'disable_root': True, 'chpasswd': {'expire': False},
            'package_update': False, 'package_upgrade': False,
            'write_files': [{'path': '/etc/sysctl.d/99-ex1-no-forward.conf',
                             'content': 'net.ipv4.ip_forward=0\nnet.ipv6.conf.all.forwarding=0\n'}],
            'runcmd': [['sysctl', '-p', '/etc/sysctl.d/99-ex1-no-forward.conf'],
                       ['systemctl', 'enable', '--now', 'ssh'],
                       ['systemctl', 'enable', '--now', 'getty@tty1.service']]}
    if guest.get('os') == 'alpine':
        # Alpine (OpenRC, sin bash ni sudo): /bin/sh, grupo wheel y doas, con un `sudo` mínimo que lo llama.
        user.update(shell='/bin/sh', groups=['wheel'])
        user.pop('sudo')
        data['write_files'] += [{'path': '/etc/doas.d/20-g5.conf', 'permissions': '0600',
                                 'content': 'permit nopass %s\n' % guest['username']},
                                {'path': '/usr/local/bin/sudo', 'permissions': '0755',
                                 'content': '#!/bin/sh\nexec doas "$@"\n'}]
        data['runcmd'] = [['sysctl', '-p', '/etc/sysctl.d/99-ex1-no-forward.conf'],
                          ['rc-update', 'add', 'sshd', 'default'], ['rc-service', 'sshd', 'start']]
    if vm.get('ovs_bridge'):
        if vm['internet']:
            data['packages'] = ['openvswitch-switch']
        data['runcmd'].append(['ovs-vsctl', '--may-exist', 'add-br', 'br0'])
        for idx, nic in enumerate(vm['nics']):
            if not (idx == 0 and vm['internet']):
                data['runcmd'].append(['ovs-vsctl', '--may-exist', 'add-port', 'br0', nic.get('name', 'eth%d' % idx)])
        data['runcmd'].append(['ip', 'link', 'set', 'br0', 'up'])
    network = {'version': 2, 'ethernets': {}}
    for idx, nic in enumerate(vm['nics']):
        net = next(n for n in plan['networks'] if n['name'] == nic['network'])
        name = nic.get('name', 'eth' + str(idx))
        cfg = {'match': {'macaddress': nic['mac']}, 'set-name': name,
               'dhcp4': False, 'dhcp6': False, 'accept-ra': False, 'optional': True,
               'mtu': mtu}
        if idx == 0 and vm['internet'] and net.get('dhcp'):
            cfg['dhcp4'] = True
        elif 'ip' in nic:  # enlace sin IP: interfaz levantada sin dirección
            cfg['addresses'] = [nic['ip'] + '/' + net['cidr'].split('/')[1]]
        if idx == 0 and not cfg['dhcp4'] and (vm['internet'] or any(p['vm'] == vm['name'] for p in plan['publications'])):
            cfg['gateway4'] = net['gateway']
            cfg['nameservers'] = {'addresses': ['8.8.8.8']}
        network['ethernets'][name] = cfg
    return {'user-data': '#cloud-config\n' + json.dumps(data, indent=2) + '\n',
            'meta-data': json.dumps({'instance-id': plan['id'] + '-' + vm['name'], 'local-hostname': vm['name']}),
            'network-config': json.dumps(network, indent=2)}


def cirros_documents(plan, vm):
    """CirrOS >= 0.6 busca metadatos (ConfigDrive, NoCloud y luego EC2 por red, con reintentos de minutos).
    Un disco NoCloud mínimo le da los metadatos al instante; las IPs se siguen fijando por consola serie."""
    # CirrOS 0.6 interpreta meta-data como JSON (json2fstree); en YAML falla y cae a EC2 (20 intentos, ~55 s).
    meta = json.dumps({'instance-id': plan['id'] + '-' + vm['name'], 'local-hostname': vm['name']})
    return {'meta-data': meta, 'user-data': ''}


def mapped_interface(mac, sysnet=Path('/sys/class/net')):
    ensure(re.fullmatch(r'[0-9a-f]{2}(:[0-9a-f]{2}){5}', mac), 'MAC de inventario inválida')
    found = [p for p in sysnet.iterdir() if (p / 'address').read_text().strip().lower() == mac]
    # El puerto LOCAL de un bridge puede heredar la MAC de su NIC.
    names = [p.name for p in found if (p / 'device').exists()]
    ensure(len(names) == 1, 'No se encontró una única NIC física para ' + mac)
    return names[0]


def port_vlans():
    table = json.loads(output('ovs-vsctl', '--format=json', '--columns=name,vlan_mode,tag,trunks', 'list', 'Port'))
    def values(value):
        return value[1] if isinstance(value, list) and value[0] == 'set' else [value]
    result = {}
    for row in table['data']:
        fields = dict(zip(table['headings'], row))
        tags = values(fields['tag'])
        mode = values(fields['vlan_mode']) or ['access' if tags else 'trunk']
        result[fields['name']] = (mode[0], set(tags), set(values(fields['trunks'])))
    return result


def carries_vlan(rule, vid):
    mode, tags, trunks = rule
    if mode == 'access':
        return vid in tags
    ensure(mode in ('trunk', 'native-tagged', 'native-untagged'), 'Modo de troncal no soportado: ' + mode)
    return vid in tags or not trunks or vid in trunks


class Agent:
    def __init__(self, cfg):
        self.cfg = dict(cfg)
        if cfg.get('management_mac'):
            self.cfg['management_interface'] = mapped_interface(cfg['management_mac'])
        if cfg.get('data_mac'):
            self.cfg['data_ports'] = [mapped_interface(cfg['data_mac'])]
        if cfg.get('circuits'):
            slots = list(cfg['circuits'])
            if cfg.get('external_circuit'):
                slots.append(cfg['external_circuit'])
            names = {u: mapped_interface(u) if ':' in u else u for u in {s['uplink'] for s in slots}}
            self.cfg['circuits'] = [dict(s, uplink=names[s['uplink']]) for s in cfg['circuits']]
            if cfg.get('external_circuit'):
                self.cfg['external_circuit'] = dict(slots[-1], uplink=names[slots[-1]['uplink']])
            self.cfg['data_ports'] = sorted(set(names.values()))
        self.root = Path(cfg.get('state_dir', '/var/lib/g5-cluster'))
        for name in ('slices', 'vms', 'images', 'locks', 'switch', 'tombstones', 'edge'):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def lock(self, name):
        with (self.root / 'locks' / (name + '.lock')).open('a') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def manifest_path(self, sid):
        ident(sid, r'[0-9a-f]{32}')
        return self.root / 'slices' / (sid + '.json')

    def load(self, sid, allow_deleted=False):
        path = self.manifest_path(sid)
        ensure(allow_deleted or not (self.root / 'tombstones' / (sid + '.json')).exists(), 'Slice en eliminación; se rechaza un trabajo tardío')
        ensure(path.exists(), 'Slice no preparado en este nodo')
        return json.loads(path.read_text())

    def names(self, plan):
        h = plan['id'][:10]
        return {'bridge': 'g5b' + h, 'customer': 'g5c' + h, 'provider': 'g5p' + h,
                'ns': 'g5n' + h, 'wan': 'g5w' + h}

    def link_names(self, plan, idx):
        """Par de puertos patch (lado slice, lado br-int) del enlace idx: 15 caracteres como máximo."""
        h = plan['id'][:10]
        return 'g5c' + h + '%02x' % idx, 'g5p' + h + '%02x' % idx

    @staticmethod
    def vlan(plan, net):
        """VLAN de la red dentro del bridge del slice: la C-VLAN con QinQ, la VLAN del enlace con 802.1Q."""
        return net['svid'] if plan.get('transport') == 'dot1q' else net['cvid']

    @staticmethod
    def filter_names(tap):
        """Bridge de reglas de un TAP (802.1Q) y su par patch: mismos 11 hex que el TAP."""
        h = tap[3:]
        return 'g5v' + h, 'g5y' + h, 'g5z' + h

    @staticmethod
    def link_svids(plan):
        return sorted({n.get('svid', plan['svid']) for n in plan['networks']})

    def vm_dir(self, sid, name):
        ident(name)
        ident(sid, r'[0-9a-f]{32}')
        return self.root / 'vms' / (sid + '-' + name)

    def vm_token(self, plan, vm):
        return 'g5-' + plan['id'] + '-' + vm['name']

    def tap(self, plan, vm, index):
        return 'g5t' + hashlib.sha256((plan['id'] + vm['name'] + str(index)).encode()).hexdigest()[:11]

    def local_vms(self, plan):
        return [v for v in plan['vms'] if v['worker'] == self.cfg['name']]

    def owned_ovs(self, table, name, sid):
        rc, _ = run('ovs-vsctl', 'list', table, name, optional=True)
        if rc == 0:
            rc, value = run('ovs-vsctl', 'get', table, name, 'external_ids:g5_slice', optional=True)
            ensure(rc == 0 and value.strip('"') == sid, 'Recurso OVS ajeno: ' + name)

    def doctor(self, **_):
        problems = []
        if self.cfg['role'] == 'edge':  # gateway del grupo: sin OVS ni VMs, solo iptables
            for binary in ('iptables', 'iptables-restore'):
                if not shutil.which(binary):
                    problems.append('Falta ' + binary)
            if not self.ip_forward():
                problems.append('ip_forward desactivado')
            return {'node': self.cfg['name'], 'ok': not problems, 'problems': problems, 'timestamp': time.time()}
        for binary in ('ip', 'ovs-vsctl', 'ovs-ofctl', 'python3'):
            if not shutil.which(binary):
                problems.append('Falta ' + binary)
        if self.cfg['role'] == 'worker':
            for binary in ('qemu-img', 'qemu-system-x86_64', 'genisoimage'):
                if not shutil.which(binary):
                    problems.append('Falta ' + binary)
            if not os.access('/dev/kvm', os.R_OK | os.W_OK):
                problems.append('/dev/kvm no disponible')
        if self.cfg['role'] == 'gateway':
            for binary in ('dnsmasq', 'iptables', 'iptables-restore'):
                if not shutil.which(binary):
                    problems.append('Falta ' + binary)
        mem = {}
        for line in Path('/proc/meminfo').read_text().splitlines():
            k, v = line.split(':', 1); mem[k] = int(v.split()[0])
        try:
            version = output('ovs-vsctl', '--version').splitlines()[0]
            v = re.search(r'(\d+)\.(\d+)', version)
            if not v or tuple(map(int, v.groups())) < (2, 8):
                problems.append('Se requiere OVS >= 2.8 para QinQ')
            bridge = self.cfg['bridge']
            management = self.cfg['management_interface']
            management_addresses = output('ip', '-o', '-4', 'addr', 'show', 'dev', management).split()
            if not any(x.split('/')[0] == self.cfg['host'] for x in management_addresses):
                problems.append('IP de gestión no coincide en ' + management)
            if management in self.cfg['data_ports']:
                problems.append('La interfaz de gestión no puede ser un puerto de datos')
            if self.cfg['role'] == 'gateway':
                external = output('ip', '-o', '-4', 'addr', 'show', 'dev', self.cfg['external_interface']).split()
                if not any(x.split('/')[0] == self.cfg['external_ip'] for x in external):
                    problems.append('external_ip no está asignada a external_interface')
            if self.cfg['role'] != 'compute' and output('ovs-vsctl', 'get-controller', bridge, optional=True):  # Neutron controla br-vlan
                problems.append('Bridge de transporte con controlador externo')
            for iface in self.cfg['data_ports']:
                rc, _ = run('ip', 'link', 'show', 'dev', iface, optional=True)
                if rc:
                    problems.append('Interfaz no encontrada: ' + iface)
                if output('ip', '-o', 'addr', 'show', 'dev', iface, 'scope', 'global'):
                    problems.append('Interfaz de datos con dirección IP: ' + iface)
        except Exception as exc:
            version = 'unknown'; problems.append(str(exc))
        return {'node': self.cfg['name'], 'ok': not problems, 'problems': problems,
                'timestamp': time.time(), 'ovs': version, 'cpus': os.cpu_count(),
                'memory_available_mb': mem.get('MemAvailable', mem['MemFree']) // 1024,
                'memory_total_mb': mem['MemTotal'] // 1024,
                'disk_free_gb': shutil.disk_usage(str(self.root)).free // 1024**3,
                'load': list(os.getloadavg())}

    def metrics(self, interval=1.0, **_):
        """Telemetría de solo lectura (monitoreo D-13): CPU real del host y de cada VM de G5 en centésimas de
        CPU, medida como incremento de tiempo de CPU durante `interval` s; RAM disponible y disco libre."""
        ensure(isinstance(interval, (int, float)) and 0.2 <= interval <= 5, 'Intervalo de muestreo inválido')
        proc = Path(getattr(self, 'proc_root', '/proc'))      # fijo; solo las pruebas lo cambian
        hz = os.sysconf('SC_CLK_TCK') if hasattr(os, 'sysconf') else 100

        def host_ticks():
            fields = (proc / 'stat').read_text().splitlines()[0].split()[1:]
            values = [int(x) for x in fields[:8]]
            return sum(values), values[3] + values[4]          # total, idle + iowait

        def vm_ticks():
            out = {}
            for p in proc.iterdir():
                if not p.name.isdigit():
                    continue
                try:
                    args = (p / 'cmdline').read_bytes().split(b'\0')
                    if b'-name' not in args:
                        continue
                    name = args[args.index(b'-name') + 1].decode(errors='replace')
                    m = re.fullmatch(r'g5-([0-9a-f]{32})-(.+)', name)
                    if not m:
                        continue
                    stat = (p / 'stat').read_text()
                    parts = stat[stat.rindex(')') + 2:].split()
                    rss = 0
                    for line in (p / 'status').read_text().splitlines():
                        if line.startswith('VmRSS:'):
                            rss = int(line.split()[1]) // 1024
                    out[int(p.name)] = (m.group(1), m.group(2), int(parts[11]) + int(parts[12]), rss)
                except (OSError, ValueError, IndexError):
                    pass
            return out

        t0, i0 = host_ticks(); v0 = vm_ticks(); start = time.monotonic()
        time.sleep(interval)
        t1, i1 = host_ticks(); v1 = vm_ticks(); elapsed = max(time.monotonic() - start, 1e-3)
        cpus = os.cpu_count() or 1
        busy = 1 - (i1 - i0) / (t1 - t0) if t1 > t0 else 0.0
        vms = [{'sid': sid, 'vm': vm, 'pid': pid, 'rss_mb': rss,
                'cpu_cent': max(0, round(100 * (ticks - v0[pid][2]) / hz / elapsed))}
               for pid, (sid, vm, ticks, rss) in sorted(v1.items()) if pid in v0]
        mem = {}
        for line in (proc / 'meminfo').read_text().splitlines():
            k, v = line.split(':', 1); mem[k] = int(v.split()[0])
        disk = shutil.disk_usage(str(self.root))
        return {'node': self.cfg['name'], 'timestamp': time.time(), 'interval_s': round(elapsed, 3),
                'cpu_cores': cpus, 'cpu_real_cent': round(100 * cpus * max(0.0, busy)),
                'memory_total_mb': mem['MemTotal'] // 1024,
                'memory_available_mb': mem.get('MemAvailable', mem['MemFree']) // 1024,
                'disk_total_mb': disk.total // 1024**2, 'disk_free_mb': disk.free // 1024**2,
                'load': list(os.getloadavg()) if hasattr(os, 'getloadavg') else None, 'vms': vms}

    def bootstrap(self, **_):
        report = self.doctor()
        ensure(report['ok'], '; '.join(report['problems']))
        if self.cfg['role'] == 'switch' and 'circuits' in self.cfg:
            with self.lock('fabric'):
                commands, _ = self.circuit_setup()
                if commands:
                    output('ovs-vsctl', '--timeout=15', *commands)
                self.check_switching_bridge()
                self.check_uplinks(self.all_circuits())
                for slot in self.all_circuits():
                    self.check_circuit(slot)
                self.replay_filters()
            return report
        with self.lock('fabric'):
            bridge = self.cfg['bridge']
            for iface in self.cfg['data_ports']:
                current = output('ovs-vsctl', 'iface-to-br', iface, optional=True)
                ensure(not current or current == bridge, iface + ' está en otro bridge: ' + current)
            output('ovs-vsctl', '--may-exist', 'add-br', bridge)
            ensure(not output('ovs-vsctl', 'get-controller', bridge), 'No modificar un bridge controlado externamente')
            output('ovs-vsctl', 'set', 'Open_vSwitch', '.', 'other_config:vlan-limit=2')
            for iface in self.cfg['data_ports']:
                output('ovs-vsctl', '--may-exist', 'add-port', bridge, iface)
                ensure(output('ovs-vsctl', 'get', 'Port', iface, 'tag') == '[]', 'Puerto físico en modo access')
                mode = output('ovs-vsctl', 'get', 'Port', iface, 'vlan_mode').strip('"')
                ensure(mode in ('[]', 'trunk'), 'Modo físico no compatible')
                output('ovs-vsctl', 'set', 'Port', iface, 'vlan_mode=trunk')
                output('ip', 'link', 'set', iface, 'mtu', str(self.cfg['underlay_mtu']), 'up')
            output('ip', 'link', 'set', bridge, 'up')
            ensure('NORMAL' in output('ovs-ofctl', 'dump-flows', bridge), 'El transporte debe conmutar con NORMAL')
            if self.cfg['role'] == 'gateway':
                output('sysctl', '-w', 'net.ipv4.ip_forward=1')
            atomic(self.root / 'bootstrap.json', {'time': time.time(), 'bridge': bridge})
        return report

    def all_circuits(self):
        return self.cfg['circuits'] + ([self.cfg['external_circuit']] if self.cfg.get('external_circuit') else [])

    def circuit_plan(self, **_):
        with self.lock('fabric'):
            _, changes = self.circuit_setup()
        return {'ok': True, 'changes': changes}

    def circuit_setup(self):
        """Plan OVSDB atómico. Los enlaces físicos siguen en sus bridges y conservan las VLAN ajenas."""
        ensure(self.cfg['role'] == 'switch' and self.cfg.get('circuits'), 'Se requiere un switch de fase 2')
        bridge, owner = self.cfg['bridge'], self.cfg['name']
        slots = self.all_circuits()
        wires = {tag(s['vlan']) for s in slots}
        lo, hi = self.cfg['segment_range']
        ensure(1 <= tag(lo) <= tag(hi) <= 4094 and all(not lo <= v <= hi for v in wires), 'Rangos VLAN superpuestos')
        if self.cfg.get('external_tag') is not None:
            external_tag = tag(self.cfg['external_tag'])
            ensure(external_tag not in wires and not lo <= external_tag <= hi, 'VLAN externa en conflicto')
        ensure(len(wires) == len(slots) and len({s['port'] for s in slots}) == len(slots), 'Circuitos repetidos')
        rules = port_vlans()
        commands, changes = [], []
        if self.cfg.get('external_tag') is not None and not self.cfg.get('external_circuit'):
            external = self.cfg['external_port']
            ensure(external in rules and rules[external][:2] == ('access', {self.cfg['external_tag']}) and
                   output('ovs-vsctl', 'port-to-br', external) == bridge, 'Falta el acceso externo preconfigurado')
        if bridge in rules:
            ensure(output('ovs-vsctl', 'get', 'Bridge', bridge, 'external_ids:g5_fabric').strip('"') == owner,
                   'El bridge lógico ya existe y es ajeno')
            self.check_normal_bridge(bridge)
            allowed = {s['port'] for s in slots} | {self.cfg.get('external_port')}
            ensure(set(output('ovs-vsctl', 'list-ports', bridge).splitlines()) <= allowed, 'Puerto lógico ajeno')
        else:
            commands += ['--', 'add-br', bridge, '--', 'set', 'Bridge', bridge, 'external_ids:g5_fabric=' + owner,
                         '--', 'set', 'Port', bridge, 'vlan_mode=access', 'tag=0']
            changes.append({'create_bridge': bridge})
        uplinks = {u: output('ovs-vsctl', 'port-to-br', u) for u in {s['uplink'] for s in slots}}
        for transport in sorted(set(uplinks.values())):
            ensure(transport != bridge, 'La troncal debe llegar a un bridge de transporte')
            self.check_normal_bridge(transport)
            peers = {'g5t%d' % s['vlan'] for s in slots if uplinks[s['uplink']] == transport}
            ports = set(output('ovs-vsctl', 'list-ports', transport).splitlines()) | {transport}
            for port in sorted(ports - peers):
                mode, tags, trunks = rules[port]
                ensure(not tags.intersection(wires), 'El VID solicitado ya es una VLAN de acceso o nativa de ' + port)
                if mode == 'access':
                    ensure(port not in uplinks, 'La troncal es un puerto de acceso: ' + port)
                    continue
                ensure(mode in ('trunk', 'native-tagged', 'native-untagged'), 'Modo de puerto incompatible: ' + port)
                current = trunks or set(range(4096))
                assigned = {s['vlan'] for s in slots if s['uplink'] == port}
                after = (current - wires) | assigned
                # OVS interpreta trunks=[] como todas las VLAN; no se puede expresar la lista vacía.
                ensure(after, 'El puerto quedaría sin VLAN autorizada: ' + port)
                if after != current:
                    def setting(vids):
                        return 'trunks=' + (','.join(map(str, sorted(vids))) if vids else '[]')
                    commands += ['--', 'wait-until', 'Port', port, setting(trunks),
                                 '--', 'set', 'Port', port, setting(after)]
                    changes.append(dict(port=port, add=sorted(after-current), remove=sorted(current-after)))
        for s in slots:
            peer, port = 'g5t%d' % s['vlan'], s['port']
            logical_tag = self.cfg['external_tag'] if s == self.cfg.get('external_circuit') else s['vlan']
            for name, target, other, vid in ((peer, uplinks[s['uplink']], port, s['vlan']), (port, bridge, peer, logical_tag)):
                if name in rules:
                    peer_name = output('ovs-vsctl', 'get', 'Interface', name, 'options:peer').strip('"')
                    if peer_name != other:
                        self.check_filter_path(s)
                    ensure(output('ovs-vsctl', 'get', 'Port', name, 'external_ids:g5_fabric').strip('"') == owner
                           and output('ovs-vsctl', 'port-to-br', name) == target
                           and output('ovs-vsctl', 'get', 'Interface', name, 'type').strip('"') == 'patch',
                           'Puerto existente ajeno o circuito cambiado: ' + name)
                    leased = output('ovs-vsctl', '--if-exists', 'get', 'Port', name, 'external_ids:g5_slice').strip('"')
                    ensure(rules[name][0] == 'access' and
                           (rules[name][1] == {vid} or (target == bridge and s in self.cfg['circuits'] and
                                                       re.fullmatch('[0-9a-f]{32}', leased))), 'Etiqueta ajena: ' + name)
                    continue  # puede estar arrendado
                commands += ['--', 'add-port', target, name, '--', 'set', 'Interface', name, 'type=patch',
                             'options:peer=' + other, '--', 'set', 'Port', name, 'vlan_mode=access',
                             'tag=' + str(vid), 'external_ids:g5_fabric=' + owner]
                changes.append(dict(create_port=name, bridge=target, tag=vid))
        return commands, changes

    def check_switching_bridge(self):
        bridge = self.cfg['bridge']
        ports = {s['port'] for s in self.cfg['circuits']}
        if self.cfg.get('external_tag') is not None:
            external = self.cfg['external_port']
            ensure(external not in ports and
                   output('ovs-vsctl', 'get', 'Port', external, 'tag') == str(self.cfg['external_tag']) and
                   output('ovs-vsctl', 'get', 'Port', external, 'vlan_mode').strip('"') == 'access',
                   'El acceso externo no coincide con el inventario')
            ports.add(external)
        ensure(set(output('ovs-vsctl', 'list-ports', bridge).splitlines()) == ports,
               'El bridge central debe contener exclusivamente los accesos inventariados')
        self.check_normal_bridge(bridge)

    def check_normal_bridge(self, bridge):
        ensure(not output('ovs-vsctl', 'get-controller', bridge), 'El bridge tiene controlador externo: ' + bridge)
        flows = [line for line in output('ovs-ofctl', 'dump-flows', bridge).splitlines()
                 if 'actions=' in line and 'cookie=%s,' % EXTERNAL_ISOLATION not in line]
        ensure(len(flows) == 1 and re.search(r'priority=0\s+actions=NORMAL$', flows[0]),
               'El bridge dedicado requiere conmutación NORMAL sin reglas adicionales')

    def check_uplinks(self, selected):
        rules = port_vlans()
        bridges = {}
        for slot in selected:
            uplink = slot['uplink']
            transport = output('ovs-vsctl', 'port-to-br', uplink)
            if transport not in bridges:
                self.check_normal_bridge(transport)
                bridges[transport] = set(output('ovs-vsctl', 'list-ports', transport).splitlines()) | {transport}
            peer = self.transport_peer(slot)
            members = {p for p in bridges[transport] if carries_vlan(rules[p], slot['vlan'])}
            ensure(transport != self.cfg['bridge'] and members == {uplink, peer},
                   'VLAN %s no aislada en su troncal y patch' % slot['vlan'])

    def check_circuit(self, slot):
        port = slot['port']
        bridge = self.cfg['bridge']
        ensure(output('ovs-vsctl', 'port-to-br', port) == bridge, 'Bridge central incorrecto')
        ensure(output('ovs-vsctl', 'get', 'Interface', port, 'type').strip('"') == 'patch',
               'Se esperaba el extremo patch del circuito')
        peer = self.transport_peer(slot)
        transport = output('ovs-vsctl', 'port-to-br', peer)
        ensure(transport != bridge and output('ovs-vsctl', 'port-to-br', slot['uplink']) == transport and
               output('ovs-vsctl', 'get', 'Port', peer, 'tag') == str(slot['vlan']),
               'El extremo de transporte no corresponde a la VLAN del circuito')
        uplink = slot['uplink']
        trunks = json.loads(output('ovs-vsctl', 'get', 'Port', uplink, 'trunks'))
        mode = output('ovs-vsctl', 'get', 'Port', uplink, 'vlan_mode').strip('"')
        ensure(mode in ('[]', 'trunk', 'native-tagged', 'native-untagged') and
               (trunks == [] or slot['vlan'] in (trunks if isinstance(trunks, list) else [trunks])),
               'Troncal sin la VLAN del circuito')
        for endpoint in (peer, port):
            ensure(output('ovs-vsctl', 'get', 'Port', endpoint, 'vlan_mode').strip('"') == 'access',
                   'Cada extremo del circuito requiere vlan_mode=access')

    @staticmethod
    def port_owner(port):
        return output('ovs-vsctl', '--if-exists', 'get', 'Port', port, 'external_ids:g5_slice').strip('"')

    def transport_peer(self, slot):
        port = slot['port']
        peer = output('ovs-vsctl', 'get', 'Interface', port, 'options:peer').strip('"')
        if peer == 'g5b%d' % slot['vlan']:
            self.check_filter_path(slot)
            return 'g5t%d' % slot['vlan']
        ensure(output('ovs-vsctl', 'get', 'Interface', peer, 'options:peer').strip('"') == port,
               'Patch sin par recíproco en ' + port)
        return peer

    def check_filter_path(self, slot):
        wire = slot['vlan']
        bridge = 'g5f%d' % wire
        owner = self.port_owner(slot['port'])
        ensure(re.fullmatch('[0-9a-f]{32}', owner) and output('ovs-vsctl', 'get', 'Bridge', bridge,
               'external_ids:g5_slice').strip('"') == owner, 'Filtro sin propietario válido')
        self.check_filter_bridge(wire)
        for end, near in (('g5t%d' % wire, 'g5a%d' % wire), (slot['port'], 'g5b%d' % wire)):
            for left, right in ((end, near), (near, end)):
                ensure(output('ovs-vsctl', 'get', 'Interface', left, 'options:peer').strip('"') == right,
                       'El circuito no atraviesa su filtro')

    def check_filter_bridge(self, wire):
        bridge = 'g5f%d' % wire
        ports = ['g5a%d' % wire, 'g5b%d' % wire]
        ensure(output('ovs-vsctl', 'get-fail-mode', bridge) == 'secure' and
               not output('ovs-vsctl', 'get-controller', bridge) and
               set(output('ovs-vsctl', 'list-ports', bridge).splitlines()) == set(ports), 'Bridge de reglas inválido')
        for index, name in enumerate(ports, 1):
            ensure(output('ovs-vsctl', 'get', 'Interface', name, 'ofport') == str(index) and
                   output('ovs-vsctl', 'get', 'Interface', name, 'type').strip('"') == 'patch',
                   'Puerto OpenFlow de filtro incorrecto')

    def isolate_external(self):
        """Circuitos de Internet aislados entre sí (01/12, n1 sin DHCP).

        Todos los circuitos de Internet comparten el segmento externo del bridge lógico. Con NORMAL, el broadcast de
        una VM se inundaba a los demás circuitos, y si otro estaba en el mismo compute la trama volvía por el mismo
        enlace: la red del laboratorio aprendía la MAC del lado de ovs2 y descartaba la respuesta DHCP. Lo que entra
        por un circuito de Internet sale solo hacia el headnode (como una private VLAN); el resto sigue en NORMAL."""
        if self.cfg.get('external_tag') is None:
            return 0
        bridge = self.cfg['bridge']
        external = (self.cfg.get('external_circuit') or {}).get('port') or self.cfg.get('external_port')
        rules = port_vlans()
        ports = sorted(p for p in output('ovs-vsctl', 'list-ports', bridge).splitlines()
                       if p != external and rules.get(p, (None, set()))[:2] == ('access', {tag(self.cfg['external_tag'])}))
        flows = []
        if external and ports:
            out = output('ovs-vsctl', 'get', 'Interface', external, 'ofport')
            ensure(out.isdigit() and int(out) > 0, 'Puerto externo sin número OpenFlow')
            for p in ports:
                ofport = output('ovs-vsctl', 'get', 'Interface', p, 'ofport')
                ensure(ofport.isdigit() and int(ofport) > 0, 'Circuito sin número OpenFlow: ' + p)
                flows.append('cookie=%s,table=0,priority=100,in_port=%s,actions=output:%s' % (EXTERNAL_ISOLATION, ofport, out))
        output('ovs-ofctl', 'del-flows', bridge, 'cookie=%s/-1' % EXTERNAL_ISOLATION)
        if flows:
            output('ovs-ofctl', 'add-flows', bridge, '-', input=''.join(f + '\n' for f in flows))
        return len(flows)

    def restore_filters(self):
        ensure(self.cfg['role'] == 'switch' and self.cfg.get('circuits'), 'Se requiere un OVS central')
        with self.lock('fabric'):
            self.replay_filters()
            self.isolate_external()
        return {'ok': True}

    def replay_filters(self):
        for path in (self.root / 'switch').glob('circuits-*.json'):
            sid = ident(path.stem[len('circuits-'):], r'[0-9a-f]{32}')
            for a in json.loads(path.read_text()):
                if 'inbound_rules' in a and self.port_owner(a['port']) == sid:
                    self.check_filter_path(a)
                    self.prepare_filter(sid, a)

    def prepare_filter(self, sid, a):
        wire = a['vlan']
        bridge, transport = 'g5f%d' % wire, 'g5t%d' % wire
        flows = circuit_flows(a)
        owner = output('ovs-vsctl', '--if-exists', 'get', 'Bridge', bridge, 'external_ids').strip()
        if owner:
            ensure(output('ovs-vsctl', 'get', 'Bridge', bridge, 'external_ids:g5_slice').strip('"') == sid,
                   'Bridge de reglas ocupado')
        else:
            commands = ['add-br', bridge, '--', 'set', 'Bridge', bridge, 'fail_mode=secure',
                        'protocols=OpenFlow14', 'external_ids:g5_slice=' + sid]
            for index, near, far in ((1, 'g5a%d' % wire, transport), (2, 'g5b%d' % wire, a['port'])):
                commands += ['--', 'add-port', bridge, near, '--', 'set', 'Interface', near, 'type=patch',
                             'options:peer=' + far, 'ofport_request=' + str(index)]
            output('ovs-vsctl', '--timeout=8', *commands)
        self.check_filter_bridge(wire)
        if self.port_owner(a['port']) != sid:  # aún aislado, elimina el estado de un arrendamiento anterior
            output('ovs-appctl', 'dpctl/flush-conntrack', 'zone=%d' % (32768 + wire))
        output('ovs-ofctl', '-O', 'OpenFlow14', '--bundle', 'replace-flows', bridge, '-', input=flows)

    def circuit_connect_filtered(self, sid, attachments, **_):
        ensure(any('inbound_rules' in a for a in attachments), 'Faltan reglas de VM')
        return self.circuit_connect(sid, attachments)

    def circuit_connect(self, sid, attachments, **_):
        ident(sid, r'[0-9a-f]{32}')
        ensure(self.cfg['role'] == 'switch', 'Se requiere el OVS central')
        slots = {s['port']: s for s in self.cfg['circuits']}
        lo, hi = self.cfg['segment_range']
        path = self.root / 'switch' / ('circuits-' + sid + '.json')
        with self.lock('fabric'):
            ensure(not (self.root / 'tombstones' / (sid + '.json')).exists(), 'Slice retirado')
            self.check_switching_bridge()
            selected = [slots[a['port']] for a in attachments if a['port'] in slots]
            if self.cfg.get('external_circuit') and any(a['segment'] == self.cfg['external_tag'] for a in attachments):
                selected.append(self.cfg['external_circuit'])
                self.check_circuit(selected[-1])
            self.check_uplinks(selected)
            ensure(not path.exists() or json.loads(path.read_text()) == attachments, 'Circuitos cambiaron')
            changes = []
            for a in attachments:
                port = a['port']
                slot = slots.get(port)
                ensure(slot and slot['host'] == a['host'] and slot['vlan'] == a['vlan'], 'Circuito desconocido')
                if 'inbound_rules' in a:
                    circuit_flows(a)  # validar antes de la primera escritura en OVSDB
                    ensure(self.transport_peer(slot) == 'g5t%d' % a['vlan'], 'Se requiere un circuito G5 para reglas de VM')
                segment = tag(a['segment'])
                ensure(lo <= segment <= hi or segment == self.cfg.get('external_tag'), 'Segmento no autorizado')
                self.check_circuit(slot)
                owner = output('ovs-vsctl', 'get', 'Port', port, 'external_ids').strip()
                current = output('ovs-vsctl', 'get', 'Port', port, 'tag')
                if current == str(segment) and output('ovs-vsctl', '--if-exists', 'get', 'Port', port,
                                                      'external_ids:g5_slice').strip('"') == sid:
                    if 'inbound_rules' in a:
                        self.check_filter_path(slot)
                    continue
                ensure(current == str(slot['vlan']) and 'g5_slice' not in owner, 'Circuito ocupado')
                changes += ['--', 'wait-until', 'Port', port, 'tag=' + current,
                            '--', 'set', 'Port', port, 'tag=' + str(segment), 'external_ids:g5_slice=' + sid]
                if 'inbound_rules' in a:
                    wire = a['vlan']
                    changes += ['--', 'set', 'Interface', port, 'options:peer=g5b%d' % wire,
                                '--', 'set', 'Interface', 'g5t%d' % wire, 'options:peer=g5a%d' % wire]
            atomic(path, attachments)
            for a in attachments:
                if 'inbound_rules' in a:
                    self.prepare_filter(sid, a)
            if changes:
                output('ovs-vsctl', '--timeout=8', *changes)
            self.isolate_external()
        return {'connected': len(attachments)}

    def circuit_disconnect(self, sid, **_):
        ident(sid, r'[0-9a-f]{32}')
        ensure(self.cfg['role'] == 'switch', 'Se requiere el OVS central')
        path = self.root / 'switch' / ('circuits-' + sid + '.json')
        with self.lock('fabric'):
            atomic(self.root / 'tombstones' / (sid + '.json'), {'deleted_at': time.time()})
            if path.exists():
                changes = []
                for a in json.loads(path.read_text()):
                    port = a['port']
                    owner = output('ovs-vsctl', '--if-exists', 'get', 'Port', port, 'external_ids:g5_slice').strip('"')
                    if owner == sid:
                        changes += ['--', 'wait-until', 'Port', port, 'external_ids:g5_slice=' + sid,
                                    '--', 'set', 'Port', port, 'tag=' + str(a['vlan']),
                                    '--', 'remove', 'Port', port, 'external_ids', 'g5_slice']
                    else:
                        ensure(not owner and output('ovs-vsctl', 'get', 'Port', port, 'tag') == str(a['vlan']),
                               'El circuito no está en cuarentena')
                    if 'inbound_rules' in a:
                        wire = a['vlan']
                        bridge = 'g5f%d' % wire
                        if owner == sid:
                            changes += ['--', 'set', 'Interface', port, 'options:peer=g5t%d' % wire,
                                        '--', 'set', 'Interface', 'g5t%d' % wire, 'options:peer=' + port]
                        # El journal precede a la creación del filtro. También cubre fallos a media preparación.
                        filter_owner = output('ovs-vsctl', '--if-exists', 'get', 'Bridge', bridge,
                                              'external_ids:g5_slice').strip('"')
                        if filter_owner == sid:
                            changes += ['--', 'wait-until', 'Bridge', bridge, 'external_ids:g5_slice=' + sid,
                                        '--', 'del-br', bridge]
                if changes:
                    output('ovs-vsctl', '--timeout=8', *changes)
                path.unlink()
            self.isolate_external()
        return {'disconnected': True}

    def fabric_add(self, sid, svid=None, svids=None, **_):
        ident(sid, r'[0-9a-f]{32}')
        svids = sorted(set(svids)) if svids is not None else [svid]
        ensure(1 <= len(svids) <= 1024, 'Cantidad de S-VLAN inválida')
        for s in svids:
            tag(s)
        ensure(not (self.root / 'tombstones' / (sid + '.json')).exists(), 'Slice ya retirado')
        ensure((self.root / 'bootstrap.json').exists(), 'Ejecute bootstrap antes de desplegar')
        path = self.root / 'switch' / (sid + '.json')
        with self.lock('fabric'):
            record = json.loads(path.read_text()) if path.exists() else {'svids': svids, 'added': []}
            ensure(record.get('svids', [record.get('svid')]) == svids, 'S-VLAN no coinciden')
            for iface in self.cfg['data_ports']:
                trunks = json.loads(output('ovs-vsctl', 'get', 'Port', iface, 'trunks'))
                if isinstance(trunks, int):
                    trunks = [trunks]
                for s in svids:
                    if trunks and s not in trunks:
                        if [iface, s] not in record['added']:
                            record['added'].append([iface, s])
                            atomic(path, record)  # registrar antes del efecto remoto
                        output('ovs-vsctl', 'add', 'Port', iface, 'trunks', str(s))
                        trunks.append(s)
            atomic(path, record)
        return record

    def scope_port(self, key):
        """Puerto físico de un ámbito: en el OVS central, el uplink del servidor `key`; en un servidor, su NIC de datos."""
        if self.cfg.get('scope_ports'):   # ovs1 (Linux): puerto de cada servidor y de los enlaces que no son de VMs
            ensure(key in self.cfg['scope_ports'], 'Ámbito sin puerto en el switch: ' + str(key))
            return self.cfg['scope_ports'][key]
        if self.cfg['role'] == 'switch':
            ports = {s['uplink'] for s in self.cfg.get('circuits', []) if s['host'] == key}
            ensure(len(ports) == 1, 'Servidor sin uplink en el switch: ' + str(key))
            return ports.pop()
        ensure(key == 'uplink' and len(self.cfg['data_ports']) == 1, 'Ámbito de VLAN inválido')
        return self.cfg['data_ports'][0]

    def vlan_scope(self, sid, blocked, **_):
        """Limita los broadcasts de cada enlace a los servidores que lo usan (EX2-R5-I-06).

        `blocked` = {servidor o 'uplink': [VLAN]}: VLAN que ese puerto deja de transportar mientras exista el slice.
        Un puerto troncal sin lista (todas las VLAN) se convierte primero en la lista explícita 0-4095. Solo se
        registran y luego se devuelven las VLAN que este slice quitó."""
        ident(sid, r'[0-9a-f]{32}')
        ensure(isinstance(blocked, dict) and len(blocked) <= 64, 'Ámbitos inválidos')
        ensure(not (self.root / 'tombstones' / (sid + '.json')).exists(), 'Slice retirado')
        path = self.root / 'switch' / ('scope-' + sid + '.json')
        with self.lock('fabric'):
            record = json.loads(path.read_text()) if path.exists() else {'removed': []}
            for key, vlans in sorted(blocked.items()):
                port = self.scope_port(key)
                vlans = sorted({tag(v) for v in vlans})
                mode, tags, trunks = port_vlans()[port]
                ensure(mode == 'trunk' and not tags, 'El puerto ' + port + ' no es una troncal')
                if not trunks:
                    output('ovs-vsctl', 'set', 'Port', port, 'trunks=' + ','.join(str(v) for v in range(4096)))
                    trunks = set(range(4096))
                for v in vlans:
                    if v in trunks and [port, v] not in record['removed']:
                        record['removed'].append([port, v])
                        atomic(path, record)  # registrar antes del efecto
                        output('ovs-vsctl', 'remove', 'Port', port, 'trunks', str(v))
            atomic(path, record)
        return {'scoped': len(record['removed'])}

    def vlan_unscope(self, sid, **_):
        ident(sid, r'[0-9a-f]{32}')
        path = self.root / 'switch' / ('scope-' + sid + '.json')
        restored = 0
        with self.lock('fabric'):
            if path.exists():
                for port, v in json.loads(path.read_text())['removed']:
                    output('ovs-vsctl', 'add', 'Port', port, 'trunks', str(tag(v)))
                    restored += 1
                path.unlink()
        return {'restored': restored}

    def mac_alias(self, sid, macs, **_):
        """Caso D: VM switch en este compute con vecinas en otro compute.

        La red física entre servidores aprende las MAC sin separar VLAN. Si una trama de una vecina vuelve a salir
        por este uplink después de pasar por la VM switch, la red ve la misma MAC en dos puertos y la descarta.
        Estas MAC salen con un alias (primer byte 06, unicast administrado localmente; también dentro del ARP) y
        se restauran al volver dirigidas al alias. Flujos OpenFlow con la cookie del slice en el bridge del uplink."""
        ident(sid, r'[0-9a-f]{32}')
        ensure(self.cfg['role'] in ('compute', 'worker'), 'Alias de MAC solo en computes de OpenStack o workers Linux')
        ensure(isinstance(macs, list) and len(macs) <= 128, 'MAC inválidas')
        for m in macs:
            ensure(isinstance(m, str) and re.fullmatch(r'[0-9a-f]{2}(:[0-9a-f]{2}){5}', m) and
                   int(m[:2], 16) & 1 == 0 and m[:2] != '06', 'MAC inválida')
        macs = sorted(set(macs))
        aliases = {'06' + m[2:] for m in macs}
        ensure(len(aliases) == len(macs), 'Alias de MAC en conflicto')
        bridge, uplink = self.cfg.get('bridge', 'br-vlan'), self.scope_port('uplink')
        ensure(output('ovs-vsctl', 'port-to-br', uplink) == bridge, 'El uplink no está en ' + bridge)
        worker = self.cfg['role'] == 'worker'
        # Linux (802.1Q): br-int conmuta con NORMAL entre la NIC de datos y los patch de cada slice.
        inner = None if worker else output('ovs-vsctl', 'get', 'Interface', 'phy-' + bridge, 'ofport')
        outer = output('ovs-vsctl', 'get', 'Interface', uplink, 'ofport')
        ensure(all(p.isdigit() and int(p) > 0 for p in (outer,) + ((inner,) if inner is not None else ())),
               'Puertos OpenFlow inválidos')
        cookie = 'cookie=0x' + sid[:16]
        flows = []
        for m in macs:
            a = '06' + m[2:]
            if worker:
                # Al volver por la NIC de datos se restaura el destino; la MAC real que llega de fuera no se toca;
                # cualquier otra salida con esa MAC lleva el alias. Después, conmutación NORMAL.
                flows += [
                    '%s,table=0,priority=30,in_port=%s,arp,dl_dst=%s,actions=set_field:%s->eth_dst,set_field:%s->arp_tha,NORMAL' % (cookie, outer, a, m, m),
                    '%s,table=0,priority=29,in_port=%s,dl_dst=%s,actions=set_field:%s->eth_dst,NORMAL' % (cookie, outer, a, m),
                    '%s,table=0,priority=20,in_port=%s,dl_src=%s,actions=NORMAL' % (cookie, outer, m),
                    '%s,table=0,priority=19,arp,dl_src=%s,actions=set_field:%s->eth_src,set_field:%s->arp_sha,NORMAL' % (cookie, m, a, a),
                    '%s,table=0,priority=18,dl_src=%s,actions=set_field:%s->eth_src,NORMAL' % (cookie, m, a)]
                continue
            flows += [
                '%s,table=0,priority=20,in_port=%s,arp,dl_src=%s,actions=set_field:%s->eth_src,set_field:%s->arp_sha,resubmit(,0)' % (cookie, inner, m, a, a),
                '%s,table=0,priority=19,in_port=%s,dl_src=%s,actions=set_field:%s->eth_src,resubmit(,0)' % (cookie, inner, m, a),
                '%s,table=0,priority=20,in_port=%s,arp,dl_dst=%s,actions=set_field:%s->eth_dst,set_field:%s->arp_tha,output:%s' % (cookie, outer, a, m, m, inner),
                '%s,table=0,priority=19,in_port=%s,dl_dst=%s,actions=set_field:%s->eth_dst,output:%s' % (cookie, outer, a, m, inner)]
        path = self.root / 'switch' / ('alias-' + sid + '.json')
        with self.lock('fabric'):
            atomic(path, {'bridge': bridge, 'macs': macs})  # registrar antes del efecto
            output('ovs-ofctl', 'del-flows', bridge, cookie + '/-1')
            if flows:
                output('ovs-ofctl', '-O', 'OpenFlow13', 'add-flows', bridge, '-', input=''.join(f + '\n' for f in flows))
        return {'aliased': len(macs)}

    def mac_unalias(self, sid, **_):
        ident(sid, r'[0-9a-f]{32}')
        path = self.root / 'switch' / ('alias-' + sid + '.json')
        with self.lock('fabric'):
            if not path.exists():
                return {'removed': 0}
            record = json.loads(path.read_text())
            output('ovs-ofctl', 'del-flows', record['bridge'], 'cookie=0x%s/-1' % sid[:16])
            path.unlink()
        return {'removed': len(record['macs'])}

    # ---- puerta de entrada (rol edge, gateway del grupo): acceso desde fuera a VMs (EX2-R5-I-05) -------------
    EDGE_CHAINS = (('nat', 'G5EDGE'), ('nat', 'G5EDGE-S'), ('filter', 'G5EDGE-F'))

    def edge_publish(self, sid, forwards, **_):
        """Reenvía <public_ip>:<puerto> a una VM, solo desde los orígenes permitidos (DNAT del LAB6).

        Como en el testbed del curso (ssh -p 58xx al gateway), la IP del gateway es la única visible desde la VPN.
        Solo se agregan cadenas propias G5EDGE*: no se cambian la VPN, las rutas ni las reglas existentes."""
        ident(sid, r'[0-9a-f]{32}')
        ensure(self.cfg['role'] == 'edge', 'Reenvío de puertos solo en la puerta de entrada')
        ensure(isinstance(forwards, list) and len(forwards) <= 64, 'Reenvíos inválidos')
        low, high = self.cfg['port_range']
        targets = [ipaddress.ip_network(t) for t in self.cfg['targets']]
        clean, ports = [], set()
        for f in forwards:
            # masquerade (opcional, por defecto sí): sin él, el destino debe responder por este gateway (server4).
            ensure(isinstance(f, dict) and {'protocol', 'port', 'to_ip', 'to_port', 'sources'} <= set(f) <=
                   {'protocol', 'port', 'to_ip', 'to_port', 'sources', 'masquerade'} and
                   type(f.get('masquerade', True)) is bool, 'Reenvío inválido')
            ensure(f['protocol'] in ('tcp', 'udp'), 'Protocolo TCP o UDP requerido')
            ensure(type(f['port']) is int and low <= f['port'] <= high, 'Puerto fuera del rango de la puerta')
            ensure(type(f['to_port']) is int and 1 <= f['to_port'] <= 65535, 'Puerto de destino inválido')
            try:
                to_ip = ipaddress.IPv4Address(f['to_ip'])
                ensure(isinstance(f['sources'], list) and 1 <= len(f['sources']) <= 16, 'Indique 1..16 orígenes')
                sources = [str(ipaddress.IPv4Network(s, strict=True)) for s in f['sources']]
            except (ValueError, TypeError):
                raise AgentError('Dirección inválida en el reenvío')
            ensure(any(to_ip in t for t in targets), 'Destino fuera de los rangos de VMs del grupo')
            ensure((f['protocol'], f['port']) not in ports, 'Puerto repetido')
            ports.add((f['protocol'], f['port']))
            clean.append(dict(f, to_ip=str(to_ip), sources=sources))
        directory = self.root / 'edge'
        with self.lock('firewall'):
            for other in directory.glob('*.json'):
                if other.stem != sid:
                    taken = {(x['protocol'], x['port']) for x in json.loads(other.read_text())['forwards']}
                    ensure(not (taken & ports), 'Puerto ya publicado por otro slice')
            atomic(directory / (sid + '.json'), {'forwards': clean})  # registrar antes del efecto
            self.edge_apply()
        return {'published': len(clean), 'public_ip': self.cfg['public_ip']}

    def edge_unpublish(self, sid, **_):
        ident(sid, r'[0-9a-f]{32}')
        ensure(self.cfg['role'] == 'edge', 'Reenvío de puertos solo en la puerta de entrada')
        path = self.root / 'edge' / (sid + '.json')
        with self.lock('firewall'):
            removed = len(json.loads(path.read_text())['forwards']) if path.exists() else 0
            if path.exists():
                path.unlink()
            self.edge_apply()
        return {'removed': removed}

    @staticmethod
    def ip_forward():
        return Path('/proc/sys/net/ipv4/ip_forward').read_text().strip() == '1'

    def edge_apply(self):
        """Reconstruye las cadenas propias desde los registros de todos los slices (COMMIT atómico, --noflush)."""
        ensure(self.ip_forward(),
               'El gateway no reenvía IPv4: no se cambia su configuración')
        rules = {chain: [] for _, chain in self.EDGE_CHAINS}
        for record in sorted((self.root / 'edge').glob('*.json')):
            for f in json.loads(record.read_text())['forwards']:
                p, dest = f['protocol'], [f['to_ip'], str(f['to_port'])]
                for src in f['sources']:
                    rules['G5EDGE'].append(['-s', src, '-p', p, '--dport', str(f['port']), '-j', 'DNAT',
                                            '--to-destination', ':'.join(dest)])
                if self.cfg.get('masquerade', True) and f.get('masquerade', True):  # la respuesta vuelve por el gateway
                    rules['G5EDGE-S'].append(['-d', dest[0], '-p', p, '--dport', dest[1], '-m', 'conntrack',
                                              '--ctstate', 'DNAT', '-j', 'MASQUERADE'])
                rules['G5EDGE-F'].append(['-d', dest[0], '-p', p, '--dport', dest[1], '-m', 'conntrack',
                                          '--ctstate', 'DNAT', '-j', 'ACCEPT'])
                rules['G5EDGE-F'].append(['-s', dest[0], '-p', p, '--sport', dest[1], '-m', 'conntrack',
                                          '--ctstate', 'ESTABLISHED,RELATED', '-j', 'ACCEPT'])
        for table in ('nat', 'filter'):
            chains = [c for t, c in self.EDGE_CHAINS if t == table]
            for chain in chains:
                if run('iptables', '-w', '10', '-t', table, '-S', chain, optional=True)[0]:
                    output('iptables', '-w', '10', '-t', table, '-N', chain)
            lines = ['*' + table] + [':%s - [0:0]' % c for c in chains] + ['-F ' + c for c in chains]
            lines += ['-A %s %s' % (c, ' '.join(shlex.quote(x) for x in r)) for c in chains for r in rules[c]]
            output('iptables-restore', '--noflush', '-w', '10', input='\n'.join(lines + ['COMMIT', '']))
        # Enganches: solo tráfico dirigido a la IP pública; las cadenas no tienen DROP (lo demás sigue igual).
        self.ipt('nat', 'PREROUTING', ['-d', self.cfg['public_ip'], '-j', 'G5EDGE'])
        self.ipt('nat', 'POSTROUTING', ['-j', 'G5EDGE-S'])
        self.ipt('filter', 'FORWARD', ['-j', 'G5EDGE-F'])
        return sum(map(len, rules.values()))

    def fabric_delete(self, sid, **_):
        ident(sid, r'[0-9a-f]{32}')
        atomic(self.root / 'tombstones' / (sid + '.json'), {'deleted_at': time.time()})
        path = self.root / 'switch' / (sid + '.json')
        with self.lock('fabric'):
            if path.exists():
                record = json.loads(path.read_text())
                for entry in record['added']:
                    iface, s = (entry, record['svid']) if isinstance(entry, str) else entry  # registro anterior
                    output('ovs-vsctl', 'remove', 'Port', iface, 'trunks', str(s))
                path.unlink()
        return {'deleted': True}

    def prepare(self, plan, **_):
        # La configuración del nodo es root-owned. El plan no decide rutas ni interfaces físicas.
        path = self.manifest_path(plan['id'])
        ensure(not (self.root / 'tombstones' / (plan['id'] + '.json')).exists(), 'Slice ya retirado; no reutilizar ID')
        tag(plan['svid'])
        ensure(1 <= len(plan['networks']) <= 64 and 1 <= len(plan['vms']) <= 64, 'Plan demasiado grande')
        for n in plan['networks']:
            ident(n['name']); tag(n['cvid'])
            if 'svid' in n:
                tag(n['svid'])
        ensure(plan.get('transport', 'qinq') in ('qinq', 'dot1q', 'vxlan'), 'Transporte no admitido')
        if plan.get('transport') == 'dot1q':
            ensure(all('svid' in n for n in plan['networks']), '802.1Q requiere una VLAN por enlace')
        if plan.get('transport') == 'vxlan':
            t = plan['tunnel']
            ident(t['hub'])
            ensure(isinstance(t['endpoints'], dict) and t['hub'] in t['endpoints'] and len(t['endpoints']) <= 16,
                   'Extremos VXLAN inválidos')
            for name, ip in t['endpoints'].items():
                ident(name); ipaddress.IPv4Address(ip)
            ensure(all('svid' in n for n in plan['networks']), 'VXLAN requiere una S-VLAN (VNI) por enlace')
            if 'cidr' in n:  # sin cidr: enlace L2 sin IP (la puerta no se conecta)
                ipaddress.IPv4Network(n['cidr']); ipaddress.IPv4Address(n['gateway'])
        ipaddress.IPv4Network(plan['transit'])
        for vm in plan['vms']:
            ident(vm['name']); ident(vm['worker']); ident(vm['image'], r'[0-9a-f]{64}')
            ensure(all(type(vm[x]) is int and vm[x] > 0 for x in ('memory_mb', 'disk_bytes', 'vcpus', 'vnc')), 'Recursos inválidos')
            ensure(type(vm.get('image_bytes')) is int and 0 < vm['image_bytes'] <= self.cfg['max_image_gb'] * 1024**3, 'Tamaño de base inválido')
            ensure(5900 <= vm['vnc'] < 6900 and 1 <= len(vm['nics']) <= 8, 'VNC o NIC inválido')
            for nic in vm['nics']:
                ident(nic['network'])
                if 'ip' in nic:
                    ipaddress.IPv4Address(nic['ip'])
                ident(nic['mac'], r'02(:[0-9a-f]{2}){5}')
        for pub in plan['publications']:
            ensure(pub['protocol'] in ('tcp', 'udp'), 'Protocolo inválido')
            for field in ('external_port', 'guest_port'):
                ensure(type(pub[field]) is int and 1 <= pub[field] <= 65535, 'Puerto inválido')
            for source in pub['allowed_sources']:
                ipaddress.IPv4Network(source)
        with self.lock('reservations'):
            if path.exists():
                ensure(json.loads(path.read_text()) == plan, 'El ID ya tiene otro plan')
                return {'prepared': True}
            if self.cfg['role'] == 'worker':
                all_vms = self.local_vms(plan)
                for p in (self.root / 'slices').glob('*.json'):
                    all_vms += self.local_vms(json.loads(p.read_text()))
                for key, limit in self.cfg['capacity'].items():
                    ensure(sum(v[key] for v in all_vms) <= limit, 'Capacidad local excedida: ' + key)
                report = self.doctor()
                ensure(report['ok'], '; '.join(report['problems']))
                ensure(sum(v['vcpus'] for v in all_vms) <= report['cpus'], 'vCPU comprometidas superan CPUs del worker')
                ensure(sum(v['memory_mb'] for v in all_vms) + self.cfg['memory_margin_mb'] <= report['memory_total_mb'], 'RAM comprometida supera memoria física')
                # Reservar también el crecimiento que aún no ocupa bloques en los QCOW2 existentes.
                growth = 0
                memory_growth = sum(v['memory_mb'] for v in self.local_vms(plan))
                for old in (self.root / 'slices').glob('*.json'):
                    previous = json.loads(old.read_text())
                    for v in self.local_vms(previous):
                        disk = self.vm_dir(previous['id'], v['name']) / 'disk.qcow2'
                        allocated = disk.stat().st_blocks * 512 if disk.exists() else 0
                        growth += max(0, v['disk_bytes'] - allocated)
                        pid = self.process(disk.parent, 'qemu-system', self.vm_token(previous, v))
                        resident = 0
                        if pid:
                            stat = Path('/proc/' + str(pid) + '/stat').read_text().split()
                            resident = int(stat[23]) * os.sysconf('SC_PAGE_SIZE') / 1024**2
                        memory_growth += max(0, v['memory_mb'] - resident)
                growth += sum(v['disk_bytes'] for v in self.local_vms(plan))
                ensure(report['memory_available_mb'] >= memory_growth + self.cfg['memory_margin_mb'], 'Memoria insuficiente para reservas pendientes')
                missing_images = {v['image']: v['image_bytes'] for v in all_vms if not (self.root / 'images' / (v['image'] + '.qcow2')).exists()}
                ensure(shutil.disk_usage(str(self.root)).free >= growth + sum(missing_images.values()) + self.cfg['disk_margin_gb'] * 1024**3, 'Disco insuficiente para bases pendientes y crecimiento ya reservado')
            atomic(path, plan)
        return {'prepared': True}

    def referenced_images(self):
        refs = set()
        for path in (self.root / 'slices').glob('*.json'):
            refs.update(v['image'] for v in self.local_vms(json.loads(path.read_text())))
        # Protección adicional de overlays huérfanos incluso si falta un manifiesto.
        for disk in (self.root / 'vms').glob('*/disk.qcow2'):
            info = json.loads(output('qemu-img', 'info', '--force-share', '--output=json', disk))
            base = Path(info.get('full-backing-filename', info.get('backing-filename', ''))).stem
            if re.fullmatch(r'[0-9a-f]{64}', base):
                refs.add(base)
        return refs

    def image_status(self, image, **_):
        ident(image, r'[0-9a-f]{64}')
        with self.lock('images'):
            path = self.root / 'images' / (image + '.qcow2')
            if path.exists():
                os.utime(str(path), None)
            return {'cached': path.exists(), 'size': path.stat().st_size if path.exists() else 0}

    def cache_gc(self, all_unused=False, required_bytes=0, **_):
        with self.lock('reservations'), self.lock('images'):
            return self._gc(all_unused, required_bytes)

    def _gc(self, all_unused=False, required_bytes=0, candidates=None):
        refs = self.referenced_images()
        files = sorted((self.root / 'images').glob('*.qcow2'), key=lambda p: p.stat().st_mtime)
        total = sum(p.stat().st_size for p in files)
        removed = []
        budget = self.cfg['cache_max_gb'] * 1024**3
        for path in files:
            enough = (total + required_bytes <= budget and
                      shutil.disk_usage(str(self.root)).free >= required_bytes + self.cfg['disk_margin_gb'] * 1024**3)
            if enough and not all_unused:
                break
            if path.stem not in refs and (candidates is None or path.stem in candidates):
                total -= path.stat().st_size
                removed.append(path.stem); path.unlink()
        ensure(total + required_bytes <= budget, 'Caché llena de imágenes referenciadas; aumente cache_max_gb')
        return {'removed': removed, 'bytes': total, 'pinned': sorted(refs)}

    def image_receive(self, image, size, stream=None, **_):
        ident(image, r'[0-9a-f]{64}')
        ensure(type(size) is int and 0 < size <= self.cfg['max_image_gb'] * 1024**3, 'Tamaño de imagen no admitido')
        dest = self.root / 'images' / (image + '.qcow2')
        with self.lock('reservations'), self.lock('images'):
            if dest.exists():
                # Dos operaciones pueden haber observado un cache miss antes de esta exclusión.
                # Consumir/verificar el segundo envío sin necesitar otra copia temporal de la base.
                h, remaining = hashlib.sha256(), size
                while remaining:
                    data = stream.read(min(1024 * 1024, remaining))
                    ensure(data, 'Transferencia incompleta')
                    h.update(data); remaining -= len(data)
                ensure(h.hexdigest() == image, 'Checksum de imagen no coincide')
                os.utime(str(dest), None)
                return {'cached': True, 'sha256': image, 'reused': True}
            self._gc(required_bytes=0 if dest.exists() else size)
            tmp = dest.with_suffix('.part')
            try:
                h, remaining = hashlib.sha256(), size
                with tmp.open('wb') as out:
                    while remaining:
                        data = stream.read(min(1024 * 1024, remaining))
                        ensure(data, 'Transferencia incompleta')
                        out.write(data); h.update(data); remaining -= len(data)
                    out.flush(); os.fsync(out.fileno())
                ensure(h.hexdigest() == image, 'Checksum de imagen no coincide')
                inspect_image(tmp)
                os.chmod(str(tmp), 0o444)
                os.replace(str(tmp), str(dest))
            finally:
                if tmp.exists():
                    tmp.unlink()
        return {'cached': True, 'sha256': image}

    def network(self, sid, **_):
        plan = self.load(sid); n = self.names(plan)
        if plan.get('transport') == 'vxlan':
            return self.network_vxlan(sid, plan, n)
        if plan.get('fabric'):
            ensure(len(self.cfg['data_ports']) == 1 and
                   output('ovs-vsctl', 'port-to-br', self.cfg['data_ports'][0]) == self.cfg['bridge'],
                   'La NIC de datos del mapa VNRT no pertenece al bridge del nodo')
            wires = [a['vlan'] for a in plan['fabric']['attachments'] if a['host'] == self.cfg['name']]
            self.owned_ovs('Bridge', n['bridge'], sid)
            output('ovs-vsctl', '--may-exist', 'add-br', n['bridge'], '--', 'set', 'Bridge', n['bridge'],
                   'external_ids:g5_slice=' + sid)
            if wires:
                for wire in wires:
                    tag(wire)
                self.fabric_add(sid, svids=wires)
                trunks = 'trunks=' + ','.join(str(w) for w in wires)
                for bridge, port, peer in ((n['bridge'], n['customer'], n['provider']),
                                           (self.cfg['bridge'], n['provider'], n['customer'])):
                    self.owned_ovs('Port', port, sid)
                    output('ovs-vsctl', '--may-exist', 'add-port', bridge, port, '--', 'set', 'Interface', port,
                           'type=patch', 'options:peer=' + peer, '--', 'set', 'Port', port,
                           'vlan_mode=trunk', trunks, 'external_ids:g5_slice=' + sid)
            output('ip', 'link', 'set', n['bridge'], 'up')
            return {'bridge': n['bridge'], 'transport': 'central', 'circuits': wires}
        self.fabric_add(sid, svids=self.link_svids(plan))
        per_link = all('svid' in x for x in plan['networks'])
        if per_link:   # un par patch por enlace, cada uno con su S-VLAN
            links = [self.link_names(plan, i) + ([x['cvid']], x['svid']) for i, x in enumerate(plan['networks'])]
        else:          # plan anterior: un solo par patch con todas las C-VLAN en la S-VLAN del slice
            links = [(n['customer'], n['provider'], [x['cvid'] for x in plan['networks']], plan['svid'])]
        dot1q = plan.get('transport') == 'dot1q'
        if dot1q:  # LAB3: la VLAN del enlace viaja tal cual (802.1Q) por br-int hacia el switch del laboratorio
            links = [self.link_names(plan, i) + ([x['svid']], x['svid']) for i, x in enumerate(plan['networks'])]
        with self.lock('fabric'):
            self.owned_ovs('Bridge', n['bridge'], sid)
            for customer, provider, _, _ in links:
                self.owned_ovs('Port', customer, sid); self.owned_ovs('Port', provider, sid)
            output('ovs-vsctl', '--may-exist', 'add-br', n['bridge'], '--', 'set', 'Bridge', n['bridge'],
                   'external_ids:g5_slice=' + sid)
            for customer, provider, cvids, svid in links:
                cvlans = ','.join(str(c) for c in cvids)
                output('ovs-vsctl', '--may-exist', 'add-port', n['bridge'], customer, '--',
                       'set', 'Interface', customer, 'type=patch', 'options:peer=' + provider, '--',
                       'set', 'Port', customer, 'vlan_mode=trunk', 'trunks=' + cvlans, 'external_ids:g5_slice=' + sid)
                mode = (['vlan_mode=trunk', 'trunks=' + str(svid)] if dot1q else
                        ['vlan_mode=dot1q-tunnel', 'tag=' + str(svid), 'cvlans=' + cvlans, 'other_config:qinq-ethtype=802.1ad'])
                output('ovs-vsctl', '--may-exist', 'add-port', self.cfg['bridge'], provider, '--',
                       'set', 'Interface', provider, 'type=patch', 'options:peer=' + customer, '--',
                       'set', 'Port', provider, *(mode + ['external_ids:g5_slice=' + sid]))
            output('ip', 'link', 'set', n['bridge'], 'up')
        return {'bridge': n['bridge'], 'transport': plan.get('transport', 'qinq'),
                'links': [{'svid': s, 'cvids': c} for _, _, c, s in links]}

    def vxlan_name(self, sid, idx, peer_idx):
        return 'g5x' + sid[:8] + '%02x' % idx + '%x' % peer_idx   # 14 caracteres

    def network_vxlan(self, sid, plan, n):
        """Un puerto VXLAN por (enlace, servidor vecino) en el bridge del slice, de acceso a la C-VLAN del enlace.

        Estrella: cada worker tiene túnel solo con el gateway (hub) y el hub con todos. El switch físico ve solo
        las MAC de los servidores; las de las VMs viajan dentro del túnel (VNI = S-VLAN del enlace)."""
        t = plan['tunnel']; me = self.cfg['name']; endpoints = t['endpoints']
        ensure(me in endpoints, 'Este nodo no participa del slice')
        order = sorted(endpoints)
        peers = [t['hub']] if me != t['hub'] else [x for x in order if x != t['hub']]
        ports = []
        with self.lock('fabric'):
            self.owned_ovs('Bridge', n['bridge'], sid)
            output('ovs-vsctl', '--may-exist', 'add-br', n['bridge'], '--', 'set', 'Bridge', n['bridge'],
                   'external_ids:g5_slice=' + sid)
            for idx, net in enumerate(plan['networks']):
                for peer in peers:
                    port = self.vxlan_name(sid, idx, order.index(peer))
                    self.owned_ovs('Port', port, sid)
                    output('ovs-vsctl', '--may-exist', 'add-port', n['bridge'], port, '--',
                           'set', 'Interface', port, 'type=vxlan', 'options:remote_ip=' + endpoints[peer],
                           'options:local_ip=' + endpoints[me], 'options:key=' + str(net['svid']), '--',
                           'set', 'Port', port, 'vlan_mode=access', 'tag=' + str(net['cvid']),
                           'external_ids:g5_slice=' + sid)
                    ports.append({'port': port, 'peer': peer, 'vni': net['svid'], 'cvid': net['cvid']})
            output('ip', 'link', 'set', n['bridge'], 'up')
        return {'bridge': n['bridge'], 'transport': 'vxlan', 'tunnels': ports}

    def process(self, directory, binary, token):
        path = directory / ('qemu.pid' if binary == 'qemu-system' else 'dnsmasq.pid')
        if not path.exists():
            return None
        text = path.read_text().strip()
        ensure(text.isdigit(), 'PID inválido')
        proc = Path('/proc') / text
        if not proc.exists():
            return None
        if (proc / 'stat').read_text().split()[2] == 'Z':
            return None
        args = (proc / 'cmdline').read_bytes().split(b'\0')
        exe = os.readlink(str(proc / 'exe')).split('/')[-1]
        ensure(exe.startswith(binary) and token.encode() in args, 'PID reutilizado por otro proceso')
        return int(text)

    def stop_process(self, directory, binary, token):
        pid = self.process(directory, binary, token)
        if pid:
            os.kill(pid, signal.SIGTERM)
            for _ in range(60):
                if self.process(directory, binary, token) is None:
                    return
                time.sleep(0.1)
            ensure(self.process(directory, binary, token) == pid, 'PID cambió durante detención')
            os.kill(pid, signal.SIGKILL)
            for _ in range(30):
                if self.process(directory, binary, token) is None:
                    return
                time.sleep(0.1)
            raise AgentError('No se confirmó la detención del proceso propio')

    def police(self, tap):
        """Tope de lo que una VM puede inyectar en la red compartida (protección contra ráfagas).
        OVS mide lo que RECIBE del TAP, es decir, lo que la VM transmite."""
        rate, burst = self.cfg.get('vm_rate_kbps', 10000), self.cfg.get('vm_burst_kb', 1000)
        ensure(type(rate) is int and 100 <= rate <= 1000000 and type(burst) is int and 10 <= burst <= 100000,
               'Tope de tráfico por VM inválido')
        return ('ovs-vsctl', 'set', 'Interface', tap, 'ingress_policing_rate=%d' % rate, 'ingress_policing_burst=%d' % burst)

    def filter_zone(self, tap, release=False):
        """Zona conntrack exclusiva por TAP filtrado en este servidor (1..32767; el OVS central usa 32768+)."""
        path = self.root / 'filter-zones.json'
        zones = json.loads(path.read_text()) if path.exists() else {}
        if release:
            zone = zones.pop(tap, None)
        else:
            zone = zones.get(tap) or next(z for z in range(1, 32768) if z not in zones.values())
            zones[tap] = zone
        atomic(path, zones)
        return zone

    def tap_filter(self, sid, vm, index, tap, bridge, net):
        """Reglas IPv4 de la VM en un bridge de dos puertos entre su TAP (1) y el bridge del slice (2).

        Mismos flujos que el OVS central (traffic_rules.circuit_flows), aplicados en el servidor de la VM."""
        fbridge, near, far = self.filter_names(tap)
        dhcp = index == 0 and vm.get('internet', False) and bool(net.get('dhcp'))
        zone = self.filter_zone(tap)
        flows = circuit_flows(dict(vlan=net['svid'], zone=zone, dhcp_client=dhcp,
                                   inbound_rules=vm['inbound_rules'], outbound_rules=vm['outbound_rules']))
        for table, name in (('Bridge', fbridge), ('Port', near), ('Port', far)):
            self.owned_ovs(table, name, sid)
        output('ovs-vsctl', '--may-exist', 'add-br', fbridge, '--', 'set', 'Bridge', fbridge, 'fail_mode=secure',
               'protocols=OpenFlow14', 'external_ids:g5_slice=' + sid)
        output('ovs-vsctl', '--may-exist', 'add-port', fbridge, tap, '--', 'set', 'Interface', tap, 'ofport_request=1',
               '--', 'set', 'Port', tap, 'external_ids:g5_slice=' + sid)
        output('ovs-vsctl', '--may-exist', 'add-port', fbridge, near, '--', 'set', 'Interface', near, 'type=patch',
               'options:peer=' + far, 'ofport_request=2', '--', 'set', 'Port', near, 'external_ids:g5_slice=' + sid)
        output('ovs-vsctl', '--may-exist', 'add-port', bridge, far, '--', 'set', 'Interface', far, 'type=patch',
               'options:peer=' + near, '--', 'set', 'Port', far, 'vlan_mode=access', 'tag=' + str(net['svid']),
               'external_ids:g5_slice=' + sid)
        ensure(output('ovs-vsctl', 'get', 'Interface', tap, 'ofport') == '1' and
               output('ovs-vsctl', 'get', 'Interface', near, 'ofport') == '2', 'Puertos del filtro mal numerados')
        output('ovs-ofctl', '-O', 'OpenFlow14', '--bundle', 'replace-flows', fbridge, '-', input=flows)
        output('ip', 'link', 'set', fbridge, 'up')

    def vm_ensure(self, sid, vm_name, **_):
        plan = self.load(sid)
        vm = next((v for v in self.local_vms(plan) if v['name'] == vm_name), None)
        ensure(vm is not None, 'VM no asignada a este worker')
        directory = self.vm_dir(sid, vm_name)
        directory.mkdir(exist_ok=True)
        token = self.vm_token(plan, vm)
        if self.process(directory, 'qemu-system', token):
            status = qmp(directory / 'qmp.sock', 'query-status')
            ensure(status['running'], 'VM existente pero detenida/pausada: revisar diagnóstico')
            return {'running': True, 'reused': True}
        for stale in ('qemu.pid', 'qmp.sock', 'serial.sock'):
            path = directory / stale
            if path.exists():
                path.unlink()
        base = self.root / 'images' / (vm['image'] + '.qcow2')
        disk = directory / 'disk.qcow2'
        with self.lock('images'):
            ensure(base.exists(), 'Imagen no transferida')
            if not disk.exists():
                tmp = directory / 'disk.part'
                if tmp.exists():
                    tmp.unlink()
                output('qemu-img', 'create', '-f', 'qcow2', '-F', 'qcow2', '-b', base, tmp, str(vm['disk_bytes']))
                os.replace(str(tmp), str(disk))
            info = json.loads(output('qemu-img', 'info', '--output=json', disk))
            ensure(info.get('full-backing-filename', info.get('backing-filename')) == str(base), 'Backing file inesperado')
            user = pwd.getpwnam(self.cfg['qemu_user'])
            os.chown(str(directory), user.pw_uid, user.pw_gid); os.chmod(str(directory), 0o750)
            os.chown(str(disk), user.pw_uid, user.pw_gid); os.chmod(str(disk), 0o600)
        seed = self.cloud_seed(plan, vm, directory) if vm.get('guest', {}).get('os') in ('ubuntu', 'alpine', 'cirros') else None
        argv = ['qemu-system-x86_64', '-name', token, '-enable-kvm', '-m', str(vm['memory_mb']),
                '-smp', str(vm['vcpus']), '-drive', 'file=%s,format=qcow2,if=virtio' % disk,
                # Entropía del host: sin ella CirrOS espera ~60 s ("crng init done") antes de iniciar servicios.
                '-object', 'rng-random,filename=/dev/urandom,id=rng0', '-device', 'virtio-rng-pci,rng=rng0',
                '-vnc', '127.0.0.1:%s' % (vm['vnc'] - 5900), '-monitor', 'none',
                '-qmp', 'unix:%s,server,nowait' % (directory / 'qmp.sock'),
                # Consola serie por socket (guest_setup/sondeos) y copia íntegra en console.log (diag_console).
                '-chardev', 'socket,id=ser0,path=%s,server,nowait,logfile=%s,logappend=on'
                % (directory / 'serial.sock', directory / 'console.log'),
                '-serial', 'chardev:ser0',
                '-daemonize', '-pidfile', str(directory / 'qemu.pid'), '-runas', self.cfg['qemu_user']]
        if seed:
            argv += ['-drive', 'file=%s,format=raw,if=ide,media=cdrom,readonly=on' % seed]
        bridge = self.names(plan)['bridge']
        with self.lock('fabric'):
            for i, nic in enumerate(vm['nics']):
                tap = self.tap(plan, vm, i)
                self.owned_ovs('Port', tap, sid)
                if run('ip', 'link', 'show', tap, optional=True)[0]:
                    output('ip', 'tuntap', 'add', 'dev', tap, 'mode', 'tap')
                    output('ip', 'link', 'set', tap, 'alias', 'g5:' + sid)
                else:
                    ensure(output('cat', '/sys/class/net/' + tap + '/ifalias') == 'g5:' + sid, 'TAP ajeno')
                net = next(x for x in plan['networks'] if x['name'] == nic['network'])
                if self.filtered(plan, vm, net):
                    self.tap_filter(sid, vm, i, tap, bridge, net)
                else:
                    output('ovs-vsctl', '--may-exist', 'add-port', bridge, tap, '--', 'set', 'Port', tap,
                           'vlan_mode=access', 'tag=' + str(nic.get('wire_vlan', self.vlan(plan, net))),
                           'external_ids:g5_slice=' + sid)
                output(*self.police(tap))
                output('ip', 'link', 'set', tap, 'mtu', str(self.cfg['guest_mtu']), 'up')
                argv += ['-netdev', 'tap,id=n%s,ifname=%s,script=no,downscript=no' % (i, tap),
                         '-device', 'e1000,netdev=n%s,mac=%s' % (i, nic['mac'])]
        output(*argv, timeout=90)
        ensure(self.process(directory, 'qemu-system', token), 'QEMU no quedó activo')
        ensure(qmp(directory / 'qmp.sock', 'query-status')['running'], 'QEMU no confirmó ejecución')
        return {'running': True, 'pid': self.process(directory, 'qemu-system', token), 'worker': self.cfg['name'], 'vm': vm_name, 'vnc': vm['vnc'], 'disk': str(disk)}

    def cloud_seed(self, plan, vm, directory):
        seed = directory / 'seed.iso'
        if seed.exists():
            return seed
        if vm.get('guest', {}).get('os') == 'cirros':
            documents = cirros_documents(plan, vm)
        else:
            documents = cloud_documents(plan, vm, self.cfg['guest_mtu'])
        staging = directory / 'seed-data'
        staging.mkdir(exist_ok=True)
        for name, value in documents.items():
            (staging / name).write_text(value)
            os.chmod(str(staging / name), 0o600)
        temp = directory / 'seed.part'
        try:
            output('genisoimage', '-quiet', '-output', temp, '-volid', 'cidata', '-joliet', '-rock',
                   *[str(staging / name) for name in sorted(documents)])
            user = pwd.getpwnam(self.cfg['qemu_user'])
            os.chown(str(temp), user.pw_uid, user.pw_gid); os.chmod(str(temp), 0o600)
            os.replace(str(temp), str(seed))
        finally:
            if temp.exists():
                temp.unlink()
            shutil.rmtree(str(staging))
        return seed

    def guest_setup(self, sid, vm_name, **_):
        plan = self.load(sid)
        vm = next((v for v in self.local_vms(plan) if v['name'] == vm_name), None)
        ensure(vm and vm.get('guest', {}).get('os') == 'cirros', 'Esta inicialización solo aplica a CirrOS')
        directory = self.vm_dir(sid, vm_name)
        pid = self.process(directory, 'qemu-system', self.vm_token(plan, vm))
        ensure(pid, 'QEMU no activo')
        marker = directory / 'guest-ready.json'
        identity = {'pid': pid, 'boot': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                    'start': Path('/proc/' + str(pid) + '/stat').read_text().split()[21]}
        if marker.exists() and json.loads(marker.read_text()) == identity:
            return {'configured': True, 'reused': True}
        lines = ['set -eu', 'sudo sysctl -w net.ipv4.ip_forward=0 >/dev/null',
                 'sudo killall udhcpc 2>/dev/null || true',
                 # CirrOS >= 0.6 usa dhcpcd (no udhcpc): si sigue vivo pelea con la IP fija (IPv4LL, RS/MLD).
                 'sudo dhcpcd -x 2>/dev/null || true', 'sudo killall dhcpcd 2>/dev/null || true',
                 # Solo usamos IPv4: sin IPv6 no hay RS/MLD automáticos en los enlaces del slice.
                 'for f in /proc/sys/net/ipv6/conf/*/disable_ipv6; do [ -e "$f" ] && echo 1 | sudo tee "$f" >/dev/null || true; done', 'sudo ip route del default 2>/dev/null || true']
        for idx, nic in enumerate(vm['nics']):
            net = next(n for n in plan['networks'] if n['name'] == nic['network'])
            name = nic.get('name', 'eth' + str(idx))
            ident(name, r'[a-z][a-z0-9-]{0,14}')
            lines += ['dev=""; for p in /sys/class/net/*; do [ "$(cat "$p/address")" != "' + nic['mac'] + '" ] || dev=${p##*/}; done',
                      'test -n "$dev"',
                      'if [ "$dev" != "' + name + '" ]; then sudo ip link set "$dev" down; sudo ip link set "$dev" name ' + name + '; fi',
                      'sudo ip addr flush dev ' + name]
            dhcp = idx == 0 and vm['internet'] and net.get('dhcp')
            if 'ip' in nic and not dhcp:  # en un enlace sin IP la interfaz queda arriba y sin dirección (Ex2 15b)
                lines += ['sudo ip addr add ' + nic['ip'] + '/' + net['cidr'].split('/')[1] + ' dev ' + name]
            lines += ['sudo ip link set ' + name + ' mtu ' + str(self.cfg['guest_mtu']) + ' up']
            if dhcp:
                lines += ['if command -v dhcpcd >/dev/null; then sudo dhcpcd -4 -w -t 30 ' + name +
                          '; else sudo udhcpc -n -i ' + name + ' -p /var/run/udhcpc-' + name + '.pid; fi']
            elif idx == 0 and vm['internet']:
                lines += ['sudo ip route replace default via ' + net['gateway'] + ' dev ' + name]
        rc, result = serial_execute(str(directory / 'serial.sock'), '\n'.join(lines),
                                    self.cfg['probe_user'], self.cfg['probe_password'],
                                    timeout=int(self.cfg.get('guest_boot_timeout', 420)))
        ensure(rc == 0, 'No se configuró CirrOS: ' + result[-2000:])
        atomic(marker, identity)
        return {'configured': True, 'pid': pid, 'interfaces': [n.get('name') for n in vm['nics']]}

    def inventory(self, **_):
        processes = []
        for proc in Path('/proc').iterdir():
            if not proc.name.isdigit():
                continue
            try:
                args = (proc / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
                exe = os.readlink(str(proc / 'exe')).split('/')[-1]
                if exe.startswith('qemu-system'):
                    processes.append({'pid': int(proc.name), 'command': args})
            except (OSError, ProcessLookupError):
                pass
        images = [str(p) for p in (self.root / 'images').glob('*') if p.is_file()]
        disks = [str(p) for p in (self.root / 'vms').glob('*/*') if p.suffix in ('.qcow2', '.iso', '.part')]
        manifests = [str(p) for p in (self.root / 'slices').glob('*.json')]
        return {'node': self.cfg['name'], 'all_qemu_processes': processes,
                'managed_base_images': images, 'managed_vm_disks': disks, 'managed_manifests': manifests,
                'managed_clean': not (processes or images or disks or manifests),
                'scope': 'QEMU de todo el host; archivos solo del directorio administrado ' + str(self.root)}

    def ipt(self, table, chain, rule, namespace=None, remove=False):
        prefix = ['ip', 'netns', 'exec', namespace] if namespace else []
        args = prefix + ['iptables', '-w', '10', '-t', table]
        exists = run(*(args + ['-C', chain] + rule), optional=True)[0] == 0
        if remove and exists:
            output(*(args + ['-D', chain] + rule))
        elif not remove and not exists:
            output(*(args + ['-I', chain, '1'] + rule))

    def vm_stop(self, sid, vm_name, **_):
        plan = self.load(sid)
        vm = next((v for v in self.local_vms(plan) if v['name'] == vm_name), None)
        ensure(vm is not None, 'VM no asignada al nodo')
        directory = self.vm_dir(sid, vm_name)
        token = self.vm_token(plan, vm)
        if self.process(directory, 'qemu-system', token):
            qmp(directory / 'qmp.sock', 'system_powerdown')
            for _ in range(50):
                if not self.process(directory, 'qemu-system', token):
                    return {'stopped': True, 'forced': False}
                time.sleep(0.2)
            self.stop_process(directory, 'qemu-system', token)
            return {'stopped': True, 'forced': True}
        return {'stopped': True, 'forced': False}

    def guest_probe(self, sid, vm_name, kind='addresses', target=None, packet_bytes=56, **_):
        ensure(self.cfg.get('guest_probes', False), 'Sondeos serie deshabilitados en este nodo')
        plan = self.load(sid)
        vm = next((v for v in self.local_vms(plan) if v['name'] == vm_name), None)
        ensure(vm is not None, 'VM no pertenece al worker')
        ensure(vm.get('guest', {}).get('os', 'cirros') == 'cirros',
               'Probe serie disponible para CirrOS; para Ubuntu utilice SSH, VNC o validate_ex1.py')
        ensure(kind in ('addresses', 'ping', 'neighbors', 'processes', 'links'), 'Sondeo no admitido')
        commands = {'addresses': 'ip -4 addr; ip -4 route', 'neighbors': 'ip neigh show',
                    'processes': 'ps', 'links': 'ip link'}  # BusyBox (CirrOS) no admite 'ip -s link'
        if kind == 'ping':
            target = str(ipaddress.IPv4Address(target))
            ensure(type(packet_bytes) is int and 16 <= packet_bytes <= 1400, 'Tamaño ICMP inválido')
            command = 'ping -c 3 -W 2 -s %s %s' % (packet_bytes, target)
        else:
            command = commands[kind]
        directory = self.vm_dir(sid, vm_name)
        ensure(self.process(directory, 'qemu-system', self.vm_token(plan, vm)), 'VM detenida')
        rc, text = serial_execute(str(directory / 'serial.sock'), command,
                                  self.cfg['probe_user'], self.cfg['probe_password'])
        return {'returncode': rc, 'stdout': text[-16000:], 'kind': kind, 'target': target}

    def firewall_plan(self, plan):
        n = self.names(plan); h = plan['id'][:10]
        subnet = ipaddress.ip_network(plan['transit'])
        hostip, wanip = str(subnet.network_address + 1), str(subnet.network_address + 2)
        ext = self.cfg['external_interface']; public = self.cfg['external_ip']
        chains = {'filter': 'G5F' + h, 'nat': 'G5N' + h}
        hooks = [('filter', 'FORWARD', ['-i', n['wan'], '-j', chains['filter']]),
                 ('filter', 'FORWARD', ['-o', n['wan'], '-j', chains['filter']]),
                 ('filter', 'INPUT', ['-i', n['wan'], '-j', 'DROP']),
                 ('filter', 'INPUT', ['-i', n['wan'], '-m', 'conntrack', '--ctstate', 'ESTABLISHED,RELATED', '-j', 'ACCEPT']),
                 ('nat', 'PREROUTING', ['-i', ext, '-d', public, '-j', chains['nat']]),
                 ('nat', 'OUTPUT', ['-d', public, '-j', chains['nat']]),
                 ('nat', 'POSTROUTING', ['-s', wanip + '/32', '-o', ext, '-m', 'comment', '--comment', 'g5:' + plan['id'], '-j', 'MASQUERADE'])]
        rules = {'filter': [], 'nat': []}
        f = rules['filter']
        f.append(['-m', 'conntrack', '--ctstate', 'INVALID', '-j', 'DROP'])
        f.append(['-i', ext, '-o', n['wan'], '-d', wanip, '-m', 'conntrack', '--ctstate', 'ESTABLISHED,RELATED', '-j', 'ACCEPT'])
        f.append(['-i', n['wan'], '-s', wanip, '-o', ext, '-m', 'conntrack', '--ctstate', 'ESTABLISHED,RELATED', '-j', 'ACCEPT'])
        for pub in plan['publications']:
            for src in pub['allowed_sources']:
                rules['nat'].append(['-s', src, '-p', pub['protocol'], '--dport', str(pub['external_port']), '-j', 'DNAT', '--to-destination', wanip + ':' + str(pub['external_port'])])
                f.append(['-i', ext, '-o', n['wan'], '-d', wanip, '-s', src, '-p', pub['protocol'], '--dport', str(pub['external_port']), '-m', 'conntrack', '--ctstate', 'NEW', '-j', 'ACCEPT'])
        for cidr in self.cfg['blocked_egress']:
            f.append(['-i', n['wan'], '-d', cidr, '-j', 'DROP'])
        if any(v['internet'] for v in plan['vms']):
            f.append(['-i', n['wan'], '-s', wanip, '-o', ext, '-j', 'ACCEPT'])
        f.append(['-j', 'DROP'])
        return hostip, wanip, chains, hooks, rules

    def gateway_data(self, sid, **_):
        """Comprueba en server4 que la interfaz de NAT sale por su enlace físico a ovs1."""
        ensure(self.cfg['role'] == 'gateway' and self.cfg.get('data_mac'), 'Falta la MAC de datos de server4')
        ext = self.cfg['external_interface']
        ensure(ext != self.cfg['management_interface'], 'La salida de las VMs no puede usar MPLink1')
        iface = json.loads(output('ip', '-j', '-d', 'link', 'show', 'dev', ext))[0]
        # La IP externa puede estar en un puerto OVS interno o en su subinterfaz VLAN Linux.
        parent = iface['link'] if iface.get('linkinfo', {}).get('info_kind') == 'vlan' else ext
        physical = mapped_interface(self.cfg['data_mac'])
        bridge = output('ovs-vsctl', 'port-to-br', physical)
        ensure(parent != self.cfg['management_interface'] and output('ovs-vsctl', 'iface-to-br', parent) == bridge
               and output('ovs-vsctl', 'get', 'Interface', parent, 'type').strip('"') == 'internal',
               'La interfaz externa de server4 debe llegar a ovs1 por su bridge de datos')
        return self.gateway(sid)

    def gateway(self, sid, **_):
        ensure(self.cfg['role'] == 'gateway', 'Nodo no es gateway')
        plan = self.load(sid); n = self.names(plan)
        ns = n['ns']; directory = self.root / 'slices' / sid
        directory.mkdir(exist_ok=True)
        namespaces = [x.split()[0] for x in output('ip', 'netns', 'list').splitlines()]
        if ns not in namespaces:
            output('ip', 'netns', 'add', ns)
        hostip, wanip, chains, hooks, rules = self.firewall_plan(plan)
        # La puerta reenvía entre su NIC externa y el namespace del slice. bootstrap lo activa, pero un servidor que
        # pasa a ser puerta después (29/11: server1) no lo tenía: el SSH publicado no llegaba a la VM.
        if not self.ip_forward():
            output('sysctl', '-w', 'net.ipv4.ip_forward=1')
        with self.lock('fabric'):
            self.ensure_veth(sid, n['wan'], 'g5u' + sid[:10], ns, 'wan0')
            output('ip', 'addr', 'replace', hostip + '/30', 'dev', n['wan'])
            output('ip', 'link', 'set', n['wan'], 'up')
            output('ip', '-n', ns, 'addr', 'replace', wanip + '/30', 'dev', 'wan0')
            output('ip', '-n', ns, 'link', 'set', 'wan0', 'up')
            output('ip', '-n', ns, 'link', 'set', 'lo', 'up')
            output('ip', '-n', ns, 'route', 'replace', 'default', 'via', hostip)
            for idx, net in enumerate(plan['networks']):
                if 'cidr' not in net:
                    continue
                port, local = 'g5g' + sid[:8] + str(idx), 'lan' + str(idx)
                self.owned_ovs('Port', port, sid)
                self.ensure_veth(sid, port, 'g5l' + sid[:8] + str(idx), ns, local)
                output('ovs-vsctl', '--may-exist', 'add-port', n['bridge'], port, '--', 'set', 'Port', port,
                       'tag=' + str(net.get('gateway_vlan', self.vlan(plan, net))), 'vlan_mode=access', 'external_ids:g5_slice=' + sid)
                output('ip', 'link', 'set', port, 'mtu', str(self.cfg['guest_mtu']), 'up')
                output('ip', '-n', ns, 'addr', 'replace', net['gateway'] + '/' + net['cidr'].split('/')[1], 'dev', local)
                output('ip', '-n', ns, 'link', 'set', local, 'mtu', str(self.cfg['guest_mtu']), 'up')
        output('ip', 'netns', 'exec', ns, 'sysctl', '-w', 'net.ipv4.ip_forward=1')
        # El namespace es exclusivo del slice. Política cerrada antes de activar publicación.
        for chain in ('INPUT', 'FORWARD'):
            output('ip', 'netns', 'exec', ns, 'iptables', '-P', chain, 'DROP')
        for table in ('filter', 'nat'):
            output('ip', 'netns', 'exec', ns, 'iptables', '-t', table, '-F')
        def add(chain, *rule, **kw):
            output('ip', 'netns', 'exec', ns, 'iptables', '-t', kw.get('table', 'filter'), '-A', chain, *rule)
        add('INPUT', '-i', 'lo', '-j', 'ACCEPT')
        add('INPUT', '-m', 'conntrack', '--ctstate', 'ESTABLISHED,RELATED', '-j', 'ACCEPT')
        add('FORWARD', '-m', 'conntrack', '--ctstate', 'INVALID', '-j', 'DROP')
        add('FORWARD', '-m', 'conntrack', '--ctstate', 'ESTABLISHED,RELATED', '-j', 'ACCEPT')
        for idx, net in enumerate(plan['networks']):
            if 'cidr' not in net:
                continue
            local = 'lan' + str(idx)
            add('INPUT', '-i', local, '-p', 'icmp', '-j', 'ACCEPT')
            if net['dhcp']:
                add('INPUT', '-i', local, '-p', 'udp', '--dport', '67', '-j', 'ACCEPT')
            for vm in plan['vms']:
                nic = vm['nics'][0]
                if nic['network'] == net['name'] and vm['internet']:
                    add('FORWARD', '-i', local, '-s', nic['ip'], '-o', 'wan0', '-j', 'ACCEPT')
                    add('POSTROUTING', '-s', nic['ip'], '-o', 'wan0', '-j', 'MASQUERADE', table='nat')
        for pub in plan['publications']:
            vm = next(v for v in plan['vms'] if v['name'] == pub['vm'])
            nic = vm['nics'][0]
            idx = next(i for i, net in enumerate(plan['networks']) if net['name'] == nic['network'])
            for src in pub['allowed_sources']:
                add('PREROUTING', '-i', 'wan0', '-s', src, '-p', pub['protocol'], '--dport', str(pub['external_port']),
                    '-j', 'DNAT', '--to-destination', nic['ip'] + ':' + str(pub['guest_port']), table='nat')
                add('FORWARD', '-i', 'wan0', '-o', 'lan' + str(idx), '-s', src, '-d', nic['ip'], '-p', pub['protocol'],
                    '--dport', str(pub['guest_port']), '-j', 'ACCEPT')
        with self.lock('firewall'):
            for table, chain in chains.items():
                if run('iptables', '-w', '10', '-t', table, '-S', chain, optional=True)[0]:
                    output('iptables', '-w', '10', '-t', table, '-N', chain)
                # COMMIT atómico de la cadena exclusiva; --noflush conserva el firewall ajeno.
                lines = ['*' + table, ':' + chain + ' - [0:0]', '-F ' + chain]
                lines += ['-A ' + chain + ' ' + ' '.join(shlex.quote(x) for x in rule) for rule in rules[table]]
                lines += ['COMMIT', '']
                output('iptables-restore', '--noflush', '-w', '10', input='\n'.join(lines))
            for table, chain, rule in hooks:
                self.ipt(table, chain, rule)
        conf = directory / 'dnsmasq.conf'
        lines = ['port=0', 'bind-interfaces', 'dhcp-authoritative', 'dhcp-ignore=tag:!known', 'user=root',
                 'pid-file=' + str(directory / 'dnsmasq.pid'),
                 'dhcp-leasefile=' + str(directory / 'leases'), 'log-facility=' + str(directory / 'dnsmasq.log')]
        active = False
        for idx, net in enumerate(plan['networks']):
            online = [vm for vm in plan['vms'] if vm['internet'] and vm['nics'][0]['network'] == net['name']]
            if not net['dhcp'] or not online:
                continue
            active = True
            subnet = ipaddress.ip_network(net['cidr'])
            lines += ['interface=lan' + str(idx),
                      'dhcp-range=set:n%s,%s,static,%s,12h' % (idx, subnet.network_address, subnet.netmask),
                      'dhcp-option=tag:n%s,3,%s' % (idx, net['gateway']),
                      'dhcp-option=tag:n%s,6,%s' % (idx, self.cfg['dns_server']),
                      'dhcp-option=tag:n%s,26,%s' % (idx, self.cfg['guest_mtu'])]
            for vm in online:
                nic = vm['nics'][0]
                lines.append('dhcp-host=%s,%s,%s,12h' % (nic['mac'], nic['ip'], vm['name']))
        self.stop_process(directory, 'dnsmasq', '--conf-file=' + str(conf))
        if active:
            conf.write_text('\n'.join(lines) + '\n')
            output('dnsmasq', '--test', '--conf-file=' + str(conf))
            output('ip', 'netns', 'exec', ns, 'dnsmasq', '--conf-file=' + str(conf))
        return {'namespace': ns, 'dhcp': active, 'external_ip': self.cfg['external_ip']}

    def ensure_veth(self, sid, host, peer, namespace, local):
        """Completar también un par creado antes de un corte, sin duplicarlo."""
        ledger = self.root / 'slices' / sid / ('link-' + host + '.json')
        exists = not run('ip', 'link', 'show', host, optional=True)[0]
        if not ledger.exists():
            ensure(not exists, 'veth preexistente sin registro de propiedad: ' + host)
            atomic(ledger, {'host': host, 'peer': peer, 'namespace': namespace, 'local': local})
        if not exists:
            output('ip', 'link', 'add', host, 'type', 'veth', 'peer', 'name', peer)
        alias = output('cat', '/sys/class/net/' + host + '/ifalias')
        ensure(alias in ('', 'g5:' + sid), 'veth pertenece a otro slice')
        output('ip', 'link', 'set', host, 'alias', 'g5:' + sid)
        if not run('ip', 'link', 'show', peer, optional=True)[0]:
            output('ip', 'link', 'set', peer, 'netns', namespace)
        if not run('ip', '-n', namespace, 'link', 'show', peer, optional=True)[0]:
            output('ip', '-n', namespace, 'link', 'set', peer, 'name', local)
        output('ip', '-n', namespace, 'link', 'show', local)

    # ------------------------------------------------------------------ diagnóstico del transporte (R2-D-07)
    DIAG_PORT = 'g5diag'
    DIAG_NET = ipaddress.ip_network('172.31.96.0/24')

    def diag_datapath(self, mode='listen', svid=4000, cvid=None, index=1, peer=None, hold=40, **_):
        """Prueba el transporte entre nodos sin un slice: puerto interno temporal en el bridge de datos con
        la MISMA encapsulación que un slice (S-VLAN 802.1ad y, opcional, C-VLAN 802.1q dentro).
        mode=listen: responde durante `hold` s; mode=ping: hace ping a `peer`. Siempre retira lo creado."""
        ensure(self.cfg['role'] in ('worker', 'gateway'), 'Diagnóstico solo en workers o gateway')
        ensure(mode in ('listen', 'ping'), 'Modo de diagnóstico inválido')
        tag(svid)
        ensure(4000 <= svid <= 4094, 'S-VLAN de diagnóstico fuera de 4000-4094 (no usar el rango de los slices)')
        if cvid is not None:
            tag(cvid)
        ensure(type(index) is int and 1 <= index <= 254, 'Índice de diagnóstico inválido')
        ensure(type(hold) is int and 5 <= hold <= 120, 'Duración de diagnóstico fuera de 5-120 s')
        if mode == 'ping':
            ensure(isinstance(peer, str), 'Indique peer')
            ensure(ipaddress.IPv4Address(peer) in self.DIAG_NET, 'peer fuera de ' + str(self.DIAG_NET))
        bridge, port = self.cfg['bridge'], self.DIAG_PORT
        iface = port + '.' + str(cvid) if cvid is not None else port
        address = str(self.DIAG_NET.network_address + index) + '/' + str(self.DIAG_NET.prefixlen)
        settings = ['vlan_mode=dot1q-tunnel', 'tag=' + str(svid), 'other_config:qinq-ethtype=802.1ad']
        if cvid is not None:
            settings.append('cvlans=' + str(cvid))
        with self.lock('diag'):
            run('ovs-vsctl', '--if-exists', 'del-port', bridge, port, optional=True)
            try:
                output('ovs-vsctl', 'add-port', bridge, port, '--', 'set', 'Interface', port, 'type=internal',
                       '--', 'set', 'Port', port, *settings)
                output('ip', 'link', 'set', port, 'up')
                if cvid is not None:
                    output('ip', 'link', 'add', 'link', port, 'name', iface, 'type', 'vlan', 'id', str(cvid))
                output('ip', 'addr', 'add', address, 'dev', iface)
                output('ip', 'link', 'set', iface, 'up')
                result = {'node': self.cfg['name'], 'mode': mode, 'svid': svid, 'cvid': cvid, 'address': address}
                if mode == 'ping':
                    rc, text = run('ping', '-c', '3', '-W', '2', peer, optional=True, timeout=30)
                    result.update(peer=peer, returncode=rc, stdout=text[-2000:])
                else:
                    time.sleep(hold)
                return result
            finally:
                if cvid is not None:
                    run('ip', 'link', 'del', iface, optional=True)
                run('ovs-vsctl', '--if-exists', 'del-port', bridge, port, optional=True)

    def diag_ovs(self, **_):
        """Solo lectura: bridges/puertos OVS y tabla MAC de cada bridge del nodo."""
        ensure(self.cfg['role'] in ('worker', 'gateway'), 'Diagnóstico solo en workers o gateway')
        text = output('ovs-vsctl', 'show')
        fdb = {}
        for bridge in output('ovs-vsctl', 'list-br').split():
            fdb[bridge] = run('ovs-appctl', 'fdb/show', bridge, optional=True)[1][-4000:]
        return {'node': self.cfg['name'], 'show': text[-12000:], 'fdb': fdb}

    def diag_console(self, sid, vm_name, lines=300, **_):
        """Solo lectura: últimas líneas de la consola serie de una VM local (arranque, login, errores del invitado)."""
        ensure(type(lines) is int and 1 <= lines <= 2000, 'Cantidad de líneas fuera de 1-2000')
        plan = self.load(sid)
        ensure(any(v['name'] == vm_name for v in self.local_vms(plan)), 'VM no pertenece al worker')
        path = self.vm_dir(sid, vm_name) / 'console.log'
        ensure(path.exists(), 'Sin registro de consola (VM creada con un agente anterior)')
        size = path.stat().st_size
        with path.open('rb') as f:
            f.seek(max(0, size - 256 * 1024))
            text = f.read().decode(errors='replace').replace('\r', '')
        text = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', text)
        return {'node': self.cfg['name'], 'vm': vm_name, 'bytes': size, 'modified': path.stat().st_mtime,
                'now': time.time(), 'stdout': '\n'.join(text.splitlines()[-lines:])}

    def diag_capture(self, seconds=10, count=20, **_):
        """Captura tramas VLAN en los puertos de datos (con -e para ver las etiquetas). Filtro fijo."""
        ensure(self.cfg['role'] in ('worker', 'gateway'), 'Captura solo en workers o gateway')
        ensure(type(seconds) is int and 1 <= seconds <= 60, 'Duración fuera de 1-60 s')
        ensure(type(count) is int and 1 <= count <= 200, 'Cantidad fuera de 1-200')
        lines = []
        for iface in self.cfg['data_ports']:
            _, text = run('timeout', str(seconds), 'tcpdump', '-l', '-i', iface, '-nn', '-e', '-c', str(count), 'vlan',
                          optional=True, timeout=seconds + 10)
            lines.extend(iface + ' ' + line for line in text.splitlines() if line.strip())
        return {'node': self.cfg['name'], 'stdout': '\n'.join(lines[-400:])}

    @staticmethod
    def filtered(plan, vm, net):
        """802.1Q: la NIC pasa por su bridge de reglas. Las NIC de enlace sin IP de una VM que puede conmutar no
        (dos o más enlaces sin IP, o la marca ovs_bridge): reenvía tráfico ajeno y las reglas son de las VMs de los
        extremos, como el puerto sin port security en OpenStack (Ex2 paso 15.b: OVS armado a mano)."""
        if plan.get('transport') != 'dot1q' or 'inbound_rules' not in vm:
            return False
        if 'cidr' in net:
            return True
        l2 = {n['name'] for n in plan['networks'] if 'cidr' not in n}
        return not (vm.get('ovs_bridge') or sum(nic['network'] in l2 for nic in vm['nics']) >= 2)

    def tap_attached(self, tap, ports):
        """El TAP está en el bridge del slice, o (802.1Q con reglas) en su bridge de filtro unido por patch."""
        if tap in ports:
            return True
        fbridge, _, far = self.filter_names(tap)
        return far in ports and tap in output('ovs-vsctl', 'list-ports', fbridge, optional=True).splitlines()

    def inspect(self, sid, **_):
        plan = self.load(sid, allow_deleted=True); n = self.names(plan)
        result = {'node': self.cfg['name'], 'vms': {}, 'time': time.time()}
        result['bridge_present'] = run('ovs-vsctl', 'br-exists', n['bridge'], optional=True)[0] == 0
        result['ports'] = output('ovs-vsctl', 'list-ports', n['bridge'], optional=True).splitlines()
        for vm in self.local_vms(plan):
            directory = self.vm_dir(sid, vm['name'])
            alive = self.process(directory, 'qemu-system', self.vm_token(plan, vm))
            record = {'pid': alive, 'running': False, 'worker': self.cfg['name'], 'vm': vm['name'],
                      'qemu_name': self.vm_token(plan, vm), 'disk_path': str(directory / 'disk.qcow2'),
                      'nics': [dict(nic, tap=self.tap(plan, vm, i)) for i, nic in enumerate(vm['nics'])]}
            disk = directory / 'disk.qcow2'
            if disk.exists():
                info = json.loads(output('qemu-img', 'info', '--force-share', '--output=json', disk))
                record['disk'] = {key: info.get(key) for key in ('format', 'virtual-size', 'actual-size', 'full-backing-filename')}
            if alive:
                record.update(qmp(directory / 'qmp.sock', 'query-status'))
                stat = Path('/proc/' + str(alive) + '/stat').read_text().split()
                record['cpu_seconds'] = (int(stat[13]) + int(stat[14])) / os.sysconf('SC_CLK_TCK')
                record['rss_mb'] = int(stat[23]) * os.sysconf('SC_PAGE_SIZE') / 1024**2
            result['vms'][vm['name']] = record
        if self.cfg['role'] == 'gateway':
            result['namespace_present'] = n['ns'] in [x.split()[0] for x in output('ip', 'netns', 'list').splitlines()]
            result['firewall'] = output('ip', 'netns', 'exec', n['ns'], 'iptables', '-S', optional=True) if result['namespace_present'] else ''
            lease = self.root / 'slices' / sid / 'leases'
            result['dhcp_leases'] = lease.read_text() if lease.exists() else ''
            online_networks = {v['nics'][0]['network'] for v in plan['vms'] if v['internet']}
            if any(net['dhcp'] and net['name'] in online_networks for net in plan['networks']):
                directory = self.root / 'slices' / sid
                result['dhcp_running'] = bool(self.process(directory, 'dnsmasq', '--conf-file=' + str(directory / 'dnsmasq.conf')))
            else:
                result['dhcp_running'] = None
        result['ok'] = result['bridge_present'] and all(v['running'] for v in result['vms'].values())
        expected_taps = [self.tap(plan, vm, i) for vm in self.local_vms(plan) for i in range(len(vm['nics']))]
        result['ok'] = result['ok'] and all(self.tap_attached(t, result['ports']) for t in expected_taps)
        if self.cfg['role'] == 'gateway':
            result['ok'] = result['ok'] and result['namespace_present'] and result['dhcp_running'] is not False
        return result

    def qinq_capture(self, **_):
        ensure(self.cfg['role'] == 'switch', 'Capturar QinQ en OFS')
        # Una captura por puerto fisico: con "-i any" (Linux cooked) el kernel retira las etiquetas y no se ven los VID.
        procs = {}
        for iface in self.cfg['data_ports']:
            procs[iface] = subprocess.Popen(['timeout', '20', 'tcpdump', '-l', '-i', iface, '-nn', '-e', '-c', '6', 'vlan'],
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        lines, errors, codes = [], [], []
        for iface, proc in procs.items():
            stdout, stderr = proc.communicate()
            codes.append(proc.returncode)
            lines.extend(iface + ' ' + line for line in stdout.splitlines() if line.strip())
            errors.append(iface + ': ' + stderr.strip())
        return {'stdout': '\n'.join(lines), 'stderr': '\n'.join(errors),
                'returncode': 0 if 0 in codes else 124}

    def delete(self, sid, **_):
        path = self.manifest_path(sid)
        atomic(self.root / 'tombstones' / (sid + '.json'), {'deleting_at': time.time()})
        if self.cfg['role'] == 'worker':   # alias de MAC de una VM switch (caso D en Linux) y VLAN retiradas del uplink
            self.mac_unalias(sid)
            self.vlan_unscope(sid)
        if not path.exists():
            self.fabric_delete(sid)
            # Reintento tras corte entre retirar manifiesto y GC: mantener bases usadas.
            gc = self.cache_gc(all_unused=True) if self.cfg.get('gc_on_delete', True) else {'removed': []}
            return {'deleted': True, 'cache': gc}
        plan = self.load(sid, allow_deleted=True); n = self.names(plan)
        # No se liberan reservas ni se borra el manifiesto ante cualquier fallo.
        for vm in self.local_vms(plan):
            directory = self.vm_dir(sid, vm['name'])
            self.stop_process(directory, 'qemu-system', self.vm_token(plan, vm))
            for idx in range(len(vm['nics'])):
                tap = self.tap(plan, vm, idx)
                self.owned_ovs('Port', tap, sid)
                output('ovs-vsctl', '--if-exists', 'del-port', tap)
                fbridge, _, far = self.filter_names(tap)
                if run('ovs-vsctl', 'br-exists', fbridge, optional=True)[0] == 0:
                    self.owned_ovs('Bridge', fbridge, sid)
                    output('ovs-vsctl', '--if-exists', 'del-port', far, '--', '--if-exists', 'del-br', fbridge)
                with self.lock('fabric'):
                    zone = self.filter_zone(tap, release=True)
                if zone:
                    run('ovs-appctl', 'dpctl/flush-conntrack', 'zone=%d' % zone, optional=True)
                if not run('ip', 'link', 'show', tap, optional=True)[0]:
                    ensure(output('cat', '/sys/class/net/' + tap + '/ifalias') == 'g5:' + sid, 'TAP ajeno')
                    output('ip', 'link', 'del', tap)
            with self.lock('images'):
                if directory.exists():
                    shutil.rmtree(str(directory))
        if self.cfg['role'] == 'gateway':
            directory = self.root / 'slices' / sid
            self.stop_process(directory, 'dnsmasq', '--conf-file=' + str(directory / 'dnsmasq.conf'))
            _, _, chains, hooks, _ = self.firewall_plan(plan)
            with self.lock('firewall'):
                for table, chain, rule in hooks:
                    self.ipt(table, chain, rule, remove=True)
                for table, chain in chains.items():
                    if not run('iptables', '-w', '10', '-t', table, '-S', chain, optional=True)[0]:
                        output('iptables', '-w', '10', '-t', table, '-F', chain)
                        output('iptables', '-w', '10', '-t', table, '-X', chain)
            if n['ns'] in [x.split()[0] for x in output('ip', 'netns', 'list').splitlines()]:
                ensure(not output('ip', 'netns', 'pids', n['ns']), 'Quedan procesos en el namespace')
                output('ip', 'netns', 'del', n['ns'])
            for iface in [n['wan']] + ['g5g' + sid[:8] + str(i) for i in range(len(plan['networks']))]:
                if not run('ip', 'link', 'show', iface, optional=True)[0]:
                    ensure(output('cat', '/sys/class/net/' + iface + '/ifalias') == 'g5:' + sid, 'veth ajeno')
                    output('ip', 'link', 'del', iface)
            if directory.exists():
                shutil.rmtree(str(directory))
        with self.lock('fabric'):
            providers = [n['provider']] + [self.link_names(plan, i)[1] for i in range(len(plan['networks']))]
            for provider in providers:
                self.owned_ovs('Port', provider, sid)
            self.owned_ovs('Bridge', n['bridge'], sid)
            for provider in providers:
                output('ovs-vsctl', '--if-exists', 'del-port', self.cfg['bridge'], provider)
            output('ovs-vsctl', '--if-exists', 'del-br', n['bridge'])
        self.fabric_delete(sid)
        with self.lock('reservations'), self.lock('images'):
            path.unlink()
            gc = self._gc(all_unused=True, candidates={v['image'] for v in self.local_vms(plan)}) if self.cfg.get('gc_on_delete', True) else {'removed': []}
        return {'deleted': True, 'cache': gc}


def main():
    ensure(os.geteuid() == 0, 'El agente requiere root mediante el wrapper autorizado')
    os.umask(0o022)
    cfg = json.loads(Path('/etc/g5-cluster/node.json').read_text())
    ensure(socket.gethostname().split('.')[0].lower() == cfg['name'].lower(), 'Hostname no coincide con el inventario')
    a = Agent(cfg)
    line = sys.stdin.buffer.readline(2 * 1024 * 1024 + 1)
    ensure(len(line) <= 2 * 1024 * 1024, 'Petición demasiado grande')
    request = json.loads(line.decode())
    action = request.pop('action')
    actions = ('doctor', 'bootstrap', 'prepare', 'image_status', 'image_receive', 'cache_gc',
               'circuit_plan', 'circuit_connect', 'circuit_connect_filtered', 'circuit_disconnect', 'restore_filters', 'vlan_scope', 'vlan_unscope', 'mac_alias', 'mac_unalias', 'edge_publish', 'edge_unpublish', 'fabric_add', 'fabric_delete', 'network', 'gateway', 'gateway_data', 'vm_ensure', 'vm_stop', 'guest_setup', 'guest_probe', 'inventory', 'qinq_capture', 'inspect', 'delete',
               'diag_datapath', 'diag_capture', 'diag_ovs', 'diag_console', 'metrics')
    ensure(action in actions, 'Acción no admitida')
    if action == 'image_receive':
        request['stream'] = sys.stdin.buffer
    sid = request.get('sid') or request.get('plan', {}).get('id')
    if sid:
        ident(sid, r'[0-9a-f]{32}')
    # Los diagnósticos son de solo lectura: no esperan al candado del slice (que guest_setup retiene minutos).
    with a.lock('slice-' + sid if sid and not action.startswith('diag_') else 'action-' + action):
        result = getattr(a, action)(**request)
    print(json.dumps({'ok': True, 'result': result}))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}))
        sys.exit(1)
