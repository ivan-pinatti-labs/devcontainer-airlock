#!/usr/bin/env bash
#
# Tests for images/workbench/share/lfs-pre-push, the pre-push hook
# l2-hooks-install installs as is for a repository that keeps files in Git
# LFS and lists no pre-push hook. git and git-lfs are stubs.
# shellcheck source=tests/shell-test-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/shell-test-lib.sh"

# shellcheck disable=SC2016 # expanded when the stub runs
stub git 'sed "s/^/lfs read: /" >>"${STUB_LOG}"; [ -z "${LFS_FAILS:-}" ]'
stub git-lfs
refs="refs/heads/x 1111 refs/heads/x 0000"
run images/workbench/share/lfs-pre-push origin git@github.com:acme/app.git <<<"${refs}"
check "Git LFS uploads what the push needs" 0 calls "git lfs pre-push origin git@github.com:acme/app.git"
check "reading the refs pushed" 0 calls "lfs read: ${refs}"
LFS_FAILS=1 run images/workbench/share/lfs-pre-push origin git@github.com:acme/app.git <<<"${refs}"
check "a failed upload fails the push" 1 calls "lfs read: ${refs}"

# Without git-lfs (a push from a host that lacks it): a PATH holding bash
# alone, since an image with git-lfs has it in /usr/bin.
mkdir "${__scratch}/bash-only"
ln -s "$(command -v bash)" "${__scratch}/bash-only/bash"
PATH="${__scratch}/bash-only" run images/workbench/share/lfs-pre-push origin x <<<"${refs}"
check "without git-lfs the push fails, saying why" 1 err \
  "pre-push: this repository keeps files in Git LFS, and git-lfs is not installed to upload them"
refute "uploading nothing" "git lfs"

finish
