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


def test_the_init_script_reads_the_mirror_and_redirects_only_inside_its_check():
    # A text check, not a Gradle run (docs/LAYERS.md, "Measured", has the
    # build): every redirect is set up after the check that a mirror is set.
    assert "System.getenv('AIRLOCK_MIRROR')" in INIT
    check = re.search(r"^if \(mirror\) \{", INIT, re.MULTILINE)
    assert check
    for hook in ("beforeSettings", "allprojects", "redirect("):
        assert INIT.index(hook) > check.start()
