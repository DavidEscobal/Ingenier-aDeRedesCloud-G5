import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compose = ['docker', 'compose', '-f', 'deploy/compose.yaml', '--profile', 'platform']
endpoint = '[10.20.11.245]:5825'
fingerprint = 'YB2vKJjPR6vFjZGf2NJpBYYtDdODuyPGN81nZ3WQICc'

def checked_key(fields):
    if len(fields) != 2 or fields[0] != 'ssh-ed25519':
        sys.exit('Expected an ED25519 host key for ovs2.')
    digest = hashlib.sha256(base64.b64decode(fields[1], validate=True)).digest()
    if base64.b64encode(digest).decode().rstrip('=') != fingerprint:
        sys.exit('The SSH key differs from the VNRT console fingerprint.')
    return ' '.join(fields)

def write_fragment(path):
    from plan_fase2_fabric import plan
    cfg = plan('openstack', 700, 16, (2000, 2099), ('g5ext', 2100), 902)['central_fabric']['openstack']
    # The deployed management IP is on ens3. The VNRT link map alone does not identify its MAC.
    cfg.update(management_mac='fa:16:3e:77:6f:fb', host='10.20.11.245', ssh_port=5825)
    raw = (json.dumps(cfg, indent=2) + '\n').encode()
    if hashlib.sha256(raw).hexdigest() != fragment_hash:
        sys.exit('Generated fragment differs from the deployed layout.')
    with Path(path).open('xb') as output:
        output.write(raw)

fragment_hash = '2ddf563f30a5375b7d7d28c95e7d35cf73d6f076316e053afc98a941f80090f1'


def expected_changes():
    workers = {v: 'ens' + str(5 + (v - 700) // 16) for v in range(700, 748)}
    workers[902] = 'ens4'
    changes = [dict(create_bridge='g5-l2')]
    for port in ('ens4', 'ens5', 'ens6', 'ens7', 'ens8', 'ens9', 'ovs2'):
        changes.append(dict(port=port, add=[], remove=sorted(v for v, p in workers.items() if p != port)))
    for v in workers:
        changes.append(dict(create_port='g5t%d' % v, bridge='ovs2', tag=v))
        changes.append(dict(create_port='g5ext' if v == 902 else 'g5c%d' % v,
                            bridge='g5-l2', tag=2100 if v == 902 else v))
    return changes

def main(mode, image=None):
    if mode not in ('plan', 'activate-switch'):
        sys.exit('Choose plan or activate-switch.')
    fragment = Path(__file__).with_name('ovs2-app-fragment.json').read_bytes()
    if hashlib.sha256(fragment).hexdigest() != fragment_hash:
        sys.exit('Unexpected inventory fragment.')
    cid = subprocess.check_output(compose + ['ps', '-q', 'platform-manager'], universal_newlines=True).strip()
    mounts = json.loads(subprocess.check_output(['docker', 'inspect', '--format', '{{json .Mounts}}', cid]))
    paths = {m['Destination']: Path(m['Source']) for m in mounts if m['Type'] == 'bind'}
    source = paths['/run/g5/cluster.json']
    hosts = paths['/home/appuser/.ssh'] / 'known_hosts'
    os.umask(0o077)
    stage = Path(tempfile.mkdtemp(prefix='g5-ovs2-app-', dir=str(Path.home())))
    live = source.read_bytes()
    (stage / 'cluster.before.json').write_bytes(live)
    cfg = json.loads(live)
    switch = json.loads(fragment)
    fabrics = cfg.setdefault('central_fabric', {})
    if fabrics.get('openstack') not in (None, {}, switch):
        sys.exit('An existing OpenStack inventory differs from this candidate.')
    fabrics['openstack'] = switch
    candidate = json.dumps(cfg, indent=2) + '\n'
    (stage / 'cluster.candidate.json').write_text(candidate)
    print('Private inventory stage:', stage, flush=True)
    if not hosts.is_file():
        sys.exit('Locate the existing service known_hosts before adding the pin.')
    lookup = subprocess.run(['ssh-keygen', '-F', endpoint, '-f', str(hosts)], stdout=subprocess.PIPE, universal_newlines=True)
    if lookup.returncode == 1 and not lookup.stdout:
        key = checked_key(os.environ.get('G5_OVS2_HOST_PUB', '').split())
        (stage / 'known_hosts.before').write_bytes(hosts.read_bytes())
        with hosts.open('a') as stream:
            stream.write('\n' + endpoint + ' ' + key + '\n')
    else:
        lookup.check_returncode()
        matches = [line.split()[1:3] for line in lookup.stdout.splitlines() if line and not line.startswith('#')]
        if len(matches) != 1:
            sys.exit('Existing switch pin differs or is ambiguous; inspect it before proceeding.')

        checked_key(matches[0])

    probe = """
import json, sys
from g5.backend import SSHBackend
cfg, expected, mode = json.load(sys.stdin)
backend = SSHBackend(cfg)
doctor = backend.call('ovs2', 'doctor')
if doctor.get('node') != 'ovs2' or not doctor.get('ok'):
    sys.exit('Unexpected switch doctor response: ' + str(doctor))
def changes():
    plan = backend.call('ovs2', 'circuit_plan')
    if not plan.get('ok'):
        sys.exit('Circuit plan failed')
    return sorted(json.dumps(c, sort_keys=True) for c in plan['changes'])
actual = changes()
if not actual:
    print('No OVSDB changes proposed; check the existing switch state before app promotion.')
    sys.exit(0)
if actual != sorted(json.dumps(c, sort_keys=True) for c in expected):
    sys.exit('Plan differs from the reviewed VLAN and port mapping. No bootstrap was requested.')
print('PLAN OK: ovs2, 48 compute circuits, headnode VLAN 902, 98 patch ports.', flush=True)
if mode == 'activate-switch':
    result = backend.call('ovs2', 'bootstrap')
    if not result.get('ok') or changes():
        sys.exit('Bootstrap verification incomplete. Inspect ovs2 before proceeding.')
    print('OVS2 ACTIVE: bootstrap passed and the follow-up plan is empty.')
"""
    command = compose + ['exec', '-T', 'platform-manager']
    if image:
        # Run the candidate with the service network and SSH config only.
        command = ['docker', 'run', '--rm', '-i', '--read-only',
                   '--network', 'container:' + cid,
                   '--mount', 'type=bind,src=' + str(hosts.parent) + ',dst=/home/appuser/.ssh,readonly',
                   '--entrypoint', 'python', image]
    else:
        command.append('python')
    subprocess.run(command + ['-c', probe],
                   input=json.dumps([cfg, expected_changes(), mode]).encode(), check=True)

if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'write-fragment':
        write_fragment(sys.argv[2])
    else:
        main(*sys.argv[1:])
