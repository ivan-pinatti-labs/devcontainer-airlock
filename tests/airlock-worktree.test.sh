#!/usr/bin/env bash
#
# Tests for images/workbench/bin/airlock-worktree. git is a stub: `clone`
# makes the destination a repository, and origin's default branch is known
# as origin/main, or found only by `remote set-head` (origin/trunk), and
# `grep` finds no Git LFS filter until the stub of the last section.
# l2-hooks-install is a stub too.
# shellcheck source=tests/shell-test-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/shell-test-lib.sh"

# The bodies expand when the stubs run, not here.
# shellcheck disable=SC2016
stub git '
if [ "$1" = -C ]; then shift 2; fi
case "$*" in
  "remote get-url origin") [ -z "${NO_ORIGIN:-}" ] || exit 2; echo https://example.com/app.git ;;
  "grep "*) exit 1 ;;
  "clone "*) mkdir -p "${5}/.git" ;;
  "symbolic-ref --quiet --short refs/remotes/origin/HEAD") echo origin/main ;;
  "symbolic-ref --short refs/remotes/origin/HEAD") echo origin/trunk ;;
  "branch --show-current") echo taken ;;
esac'
stub l2-hooks-install

src="${__scratch}/src"
app="${src}/app"
dest="${app}/.claude/worktrees/brave-otter"
mkdir -p "${app}/.git" "${dest}"
cd "${src}"
unset AIRLOCK_SESSION

run images/workbench/bin/airlock-worktree app
check "only in a session" 1 err "airlock-worktree: not in a session; host/workbench session start (make claude) starts one"
export AIRLOCK_SESSION=brave-otter
run images/workbench/bin/airlock-worktree
check "a repository is needed" 1 err "airlock-worktree: usage: airlock-worktree REPO [BRANCH]"
run images/workbench/bin/airlock-worktree nowhere
check "one that exists" 1 err "airlock-worktree: no repository nowhere (looked for ${src}/nowhere)"
AIRLOCK_WORKSPACE="${__scratch}/ws" run images/workbench/bin/airlock-worktree nowhere
check "here and in the workspace" 1 err \
  "airlock-worktree: no repository nowhere (looked for ${src}/nowhere ${__scratch}/ws/nowhere)"
mkdir -p "${src}/notes"
run images/workbench/bin/airlock-worktree notes
check "and is a git repository" 1 err "airlock-worktree: ${src}/notes is not a git repository"
mkdir -p "${src}/other/.git"
run images/workbench/bin/airlock-worktree "${src}/other"
check "the session must cover it" 1 err \
  "airlock-worktree: ${src}/other/.claude/worktrees/brave-otter is missing: the session mounts it at start, so this session does not cover ${src}/other"
touch "${dest}/stray"
run images/workbench/bin/airlock-worktree app
check "its folder must be empty" 1 err "airlock-worktree: ${dest} is not empty"
rm "${dest}/stray"
NO_ORIGIN=1 run images/workbench/bin/airlock-worktree app
check "and the repository needs an origin" 1 err "airlock-worktree: ${app} has no origin remote"

run images/workbench/bin/airlock-worktree app
check "it clones the repository by name, into the session's folder" 0 out \
  "airlock-worktree: ${dest} on brave-otter, from origin/main"
check "with its own objects" 0 calls "git clone --quiet --no-hardlinks ${app} ${dest}"
check "origin the main clone's remote" 0 calls "git remote set-url origin https://example.com/app.git"
check "fetched" 0 calls "git fetch --quiet origin"
check "the session's branch from origin's default branch" 0 calls "git switch --quiet -c brave-otter --no-track origin/main"
refute "with no hooks to install" "l2-hooks-install"
refute "and a remote that is not GitHub over https keeps its push URL" "set-url --push"

# A name not found where the shell is, from inside another clone, is looked
# up in the workspace.
rm -r "${dest}"
mkdir -p "${dest}"
cd "${src}/other"
AIRLOCK_WORKSPACE="${src}" run images/workbench/bin/airlock-worktree app
check "a name is found in the workspace" 0 out "airlock-worktree: ${dest} on brave-otter, from origin/main"
# A folder of that name that is not a repository does not hide it.
mkdir "${src}/other/app"
rm -r "${dest}"
mkdir -p "${dest}"
AIRLOCK_WORKSPACE="${src}" run images/workbench/bin/airlock-worktree app
check "a repository wins over a plain folder" 0 out "airlock-worktree: ${dest} on brave-otter, from origin/main"
# A relative path means that path only, never the workspace's namesake.
AIRLOCK_WORKSPACE="${src}" run images/workbench/bin/airlock-worktree ./app
check "a relative path is not looked up in the workspace" 1 err \
  "airlock-worktree: ${src}/other/app is not a git repository"
rmdir "${src}/other/app"
AIRLOCK_WORKSPACE="${src}" run images/workbench/bin/airlock-worktree sub/app
check "nor is one with a folder in it" 1 err \
  "airlock-worktree: no repository sub/app (looked for ${src}/other/sub/app)"
cd "${src}"

run images/workbench/bin/airlock-worktree app
check "a second time, the clone is there" 1 err "airlock-worktree: ${dest} already holds a clone (branch taken)"

rm -r "${dest}"
mkdir -p "${dest}"
cd "${app}"
# This clone brings a pre-commit configuration with it.
echo 'repos: []' >"${__scratch}/config"
# shellcheck disable=SC2016
stub git '
if [ "$1" = -C ]; then shift 2; fi
case "$*" in
  "remote get-url origin") echo https://example.com/app.git ;;
  "grep "*) exit 1 ;;
  "clone "*) mkdir -p "${5}/.git"; cp "${CONFIG}" "${5}/.pre-commit-config.yaml" ;;
  "symbolic-ref --quiet --short refs/remotes/origin/HEAD") exit 1 ;;
  "symbolic-ref --short refs/remotes/origin/HEAD") echo origin/trunk ;;
esac'
CONFIG="${__scratch}/config" run images/workbench/bin/airlock-worktree "${app}" feat/x
check "a branch of its own name, from a default branch found now" 0 out \
  "airlock-worktree: ${dest} on feat/x, from origin/trunk"
check "asking origin for it" 0 calls "git remote set-head origin --auto"
check "the hooks installed, to run in L2" 0 calls "l2-hooks-install"

# A GitHub https remote fetches over https and pushes over ssh.
for remote in https://github.com/acme/app.git https://github.com/acme/app; do
  rm -r "${dest}"
  mkdir -p "${dest}"
  # shellcheck disable=SC2016
  stub git '
if [ "$1" = -C ]; then shift 2; fi
case "$*" in
  "remote get-url origin") echo "${REMOTE}" ;;
  "grep "*) exit 1 ;;
  "clone "*) mkdir -p "${5}/.git" ;;
  "symbolic-ref --quiet --short refs/remotes/origin/HEAD") echo origin/main ;;
esac'
  REMOTE="${remote}" run images/workbench/bin/airlock-worktree "${app}"
  check "${remote} keeps fetching over https" 0 calls "git remote set-url origin ${remote}"
  check "${remote} pushes over ssh" 0 calls "git remote set-url --push origin git@github.com:acme/app.git"
  check "${remote} says so" 0 out \
    "airlock-worktree: origin fetches from ${remote} and pushes to git@github.com:acme/app.git"
done

# A fetch that fails (no network, a locked ssh agent) leaves the clone behind,
# and it has its hooks already: they go in before the fetch.
rm -r "${dest}"
mkdir -p "${dest}"
# shellcheck disable=SC2016
stub git '
if [ "$1" = -C ]; then shift 2; fi
case "$*" in
  "remote get-url origin") echo https://example.com/app.git ;;
  "grep "*) exit 1 ;;
  "clone "*) mkdir -p "${5}/.git"; cp "${CONFIG}" "${5}/.pre-commit-config.yaml" ;;
  "fetch --quiet origin") exit 128 ;;
esac'
CONFIG="${__scratch}/config" run images/workbench/bin/airlock-worktree "${app}"
check "a failed fetch says where the clone is" 1 err \
  "airlock-worktree: the clone is in ${dest}, with its hooks, but fetching https://example.com/app.git failed; fix that and run git fetch there"
check "and its hooks were installed first" 1 calls "l2-hooks-install"

# A repository that keeps files in Git LFS. The stub answers `git grep` for
# the lfs filter in the tree (LFS) and `git log` for it in the history
# (LFS_HISTORY), and lists FILES as LFS files, whose content is here once a
# pull from the main clone's store (STORE_PULL) or from origin (ORIGIN_PULL)
# went through; one from origin that fails says nothing when SILENT is set.
# It logs whether smudging was skipped, copies CONFIG in as the clone's
# .pre-commit-config.yaml, fails the fetch when FETCH_FAILS is set, takes it
# away on the switch when DROP_CONFIG is (a branch without one), gives
# HOOKS as the clone's hooks folder and ORIGIN, when set, as origin's URL,
# whose LFS endpoint git lfs env reports unless ENDPOINT names another (it fails when ENV_FAILS is set).
# l2-hooks-install leaves a pre-push hook of its own there.
export STATE="${__scratch}/state" HOOKS="${__scratch}/hooks"
mkdir -p "${STATE}" "${HOOKS}"
# shellcheck disable=SC2016
stub l2-hooks-install 'echo "# Installed by l2-hooks-install" >"${HOOKS}/pre-push"'
# shellcheck disable=SC2016
stub git '
if [ "$1" = -C ]; then shift 2; fi
case "$*" in
  "remote get-url origin") echo "${ORIGIN:-https://github.com/acme/app.git}" ;;
  "grep "*) [ -n "${LFS:-}" ] ;;
  "log "*) [ -z "${LFS_HISTORY:-}" ] || echo 1234 ;;
  "clone "*)
    echo "smudge skipped: ${GIT_LFS_SKIP_SMUDGE:-no}" >>"${STUB_LOG}"
    mkdir -p "${5}/.git"
    [ -z "${CONFIG:-}" ] || cp "${CONFIG}" "${5}/.pre-commit-config.yaml" ;;
  "fetch --quiet origin") [ -z "${FETCH_FAILS:-}" ] ;;
  "switch "*)
    echo "smudge skipped: ${GIT_LFS_SKIP_SMUDGE:-no}" >>"${STUB_LOG}"
    [ -z "${DROP_CONFIG:-}" ] || rm .pre-commit-config.yaml ;;
  "symbolic-ref --quiet --short refs/remotes/origin/HEAD") echo origin/main ;;
  "rev-parse --git-path hooks") echo "${HOOKS}" ;;
  "rev-parse --path-format=absolute --git-common-dir") echo /main/store ;;
  "lfs ls-files --name-only") printf "%s\n" ${FILES:-} ;;
  "lfs ls-files")
    [ -e "${STATE}/pulled" ] && mark="*" || mark="-"
    for f in ${FILES:-}; do echo "0123456789 ${mark} ${f}"; done ;;
  "-c lfs.url=file:///main/store lfs pull")
    echo "smudge skipped: ${GIT_LFS_SKIP_SMUDGE:-no}" >>"${STUB_LOG}"
    if [ -n "${STORE_PULL:-}" ]; then touch "${STATE}/pulled"; else echo "remote missing object" >&2; exit 2; fi ;;
  "lfs env") [ -z "${ENV_FAILS:-}" ] || exit 2; echo "Endpoint=${ENDPOINT:-${ORIGIN:-https://github.com/acme/app.git}/info/lfs} (auth=none)" ;;
  "lfs pull")
    if [ -n "${ORIGIN_PULL:-}" ]; then touch "${STATE}/pulled"; else [ -n "${SILENT:-}" ] || echo "batch request: exit status 255" >&2; exit 2; fi ;;
esac'
fresh() {
  rm -r "${dest}"
  mkdir -p "${dest}"
  rm -f "${STATE}/pulled" "${HOOKS}/pre-push"
}

fresh
run images/workbench/bin/airlock-worktree "${app}"
refute "a repository without Git LFS gets no Git LFS hooks" "git lfs update"
refute "nor an LFS URL" "lfsurl"
refute "nor a pull" "lfs pull"

fresh
LFS=1 run images/workbench/bin/airlock-worktree "${app}"
check "with no pre-commit hooks, Git LFS's own are installed" 0 calls "git lfs update"
check "Git LFS asks GitHub over ssh too, for origin" 0 calls \
  "git config remote.origin.lfsurl git@github.com:acme/app.git"
check "the clone skips smudging" 0 calls "smudge skipped: 1"
refute "and with no LFS files yet, nothing is pulled" "lfs pull"

fresh
LFS_HISTORY=1 run images/workbench/bin/airlock-worktree "${app}"
check "a history that used Git LFS gets its hooks" 0 calls "git lfs update"
check "looked for in every commit" 0 calls \
  "git log --all --full-history -G ^[[:space:]]*[^#[:space:]].*[[:space:]]filter=lfs --format=%H -n 1 -- .gitattributes */.gitattributes"

fresh
ORIGIN=https://example.com/app.git LFS=1 run images/workbench/bin/airlock-worktree "${app}"
check "an origin not on GitHub gets Git LFS's hooks" 0 calls "git lfs update"
refute "but no ssh LFS URL" "lfsurl"

fresh
echo "#!/bin/sh" >"${HOOKS}/pre-push"
LFS=1 run images/workbench/bin/airlock-worktree "${app}"
refute "a pre-push hook of another's already there is kept" "git lfs update"

fresh
LFS=1 FILES="a.wav b.wav" STORE_PULL=1 run images/workbench/bin/airlock-worktree "${app}"
check "LFS content comes from the main clone's store" 0 calls \
  "git -c lfs.url=file:///main/store lfs pull"
check "smudging again, for the branch checked out" 0 calls "smudge skipped: no"
refute "and not from origin when that store had it" "git lfs pull"
assert "nothing is reported missing" test ! -s "${__scratch}/err"

fresh
LFS=1 FILES="a.wav" ORIGIN_PULL=1 run images/workbench/bin/airlock-worktree "${app}"
check "what the store lacks comes from origin" 0 calls "git lfs pull"
assert "and is not reported missing" test ! -s "${__scratch}/err"

fresh
LFS=1 FILES="a.wav b.wav" run images/workbench/bin/airlock-worktree "${app}"
check "content found nowhere leaves the clone made" 0 out \
  "airlock-worktree: ${dest} on brave-otter, from origin/main"
check "and names the files left as pointers" 0 err "  a.wav"
check "every one of them" 0 err "  b.wav"
check "with what origin said" 0 err "  batch request: exit status 255"
check "and what to run then" 0 err "once origin can serve them, run git lfs pull in ${dest}"
check "naming the egress set a GitHub origin needs" 0 err "only the github-lfs egress set allows"
check "and where to restart the session from, the main clone" 0 err "on the host in ${app}, start a new session"

fresh
ORIGIN=https://example.com/app.git LFS=1 FILES="a.wav" run images/workbench/bin/airlock-worktree "${app}"
check "an origin not on GitHub still names the files" 0 err "  a.wav"
assert "but not GitHub's egress set" test "$(grep -c "github-lfs" "${__scratch}/err")" -eq 0

fresh
ENDPOINT=https://lfs.example.com/x LFS=1 FILES="a.wav" run images/workbench/bin/airlock-worktree "${app}"
check "a GitHub origin whose .lfsconfig names another LFS server names the files" 0 err "  a.wav"
assert "and not GitHub's egress set, which would not reach that server" \
  test "$(grep -c "github-lfs" "${__scratch}/err")" -eq 0

fresh
ENDPOINT=https://github.com:443/acme/app.git/info/lfs LFS=1 FILES="a.wav" run images/workbench/bin/airlock-worktree "${app}"
check "GitHub named with its https port is GitHub" 0 err "only the github-lfs egress set allows"

fresh
ENV_FAILS=1 LFS=1 FILES="a.wav" run images/workbench/bin/airlock-worktree "${app}"
check "a git lfs env that fails still names the files" 0 err "  a.wav"
check "and what to run then" 0 err "once origin can serve them, run git lfs pull in ${dest}"
assert "with no guess at the set" test "$(grep -c "github-lfs" "${__scratch}/err")" -eq 0

fresh
LFS=1 FILES="a.wav" SILENT=1 run images/workbench/bin/airlock-worktree "${app}"
check "an origin that failed saying nothing still names the files" 0 err "  a.wav"
assert "with no empty report of what it said" test "$(grep -c "origin said" "${__scratch}/err")" -eq 0

fresh
LFS=1 FETCH_FAILS=1 run images/workbench/bin/airlock-worktree "${app}"
check "a failed fetch says the LFS files are pointers until a pull" 1 err \
  "run git fetch there, and git lfs pull once on a branch: the files kept in Git LFS are pointers until then"

# With a pre-commit configuration, the push hook is l2-hooks-install's: run
# again on the session's branch when the one cloned had no Git LFS hook.
fresh
CONFIG="${__scratch}/config" LFS=1 run images/workbench/bin/airlock-worktree "${app}"
check "a clone with one installs the hooks to run in L2" 0 calls "l2-hooks-install"
assert "and again for the branch using Git LFS" \
  test "$(grep -c "^l2-hooks-install" "${STUB_LOG}")" -eq 2
refute "and none of Git LFS's own" "git lfs update"

# The session's branch has no pre-commit configuration, though the one
# cloned had: Git LFS's own hooks, not l2-hooks-install, which would refuse,
# in place of the pre-push hook it left, which would run checks with no
# configuration.
fresh
CONFIG="${__scratch}/config" DROP_CONFIG=1 LFS=1 run images/workbench/bin/airlock-worktree "${app}"
assert "the cloned branch's l2-hooks-install left a pre-push hook" \
  grep -q "Installed by l2-hooks-install" "${HOOKS}/pre-push"
check "a branch without a configuration gets Git LFS's own hooks, over that one" 0 calls \
  "git lfs update --force"
assert "l2-hooks-install ran for the clone alone" \
  test "$(grep -c "^l2-hooks-install" "${STUB_LOG}")" -eq 1

finish
