#!/usr/bin/env bash
#
# host/workbench and WORKBENCH_GH_SECRETS: owners with GitHub tokens of their
# own, each passed to the broker as a podman secret of its own.
# shellcheck source=tests/workbench/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

touch "${PODMAN_STATE}/secret/gh-devcontainer" "${PODMAN_STATE}/secret/gh-beta"
export WORKBENCH_GH_OWNERS=acme,Beta

WORKBENCH_GH_SECRETS="beta=gh-beta" run "${wb}" restart-broker # pragma: allowlist secret
check "an owner's own token goes in as a variable of its own" 0 calls \
  "--secret gh-beta,type=env,target=GH_TOKEN_1 --secret gh-devcontainer,type=env,target=GH_TOKEN -e GH_BROKER_OWNERS=acme,Beta -e GH_BROKER_TOKENS=beta=GH_TOKEN_1 -v"

touch "${PODMAN_STATE}/secret/gh-acme"
WORKBENCH_GH_SECRETS="acme=gh-acme Beta=gh-beta" run "${wb}" restart-broker # pragma: allowlist secret
check "with every owner given one, the default token is left out" 0 calls \
  "--secret gh-acme,type=env,target=GH_TOKEN_1 --secret gh-beta,type=env,target=GH_TOKEN_2 -e GH_BROKER_OWNERS=acme,Beta -e GH_BROKER_TOKENS=acme=GH_TOKEN_1,beta=GH_TOKEN_2 -v"
refute "not even as a default" "target=GH_TOKEN "

rm "${PODMAN_STATE}/secret/gh-devcontainer"
WORKBENCH_GH_SECRETS="acme=gh-acme beta=gh-beta" run "${wb}" restart-broker # pragma: allowlist secret
check "and need not exist" 0 out "workbench: gh broker restarted"
WORKBENCH_GH_SECRETS="beta=gh-beta" run "${wb}" restart-broker # pragma: allowlist secret
check "while an owner has none of its own, it must" 1 err \
  "workbench: no podman secret gh-devcontainer; create it: podman secret create gh-devcontainer <file holding the token>"

WORKBENCH_GH_SECRETS="beta" run "${wb}" restart-broker                                             # pragma: allowlist secret
check "a pair is OWNER=SECRET" 1 err "workbench: WORKBENCH_GH_SECRETS: 'beta' is not OWNER=SECRET" # pragma: allowlist secret
WORKBENCH_GH_SECRETS="beta=" run "${wb}" restart-broker                                            # pragma: allowlist secret
check "with both halves" 1 err "workbench: WORKBENCH_GH_SECRETS: 'beta=' is not OWNER=SECRET"      # pragma: allowlist secret
WORKBENCH_GH_SECRETS="gamma=gh-beta" run "${wb}" restart-broker                                    # pragma: allowlist secret
check "for an owner the broker may act on" 1 err \
  "workbench: WORKBENCH_GH_SECRETS: gamma is not in WORKBENCH_GH_OWNERS"
WORKBENCH_GH_SECRETS="beta=gh-gone" run "${wb}" restart-broker # pragma: allowlist secret
check "naming a secret that exists" 1 err \
  "workbench: no podman secret gh-gone (the token for beta); create it: podman secret create gh-gone <file holding the token>"
WORKBENCH_GH_SECRETS="beta=gh-beta BETA=gh-acme" run "${wb}" restart-broker # pragma: allowlist secret
check "one token an owner" 1 err "workbench: WORKBENCH_GH_SECRETS: beta is given two tokens"

touch "${PODMAN_STATE}/secret/gh-devcontainer"
WORKBENCH_GH_SECRETS="acme=gh-acme,beta=gh-beta" run "${wb}" restart-broker # pragma: allowlist secret
check "pairs may be separated by commas" 0 calls "-e GH_BROKER_TOKENS=acme=GH_TOKEN_1,beta=GH_TOKEN_2 -v"
WORKBENCH_GH_SECRETS="beta=gh=beta" run "${wb}" restart-broker                                          # pragma: allowlist secret
check "a secret holds no =" 1 err "workbench: WORKBENCH_GH_SECRETS: 'beta=gh=beta' is not OWNER=SECRET" # pragma: allowlist secret

# A wrong setting is caught before the running broker is removed.
container gh-broker running
WORKBENCH_GH_SECRETS="beta=gh-gone" run "${wb}" restart-broker # pragma: allowlist secret
check "a restart with a wrong setting fails" 1 err "workbench: no podman secret gh-gone"
refute "and leaves the running broker alone" "podman rm -f -t 5 gh-broker"

WORKBENCH_GH_OWNERS=acme,beta_org WORKBENCH_GH_SECRETS="beta_org=gh-beta" run "${wb}" restart-broker # pragma: allowlist secret
check "an owner name the broker would refuse fails here" 1 err \
  "workbench: WORKBENCH_GH_OWNERS: 'beta_org' is not a GitHub user or organization name"
refute "before the running broker is removed" "podman rm -f -t 5 gh-broker"

WORKBENCH_GH_OWNERS="ac me,beta" WORKBENCH_GH_SECRETS="beta=gh-beta" run "${wb}" restart-broker # pragma: allowlist secret
check "a space inside an owner name is no name" 1 err \
  "workbench: WORKBENCH_GH_OWNERS: 'ac me' is not a GitHub user or organization name"
WORKBENCH_GH_OWNERS=" acme , beta" WORKBENCH_GH_SECRETS="beta=gh-beta" run "${wb}" restart-broker # pragma: allowlist secret
check "spaces around one are fine" 0 out "workbench: gh broker restarted"

WORKBENCH_GH_OWNERS=" , " run "${wb}" restart-broker
check "commas and spaces alone name no owner" 1 err \
  "workbench: WORKBENCH_GH_OWNERS names no GitHub user or organization"
refute "and leave the running broker alone" "podman rm -f -t 5 gh-broker"

# WORKBENCH_GH_UPSTREAM_SECRET: the token for issue posts outside the owners,
# with the cap and the words a post may never hold.
gone gh-broker
stub uname 'echo lab-host'
run "${wb}" restart-broker
check "without the upstream token the broker gets none" 0 out "workbench: gh broker restarted"
refute "nor its limits" "GH_BROKER_UPSTREAM_DAILY"
refute "nor the private terms" "GH_BROKER_PRIVATE_TERMS"

touch "${PODMAN_STATE}/secret/gh-upstream"
WORKBENCH_GH_UPSTREAM_SECRET=gh-upstream WORKBENCH_GH_PRIVATE_TERMS=lab-one,Project-X \
  run "${wb}" restart-broker # pragma: allowlist secret
check "the upstream token goes in with its cap and this host's name" 0 calls \
  "-v ${WORKBENCH_ROOT}:${WORKBENCH_ROOT}:ro --secret gh-upstream,type=env,target=GH_UPSTREAM_TOKEN -e GH_BROKER_UPSTREAM_DAILY=3 -e GH_BROKER_PRIVATE_TERMS=lab-one,Project-X,lab-host -v ${XDG_RUNTIME_DIR}/workbench-gh-state:/var/lib/gh-broker:Z -e GH_BROKER_STATE=/var/lib/gh-broker/upstream-posts "

WORKBENCH_GH_UPSTREAM_SECRET=gh-upstream WORKBENCH_GH_UPSTREAM_DAILY=0 run "${wb}" restart-broker # pragma: allowlist secret
check "a cap of 0 posts nothing unattended" 0 calls \
  "-e GH_BROKER_UPSTREAM_DAILY=0 -e GH_BROKER_PRIVATE_TERMS=lab-host "

container gh-broker running
WORKBENCH_GH_UPSTREAM_SECRET=gh-gone run "${wb}" restart-broker # pragma: allowlist secret
check "the upstream secret must exist" 1 err \
  "workbench: no podman secret gh-gone (the upstream token); create it: podman secret create gh-gone <file holding the token>"
refute "checked before the running broker is removed" "podman rm -f -t 5 gh-broker"

WORKBENCH_GH_UPSTREAM_DAILY=three run "${wb}" restart-broker
check "the cap is a number" 1 err \
  "workbench: WORKBENCH_GH_UPSTREAM_DAILY: 'three' is not a number of posts"
refute "checked before the running broker is removed" "podman rm -f -t 5 gh-broker"

stub uname 'echo Fedora'
WORKBENCH_GH_UPSTREAM_SECRET=gh-upstream WORKBENCH_GH_PRIVATE_TERMS=lab-one run "${wb}" restart-broker # pragma: allowlist secret
check "a distribution's default host name is no private term" 0 calls \
  "-e GH_BROKER_PRIVATE_TERMS=lab-one "

# The same three settings, from the host's config file.
stub uname 'echo lab-host'
mkdir -p "${HOME}/.config/workbench"
assert "no config file of the test's own is overwritten" test ! -e "${HOME}/.config/workbench/config"
printf '%s\n' WORKBENCH_GH_UPSTREAM_SECRET=gh-upstream WORKBENCH_GH_UPSTREAM_DAILY=5 \
  WORKBENCH_GH_PRIVATE_TERMS=lab-one >"${HOME}/.config/workbench/config" # pragma: allowlist secret
run "${wb}" restart-broker
check "the config file sets them too" 0 calls \
  "--secret gh-upstream,type=env,target=GH_UPSTREAM_TOKEN -e GH_BROKER_UPSTREAM_DAILY=5 -e GH_BROKER_PRIVATE_TERMS=lab-one,lab-host "
rm "${HOME}/.config/workbench/config"

finish
