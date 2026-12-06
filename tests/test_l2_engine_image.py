"""The L2 engine image's Dockerfile installs what nested networks need.

The image installs with --no-install-recommends, and podman's network stack
leans on recommends: netavark only recommends aardvark-dns and nftables.
Without aardvark-dns, containers on a network a run makes cannot resolve
each other by name (#345); without nftables, a bridge network does not come
up (docs/IMAGES.md). A build would not notice either missing.
"""

from __future__ import annotations

import re
import shlex

import pytest
from conftest import REPO_ROOT

TEXT = (REPO_ROOT / "images/l2-engine/Dockerfile").read_text()


def installed() -> set[str]:
    """The packages every apt-get install in the image names, however its
    lines are broken: comment lines are dropped first, as the builder drops
    them inside a continued instruction, then each RUN instruction is joined
    and read as words."""
    kept = "\n".join(
        line for line in TEXT.splitlines() if not line.lstrip().startswith("#")
    )
    joined = re.sub(r"\\\n", " ", kept)
    packages = set()
    for line in joined.splitlines():
        if not line.startswith("RUN "):
            continue
        for command in re.split(r"&&|;", line[4:]):
            words = shlex.split(command)
            if words[:2] == ["apt-get", "install"]:
                packages |= {w for w in words[2:] if not w.startswith("-")}
    return packages


def test_the_engine_installs_with_apt():
    assert installed()


@pytest.mark.parametrize(
    "package", ["podman", "aardvark-dns", "nftables", "passt", "catatonit"]
)
def test_the_engine_installs(package):
    assert package in installed()
