#!/usr/bin/env bash
# Capture one private two-VM link with known endpoint MACs and G5 transport VLANs.
set -eu -o pipefail
export LC_ALL=C
[[ $(hostname -s) == ovs2 && $EUID == 0 ]] || { echo 'Use the ovs2 console with sudo.'; exit 1; }
[[ $# == 4 ]] || { echo 'Usage: MAC_A VID_A MAC_B VID_B'; exit 1; }
a=$1; va=$2; b=$3; vb=$4
mac='^([[:xdigit:]]{2}:){5}[[:xdigit:]]{2}$'
[[ $a =~ $mac && $b =~ $mac && ${a,,} != "${b,,}" ]] || { echo 'Expected two different endpoint MACs.'; exit 1; }
port_for_vid() {
    case "$1" in
        70[0-9]|71[0-5]) echo ens5 ;;
        71[6-9]|72[0-9]|73[01]) echo ens6 ;;
        73[2-9]|74[0-7]) echo ens7 ;;
        *) echo "VID $1 outside the G5 plan" >&2; return 1 ;;
    esac
}
pa=$(port_for_vid "$va"); pb=$(port_for_vid "$vb")
[[ $va != "$vb" ]] || { echo 'Each NIC needs its own transport VLAN.'; exit 1; }
umask 077
evidence=$(mktemp -d /var/tmp/g5-ovs2-path-XXXXXXXX)
echo "Evidence: $evidence"
ports=(ens4 ens5 ens6 ens7 ens8 ens9)
pids=()
stop_captures() {
    local pid
    for pid in "${pids[@]}"; do kill -INT "$pid" 2>/dev/null || true; done
    for pid in "${pids[@]}"; do wait "$pid" || true; done
    pids=()
}
trap stop_captures EXIT
trap 'exit 1' HUP INT TERM
for port in "${ports[@]}"; do
    tcpdump -p -n -i "$port" -s 128 -U -w "$evidence/$port.pcap" \
        "ether src $a or ether src $b" 2>"$evidence/$port.log" &
    pids+=("$!")
done
for port in "${ports[@]}"; do
    for attempt in {1..20}; do
        if grep -q 'listening on' "$evidence/$port.log"; then break; fi
        sleep 0.25
    done
    grep -q 'listening on' "$evidence/$port.log" || { cat "$evidence/$port.log"; exit 1; }
done
echo 'READY. On VM A resolve VM B with ARP, then ping it three times.'
echo 'After the replies press Enter here. Capture stops after 90 seconds.'
read -r -t 90 </dev/tty || true
for pid in "${pids[@]}"; do kill -0 "$pid" || { echo 'Capture ended prematurely'; exit 1; }; done
stop_captures
for port in "${ports[@]}"; do
    grep -Eq '^0 packets dropped by kernel$' "$evidence/$port.log" || {
        echo "Inconclusive capture on $port. Inspect its log."; exit 1;
    }
done
count_frames() {
    tcpdump -nn -r "$evidence/$1.pcap" "$2" 2>"$evidence/decode.log" | wc -l
}
for port in "${ports[@]}"; do
    if [[ $port != "$pa" && $port != "$pb" ]]; then
        count=$(count_frames "$port" "ether src $a or ether src $b")
        ((count == 0)) || { echo "Unexpected endpoint frames on $port: $count"; exit 1; }
    fi
done
for endpoint in "$pa:$va" "$pb:$vb"; do
    port=${endpoint%:*}; vid=${endpoint#*:}
    arp=$(count_frames "$port" "ether src $a and ether broadcast and vlan $vid and arp")
    requests=$(count_frames "$port" "ether src $a and ether dst $b and vlan $vid and icmp[icmptype] = icmp-echo")
    replies=$(count_frames "$port" "ether src $b and ether dst $a and vlan $vid and icmp[icmptype] = icmp-echoreply")
    echo "$port VLAN $vid: broadcast ARP=$arp echo requests=$requests echo replies=$replies"
    ((arp >= 1 && requests >= 3 && replies >= 3)) || { echo 'Insufficient packet evidence.'; exit 1; }
done
echo "PASS: observed ARP and bidirectional ICMP on both transport VLANs. Captures: $evidence"
