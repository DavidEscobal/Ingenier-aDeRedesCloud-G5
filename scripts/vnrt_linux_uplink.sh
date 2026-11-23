#!/usr/bin/env bash
# Run from the VNRT console of one Linux host at a time.
set -eu -o pipefail
die() { echo "STOP: $*" >&2; exit 1; }
node=$(hostname -s)
case "$node" in
  server2) data=a2:51:a2; mgmt=7c:ec:64 ;;
  server3) data=cc:a6:f6; mgmt=66:9f:d2 ;;
  server4) data=d8:d5:ea; mgmt=41:aa:ad
    [[ ${1:-} == --gateway-base-only ]] || die 'server4 also handles NAT. Read the gateway instructions first.'
    namespaces=$(ip netns list)
    [[ -z $namespaces ]] || die 'Network namespaces exist on the gateway. Review their dependencies before cutover.' ;;
  *) die "Unexpected host $node" ;;
esac
[[ $EUID == 0 ]] || die 'Run with sudo bash.'
addr=192.168.201.${node#server}
gw=192.168.201.10
live=/etc/netplan/config.yaml
backup=${G5_UPLINK_BACKUP:?Set G5_UPLINK_BACKUP to this host-specific validated root-owned backup}
[[ $backup == /root/g5-before-fabric-"$node"-* && $(realpath "$backup") == "$backup" &&
   $(stat -c '%u %a' "$backup") == '0 700' ]] || die 'Invalid host backup directory.'
original=$backup/netplan/config.yaml
shopt -s nullglob
candidates=("$backup"/candidate-*/etc/netplan/config.yaml)
[[ ${#candidates[@]} == 1 ]] || die 'Expected exactly one staged candidate in the backup directory.'
candidate=${candidates[0]}
cmp "$original" "$live" || die 'Live Netplan differs from the backup.'
python3 - "$original" "$candidate" <<'PY'
import pathlib, re, sys
old, new = [pathlib.Path(s).read_text() for s in sys.argv[1:]]
pattern = r"(?m)^([ \t]*)(ens[34])(?=:[ \t]*(?:#.*)?$)"
names = [name for _, name in re.findall(pattern, old)]
swap = {"ens3": "ens4", "ens4": "ens3"}
if sorted(names) != ["ens3", "ens4"] or re.sub(pattern, lambda m: m[1] + swap[m[2]], old) != new:
    sys.exit("Candidate must change only the ens3 and ens4 definition names.")
PY
[[ $(cat /sys/class/net/ens3/address) == fa:16:3e:"$data" ]] || die 'Unexpected ens3 MAC.'
[[ $(cat /sys/class/net/ens4/address) == fa:16:3e:"$mgmt" ]] || die 'Unexpected ens4 MAC.'
[[ $(ovs-vsctl list-ports br-int) == ens4 ]] || die 'Unexpected bridge membership.'
for column in tag trunks; do
  [[ $(ovs-vsctl get Port ens4 "$column") == '[]' ]] || die "Custom OVS $column on ens4."
done
raw_mode=$(ovs-vsctl get Port ens4 vlan_mode)
case "$raw_mode" in
  '[]') mode=default ;;
  trunk|'"trunk"') mode=trunk ;;
  *) die "Unsupported OVS vlan_mode on ens4: $raw_mode" ;;
esac
echo "Preserving ens4 VLAN mode: $mode"
ip -o -4 addr show dev ens3 | grep -F "$addr/24"
ip -4 route show default | grep -F "via $gw dev ens3"
unit=g5-uplink-$node-$(date +%s)
rollback=$(mktemp "$backup/restore-uplink-XXXXXXXX")
cat > "$rollback" <<'RESTORE'
#!/bin/bash
set -eu
ovs-vsctl --timeout=10 --if-exists del-port br-int ens3
cp -p "$1" /etc/netplan/config.yaml
if ip -o -4 addr show dev ens4 | grep -Fq "$2/24"; then
  ip addr del "$2/24" dev ens4
fi
netplan apply
if [[ $3 == trunk ]]; then
  ovs-vsctl --timeout=10 --may-exist add-port br-int ens4 -- set Port ens4 vlan_mode=trunk
else
  ovs-vsctl --timeout=10 --may-exist add-port br-int ens4 -- clear Port ens4 vlan_mode
fi
ip link set ens4 up
ip -br -4 addr
ip -4 route show default
ovs-vsctl list-ports br-int
RESTORE
systemd-run --unit="$unit" --on-active=10min /bin/bash "$rollback" "$original" "$addr" "$mode"
systemctl is-active --quiet "$unit.timer" || die 'Rollback timer is not active.'
revert_on_exit() {
  rc=$?
  if ((rc != 0)); then
    echo "Restoring $node. See journalctl -u $unit.service"
    systemctl start "$unit.service" && systemctl stop "$unit.timer"
  fi
}
trap revert_on_exit EXIT
ovs-vsctl --timeout=10 del-port br-int ens4
install -m 600 "$candidate" "$live"
netplan apply
for attempt in {1..20}; do
  if ip -o -4 addr show dev ens4 | grep -Fq "$addr/24" &&
     ip -4 route show default | grep -Fq "via $gw dev ens4"; then break; fi
  sleep 1
done
ip -o -4 addr show dev ens4 | grep -F "$addr/24"
ip -4 route show default | grep -F "via $gw dev ens4"
[[ -z $(ip -o addr show dev ens3 scope global) ]] || die 'A global address remains on ens3.'
ping -I ens4 -c 3 -W 2 "$gw"
[[ -z $(ovs-vsctl list-ports br-int) ]] || die 'Bridge membership changed during cutover.'
if [[ $mode == trunk ]]; then
  ovs-vsctl --timeout=10 add-port br-int ens3 -- set Port ens3 vlan_mode=trunk
else
  ovs-vsctl --timeout=10 add-port br-int ens3
fi
ip link set ens3 up
[[ $(ovs-vsctl list-ports br-int) == ens3 ]] || die 'Unexpected final bridge membership.'
echo "Run these two commands on gateway, one per line:"
echo "ping -c 3 -W 2 $addr"
echo "ip neigh show to $addr dev ens4"
echo "Expected neighbour MAC: fa:16:3e:$mgmt"
echo "Type KEEP within 180 seconds if both checks pass. Any other answer restores $node."
read -r -t 180 decision </dev/tty
[[ $decision == KEEP ]] || die 'Rollback selected.'
ping -I ens4 -c 1 -W 2 "$gw"
[[ $(ovs-vsctl list-ports br-int) == ens3 ]] || die 'Unexpected bridge membership.'
systemctl stop "$unit.timer"
trap - EXIT
echo "KEPT $node: $addr on ens4, br-int uplink ens3."
