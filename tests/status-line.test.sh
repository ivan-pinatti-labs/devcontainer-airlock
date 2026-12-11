#!/usr/bin/env bash
#
# Tests for images/workbench/bin/status-line, Claude Code's status line in
# a workbench. jq is a stub that reads the alternatives of its filter
# (`.a.b // .c // empty`) with python3, and git answers BRANCH.
# shellcheck source=tests/shell-test-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/shell-test-lib.sh"

# The body expands when the stub runs, not here.
# shellcheck disable=SC2016
stub jq 'exec python3 -c "
import json, sys
try:
    data = json.load(sys.stdin)
except ValueError:
    sys.exit(5)
for alt in sys.argv[1].split(\" // \"):
    v = data
    for k in alt.strip(\".\").split(\".\"):
        v = v.get(k) if isinstance(v, dict) else None
    if alt != \"empty\" and v is not None:
        print(v)
        break
" "$2"'
# shellcheck disable=SC2016
stub git '[ -n "${BRANCH:-}" ] || exit 128; echo "${BRANCH}"'
unset AIRLOCK_WORKBENCH AIRLOCK_HOST_HOME BRANCH AIRLOCK_KEY_DIR \
  AIRLOCK_ACCOUNT AGENT_POLICY_MODE AIRLOCK_SESSION AIRLOCK_STATUS_COLOR

# line JSON: the status line for that input.
line() {
  : >"${STUB_LOG}"
  __status=0
  bash "${__repo}/images/workbench/bin/status-line" <<<"${1}" >"${__scratch}/out" 2>"${__scratch}/err" || __status=$?
}

line '{}'
check "with nothing to go on, just a name" 0 out "workbench"
line 'not json'
check "input it cannot read is left out, never an error" 0 out "workbench"

export AIRLOCK_WORKBENCH=workbench-claude-s-brave-otter AIRLOCK_HOST_HOME=/home/dev-host
line '{"workspace": {"current_dir": "/home/dev-host/src/app/.claude/worktrees/brave-otter"}, "model": {"display_name": "Opus"}, "effort": {"level": "high"}}'
assert "the workbench, the folder and the model with its effort" \
  grep -qx "workbench-claude-s-brave-otter | ~/src/app/.../brave-otter | Opus, high effort" "${__scratch}/out"
check "the folder's branch is asked for" 0 calls "git -C /home/dev-host/src/app/.claude/worktrees/brave-otter branch --show-current"

BRANCH=feat/x line '{"cwd": "/home/dev-host", "model": {"display_name": "Opus"}}'
assert "the home folder itself is ~, with its branch; a model with no effort" \
  grep -qx "workbench-claude-s-brave-otter | ~ (feat/x) | Opus" "${__scratch}/out"
line '{"cwd": "/home/dev-hostile/src"}'
assert "only the home folder, not one whose name starts the same" \
  grep -qx "workbench-claude-s-brave-otter | /home/dev-hostile/src" "${__scratch}/out"
unset AIRLOCK_HOST_HOME
line '{"cwd": "/home/dev-host/src"}'
assert "with no host home known, the path as it is" \
  grep -qx "workbench-claude-s-brave-otter | /home/dev-host/src" "${__scratch}/out"

# The ssh key's time left, from what unlock wrote.
export AIRLOCK_KEY_DIR="${__scratch}/key"
mkdir -p "${AIRLOCK_KEY_DIR}"
echo "$(($(date +%s) + 3 * 3600 + 60))" >"${AIRLOCK_KEY_DIR}/key-expires"
line '{}'
assert "hours left on the key" grep -qx "workbench-claude-s-brave-otter | ssh key 3h" "${__scratch}/out"
echo "$(($(date +%s) + 600))" >"${AIRLOCK_KEY_DIR}/key-expires"
line '{}'
assert "minutes under an hour" grep -Eqx "workbench-claude-s-brave-otter \| ssh key (9|10)m" "${__scratch}/out"
echo "$(($(date +%s) - 5))" >"${AIRLOCK_KEY_DIR}/key-expires"
line '{}'
assert "locked once past" grep -qx "workbench-claude-s-brave-otter | ssh key locked" "${__scratch}/out"
echo "soon" >"${AIRLOCK_KEY_DIR}/key-expires"
line '{}'
assert "anything else left out" grep -qx "workbench-claude-s-brave-otter" "${__scratch}/out"
echo "08" >"${AIRLOCK_KEY_DIR}/key-expires"
line '{}'
assert "a leading zero is no octal error" grep -qx "workbench-claude-s-brave-otter | ssh key locked" "${__scratch}/out"
rm "${AIRLOCK_KEY_DIR}/key-expires"
mkfifo "${AIRLOCK_KEY_DIR}/key-expires"
line '{}'
assert "a FIFO there is not read" grep -qx "workbench-claude-s-brave-otter" "${__scratch}/out"
assert "and with nothing about the session, one line" test "$(wc -l <"${__scratch}/out")" -eq 1

# The second line: the account, the level and the session.
export AIRLOCK_ACCOUNT=claude-personal AGENT_POLICY_MODE=supervised AIRLOCK_SESSION=brave-otter
line '{}'
assert "the account, the level and the session on a line of their own" \
  diff <(printf '%s\n' "workbench-claude-s-brave-otter" "claude-personal | supervised | session brave-otter") "${__scratch}/out"
AIRLOCK_SESSION='' line '{}'
assert "a workspace's own workbench has no session" grep -qx "claude-personal | supervised" "${__scratch}/out"
AIRLOCK_ACCOUNT='' AGENT_POLICY_MODE='' line '{}'
assert "only what is known" grep -qx "session brave-otter" "${__scratch}/out"

# The color: both lines in it, a name, bright- one, or a palette number.
esc=$'\033'
first=workbench-claude-s-brave-otter
AIRLOCK_STATUS_COLOR=magenta line '{}'
assert "a named color, on both lines" diff <(printf '%s\n' \
  "${esc}[35m${first}${esc}[0m" \
  "${esc}[35m${AIRLOCK_ACCOUNT} | supervised | session brave-otter${esc}[0m") "${__scratch}/out"
AIRLOCK_STATUS_COLOR=black line '{}'
assert "the first name" grep -q "^${esc}\[30m${first}" "${__scratch}/out"
AIRLOCK_STATUS_COLOR=bright-white line '{}'
assert "a bright one" grep -q "^${esc}\[97m${first}" "${__scratch}/out"
AIRLOCK_STATUS_COLOR=208 line '{}'
assert "a palette number" grep -q "^${esc}\[38;5;208m${first}" "${__scratch}/out"
AIRLOCK_STATUS_COLOR=0 line '{}'
assert "palette zero" grep -q "^${esc}\[38;5;0m${first}" "${__scratch}/out"
for bad in 256 007 "1;31" "31m${esc}[5" bright- Red purple; do
  AIRLOCK_STATUS_COLOR="${bad}" line '{}'
  assert "'${bad}' leaves the lines plain" sh -c '! grep -q "$(printf "\033")" "$1"' _ "${__scratch}/out"
done

finish
