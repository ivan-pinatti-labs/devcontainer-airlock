#!/usr/bin/env bash
#
# Tests for images/workbench/share/lfs-pre-push, the pre-push hook
# l2-hooks-install installs as is for a repository that keeps files in Git
# LFS and lists no pre-push hook. It is copied into a hooks folder under
# kcov-rendered, at its own path below that, as git-hook.test.sh does, so a
# previous hook can sit beside it and `make coverage` still counts its lines.
# git, git-lfs and l2 are stubs.
# shellcheck source=tests/shell-test-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/shell-test-lib.sh"

hooks="${__scratch}/kcov-rendered/images/workbench/share"
hook="${hooks}/lfs-pre-push"
mkdir -p "${hooks}"
cp "${__repo}/images/workbench/share/lfs-pre-push" "${hook}"

# shellcheck disable=SC2016 # expanded when the stub runs
stub git 'sed "s/^/lfs read: /" >>"${STUB_LOG}"; [ -z "${LFS_FAILS:-}" ]'
stub git-lfs
stub l2
refs="refs/heads/x 1111 refs/heads/x 0000"
run "${hook}" origin git@github.com:acme/app.git <<<"${refs}"
check "Git LFS uploads what the push needs" 0 calls "git lfs pre-push origin git@github.com:acme/app.git"
check "reading the refs pushed" 0 calls "lfs read: ${refs}"
LFS_FAILS=1 run "${hook}" origin git@github.com:acme/app.git <<<"${refs}"
check "a failed upload fails the push" 1 calls "lfs read: ${refs}"

# In the workbench, a hook kept aside is for outside it.
# shellcheck disable=SC2016 # expanded when the hook runs
printf '#!/bin/sh\necho "pre-push.pre-l2 $*" >>"${STUB_LOG}"\n' >"${hooks}/pre-push.pre-l2"
chmod +x "${hooks}/pre-push.pre-l2"
run "${hook}" origin git@github.com:acme/app.git <<<"${refs}"
check "in the workbench, Git LFS uploads even with a previous hook" 0 calls "git lfs pre-push origin"
refute "which is not run there" "pre-push.pre-l2"

# Outside the workbench: a PATH holding bash and dirname alone, so no l2 and
# no git-lfs (an image with git-lfs has it in /usr/bin).
mkdir "${__scratch}/host"
ln -s "$(command -v bash)" "${__scratch}/host/bash"
ln -s "$(command -v dirname)" "${__scratch}/host/dirname"
PATH="${__scratch}/host" run "${hook}" origin git@github.com:acme/app.git <<<"${refs}"
check "outside it, the previous hook runs instead" 0 calls "pre-push.pre-l2 origin git@github.com:acme/app.git"
refute "and Git LFS does not" "git lfs"

rm "${hooks}/pre-push.pre-l2"
PATH="${__scratch}/host" run "${hook}" origin x <<<"${refs}"
check "with neither, the push fails, saying why" 1 err \
  "pre-push: this repository keeps files in Git LFS, and git-lfs is not installed to upload them"
refute "uploading nothing" "git lfs"

finish
