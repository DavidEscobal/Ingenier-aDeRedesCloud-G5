#!/usr/bin/env bash
# Exercise the fields emitted by both OSC versions and generate real networkd units offline.
set -eu -o pipefail
source scripts/vnrt_openstack_uplinks.sh
openstack() {
    [[ $* == 'network agent show test-id -f json' ]]
    printf '%s\n' "$agent_json"
}
for field in last_heartbeat_at heartbeat_timestamp; do
    agent_json="{\"host\":\"worker1\",\"alive\":true,\"$field\":\"2026-11-22T08:30:00Z\"}"
    [[ $(heartbeat test-id worker1) == '2026-11-22T08:30:00Z' ]]
done
agent_json='{"host":"worker1","alive":false,"last_heartbeat_at":"2026-11-22T08:30:00Z"}'
if heartbeat test-id worker1; then exit 1; fi
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
cfg="$tmp/ml2_conf.ini"
touch "$cfg"
printf 'NEUTRON_PLUGIN_CONFIG="%s"\n' "$cfg" > "$tmp/defaults"
printf 'neutron-server\0--config-file\0%s\0' "$cfg" > "$tmp/cmdline"
confirm_ml2_config "$tmp/cmdline" "$cfg" "$tmp/defaults"
printf 'neutron-server: master [neutron-server --config-file=%s]\0\0' "$cfg" > "$tmp/cmdline"
confirm_ml2_config "$tmp/cmdline" "$cfg" "$tmp/defaults"
printf 'neutron-server --config-file=%s.old\0' "$cfg" > "$tmp/cmdline"
if confirm_ml2_config "$tmp/cmdline" "$cfg" "$tmp/defaults"; then exit 1; fi
printf 'neutron-server --config-file=%s\0' "$cfg" > "$tmp/cmdline"
printf 'NEUTRON_PLUGIN_CONFIG=/wrong/file\n' > "$tmp/defaults"
if confirm_ml2_config "$tmp/cmdline" "$cfg" "$tmp/defaults"; then exit 1; fi
mkdir -p "$tmp/etc/netplan"
cat > "$tmp/etc/netplan/config.yaml" <<'YAML'
network:
  version: 2
  ethernets:
    ens4:
      addresses: [192.168.202.2/24]
      routes:
        - to: 0.0.0.0/0
          via: 192.168.202.10
      nameservers:
        addresses: [8.8.8.8, 8.8.4.4]
    ens3:
      optional: true
YAML
chmod 600 "$tmp/etc/netplan/config.yaml"
prepare_netplan "$tmp" 192.168.202.2
units=$tmp/run/systemd/network
grep -Fx 'VLAN=ens3.901' "$units/10-netplan-ens3.network"
grep -Fx 'Id=901' "$units/10-netplan-ens3.901.netdev"
grep -Fx 'Address=192.168.202.2/24' "$units/10-netplan-ens4.network"
source scripts/vnrt_headnode_external.sh
prepare_external_vlan902 "$tmp/etc/netplan/config.yaml"
netplan generate --root-dir "$tmp"
grep -Fx 'VLAN=ens3.902' "$units/10-netplan-ens3.network"
grep -Fx 'Id=902' "$units/10-netplan-ens3.902.netdev"
if grep -Fx 'VLAN=ens3.901' "$units/10-netplan-ens3.network"; then exit 1; fi
