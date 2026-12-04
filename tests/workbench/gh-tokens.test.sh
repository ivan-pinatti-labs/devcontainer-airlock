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

finish
