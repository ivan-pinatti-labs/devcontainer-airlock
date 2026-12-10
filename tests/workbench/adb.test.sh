#!/usr/bin/env bash
#
# host/workbench and the adb broker: off without WORKBENCH_ADB_SERIAL, and
# with it the one container given the device's USB node, no network, and a
# socket folder per session level that every workbench mounts.
# shellcheck source=tests/workbench/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

touch "${PODMAN_STATE}/secret/gh-devcontainer"
mkdir -p "${HOME}/.ssh/devcontainer" "${XDG_RUNTIME_DIR}/devcontainer-ssh"
touch "${HOME}/.ssh/devcontainer/id_ed25519"
echo "github.com ssh-ed25519 KEY" >"${XDG_RUNTIME_DIR}/devcontainer-ssh/known_hosts"
export WORKBENCH_GH_OWNERS=acme
adb_dir="${XDG_RUNTIME_DIR}/workbench-adb"

# The kernel's USB device list: a hub, and the tablet on bus 3 as device 7.
usb="${__scratch}/usb"
mkdir -p "${usb}/usb3" "${usb}/3-1"
echo HUB >"${usb}/usb3/serial"
echo 003 >"${usb}/usb3/busnum"
echo 001 >"${usb}/usb3/devnum"
echo TAB123 >"${usb}/3-1/serial"
echo 003 >"${usb}/3-1/busnum"
echo 007 >"${usb}/3-1/devnum"
export AIRLOCK_USB_DEVICES="${usb}"

run "${wb}" helpers
check "without a serial the helpers start" 0 out "workbench: helpers up"
refute "and no adb broker" "podman run -d --name adb-broker"
for level in hardened supervised unattended; do
  assert "the ${level} socket folder is made anyway" test -d "${adb_dir}/${level}"
done
assert "readable by you alone" test "$(stat -c %a "${adb_dir}")" = 700

run "${wb}" restart-adb-broker
check "a restart without a serial says none runs" 0 out "workbench: WORKBENCH_ADB_SERIAL is not set, so no adb broker runs"

export WORKBENCH_ADB_SERIAL=TAB123
run "${wb}" restart-adb-broker
check "a serial wants package patterns" 1 err "workbench: WORKBENCH_ADB_SERIAL is set, so set WORKBENCH_ADB_PACKAGES"
WORKBENCH_ADB_PACKAGES=", ," run "${wb}" restart-adb-broker
check "commas alone are no patterns" 1 err "workbench: WORKBENCH_ADB_SERIAL is set, so set WORKBENCH_ADB_PACKAGES"
export WORKBENCH_ADB_PACKAGES='*.debug'

run "${wb}" restart-adb-broker
check "and an image to start" 1 err "workbench: no localhost/airlock-adb-broker:local, so no adb broker"
image localhost/airlock-adb-broker:local sha256:adb

WORKBENCH_ADB_SERIAL=GONE run "${wb}" restart-adb-broker
check "a device that is not connected" 1 err "workbench: no USB device with serial GONE is connected"
refute "starts nothing" "podman run -d --name adb-broker"

run "${wb}" restart-adb-broker
check "with all three, it starts" 0 out "workbench: adb broker restarted"
check "given only the tablet's USB node" 0 calls "--device /dev/bus/usb/003/007"
check "with your groups, its own SELinux type, and no network" 0 calls "--name adb-broker --label workbench.adb=TAB123|*.debug --userns=keep-id:uid=1000,gid=1000 --group-add keep-groups --security-opt label=type:adb_broker_t --security-opt label=level:s0:c555,c666 --network none"
check "with the serial and the patterns" 0 calls "-e ADB_BROKER_SERIAL=TAB123 -e ADB_BROKER_PACKAGES=*.debug"
check "a socket folder per level" 0 calls "-v ${adb_dir}/supervised:/run/adb-broker/supervised:Z"
check "and its key on a volume of its own" 0 calls "-v adb-broker-keys:/var/lib/adb-broker:U"
check "made once" 0 calls "podman volume create adb-broker-keys"

run "${wb}" helpers
check "helpers with it running" 0 out "workbench: helpers up"
refute "leave it running" "podman run -d --name adb-broker"

WORKBENCH_ADB_PACKAGES='dev.example.*' run "${wb}" helpers
check "other package patterns replace it" 0 err "workbench: the adb broker ran with other settings than WORKBENCH_ADB_SERIAL and WORKBENCH_ADB_PACKAGES now, so it is replaced"
check "on the new ones" 0 calls "-e ADB_BROKER_PACKAGES=dev.example.*"

rule 'rm -f -t 5 adb-broker' 'exit 1'
WORKBENCH_ADB_SERIAL='' run "${wb}" restart-adb-broker
check "a broker that will not go is said, not reported stopped" 1 err "workbench: could not remove the adb broker, which still holds the device; podman rm -f adb-broker"
assert "nor said stopped" test "$(grep -c 'adb broker is stopped' "${__scratch}/err")" -eq 0
unrule

WORKBENCH_ADB_SERIAL='' run "${wb}" helpers
check "unsetting the serial stops it" 0 err "workbench: WORKBENCH_ADB_SERIAL is unset, so the adb broker is stopped"
check "removing it" 0 calls "podman rm -f -t 5 adb-broker"
run "${wb}" restart-adb-broker
check "and a restart brings it back" 0 out "workbench: adb broker restarted"

WORKBENCH_ADB_SERIAL='' run "${wb}" restart-adb-broker
check "a restart with the serial unset stops it too" 0 err "workbench: WORKBENCH_ADB_SERIAL is unset, so the adb broker is stopped"
run "${wb}" restart-adb-broker

gone adb-broker
rm -f "${PODMAN_STATE}/img/localhost_airlock-adb-broker_local"
run "${wb}" helpers
check "one that cannot start leaves the other helpers up" 0 out "workbench: helpers up"
check "and says adb reaches no device" 0 err "workbench: the adb broker did not start, so adb in a workbench reaches no device"

# podman refuses to start it: the SELinux type is unknown before the module.
image localhost/airlock-adb-broker:local sha256:adb
rule 'run -d --name adb-broker *' 'exit 125'
run "${wb}" restart-adb-broker
check "a broker podman cannot start names the policy to install" 1 err \
  "workbench: the adb broker could not start; on an SELinux host, install its policy once: sudo semodule -i"
unrule

# Started, then stopped at once on a setting the broker refuses.
image localhost/airlock-adb-broker:local sha256:adb
touch "${PODMAN_STATE}/dies/adb-broker"
echo "adb-broker: set ADB_BROKER_PACKAGES" >"${PODMAN_STATE}/start-logs/adb-broker"
run "${wb}" restart-adb-broker
check "a broker that stops at once is no restart" 1 err "workbench: the adb broker did not start; podman logs adb-broker"
check "with what it said" 1 err "adb-broker: set ADB_BROKER_PACKAGES"
rm -f "${PODMAN_STATE}/dies/adb-broker" "${PODMAN_STATE}/start-logs/adb-broker"

# Running, but not listening yet: waited for, then given up on.
echo "adb-broker: starting" >"${PODMAN_STATE}/start-logs/adb-broker"
run "${wb}" restart-adb-broker
check "a broker that never listens is no restart either" 1 err "workbench: the adb broker did not start; podman logs adb-broker"
rm -f "${PODMAN_STATE}/start-logs/adb-broker"

# A new device that is not plugged in leaves no broker on the old one.
run "${wb}" restart-adb-broker
WORKBENCH_ADB_SERIAL=PHONE9 run "${wb}" helpers
check "a new serial removes the old broker first" 0 calls "podman rm -f -t 5 adb-broker"
check "and says the new device is missing" 0 err "workbench: no USB device with serial PHONE9 is connected"
refute "starting none on the old one" "podman run -d --name adb-broker"

run "${wb}" helpers-down
check "helpers-down removes it with the others" 0 calls "review-broker adb-broker"

# Another adb server holding the tablet: the broker still starts, and the
# restart says which process keeps the device from it.
proc="${__scratch}/proc"
mkdir -p "${proc}/4242/fd" "${proc}/77/fd" "${proc}/88/fd" "${proc}/99/fd"
ln -s /dev/bus/usb/003/007 "${proc}/4242/fd/3"
ln -s /dev/bus/usb/003/007 "${proc}/4242/fd/9"
echo adb >"${proc}/4242/comm"
printf 'adb\0--token=SECRET\0server\0' >"${proc}/4242/cmdline"
ln -s /dev/bus/usb/003/001 "${proc}/77/fd/4"
echo something-else >"${proc}/77/comm"
# 88 ended after the walk found it: no name left.
ln -s /dev/bus/usb/003/007 "${proc}/88/fd/5"
# 99 names itself to look like two holders.
ln -s /dev/bus/usb/003/007 "${proc}/99/fd/6"
printf 'x\n1 \033[2J init\n' >"${proc}/99/comm"
# 66 has a name in another script, which leaves no ASCII.
mkdir -p "${proc}/66/fd"
ln -s /dev/bus/usb/003/007 "${proc}/66/fd/7"
printf '\xe6\x8e\xa2\xe6\xb8\xac\n' >"${proc}/66/comm"
export AIRLOCK_PROC_DIR="${proc}"
run "${wb}" restart-adb-broker
check "a device held elsewhere still starts the broker" 0 out "workbench: adb broker restarted"
check "and says another process has it open" 0 err "workbench: /dev/bus/usb/003/007 is open in other processes too"
check "naming it" 0 err "  4242 adb"
assert "once, though it holds the node twice" test "$(grep -c '^  4242 ' "${__scratch}/err")" = 1
assert "by name, never its arguments" test "$(grep -c SECRET "${__scratch}/err")" = 0
assert "and not a process holding another device" test "$(grep -c something-else "${__scratch}/err")" = 0
assert "nor one that has ended" test "$(grep -c '^  88' "${__scratch}/err")" = 0
check "a name is kept to one printable line" 0 err "  99 x1 [2J init"
assert "so it names no other process" test "$(grep -c '^  1 ' "${__scratch}/err")" = 0
check "a name with nothing printable still shows" 0 err "  66 (a name with no ASCII to print)"
check "with nobody to ask, how to stop the adb server" 0 err "workbench: an adb server keeps the device from the adb broker, which then lists none: stop it (adb kill-server where it runs, or kill 4242), then make adb-broker-restart (or host/workbench restart-adb-broker)"
assert "and nothing is asked" test "$(grep -c '\[Y/n\]' "${__scratch}/err")" = 0

# At a terminal it asks; the kill is recorded, and the process goes.
cat >"${__scratch}/kill" <<KILL
#!/usr/bin/env bash
echo "kill \$*" >>"${__scratch}/killed"
rm -rf "${proc}/\$1"
KILL
chmod +x "${__scratch}/kill"
export AIRLOCK_KILL="${__scratch}/kill" WORKBENCH_ASK=1
run "${wb}" stop-adb-broker
run "${wb}" helpers <<<""
check "helpers start the broker and say who holds the device" 0 err "workbench: an adb server keeps the device from the adb broker, which then lists none"
assert "helpers never ask: up and a session start hold the state lock" test "$(grep -c '\[Y/n\]' "${__scratch}/err")" = 0
assert "nor kill" test ! -e "${__scratch}/killed"
run "${wb}" restart-adb-broker <<<"n"
check "a restart asks first" 0 err "workbench: an adb server keeps the device from the adb broker. Stop it (kill 4242)? [Y/n]"
check "no leaves it" 0 err "workbench: left running: 4242, so adb in a workbench finds no device until it stops (then make adb-broker-restart (or host/workbench restart-adb-broker))"
assert "nothing killed" test ! -e "${__scratch}/killed"
check "and starts the broker anyway" 0 out "workbench: adb broker restarted"
run "${wb}" restart-adb-broker </dev/null
check "no answer at all is no" 0 err "workbench: left running"
assert "nothing killed then either" test ! -e "${__scratch}/killed"
run "${wb}" restart-adb-broker <<<""
check "Enter stops it" 0 err "workbench: stopped 4242"
assert "the adb server only, not the others holding the node" test "$(cat "${__scratch}/killed")" = "kill 4242"
check "then starts the broker" 0 out "workbench: adb broker restarted"
rm -f "${__scratch}/killed"

# One that will not go is said, with the harder kill.
mkdir -p "${proc}/5150/fd"
ln -s /dev/bus/usb/003/007 "${proc}/5150/fd/3"
echo adb >"${proc}/5150/comm"
printf '#!/usr/bin/env bash\necho "kill $*" >>"%s/killed"\n' "${__scratch}" >"${__scratch}/kill"
run "${wb}" stop-adb-broker
run "${wb}" start-adb-broker <<<"y"
check "a start asks too, and a server that outlives the kill is said" 0 err "workbench: an adb server still holds the device: 5150; kill 5150 (kill -9 if it stays), then make adb-broker-restart"
rm -rf "${proc}/5150" "${__scratch}/killed"

# What changes while the prompt waits: the answer is given by a writer that
# waits for the question, on an error file emptied first so an earlier
# question cannot set it off.
answer_after() {
  rm -f "${__scratch}/answer"
  mkfifo "${__scratch}/answer"
  : >"${__scratch}/err"
  (
    for _ in $(seq 100); do
      grep -qF '[Y/n]' "${__scratch}/err" 2>/dev/null && break
      sleep 0.05
    done
    eval "$1"
    echo "${2:-}"
  ) >"${__scratch}/answer" &
}

# One that ends while the prompt waits is not killed, nor one that comes.
mkdir -p "${proc}/6060/fd"
ln -s /dev/bus/usb/003/007 "${proc}/6060/fd/3"
echo adb >"${proc}/6060/comm"
answer_after 'rm -rf "${proc}/6060"; mkdir -p "${proc}/6161/fd"; ln -s /dev/bus/usb/003/007 "${proc}/6161/fd/3"; echo adb >"${proc}/6161/comm"'
run "${wb}" restart-adb-broker <"${__scratch}/answer"
wait
check "one gone before the answer is not killed, and one come since is said" 0 err "workbench: an adb server still holds the device: 6161; kill 6161 (kill -9 if it stays)"
assert "nor one the prompt did not name" test ! -e "${__scratch}/killed"
rm -rf "${proc}/6161"
mkdir -p "${proc}/6060/fd"
ln -s /dev/bus/usb/003/007 "${proc}/6060/fd/3"
echo adb >"${proc}/6060/comm"
answer_after 'rm -rf "${proc}/6060"; mkdir -p "${proc}/6161/fd"; ln -s /dev/bus/usb/003/007 "${proc}/6161/fd/3"; echo adb >"${proc}/6161/comm"' n
run "${wb}" restart-adb-broker <"${__scratch}/answer"
wait
check "a no names the one holding it now too" 0 err "workbench: left running: 6161, so adb in a workbench finds no device"
rm -rf "${proc}/6161"
mkdir -p "${proc}/6060/fd"
ln -s /dev/bus/usb/003/007 "${proc}/6060/fd/3"
echo adb >"${proc}/6060/comm"
answer_after 'rm -rf "${proc}/6060"' n
run "${wb}" restart-adb-broker <"${__scratch}/answer"
wait
check "and says when none holds it any more" 0 err "workbench: no adb server holds the device now"

# The tablet plugged in again while the prompt waits: the broker gets its
# new node.
mkdir -p "${proc}/6262/fd"
ln -s /dev/bus/usb/003/007 "${proc}/6262/fd/3"
echo adb >"${proc}/6262/comm"
answer_after 'rm -rf "${proc}/6262"; echo 008 >"${usb}/3-1/devnum"; mkdir -p "${proc}/6464/fd"; ln -s /dev/bus/usb/003/008 "${proc}/6464/fd/3"; echo adb >"${proc}/6464/comm"'
run "${wb}" restart-adb-broker <"${__scratch}/answer"
wait
check "plugged in again while asked, it starts on the new node" 0 calls "--device /dev/bus/usb/003/008"
check "naming who holds the new node" 0 err "workbench: /dev/bus/usb/003/008 is open in other processes too"
check "as a hint, not asked about" 0 err "stop it (adb kill-server where it runs, or kill 6464)"
assert "and not killed" test ! -e "${__scratch}/killed"
rm -rf "${proc}/6464"
# Plugged in again with nobody on the new node: nothing more to say.
echo 007 >"${usb}/3-1/devnum"
mkdir -p "${proc}/6565/fd"
ln -s /dev/bus/usb/003/007 "${proc}/6565/fd/3"
echo adb >"${proc}/6565/comm"
answer_after 'rm -rf "${proc}/6565"; echo 008 >"${usb}/3-1/devnum"'
run "${wb}" restart-adb-broker <"${__scratch}/answer"
wait
check "plugged in again with no holder, it starts on the new node" 0 calls "--device /dev/bus/usb/003/008"
assert "saying nothing of it" test "$(grep -c '003/008 is open' "${__scratch}/err")" = 0
assert "asking once only" test "$(grep -c '\[Y/n\]' "${__scratch}/err")" = 1
assert "and killing nothing" test ! -e "${__scratch}/killed"
echo 007 >"${usb}/3-1/devnum"
answer_after 'rm -rf "${usb}/3-1" "${proc}/6363"'
mkdir -p "${proc}/6363/fd"
ln -s /dev/bus/usb/003/007 "${proc}/6363/fd/3"
echo adb >"${proc}/6363/comm"
run "${wb}" restart-adb-broker <"${__scratch}/answer"
wait
check "and an unplug while asked starts nothing" 1 err "workbench: no USB device with serial TAB123 is connected any more"
mkdir -p "${usb}/3-1"
echo TAB123 >"${usb}/3-1/serial"
echo 003 >"${usb}/3-1/busnum"
echo 007 >"${usb}/3-1/devnum"
rm -rf "${proc}/6363" "${__scratch}/answer"

# Holders with no adb server among them: nothing to stop, nothing asked. A
# name only starting with adb is not one, nor one that only shows as adb
# once its control bytes are filtered out, or its newlines.
mkdir -p "${proc}/7070/fd" "${proc}/8080/fd" "${proc}/8181/fd"
ln -s /dev/bus/usb/003/007 "${proc}/7070/fd/3"
echo "adb helper" >"${proc}/7070/comm"
ln -s /dev/bus/usb/003/007 "${proc}/8080/fd/3"
printf 'a\001db\n' >"${proc}/8080/comm"
ln -s /dev/bus/usb/003/007 "${proc}/8181/fd/3"
printf 'adb\n\n' >"${proc}/8181/comm"
run "${wb}" restart-adb-broker <<<""
check "none an adb server" 0 err "workbench: none is an adb server. A browser tab using WebUSB adb keeps the device from the adb broker too"
check "though one shows as adb" 0 err "  8080 adb"
check "and one more ends in a newline" 0 err "  8181 adb"
assert "so no question" test "$(grep -c '\[Y/n\]' "${__scratch}/err")" = 0
rm -rf "${proc}/8080" "${proc}/8181"

# No answer within the time is no.
mkdir -p "${proc}/9090/fd"
ln -s /dev/bus/usb/003/007 "${proc}/9090/fd/3"
echo adb >"${proc}/9090/comm"
rm -f "${__scratch}/answer"
mkfifo "${__scratch}/answer"
sleep 4 >"${__scratch}/answer" &
AIRLOCK_ASK_SECONDS=1 run "${wb}" restart-adb-broker <"${__scratch}/answer"
check "no answer in time is no" 0 err "workbench: left running: 9090"
assert "nothing killed on a timeout" test ! -e "${__scratch}/killed"
wait
rm -f "${__scratch}/answer"
unset AIRLOCK_KILL WORKBENCH_ASK

# At a real terminal, with no override, it asks.
printf 'n\n' | script -qec "bash ${wb} restart-adb-broker" /dev/null >"${__scratch}/tty" 2>&1 || true
assert "a terminal is asked" grep -qF 'Stop it (kill 9090)? [Y/n]' "${__scratch}/tty"
assert "and its no is taken" grep -qF 'workbench: left running: 9090' "${__scratch}/tty"
rm -rf "${proc}/9090"

rm "${proc}/88/fd/5" "${proc}/99/fd/6" "${proc}/66/fd/7" "${proc}/7070/fd/3"
run "${wb}" restart-adb-broker
check "with nothing else holding it" 0 out "workbench: adb broker restarted"
assert "nothing is said" test "$(grep -c 'open in other processes' "${__scratch}/err")" = 0
unset AIRLOCK_PROC_DIR

run "${wb}" stop-adb-broker
check "stop removes it" 0 out "workbench: adb broker stopped"
check "with podman" 0 calls "podman rm -f -t 5 adb-broker"
run "${wb}" start-adb-broker
check "start brings it up" 0 out "workbench: adb broker running"
check "on the device" 0 calls "--device /dev/bus/usb/003/007"
run "${wb}" start-adb-broker
check "a second start leaves it running" 0 out "workbench: adb broker running"
refute "starting no other" "podman run -d --name adb-broker"
WORKBENCH_ADB_SERIAL='' run "${wb}" start-adb-broker
check "start with no serial says none runs" 0 out "workbench: WORKBENCH_ADB_SERIAL is not set, so no adb broker runs"
run "${wb}" start-adb-broker
rule 'rm -f -t 5 adb-broker' 'exit 1'
run "${wb}" stop-adb-broker
check "a broker that will not go is said" 1 err "workbench: could not remove the adb broker, which may still hold the device; podman rm -f adb-broker"
unrule

finish
