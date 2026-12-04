#!/usr/bin/env bash
#
# Tests for images/workbench/bin/worktree-hook, Claude Code's WorktreeCreate
# and WorktreeRemove hooks in a workbench. git is a stub: the repository a
# directory is in, its git directories and origin's default branch come from
# the environment (TOP, COMMON, GIT_DIR_OF, NO_ORIGIN, NOT_GIT). A missing
# COMMON stands for a read only clone, since the tests may run as root, for
# whom every existing path is writable. airlock-worktree is a stub that makes
# the session's clone, and jq one that reads the input with python3.
# shellcheck source=tests/shell-test-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/shell-test-lib.sh"

# The bodies expand when the stubs run, not here.
# shellcheck disable=SC2016
stub git '
if [ "$1" = -C ]; then dir="$2"; shift 2; fi
case "$*" in
  "rev-parse --show-toplevel") [ -z "${NOT_GIT:-}" ] || exit 128; echo "${TOP}" ;;
  "rev-parse --path-format=absolute --git-common-dir") echo "${COMMON}" ;;
  "rev-parse --path-format=absolute --git-dir") [ -z "${NOT_GIT:-}" ] || exit 128; echo "${GIT_DIR_OF}" ;;
  "rev-parse --git-path info/exclude") echo "${EXCLUDE:-.git/info/exclude}" ;;
  "show-ref --verify --quiet refs/heads/"*) [ -n "${BRANCH_EXISTS:-}" ] ;;
  *"worktree list --porcelain -z")
    printf "worktree %s\0\0" ${WORKTREES:-}
    [ -z "${NESTED:-}" ] || printf "worktree %s\0\0" "${NESTED}" ;;
  "symbolic-ref --quiet --short refs/remotes/origin/HEAD") [ -z "${NO_ORIGIN:-}" ] || exit 1; echo origin/main ;;
esac'
# flock logs its call, so a test can wait until the hook is at the lock.
real_flock="$(command -v flock)"
stub flock "exec ${real_flock} \"\$@\""
# shellcheck disable=SC2016
stub airlock-worktree 'mkdir -p "$1/.claude/worktrees/${AIRLOCK_SESSION}/.git"'
# shellcheck disable=SC2016
stub jq 'exec python3 -c "
import json, sys
print(json.load(sys.stdin).get(sys.argv[1], \"\"))
" "$4"'

app="${__scratch}/app"
mkdir -p "${app}/.git" "${__scratch}/writable"
export TOP="${app}"
unset AIRLOCK_SESSION

# at_lock: wait, up to ten seconds, until a hook started in the background
# has asked for the lock.
at_lock() {
  local i
  for ((i = 0; i < 100; i++)); do
    grep --quiet --fixed-strings "flock 9" "${STUB_LOG}" && return
    sleep 0.1
  done
}

# hook ACTION JSON: the hook run with that input.
hook() {
  : >"${STUB_LOG}"
  __status=0
  bash "${__repo}/images/workbench/bin/worktree-hook" "$1" <<<"$2" >"${__scratch}/out" 2>"${__scratch}/err" || __status=$?
}

hook "" "{}"
check "it needs an action" 1 err "worktree-hook: usage: worktree-hook create|remove"

hook create '{"name": "../x", "cwd": "'"${app}"'"}'
check "a name cannot leave the worktrees folder" 1 err "worktree-hook: not a worktree name: '../x'"
NOT_GIT=1 hook create '{"name": "fix", "cwd": "'"${__scratch}"'"}'
check "the agent has to be in a repository" 1 err \
  "worktree-hook: ${__scratch} is not in a git repository; cd into the repository first"

# A writable clone: the worktree goes in place, as Claude Code makes it.
export COMMON="${__scratch}/writable"
hook create '{"name": "fix", "cwd": "'"${app}"'"}'
check "a writable clone gets the worktree in place" 0 out "${app}/.claude/worktrees/fix"
check "on Claude Code's branch, from origin's default branch" 0 calls \
  "git -C ${app} worktree add -b worktree-fix ${app}/.claude/worktrees/fix origin/main"
check "and the clone ignores the folder" 0 calls "git -C ${app} rev-parse --git-path info/exclude"
assert "in its own exclude file" grep -qxF .claude/worktrees/ "${app}/.git/info/exclude"
hook create '{"name": "fix2", "cwd": "'"${app}"'"}'
assert "only once" test "$(grep -cxF .claude/worktrees/ "${app}/.git/info/exclude")" -eq 1
NO_ORIGIN=1 hook create '{"name": "fix3", "cwd": "'"${app}"'"}'
check "with no origin it starts from HEAD" 0 calls "worktree add -b worktree-fix3 ${app}/.claude/worktrees/fix3 HEAD"
BRANCH_EXISTS=1 hook create '{"name": "fix", "cwd": "'"${app}"'"}'
check "a branch left by an earlier worktree is checked out as it is" 0 calls \
  "git -C ${app} worktree add ${app}/.claude/worktrees/fix worktree-fix"
refute "never made again from the base" "worktree add -b"
# While another hook holds the lock, a create waits for it. 8>&-: the
# create must not hold the test's own lock descriptor.
exec 8>"${__scratch}/worktree-hook.lock"
flock 8
: >"${STUB_LOG}"
TMPDIR="${__scratch}" hook create '{"name": "queued", "cwd": "'"${app}"'"}' 8>&- &
creator=$!
at_lock
refute "a create waits while another hook holds the lock" "worktree add"
exec 8>&-
__status=0
wait "${creator}" || __status=$?
check "and goes ahead once it is released" 0 calls \
  "git -C ${app} worktree add -b worktree-queued ${app}/.claude/worktrees/queued origin/main"
mkdir -p "${app}/.claude/worktrees/kept"
touch "${app}/.claude/worktrees/kept/.git"
hook create '{"name": "kept", "cwd": "'"${app}"'"}'
check "one still there is reopened as it is" 0 out "${app}/.claude/worktrees/kept"
refute "without adding it again" "worktree add"
mkdir -p "${__scratch}/elsewhere"
printf 'no-newline' >"${__scratch}/elsewhere/exclude"
EXCLUDE="${__scratch}/elsewhere/exclude" hook create '{"name": "abs", "cwd": "'"${app}"'"}'
assert "an absolute exclude path is used as it is" grep -qxF .claude/worktrees/ "${__scratch}/elsewhere/exclude"
assert "a last line with no newline is kept apart" grep -qx no-newline "${__scratch}/elsewhere/exclude"
# From inside a linked worktree of a writable clone, the new one goes beside
# it, in the clone that owns both, not inside it.
TOP="${app}/.claude/worktrees/fix" COMMON="${app}/.git" hook create '{"name": "beside", "cwd": "'"${app}"'/.claude/worktrees/fix"}'
check "a worktree made from another is its sibling" 0 out "${app}/.claude/worktrees/beside"
# A workbench given only a linked worktree: the main checkout is not there
# to write in (a file in the way stands for it, since the tests may run as
# root), so the new worktree stays inside the one the agent is in.
owner="${__scratch}/owner"
mkdir -p "${owner}/.git" "${owner}/linked"
touch "${owner}/.claude"
TOP="${owner}/linked" COMMON="${owner}/.git" hook create '{"name": "inside", "cwd": "'"${owner}"'/linked"}'
check "with the main checkout not mounted, it stays in the linked one" 0 out "${owner}/linked/.claude/worktrees/inside"
# The owning checkout's folder exists but cannot be written (podman's root
# owns the folders above a mounted worktree). Mode bits only stop a user
# without CAP_DAC_OVERRIDE, which is how make coverage runs the tests.
owner2="${__scratch}/owner2"
mkdir -p "${owner2}/.git" "${owner2}/linked" "${owner2}/.claude/worktrees"
chmod a-w "${owner2}/.claude/worktrees"
if [[ -w "${owner2}/.claude/worktrees" ]]; then
  echo "skip a folder that cannot be written: this user writes anywhere (root with CAP_DAC_OVERRIDE)"
else
  TOP="${owner2}/linked" COMMON="${owner2}/.git" hook create '{"name": "ro", "cwd": "'"${owner2}"'/linked"}'
  check "an owning folder that cannot be written is not used" 0 out "${owner2}/linked/.claude/worktrees/ro"
fi
chmod u+w "${owner2}/.claude/worktrees"

# A read only clone outside a session has nowhere to go.
export COMMON="${__scratch}/read-only"
hook create '{"name": "fix", "cwd": "'"${app}"'"}'
check "a read only clone needs a session" 1 err "worktree-hook: ${app} is read only, and this is not a session"

# In a session: the session's clone first, then the worktree in it.
export AIRLOCK_SESSION=brave-otter
session="${app}/.claude/worktrees/brave-otter"
mkdir -p "${session}"
hook create '{"name": "fix", "cwd": "'"${app}"'"}'
check "a session makes its clone first" 0 calls "airlock-worktree ${app}"
check "and the worktree in that clone" 0 out "${session}/.claude/worktrees/fix"
check "on its own branch" 0 calls "git -C ${session} worktree add -b worktree-fix ${session}/.claude/worktrees/fix origin/main"
hook create '{"name": "two", "cwd": "'"${app}"'"}'
check "a second worktree reuses the clone" 0 out "${session}/.claude/worktrees/two"
refute "without cloning again" "airlock-worktree"
# From inside a linked worktree of the read only main clone, the session's
# folder is still the main clone's.
main2="${__scratch}/main2"
mkdir -p "${main2}/.claude/worktrees/brave-otter" "${main2}/.claude/worktrees/host-wt"
TOP="${main2}/.claude/worktrees/host-wt" COMMON="${main2}/.git" hook create '{"name": "lw", "cwd": "'"${main2}"'/.claude/worktrees/host-wt"}'
check "from a linked worktree, the main clone's session folder is cloned" 0 calls "airlock-worktree ${main2}"
check "and the worktree is made there" 0 out "${main2}/.claude/worktrees/brave-otter/.claude/worktrees/lw"
# A session started from that linked worktree mounted its folder there, and
# that one is used.
mkdir -p "${main2}/.claude/worktrees/host-wt/.claude/worktrees/brave-otter"
TOP="${main2}/.claude/worktrees/host-wt" COMMON="${main2}/.git" hook create '{"name": "own", "cwd": "'"${main2}"'/.claude/worktrees/host-wt"}'
check "a session started from a linked worktree uses the folder it mounted there" 0 calls \
  "airlock-worktree ${main2}/.claude/worktrees/host-wt"

# remove
hook remove '{"worktree_path": "'"${__scratch}/gone"'"}'
check "a worktree already gone is removed" 0 calls ""
wt="${session}/.claude/worktrees/fix"
mkdir -p "${wt}"
NOT_GIT=1 hook remove '{"worktree_path": "'"${wt}"'"}'
check "a folder that is not a worktree is left" 1 err "worktree-hook: ${wt} is not a git worktree; left in place"
export COMMON="${session}/.git" GIT_DIR_OF="${session}/.git"
hook remove '{"worktree_path": "'"${session}"'"}'
check "the session's clone is never removed" 1 err \
  "worktree-hook: ${session} is a clone, not a linked worktree; left in place"
export GIT_DIR_OF="${session}/.git/worktrees/fix"
WORKTREES="${session} /archive${wt}/x ${wt}" hook remove '{"worktree_path": "'"${wt}"'"}'
check "a worktree elsewhere whose path merely contains this one's is no reason to keep it" 0 calls \
  "git --git-dir=${session}/.git worktree remove --force ${wt}"
WORKTREES="${session} ${wt} ${wt}/.claude/worktrees/inner" hook remove '{"worktree_path": "'"${wt}"'"}'
check "one holding another worktree is left" 1 err \
  "worktree-hook: ${wt} holds the worktree ${wt}/.claude/worktrees/inner; remove that first; left in place"
refute "and nothing is removed" "worktree remove"
nl="${session}/.claude/worktrees/new"$'\n'"line"
mkdir -p "${nl}"
NESTED="${nl}/inner" hook remove '{"worktree_path": "'"${nl//$'\n'/\\n}"'"}'
check "a nested worktree is found when the path holds a newline" 1 err "/inner; remove that first; left in place"
refute "and that one is not removed either" "worktree remove"
# While a create holds the lock, a removal waits for it.
exec 8>"${__scratch}/worktree-hook.lock"
flock 8
# 8>&-: the removal must not hold the test's own lock descriptor.
: >"${STUB_LOG}"
TMPDIR="${__scratch}" hook remove '{"worktree_path": "'"${wt}"'"}' 8>&- &
remover=$!
at_lock
refute "a removal waits while another hook holds the lock" "worktree remove"
exec 8>&-
__status=0
wait "${remover}" || __status=$?
check "and goes ahead once it is released" 0 calls \
  "git --git-dir=${session}/.git worktree remove --force ${wt}"
hook remove '{"worktree_path": "'"${wt}"'"}'
check "a linked worktree is removed by its clone" 0 calls \
  "git --git-dir=${session}/.git worktree remove --force ${wt}"

finish
