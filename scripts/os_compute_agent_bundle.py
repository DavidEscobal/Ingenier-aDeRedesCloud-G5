"""Instaladores del agente G5 para limitar broadcasts en OpenStack (EX2-R5-I-06).

Genera un directorio por nodo con agent.py, traffic_rules.py e install.sh:
- worker1..3 (rol compute): instala el agente, su node.json y la regla sudo del wrapper. Solo ajusta la lista de
  VLAN del uplink de datos (ens3 en br-vlan); Neutron sigue administrando los bridges.
- ovs2: reemplaza solo agent.py y traffic_rules.py; conserva su node.json y su sudoers.
- gateway (rol edge, solo con --edge): reenvío de puertos hacia VMs publicadas por SSH (EX2-R5-I-05). Agrega solo
  cadenas iptables propias G5EDGE*; no toca la VPN, las rutas ni las reglas existentes. El platform-manager entra
  con una llave propia que solo puede ejecutar el agente (command= forzado, desde g5-app).

Uso: python scripts/os_compute_agent_bundle.py DESTINO                    (workers y ovs2)
     python scripts/os_compute_agent_bundle.py DESTINO --edge LLAVE.pub   (solo el gateway)
(el operador ejecuta luego `sudo bash install.sh` en cada nodo).
"""
import json
import subprocess
import sys
from pathlib import Path

# MAC de la NIC de datos de cada worker hacia ovs2 (config/fase2-links.json, enlaces 7-9).
COMPUTES = {'worker1': 'fa:16:3e:ac:75:6e', 'worker2': 'fa:16:3e:bc:b0:71', 'worker3': 'fa:16:3e:6a:6c:15'}
# Puerta del grupo (hostname gateway): IP visible desde la VPN, puertos propios y rangos de VMs del grupo.
EDGE = {'name': 'gateway', 'role': 'edge', 'host': '10.20.11.245', 'public_ip': '10.20.11.245',
        'port_range': [2200, 2299], 'state_dir': '/var/lib/g5-cluster',
        # VMs de OpenStack (10.60.10.x) y la puerta de los slices Linux en server1 (su external_ip; guion Ex2 paso 2:
        # server1 cabecera, server2-4 alojan VMs)
        'targets': ['10.60.9.0/24', '10.60.10.0/24', '192.168.201.1/32']}

COMMON = r'''set -eu
here=$(dirname "$0")
test "$(hostname -s | tr A-Z a-z)" = "$1"
python3 -c "import ast,sys; ast.parse(open('$here/agent.py').read())"
install -d -m 0755 -o root -g root /opt/g5-cluster /etc/g5-cluster
install -m 0644 -o root -g root "$here/traffic_rules.py" /opt/g5-cluster/traffic_rules.py
install -m 0644 -o root -g root "$here/agent.py" /opt/g5-cluster/agent.py
'''

COMPUTE = COMMON + r'''install -m 0600 -o root -g root "$here/node.json" /etc/g5-cluster/node.json
printf '#!/bin/sh\nexec /usr/bin/python3 -I /opt/g5-cluster/agent.py\n' > "$here/g5-cluster-agent"
install -m 0755 -o root -g root "$here/g5-cluster-agent" /usr/local/sbin/g5-cluster-agent
printf '%s\n' 'ubuntu ALL=(root) NOPASSWD: /usr/local/sbin/g5-cluster-agent ""' > "$here/sudoers"
visudo -cf "$here/sudoers"
install -m 0440 -o root -g root "$here/sudoers" /etc/sudoers.d/g5-cluster-agent
echo '{"action":"doctor"}' | /usr/local/sbin/g5-cluster-agent
echo; echo "$1: agente G5 instalado"
'''

# La llave del platform-manager para la puerta solo ejecuta el agente, y solo desde g5-app (10.20.11.248).
EDGE_KEY = r'''auth=/home/ubuntu/.ssh/authorized_keys
key=$(cut -d' ' -f1,2 "$here/edge.pub")
if ! grep -qF "$key" "$auth"; then
    cp -p "$auth" "$auth.bak-antes-edge"
    printf 'restrict,command="sudo -n /usr/local/sbin/g5-cluster-agent",from="10.20.11.248" %s g5-platform-edge\n' "$key" >> "$auth"
fi
'''

SWITCH = COMMON + r'''echo '{"action":"doctor"}' | /usr/local/sbin/g5-cluster-agent
echo; echo "$1: agente G5 actualizado"
'''


def head(path):
    return subprocess.run(['git', 'show', 'HEAD:' + path], check=True, capture_output=True).stdout


def main(dest, edge_key=None):
    dest = Path(dest)
    for name in ['gateway'] if edge_key else list(COMPUTES) + ['ovs2']:
        d = dest / name
        d.mkdir(parents=True, exist_ok=True)
        (d / 'agent.py').write_bytes(head('g5/agent.py'))
        (d / 'traffic_rules.py').write_bytes(head('g5/traffic_rules.py'))
        if name in COMPUTES:
            node = {'name': name, 'role': 'compute', 'host': '10.20.11.245', 'bridge': 'br-vlan',
                    'data_mac': COMPUTES[name], 'management_interface': 'ens4', 'state_dir': '/var/lib/g5-cluster'}
            (d / 'node.json').write_text(json.dumps(node, indent=2) + '\n', newline='\n')
        script = COMPUTE if name in COMPUTES else SWITCH
        if name == 'gateway':
            key = Path(edge_key).read_text().split()
            assert key[0] == 'ssh-ed25519' and len(key) >= 2, 'Llave pública ed25519 requerida'
            (d / 'edge.pub').write_text(' '.join(key[:2]) + '\n', newline='\n')
            (d / 'node.json').write_text(json.dumps(EDGE, indent=2) + '\n', newline='\n')
            doctor = 'echo \'{"action":"doctor"}\''
            script = COMPUTE.replace(doctor, EDGE_KEY + doctor)
        script = script.replace('"$1"', '"' + name + '"').replace('$1', name)
        (d / 'install.sh').write_text(script, newline='\n')
        print(d)


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[3] if sys.argv[2:3] == ['--edge'] else None)
