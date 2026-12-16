"""The egress sets as shipped in images/egress-proxy/sets/.

Each destination here was added for a measured need (issue 111), so taking
one out breaks something that worked: a Docker Hub pull, an ECR Public pull,
govulncheck's default database, or reading an aports issue.
"""

# cspell:words dualstack glxqk uabbnd
from __future__ import annotations

import tomllib

import pytest
from conftest import REPO_ROOT

SETS = REPO_ROOT / "images/egress-proxy/sets"


def domains(name):
    with open(SETS / f"{name}.toml", "rb") as handle:
        return tomllib.load(handle)["domains"]


@pytest.mark.parametrize(
    ("name", "domain"),
    [
        # Docker Hub's blob downloads redirect here (measured 2026-10-07).
        ("docker-hub", "docker-images-prod.s3.dualstack.us-east-1.amazonaws.com"),
        ("aws", "public.ecr.aws"),
        # ECR Public's blob downloads redirect here (measured 2026-10-07).
        ("aws", "d2glxqk2uabbnd.cloudfront.net"),
        # What `terraform init` and `atmos vendor pull` reach in a repository
        # built on l2-aws-devops (measured 2026-11-02): the registry, which
        # sends HashiCorp's own providers to releases.hashicorp.com, a partner
        # provider to its GitHub release (a redirect to
        # release-assets.githubusercontent.com) and a module to git over
        # https on github.com.
        ("hashicorp", "registry.terraform.io"),
        ("hashicorp", "releases.hashicorp.com"),
        ("github", "github.com"),
        ("github", "release-assets.githubusercontent.com"),
        ("golang", "vuln.go.dev"),
        ("alpine", "gitlab.alpinelinux.org"),
        # A registry's own record of when a digest was pushed, which is what
        # docker-torrent-box-with-vpn's manual image releases check for an
        # image Renovate cannot age (its issue 321).
        ("gcr", "gcr.io"),
        # Where Claude Code reaches every claude.ai connector (measured
        # 2026-11-10, the proxy refusing it for each one).
        ("claude-connectors", "mcp-proxy.anthropic.com"),
        # Codex's API, its login and the ChatGPT backend a ChatGPT login
        # sends requests to, for the review broker.
        ("openai", "api.openai.com"),
        ("openai", "auth.openai.com"),
        ("openai", "chatgpt.com"),
        # An upstream merge request or issue hosted on GitLab, which
        # docker-torrent-box-with-vpn's issue 584 waits on (issue 342).
        ("gitlab", "gitlab.com"),
        # GitHub's documentation, the short links its own error annotations
        # use, and its status page (issue 342).
        ("github-docs", "docs.github.com"),
        ("github-docs", "gh.io"),
        ("github-docs", "www.githubstatus.com"),
        # What a Flutter Android build asks for first, each refused before
        # these sets (measured 2026-12-08): packages, the Dart SDK and engine
        # artifacts, the Android SDK and Google's Maven repository, the
        # Gradle distribution, the plugin portal and Maven Central.
        ("flutter", "pub.dev"),
        ("flutter", "storage.googleapis.com"),
        ("android", "dl.google.com"),
        ("gradle", "services.gradle.org"),
        ("gradle", "plugins.gradle.org"),
        # The plugin portal answers a request for an artifact it hosts with
        # a 303 to this host.
        ("gradle", "plugins-artifacts.gradle.org"),
        ("gradle", "repo.maven.apache.org"),
        # What Git LFS reaches on GitHub (measured 2026-12-15, git-lfs 3.7.1
        # over ssh): the LFS API both ways, which the proxy refused before
        # this set, then the hosts it hands out, GitHub's for downloads and
        # its bucket for uploads.
        ("github-lfs", "lfs.github.com"),
        ("github-lfs", "github-cloud.githubusercontent.com"),
        ("github-lfs", "github-cloud.s3.amazonaws.com"),
    ],
)
def test_the_set_holds_the_destination(name, domain):
    assert domain in domains(name)
