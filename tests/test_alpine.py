"""Alpine cloud (cloud-init) como imagen liviana, sugerida por el profesor (01/12): Linux y OpenStack."""
import base64
import json
import unittest
from pathlib import Path

from g5.agent import cloud_documents
from g5.drivers.linux import validate_spec
from g5.drivers.linux_adapter import adapt
from g5.guest import cloud_config, is_alpine, is_ubuntu, user_data

ROOT = Path(__file__).resolve().parents[1]
GUEST = {'username': 'alumno', 'password_hash': '$6$testsalt$' + 'a' * 86, 'ssh_authorized_keys': []}


class AlpineTests(unittest.TestCase):
    def test_image_names(self):
        self.assertTrue(is_alpine('alpine-3.22-cloudinit'))
        self.assertFalse(is_ubuntu('alpine-3.22-cloudinit'))
        self.assertFalse(is_alpine('focal-server-cloudimg-amd64'))

    def test_openstack_config_uses_sh_wheel_doas_and_ip_commands_instead_of_netplan(self):
        text = cloud_config(GUEST, 'vm4', ('fa:16:3e:00:00:01', 1400, '10.60.10.1', '8.8.8.8'), ['fa:16:3e:00:00:02'],
                            internet=True, alpine=True)
        data = json.loads(text.split('\n', 1)[1])
        user = data['users'][0]
        self.assertEqual((user['shell'], user['groups']), ('/bin/sh', ['wheel']))
        self.assertNotIn('sudo', user)
        files = {f['path']: f['content'] for f in data['write_files']}
        self.assertEqual(files['/etc/doas.d/20-g5.conf'], 'permit nopass alumno\n')
        self.assertIn('exec doas', files['/usr/local/bin/sudo'])
        script = data['bootcmd'][0][2]
        self.assertEqual(data['bootcmd'], data['runcmd'])
        self.assertIn('ip link set dev $n mtu 1400', script)
        self.assertIn('ip route replace default via 10.60.10.1 dev $n', script)
        self.assertIn('fa:16:3e:00:00:02" ] && ip -4 addr flush', script)
        self.assertIn("grep -q '^nameserver' /etc/resolv.conf 2>/dev/null || echo 'nameserver 8.8.8.8' > /etc/resolv.conf", script)
        self.assertNotIn('netplan', text)
        self.assertNotIn('packages', data)                                 # OVS se instala a mano (paso 15.b)
        # Ubuntu no cambia
        ubuntu = cloud_config(GUEST, 'vm4', ('fa:16:3e:00:00:01', 1400, '10.60.10.1'), internet=True)
        self.assertIn('netplan', ubuntu)
        self.assertIn('"/bin/bash"', ubuntu)
        self.assertTrue(base64.b64decode(user_data(GUEST, 'vm4', alpine=True)).startswith(b'#cloud-config'))

    def test_linux_adapter_driver_and_agent_accept_alpine(self):
        cfg = json.loads((ROOT / 'config/cluster.example.json').read_text())
        spec = {'name': 'alp', 'provider': 'linux', 'guest': GUEST,
                'networks': [{'name': 'l1', 'dhcp': False}],
                'vms': [{'name': 'a', 'image': 'alpine-3.22-cloudinit', 'vcpus': 1, 'memory_mb': 512, 'disk_gb': 1,
                         'internet': True, 'nics': [{'network': 'l1'}]}]}
        out = adapt(spec, ['server1', 'server2'], lambda name: 'a' * 64)
        self.assertEqual(out['vms'][0]['guest']['os'], 'alpine')
        validate_spec(out, cfg)
        vm = dict(out['vms'][0], nics=[dict(n, mac='02:00:00:00:00:0%d' % i) for i, n in enumerate(out['vms'][0]['nics'])])
        plan = {'id': 'f' * 32, 'networks': [dict(n, gateway='10.200.1.1') for n in out['networks']],
                'publications': []}
        docs = cloud_documents(plan, vm, 1450)
        data = json.loads(docs['user-data'].split('\n', 1)[1])
        self.assertEqual(data['users'][0]['shell'], '/bin/sh')
        self.assertNotIn('sudo', data['users'][0])
        self.assertIn(['rc-service', 'sshd', 'start'], data['runcmd'])
        self.assertNotIn('systemctl', docs['user-data'])
        self.assertIn('/etc/doas.d/20-g5.conf', docs['user-data'])
        self.assertTrue(json.loads(docs['network-config'])['ethernets']['inet0']['dhcp4'])


if __name__ == '__main__':
    unittest.main()
