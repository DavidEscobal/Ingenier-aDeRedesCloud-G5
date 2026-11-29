"""Instaladores del agente G5 para los servidores Linux (server1-4), cuando el operador instala con su sudo.

Genera un directorio por nodo con agent.py, traffic_rules.py, node.json (sección common + la del nodo, igual que
`g5.manage install-agents`) e install.sh. No instala paquetes ni toca la red: solo reemplaza el agente, su
configuración y la regla sudo del wrapper.

Uso (en el servidor app, con el código desplegado y su cluster.json):
    python3 scripts/linux_agent_bundle.py RUTA/cluster.json DESTINO
Luego, en cada servidor: sudo bash install.sh
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

INSTALL = r'''set -eu
here=$(dirname "$0")
test "$(hostname -s | tr A-Z a-z)" = "@NAME@"
python3 -c "import ast,sys; ast.parse(open('$here/agent.py').read())"
if test "@ROLE@" = worker; then
    id g5qemu >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin g5qemu
fi
install -d -m 0755 -o root -g root /opt/g5-cluster /etc/g5-cluster
test -f /etc/g5-cluster/node.json && cp -p /etc/g5-cluster/node.json /etc/g5-cluster/node.json.bak-$(date +%Y%m%d%H%M%S)
install -m 0644 -o root -g root "$here/traffic_rules.py" /opt/g5-cluster/traffic_rules.py
install -m 0644 -o root -g root "$here/agent.py" /opt/g5-cluster/agent.py
install -m 0600 -o root -g root "$here/node.json" /etc/g5-cluster/node.json
printf '#!/bin/sh\nexec /usr/bin/python3 -I /opt/g5-cluster/agent.py\n' > "$here/g5-cluster-agent"
install -m 0755 -o root -g root "$here/g5-cluster-agent" /usr/local/sbin/g5-cluster-agent
printf '%s\n' 'ubuntu ALL=(root) NOPASSWD: /usr/local/sbin/g5-cluster-agent ""' > "$here/sudoers"
visudo -cf "$here/sudoers"
install -m 0440 -o root -g root "$here/sudoers" /etc/sudoers.d/g5-cluster-agent
echo '{"action":"doctor"}' | /usr/local/sbin/g5-cluster-agent
echo; echo "@NAME@: agente G5 instalado"
'''


OVS1 = r'''set -eu
here=$(dirname "$0")
test "$(hostname -s | tr A-Z a-z)" = "ovs1"
python3 -c "import ast,sys; ast.parse(open('$here/agent.py').read())"
install -d -m 0755 -o root -g root /opt/g5-cluster /etc/g5-cluster
install -m 0644 -o root -g root "$here/traffic_rules.py" /opt/g5-cluster/traffic_rules.py
install -m 0644 -o root -g root "$here/agent.py" /opt/g5-cluster/agent.py
install -m 0600 -o root -g root "$here/node.json" /etc/g5-cluster/node.json
printf '#!/bin/sh\nexec /usr/bin/python3 -I /opt/g5-cluster/agent.py\n' > "$here/g5-cluster-agent"
install -m 0755 -o root -g root "$here/g5-cluster-agent" /usr/local/sbin/g5-cluster-agent
printf '%s\n' 'ubuntu ALL=(root) NOPASSWD: /usr/local/sbin/g5-cluster-agent ""' > "$here/sudoers"
visudo -cf "$here/sudoers"
install -m 0440 -o root -g root "$here/sudoers" /etc/sudoers.d/g5-cluster-agent
# El platform-manager llega por el gateway (10.20.11.245:5815, SNAT 172.31.255.5) y solo puede ejecutar el agente.
auth=/home/ubuntu/.ssh/authorized_keys
install -d -m 0700 -o ubuntu -g ubuntu /home/ubuntu/.ssh
touch "$auth" && chown ubuntu:ubuntu "$auth" && chmod 600 "$auth"
key=$(cut -d' ' -f1,2 "$here/platform.pub")
if ! grep -qF "$key" "$auth"; then
    cp -p "$auth" "$auth.bak-antes-g5"
    printf 'restrict,command="sudo -n /usr/local/sbin/g5-cluster-agent",from="172.31.255.5" %s g5-platform-ovs1\n' "$key" >> "$auth"
fi
echo '{"action":"vlan_unscope","sid":"00000000000000000000000000000000"}' | /usr/local/sbin/g5-cluster-agent
echo; echo "ovs1: agente G5 instalado (solo limita VLAN por puerto)"
echo "Huella de la llave de host (para fijarla en g5-app):"; ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
'''

# ovs1: puerto hacia cada servidor y puertos que no son de VMs (config/fase2-links.json, MAC de cada enlace)
OVS1_PORTS = {'server1': 'ens4', 'server2': 'ens5', 'server3': 'ens6', 'server4': 'ens7', 'mplink1': 'ens8', 'gateway': 'ens9'}


def ovs1_bundle(dest, platform_key):
    key = Path(platform_key).read_text().split()
    assert key[0] == 'ssh-ed25519' and len(key) >= 2, 'Llave pública ed25519 requerida'
    d = Path(dest) / 'ovs1'
    d.mkdir(parents=True, exist_ok=True)
    for f in ('agent.py', 'traffic_rules.py'):
        (d / f).write_bytes((ROOT / 'g5' / f).read_bytes())
    node = {'name': 'ovs1', 'role': 'switch', 'host': '172.31.255.6', 'bridge': 'ovs1', 'management_interface': 'ovs1',
            'data_ports': sorted(OVS1_PORTS.values()), 'scope_ports': OVS1_PORTS, 'state_dir': '/var/lib/g5-cluster'}
    (d / 'node.json').write_text(json.dumps(node, indent=2) + '\n', newline='\n')
    (d / 'platform.pub').write_text(' '.join(key[:2]) + '\n', newline='\n')
    (d / 'install.sh').write_text(OVS1, newline='\n')   # LF aunque se genere en Windows
    print(d)


def main(config_path, dest):
    if config_path == '--ovs1':        # python3 scripts/linux_agent_bundle.py --ovs1 DESTINO LLAVE.pub
        return ovs1_bundle(dest, sys.argv[3])
    config = json.loads(Path(config_path).read_text())
    nodes = dict(config['workers'])
    nodes[config['gateway']['name']] = config['gateway']
    for name, node in sorted(nodes.items()):
        d = Path(dest) / name
        d.mkdir(parents=True, exist_ok=True)
        for f in ('agent.py', 'traffic_rules.py'):
            (d / f).write_bytes((ROOT / 'g5' / f).read_bytes())
        (d / 'node.json').write_text(json.dumps(dict(config['common'], **node), indent=2) + '\n')
        (d / 'install.sh').write_text(INSTALL.replace('@NAME@', name).replace('@ROLE@', node['role']))
        print(d)


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
