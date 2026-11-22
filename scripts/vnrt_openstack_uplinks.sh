#!/usr/bin/env bash
# Run stage or cutover from one VNRT console; headnode modes use an authenticated admin shell.
set -eu -o pipefail
die() { echo "STOP: $*" >&2; exit 1; }
ovs() { ovs-vsctl --timeout=10 "$@"; }
heartbeat() {
    openstack network agent show "$1" -f json | python3 -c '
import json, sys
a = json.load(sys.stdin)
if a.get("host") != sys.argv[1] or str(a.get("alive")).lower() not in ("true", ":-)", "up"):
    sys.exit("OVS agent is not alive on " + sys.argv[1])
for field in ("last_heartbeat_at", "heartbeat_timestamp"):
    value = a.get(field)
    if value and value != "None":
        print(value)
        break
else:
    sys.exit("No heartbeat timestamp in the agent response.")
' "$2"
}
headnode_mode() {
    [[ $(hostname -s) == headnode ]] || die 'Use the authenticated headnode console.'
    if [[ $1 == headnode-check ]]; then
        local target=${2:-worker1} agent_id
        case "$target" in worker[123]|headnode) ;; *) die 'Unknown OpenStack host.' ;; esac
        agent_id=$(openstack network agent list --host "$target" -f json -c ID -c 'Agent Type' |
            python3 -c 'import json,sys; print("\n".join(a["ID"] for a in json.load(sys.stdin) if a["Agent Type"] == "Open vSwitch agent"))')
        [[ $agent_id =~ ^[a-fA-F0-9-]{36}$ ]] || die 'Expected a single OVS agent.'
        local before after
        before=$(heartbeat "$agent_id" "$target")
        for attempt in {1..15}; do
            sleep 3
            after=$(heartbeat "$agent_id" "$target")
            if [[ $after > "$before" ]]; then
                echo "$target OVS agent alive; heartbeat advanced from $before to $after"
                return
            fi
        done
        die "$target heartbeat did not advance during the observation."
    fi
    # Stage only. The original file and the running neutron-server stay untouched.
    python3 - <<'PY'
import configparser
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

def osc(*args):
    return subprocess.check_output(['openstack'] + list(args), universal_newlines=True)

if 'network-segment-range' in osc('extension', 'list', '--network', '-f', 'value', '-c', 'Alias').splitlines():
    raise SystemExit('The range API is active; recheck effective pool ownership before proceeding.')
cfg = Path('/etc/neutron/plugins/ml2/ml2_conf.ini')
original = cfg.read_text()
parser = configparser.RawConfigParser(strict=False)
parser.read_string(original)
pool = parser.get('ml2_type_vlan', 'network_vlan_ranges').strip()
new = 'physnet1:11:699,physnet1:748:900'
if pool not in ('physnet1:11:900', new):
    raise SystemExit('Unexpected ML2 pool: ' + pool)
for net_id in osc('network', 'list', '-f', 'value', '-c', 'ID').splitlines():
    net = json.loads(osc('network', 'show', net_id, '-f', 'json'))
    segments = net.get('segments') or [net]
    if not isinstance(segments, list):
        raise SystemExit('Inspect multisegment network ' + net_id)
    for segment in segments:
        if not isinstance(segment, dict):
            raise SystemExit('Unrecognized segment on ' + net_id)
        kind = segment.get('provider:network_type', segment.get('network_type'))
        if not kind:
            raise SystemExit('Provider attributes unavailable for ' + net_id)
        if kind == 'vlan':
            physnet = segment.get('provider:physical_network', segment.get('physical_network'))
            if not physnet:
                raise SystemExit('Unknown VLAN physnet on ' + net_id)
            if physnet == 'physnet1':
                vid = int(segment.get('provider:segmentation_id', segment.get('segmentation_id')))
                print(net['name'], physnet, vid)
                if 700 <= vid <= 747 or vid == 902:
                    raise SystemExit('Proposed G5 VLAN already in use. Inspect ownership before proceeding.')
if pool == new:
    print('ML2 file already contains the split range. Confirm running service loaded it.')
else:
    pattern = r'(?m)^([ \t]*network_vlan_ranges[ \t]*=[ \t]*)physnet1:11:900([ \t]*)$'
    updated, count = re.subn(pattern, lambda m: m[1] + new + m[2], original)
    if count != 1:
        raise SystemExit('Could not isolate a single existing range definition.')
    os.umask(0o077)
    stage = Path(tempfile.mkdtemp(prefix='g5-ml2-plan-', dir=str(Path.home())))
    (stage / 'ml2_conf.ini.before').write_text(original)
    (stage / 'ml2_conf.ini.candidate').write_text(updated)
    print('STAGED ONLY:', stage)
    print('Automatic VLAN ranges:', new)
PY
}
confirm_ml2_config() {
    python3 - "$@" <<'PY'
import re
import sys
from pathlib import Path

cmdline, cfg, defaults = map(Path, sys.argv[1:])
args = cmdline.read_bytes().decode().rstrip('\0').split('\0')
sources = [args[i+1] for i, arg in enumerate(args[:-1]) if arg == '--config-file']
sources.extend(arg.partition('=')[2] for arg in args if arg.startswith('--config-file='))
if any(Path(p).is_absolute() and Path(p).resolve() == cfg for p in sources):
    sys.exit(0)

# Neutron can replace argv with a single display title. Corroborate that
# title with the packaged launcher's explicit plugin setting.
if len(args) == 1 and defaults.is_file():
    fields = args[0].strip().rstrip(']').split()
    settings = re.findall(r'^[ \t]*NEUTRON_PLUGIN_CONFIG[ \t]*=[ \t]*(.*)$', defaults.read_text(), re.M)
    expected = str(cfg)
    plugin_matches = len(settings) == 1 and settings[0].strip() in (
        expected, '"' + expected + '"', "'" + expected + "'")
    title_matches = '--config-file=' + expected in fields or any(
        a == '--config-file' and b == expected for a, b in zip(fields, fields[1:]))
    if plugin_matches and title_matches:
        sys.exit(0)
sys.exit('Cannot confirm the ML2 file in the running process arguments; inspect the service before applying.')
PY
}
apply_pool() {
    [[ $EUID == 0 && $(hostname -s) == headnode ]] || die 'Use the authenticated root shell on headnode.'
    local plan_dir report cfg before candidate pid unit restore
    exec 8>/run/lock/g5-neutron-pool.lock
    flock -n 8 || die 'Another pool change is active.'
    report=$(headnode_mode headnode-plan) || die 'Inventory check failed.'
    echo "$report"
    plan_dir=$(sed -n 's/^STAGED ONLY: //p' <<<"$report")
    [[ -n $plan_dir ]] || { echo 'No file change requested.'; return; }
    before=$plan_dir/ml2_conf.ini.before
    candidate=$plan_dir/ml2_conf.ini.candidate
    cfg=$(realpath /etc/neutron/plugins/ml2/ml2_conf.ini)
    systemctl is-active --quiet neutron-server || die 'Identify the active Neutron API deployment before applying.'
    pid=$(systemctl show neutron-server -p MainPID --value)
    confirm_ml2_config "/proc/$pid/cmdline" "$cfg" /etc/default/neutron-server
    cmp "$before" "$cfg"
    restore=$plan_dir/switch-pool.sh
    cat > "$restore" <<'RESTORE_POOL'
#!/bin/bash
set -eu
if cmp -s "$1" "$2"; then
    temp=$(mktemp "$(dirname "$1")/.g5-ml2-XXXXXXXX")
    trap 'rm -f -- "$temp"' EXIT
    cp --preserve=all "$1" "$temp"
    cat "$3" > "$temp"
    mv -T "$temp" "$1"
elif ! cmp -s "$1" "$3"; then
    echo 'ML2 changed outside the cutover; inspect the backup.' >&2
    exit 1
fi
systemctl restart neutron-server
RESTORE_POOL
    unit=g5-ml2-rollback-$(date +%s)
    systemd-run --on-active=8min --unit="$unit" /bin/bash "$restore" "$cfg" "$candidate" "$before"
    systemctl is-active --quiet "$unit.timer"
    echo "ML2 rollback: sudo systemctl start $unit.service"
    if /bin/bash "$restore" "$cfg" "$before" "$candidate"; then
        for attempt in {1..12}; do
            if timeout 10 openstack network list -f value -c ID >/dev/null; then
                systemctl stop "$unit.timer"
                echo "APPLIED automatic pool split. Original: $before"
                return
            fi
            sleep 2
        done
    fi
    systemctl start "$unit.service" && systemctl stop "$unit.timer"
    die 'Neutron API failed the restart check. Inspect restoration on the headnode.'
}
prepare_netplan() {
    # Keep the VLAN declaration and its Ethernet parent in the same Netplan document.
    python3 - "$1/etc/netplan/config.yaml" "$2" <<'PY' || return 1
from pathlib import Path
import sys
import yaml

path = Path(sys.argv[1])
doc = yaml.safe_load(path.read_text())
network = doc['network']
nics = network['ethernets']
if 'ens3' not in nics or sys.argv[2] + '/24' not in nics.get('ens4', {}).get('addresses', []):
    sys.exit('Invalid staged parent or management address. Recheck the staged Netplan file.')
vlans = network.setdefault('vlans', {})
if 'ens3.901' in vlans:
    sys.exit('VLAN ens3.901 is already defined in the candidate.')
vlans['ens3.901'] = {'id': 901, 'link': 'ens3', 'dhcp4': False, 'dhcp6': False, 'link-local': []}
network.setdefault('version', 2)
temp = path.with_suffix('.new')
with temp.open('x') as stream:
    yaml.safe_dump(doc, stream, default_flow_style=False)
temp.replace(path)
PY
    netplan generate --root-dir "$1"
}

# Allow the offline regression test to exercise these same helpers.
[[ ${BASH_SOURCE[0]} == "$0" ]] || return 0
case ${1:-} in
    headnode-plan|headnode-check) headnode_mode "$@"; exit ;;
    headnode-apply) apply_pool; exit ;;
    stage|preflight|cutover|status|restore) ;;
    '') [[ $(hostname -s) == worker1 ]] || die 'Select stage or cutover STAGE for this host.'
        shopt -s nullglob
        stages=(/root/g5-openstack-worker1-*)
        [[ ${#stages[@]} == 1 ]] || die 'Select the validated worker1 directory using cutover STAGE.'
        set -- cutover "${stages[0]}" ;;
    *) die 'Select stage, preflight STAGE, cutover STAGE, status, headnode-plan, headnode-apply or headnode-check HOST.' ;;
esac
node=$(hostname -s)
case "$node" in
    worker1) octet=2; data=ac:75:6e; mgmt=46:33:f6 ;;
    worker2) octet=3; data=bc:b0:71; mgmt=24:8c:1c ;;
    worker3) octet=4; data=6a:6c:15; mgmt=f5:f2:f1 ;;
    headnode) octet=1; data=4b:72:e8; mgmt=34:4e:1a ;;
    *) die "Unexpected VNRT host: $node" ;;
esac
[[ $EUID == 0 ]] || die 'Run from the VNRT console as root.'
live=/etc/netplan/config.yaml
overlay=/etc/netplan/90-g5-$node-carrier.yaml
addr=192.168.202.$octet
gw=192.168.202.10
if [[ $1 == stage ]]; then
    umask 077
    stage=$(mktemp -d "/root/g5-openstack-$node-XXXXXXXX")
    cp -a /etc/netplan "$stage/netplan-before"
    ovs show > "$stage/ovs-before.txt"
    ip -4 route show table all > "$stage/routes-before.txt"
    for dir in lib/netplan etc/netplan run/netplan; do
        if [[ -d /$dir ]]; then
            mkdir -p "$stage/candidate/$dir"
            cp -a "/$dir/." "$stage/candidate/$dir/"
        fi
    done
    python3 - "$stage/candidate$live" "$addr" <<'PY'
import re, sys
from pathlib import Path
path = Path(sys.argv[1])
text = path.read_text()
pattern = r"(?m)^([ \t]*)(ens[34])(?=:[ \t]*(?:#.*)?$)"
if sorted(m[1] for m in re.findall(pattern, text)) != ['ens3', 'ens4'] or sys.argv[2]+'/24' not in text:
    sys.exit('Unexpected local Netplan definitions. Inspect the candidate.')
path.write_text(re.sub(pattern, lambda m: m[1] + {'ens3':'ens4','ens4':'ens3'}[m[2]], text))
PY
    netplan generate --root-dir "$stage/candidate"
    diff -u "$live" "$stage/candidate$live" || test "$?" -eq 1
    echo "STAGED $node $stage"
    exit
fi
if [[ $1 != status ]]; then
    stage=${2:?Supply the root-owned stage for this host.}
    [[ $stage == /root/g5-openstack-"$node"-* && $(realpath "$stage") == "$stage" &&
       $(stat -c '%u %a' "$stage") == '0 700' ]] || die 'Invalid stage directory.'
    original=$stage/netplan-before/config.yaml
    candidate=$stage/candidate$live
fi
port_ready() {
    [[ $(ovs port-to-br "$1") == "$2" ]] &&
    [[ $(ovs get Interface "$1" ofport) =~ ^[1-9][0-9]*$ ]] &&
    [[ $(ovs get Interface "$1" error) == '[]' ]] &&
    [[ $(cat "/sys/class/net/$1/carrier") == 1 ]]
}
wait_for() {
    for attempt in {1..20}; do
        if "$@"; then return 0; fi
        sleep 1
    done
    die "Timed out: $*"
}
mgmt_ready() {
    ip -o -4 addr show dev "$1" | grep -Fq "$addr/24" &&
    ip -4 route show default | grep -Fq "via $gw dev $1"
}
verify() {
    mgmt_ready ens4 &&
    [[ -z $(ip -o addr show dev ens3 scope global) ]] &&
    port_ready ens3 br-vlan && port_ready ens3.901 br-provider &&
    [[ $(cat /sys/class/net/ens3.901/iflink) == "$(cat /sys/class/net/ens3/ifindex)" ]] &&
    ip -d link show ens3.901 | grep -Eq 'vlan protocol 802.1Q id 901([[:space:]]|$)' &&
    systemctl is-active --quiet neutron-openvswitch-agent &&
    { [[ $node != headnode ]] || ip -o -4 addr show dev br-provider | grep -Fq '10.60.10.1/24'; }
}
report() {
    date -u '+%Y-%m-%d %H:%M:%S UTC'
    ip -4 route show default
    ip -br -4 addr
    ovs --columns=name,ofport,link_state,error list Interface ens3 ens3.901
    ip -d link show ens3.901
    systemctl is-active neutron-openvswitch-agent
}
if [[ ${1:-} == status ]]; then
    report
    verify || die 'The post-cutover host checks did not pass.'
    echo 'Local uplink checks passed.'
    exit
fi
restore() {
    echo 'Restoring management, br-vlan and br-provider.'
    ovs --if-exists del-port br-provider ens3.901 -- --if-exists del-port br-vlan ens3
    cp -p "$original" "$live"
    if ip link show dev ens3.901 >/dev/null 2>&1; then ip link delete dev ens3.901; fi
    if ip -o -4 addr show dev ens4 | grep -Fq "$addr/24"; then ip addr del "$addr/24" dev ens4; fi
    timeout 90 netplan apply
    if ! ip link show dev ens4.901 >/dev/null 2>&1; then
        ip link add link ens4 name ens4.901 type vlan id 901
    fi
    ip link set ens4 up
    ip link set ens4.901 up
    ovs --may-exist add-port br-vlan ens4 -- --may-exist add-port br-provider ens4.901
    wait_for mgmt_ready ens3
    wait_for port_ready ens4 br-vlan
    wait_for port_ready ens4.901 br-provider
    ip -4 route show default
    ping -I ens3 -c 2 -W 2 "$gw"
    echo "RESTORED $node"
}
if [[ ${1:-} == restore ]]; then restore; exit; fi
exec 9>/run/lock/g5-openstack-uplink.lock
flock -n 9 || die 'Another uplink pilot is active.'
umask 077
cmp "$live" "$original" || die 'Live Netplan differs from the backup.'
if [[ $node == headnode ]]; then
    ip -o -4 addr show dev br-provider | grep -F '10.60.10.1/24' || die 'Unexpected external gateway.'
fi
[[ ! -e $overlay && ! -e /sys/class/net/ens3.901 ]] || die 'New carrier or overlay already exists.'
[[ $(cat /sys/class/net/ens3/address) == fa:16:3e:"$data" &&
   $(cat /sys/class/net/ens4/address) == fa:16:3e:"$mgmt" ]] || die 'Unexpected NIC MACs.'
ip -d link show ens4.901 | grep -E 'vlan protocol 802.1Q id 901([[:space:]]|$)'
[[ $(cat /sys/class/net/ens4.901/iflink) == "$(cat /sys/class/net/ens4/ifindex)" ]] || die 'Unexpected VLAN parent.'
mgmt_ready ens3 || die 'Unexpected management route or address.'
port_ready ens4 br-vlan && port_ready ens4.901 br-provider || die 'Unexpected provider uplinks.'
for port in ens4 ens4.901; do
    for column in tag trunks vlan_mode; do
        [[ $(ovs get Port "$port" "$column") == '[]' ]] || die "Changed $port $column"
    done
    [[ $(ovs get Port "$port" external_ids) == '{}' ]] || die "Changed $port ownership"
done
if ovs port-to-br ens3 >/dev/null 2>&1; then die 'ens3 already belongs to OVS.'; fi
systemctl is-active --quiet neutron-openvswitch-agent || die 'Neutron OVS agent inactive.'
ping -I ens3 -c 2 -W 2 "$gw"
run=$(mktemp -d "$stage/pilot-XXXXXXXX")
install -m 700 "$0" "$run/pilot.sh"
cp -a "$stage/candidate" "$run/candidate"
combined=$run/candidate$live
prepare_netplan "$run/candidate" "$addr"
if [[ $1 == preflight ]]; then
    echo "PREFLIGHT OK $node: validated management on ens4 and ens3.901 on ens3"
    exit
fi
unit=g5-$node-rollback-$(date +%s)
systemd-run --on-active=12min --unit="$unit" /bin/bash "$run/pilot.sh" restore "$stage"
systemctl is-active --quiet "$unit.timer"
echo "Recovery from the console: sudo systemctl start $unit.service"
rollback_on_exit() {
    rc=$?
    if ((rc != 0)); then
        echo "Rolling back. Log: sudo journalctl -u $unit.service"
        systemctl start "$unit.service" && systemctl stop "$unit.timer"
    fi
}
trap rollback_on_exit EXIT
trap 'exit 1' HUP INT TERM
ovs del-port br-provider ens4.901 -- del-port br-vlan ens4
# Keep the old VLAN device available, down and detached, for recovery.
ip link set ens4.901 down
install -m 600 "$combined" "$live"
timeout 90 netplan apply
wait_for mgmt_ready ens4
wait_for test -e /sys/class/net/ens3.901
[[ $(cat /sys/class/net/ens3.901/iflink) == "$(cat /sys/class/net/ens3/ifindex)" ]] || die 'Wrong new VLAN parent.'
[[ -z $(ip -o addr show dev ens3 scope global) ]] || die 'Global address remains on the data NIC.'
ip link set ens3 up
ip link set ens3.901 up
ovs add-port br-vlan ens3 -- add-port br-provider ens3.901
wait_for verify
ping -I ens4 -c 3 -W 2 "$gw"
report | tee "$run/$node-uplinks.txt"
echo "Evidence: $run/$node-uplinks.txt"
echo "On headnode run: bash /home/ubuntu/vnrt_openstack_uplinks.sh headnode-check $node"
echo "On gateway run these two commands:"
echo "ping -c 3 -W 2 $addr"
echo "ip neigh show to $addr dev ens5"
echo "Expect management MAC fa:16:3e:$mgmt. Repeat any working guest test."
echo "Type KEEP within 300 seconds; any other response restores the original configuration."
read -r -t 300 answer </dev/tty
[[ $answer == KEEP ]] || die 'Rollback selected.'
verify || die 'Final check failed.'
systemctl stop "$unit.timer"
trap - EXIT HUP INT TERM
echo "KEPT $node: management ens4, br-vlan ens3, br-provider ens3.901."
