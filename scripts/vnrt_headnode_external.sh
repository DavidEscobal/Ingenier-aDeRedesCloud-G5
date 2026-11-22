#!/bin/bash
set -euo pipefail
export LC_ALL=C
prepare_external_vlan902() {
python3 - "$1" <<'PY'
import sys
from pathlib import Path
import yaml
p = Path(sys.argv[1])
doc = yaml.safe_load(p.read_text())
vlans = doc['network']['vlans']
v = vlans.pop('ens3.901')
if v != {'link':'ens3', 'id':901, 'dhcp4':False, 'dhcp6':False, 'link-local':[]} or 'ens3.902' in vlans:
    sys.exit('Unexpected VLAN definition; inspect before swapping.')
vlans['ens3.902'] = dict(v, id=902)
p.write_text(yaml.safe_dump(doc, default_flow_style=False))
PY
}
[[ ${BASH_SOURCE[0]} == "$0" ]] || return 0
[[ $EUID == 0 && $(hostname -s) == headnode ]] || { echo 'Run as root on headnode'; exit 1; }
live=/etc/netplan/config.yaml
old=ens3.901
new=ens3.902
bridge=br-provider
ovs() { ovs-vsctl --timeout=12 "$@"; }
check() {
    local port=$1 vid=${1##*.}
    [[ $(ovs list-ports "$bridge" | sort) == "$(printf '%s\n' "$port" phy-br-provider | sort)" ]] &&
    [[ $(ovs port-to-br "$port") == "$bridge" && $(ovs get Interface "$port" ofport) =~ ^[1-9][0-9]*$ ]] &&
    [[ $(cat "/sys/class/net/$port/iflink") == "$(cat /sys/class/net/ens3/ifindex)" ]] &&
    ip -d link show dev "$port" | grep -Eq "vlan protocol 802.1Q id $vid " &&
    ip -o -4 addr show dev "$bridge" | grep -Fq '10.60.10.1/24' &&
    systemctl is-active --quiet neutron-openvswitch-agent
}
if [[ ${1:-} == status ]]; then
    check "$new" && { echo 'VLAN 902 carrier verified'; exit 0; }
    echo 'VLAN 902 carrier check failed'; exit 1
fi
if [[ ${1:-} == restore ]]; then
    stage=$2
    [[ $stage == /root/g5-headnode-902-* && $(stat -c '%u %a' "$stage") == '0 700' ]]
    if cmp -s "$stage/candidate$live" "$live"; then cp -p "$stage/before.yaml" "$live"; fi
    cmp "$stage/before.yaml" "$live"
    if [[ ! -e /sys/class/net/$old ]]; then ip link add link ens3 name "$old" type vlan id 901; fi
    ip link set dev "$old" up
    ovs --if-exists del-port "$bridge" "$new" -- --may-exist add-port "$bridge" "$old" -- set Interface "$old" ofport_request="$(cat "$stage/old-ofport")"
    for i in {1..10}; do [[ $(ovs get Interface "$old" ofport) == "$(cat "$stage/old-ofport")" ]] && break; sleep 1; done
    [[ $(ovs get Interface "$old" ofport) == "$(cat "$stage/old-ofport")" ]]
    ovs clear Interface "$old" ofport_request
    if [[ -e /sys/class/net/$new ]]; then ip link del "$new"; fi
    netplan generate
    check "$old"
    echo 'RESTORED VLAN 901'
    exit
fi
[[ ${1:-} == cutover ]] || { echo 'Use cutover or status'; exit 1; }
exec 9>/run/lock/g5-openstack-uplink.lock
flock -n 9
check "$old"
[[ -f $live && ! -L $live ]]
[[ ! -e /sys/class/net/$new && $(ovs get Interface phy-br-provider options:peer | tr -d '"') == int-br-provider ]]
[[ $(ovs get Port "$old" vlan_mode) == '[]' && $(ovs get Port "$old" trunks) == '[]' && $(ovs get Port "$old" tag) == '[]' && $(ovs get Port "$old" external_ids) == '{}' ]]
[[ $(ovs get Interface "$old" ofport_request) == '[]' ]]
oldport=$(ovs get Interface "$old" ofport)
umask 077
stage=$(mktemp -d /root/g5-headnode-902-XXXXXXXX)
echo "Backup: $stage"
printf '%s\n' "$oldport" > "$stage/old-ofport"
install -m 700 "$0" "$stage/pilot.sh"
cp -p "$live" "$stage/before.yaml"
ovs show > "$stage/ovs-before.txt"
for dir in etc/netplan lib/netplan run/netplan; do
    if [[ -d /$dir ]]; then mkdir -p "$stage/candidate/$dir"; cp -a "/$dir/." "$stage/candidate/$dir/"; fi
done
prepare_external_vlan902 "$stage/candidate$live"
netplan generate --root-dir "$stage/candidate"
cmp "$live" "$stage/before.yaml"
unit=g5-headnode-902-$(date +%s)
systemd-run --on-active=10min --unit="$unit" /bin/bash "$stage/pilot.sh" restore "$stage"
systemctl is-active --quiet "$unit.timer"
echo "Manual rollback: systemctl start $unit.service"
rollback() {
    rc=$?
    if ((rc)); then systemctl start "$unit.service" && systemctl stop "$unit.timer"; fi
}
trap rollback EXIT
trap 'exit 1' HUP INT TERM
ip link add link ens3 name "$new" type vlan id 902
ip link set "$new" up
ovs del-port "$bridge" "$old" -- add-port "$bridge" "$new" -- set Interface "$new" ofport_request="$oldport"
for i in {1..10}; do if check "$new"; then break; fi; sleep 1; done
check "$new"
[[ $(ovs get Interface "$new" ofport) == "$oldport" ]]
echo 'READY: check the VLAN 902 capture, DHCP port and agent heartbeat now.'
echo 'Type KEEP within 300 seconds. Any other reply restores 901.'
read -rt 300 answer </dev/tty
[[ $answer == KEEP ]]
check "$new"
cmp "$live" "$stage/before.yaml"
install -m 600 "$stage/candidate$live" "$live"
netplan generate
systemctl stop "$unit.timer"
trap - EXIT HUP INT TERM
echo "KEPT VLAN 902. Original Netplan: $stage/before.yaml"
