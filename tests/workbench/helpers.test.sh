#!/usr/bin/env bash
#
# host/workbench helpers, helpers-down, restart-proxy, restart-broker,
# unlock and install-units: the shared services every workspace uses.
# shellcheck source=tests/workbench/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

egress="${XDG_RUNTIME_DIR}/workbench/egress"
key="${HOME}/.ssh/devcontainer/id_ed25519"

run "${wb}" helpers
check "the broker needs the token's secret" 1 err \
  "workbench: no podman secret gh-devcontainer; create it: podman secret create gh-devcontainer <file holding the token>"
touch "${PODMAN_STATE}/secret/gh-token"
WORKBENCH_GH_SECRET=gh-token run "${wb}" helpers
check "and the owners it may act on" 1 err \
  "workbench: set WORKBENCH_GH_OWNERS in ${HOME}/.config/workbench/config to the GitHub owners"
export WORKBENCH_GH_SECRET=gh-token WORKBENCH_GH_OWNERS=acme,other

run "${wb}" helpers
check "helpers start the broker, the ssh-agent and the proxy" 0 out \
  "workbench: helpers up (gh-broker, devcontainer-ssh-agent, egress-proxy)"
check "the broker with that secret and those owners" 0 calls \
  "--secret gh-token,type=env,target=GH_TOKEN -e GH_BROKER_OWNERS=acme,other"
check "no key, no ssh-agent" 0 err \
  "workbench: no ${key}, so no ssh-agent; git push will not work (docs/LAYERS.md)"
refute "none is started" "--name devcontainer-ssh-agent"
assert "the broker's folder is private" test "$(stat -c %a "${XDG_RUNTIME_DIR}/workbench/gh")" = 700
assert "so is each other level's" test "$(stat -c %a "${XDG_RUNTIME_DIR}/workbench-gh/unattended")" = 700
assert "and the folder holding them" test "$(stat -c %a "${XDG_RUNTIME_DIR}/workbench-gh")" = 700
assert "the proxy's is readable by its account" test "$(stat -c %a "${egress}")" = 755

mkdir -p "$(dirname "${key}")" "${XDG_RUNTIME_DIR}/devcontainer-ssh"
touch "${key}"
echo "github.com ssh-ed25519 OLD" >"${XDG_RUNTIME_DIR}/devcontainer-ssh/known_hosts"
gone gh-broker egress-proxy
run "${wb}" helpers
check "known hosts already fetched are kept" 0 calls "podman run -d --name devcontainer-ssh-agent"
refute "not fetched again" "api.github.com"
run "${wb}" helpers
refute "helpers already running are left alone" "podman run"
check "a broker from before levels, with no supervised socket, is named" 0 err \
  "workbench: the gh broker running predates the supervised level, so a session at that level has no gh until host/workbench restart-broker"
check "nor an unattended one" 0 err \
  "workbench: the gh broker running predates the unattended level, so a session at that level has no gh until host/workbench restart-broker"
touch "${XDG_RUNTIME_DIR}/workbench-gh/unattended/gh.sock"
run "${wb}" helpers
check "one from before supervised replaced assisted is named too" 0 err \
  "workbench: the gh broker running predates the supervised level"
assert "but not for unattended" sh -c '! grep -q "predates the unattended level" "$1"' _ "${__scratch}/err"
touch "${XDG_RUNTIME_DIR}/workbench-gh/supervised/gh.sock"
run "${wb}" helpers
assert "one serving every level is not" sh -c '! grep -q "predates the" "$1"' _ "${__scratch}/err"
rm "${XDG_RUNTIME_DIR}/workbench-gh/unattended/gh.sock" "${XDG_RUNTIME_DIR}/workbench-gh/supervised/gh.sock"

# The proxy starts with the workspaces registered, on their networks.
printf '10.203.4.0/24' >"${PODMAN_STATE}/net/workbench-net-app"
touch "${egress}/app.conf" "${egress}/gone.conf"
touch "${PODMAN_STATE}/vol/egress-cache"
run "${wb}" restart-proxy
check "restart-proxy puts every workspace back" 0 out "workbench: egress proxy restarted, serving: app"
check "removing the old proxy first" 0 calls "podman rm -f -t 5 egress-proxy"
check "the proxy is on each registered network at .2" 0 calls \
  "podman run -d --name egress-proxy --network podman --network workbench-net-app:ip=10.203.4.2 --cap-drop=all"
assert "a registration whose network is gone is dropped" test ! -e "${egress}/gone.conf"
refute "the cache volume is kept" "podman volume create"

rm "${egress}/app.conf"
echo "squid: starting" >"${PODMAN_STATE}/start-logs/egress-proxy"
touch "${PODMAN_STATE}/ctr/egress-proxy/x" "${PODMAN_STATE}/dies/egress-proxy"
run "${wb}" restart-proxy
check "a proxy that stops at once is reported" 1 err "workbench: the egress proxy did not start; podman logs egress-proxy"
check "with its last log lines" 1 err "squid: starting"
rm "${PODMAN_STATE}/dies/egress-proxy"
# One that accepts connections only on the third look is waited for. (One
# that never does is given two minutes by the clock, too long to wait for
# here.)
# shellcheck disable=SC2016 # expanded when the rule runs
rule 'logs egress-proxy' '
n="$(cat "${PODMAN_STATE}/looks" 2>/dev/null || echo 0)"
echo $((n + 1)) >"${PODMAN_STATE}/looks"
[ "${n}" -lt 2 ] || echo "Accepting HTTP Socket connections"'
run "${wb}" restart-proxy
check "a proxy slow to accept connections is waited for" 0 out "workbench: egress proxy restarted"
assert "looking again until it does" test "$(grep -c 'podman logs egress-proxy' "${STUB_LOG}")" -eq 3
unrule
# One whose log goes on well past the line, more than a pipe holds: read
# through a pipe to grep -q, that failed every look, under pipefail.
rule 'logs egress-proxy' 'echo "Accepting HTTP Socket connections"; head -c 1048576 /dev/zero | tr "\0" x; echo'
run "${wb}" restart-proxy
check "a proxy whose log goes on past the line is seen to accept" 0 out "workbench: egress proxy restarted"
assert "at the first look" test "$(grep -c 'podman logs egress-proxy' "${STUB_LOG}")" -eq 1
unrule
# A log read that fails is no answer, whatever it printed before failing.
rm -f "${PODMAN_STATE}/looks"
# shellcheck disable=SC2016 # expanded when the rule runs
rule 'logs egress-proxy' '
n="$(cat "${PODMAN_STATE}/looks" 2>/dev/null || echo 0)"
echo $((n + 1)) >"${PODMAN_STATE}/looks"
echo "Accepting HTTP Socket connections"
[ "${n}" -ge 1 ]'
run "${wb}" restart-proxy
check "a log read that fails is looked at again" 0 out "workbench: egress proxy restarted"
assert "not taken at its word" test "$(grep -c 'podman logs egress-proxy' "${STUB_LOG}")" -eq 2
unrule
rm "${PODMAN_STATE}/start-logs/egress-proxy" "${PODMAN_STATE}/looks"
run "${wb}" restart-proxy
check "with no workspace, it serves nothing yet" 0 out "workbench: egress proxy restarted, serving: nothing yet"

run "${wb}" restart-broker
check "restart-broker starts the broker again" 0 out "workbench: gh broker restarted"
check "after removing it" 0 calls "podman rm -f -t 5 gh-broker"
check "with the token" 0 calls "podman run -d --name gh-broker"

mkdir -p "${XDG_RUNTIME_DIR}/workbench-key"
echo 1 >"${XDG_RUNTIME_DIR}/workbench-key/key-expires"
run "${wb}" helpers-down
check "helpers-down stops all three" 0 calls "podman rm -f -t 5 gh-broker devcontainer-ssh-agent egress-proxy"
assert "and forgets when the key goes, the key gone with the agent" \
  test ! -e "${XDG_RUNTIME_DIR}/workbench-key/key-expires"
assert "and they are gone" test ! -e "${PODMAN_STATE}/ctr/gh-broker"

# unlock: the key goes into the running agent, for 12 hours, or as many as
# asked up to 48.
run "${wb}" unlock
check "unlock needs the ssh-agent" 1 err "workbench: the ssh-agent is not running; host/workbench up first"
container devcontainer-ssh-agent running
run "${wb}" unlock
check "unlock adds the key for 12 hours" 0 calls \
  "podman exec -it -e SSH_AUTH_SOCK=/sock/agent.sock devcontainer-ssh-agent ssh-add -t 43200 /key/id"
refute "an agent holding the key is kept" "podman rm"
expires="${XDG_RUNTIME_DIR}/workbench-key/key-expires"
assert "when it goes is written for the sessions" test "$(($(cat "${expires}") - $(date +%s)))" -ge 43190
run "${wb}" unlock 48
check "or for as many hours as asked" 0 calls "ssh-add -t 172800 /key/id"
assert "and when it goes with it" test "$(($(cat "${expires}") - $(date +%s)))" -ge 172790
chmod 500 "${XDG_RUNTIME_DIR}/workbench-key"
run "${wb}" unlock
check "an old time it cannot remove is said" 1 err \
  "workbench: could not remove ${expires}; the key is left as it was"
refute "and no key is added, so the old time stays true" "ssh-add"
chmod 700 "${XDG_RUNTIME_DIR}/workbench-key"
rm -f "${expires}"
chmod 500 "${XDG_RUNTIME_DIR}/workbench-key"
run "${wb}" unlock
chmod 700 "${XDG_RUNTIME_DIR}/workbench-key"
check "a time it cannot write is said, and the key is still added" 0 err \
  "workbench: could not write ${expires}; the sessions cannot tell when the key goes"
check "for its own lifetime" 0 calls "ssh-add -t 43200 /key/id"
assert "and the time is left unknown" test ! -e "${expires}"
# One unlock at a time (flock is a stub here): one that cannot get the
# lock in time is given up.
run "${wb}" unlock
check "unlock waits for another, ten minutes at most" 0 calls "flock -w 600"
FLOCK_FAILS=1 run "${wb}" unlock
refute "one that gets no lock adds no key" "ssh-add"
check "and is given up" 1 err \
  "workbench: another unlock has held ${XDG_RUNTIME_DIR}/workbench/unlock.lock too long"
mkdir -p "${XDG_RUNTIME_DIR}/workbench/unlock.lock.d"
mv "${XDG_RUNTIME_DIR}/workbench/unlock.lock" "${XDG_RUNTIME_DIR}/workbench/unlock.lock.bak"
mv "${XDG_RUNTIME_DIR}/workbench/unlock.lock.d" "${XDG_RUNTIME_DIR}/workbench/unlock.lock"
run "${wb}" unlock
check "a lock it cannot open is said, and no key added" 1 err \
  "workbench: could not open ${XDG_RUNTIME_DIR}/workbench/unlock.lock"
rmdir "${XDG_RUNTIME_DIR}/workbench/unlock.lock"
mv "${XDG_RUNTIME_DIR}/workbench/unlock.lock.bak" "${XDG_RUNTIME_DIR}/workbench/unlock.lock"
# What cannot be removed (a folder) stops it too, before any file is made.
rm -f "${expires}"
mkdir "${expires}"
run "${wb}" unlock
check "an old time that is no file is said" 1 err \
  "workbench: could not remove ${expires}; the key is left as it was"
assert "and leaves no temporary file" test ! -e "${expires}.new"
rmdir "${expires}"
for bad in 0 49 12h x; do
  run "${wb}" unlock "${bad}"
  check "but not ${bad}" 1 err "workbench: unlock: hours is a whole number from 1 to 48, not '${bad}'"
done
rule 'exec devcontainer-ssh-agent test -f /key/id' 'exit 1'
run "${wb}" unlock
check "an agent from before, with the key's folder, is started again" 0 calls \
  "podman rm -f -t 3 devcontainer-ssh-agent"
check "with the key itself" 0 calls "-v ${key}:/key/id:ro,Z --entrypoint ssh-agent"
assert "a new agent forgets the old time, then unlock writes the new one" test -s "${expires}"
check "then takes the key" 0 calls "ssh-add -t 43200 /key/id"
unrule

# install-units: a user unit for the helpers at login.
unit="${HOME}/.config/systemd/user/workbench-helpers.service"
run "${wb}" install-units
check "install-units writes the unit" 0 out "workbench: installed ${unit}; it starts the helpers at your next login"
check "and says how to remove it" 0 out "workbench: remove with: systemctl --user disable workbench-helpers.service && rm ${unit}"
check "enabled for your user" 0 calls "systemctl --user enable workbench-helpers.service"
assert "it starts the helpers" grep -qx "ExecStart=${__repo}/host/workbench helpers" "${unit}"
assert "and stops them" grep -qx "ExecStop=${__repo}/host/workbench helpers-down" "${unit}"
assert "under WORKBENCH_ROOT" grep -qx "Environment=WORKBENCH_ROOT=${WORKBENCH_ROOT}" "${unit}"
XDG_CONFIG_HOME="${__scratch}/cfg" run "${wb}" install-units
assert "under XDG_CONFIG_HOME when set" test -f "${__scratch}/cfg/systemd/user/workbench-helpers.service"
SYSTEMCTL_FAILS=1 run "${wb}" install-units
check "a systemctl that fails stops it" 1 calls "systemctl --user daemon-reload"
refute "before enabling anything" "systemctl --user enable"

finish
