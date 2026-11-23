#!/usr/bin/env bash
# Run in ~/g5-app on the app host with slice operations paused.
set -euo pipefail
umask 077
service=platform-manager
candidate=g5-platform-manager:651544e
fragment=${HOME}/ovs2-app-fragment.json
compose=(docker compose -f deploy/compose.yaml --profile platform)
dc() { "${compose[@]}" "$@"; }
recreate() { dc up -d --no-build --no-deps --pull never --force-recreate "$service"; }
healthy() {
    local id
    id=$(dc ps -q "$service") && [[ -n $id ]] || return 1
    for _ in {1..45}; do
        [[ $(docker inspect -f '{{.State.Health.Status}}' "$id") == healthy ]] && return 0
        sleep 2
    done
    return 1
}
replace_config() (
    # A single-file bind mount sees the replacement at container recreation.
    set -e
    local tmp
    tmp=$(sudo mktemp "$(dirname "$cfg")/.g5-config-XXXXXXXX") || exit 1
    trap 'sudo rm -f -- "$tmp"' EXIT
    sudo cp --preserve=all "$cfg" "$tmp" || exit 1
    sudo tee "$tmp" < "$1" >/dev/null || exit 1
    sudo mv -T "$tmp" "$cfg"
)
[[ $(hostname -s) == app && -f deploy/compose.yaml ]]
exec 9>"$HOME/.g5-platform-promotion.lock"
flock -n 9 || { echo 'Another promotion is active'; exit 1; }
oldcid=$(dc ps -q "$service")
[[ -n $oldcid ]]
cfg=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/run/g5/cluster.json"}}{{.Source}}{{end}}{{end}}' "$oldcid")
sshdir=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/home/appuser/.ssh"}}{{.Source}}{{end}}{{end}}' "$oldcid")
[[ -f $cfg && ! -L $cfg && -d $sshdir ]]
ref=$(docker inspect -f '{{.Config.Image}}' "$oldcid")
old=$(docker inspect -f '{{.Image}}' "$oldcid")
new=$(docker image inspect -f '{{.Id}}' "$candidate")
[[ $(docker image inspect -f '{{.Id}}' "$ref") == "$old" && $ref != "$candidate" ]]
project=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$oldcid")
expected=$(dc config --format json | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["services"]["platform-manager"].get("image") or sys.argv[1]+"-platform-manager")' "$project")
[[ $expected == "$ref" ]] || { echo 'Compose image differs from the running tag'; exit 1; }
stage=$(mktemp -d "$HOME/g5-platform-promotion-XXXXXXXX")
echo "Private backup: $stage"
cp "$cfg" "$stage/before.json"
python3 - "$stage" "$fragment" <<'PY'
import hashlib, json, sys
from pathlib import Path
d, fragment = map(Path, sys.argv[1:])
raw = fragment.read_bytes()
if hashlib.sha256(raw).hexdigest() != '2ddf563f30a5375b7d7d28c95e7d35cf73d6f076316e053afc98a941f80090f1':
    sys.exit('Unexpected OpenStack inventory fragment')
cfg = json.loads((d/'before.json').read_text())
fabric = cfg.setdefault('central_fabric', {})
node = json.loads(raw)
if fabric.get('openstack') not in (None, {}, node):
    sys.exit('Existing OpenStack inventory differs')
fabric['openstack'] = node
(d/'candidate.json').write_text(json.dumps(cfg, indent=2)+'\n')
PY
probe='
import json,sys
from g5.backend import SSHBackend
cfg=json.load(sys.stdin)
backend=SSHBackend(cfg)
doctor=backend.call("ovs2","doctor")
plan=backend.call("ovs2","circuit_plan")
if doctor.get("node")!="ovs2" or not doctor.get("ok") or not plan.get("ok") or plan.get("changes")!=[]:
    sys.exit("Switch is unhealthy or still has pending circuit changes")
print("ovs2 reachable; circuit plan empty")
'
docker run --rm -i --read-only --network "container:$oldcid" \
    --mount "type=bind,src=$sshdir,dst=/home/appuser/.ssh,readonly" \
    --entrypoint python "$new" -c "$probe" < "$stage/candidate.json"
if [[ $old == "$new" ]] && cmp -s "$cfg" "$stage/candidate.json"; then
    dc exec -T "$service" cat /run/g5/cluster.json | cmp - "$stage/candidate.json"
    healthy
    echo 'Already promoted and healthy'; exit
fi
dc exec -T "$service" python -c '
import sqlite3,sys,tempfile,shutil
with tempfile.TemporaryDirectory() as d:
    src=sqlite3.connect("file:/app/state/cluster.db?mode=ro",uri=True)
    if src.execute("SELECT COUNT(*) FROM jobs WHERE status IN (?,?)", ("PENDING","RUNNING")).fetchone()[0]:
        sys.exit("Wait for active slice jobs")
    dst=sqlite3.connect(d+"/backup"); src.backup(dst); dst.close(); src.close()
    with open(d+"/backup","rb") as f: shutil.copyfileobj(f,sys.stdout.buffer)
' > "$stage/cluster.db"
[[ -s $stage/cluster.db ]]
docker tag "$old" "g5-platform-manager:before-${stage##*-}"
printf '%s\n' "$old" "$ref" > "$stage/previous-image"
sudo -v
cmp "$cfg" "$stage/before.json"
rollback() {
    if [[ $? != 0 ]]; then
        echo "Promotion failed; restoring previous configuration and image. Backup: $stage" >&2
        replace_config "$stage/before.json" && docker tag "$old" "$ref" && recreate && healthy && echo 'Previous service healthy'
    fi
}
trap rollback EXIT
trap 'exit 1' HUP INT TERM
replace_config "$stage/candidate.json"
docker tag "$new" "$ref"
recreate
healthy
cid=$(dc ps -q "$service")
[[ $(docker inspect -f '{{.Image}}' "$cid") == "$new" ]]
dc exec -T "$service" cat /run/g5/cluster.json | cmp - "$stage/candidate.json"
dc exec -T "$service" cat /run/g5/cluster.json | dc exec -T "$service" python -c "$probe"
trap - EXIT HUP INT TERM
echo "PROMOTED: platform-manager healthy; mounted inventory and ovs2 verified. Backup: $stage"
