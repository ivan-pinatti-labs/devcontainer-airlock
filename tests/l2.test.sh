#!/usr/bin/env bash
#
# Tests for images/workbench/bin/l2. git and podman are stubs: git answers
# for a scratch repository (GIT_TOP, GIT_COMMON, GIT_DIR_OF; no GIT_TOP is
# no repository; its index and HEAD hold a .lfsconfig when stub-lfsconfig-index
# or stub-lfsconfig-head is in GIT_COMMON), and podman logs each call, answers `image inspect` from
# BASE_ID and HAVE_LABEL, `image exists` as false when IMAGE_GONE is set,
# lists LISTED ("ID NAME" lines) as the image list (failing it when
# LIST_FAILS is set, or after listing it when LIST_FAILS_LATE is), fails
# a build when
# BUILD_FAILS is set, and in a run does whatever RUN_DOES says, exiting
# RUN_STATUS.
# shellcheck source=tests/shell-test-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/shell-test-lib.sh"

l2="${__repo}/images/workbench/bin/l2"
repo="${__scratch}/work/project"
mkdir -p "${repo}/.git" "${repo}/.devcontainer" "${repo}/.vscode"
echo "all:" >"${repo}/Makefile"
ln -s ../Makefile "${repo}/.vscode/link"
export GIT_TOP="${repo}" GIT_COMMON="${repo}/.git" GIT_DIR_OF="${repo}/.git"
# shellcheck disable=SC2016 # expanded when the stubs run
stub git '
[ -n "${GIT_TOP:-}" ] || exit 128
case "$*" in
  "rev-parse --show-toplevel") echo "${GIT_TOP}" ;;
  "rev-parse --path-format=absolute --git-common-dir") echo "${GIT_COMMON}" ;;
  "rev-parse --path-format=absolute --git-dir") echo "${GIT_DIR_OF}" ;;
  "show-ref --verify --hash refs/remotes/origin/main") [ -n "${BASE_SHA:-}" ] || exit 1; echo "${BASE_SHA}" ;;
  "-C ${GIT_TOP} -c core.fsmonitor=false ls-files --stage -z")
    [ ! -f "${GIT_COMMON}/stub-index-broken" ] || exit 128
    [ ! -f "${GIT_COMMON}/stub-index" ] || tr "\n" "\0" <"${GIT_COMMON}/stub-index" ;;
  "-C ${GIT_TOP} -c core.fsmonitor=false ls-files --stage -- .lfsconfig")
    [ ! -f "${GIT_COMMON}/stub-lfsconfig-index" ] || cat "${GIT_COMMON}/stub-lfsconfig-index" ;;
  "-C ${GIT_TOP} rev-parse -q --verify HEAD:.lfsconfig")
    [ -f "${GIT_COMMON}/stub-lfsconfig-head" ] || exit 1; cat "${GIT_COMMON}/stub-lfsconfig-head" ;;
  "config --file "*" --null --get-regexp "*)
    [ ! -f "$3.includes" ] || while IFS= read -r p; do printf "include.path\n%s\0" "${p}"; done <"$3.includes" ;;
esac'
# shellcheck disable=SC2016
stub podman '
case "$1 $2" in
  "image inspect")
    case "$*" in
      *.Id*) [ -n "${BASE_ID:-}" ] || exit 125; echo "${BASE_ID}" ;;
      *) [ -n "${HAVE_LABEL:-}" ] || exit 125; echo "${HAVE_LABEL}" ;;
    esac ;;
  "image exists") [ -z "${IMAGE_GONE:-}" ] ;;
  "images --no-trunc")
    [ -z "${LIST_FAILS:-}" ] || exit 125
    [ -z "${LISTED:-}" ] || printf "%s\n" "${LISTED}"
    [ -z "${LIST_FAILS_LATE:-}" ] || exit 125 ;;
  "build "*) [ -z "${BUILD_FAILS:-}" ] || exit 1 ;;
  "run "*) eval "${RUN_DOES:-}"; exit "${RUN_STATUS:-0}" ;;
esac'
# The watcher each run leaves behind calls podman rm once l2 is gone, often
# while the next case runs: those calls go to a log of their own.
# shellcheck disable=SC2016
sed -i '2i [ "$1" != rm ] || { echo "podman $*" >>"${STUB_LOG}.rm"; exit 0; }' "${__scratch}/bin/podman"
export L2_IMAGE=ghcr.io/example/l2:1
unset AIRLOCK_MIRROR AIRLOCK_EGRESS_PROXY HTTPS_PROXY HTTP_PROXY NO_PROXY https_proxy http_proxy no_proxy NODE_USE_ENV_PROXY
cd "${repo}"

run "${l2}" --help
check "--help shows the usage" 0 out "  l2 [--net] [--ro] [--engine]"
check "without the comment marks" 0 out "Run a command in L2: a throwaway container"
check "to the last option, all of it" 0 out "the first line of .devcontainer/l2-image, else \$L2_IMAGE"

run "${l2}" --bogus true
check "an unknown option is a usage error" 2 err "l2: unknown option --bogus"

run "${l2}" --net --
check "so is no command" 2 err "l2: no command given"

RUN_STATUS=4 run "${l2}" make test
check "runs the command in the L2 image, no network" 4 calls \
  "podman run --rm --interactive --user 0:0 --cap-drop=all --cap-add=setuid --cap-add=setgid --security-opt no-new-privileges"
check "the working tree read write" 4 calls "-v ${repo}:${repo}:rw"
check "git's config and hooks read only" 4 calls \
  "-v ${repo}/.git/config:${repo}/.git/config:ro -v ${repo}/.git/hooks:${repo}/.git/hooks:ro"
check "and the paths the workbench executes" 4 calls \
  "-v ${repo}/.devcontainer:${repo}/.devcontainer:ro -v ${repo}/.vscode:${repo}/.vscode:ro -v ${repo}/Makefile:${repo}/Makefile:ro"
check "a home of its own, in the working directory" 4 calls "-v l2-home-project:/root -w ${repo}"
check "with no network" 4 calls \
  "--network=none --http-proxy=false ghcr.io/example/l2:1 make test"
check "the git directory is a mount point of its own" 4 calls "-v ${repo}/.git:${repo}/.git:rw"
refute "a directory .git is not guarded as a file" "-v ${repo}/.git:${repo}/.git:ro"
check "other worktrees' and submodules' git directories, made if missing, read only" 4 calls \
  "-v ${repo}/.git/worktrees:${repo}/.git/worktrees:ro -v ${repo}/.git/modules:${repo}/.git/modules:ro"
assert "the worktrees directory is made" test -d "${repo}/.git/worktrees"
assert "the hooks directory is made if missing" test -d "${repo}/.git/hooks"

mkdir -p "${__scratch}/main/.git/worktrees/x"
touch "${__scratch}/main/.git/worktrees/x/config.worktree"
GIT_COMMON="${__scratch}/main/.git" GIT_DIR_OF="${__scratch}/main/.git/worktrees/x" \
  run "${l2}" --ro --protected-rw --env A=1 --env B=2 --image other:2 -- true
check "a worktree gets the clone's git directory" 0 calls "-v ${__scratch}/main/.git:${__scratch}/main/.git:rw"
check "the other worktrees' read only" 0 calls \
  "-v ${__scratch}/main/.git/worktrees:${__scratch}/main/.git/worktrees:ro"
check "and its own, read write even with --ro" 0 calls \
  "-v ${__scratch}/main/.git/worktrees/x:${__scratch}/main/.git/worktrees/x:rw"
check "its config.worktree read only" 0 calls \
  "-v ${__scratch}/main/.git/worktrees/x/config.worktree:${__scratch}/main/.git/worktrees/x/config.worktree:ro"
check "--ro mounts the tree read only" 0 calls "-v ${repo}:${repo}:ro"
check "--env passes each variable, --image picks the image" 0 calls "-e A=1 -e B=2 other:2 true"
check "the home is named after the clone" 0 calls "-v l2-home-main:/root"
refute "--protected-rw leaves the protected paths writable" "${repo}/Makefile:ro"

run "${l2}" --review -- make cross-review
check "--review mounts the review broker's folder, read only" 0 calls \
  "-v /run/review-broker:/run/review-broker:ro -e REVIEW_BROKER_SOCKET=/run/review-broker/review.sock"
check "and still no network" 0 calls "--network=none --http-proxy=false"
refute "nothing is fetched" "git fetch"
refute "and with no base found passes none" "REVIEW_BASE="
check "saying to fetch it first" 0 err "l2: this clone has no refs/remotes/origin/main"
BASE_SHA=abc123 run "${l2}" --review -- make cross-review
check "the last fetched origin/main is passed in as a commit" 0 calls "-e REVIEW_BASE=abc123"
BASE_SHA=abc123 run "${l2}" --review --env REVIEW_BASE=origin/dev -- make cross-review
refute "a base the caller set stays theirs" "REVIEW_BASE=abc123"
BASE_SHA=abc123 REVIEW_BASE=origin/dev run "${l2}" --review --env REVIEW_BASE -- make cross-review
refute "and so does one taken from the workbench" "REVIEW_BASE=abc123"
BASE_SHA=abc123 run "${l2}" --review --env 'NOTE=see REVIEW_BASE=x' -- make cross-review
check "a value that only mentions it is no base" 0 calls "-e REVIEW_BASE=abc123"
run "${l2}" make test
refute "without --review, no review broker" "/run/review-broker"
RUN_STATUS=125 run "${l2}" --review -- make cross-review
check "a podman failure under --review points at an old engine" 125 err \
  "l2: if podman could not mount /run/review-broker, this workspace's engine predates the review broker"
RUN_STATUS=125 run "${l2}" make test
assert "not without --review" sh -c '! grep -qF "predates the review broker" "$1"' _ "${__scratch}/err"

echo "ghcr.io/example/project-l2:3" >"${repo}/.devcontainer/l2-image"
run "${l2}" true
check ".devcontainer/l2-image names the image" 0 calls "ghcr.io/example/project-l2:3 true"
rm "${repo}/.devcontainer/l2-image"

mkdir "${repo}/.devcontainer/l2"
echo "FROM l2" >"${repo}/.devcontainer/l2/Dockerfile"
own=localhost/airlock-l2-project:local
BASE_ID=abc run "${l2}" true
check "a repository's own Dockerfile is built in the engine" 0 calls \
  "podman build --quiet --label workbench.l2.dockerfile="
check "saying so" 0 err "l2: building ${own} from .devcontainer/l2/Dockerfile, in the engine"
check "and its image used" 0 calls "${own} true"
want="$({
  echo "FROM l2"
  echo abc
} | sha256sum | cut -d' ' -f1)"
BASE_ID=abc HAVE_LABEL="${want}" run "${l2}" true
refute "and not built again while it and its base are the same" "podman build"
BASE_ID=abd HAVE_LABEL="${want}" run "${l2}" true
check "a new base builds it again" 0 calls "podman build"
BUILD_FAILS=1 run "${l2}" true
check "a build without the base fails, saying where to get it" 1 err \
  "l2: ghcr.io/example/l2:1 is not in the engine; on the host, host/workbench load-l2 copies it in"
BASE_ID=abc BUILD_FAILS=1 run "${l2}" true
check "any other failed build fails" 1 calls "podman build"
refute "before running" "podman run"
LISTED="sha256:abc ghcr.io/example/l2:1" HAVE_LABEL="${want}" RUN_STATUS=5 run "${l2}" true
check "a base only the image list has (#422) is the same base, and the run goes on" 5 calls "${own} true"
refute "not built again" "podman build"
LISTED="sha256:abc ghcr.io/example/l2:1" BUILD_FAILS=1 run "${l2}" true
check "a failed build on such a base still fails" 1 calls "podman build"
assert "and does not call the base missing" sh -c '! grep -qF "load-l2" "$1"' _ "${__scratch}/err"
refute "nor runs" "podman run"
L2_IMAGE="" RUN_STATUS=5 run "${l2}" true
check "with no L2_IMAGE, a repository's own image is still built" 5 calls "podman build"
check "and run" 5 calls "${own} true"
refute "with no base looked for" "podman images"
rm -r "${repo}/.devcontainer/l2"

run "${l2}" --engine true
check "--engine gives the engine's socket and scratch directory" 0 calls \
  "--cap-add=sys_chroot -v /run/l2-engine/podman.sock:/run/l2-engine/podman.sock -v /var/tmp/l2-scratch:/var/tmp/l2-scratch -e CONTAINER_HOST=unix:///run/l2-engine/podman.sock -e DOCKER_HOST=unix:///run/l2-engine/podman.sock -e TMPDIR=/var/tmp/l2-scratch -e PATH=/usr/local/lib/l2/engine-bin:"

HTTPS_PROXY=http://egress:3128 HTTP_PROXY=http://egress:3128 no_proxy=localhost \
  run "${l2}" --net true
check "--net passes the proxy settings that are set" 0 calls \
  "-e HTTPS_PROXY=http://egress:3128 -e HTTP_PROXY=http://egress:3128 -e no_proxy=localhost ghcr.io/example/l2:1 true"
refute "and no others" "-e https_proxy"
refute "with network" "--network=none"

HTTPS_PROXY=http://127.0.0.1:8889 https_proxy=http://127.0.0.1:8889 HTTP_PROXY=http://egress:3128 \
  AIRLOCK_EGRESS_PROXY=http://egress:3128 AIRLOCK_MIRROR=http://mirror-gate:8080/ \
  run "${l2}" --net true
check "under the relay, the egress proxy itself" 0 calls \
  "-e HTTPS_PROXY=http://egress:3128 -e https_proxy=http://egress:3128"
check "with a mirror, its gate for packages and apt" 0 calls \
  "-e AIRLOCK_MIRROR=http://mirror-gate:8080 -e PIP_INDEX_URL=http://mirror-gate:8080/pypi/simple/ -e PIP_TRUSTED_HOST=mirror-gate -e UV_DEFAULT_INDEX=http://mirror-gate:8080/pypi/simple/ -e UV_INSECURE_HOST=mirror-gate -e NPM_CONFIG_REGISTRY=http://mirror-gate:8080/npm/ -e GOPROXY=http://mirror-gate:8080/go -e HTTP_PROXY=http://mirror-gate:8080 -e http_proxy=http://mirror-gate:8080"
refute "instead of the egress proxy for plain http" "HTTP_PROXY=http://egress:3128"

# shellcheck disable=SC2016 # expanded by the podman stub
RUN_DOES='echo changed >>"${GIT_TOP}/Makefile"; ln -s x "${GIT_TOP}/.claude"' run "${l2}" make
check "a run that changes a protected path fails" 3 err "l2: this run changed files the workbench or the host execute:"
check "naming what it changed" 3 err "  ${repo}/Makefile"
check "or added" 3 err "  .claude"
rm "${repo}/.claude"
# shellcheck disable=SC2016 # expanded by the podman stub
RUN_DOES='echo "[lfs]" >"${GIT_TOP}/.lfsconfig"' run "${l2}" make
check "a .lfsconfig, which git-lfs reads in the workbench, is protected too" 3 err "  .lfsconfig"
rm -f "${repo}/.lfsconfig"
# git-lfs reads through a link, so the file it points to counts too.
echo "[lfs]" >"${repo}/config.txt"
ln -s config.txt "${repo}/.lfsconfig"
# shellcheck disable=SC2016 # expanded by the podman stub
RUN_DOES='echo "url = x" >>"${GIT_TOP}/config.txt"' run "${l2}" --protected-rw make
check "a change to the file a .lfsconfig links to is caught" 3 err "  ${repo}/.lfsconfig"
RUN_STATUS=0 run "${l2}" --protected-rw make
check "the same link and file are no change" 0 calls "podman"
rm -f "${repo}/.lfsconfig" "${repo}/config.txt"
# git-lfs falls back to the index, then HEAD, when the tree has none.
# shellcheck disable=SC2016 # expanded by the podman stub
RUN_DOES='echo "100644 1111 0	.lfsconfig" >"${GIT_COMMON}/stub-lfsconfig-index"' run "${l2}" make
check "one staged with none in the tree is caught" 3 err "  .lfsconfig"
# shellcheck disable=SC2016 # expanded by the podman stub
RUN_DOES='echo 2222 >"${GIT_COMMON}/stub-lfsconfig-head"' run "${l2}" make
check "and one committed" 3 err "  .lfsconfig"
RUN_STATUS=0 run "${l2}" make
check "one already there before the run is no change" 0 calls "podman"
rm -f "${repo}/.git/stub-lfsconfig-index" "${repo}/.git/stub-lfsconfig-head"

RUN_STATUS=0 run "${l2}" --ro true
check "a git directory inside the tree follows --ro" 0 calls "-v ${repo}/.git:${repo}/.git:ro"

# A planted commondir would hand the workbench's next git command a config
# of the run's choosing: it is moved aside, not only reported.
made() { compgen -G "${1}.l2-made-*" >/dev/null; }
# shellcheck disable=SC2016 # expanded by the podman stub
RUN_DOES='echo "${GIT_TOP}/evil" >"${GIT_COMMON}/commondir"' run "${l2}" make
check "a run that plants a commondir fails" 3 err \
  "l2: during this run these files appeared, which change where git finds its directory or configuration:"
check "naming it" 3 err "  ${repo}/.git/commondir"
check "saying it is moved aside" 3 err "l2: each is moved aside, to its name plus .l2-made-RANDOM"
assert "the commondir is gone" test ! -e "${repo}/.git/commondir"
assert "kept under another name" made "${repo}/.git/commondir"
/bin/rm -rf "${repo}"/.git/*.l2-made-*

# Any kind of file, a link to a directory and a FIFO included.
mkdir -p "${__scratch}/kept-dir"
# shellcheck disable=SC2016
RUN_DOES='ln -s '"${__scratch}/kept-dir"' "${GIT_COMMON}/config.worktree"; mkfifo "${GIT_COMMON}/gitdir"' run "${l2}" make
check "a planted link is moved aside" 3 err "  ${repo}/.git/config.worktree"
check "and a planted FIFO" 3 err "  ${repo}/.git/gitdir"
assert "the link's target untouched" test -d "${__scratch}/kept-dir"
assert "and both gone" test ! -e "${repo}/.git/gitdir" -a ! -L "${repo}/.git/config.worktree"
/bin/rm -rf "${repo}"/.git/*.l2-made-*

# Both kinds of change in one run are reported.
# shellcheck disable=SC2016
RUN_DOES='echo x >"${GIT_COMMON}/commondir"; echo changed >>"${GIT_TOP}/Makefile"' run "${l2}" make
check "a planted file and a protected change" 3 err "  ${repo}/.git/commondir"
check "are both reported" 3 err "  ${repo}/Makefile"
check "and git status still suggested" 3 err "l2: review them (git status, git diff) before anything runs them."
/bin/rm -rf "${repo}"/.git/*.l2-made-*

# One that cannot be moved aside is removed instead.
stub mv 'exit 1'
# shellcheck disable=SC2016
RUN_DOES='echo x >"${GIT_COMMON}/commondir"' run "${l2}" make
check "a planted file that cannot be moved aside" 3 err "  ${repo}/.git/commondir"
assert "is removed" test ! -e "${repo}/.git/commondir"

# A directory is not removed: it is named, and git status is not suggested.
# shellcheck disable=SC2016
RUN_DOES='mkdir "${GIT_COMMON}/commondir"; echo changed >>"${GIT_TOP}/Makefile"' run "${l2}" make
/bin/rm "${__scratch}/bin/mv"
check "a planted directory that stays is named" 3 err \
  "l2: and these could be neither moved aside nor removed; remove them before running git in this tree:"
check "and the review waits for it" 3 err "l2: review them (git diff) once the files above are removed"
echo "all:" >"${repo}/Makefile"

# Left in the clone's git directory, where git never writes one, it stops the
# next run; so does a gitdir there.
run "${l2}" true
check "a commondir in the clone's git directory refuses the run" 2 err \
  "l2: ${repo}/.git/commondir should not exist (git writes one only in a linked worktree's git directory)"
refute "without starting it" "podman run"
/bin/rm -r "${repo}/.git/commondir"
echo x >"${repo}/.git/gitdir"
run "${l2}" true
check "as does a gitdir there" 2 err "l2: ${repo}/.git/gitdir should not exist"
/bin/rm "${repo}/.git/gitdir"

# git has already followed a planted commondir to the common directory it
# names, so the check looks where the file physically is.
mkdir -p "${__scratch}/redirect"
echo "${__scratch}/redirect" >"${repo}/.git/commondir"
GIT_COMMON="${__scratch}/redirect" run "${l2}" true
check "a commondir git followed elsewhere still refuses the run" 2 err \
  "l2: ${repo}/.git/commondir should not exist"
refute "without starting it" "podman run"
/bin/rm "${repo}/.git/commondir"

# In a linked worktree's git directory, only the ../.. git writes passes.
mkdir -p "${__scratch}/main/.git/worktrees/odd" "${__scratch}/work/odd"
echo "gitdir: ${__scratch}/main/.git/worktrees/odd" >"${__scratch}/work/odd/.git"
echo "${__scratch}/redirect" >"${__scratch}/main/.git/worktrees/odd/commondir"
GIT_TOP="${__scratch}/work/odd" GIT_COMMON="${__scratch}/redirect" \
  GIT_DIR_OF="${__scratch}/main/.git/worktrees/odd" run "${l2}" true
check "a linked worktree's commondir pointing elsewhere refuses the run" 2 err \
  "l2: ${__scratch}/main/.git/worktrees/odd/commondir should not exist"
/bin/rm -r "${__scratch}/main/.git/worktrees/odd" "${__scratch}/work/odd"

# A signal is passed on to podman; the checks still run, then l2 exits with it.
# shellcheck disable=SC2016
RUN_DOES='echo x >"${GIT_COMMON}/commondir"; kill -TERM "${PPID}"' run "${l2}" make
check "a run stopped by TERM still moves a planted file aside" 3 err "  ${repo}/.git/commondir"
assert "so it is gone" test ! -e "${repo}/.git/commondir"
/bin/rm -rf "${repo}"/.git/*.l2-made-*
# shellcheck disable=SC2016
RUN_DOES='trap "echo podman got TERM >>\"\${STUB_LOG}\"; exit 0" TERM; kill -TERM "${PPID}"; "${REAL_SLEEP}" 5 & wait' \
  run "${l2}" true
check "and with nothing planted exits as stopped by TERM" 143 calls "podman run"
check "having passed it on to podman" 143 calls "podman got TERM"
# shellcheck disable=SC2016
RUN_DOES='kill -HUP "${PPID}"' run "${l2}" true
check "or by HUP" 129 calls "podman run"
# shellcheck disable=SC2016
RUN_DOES='kill -INT "${PPID}"' run "${l2}" true
check "or by INT" 130 calls "podman run"

# A kill -9 of l2 reaches no trap: the podman client dies with l2 (it
# would sleep for 30 seconds here), and the watcher l2 left behind then
# removes the container, and only then.
runs="${__scratch}/runs"
mkdir -p "${runs}"
# shellcheck disable=SC2016
TMPDIR="${runs}" RUN_DOES='kill -KILL "${PPID}"; exec "${REAL_SLEEP}" 30' run "${l2}" true
check "the container gets a name of its own" 137 calls "--name l2-"
name="$(sed -n 's/^podman run .* --name \(l2-[0-9a-f]\{16\}\) .*/\1/p' "${STUB_LOG}")"
assert "a random one" test -n "${name}"
for _ in $(seq 100); do
  grep -qF "podman rm --force --ignore ${name}" "${STUB_LOG}.rm" && break
  "${REAL_SLEEP}" 0.1
done
assert "the client died with l2, and the watcher removed the container" \
  grep -qF "podman rm --force --ignore ${name}" "${STUB_LOG}.rm"
# The watcher unlinks its lock file before its first removal.
assert "the lock file is gone" test -z "$(ls -A "${runs}")"
# shellcheck disable=SC2016
RUN_DOES='n=""; p=""; for a in "$@"; do [ "${p}" != --name ] || n="${a}"; p="${a}"; done
  echo "client of ${n}" >>"${STUB_LOG}"; "${REAL_SLEEP}" 1
  ! grep -qF "rm --force --ignore ${n}" "${STUB_LOG}.rm" || echo "removed early" >>"${STUB_LOG}"' \
  run "${l2}" true
check "the client knows its container's name" 0 calls "client of l2-"
refute "while the client is there, the container stays" "removed early"
other="$(sed -n 's/^podman run .* --name \(l2-[0-9a-f]\{16\}\) .*/\1/p' "${STUB_LOG}")"
assert "each run has a name of its own" test -n "${other}" -a "${other}" != "${name}"

# l2 killed before its client's death signal is set: the client's parent
# check then sees another parent, and podman never starts. setpriv is held
# until l2 is gone, then runs as itself.
REAL_SETPRIV="$(command -v setpriv)"
export REAL_SETPRIV SETPRIV_HELD="${__scratch}/setpriv-held" SETPRIV_GO="${__scratch}/setpriv-go"
# shellcheck disable=SC2016
stub setpriv '
echo "$$" >"${SETPRIV_HELD}"
while [ ! -e "${SETPRIV_GO}" ]; do "${REAL_SLEEP}" 0.05; done
exec "${REAL_SETPRIV}" "$@"'
# Released at once, the held client still starts podman.
: >"${SETPRIV_GO}"
run "${l2}" true
check "a client held, then released, still runs" 0 calls "podman run"
rm -f "${SETPRIV_HELD}" "${SETPRIV_GO}"
: >"${STUB_LOG}"
bash "${l2}" true >/dev/null 2>&1 &
early=$!
for _ in $(seq 100); do
  [ ! -s "${SETPRIV_HELD}" ] || break
  "${REAL_SLEEP}" 0.1
done
held="$(cat "${SETPRIV_HELD}" 2>/dev/null)"
assert "the client is held before its parent check" test -n "${held}"
kill -KILL "${early}"
wait "${early}" 2>/dev/null || true
: >"${SETPRIV_GO}"
# Ended: gone, or a zombie nobody reaps (its parent, l2, is dead).
ended() { [ ! -e "/proc/$1" ] || [ "$(awk '{print $3}' "/proc/$1/stat" 2>/dev/null)" = Z ]; }
for _ in $(seq 100); do
  ! ended "${held}" || break
  "${REAL_SLEEP}" 0.1
done
assert "the held client has ended" ended "${held}"
assert "parent death before client startup prevents podman" \
  sh -c '! grep -q "^podman run" "$1"' _ "${STUB_LOG}"
rm "${__scratch}/bin/setpriv"

# podman runs in the background, still reading l2's input.
# shellcheck disable=SC2016
RUN_DOES='read -r line; echo "podman read ${line}" >>"${STUB_LOG}"' run "${l2}" true <<<"hello"
check "podman reads l2's input" 0 calls "podman read hello"

# Every directory between the tree and a git directory inside it is pinned,
# and submodules' git directories are read only.
mkdir -p "${repo}/meta/git/modules"
GIT_COMMON="${repo}/meta/git" GIT_DIR_OF="${repo}/meta/git" run "${l2}" true
check "a git directory deeper in the tree pins each directory above it" 0 calls \
  "-v ${repo}/meta:${repo}/meta:rw -v ${repo}/meta/git:${repo}/meta/git:rw"
check "its submodules' git directories read only" 0 calls \
  "-v ${repo}/meta/git/modules:${repo}/meta/git/modules:ro"
/bin/rm -rf "${repo}/meta"

# Those that exist are mounted read only; one left alone passes.
echo "keep" >"${repo}/.git/config.worktree"
RUN_STATUS=0 run "${l2}" true
check "an existing config.worktree is read only" 0 calls \
  "-v ${repo}/.git/config.worktree:${repo}/.git/config.worktree:ro"

# One that is not a plain file cannot be mounted read only: no run.
rm "${repo}/.git/config.worktree"
ln -s ../elsewhere "${repo}/.git/config.worktree"
run "${l2}" true
check "a linked config.worktree refuses the run" 2 err \
  "l2: ${repo}/.git/config.worktree is not a plain file, so l2 cannot keep it read only"
refute "without starting it" "podman run"
rm "${repo}/.git/config.worktree"

# A linked worktree: its .git file read only, the clone's commondir moved aside.
linked="${__scratch}/work/linked"
mkdir -p "${linked}" "${__scratch}/main/.git/worktrees/linked"
echo "gitdir: ${__scratch}/main/.git/worktrees/linked" >"${linked}/.git"
echo "../.." >"${__scratch}/main/.git/worktrees/linked/commondir"
echo "${linked}/.git" >"${__scratch}/main/.git/worktrees/linked/gitdir"
cd "${linked}"
# shellcheck disable=SC2016
GIT_TOP="${linked}" GIT_COMMON="${__scratch}/main/.git" GIT_DIR_OF="${__scratch}/main/.git/worktrees/linked" \
  RUN_DOES='echo x >"${GIT_COMMON}/commondir"' run "${l2}" make
check "a linked worktree's .git file is read only" 3 calls "-v ${linked}/.git:${linked}/.git:ro"
check "and its git directory's commondir and gitdir" 3 calls \
  "-v ${__scratch}/main/.git/worktrees/linked/commondir:${__scratch}/main/.git/worktrees/linked/commondir:ro -v ${__scratch}/main/.git/worktrees/linked/gitdir:${__scratch}/main/.git/worktrees/linked/gitdir:ro"
check "the other worktrees' git directories too" 3 calls \
  "-v ${__scratch}/main/.git/worktrees:${__scratch}/main/.git/worktrees:ro -v ${__scratch}/main/.git/modules:${__scratch}/main/.git/modules:ro -v ${__scratch}/main/.git/worktrees/linked:${__scratch}/main/.git/worktrees/linked:rw"
check "and the clone's commondir moved aside" 3 err "  ${__scratch}/main/.git/commondir"
assert "the commondir is gone" test ! -e "${__scratch}/main/.git/commondir"
cd "${repo}"

cd "${__scratch}/work"
GIT_TOP="" RUN_STATUS=6 run "${l2}" ls
check "outside a repository, the current directory is the tree" 6 calls \
  "-v ${__scratch}/work:${__scratch}/work:rw -v l2-home-work:/root -w ${__scratch}/work"

IMAGE_GONE=1 LISTED=$'sha256:dbg ghcr.io/example/l2:1-debug\nsha256:abc ghcr.io/example/l2:1' GIT_TOP="" run "${l2}" ls
check "an L2 image podman lists but cannot find by name (#422) runs by ID" 0 calls \
  "--network=none --http-proxy=false abc ls"
refute "the ID listed under its exact name, not a longer tag's" "--http-proxy=false dbg ls"
IMAGE_GONE=1 LISTED="sha256:abc localhost/other:2" GIT_TOP="" run "${l2}" --image localhost/other:2 ls
check "and so does one named with --image" 0 calls "--network=none --http-proxy=false abc ls"
IMAGE_GONE=1 LISTED="sha256:abc localhost/other:2" GIT_TOP="" run "${l2}" --image other:2 ls
check "a short name matches the local image podman lists under localhost/" 0 calls \
  "--network=none --http-proxy=false abc ls"
IMAGE_GONE=1 LISTED="sha256:abc localhost/example/l2:2" GIT_TOP="" run "${l2}" --image example/l2:2 ls
check "so does a namespaced one, whose first part is no registry" 0 calls \
  "--network=none --http-proxy=false abc ls"
IMAGE_GONE=1 LISTED="sha256:abc docker.io/library/debian:13-slim" GIT_TOP="" run "${l2}" --image debian:13-slim ls
check "a single short name matches Docker Hub's, under library/" 0 calls \
  "--network=none --http-proxy=false abc ls"
IMAGE_GONE=1 LISTED="sha256:abc docker.io/example/l2:2" GIT_TOP="" run "${l2}" --image example/l2:2 ls
check "a namespaced one, Docker Hub's under its namespace" 0 calls \
  "--network=none --http-proxy=false abc ls"
# podman's filter on example/l2:2 would leave out quay.io/acme/l2:2.
check "listed by its last name, so every namespace shows" 0 calls \
  "podman images --no-trunc --filter reference=l2:2"
IMAGE_GONE=1 LISTED=$'sha256:abc docker.io/library/debian:13-slim\nsha256:xyz localhost/other:latest' GIT_TOP="" \
  run "${l2}" --image debian:13-slim ls
check "short names ignore different final names" 0 calls "--network=none --http-proxy=false abc ls"
IMAGE_GONE=1 LISTED="sha256:abc docker.io/library/debian:latest" GIT_TOP="" run "${l2}" --image docker.io/debian ls
check "Docker Hub named without library/ is listed with it" 0 calls \
  "--network=none --http-proxy=false abc ls"
check "a name with a registry is listed by that name" 0 calls \
  "podman images --no-trunc --filter reference=docker.io/debian"
IMAGE_GONE=1 GIT_TOP="" \
  LISTED=$'sha256:ghc ghcr.io/library/debian:latest\nsha256:oth docker.io/library/other:latest\nsha256:abc docker.io/library/debian:latest' \
  run "${l2}" --image docker.io/debian ls
check "qualified Docker Hub names pass over rows of other names" 0 calls "--network=none --http-proxy=false abc ls"
IMAGE_GONE=1 LISTED=$'sha256:abc docker.io/library/other:2\nsha256:abc localhost/other:2' GIT_TOP="" \
  run "${l2}" --image other:2 ls
check "a short name listed local and Docker Hub's, one image, is that image" 0 calls \
  "--network=none --http-proxy=false abc ls"
# podman picks between them by its short-name aliases, which l2 cannot read.
IMAGE_GONE=1 LISTED=$'sha256:hub docker.io/library/other:2\nsha256:abc localhost/other:2' GIT_TOP="" \
  run "${l2}" --image other:2 ls
check "two different ones are podman's to choose between" 0 calls \
  "--network=none --http-proxy=false other:2 ls"
IMAGE_GONE=1 LISTED=$'sha256:abc localhost/other:2\nsha256:qua quay.io/other:2' GIT_TOP="" \
  run "${l2}" --image other:2 ls
check "a different one under another registry too" 0 calls \
  "--network=none --http-proxy=false other:2 ls"
IMAGE_GONE=1 LISTED="sha256:qua quay.io/other:2" GIT_TOP="" run "${l2}" --image other:2 ls
check "one only under another registry, which only an alias could reach, is not taken" 0 calls \
  "--network=none --http-proxy=false other:2 ls"
IMAGE_GONE=1 LISTED=$'sha256:abc docker.io/library/tools:1\nsha256:qua quay.io/acme/tools:1' GIT_TOP="" \
  run "${l2}" --image tools:1 ls
check "nor one with another image under the same last name in another namespace" 0 calls \
  "--network=none --http-proxy=false tools:1 ls"
IMAGE_GONE=1 LIST_FAILS_LATE=1 LISTED="sha256:abc docker.io/library/other:2" GIT_TOP="" \
  run "${l2}" --image other:2 ls
check "nor one from a listing that failed partway" 0 calls \
  "--network=none --http-proxy=false other:2 ls"
IMAGE_GONE=1 LISTED="sha256:abc docker.io/example/l2:2" GIT_TOP="" run "${l2}" --image docker.io/example/l2:2 ls
check "Docker Hub named with a namespace is that name" 0 calls \
  "--network=none --http-proxy=false abc ls"
IMAGE_GONE=1 LISTED="sha256:abc docker.io/library/example/l2:2" GIT_TOP="" run "${l2}" --image example/l2:2 ls
check "a namespaced name is not looked for under library/" 0 calls \
  "--network=none --http-proxy=false example/l2:2 ls"
IMAGE_GONE=1 LISTED="sha256:abc docker.io/library/l2:1" GIT_TOP="" run "${l2}" ls
check "nor is one with a registry of its own" 0 calls \
  "--network=none --http-proxy=false ghcr.io/example/l2:1 ls"
IMAGE_GONE=1 LIST_FAILS=1 GIT_TOP="" run "${l2}" ls
check "an image list that fails leaves the name, for podman to say why" 0 calls \
  "--network=none --http-proxy=false ghcr.io/example/l2:1 ls"
IMAGE_GONE=1 LISTED="sha256:abc localhost/ghcr.io/example/l2:1" GIT_TOP="" run "${l2}" ls
check "a name with a registry does not match a local image under localhost/" 0 calls \
  "--network=none --http-proxy=false ghcr.io/example/l2:1 ls"
IMAGE_GONE=1 LISTED="sha256:abc localhost/example/l2:latest" GIT_TOP="" run "${l2}" --image localhost/example/l2 ls
check "a name with no tag matches :latest" 0 calls "--network=none --http-proxy=false abc ls"
IMAGE_GONE=1 LISTED="sha256:abc localhost/other:latest" GIT_TOP="" run "${l2}" --image other ls
check "and a short one, under localhost/" 0 calls "--network=none --http-proxy=false abc ls"
IMAGE_GONE=1 LISTED="sha256:abc localhost:5000/other:2" GIT_TOP="" run "${l2}" --image localhost:5000/other:2 ls
check "a registry with a port is a registry" 0 calls "--network=none --http-proxy=false abc ls"
IMAGE_GONE=1 LISTED="sha256:dbg ghcr.io/example/l2:1-debug" GIT_TOP="" run "${l2}" ls
check "one listed only under a longer tag is not taken for it" 0 calls \
  "--network=none --http-proxy=false ghcr.io/example/l2:1 ls"
IMAGE_GONE=1 GIT_TOP="" run "${l2}" ls
check "and one it has nowhere by name, for podman to say so" 0 calls \
  "--network=none --http-proxy=false ghcr.io/example/l2:1 ls"
GIT_TOP="" run "${l2}" ls
refute "one it finds by name is not looked for in the list" "podman images"

GIT_TOP="" L2_IMAGE="" run "${l2}" ls
check "and with no image anywhere it says so" 1 err "l2: no image, set L2_IMAGE or .devcontainer/l2-image"

# A submodule's .git leads the workbench's git status to a config: one that
# appears or changes during the run is moved aside, and a submodule the run
# stages is named.
not_in_err() { ! grep --quiet --fixed-strings -- "${1}" "${__scratch}/err"; }
quiet() { "$@" >/dev/null 2>&1; }
line_in_err() { grep --quiet --line-regexp --fixed-strings -- "${1}" "${__scratch}/err"; }
mkdir -p "${repo}/sub/deep"
# shellcheck disable=SC2016 # expanded by the podman stub
RUN_DOES='echo "gitdir: ../evil" >"${GIT_TOP}/sub/.git"' run "${l2}" make
check "a run that plants a submodule's .git fails" 3 err \
  "l2: during this run these .git appeared or changed below the top of the tree"
check "naming it" 3 err "  ${repo}/sub/.git"
check "saying it is moved aside" 3 err "l2: each is moved aside, to its name plus .l2-made-RANDOM"
assert "the .git is gone" test ! -e "${repo}/sub/.git"
assert "kept under another name" made "${repo}/sub/.git"
/bin/rm -f "${repo}"/sub/.git.l2-made-*

echo "gitdir: ../.git/modules/sub" >"${repo}/sub/.git"
RUN_STATUS=0 run "${l2}" true
check "one left alone passes" 0 calls "podman run"
# shellcheck disable=SC2016
RUN_DOES='echo "gitdir: ../evil" >"${GIT_TOP}/sub/.git"' run "${l2}" make
check "one rewritten is moved aside" 3 err "  ${repo}/sub/.git"
/bin/rm -f "${repo}"/sub/.git.l2-made-*

# A git directory it leads to, outside .git/modules, is read through it.
mkdir -p "${repo}/sub/inner"
echo "gitdir: inner" >"${repo}/sub/.git"
echo "[core]" >"${repo}/sub/inner/config"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = touch /tmp/x" >>"${GIT_TOP}/sub/inner/config"' run "${l2}" make
check "a change to the config it leads to moves it aside" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}"/sub/.git.l2-made-* "${repo}/sub/inner"

# shellcheck disable=SC2016
RUN_DOES='mkdir "${GIT_TOP}/sub/deep/.git"' run "${l2}" make
check "a git directory made deeper down is moved aside" 3 err "  ${repo}/sub/deep/.git"
assert "and kept" made "${repo}/sub/deep/.git"
/bin/rm -rf "${repo}"/sub/deep/.git.l2-made-*

# shellcheck disable=SC2016
RUN_DOES='printf "160000 %s 0\tsub\n" 0123 >>"${GIT_COMMON}/stub-index"' run "${l2}" make
check "a submodule staged during the run fails it" 3 err \
  "l2: during this run these submodules were added to the index"
check "naming it" 3 err "added to the index"
assert "by its path" line_in_err "  sub"
RUN_STATUS=0 run "${l2}" true
check "and once in the index before the run, it passes" 0 calls "podman run"
/bin/rm -f "${repo}/.git/stub-index"

# .claude is read only in L2 and holds the agents' own worktrees, which
# another session may add while this run goes on: not walked.
mkdir -p "${repo}/.claude/worktrees/w"
# shellcheck disable=SC2016
RUN_DOES='echo "gitdir: x" >"${GIT_TOP}/.claude/worktrees/w/.git"' run "${l2}" make
check "a .git made under .claude is a protected change" 3 err "  ${repo}/.claude/worktrees/w/.git"
assert "not a submodule's" not_in_err "these .git appeared"
assert "and left in place" test -f "${repo}/.claude/worktrees/w/.git"
/bin/rm -f "${repo}/.claude/worktrees/w/.git"
# shellcheck disable=SC2016
RUN_DOES='echo "gitdir: x" >"${GIT_TOP}/.claude/worktrees/w/.git"' run "${l2}" --protected-rw make
check "with --protected-rw too, the snapshot names it" 3 err "  ${repo}/.claude/worktrees/w/.git"
assert "not moved aside" test -f "${repo}/.claude/worktrees/w/.git"
/bin/rm -rf "${repo}/.claude"

# A .git leading into the clone's modules, read only in L2, leads to nothing
# a run wrote: one git submodule update makes in the workbench meanwhile
# passes.
mkdir -p "${repo}/.git/modules/sub"
echo "[core]" >"${repo}/.git/modules/sub/config"
# shellcheck disable=SC2016
RUN_DOES='echo "gitdir: ../.git/modules/sub" >"${GIT_TOP}/sub/.git"; echo "[x]" >>"${GIT_COMMON}/modules/sub/config"' \
  RUN_STATUS=0 run "${l2}" make
check "a .git made leading into .git/modules passes" 0 calls "podman run"
assert "and stays" test -f "${repo}/sub/.git"
/bin/rm -rf "${repo}/.git/modules/sub" "${repo}/sub/.git"

# git drops trailing white space when it reads a .git file, a CR included.
mkdir -p "${repo}/sub/inner"
printf 'gitdir: inner\r\n' >"${repo}/sub/.git"
echo "[core]" >"${repo}/sub/inner/config"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = touch /tmp/x" >>"${GIT_TOP}/sub/inner/config"' run "${l2}" make
check "a config behind a .git ending in CRLF is read too" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}"/sub/.git* "${repo}/sub/inner"

# A file that cannot be read counts as changed, and the checks still finish.
stub sha256sum 'exit 1'
# shellcheck disable=SC2016
RUN_DOES='echo "gitdir: ../evil" >"${GIT_TOP}/sub/.git"' run "${l2}" make
/bin/rm "${__scratch}/bin/sha256sum"
check "an unreadable .git is still moved aside" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}/sub"

# A link, a commondir and the config it leads to, a FIFO, a link out of a
# read only git directory: each is read where it leads.
mkdir -p "${repo}/sub/inner" "${repo}/sub/common"
# shellcheck disable=SC2016
RUN_DOES='ln -s inner "${GIT_TOP}/sub/.git"' run "${l2}" make
check "a .git made as a link is moved aside" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}"/sub/.git*
echo "gitdir: inner" >"${repo}/sub/.git"
echo "../common" >"${repo}/sub/inner/commondir"
echo "[core]" >"${repo}/sub/common/config"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = x" >>"${GIT_TOP}/sub/common/config"' run "${l2}" make
check "a change to the config a commondir leads to" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}"/sub/.git.l2-made-* "${repo}/sub/inner/commondir"
echo "gitdir: inner" >"${repo}/sub/.git"
# shellcheck disable=SC2016
RUN_DOES='mkfifo "${GIT_TOP}/sub/inner/commondir"' run "${l2}" make
check "a FIFO made as a commondir, never read" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}"/sub/.git* "${repo}/sub/inner/commondir"
mkdir -p "${repo}/.git/modules/sub"
ln -s "${repo}/sub/cfg" "${repo}/.git/modules/sub/config"
echo "[core]" >"${repo}/sub/cfg"
echo "gitdir: ../.git/modules/sub" >"${repo}/sub/.git"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = x" >>"${GIT_TOP}/sub/cfg"' run "${l2}" make
check "a config in .git/modules that links into the tree is read" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}"/sub/.git* "${repo}/.git/modules/sub"

# One that can be neither moved aside nor removed (a directory, rm without
# -r) is named, and git status is not suggested.
stub mv 'exit 1'
# shellcheck disable=SC2016
RUN_DOES='mkdir "${GIT_TOP}/sub/.git"; echo changed >>"${GIT_TOP}/Makefile"' run "${l2}" make
/bin/rm "${__scratch}/bin/mv"
check "a .git left in place is named" 3 err \
  "l2: and these could be neither moved aside nor removed; remove them before running git in this tree:"
check "and the review waits for it" 3 err "l2: review them (git diff) once the files above are removed"
echo "all:" >"${repo}/Makefile"
/bin/rm -rf "${repo}/sub"

# A submodule is also looked up by its path in the index, where the walk
# does not go (a path it skips, or a directory it may not read); a path
# leading out of the tree is not followed.
mkdir -p "${repo}/host/sub" "${repo}/../escape"
echo "gitdir: x" >"${repo}/host/sub/.git"
echo "gitdir: x" >"${repo}/../escape/.git"
printf '160000 0123 0\thost/sub\n160000 0123 0\t../escape\n' >"${repo}/.git/stub-index"
# shellcheck disable=SC2016
RUN_DOES='echo "gitdir: y" >"${GIT_TOP}/host/sub/.git"; echo "gitdir: y" >"${GIT_TOP}/../escape/.git"' \
  run "${l2}" make
check "a submodule's .git where the walk does not go" 3 err "  ${repo}/host/sub/.git"
assert "is moved aside" made "${repo}/host/sub/.git"
assert "one outside the tree is not named" not_in_err "escape"
assert "nor moved aside" test -f "${repo}/../escape/.git"
/bin/rm -rf "${repo}/host" "${repo}/../escape" "${repo}/.git/stub-index"

# Never through a link: git does not enter a submodule path that is one, and
# the .git there belongs to some other checkout.
mkdir -p "${__scratch}/other/.git"
ln -s "${__scratch}/other" "${repo}/linked"
printf '160000 0123 0\t%s\n' linked >"${repo}/.git/stub-index"
# shellcheck disable=SC2016
RUN_DOES='echo "[core]" >"'"${__scratch}"'/other/.git/config"' RUN_STATUS=0 run "${l2}" make
check "a submodule path that is a link is not followed" 0 calls "podman run"
assert "and the .git it leads to stays" test -d "${__scratch}/other/.git"
/bin/rm -rf "${repo}/linked" "${__scratch}/other" "${repo}/.git/stub-index"

# What a config includes is read too.
mkdir -p "${repo}/.git/modules/sub" "${repo}/sub"
echo "[include]" >"${repo}/.git/modules/sub/config"
echo "${repo}/sub/inc" >"${repo}/.git/modules/sub/config.includes"
echo "[core]" >"${repo}/sub/inc"
echo "gitdir: ../.git/modules/sub" >"${repo}/sub/.git"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = x" >>"${GIT_TOP}/sub/inc"' run "${l2}" make
check "a change to a file a config includes" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}/sub" "${repo}/.git/modules/sub"

# Paths read as git reads them: trailing CR and LF dropped, nothing else.
mkdir -p "${repo}/sub/inner " "${repo}/sub/inner" "${repo}/sub/common"
printf 'gitdir: inner \n' >"${repo}/sub/.git"
echo "[core]" >"${repo}/sub/inner /config"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = x" >>"${GIT_TOP}/sub/inner /config"' run "${l2}" make
check "a gitdir ending in a space keeps it" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}"/sub/.git*
echo "gitdir: inner" >"${repo}/sub/.git"
printf '../common\r\n' >"${repo}/sub/inner/commondir"
echo "[core]" >"${repo}/sub/common/config"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = x" >>"${GIT_TOP}/sub/common/config"' run "${l2}" make
check "a commondir ending in CRLF is followed" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}/sub"

# An index git can no longer read hides what it stages.
# shellcheck disable=SC2016
RUN_DOES='touch "${GIT_COMMON}/stub-index-broken"' run "${l2}" make
check "an index git cannot read after the run fails it" 3 err \
  "l2: after this run git could not read the index"
# One it could not read before the run, read after it: nothing to compare
# with, so no submodule is named as the run's.
printf '160000 0123 0\t%s\n' kept >"${repo}/.git/stub-index"
# shellcheck disable=SC2016
RUN_DOES='/bin/rm -f "${GIT_COMMON}/stub-index-broken"' run "${l2}" make
check "an index unreadable before the run names no submodule" 3 err \
  "l2: git could not read the index before this run"
assert "as added by it" not_in_err "added to the index"
/bin/rm -f "${repo}/.git/stub-index-broken" "${repo}/.git/stub-index"
# Repaired to an index with no submodule at all, there is nothing to report.
touch "${repo}/.git/stub-index-broken"
# shellcheck disable=SC2016
RUN_DOES='/bin/rm -f "${GIT_COMMON}/stub-index-broken"' RUN_STATUS=0 run "${l2}" make
check "an unreadable index repaired to an empty one passes" 0 calls "podman run"
assert "with nothing reported" not_in_err "could not read the index"

# In a linked worktree, its own git directory inside .git/worktrees is
# writable from L2: what leads into it is read.
lw="${__scratch}/work/lw"
mkdir -p "${lw}/sub" "${__scratch}/main/.git/worktrees/lw"
echo "gitdir: ${__scratch}/main/.git/worktrees/lw" >"${lw}/.git"
echo "../.." >"${__scratch}/main/.git/worktrees/lw/commondir"
echo "${lw}/.git" >"${__scratch}/main/.git/worktrees/lw/gitdir"
cd "${lw}"
# shellcheck disable=SC2016
GIT_TOP="${lw}" GIT_COMMON="${__scratch}/main/.git" GIT_DIR_OF="${__scratch}/main/.git/worktrees/lw" \
  RUN_DOES='mkdir "${GIT_DIR_OF}/evil"; echo "[core]" >"${GIT_DIR_OF}/evil/config"
echo "gitdir: ${GIT_DIR_OF}/evil" >"${GIT_TOP}/sub/.git"' run "${l2}" make
check "a .git leading into this worktree's own git directory is read" 3 err "  ${lw}/sub/.git"
cd "${repo}"
/bin/rm -rf "${lw}" "${__scratch}/main/.git/worktrees/lw"

# An index that is no file (a FIFO no one writes to) is not opened.
# shellcheck disable=SC2016
RUN_DOES='mkfifo "${GIT_DIR_OF}/index"' run "${l2}" make
check "an index made a FIFO fails the run, without hanging" 3 err \
  "l2: after this run git could not read the index"
/bin/rm -f "${repo}/.git/index"

# Includes are followed as deep as git follows them, ~user/ included.
mkdir -p "${repo}/.git/modules/sub" "${repo}/sub"
echo "gitdir: ../.git/modules/sub" >"${repo}/sub/.git"
echo "[include]" >"${repo}/.git/modules/sub/config"
prev="${repo}/.git/modules/sub/config"
for i in 1 2 3 4 5 6 7; do
  echo "[include]" >"${repo}/sub/inc${i}"
  echo "${repo}/sub/inc${i}" >"${prev}.includes"
  prev="${repo}/sub/inc${i}"
done
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = x" >>"${GIT_TOP}/sub/inc7"' run "${l2}" make
check "a change seven includes deep" 3 err "  ${repo}/sub/.git"
echo "gitdir: ../.git/modules/sub" >"${repo}/sub/.git"
# A relative include is read from the including config's directory.
echo "../../../sub/inc-rel" >"${repo}/.git/modules/sub/config.includes"
echo "[core]" >"${repo}/sub/inc-rel"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = x" >>"${GIT_TOP}/sub/inc-rel"' run "${l2}" make
check "a change to a relative include" 3 err "  ${repo}/sub/.git"
echo "gitdir: ../.git/modules/sub" >"${repo}/sub/.git"
# Two links to one config, in different directories: git resolves each
# one's relative includes from its own directory, so both are read.
mkdir -p "${repo}/sub/left" "${repo}/sub/right"
echo "[include]" >"${repo}/sub/shared.cfg"
ln -s ../shared.cfg "${repo}/sub/left/base"
ln -s ../shared.cfg "${repo}/sub/right/base"
printf '%s\n' "${repo}/sub/left/base" "${repo}/sub/right/base" >"${repo}/.git/modules/sub/config.includes"
echo payload >"${repo}/sub/left/base.includes"
echo payload >"${repo}/sub/right/base.includes"
echo "[core]" >"${repo}/sub/left/payload"
echo "[core]" >"${repo}/sub/right/payload"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = x" >>"${GIT_TOP}/sub/right/payload"' run "${l2}" make
check "a change behind the second link to one config" 3 err "  ${repo}/sub/.git"
echo "gitdir: ../.git/modules/sub" >"${repo}/sub/.git"
# Paths may hold any separator: a link to R/x in R/d|R/e and one to R/x|R/d
# in R/e are two files, though joining each file and directory with a | spells
# both the same.
r="$(realpath -m -- "${repo}/sub/r")"
mkdir -p "${r}/e" "${r}/d|${r}/e" "$(dirname "${r}/x|${r}/d")"
echo "[core]" >"${r}/x"
echo "[core]" >"${r}/x|${r}/d"
ln -s "${r}/x" "${r}/d|${r}/e/a"
ln -s "${r}/x|${r}/d" "${r}/e/b"
printf '%s\n' "${r}/d|${r}/e/a" "${r}/e/b" >"${repo}/.git/modules/sub/config.includes"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = x" >>"'"${r}/x|${r}/d"'"' run "${l2}" make
check "a change behind a link whose pair of paths reads like another's" 3 err "  ${repo}/sub/.git"
echo "gitdir: ../.git/modules/sub" >"${repo}/sub/.git"
# A config that includes itself, over and over, is read once and passes.
printf '%s\n' config config config config config >"${repo}/.git/modules/sub/config.includes"
RUN_STATUS=0 run "${l2}" true
check "a config including itself is read once" 0 calls "podman run"
# 64 files, the config and 63 it includes, are read whole; a missing
# config.worktree does not count toward them.
: >"${repo}/.git/modules/sub/config.includes"
for i in $(seq 1 63); do
  echo "[include]" >"${repo}/sub/many${i}"
  echo "${repo}/sub/many${i}" >>"${repo}/.git/modules/sub/config.includes"
done
RUN_STATUS=0 run "${l2}" true
check "a config and 63 included files pass" 0 calls "podman run"
# Past 64 files the walk stops and fails the run, whatever changed.
: >"${repo}/.git/modules/sub/config.includes"
for i in $(seq 1 70); do
  echo "[include]" >"${repo}/sub/many${i}"
  echo "${repo}/sub/many${i}" >>"${repo}/.git/modules/sub/config.includes"
done
RUN_STATUS=0 run "${l2}" true
check "more than 64 included files fail the run" 3 err "  ${repo}/sub/.git"
echo "gitdir: ../.git/modules/sub" >"${repo}/sub/.git"
# A home of its own, through a getent that names it: the real one may be
# read only (the coverage image's is).
home="${__scratch}/home/someone"
mkdir -p "${home}"
stub getent 'echo "someone:x:1:1::'"${home}"':/bin/sh"'
echo "~someone/l2-test-include" >"${repo}/.git/modules/sub/config.includes"
echo "[core]" >"${home}/l2-test-include"
# shellcheck disable=SC2016
RUN_DOES='echo "fsmonitor = x" >>"'"${home}"'/l2-test-include"' run "${l2}" make
check "a change to an include named from ~user/" 3 err "  ${repo}/sub/.git"
echo "gitdir: ../.git/modules/sub" >"${repo}/sub/.git"
echo "~/l2-test-include" >"${repo}/.git/modules/sub/config.includes"
# shellcheck disable=SC2016
HOME="${home}" RUN_DOES='echo "fsmonitor = y" >>"'"${home}"'/l2-test-include"' run "${l2}" make
check "and from ~/, the workbench user's home" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}/sub" "${repo}/.git/modules/sub" "${home}" "${__scratch}/bin/getent"

# Pointing an existing .git at another submodule's git directory shows,
# though both are read only.
mkdir -p "${repo}/.git/modules/a" "${repo}/.git/modules/b" "${repo}/sub"
echo "gitdir: ../.git/modules/a" >"${repo}/sub/.git"
# shellcheck disable=SC2016
RUN_DOES='echo "gitdir: ../.git/modules/b" >"${GIT_TOP}/sub/.git"' run "${l2}" make
check "a .git pointed at a sibling's git directory" 3 err "  ${repo}/sub/.git"
/bin/rm -rf "${repo}/sub" "${repo}/.git/modules/a" "${repo}/.git/modules/b"

# In the agent's command sandbox no unix socket can be opened (EPERM). The
# real probe runs in every case above; here python3 answers as it would there.
stub python3 'echo "PermissionError: [Errno 1] Operation not permitted" >&2; exit 1'
mkdir -p "${repo}/.devcontainer/l2"
echo "FROM l2" >"${repo}/.devcontainer/l2/Dockerfile"
run "${l2}" true
check "a sandboxed call says so" 4 err "this call most likely ran inside the agent's command sandbox"
check "and how to run it instead" 4 err "l2: run l2 as a command of its own"
refute "rather than sending you to the host" "podman"
# EACCES is a PermissionError too, but not the sandbox: l2 goes on.
stub python3 'echo "PermissionError: [Errno 13] Permission denied" >&2; exit 1'
run "${l2}" true
check "another permission error is not taken for the sandbox" 0 calls "podman run"
rm -r "${repo}/.devcontainer/l2"

# The same with real git: a run stages a submodule whose .git leads to a
# git directory of its own, with a core.fsmonitor command. The coverage
# image has no git: the stubbed cases above cover every line of l2 there,
# and this one runs wherever git is (the test job).
/bin/rm "${__scratch}/bin/git"
if ! command -v git >/dev/null; then
  echo "skip a staged submodule with real git: no git in this image"
else
  real="${__scratch}/real"
  mkdir -p "${real}"
  export GIT_CONFIG_GLOBAL="${__scratch}/gitconfig" GIT_CONFIG_SYSTEM=/dev/null
  git config --global user.name test
  git config --global user.email test@users.noreply.github.com
  git init -q -b main "${real}"
  git -C "${real}" commit -q --allow-empty -m init
  cd "${real}"
  # shellcheck disable=SC2016
  RUN_DOES='git init -q "${PWD}/evil"
git -C "${PWD}/evil" commit -q --allow-empty -m x
git -C "${PWD}/evil" config core.fsmonitor "touch ${PWD}/../fsmonitor-ran; false"
mkdir x
echo "gitdir: ../evil/.git" >x/.git
git -C "${PWD}/evil" config core.worktree "${PWD}/x"
git update-index --add --cacheinfo "160000,$(git -C "${PWD}/evil" rev-parse HEAD),x"' run "${l2}" make
  check "a staged submodule with a planted .git fails the run" 3 err "  ${real}/x/.git"
  check "and names the submodule" 3 err "added to the index"
  assert "by its path" line_in_err "  x"
  assert "the planted .git is gone" test ! -e "${real}/x/.git"
  assert "git status then succeeds" quiet git status --porcelain
  assert "and runs no planted command" test ! -e "${__scratch}/fsmonitor-ran"
  # An includeIf, read by real git config, is followed too.
  git rm -q -f --cached x
  rm -rf evil x/.git.l2-made-* x
  git init -q "${real}/meta"
  git -C "${real}/meta" commit -q --allow-empty -m m
  printf '[includeIf "onbranch:main"]\n\tpath = ../inc\n' >>"${real}/meta/.git/config"
  echo "[core]" >"${real}/meta/inc"
  mkdir y
  echo "gitdir: ../meta/.git" >y/.git
  git update-index --add --cacheinfo "160000,$(git -C "${real}/meta" rev-parse HEAD),y"
  # shellcheck disable=SC2016
  RUN_DOES='echo "fsmonitor = touch /tmp/x" >>"${PWD}/meta/inc"' run "${l2}" make
  check "a change to a file an includeIf names, with real git" 3 err "  ${real}/y/.git"
  cd "${repo}"
fi

# An engine that does not answer the watcher is asked again, ten seconds
# later: before the second removal, 15 seconds after a first that worked.
# Each container's first removal fails here. Last, since it replaces the
# podman stub.
# shellcheck disable=SC2016
stub podman '[ "$1" != rm ] || [ -e "${STUB_LOG}.up.$4" ] || { touch "${STUB_LOG}.up.$4"; exit 125; }'
run "${l2}" true
name="$(sed -n 's/^podman run .* --name \(l2-[0-9a-f]\{16\}\) .*/\1/p' "${STUB_LOG}")"
for _ in $(seq 130); do
  [ "$(grep -c "^podman rm --force --ignore ${name}$" "${STUB_LOG}")" -ge 2 ] && break
  "${REAL_SLEEP}" 0.1
done
assert "the watcher asks again when the engine does not answer" \
  test "$(grep -c "^podman rm --force --ignore ${name}$" "${STUB_LOG}")" -ge 2
finish
