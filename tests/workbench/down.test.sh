#!/usr/bin/env bash
#
# host/workbench down, and load-l2: stopping a workspace (and the shared
# services with the last one), and copying the L2 images into the shared
# store and to the workspace's running engines.
# shellcheck source=tests/workbench/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

touch "${PODMAN_STATE}/secret/gh-devcontainer"
export WORKBENCH_GH_OWNERS=acme
app="${WORKBENCH_ROOT}/app"
other="${WORKBENCH_ROOT}/other"
clone "${app}"
clone "${other}"
egress="${XDG_RUNTIME_DIR}/workbench/egress"
mirror="${XDG_RUNTIME_DIR}/workbench/mirror"
image localhost/airlock-l2:local sha256:l2

run "${wb}" up "${app}"
run "${wb}" up "${other}"
check "two workspaces are up" 0 out "workbench: up for ${other}"
container workbench-app running
container egress-proxy-app running

cd "${app}"
run "${wb}" down
check "down stops the workspace you are in" 0 out "workbench: down"
check "the state is locked meanwhile" 0 calls "flock -w 120 9"
check "every workbench it labelled" 0 calls "podman ps -a --filter label=workbench.workspace=${app} --format {{.Names}}"
check "removed together" 0 calls "podman rm -f -t 5 workbench-claude-app workbench-codex-app"
check "with its engine, and the workbench and proxy from before the split" 0 calls \
  "podman rm -f -t 5 workbench-app l2-engine-app egress-proxy-app"
check "it leaves the mirror" 0 calls "podman network disconnect -f workbench-net-app mirror-gate"
check "and the proxy, after a reload without it" 0 calls "podman network disconnect -f workbench-net-app egress-proxy"
check "then its network goes" 0 calls "podman network rm workbench-net-app"
assert "no longer registered with the proxy" test ! -e "${egress}/app.conf"
assert "nor the mirror" test ! -e "${mirror}/app.ws"
assert "nor its registry settings" test ! -e "${mirror}/app.registries.conf"
assert "the other workspace still is" test -e "${egress}/other.conf"
refute "another workspace left, the shared services stay" "mirror-nexus"

rule 'ps --format {{.Names}}' 'exit 125'
run "${wb}" down "${other}"
check "a failed listing stops nothing on a guess" 1 err \
  "workbench: could not list the containers left, so the shared services keep running"
refute "nothing shared is removed" "podman rm -f -t 5 mirror-gate"
unrule

# Stopped ones an older up left behind use nothing, so they keep nothing up.
container workbench-claude-old
container l2-engine-old
run "${wb}" down "${other}"
check "down from anywhere, of the workspace named" 0 out \
  "workbench: nothing else running, so the shared services stopped too; the next start brings them back"
check "the shared services stop with the last one" 0 calls \
  "podman rm -f -t 5 mirror-provision mirror-gate mirror-nexus gh-broker review-broker adb-broker devcontainer-ssh-agent"
check "and the proxy after them, which the mirror's backend still uses as it stops" 0 calls "podman rm -f -t 5 egress-proxy"
assert "after, not before" test \
  "$(grep -n -m1 'podman rm -f -t 5 mirror-provision mirror-gate' "${STUB_LOG}" | cut -d: -f1)" -lt \
  "$(grep -n -m1 'podman rm -f -t 5 egress-proxy' "${STUB_LOG}" | cut -d: -f1)"
assert "the stopped ones are left as they are" test -d "${PODMAN_STATE}/ctr/workbench-claude-old"
check "and the mirror's network" 0 calls "podman network rm workbench-net-airlock-mirror"
assert "and the mirror's registration" test ! -e "${egress}/airlock-mirror.conf"

run "${wb}" down "${other}"
check "down again finds nothing to stop" 0 out "workbench: nothing else running"
refute "the proxy is not running, so nothing to reload" "podman exec"

# Another host/workbench holds the state lock.
FLOCK_FAILS=1 run "${wb}" down "${app}"
check "a lock held too long stops it" 1 err \
  "workbench: another host/workbench has held ${XDG_RUNTIME_DIR}/workbench/state.lock for two minutes (fuser -v ${XDG_RUNTIME_DIR}/workbench/state.lock shows which)"
refute "before anything is stopped" "podman rm"

# A workbench that would not go is named, and the workspace left up, so an
# up after it (make workbench-update) does not take it for a new one.
run "${wb}" up "${app}"
rule 'rm -f -t 5 workbench-claude-app workbench-codex-app' 'exit 1'
run "${wb}" down "${app}"
check "a workbench that would not go fails down" 1 err \
  "workbench: could not remove workbench-claude-app workbench-codex-app, so the workspace is left up; podman rm -f workbench-claude-app workbench-codex-app"
refute "its network is kept" "podman network rm workbench-net-app"
unrule
# And one the listing after the removal cannot see is not taken for gone.
rule 'rm -f -t 5 workbench-claude-app workbench-codex-app' 'exit 1'
rule 'ps -a --filter label=workbench.workspace=*' \
  'if [ -e "${S}/listed" ]; then rm -f "${S}/listed"; exit 125; fi; touch "${S}/listed"; printf "%s\n" workbench-claude-app workbench-codex-app'
run "${wb}" down "${app}"
check "a failed listing after the removal fails down" 1 err \
  "workbench: could not list the workbenches of ${app} after removing them, so the workspace is left up"
check "after it tried the removal" 1 calls "podman rm -f -t 5 workbench-claude-app workbench-codex-app"
refute "its network is kept too" "podman network rm workbench-net-app"
assert "and its registration with the proxy" test -e "${egress}/app.conf"
unrule
run "${wb}" down "${app}"
check "down goes once it can" 0 out "workbench: down"

# load-l2. With no engine running it still fills the store, which needs none.
image localhost/airlock-l2:local sha256:l2first
run "${wb}" load-l2 "${app}"
check "load-l2 fills the shared store with no engine running" 0 out \
  "workbench: copying localhost/airlock-l2:local into the shared L2 store"
check "and says the next engine reads it" 0 out \
  "workbench: no L2 engine running for ${app}; the next one started reads the shared store"
check "with the state locked" 0 calls "flock -w 120 9"
check "looking for the workspace's engines by their label" 0 calls \
  "podman ps -a --filter label=workbench.engine=${app} --format {{.Names}} {{.State}}"

rule 'ps -a --filter label=workbench.engine=*' 'exit 125'
run "${wb}" load-l2 "${app}"
check "an engine listing that fails is said, not taken for none running" 1 err \
  "workbench: the shared L2 store is filled, but the L2 engines could not be listed to bring them in line"
unrule

run "${wb}" up "${app}"
image localhost/airlock-l2:local sha256:l2new
# A session's engine for the same workspace, holding a copy of its own that
# hides the shared tag; a stopped one; and another workspace's.
for e in l2-engine-s-one l2-engine-s-stopped l2-engine-s-other l2-engine-s-quiet l2-engine-s-broken l2-engine-s-closing; do
  mkdir -p "${PODMAN_STATE}/ctr/${e}"
  echo l2-store >"${PODMAN_STATE}/ctr/${e}/mounts"
  printf '%s\n' 'false sha256:old localhost/airlock-l2:local' >"${PODMAN_STATE}/ctr/${e}/own-images"
done
container l2-engine-s-one running workbench.engine="${app}"
container l2-engine-s-stopped workbench.engine="${app}"
container l2-engine-s-other running workbench.engine="${other}"
# One more that stops between the listing and its turn, one gone by then,
# and one whose state podman cannot tell.
container l2-engine-s-ending running workbench.engine="${app}"
rule 'inspect -f {{.State.Running}} l2-engine-s-ending' 'echo false'
container l2-engine-s-gone running workbench.engine="${app}"
rule 'inspect -f {{.State.Running}} l2-engine-s-gone' 'exit 125'
rule 'container exists l2-engine-s-gone' 'exit 1'
container l2-engine-s-quiet running workbench.engine="${app}"
rule 'inspect -f {{.State.Running}} l2-engine-s-quiet' 'exit 125'
run "${wb}" load-l2 "${app}"
unrule
refute "one stopped since the listing is passed over" "podman exec l2-engine-s-ending"
refute "and one gone since" "podman exec l2-engine-s-gone"
check "but not one podman cannot tell the state of" 0 calls \
  "podman exec l2-engine-s-quiet podman untag sha256:old localhost/airlock-l2:local"
check "load-l2 copies a changed image into the shared store" 0 out \
  "workbench: copying localhost/airlock-l2:local into the shared L2 store"
check "through the engine image, on the store's volume" 0 calls \
  "-v l2-store:/home/dev/.local/share/containers --entrypoint podman localhost/airlock-l2-engine:local load --quiet"
check "the workspace's engine is brought in line" 0 calls \
  "podman exec l2-engine-app podman images --format {{.ReadOnly}} {{.ID}} {{.Repository}}:{{.Tag}}"
check "and a session's, its own copy untagged" 0 calls \
  "podman exec l2-engine-s-one podman untag sha256:old localhost/airlock-l2:local"
refute "not a stopped one" "podman exec l2-engine-s-stopped"
refute "nor another workspace's" "podman exec l2-engine-s-other"
assert "and no word of a missing engine" sh -c '! grep -qF "no L2 engine running" "$1"' _ "${__scratch}/out"
gone l2-engine-s-ending l2-engine-s-gone

# One that fails while it still runs is named once the rest are done; one
# that stops during its turn is passed over.
container l2-engine-s-broken running workbench.engine="${app}"
rule 'exec l2-engine-s-broken podman images*' 'exit 125'
container l2-engine-s-closing running workbench.engine="${app}"
rule 'exec l2-engine-s-closing podman images*' 'rm -f "${S}/ctr/l2-engine-s-closing/running"; exit 125'
run "${wb}" load-l2 "${app}"
unrule
check "an engine that fails while running is named" 1 err \
  "workbench: the shared L2 store is filled, but these L2 engines could not be brought in line with it: l2-engine-s-broken"
check "the one that stopped during its turn was tried" 1 calls "podman exec l2-engine-s-closing podman images"
assert "but is not named" grep -qxF \
  "workbench: the shared L2 store is filled, but these L2 engines could not be brought in line with it: l2-engine-s-broken" \
  "${__scratch}/err"
check "and the ones after it still are" 1 calls \
  "podman exec l2-engine-s-one podman untag sha256:old localhost/airlock-l2:local"
gone l2-engine-s-broken l2-engine-s-closing

# Each other step that fails is named too, and ends that engine's turn
# there, with a second image still to do (so a later success cannot hide
# it): reading its mounts, dropping the tag of its own copy, and copying into an
# engine from before the shared store.
image localhost/airlock-l2-extra:local sha256:extra
for e in l2-engine-s-blind l2-engine-s-held; do
  mkdir -p "${PODMAN_STATE}/ctr/${e}"
  echo l2-store >"${PODMAN_STATE}/ctr/${e}/mounts"
  printf '%s\n' 'false sha256:old localhost/airlock-l2:local' 'false sha256:older localhost/airlock-l2-extra:local' \
    >"${PODMAN_STATE}/ctr/${e}/own-images"
  container "${e}" running workbench.engine="${app}"
done
container l2-engine-s-aged running workbench.engine="${app}"
rule 'inspect --format *Mounts* l2-engine-s-blind' 'exit 125'
rule 'exec l2-engine-s-held podman untag *' 'exit 125'
rule 'exec -i l2-engine-s-aged podman load*' 'exit 125'
L2_EXTRA_IMAGES=localhost/airlock-l2-extra:local run "${wb}" load-l2 "${app}"
unrule
check "an engine whose mounts, untag or copy fails is named" 1 err \
  "workbench: the shared L2 store is filled, but these L2 engines could not be brought in line with it:"
assert "each of them" grep -qxF \
  "workbench: the shared L2 store is filled, but these L2 engines could not be brought in line with it: l2-engine-s-aged l2-engine-s-blind l2-engine-s-held" \
  "${__scratch}/err"
refute "one whose mounts cannot be read is not taken for an older one" "podman exec -i l2-engine-s-blind"
refute "a failed untag ends its turn" "podman exec l2-engine-s-held podman untag sha256:older"
refute "and so does a failed copy" \
  "podman exec l2-engine-s-aged podman image inspect --format {{.Id}} localhost/airlock-l2-extra:local"
check "and the engines after them are still brought in line" 1 calls \
  "podman exec l2-engine-s-one podman untag sha256:old localhost/airlock-l2:local"
gone l2-engine-s-aged l2-engine-s-blind l2-engine-s-held

run "${wb}" load-l2 "${app}"
refute "and nothing when it is there" "podman save"

finish
