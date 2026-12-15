"""Tests for tests/shell-test-lib.sh's exit trap, which removes the scratch
directory and retries a removal that fails.

The shell coverage gate runs only the shell tests of the scripts it measures,
and leaves out tests/, so the library is tested from here. Each case runs a
small bash script that sources the library, puts an `rm` in front of the
library's own stubs that fails a given number of times before running the
real one, and exits with a given status. That `rm` sits outside the scratch
directory, so removing the directory cannot remove it.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import REPO_ROOT

DRIVER = """\
source "${LIB}"
export PATH="${FAKE_BIN}:${PATH}"
echo "${__scratch}"
exit "${EXIT_STATUS}"
"""
# Counts its calls in COUNT; fails the first FAILS of them.
FAKE_RM = """\
#!/bin/bash
n=$(($(cat "${COUNT}" 2>/dev/null || echo 0) + 1))
echo "${n}" >"${COUNT}"
[ "${n}" -gt "${FAILS}" ] || exit 1
exec "${REAL_RM}" "$@"
"""


@pytest.mark.parametrize(
    ("fails", "attempts", "removed"),
    [(0, 1, True), (2, 3, True), (5, 5, False)],
    ids=["first-try", "after-failures", "gives-up"],
)
@pytest.mark.parametrize("status", [0, 3])
def test_exit_trap_retries_the_removal(tmp_path, fails, attempts, removed, status):
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    rm = fake_bin / "rm"
    rm.write_text(FAKE_RM)
    rm.chmod(0o755)
    driver = tmp_path / "driver.sh"
    driver.write_text(DRIVER)
    count = tmp_path / "count"
    temp = tmp_path / "temp"
    temp.mkdir()

    result = subprocess.run(  # noqa: S603 # the script is this test's own
        [shutil.which("bash"), str(driver)],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "TMPDIR": str(temp),
            "LIB": str(REPO_ROOT / "tests" / "shell-test-lib.sh"),
            "FAKE_BIN": str(fake_bin),
            "COUNT": str(count),
            "FAILS": str(fails),
            "REAL_RM": shutil.which("rm"),
            "EXIT_STATUS": str(status),
        },
    )

    scratch = result.stdout.strip()
    assert scratch.startswith(str(temp)), result.stderr
    assert result.returncode == status
    assert int(count.read_text()) == attempts
    assert Path(scratch).exists() is not removed
