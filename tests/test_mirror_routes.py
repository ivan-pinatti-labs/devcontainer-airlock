"""The package mirror's three lists agree: every gate route names a Nexus
repository that is provisioned, and every Maven repository Gradle's init
script redirects to the gate has a route there, whose backend proxies the
very address the script redirects from."""

from __future__ import annotations

import json
import re
import tomllib

import pytest
from conftest import REPO_ROOT

GATE = REPO_ROOT / "images/mirror-gate"
ROUTES = tomllib.loads((GATE / "routes/nexus.toml").read_text())
REPOSITORIES = {
    r["spec"]["name"]: r
    for r in json.loads((GATE / "backends/nexus/repositories.json").read_text())
}
INIT = (REPO_ROOT / "images/l2/mirror.init.gradle").read_text()
# 'https://upstream' : 'route', as the script's map writes them.
REDIRECTS = dict(re.findall(r"'(https://[^']+)'\s*:\s*'([a-z-]+)'", INIT))


def strip(url):
    return url.rstrip("/")


@pytest.mark.parametrize("route", ROUTES["route"], ids=lambda r: r["prefix"])
def test_every_route_names_a_provisioned_repository(route):
    name = route["target"].removeprefix("/repository/").rstrip("/")
    assert name in REPOSITORIES


def test_the_init_script_redirects_the_repositories_gradle_names():
    assert set(REDIRECTS.values()) == {"central", "google", "gradle-plugins", "flutter"}


@pytest.mark.parametrize(("upstream", "route"), sorted(REDIRECTS.items()))
def test_each_redirect_has_a_route_whose_backend_proxies_that_address(upstream, route):
    gate = {r["prefix"]: r for r in ROUTES["route"]}[f"/maven/{route}/"]
    repo = REPOSITORIES[gate["target"].removeprefix("/repository/").rstrip("/")]
    assert repo["format"] == "maven"
    remote = strip(repo["spec"]["proxy"]["remoteUrl"])
    # The older name of a repository only redirects to the one proxied.
    aliases = {
        "https://repo1.maven.org/maven2": "https://repo.maven.apache.org/maven2",
        "https://maven.google.com": "https://dl.google.com/dl/android/maven2",
    }
    assert remote == aliases.get(upstream, upstream)


def guarded_block(text, opening):
    """The text between `opening`'s brace and the one closing it."""
    start = text.index(opening) + len(opening)
    depth = 1
    for i in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[start:i]
    raise AssertionError(f"{opening} is never closed")


def test_the_init_script_redirects_only_inside_its_check_for_a_mirror():
    # Read as text, not run by Gradle (docs/LAYERS.md, "Measured", has the
    # build): every hook is inside the block that runs only with a mirror,
    # and nothing else is outside it.
    assert "System.getenv('AIRLOCK_MIRROR')" in INIT
    inside = guarded_block(INIT, "\nif (mirror) {")
    for hook in (
        "beforeSettings",
        "settingsEvaluated",
        "allprojects",
        ".all {",
        "DependencyResolutionListener",
        "eachPlugin",
    ):
        assert hook in inside
    outside = INIT.replace(inside, "")
    code = [
        line
        for line in outside.splitlines()
        if line.strip() and not line.strip().startswith("//")
    ]
    assert code == [
        "def mirror = System.getenv('AIRLOCK_MIRROR')?.replaceAll('/+$', '')",
        "if (mirror) {}",
    ]
