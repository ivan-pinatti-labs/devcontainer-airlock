# shellcheck shell=bash
#
# Shared by the tests/*.test.sh files, which source it. Each test runs the
# script under test as its own bash process, with every external command it
# calls replaced by a stub on PATH, in a scratch directory removed afterwards.
# `make coverage` runs each test file under kcov and fails below 100% of the
# script's lines.

set -o errexit
set -o pipefail
set -o nounset

__repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
__scratch="$(mktemp -d)"
# A process a test left behind (l2's container watcher, which calls podman
# on its own schedule) can write into the scratch directory while it is being
# removed, and rm then fails on a directory no longer empty. Retried, so that
# does not fail a suite whose checks all passed; never slept between tries,
# since sleep may be a stub. tests/test_shell_test_lib.py tests it.
trap 'for _ in 1 2 3 4 5; do rm -rf "${__scratch}" 2>/dev/null && break; done' EXIT
__failures=0
__status=0
mkdir "${__scratch}/bin"
# The stubs log their calls here, one line each.
export STUB_LOG="${__scratch}/calls"
: >"${STUB_LOG}"
# The real sleep, for stubs that have to take a moment.
REAL_SLEEP="$(command -v sleep)"
export REAL_SLEEP
export PATH="${__scratch}/bin:${PATH}"

# stub NAME [BODY]: a command on PATH that logs `NAME args` and then runs
# BODY (default: nothing, exit 0).
stub() {
  local name="${1}" body="${2:-}"
  # shellcheck disable=SC2016 # expanded when the stub runs
  printf '#!/bin/bash\necho "%s $*" >>"${STUB_LOG}"\n%s\n' "${name}" "${body}" \
    >"${__scratch}/bin/${name}"
  chmod +x "${__scratch}/bin/${name}"
}

# run SCRIPT [ARGS...]: runs it, recording its exit status, standard output
# and standard error for check. SCRIPT is relative to the repository root,
# or absolute.
run() {
  local script="${1}"
  shift
  [[ "${script}" == /* ]] || script="${__repo}/${script}"
  : >"${STUB_LOG}"
  __status=0
  bash "${script}" "$@" >"${__scratch}/out" 2>"${__scratch}/err" || __status=$?
}

# check NAME STATUS STREAM TEXT: the last run exited STATUS and TEXT is in
# STREAM (out, err or calls).
check() {
  local name="${1}" want_status="${2}" stream="${3}" want_text="${4}"
  local file="${__scratch}/${stream}"
  if [[ "${__status}" -ne "${want_status}" ]]; then
    echo "FAIL ${name}: exit ${__status}, wanted ${want_status}" >&2
    __failures=$((__failures + 1))
  elif ! grep --quiet --fixed-strings -- "${want_text}" "${file}"; then
    echo "FAIL ${name}: '${want_text}' not in ${stream}" >&2
    __failures=$((__failures + 1))
  else
    echo "ok ${name}"
  fi
}

# refute NAME TEXT: TEXT is not among the stub calls of the last run.
refute() {
  if grep --quiet --fixed-strings -- "${2}" "${STUB_LOG}"; then
    echo "FAIL ${1}: '${2}' was called" >&2
    __failures=$((__failures + 1))
  else
    echo "ok ${1}"
  fi
}

# assert NAME COMMAND [ARGS...]: COMMAND succeeds.
assert() {
  local name="${1}"
  shift
  if "$@"; then
    echo "ok ${name}"
  else
    echo "FAIL ${name}" >&2
    __failures=$((__failures + 1))
  fi
}

# pinned SCRIPT NAME: the image SCRIPT pins in its `NAME=` assignment, quotes
# dropped. Read rather than written out, so a bot bump of the pin does not
# fail the tests that look for it. When there is no such assignment it prints
# a marker no call can contain, so the check using it fails rather than
# matching an empty string as a prefix.
pinned() {
  local image
  image="$(sed -n "s/^${2}=\"\{0,1\}\([^\"]*\)\"\{0,1\}\$/\1/p" "${__repo}/${1}")"
  printf '%s' "${image:-<no ${2} pinned in ${1}>}"
}

finish() {
  if [[ "${__failures}" -gt 0 ]]; then
    echo "${__failures} failed" >&2
    exit 1
  fi
}
