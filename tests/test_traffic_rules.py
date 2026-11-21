import unittest

from g5.traffic_rules import circuit_flows, port_matches, validate_rules


class TrafficRulesTests(unittest.TestCase):
    def test_allow_lists_match_direction_and_keep_the_return_path(self):
        acl = dict(vlan=701, dhcp_client=False, outbound_rules=[], inbound_rules=[
            dict(protocol='tcp', cidr='192.0.2.8/32', port_min=22, port_max=22)])
        flows = circuit_flows(acl)
        new = [line for line in flows.splitlines() if 'ct_state=+trk+new' in line]
        self.assertEqual(len(new), 1)
        self.assertIn('in_port=2,tcp,nw_src=192.0.2.8/32,tcp_dst=0x16/0xffff', new[0])
        self.assertIn('ct(commit,zone=33469)', new[0])
        self.assertIn('in_port=1,ip,ct_state=+trk+est-inv actions=ct_clear,output:2', flows)
        self.assertIn('in_port=2,arp actions=output:1', flows)
        self.assertIn('in_port=2,udp,tp_src=67,tp_dst=68 actions=drop', flows)
        self.assertIn('in_port=2,udp,tp_src=67,tp_dst=68 actions=output:1', circuit_flows(dict(acl, dhcp_client=True)))

    def test_masked_port_ranges_cover_exactly_the_allowed_ports(self):
        for lo, hi in ((22, 22), (1023, 1041), (1, 65535)):
            matches = port_matches(dict(protocol='udp', port_min=lo, port_max=hi))
            masks = [tuple(int(n, 16) for n in m.split('=')[1].split('/')) for m in matches]
            for port in {0, lo-1, lo, (lo+hi)//2, hi, min(hi+1, 65535), 65535}:
                self.assertEqual(any(port & mask == base for base, mask in masks), lo <= port <= hi)

    def test_api_and_agent_reject_malformed_policies(self):
        for rule in ({'protocol': 'ip', 'cidr': '0.0.0.0/0'}, {'protocol': 'icmp', 'cidr': '::/0'},
                     {'protocol': 'tcp', 'cidr': '10.0.0.0/8', 'port_min': 2, 'port_max': 1},
                     {'protocol': 'tcp', 'cidr': '10.0.0.0/8', 'port_min': False, 'port_max': 1}):
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                validate_rules(dict(inbound_rules=[rule], outbound_rules=[]))
