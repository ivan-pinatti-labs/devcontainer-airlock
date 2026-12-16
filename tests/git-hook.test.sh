#!/usr/bin/env bash
#
# Tests for images/workbench/share/git-hook, in the form l2-hooks-install
# installs it: rendered for pre-commit. It is rendered under kcov-rendered,
# at the template's own path, which is how `make coverage` counts its lines
# for the template (the Makefile's SHELL_SCRIPTS notes); rendering keeps
# every line where it was, which the first check holds it to.
# shellcheck source=tests/shell-test-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/shell-test-lib.sh"

template="${__repo}/images/workbench/share/git-hook"
hooks="${__scratch}/kcov-rendered/images/workbench/share"
hook="${hooks}/git-hook"
mkdir -p "${hooks}"
sed "s/@HOOK_TYPE@/pre-commit/g" "${template}" >"${hook}"
assert "rendering keeps every line where it was" \
  test "$(wc -l <"${hook}")" -eq "$(wc -l <"${template}")"
assert "and fills in every placeholder" \
  test "$(grep -c @HOOK_TYPE@ "${hook}")" -eq 0

stub l2
stub l2-pre-commit
run "${hook}" one two
check "prepares the hook environments in L2, with network, read only" 0 calls \
  "l2 --net --ro -- l2-prepare-hooks"
check "then runs the hooks in L2" 0 calls \
  "l2-pre-commit hook-impl --config=.pre-commit-config.yaml --hook-type=pre-commit --hook-dir ${hooks} -- one two"

stub l2 'echo "no egress"; exit 1'
run "${hook}"
check "an environment that cannot be prepared fails the hook" 1 err "no egress"
refute "before any hook runs" "l2-pre-commit"

# The pre-push hook. git grep finds a Git LFS filter in the commit pushed
# when LFS is set, and git log a commit pushed that changed one when
# LFS_LOG is; the hook runners, l2 included, log what they read from
# standard input.
sed "s/@HOOK_TYPE@/pre-push/g" "${template}" >"${hook}"
# shellcheck disable=SC2016 # expanded when the stubs run
stub l2 'sed "s/^/l2 read: /" >>"${STUB_LOG}"'
# shellcheck disable=SC2016
stub git '
case "$*" in
  "grep "*) [ -n "${LFS:-}" ] ;;
  "log "*) [ -z "${LFS_LOG:-}" ] || echo 2222 ;;
  "lfs pre-push "*) sed "s/^/lfs read: /" >>"${STUB_LOG}"; [ -z "${LFS_FAILS:-}" ] ;;
esac'
# shellcheck disable=SC2016
stub l2-pre-commit 'sed "s/^/checks read: /" >>"${STUB_LOG}"; [ -z "${CHECKS_FAIL:-}" ]'
refs="refs/heads/x 1111 refs/heads/x 0000"
run "${hook}" origin git@github.com:acme/app.git <<<"${refs}"
check "without Git LFS, a push runs the checks alone" 0 calls "checks read: ${refs}"
refute "the environments being prepared without the refs" "l2 read:"
refute "and no Git LFS upload" "lfs pre-push"
LFS_LOG=1 run "${hook}" origin git@github.com:acme/app.git <<<"${refs}"
check "a commit pushed that changed the filter counts too" 0 calls \
  "git log --full-history -G ^[[:space:]]*[^#[:space:]].*[[:space:]]filter=lfs --format=%H -n 1 1111 --not --remotes=origin -- .gitattributes */.gitattributes"
check "even when the tip no longer names it" 0 calls "lfs read: ${refs}"
LFS=1 run "${hook}" origin git@github.com:acme/app.git <<<"${refs}"
check "with Git LFS, the checks read the refs pushed" 0 calls "checks read: ${refs}"
check "looked for in the commit pushed" 0 calls \
  "git grep -q -e ^[[:space:]]*[^#[:space:]].*[[:space:]]filter=lfs 1111 -- .gitattributes */.gitattributes"
check "then Git LFS uploads, here" 0 calls "git lfs pre-push origin git@github.com:acme/app.git"
check "reading the same refs" 0 calls "lfs read: ${refs}"
LFS=1 CHECKS_FAIL=1 run "${hook}" origin git@github.com:acme/app.git <<<"${refs}"
check "failed checks fail the push" 1 calls "checks read: ${refs}"
refute "before anything is uploaded" "lfs pre-push"
LFS=1 LFS_FAILS=1 run "${hook}" origin git@github.com:acme/app.git <<<"${refs}"
check "a failed upload fails the push" 1 calls "lfs read: ${refs}"
deletion="(delete) 0000000000 refs/heads/x 1111"
LFS=1 run "${hook}" origin git@github.com:acme/app.git <<<"${deletion}"
check "a deleted branch is pushed with the checks alone" 0 calls "checks read: ${deletion}"
refute "with no commit to look in" "git grep"
refute "and nothing is uploaded" "lfs pre-push"
sed "s/@HOOK_TYPE@/pre-commit/g" "${template}" >"${hook}"

# Outside the workbench: no l2 anywhere on PATH.
rm "${__scratch}/bin/l2"
# A sh script, which kcov does not trace: only the hook is to be counted.
# shellcheck disable=SC2016 # expanded when the hook runs
printf '#!/bin/sh\necho "pre-commit.pre-l2 $*" >>"${STUB_LOG}"\necho "previous hook ran"\n' \
  >"${hooks}/pre-commit.pre-l2"
chmod +x "${hooks}/pre-commit.pre-l2"
PATH="${__scratch}/bin:/usr/bin:/bin" run "${hook}" one
check "without l2, the hook that was there before runs" 0 out "previous hook ran"
check "with the same arguments" 0 calls "pre-commit.pre-l2 one"

rm "${hooks}/pre-commit.pre-l2"
PATH="${__scratch}/bin:/usr/bin:/bin" run "${hook}"
check "without either, the commit fails saying where to make it" 1 err \
  "pre-commit: this hook runs in L2; commit from the workbench"

finish
