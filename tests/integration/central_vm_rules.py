"""Prueba con OVS del kernel, ejecutada en una VM de CI desechable con un solo compute simulado."""
import os
import subprocess
import tempfile
import unittest
import uuid

from g5.agent import Agent, output


class OneCompute(unittest.TestCase):
    wires = (701, 702)
    switch_nics = ()

    def setUp(self):
        # El workflow usa una VM vacía. Nunca reutilizar bridges/VID del laboratorio.
        self.assertEqual(os.geteuid(), 0)
        self.assertEqual(output('ovs-vsctl', 'list-br'), '', 'Esta prueba requiere una VM dedicada con OVS vacío')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.slots = [dict(vlan=v, port='g5c%d' % v, uplink='r5-trunk', host='worker1') for v in self.wires]
        self.agent = Agent(dict(name='ovs2', role='switch', bridge='r5-central', circuits=self.slots,
                                segment_range=[501, 510], state_dir=self.tmp.name))
        for br in ('r5-compute', 'r5-wire'):
            output('ovs-vsctl', 'add-br', br)
            self.addCleanup(output, 'ovs-vsctl', '--if-exists', 'del-br', br)
        output('ip', 'link', 'add', 'r5-up', 'type', 'veth', 'peer', 'name', 'r5-trunk')
        self.addCleanup(output, 'ip', 'link', 'del', 'r5-up')
        for name, bridge in (('r5-up', 'r5-compute'), ('r5-trunk', 'r5-wire')):
            output('ovs-vsctl', 'add-port', bridge, name, '--', 'set', 'Port', name, 'trunks=' + ','.join(map(str, self.wires)))
            output('ip', 'link', 'set', name, 'up')
        for n, slot in enumerate(self.slots, 1):
            ns, tap = 'r5-vm%d' % n, 'r5-tap%d' % n
            if n in self.switch_nics:
                guest_nic = 'r5-guest%d' % n
                output('ip', 'link', 'add', tap, 'type', 'veth', 'peer', 'name', guest_nic)
                self.addCleanup(output, 'ip', 'link', 'del', tap)
                output('ip', 'link', 'set', guest_nic, 'up')
            else:
                output('ip', 'netns', 'add', ns)
                self.addCleanup(output, 'ip', 'netns', 'del', ns)
                output('ip', 'link', 'add', tap, 'type', 'veth', 'peer', 'name', 'eth0', 'netns', ns)
                output('ip', '-n', ns, 'link', 'set', 'eth0', 'up')
                output('ip', '-n', ns, 'addr', 'add', '192.0.2.%d/24' % n, 'dev', 'eth0')
            output('ovs-vsctl', 'add-port', 'r5-compute', tap, 'tag=%d' % slot['vlan'])
            output('ip', 'link', 'set', tap, 'up')
        cmds, _ = self.agent.circuit_setup()
        output('ovs-vsctl', *cmds)
        self.addCleanup(output, 'ovs-vsctl', '--if-exists', 'del-br', 'r5-central')

    def ping(self, src, dst):
        p = subprocess.run(['ip', 'netns', 'exec', 'r5-vm%d' % src, 'ping', '-c', '2', '-W', '1',
                            '192.0.2.%d' % dst], capture_output=True, text=True)
        self.assertIn(p.returncode, (0, 1), p.stderr)
        return p.returncode == 0


class SwitchTrafficTest(OneCompute):
    def test_same_compute_stateful_rules_replay_and_wire_reuse(self):
        sid = uuid.uuid4().hex
        attachments = [dict(host=s['host'], vlan=s['vlan'], port=s['port'], segment=501, dhcp_client=False,
                            inbound_rules=[], outbound_rules=[]) for s in self.slots]
        attachments[0]['outbound_rules'] = [dict(cidr='192.0.2.2/32', protocol='icmp')]
        attachments[1]['inbound_rules'] = [dict(cidr='192.0.2.1/32', protocol='icmp')]
        self.agent.circuit_connect_filtered(sid, attachments)
        self.addCleanup(self.agent.circuit_disconnect, sid)
        self.assertTrue(self.ping(1, 2), 'Falta la respuesta con salida de VM2 cerrada')
        self.assertFalse(self.ping(2, 1), 'VM2 inició una conexión sin regla')
        self.assertEqual(self.agent.circuit_setup()[0], [], 'El inventario debe admitir circuitos activos')
        output('ovs-ofctl', '-O', 'OpenFlow14', 'del-flows', 'g5f701')
        self.assertFalse(self.ping(1, 2), 'El circuito debe cerrarse si se pierden los flujos')
        self.agent.restore_filters()
        self.assertTrue(self.ping(1, 2))
        self.agent.circuit_disconnect(sid)
        self.assertFalse(self.ping(1, 2))
        attachments[1]['inbound_rules'] = []
        sid2 = uuid.uuid4().hex
        self.agent.circuit_connect_filtered(sid2, attachments)
        self.addCleanup(self.agent.circuit_disconnect, sid2)
        self.assertFalse(self.ping(1, 2), 'La VLAN reutilizada debe aplicar la política nueva')


class GuestSwitchTest(OneCompute):
    wires = range(701, 707)
    switch_nics = (2, 4, 6)

    def test_manual_guest_switch_learns_third_party_macs(self):
        # Tres enlaces punto a punto. Un bridge independiente representa el OVS dentro de VM4.
        sid = uuid.uuid4().hex
        acl = [dict(cidr='192.0.2.0/24', protocol='icmp')]
        attachments = [dict(host=s['host'], vlan=s['vlan'], port=s['port'], segment=501+i//2,
                            dhcp_client=False, inbound_rules=acl, outbound_rules=acl) for i, s in enumerate(self.slots)]
        self.agent.circuit_connect_filtered(sid, attachments)
        self.addCleanup(self.agent.circuit_disconnect, sid)
        self.assertFalse(self.ping(1, 5))
        output('ovs-vsctl', 'add-br', 'r5-guest')
        self.addCleanup(output, 'ovs-vsctl', '--if-exists', 'del-br', 'r5-guest')
        for n in self.switch_nics:
            nic = 'r5-guest%d' % n
            self.assertFalse(output('ip', '-o', '-4', 'addr', 'show', 'dev', nic))
            output('ovs-vsctl', 'add-port', 'r5-guest', nic)
        capture = subprocess.Popen(['ip', 'netns', 'exec', 'r5-vm3', 'timeout', '-s', 'INT', '7',
                                    'tcpdump', '-ln', '-i', 'eth0', 'arp or icmp'],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertTrue(any('listening on' in line for line in capture.stderr), 'tcpdump no abrió la interfaz')
            output('ip', '-n', 'r5-vm1', 'neigh', 'flush', 'dev', 'eth0')
            self.assertTrue(self.ping(1, 5), 'El puente debe reenviar las MAC de VM1 y VM5')
            frames, _ = capture.communicate(timeout=12)
            self.assertIn('who-has 192.0.2.5', frames)
            self.assertNotIn('echo request', frames)
        finally:
            capture.kill()
            capture.communicate()


if __name__ == '__main__':
    unittest.main()
