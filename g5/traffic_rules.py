"""Política IPv4 de una NIC en el switch central. Compatible con el Python 3.6 del agente."""
import ipaddress


def validate_rules(vm):
    for field in ('inbound_rules', 'outbound_rules'):
        rules = vm.get(field)
        if not isinstance(rules, list) or len(rules) > 32:
            raise ValueError(field + ': se requiere una lista de hasta 32 reglas')
        for rule in rules:
            if not isinstance(rule, dict) or set(rule) - {'protocol', 'cidr', 'port_min', 'port_max'}:
                raise ValueError('Campos de regla inválidos')
            protocol = rule.get('protocol')
            if protocol not in ('all', 'tcp', 'udp', 'icmp') or not isinstance(rule.get('cidr'), str):
                raise ValueError('Se requiere un protocolo y una red IPv4')
            ipaddress.IPv4Network(rule['cidr'])
            if 'port_min' in rule or 'port_max' in rule:
                low, high = rule.get('port_min'), rule.get('port_max')
                if protocol not in ('tcp', 'udp') or type(low) != int or type(high) != int or not 1 <= low <= high <= 65535:
                    raise ValueError('Rango de puertos inválido')


def port_matches(rule):
    if 'port_min' not in rule:
        return ['']
    # OpenFlow representa un rango mediante prefijos binarios del puerto de 16 bits.
    first, last = (ipaddress.IPv4Address(rule[key]) for key in ('port_min', 'port_max'))
    return [',%s_dst=0x%x/0x%x' % (rule['protocol'], int(block.network_address), int(block.netmask) & 65535)
            for block in ipaddress.summarize_address_range(first, last)]


def circuit_flows(attachment):
    """Bridge exclusivo de dos puertos: 1 mira al compute y 2 al segmento lógico."""
    validate_rules(attachment)
    wire = attachment['vlan']
    if type(wire) != int or not 1 <= wire <= 4094 or type(attachment.get('dhcp_client')) != bool:
        raise ValueError('Circuito de seguridad inválido')
    # En el OVS central la zona sale del VID de transporte; en un worker (802.1Q, filtro por TAP) se asigna aparte.
    zone = attachment.get('zone', 32768 + wire)
    if type(zone) != int or not 1 <= zone <= 65535:
        raise ValueError('Zona conntrack inválida')
    flows = {'table=0,priority=0 actions=drop', 'table=1,priority=0 actions=drop',
             'table=0,priority=400,vlan_tci=0x1000/0x1000 actions=drop'}
    for port, field, address in ((1, 'outbound_rules', 'nw_dst'), (2, 'inbound_rules', 'nw_src')):
        output = 'output:%d' % (3 - port)
        src, dst = (68, 67) if port == 1 else (67, 68)
        for sport, dport in ((67, 68), (68, 67)):
            allowed = attachment['dhcp_client'] and (sport, dport) == (src, dst)
            flows.add('table=0,priority=300,in_port=%d,udp,tp_src=%d,tp_dst=%d actions=%s' %
                      (port, sport, dport, output if allowed else 'drop'))
        flows.add('table=0,priority=200,in_port=%d,arp actions=%s' % (port, output))
        flows.add('table=0,priority=100,in_port=%d,ip actions=ct_clear,ct(table=1,zone=%d)' % (port, zone))
        for state in ('est', 'rel'):
            flows.add('table=1,priority=200,in_port=%d,ip,ct_state=+trk+%s-inv actions=ct_clear,%s' %
                      (port, state, output))
        for rule in attachment[field]:
            proto = 'ip' if rule['protocol'] == 'all' else rule['protocol']
            cidr = ipaddress.IPv4Network(rule['cidr'])
            remote = ',%s=%s' % (address, cidr) if cidr.prefixlen else ''
            for match in port_matches(rule):
                flows.add('table=1,priority=100,in_port=%d,%s%s%s,ct_state=+trk+new-inv actions=ct(commit,zone=%d),ct_clear,%s' %
                          (port, proto, remote, match, zone, output))
    return '\n'.join(sorted(flows)) + '\n'
