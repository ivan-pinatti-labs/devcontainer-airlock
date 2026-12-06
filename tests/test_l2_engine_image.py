"""The L2 engine image's Dockerfile installs what nested networks need.

The image installs with --no-install-recommends, and podman's network stack
leans on recommends: netavark only recommends aardvark-dns and nftables.
Without aardvark-dns, containers on a network a run makes cannot resolve
each other by name (#345); without nftables, a bridge network does not come
up (docs/IMAGES.md). A build would not notice either missing.
"""

from __future__ import annotations

import re

import pytest
from conftest import REPO_ROOT

TEXT = (REPO_ROOT / "images/l2-engine/Dockerfile").read_text()


def installed() -> set[str]:
    """The packages the image's apt-get install line names."""
    match = re.search(
        r"apt-get install -y --no-install-recommends \\\n((?:\s+[a-z0-9.+-]+ \\\n)+)",
        TEXT,
    )
    assert match, "no apt-get install step found"
    return {word for word in match.group(1).split() if word != "\\"}


@pytest.mark.parametrize(
    "package", ["podman", "aardvark-dns", "nftables", "passt", "catatonit"]
)
def test_the_engine_installs(package):
    assert package in installed()
