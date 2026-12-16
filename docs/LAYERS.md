# The layers

How the images in this repository fit together, what each one is allowed to
see, and how to use them day to day.
[ARCHITECTURE.md](ARCHITECTURE.md) has the same in one picture, with tables
of who talks to whom and how anything reaches the internet.

<!-- cspell:words tinyproxy userns initializeCommand codeload conmon gradlew -->

## Why layers

Everything a developer runs used to run in one development container: the
coding agents, the editor's extensions, git, and every pre-commit hook, test
and package install. That container also held the GitHub token and the ssh
agent socket, so any hook, any npm postinstall script and any extension could
read the token, reach the network and plant code that ran later. Measured
2026-09-24: a test hook read the token, reached the internet, and set
`core.fsmonitor` in the repository's git config, which git would have run the
next time anyone used the repository.

The layers separate what you trust from what you only run.

```text
host         podman, the VS Code desktop, podman secrets. Nothing else runs here.
 ├─ ssh-agent        holds the ssh key; the key never leaves it
 ├─ gh-broker        holds the GitHub token; runs allowlisted gh commands
 ├─ review-broker    holds a Codex login of its own; runs the blind review
 ├─ egress-proxy     one per host: the only way out, by each workspace's sets
 ├─ workbench-claude you, Claude Code, its editor extension, git
 ├─ workbench-codex  you, Codex, its editor extension, git
 │                   each: no GitHub token, no ssh key, no direct network,
 │                   no container runtime, no other agent's login
 └─ L2 engine        starts L2 containers; the workspace, nothing else
       └─ L2         hooks, tests, installs, throwaway binaries
                     no network, no credentials, only the working tree
```

| Layer | Runs | Can reach |
| --- | --- | --- |
| host | podman, the editor's window | everything, which is why nothing else runs here |
| ssh-agent | `ssh-agent` | nothing: no network, read only, no capabilities |
| gh-broker | `gh` with the token | GitHub, for the commands in its allowlist |
| review-broker | `codex exec`, read only, with a login of its own | OpenAI's hosts (the `openai` set) through the proxy, and nothing else |
| egress-proxy | squid, one per host | for each workspace, the domains of that workspace's egress sets |
| workbench (one per agent) | that agent, the VS Code server and that agent's extensions, git | the proxy, the broker socket, the agent socket, the engine socket, the workspace, that agent's own login |
| L2 engine | rootless podman | the proxy, the workspace |
| L2 | pre-commit hooks, tests, package installs, anything the agents run that executes project code | the working tree, and the proxy only when a run asks for network |

L2 containers run in the engine, not in the workbench, so they cannot see
the workbench's processes or connect to anything it listens on (measured
2026-09-24; when they ran nested in the workbench they could list its
processes, read their command lines and reach its localhost). The workbench
itself has no container runtime and no FUSE device; its `podman` is a client
of the engine's socket.

## Using it

Once, on the host:

```shell
podman secret create gh-devcontainer /path/to/a/file/holding/the/token
ssh-keygen -t ed25519 -C devcontainer -f ~/.ssh/devcontainer/id_ed25519
mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/workbench"
echo WORKBENCH_GH_OWNERS=<your user or organization> >> "${XDG_CONFIG_HOME:-$HOME/.config}/workbench/config"
make workbench-pull      # the published images; or make workbench-build
```

`~/.config/workbench/config` holds the settings, one `KEY=value` per line; it
is read and never run, and an environment variable of the same name wins.
`WORKBENCH_GH_OWNERS` is the one without a default: the GitHub users or
organizations whose repositories the broker may act on, comma separated.
The others (the secret name, the key path, where the workspaces live, which
agents start) are listed by `host/workbench help`.

The token is a fine grained personal access token for the organization with:

| Permission | Access | Why |
| --- | --- | --- |
| Pull requests | read and write | open, comment on, edit, close and reopen pull requests |
| Issues | read and write | open and comment on issues |
| Contents | read and write | `gh pr ready` and `gh pr merge --auto`: GitHub requires contents write to take a pull request out of draft, surprising as that is ([cli/cli#6924](https://github.com/cli/cli/discussions/6924)), and to put one in the merge queue |
| Actions | read and write | follow checks, read run logs, and `gh run rerun` a run that failed on something outside the change (a flaky check, an outage) |
| Commit statuses | read | follow checks |

Nothing else: no administration, secrets or organization permissions. The
broker never lets contents write be used for anything but `gh pr ready` and
enqueueing a merge: it refuses every `gh api` call that is not a GET,
except a reply to a review comment and the GraphQL `resolveReviewThread`
mutation, and `gh pr merge --admin`, which would skip the queue. `gh pr
close` is allowed and `--delete-branch` on it is refused, since deleting
a branch is a contents write too. `gh pr reopen` brings back one closed
by mistake; agent-policy asks before it, except in an unattended session,
since a reopened bot pull request goes back to the workflows that approve
and merge it. Actions write reaches only `gh run rerun`: `gh workflow run`
and `gh run cancel` are not on the allowlist, and the api takes no other
write. Code still reaches GitHub only by `git push` over ssh, and `main`
only through the merge queue. The
key's public half is added to your GitHub account as an authentication key.

A fine grained token reaches the repositories of one owner. To work for more
than one, give each other owner a token of its own, made the same way for
that owner, in a podman secret of its own. Add the owner to the
`WORKBENCH_GH_OWNERS` line you have (the first line of a setting is the one
read, so edit it rather than add another), and name the secret in
`WORKBENCH_GH_SECRETS`, `OWNER=SECRET` pairs separated by spaces or commas:

The broker image has to be one that reads them, so update the images first
(`make workbench-pull` or `make workbench-build`).

```shell
podman secret create gh-other-org /path/to/a/file/holding/its/token
# in ~/.config/workbench/config:
#   WORKBENCH_GH_OWNERS=my-org,other-org
#   WORKBENCH_GH_SECRETS=other-org=gh-other-org
host/workbench restart-broker
```

The owners without one keep using `WORKBENCH_GH_SECRET`, which is needed
only while one is left. Each request then runs with one token, never more:
the token of the owner it names (`-R`, a URL given as an argument,
`--owner`, a search qualifier, `gh repo view`'s `OWNER/REPO`, a `gh api`
path, a GraphQL `owner` field or `owner:` in the query), else of the
repository gh picks in the folder it was run from (the remote `gh repo
set-default` marked, else upstream, github or origin, as gh does). So a
GraphQL call that names only ids, such as resolving a review thread, is made
from a checkout of that repository. A request with no owner to tell gets the
default token, and is refused when every owner has a token of its own; name
the repository then (`-R`, or for `gh api` a `repos/OWNER/REPO` path or an
`owner` field), or run it in a checkout. One naming owners with different
tokens is refused: ask for one owner at a time. A wrong guess fails closed,
since another owner's token cannot write to the repository and reads only
what is public. A running broker keeps the tokens it started with, so
restart it after a change.

Each day, from the repository you are working on:

```shell
make unlock              # type the key's passphrase; lasts 12 hours (HOURS=, up to 48)
make claude              # a new Claude Code session over the folder you are in,
                         # with voice and remote control (REMOTE=0: without)
make claude-plain        # neither voice nor remote control
make claude-supervised   # you drive; asks only for a judgment (docs/MODES.md)
make claude-unattended   # nobody to ask, the key unlocked 8 to 48 hours (docs/MODES.md)
make codex               # a new Codex session (no voice)
make sessions            # every session, running or stopped, and its branches
make claude resume=<id>  # continue that conversation in a new session
make attach-<session>    # resume a running or recent one; stop-, shell- for running ones
make session-attach S=x  # any session by name; session-shell, -stop, -prune too
make prune               # remove stopped sessions holding nothing of their own
make claude-shell        # or codex-shell: a terminal in the workspace workbench
make scrub               # find and redact secrets agents wrote into their history
                         # (docs/SCRUB.md); scrub-check is a dry run, scrub-list
                         # the secrets still to rotate
```

`make` alone lists the targets, and Tab completes them. They come from
`host/workbench.mk`, which each repository's Makefile includes, and call
`host/workbench` (`host/workbench help` has every command). `make claude` and
`make codex` start the workspace (proxy, broker, ssh-agent, L2 engine with
the current L2 image, both workbenches) when it is not running;
`make workbench-up` starts it on its own.

### One workbench per agent

Each agent has a workbench of its own, `workbench-claude-<folder>` and
`workbench-codex-<folder>`, and each mounts only that agent's login folder.
So neither agent can read the other's credentials, which a shared workbench
allowed (Claude Code's managed settings could only ask it not to read
Codex's). Both workbenches share the workspace, its L2 engine, its egress
proxy and the helpers, so they work on the same files and the same pull
requests. `WORKBENCH_AGENTS=claude host/workbench up` starts one only.

The two images are targets of one Dockerfile. Everything below the agent's
own layer is built once and stored once, and the agent layer holds only that
agent's CLI, its managed policy and its editor extensions (measured
2026-09-26: 545 MB shared, 486 MB of Claude's own, 1.0 GB of Codex's, most of
it the Codex extension).

For the editor, attach VS Code to the workbench of the agent whose extension
you want (**Dev Containers: Attach to Running Container**). Each image
carries only its own agent's extension, and its machine settings title the
window "Claude workbench" or "Codex workbench" and color the title and
status bars (rust for Claude, green for Codex), so the window says which one
it is. The terminal and the editor are two views of the same container.

Copy and paste in the terminal work through the terminal itself: Ctrl+Shift+V
pastes in, and in a full screen program such as Claude Code, hold Shift while
dragging to select, then Ctrl+Shift+C. The workbench has no access to the
host's clipboard on purpose, since anything running in it could then read
whatever was last copied on the host; Claude Code's `/copy` therefore works
only in a terminal that honours the OSC 52 escape sequence.

The first time in a repository, inside either workbench:

```shell
l2-hooks-install         # git hooks that run pre-commit in L2
```

Then `git commit` and `git push` work as they always have. Hooks that were
installed before are kept as `<hook>.pre-l2` and still run when a commit is
made from outside the workbench. Log each agent in once in its own
workbench (`host/workbench claude`, `host/workbench codex`); their logins
live in `~/.local/share/workbench/claude` and `.../codex`, not in your own
`~/.claude` or `~/.codex`.

### More than one account

Someone with two subscriptions (work and personal, say) lists the extra
accounts in `WORKBENCH_ACCOUNTS` (`host/workbench help`): with
`WORKBENCH_ACCOUNTS=personal`, `make claude-personal` and `make
codex-personal` (and their `-shell` targets) start workbenches of their own,
`workbench-claude-personal-<folder>`, from the same images, with their own
login folder under `~/.local/share/workbench/`. Each logs in once. `make
claude` stays the default account. An account's name starts with a letter
or digit, then holds letters, digits, `_`, `.` or `-`, and is not a make
target's suffix (`shell`, `remote`, `plain`, `supervised`, `unattended`),
nor ends in `-` and one of them (`work-shell`). Any other stops `up` and
every session start before anything starts, naming it, and gets no make
targets (`down` and `status` still run). Claude Code's status line names the
account, and `WORKBENCH_STATUS_COLORS` can color it per account (The
coding agents, below); Codex has no such line.

Each workbench keeps its own Claude Code configuration and login: the
host's `~/.claude/settings.json` carries hooks that run on the host, which a
workbench must not be able to change. Session history can be shared all the
same, with `WORKBENCH_HISTORY` (say, `claude=~/.claude
claude-personal=~/.claude-personal`): the host's history for the workspace
path and the paths under it (transcripts and memory, nothing else) is
mounted into the matching workbench, so `claude --resume` there lists the
sessions started on the host, and the other way round. A history folder
counts as the workspace's when every session in it started in the
workspace or under it; one with no transcripts yet
counts only when it is the workspace's own. `up` names a folder it leaves
out because of where a session in it started, and that directory. Where
a session went after it started is not checked, so a host session that
started in the workspace and then worked elsewhere is shared with what it
read there. The
workbench's own `projects` folder and its mount points
are made as the user before the start, so Claude Code can still create a
folder of its own beside them.

One folder is not held to where its sessions started: the workspace's own,
made a link on the host, which no workbench can do (the host `projects`
folder holding it is never mounted). Its target is mounted whatever paths
its transcripts record, so a copy of a repository (a trial clone, say)
resumes the original's sessions, and the host agent reads and writes the
same files from either path. A folder under the workspace's name and a
suffix (`-sub`) that is a link still has to pass the check.

```bash
# The copy's own folder, if up or Claude Code made it already, goes first:
# ln would otherwise put the link inside it. -T refuses a folder there.
mv ~/.claude/projects/-home-me-trial-app ~/.claude/projects/-home-me-trial-app.old
ln -sT ~/.claude/projects/-home-me-src-app ~/.claude/projects/-home-me-trial-app
```

Any link there, under the workspace's name or a suffix of it, has to name
another folder of the same `projects` folder, whose path holds no colon
(podman's `-v` splits on them); one to anything else, which would be
mounted and relabelled whole, is left out and named, and so is one to no
folder. The copy's sessions land in the original's folder with the copy's
path, and the original keeps sharing it: in the workspace's own folder,
when it is no link, a session started in a path whose own folder links to
it counts as the workspace's (never in a folder under a suffix, which is
another path's). Removing the link takes that back, so the original's
folder is left out until the copy's transcripts in it move to a folder of
their own (the copy's, made again). A link names a folder, not a path, so
it serves every workspace whose path gives that name (`/work/foo-bar` and
`/work/foo/bar` alike), as the host's own Claude Code already files both
paths' sessions in that one folder. History mounts are made when a
workbench starts, so a link made or removed reaches a workspace whose
workbench runs at its next start, after `make workbench-down` or the session's
stop.

### Sessions

`make claude` and `make codex` each start a session (docs/SESSIONS.md):
one agent run with a workbench, an internal network and an L2 engine of its
own, named at random (`brave-otter`). Sessions run side by side, in any mix
of agents and accounts, and cannot reach each other's processes, files or
containers. Each runs at a level, hardened unless `make claude-supervised` or
`make claude-unattended` started it: how far the agent goes without asking
you, never what it can reach, apart from the few GitHub commands the
unattended level's broker list adds (docs/MODES.md). A session reads the
workspace's clones read only and writes
only in its own folder in each repository, `<repo>/.claude/worktrees/<name>`.
Other sessions' folders are inside the read only clone, so a session can
read them but not write them. The workspace folder's own `.claude` is a
folder of the session's state with each of its entries mounted read only,
because Claude Code's command sandbox creates placeholders there (`skills/`,
`hooks/` and more) before running anything; those stay with the session and
never reach the real folder.
`airlock-worktree <repo> [<branch>]`, run in the session, clones the
repository there, independent of the main clone. A bare `<repo>` name is
looked up in the current folder, then in the workspace's root
(`AIRLOCK_WORKSPACE`). A GitHub `https` origin keeps fetching over `https`
and gets an ssh push URL, since pushes go through the ssh-agent. In a
repository that keeps files in Git LFS, the clone checks out their content,
copied from the main clone's LFS store (read only, no network), then
asked of origin for whatever that store lacks; a file neither has stays a
pointer, and `airlock-worktree` names it. Git LFS talks to GitHub over ssh
as well (`git-lfs-authenticate`, through the agent, which a private
repository needs), and uploads a push's objects from the pre-push hook, in
the workbench, for a push whose commits use it: `l2-hooks-install` adds that
hook for such a repository (the upload alone when its configuration lists
no pre-push hooks), or Git LFS installs its own where there is no
pre-commit configuration. The workbench and L2 images both carry git-lfs,
with its filters in the system git configuration, so `git status` is clean
in either, and a file whose content cannot be had stays a pointer, with
git-lfs saying so, rather than stopping a checkout. Over ssh, as set
up here, GitHub sends Git LFS to `lfs.github.com` for each download and
upload, then to its storage hosts, all in the `github-lfs` egress set
(below): without it, an object missing from the main clone, and a push that
adds one, fail at the proxy (`airlock-worktree` names the set when the
clone's files stay pointers; a push says only what git-lfs says). A
`.lfsconfig` naming another LFS server needs that server's hosts instead.
Transcripts, history and
memory stay shared: every session starts in the workspace's root, so it
writes under the same project. So does the account's agent folder, login
and settings with it: Claude Code saves its login by renaming a file over it
in that folder, so it cannot be shared on its own (docs/SESSIONS.md, "Why
the account folder is shared"). The session stops when its agent exits, and
its record, folders and engine stay, so `make attach-<name>` brings it back
with the same conversation, after a reboot too. `make prune` removes the
stopped ones whose clones hold no uncommitted change and no commit missing
from every remote.

`make scrub` runs the secret scan (docs/SCRUB.md) over the history: a
secret an agent printed is redacted once no session writes that file any
more, from the host side, in a container with no network working on copies,
and stays listed until it is rotated. It runs only when asked for, never at
a session's start or end.

### Several repositories at once

For work that spans repositories, start the workspace from the folder that
holds their clones side by side (one that is not itself in a git checkout):
`host/workbench up` there, or `host/workbench claude`. Or `make claude`, with
a Makefile in that folder that includes `devcontainer-airlock/host/workbench.mk`.
That is a group workspace:

- Each clone is mounted on its own, never the folder as a whole, so nothing
  else in it is relabelled. A clone marked worktree only brings just its git
  directory and its `.claude/worktrees`: its data stays where it is, and work
  in it happens in a worktree created from inside the workbench.
- Each repository keeps its own environment. `l2` in a checkout builds and
  uses that repository's L2 image and cache, as in its own workspace, so its
  hooks and tests run exactly as they would there.
- The proxy allows every egress set any of the repositories asks for, and the
  engine gets every profile any of them opts in to; each read from the
  checkout and from the remote's default branch, since a main clone may be
  behind. The folder's own `.devcontainer/egress-sets` and
  `workbench-profile`, when it has them, add to those.
- The folder's `CLAUDE.md`, `AGENTS.md` and `.claude` come along, so an
  agent started there reads the same instructions as one started on the
  host.
- The folder itself, in the workbench, is a directory kept with the
  workbench's state, `~/.local/share/workbench/groups/<name>-<hash>/root`
  (the hash is of the folder's full path, so two groups whose folders share
  a name never share it), with the clones and those files mounted on top. It
  has to be writable, since
  Claude Code's command sandbox creates a placeholder there for each file it
  guards, and the real folder cannot be mounted without relabelling
  everything in it. So a file created at the root in a workbench stays in
  that state directory, not in the folder: work belongs in the clones.

### Per repository

`host/workbench init` sets up an existing repository (run it in the
repository, or pass its path): `.devcontainer/egress-sets` from the files it
finds (Python and Node for any repository with pre-commit hooks, plus Go,
Docker Hub, Flutter, Gradle or Android when it sees their files, and
`github-lfs` when a tracked `.gitattributes` names the Git LFS filter, or a
commit in its history added or removed such a line, and Git LFS goes to
GitHub: origin, or the `lfs.url` of a tracked `.lfsconfig`),
`.devcontainer/l2/Dockerfile` on the published L2 image
pinned by digest, and the `include` that gives its Makefile the workbench
targets (a new Makefile when there is none). Any `*.tf` file adds the
`hashicorp` set (the Terraform registry and provider
downloads). A repository with an `atmos.yaml`, or a Terraform file on the AWS
provider (a `provider "aws"` block or a `hashicorp/aws` source), is taken
for an AWS infrastructure repository: its Dockerfile starts from the published
`l2-aws-devops` image instead, pinned by digest the same way, which adds
atmos, terraform, tflint, the AWS CLI, kubectl, helm, helmfile, eksctl,
kubeseal, pluto and yq ([IMAGES.md](IMAGES.md), "The AWS L2 image"), and its
egress sets gain `hashicorp` and `aws` (the AWS APIs, and ECR Public for
Atmos components vendored from there). Atmos vendoring and Terraform modules from GitHub, and
providers released on GitHub, go through the `github` set, which is always
on. It reads only the files git tracks (`git ls-files`), so an untracked
`atmos.yaml` or `*.tf` file selects nothing: track it before running init.
The provider check is a heuristic, not an HCL parser: it drops `/* */`
blocks and `#` or `//` comments outside quoted strings, so a provider or
source line that is commented out is no AWS signal, but text in a heredoc is
read as code. It writes
only what is missing and never edits anything else, so it is safe to run
again; check the egress sets it guessed before committing them. A project
created from `ivan-pinatti-labs/github-template` has all of this already.

A repository adds what its hooks and tests need on top of the shared L2
image in `.devcontainer/l2/Dockerfile`. `l2` builds that image in the engine
(behind the egress proxy) the first time it is needed, and again whenever the
file or the shared L2 image it builds on changes, so there is no build step to
remember. It opts in to more for its engine in
`.devcontainer/workbench-profile`, one name per line, from a fixed list
(`host/workbench --help`): `nested-network` for tests whose containers talk
to each other, `hooks-engine` for hooks that build or start containers,
`nested-devices` for FUSE or TUN inside those containers. Anything else in
that file stops `up`, so a repository cannot pass arbitrary flags to podman
on the host.

A repository whose main clone holds data other containers use (the volumes
of a stack it runs, for instance) adds an empty
`.devcontainer/workbench-worktree-only`. Its workspace is then always the
worktree the command runs in, and `up` refuses the main clone, which it
would otherwise mount and relabel under those containers.

When a branch changes `.devcontainer/egress-sets` or adds an L2 image, start
the workspace from that branch's worktree: the proxy takes a workspace's sets
from the checkout `up` runs in, and every `up` registers them again, so a
changed file takes effect on the next one.

## L2

`l2 COMMAND` runs a command in a throwaway container, started by the engine
from the repository's L2 image.

- No network. `l2 --net` gives it the egress proxy, for installs.
- No credentials and nothing from the workbench's environment
  (`l2 --env NAME=VALUE` passes one variable on purpose).
- The working tree at its own path, read write (`l2 --ro` for read only).
- The git directory read write, because git needs its index, with
  `.git/config` and `.git/hooks` read only on top. Those are where a hook
  could plant code that later runs in the workbench. A fully read only git
  directory is not an option: pre-commit then fails to write `index.lock`
  (measured 2026-09-24). The git directory is a mount point of its own, as
  is every directory between the tree and it, so a run cannot move it
  aside and leave another in its place (nor can a step that cleans up the
  tree remove or rename those directories). Other worktrees' and
  submodules' git directories (`.git/worktrees`, `.git/modules`, made when
  missing) are read only, so `git worktree add` or `prune`, and `git
  submodule update`, fail in L2.
- The files git finds its directory and configuration through
  (`commondir`, `gitdir`, `config.worktree`, a `.git` file) read only when
  they exist. One that appears during a run is moved aside after it (to its
  name plus `.l2-made-` and a random suffix, which git does not read, or
  removed when that fails), also when `l2` is stopped by HUP, INT or TERM
  (passed on to podman), and the run fails (exit 3) naming it: a
  `commondir` pointing at a planted config would otherwise run that
  config's `core.fsmonitor` command in the workbench at the next `git
  status`. A `commondir` or `gitdir` anywhere git never writes one (the
  clone's own git directory, or a linked worktree's `commondir` other than
  the `../..` git writes) stops the next run until it is removed.
  Until the run ends, such a file is in place, so a git command the
  workbench runs meanwhile (an editor's git integration) can still read it,
  and a `kill -9` of `l2` leaves it there.
- A submodule's `.git`, in the tree, is writable, and so is the index, where
  a run can stage a submodule of its own. The workbench's `git status` runs
  git inside each submodule with the config its `.git` leads to,
  `core.fsmonitor` included (measured 2026-12-07 with git 2.53: a run that
  staged a submodule and pointed its `.git` at a git directory it built had
  its command run by the next `git status`). So after the run, every `.git`
  below the top of the tree that appeared or changed (itself, the config,
  `config.worktree` and `commondir` of the git directory it leads to, or the
  config that `commondir` leads to) is moved aside the same way, and a
  submodule added to the index is named, to be unstaged with `git rm
  --cached`; either fails the run (exit 3). One that can be neither moved
  aside nor removed is named, and has to be removed by hand before any git
  command runs in the tree. An index git could not read before the run
  leaves nothing to compare with, so its submodules are reported as unknown
  rather than named as the run's. A `.git` leading into
  `.git/modules` or `.git/worktrees`, read only in L2, passes whoever made
  it (a `git submodule update` in the workbench meanwhile), unless a file
  there links back into the tree or its config includes more than 64 files
  (below). The paths below, read only in L2 (and
  compared before and after under `--protected-rw`), are not walked:
  `.claude` holds the agents' own worktrees, which another session may add
  to during a run. A submodule in the index is looked up by its path all the
  same, as git opens it (never through a link, which git does not enter
  there either), so neither a skipped path nor a directory the walk may not
  read hides one. Files a config pulls in with `[include]` are read too (as
  deep as git follows them, every `includeIf` whatever its condition, each
  once per directory it is opened from). Past 64 of them the walk stops and
  counts the `.git` as changed, so every run fails and moves that `.git`
  aside, even one that changed nothing: bring the config files read, the
  config itself and those its includes reach across the whole chain (only
  ones that exist count), to 64 or fewer. An index git can no
  longer read after the
  run fails it too. Not covered: a
  submodule's own submodule under a skipped path whose git directory sits in
  the tree outside `.git/modules`, which only the outer submodule's index
  names (git puts nested submodules' git directories in `.git/modules`,
  read only in L2). A run that makes
  a repository in the tree with a `.git` (a clone, not a bare one) fails
  too: make it outside the tree.
  The same window applies as above: until the run ends, a `git status` the
  workbench runs can still follow one. Turning off submodule recursion in
  the workbench's git config instead is no answer: `diff.ignoreSubmodules`
  stops `git status` but not plumbing such as `git diff-index`, and a
  `.gitmodules` in the tree saying `ignore = none` turns it back on, even
  uncommitted (measured the same day).
- `.devcontainer`, `.vscode`, `.claude`, `.codex`, `Makefile` and `host`
  read only, because the workbench or the host execute them, and
  `.lfsconfig`, which git-lfs reads in the workbench, where a push uploads
  through the ssh agent: a hook that named another LFS server there would
  send the push's objects to it. git-lfs falls back to the copy in the
  index, then in HEAD, so a run that stages or commits one fails too.
- `/root` on a volume per repository, which is where pre-commit keeps its
  hook environments.
- A run lives only as long as its client. `l2` names the container
  `l2-` and a random suffix and holds a lock that the podman client it
  starts inherits, and that client is killed when `l2` dies; a watcher in
  a session of its own removes the container once the lock is free, that
  is once `l2` and its client are both gone, and again 15 seconds later,
  for a container the engine was still creating. An engine that does not
  answer is asked again, for up to six minutes each time. So a run whose
  `l2` was killed outright (`kill -9`, an agent harness stopping a
  background command) no longer keeps running in the engine, nor keeps
  the review broker busy. Not covered: a container whose creation
  finishes after the second removal, and one whose workbench is itself
  killed outright (the watcher dies with it).
- An `l2` round trip costs about 90 milliseconds.

Every engine on the host reads the L2 images from one shared store, the
`l2-store` volume, mounted read only and listed in the engine's
`storage.conf` as an additional image store. `host/workbench up` and a
session's start copy the host's L2 images into it when they change, and
`host/workbench load-l2` does it on demand, with or without an engine
running; it then updates every running engine of the workspace, a
session's included. So an engine keeps no copy of
its own: measured 2026-10-01, an engine reached its socket in 0.16 seconds
with 124 KB of disk, an L2 run from the store took 0.16 seconds, and
filling the store with the 996 MB L2 image took 5.5 seconds, once for every
engine. Images an engine builds or pulls stay in its own store, but an
image built on the L2 image keeps its lower layers in the shared one. So a
replaced L2 image is never pruned automatically: the engine volumes, which
outlive their engines, may hold containers and images that still need its
layers. To reclaim the space, with every workspace down, remove the
`l2-store` volume together with the `l2-engine-*` volumes; the next `up`
fills the store again and repository L2 images are rebuilt on first use.

An engine can hold the same image twice: a repository's L2 Dockerfile
builds on the published L2 image by digest, so the engine pulls it into its
own store, and when that digest is the image the host tagged, the shared
copy and the engine's own have one ID. podman then resolves the name to
the engine's copy, which has none of the shared tags, and answers "image
not known" for `localhost/airlock-l2:local` while still listing it. `l2`
falls back to the image list in that case and runs the image by its ID,
for the image a run uses and for the base a repository build hashes (#422).
It reads the list for the name as podman lists it (`debian:13` is listed
as `docker.io/library/debian:13`). A name with no registry is one podman
resolves through short-name aliases `l2` cannot read, so `l2` takes it
only when every image listed under its last name, whatever the registry
or namespace, is the same one, listed under the name locally or as Docker
Hub's; otherwise, or when the listing fails, it leaves the name to podman.
A repository L2 image built while the tag could not be found hashed no
base, so it is rebuilt once, on its next use after that fix.

### pre-commit

`l2-pre-commit` is pre-commit run in L2, and what the git hooks
`l2-hooks-install` writes call. Before each run the hook environments are
installed or confirmed (`l2 --net --ro -- l2-prepare-hooks`, a quick no-op
once they exist, which also installs what the pre-commit-checklists hooks run
in their own nested pre-commit). Then the hooks run with no network.

Formatters open files for writing even when they change nothing, so during a
pre-commit run the protected paths above are writable. They are compared
before and after instead, and a run in which a hook actually changed one
fails, naming the files. Measured 2026-09-24 with a hostile test hook: its
rewrite of `.devcontainer/devcontainer.json` was caught, its write to
`.git/config` refused, and it saw no token.

Hooks that only work with the open internet (`markdown-link-check`,
`lychee`) are skipped in local runs and left to CI. `L2_SKIP_HOOKS`
overrides that list.

### Tests

A test suite runs in L2 like any other command. A step that needs GitHub (a
fixture fetched with `gh`) runs in the workbench first, through the broker;
L2 never gets the broker, because that would hand GitHub access to the code
under test.

A suite that builds images and starts containers of its own runs with
`l2 --engine`: that run gets the engine's socket (its `docker` and `podman`
talk to the engine), and a scratch directory as `TMPDIR` that the containers
it starts can mount at the same path. Those containers are L2 as well; the
engine holds no credentials.

Measured 2026-09-24, all in L2:

| Repository | What | Result |
| --- | --- | --- |
| devcontainer-airlock | every commit on this branch | all hooks, through the git hooks |
| gh-actions | 44 hooks over every file; the pytest suite | 4 seconds; 261 passed, 94% coverage, in 18 seconds |
| pre-commit-checklists | its own self-test suite (`l2 --net`) | 160 of 160 assertions |
| rsync-crypt | the suite, which builds the image and starts sshd and gocryptfs containers (`l2 --engine`) | 311 passed in 20 seconds |
| rsync-crypt | the pre-push trivy image scan (`hooks-engine`) | passed |

### Container based hooks

L2 cannot start containers on its own. The linters that upstream ships only
as images (hadolint, actionlint, dotenv-linter) are copied out of their
official images into the L2 image, and L2's `docker` command runs them for
the hooks that call `docker run`. A hook asking for a version the image does
not carry fails and says so. In an `--engine` run, anything else `docker` is
asked to do goes to the engine.

actionlint runs as an account of its own inside L2. v1.7.12 deadlocks when a
`run:` script is larger than the pipe capacity left to the calling uid
(upstream rhysd/actionlint#702), and L2 runs as your host uid, which usually
has little left: on gh-actions it hung past 60 seconds as that uid and
finished at once as nobody. That is why L2 keeps the `setuid` and `setgid`
capabilities, which act only inside its own user namespace.

## The coding agents

Both agents run in the workbench, and both are held to the same policy by
files they cannot edit (root owned, read only):

- `/etc/claude-code/managed-settings.json`: a `PreToolUse` hook rewrites
  any command that runs project code (a language runtime, a package manager,
  a test runner, a script from the working tree) into `l2 ...`, and
  `pre-commit ...` into `l2-pre-commit ...`, so it runs in L2 without a
  prompt. `allowManagedHooksOnly` stops project or user settings removing
  it. Claude Code's own sandbox is on, in its nested mode, as an extra layer
  inside the workbench. It blocks every unix socket on Linux (its per path
  socket list is macOS only) and sends traffic through a proxy of its own,
  so the commands that need the broker, the ssh-agent or the engine are in
  its `excludedCommands`: `l2`, `git`, `podman`, `gh`, `ssh-add -l`, and
  `airlock-worktree`, whose clone fetches `origin` (through the ssh-agent
  when that is an ssh URL, past the sandbox's proxy either way) and whose
  hooks install through `l2`.
  A call leaves the sandbox only when every part of it matches an
  exclusion: `cd ... && git push` and `gh ... | head` stay inside, since
  `cd` and `head` are not excluded. `git -C` and `git -c` do not match
  `git *` at all (measured with Claude Code 2.1.283). Other shapes that
  stay inside: a loop (`for n in 1 2; do gh issue view $n; done`), a
  redirect (`l2 -- sh x.sh > out.txt`), and any argument holding backticks
  or `$(` even in single quotes, where the shell takes them literally
  (measured with Claude Code 2.1.284: ``l2 -- echo 'a `b` c'`` ran inside,
  while a multi line argument and `sh -c 'a; b'` ran outside). Markdown in
  a `gh --body` is the usual case: use `--body-file`.
  Whatever stays inside cannot reach the sockets and fails. `gh` and `l2`
  recognize that (the socket cannot even be opened, `EPERM`) and say the
  call ran in the sandbox; `podman` and `git` give their own errors.
  Excluded commands still go through the permission prompts.
- Which commands run without asking, which ask and which are refused comes
  from agent-policy and the airlock's overlay on it (below). For `podman`
  (a client of the engine) that means reads (`ps`, `images`, `inspect`,
  `logs` and the like), harmless additions (`pull`, `network create`,
  `volume create`) and `run`, `exec`, `build`, `start` and `cp` run without
  asking. Those last ones are a way around `l2`'s protections: a container
  started by hand gets whatever it mounts read write, `.git/config`
  included, which `l2` keeps read only. That is accepted, since what
  protects the credentials is that the engine holds none, and the guard
  asks before a run that would reach further (below). Anything that
  removes, stops, loads, pushes or reconfigures asks, as does a global
  flag, which could point the client at another engine.
- Also there, the status line names the workbench the session runs in
  (`AIRLOCK_WORKBENCH`, the container name), then the folder (`~` for
  your home folder on the host, `...` for `.claude/worktrees`), its branch in a
  repository, the model and its effort, so one terminal can be told from
  another. A second line names the account (`claude`, or
  `claude-personal` with `WORKBENCH_ACCOUNTS=personal`), the agent-policy
  level (`AGENT_POLICY_MODE`) and the session. `WORKBENCH_STATUS_COLORS`
  (`host/workbench help`) gives each account a color of its own for both
  lines, `claude=cyan claude-personal=magenta` say, so a glance tells
  whose subscription a terminal spends. It takes the place of a status
  line of your own. The
  container's host name is the same name, so a shell prompt in it,
  Codex's included, shows it too.
- `/etc/codex/requirements.toml`: Codex keeps its own sandbox (measured
  working inside the workbench: read only, no network) and asks before
  acting, and the same hook refuses project code with the `l2` command line
  to use instead.

This is policy, not a boundary. Command matching can be defeated by a
determined agent (`sh -c` inside a script, for instance); what actually
protects the credentials is that the workbench does not hold the GitHub
token or the ssh key, and that L2 holds nothing at all.

### agent-policy

[agent-policy](https://github.com/ivan-pinatti-labs/agent-policy) is the
source of truth for what the agents may run: every allow, ask and deny rule,
the guard hook and the sandbox path lists live there, so a new rule, a
hardening or a fix to a rule is a pull request there. It is a repository of
its own because it serves more than the airlock (an agent on a host, say),
but the airlock is its main use. The workbench renders it at a pinned
release when the image is built (`AGENT_POLICY_REF` in
`images/workbench/Dockerfile`, a tag and its commit; the build refuses a tag
that has moved), together with the airlock's overlay, for both agents.

- **The rules**, agent-policy's and the overlay's, as one managed drop-in,
  `/etc/claude-code/managed-settings.d/50-agent-policy.json`. The workbench's
  own `managed-settings.json` keeps no rules, only its mechanics.
- **The guard hook**, a second managed `PreToolUse` hook beside
  `route-to-l2`, reads the whole command line: force pushes in any
  spelling, hook bypasses (`--no-verify`, `SKIP=`, `HUSKY=0`,
  `git -c core.hooksPath=...`), reads of credential files (here, the
  agent's own login), and container runs that would reach too far
  (`--privileged`, host namespaces, a mount of the home folder or of the
  engine socket). It answers ask or deny, or nothing, and for Claude Code
  allow on the one thing its static rules cannot express: a command they
  allow behind `git -C <dir>` or an aws read verb (`guard-allow.json`
  beside it lists those prefixes). Claude Code takes the
  strictest answer of the two hooks, so it only ever tightens what
  `route-to-l2` allows, and it judges the command as written, not as
  `route-to-l2` rewrites it.
- **The sandbox path lists**, merged into `managed-settings.json`:
  credential folders and files that no sandboxed command may read, and PATH
  and startup folders that none may write. The workbench keeps its own
  short list of commands that run outside the sandbox (agent-policy's lets
  more out, such as `ssh` and `docker`).
- **For Codex**, the rules as prefix rules, `agent-policy.rules` in Codex's
  rules folder, put back from the image at every start beside
  `workbench.rules` (Codex takes the strictest rule that matches), and the
  guard as a second managed hook in `/etc/codex/requirements.toml`, where an
  ask becomes a refusal that says approval is needed. Codex loads a managed
  hook only with `[features] hooks = true` and the hook's script in
  `[hooks] managed_dir`, so the guard is installed beside `route-to-l2` in
  `/usr/local/libexec/workbench`, the folder named there.

**The overlay**, `images/workbench/agent-policy/*.toml`, is what the
airlock adds on top: rules in agent-policy's own format and severity scale,
copied into its policy before the render, so its validator checks them and
a file named like one of agent-policy's fails the build. Claude Code
resolves deny over ask over allow across every rule, so the overlay can
only add or harden, never loosen: a rule that should be looser belongs in
agent-policy, and so does any rule here that every agent environment would
want. Today it holds what only the workbench has (`l2 --image`, a podman
global flag that could point at another engine) and a hardening
(`podman stop` asks, where agent-policy allows it). Two rules that started
here moved upstream in agent-policy v0.2.0: asking on the last podman
subcommands it did not list, and refusing Claude Code's own file tools on
the agents' logins. The workbench renders it with `--no-scratch`, since its
agents run containers through the L2 engine, not agent-policy's scratchpad.

All of it is root owned, as the rest of `/etc/claude-code` is. It is still
policy: the same caveat as above applies to every one of its rules. A new
release reaches the workbench through a Renovate pull request that waits
for a person, since a release can loosen as well as tighten.

### Remote Control

Claude Code sends most of its HTTPS through the egress proxy as CONNECT
tunnels, but Remote Control (2.1.283) sends its requests to the proxy in
absolute form, from the registration (`POST
https://api.anthropic.com/v1/environments/bridge`) to the polling for work,
leaving the TLS to the proxy. The egress proxy refuses that: opening the
TLS itself would let it read the request, login token included. Claude Code
reports the refusal as "Registration: Access denied (403). Check your
organization permissions", which reads like an account setting and is not
one.

So `claude` in the workbench is a wrapper (`images/workbench/bin/claude`)
that runs Claude Code behind a relay of ours on `127.0.0.1:8889`
(`airlock-relay`), started by the first session and shared by the rest.
The relay turns an absolute form `https://` request into a CONNECT tunnel
through the egress proxy and opens the TLS itself, in the workbench, which
already holds the login. Everything else, CONNECT included, passes through
untouched, so the egress sets still decide every destination (measured: a
host in no set is refused through the relay as it is without it).
`AIRLOCK_EGRESS_PROXY` keeps the egress proxy's address, and `l2 --net`
passes that one on, since an L2 container cannot reach the workbench's
localhost.

## Voice

Claude Code's voice mode records the microphone with SoX (`rec`), while
space is held. The workbench has no audio device and no way to the host's
audio server, so the microphone reaches it as a stream of bytes, per
session and only while Claude Code records:

- `make claude` and `make claude-remote` (and `make claude-<account>`,
  `-remote`) start Claude Code with voice; `make claude-plain`,
  `make claude VOICE=0`, `host/workbench` on its own and Codex have none.
  With `WORKBENCH_VOICE=1`, `host/workbench` asks PipeWire on the host,
  through `pactl`, for a named pipe (16 kHz, 16 bit, mono) in that
  workbench's voice folder, makes a second pipe the other way, and starts
  Claude Code with `WORKBENCH_VOICE_MIC` and `WORKBENCH_VOICE_CTL` naming
  them.
- The `rec` in the Claude workbench image writes `start` on the second
  pipe when Claude Code starts it and `stop` when it ends. Only then does
  `host/workbench` route the microphone into the first pipe, and a single
  recording is cut off after ten minutes. It reads at most 16 bytes at a
  time from that pipe and compares them with those two words; nothing it
  reads is run. `rec` reads the first pipe instead of a device, dropping
  what an earlier recording left. Outside a voice session it fails, so
  Claude Code says there is no microphone.
- When the session ends, both pipes and PipeWire's modules go with it.
- When voice cannot be set up (no `pactl`, PipeWire refusing), the session
  says why and starts without it.

Every Claude workbench mounts its own voice folder
(`$XDG_RUNTIME_DIR/workbench/voice/<name>`) read only, and it stays empty
unless a voice session runs. A workbench started before this existed has no
such folder; a voice session there says so and starts without the
microphone until the workbench is restarted (`host/workbench down`, which
ends every session in it).

Why a pipe and not the audio server's socket: the socket was tried first
and measured 2026-09-28. Any client of it can load modules into the host's
PipeWire, which can then open connections to the internet around the egress
proxy, listen on the host, or create files there. It also needed a host
SELinux module letting the workbench domain connect to desktop processes.
Reading a pipe needs no policy change and gives the workbench audio and
nothing else.

What it does allow: while a voice session runs, anything in that workbench
able to write `start` on its control pipe turns the microphone on, and
anything able to read the other pipe hears it, for at most ten minutes at a
time. The audio goes to Anthropic's speech service like the rest of the
agent's traffic, through the egress proxy.

Voice works in a remote control session too, with the host's microphone,
so from the computer rather than from the paired device. `make claude`
starts a remote control session unless `REMOTE=0`, so the session shows
up on your other devices. `DO_NOT_TRACK` stays set: Claude Code 2.1.283
starts Remote Control with it (measured 2026-10-01). It reaches only
`api.anthropic.com`, most of it in a form the egress proxy refuses, which
is why Claude Code runs behind a relay here ("Remote Control", above).

## GitHub access

The everyday flow runs entirely from the workbench, for you and for the
agents alike: `git push` a branch, `gh pr create --draft`, follow the checks
(`gh pr checks`, `gh run view --log-failed`), then `gh pr ready` once they
are green, which is what starts CodeRabbit. Once the review is answered,
every thread resolved and the pull request approved, `gh pr merge --auto`
puts it in the merge queue, which merges it when its own run of the checks
passes. The broker refuses `--admin`, so nothing merges around the queue.

There is no `gh` binary and no token in the workbench. The `gh` command there
sends its arguments to the gh broker, which runs the real `gh` with the token
if the command is in `images/gh-broker/allowlist.json`, and returns the
output. Anything running in the workbench can use GitHub through it; nothing
can take the token away. Every request is logged, with the level it was
held to: `podman logs gh-broker`.

**One broker, a socket per session level.** The broker listens on one
socket for each session level (docs/MODES.md), and a session gets only its
own level's socket mounted at `/run/gh-broker/gh.sock`. A request is held to
the level of the socket it came in on, never to anything it says itself, so
a hardened session has no way to reach what an unattended one may do.
`allowlist.json` is the hardened list; `allowlist.supervised.json` and
`allowlist.unattended.json` each add to the level before, so every level
allows everything the one before it does, and the broker logs what each
allows beyond hardened when it starts. An override holds only lists of
commands to add. The refusals of owners, files named on the command line,
`--admin`, `pr close --delete-branch`, `gh api` writes and the commands
that handle credentials (`gh auth`, `secret`, `ssh-key`, `gpg-key`) are
written in the broker's code, so no override lifts them, and a list
naming a credential command stops the broker. Any other command off the
allowlist stays refused only until a list names it. One process serves
all three:
they share one token, so a container per level would hold the same secret
three times and isolate nothing more.

Refused: anything outside the allowlist (including `gh auth token`, `repo
delete`, `secret`), repositories and owners outside `WORKBENCH_GH_OWNERS`
(named by `-R`, `--repo`, `--owner`, a URL, or a `repo:`, `org:` or `user:`
qualifier in a search, `gh search`'s or a list's `--search`), `gh api` with
a method other than GET, and GraphQL
mutations, except the two writes `allowlist.json` names (a reply to a review
comment, and `resolveReviewThread`). So is an argument that groups short
flags (`-dF`, which gh reads as `-d -F`) or attaches a value to one other
than `-R`, `-F`, `-S` and `gh api`'s `-X` and `-f`: each flag goes as an
argument of its own, and a value starting with `-` as `--flag=value` or
inside a quoted query that starts with another term. Reads are the exception to the owners:
the commands under `public_reads` (issue, pull request and release `list`
and `view`, and `gh search` issues, prs, code and repos) and `gh api` GETs under `repos/` may name
a repository outside them when GitHub says it is public, so an upstream
issue can be followed. A search that names no repository or owner at all
reaches whatever the token can read, so the token's own scope is what holds
it; with only per-owner tokens it needs the default one, or a checkout to
pick an owner's.
The broker asks GitHub (`repos/<owner>/<repo>`, with the token) and keeps
the answer for ten minutes; anything private, missing, or not plain
`owner/name` stays refused, and so does every write but the issue posts
below. GraphQL queries are not held to any repository by the broker; the
token holds them. Being fine
grained for the organization, it reads the organization's private
repositories and public ones elsewhere, nothing else. That boundary is the
token's: a classic token, which reaches every repository its user can,
would remove it, so keep the token fine grained. Interactive prompts are not
available, so pass the flags a prompt would ask for. The broker never reads
a file named on the command line, since it would read it beside the token;
the workbench `gh` reads a `--body-file` (or `-F`) path itself and sends the
text as the body on stdin, and a release's `--notes-file` the same way. For
the same reason `gh release create` takes the tag and no asset (gh would
upload any further argument as a file read beside the token; CI attaches
assets), and `gh workflow run` takes no input read from a file (`-F
key=@path`). Most refusals say which rule they hit; a `gh api` field read as a file
(`=@`, below) gets the general `gh api` one. A GraphQL document holding
several mutations is refused even when each is allowed
(`resolveReviewThread` is the one listed): send each as a call of its own.
A reply to a review thread goes through REST, to the thread's first
comment (GitHub takes no reply to a reply): `gh api
repos/<owner>/<repo>/pulls/<n>/comments/<id>/replies -f body=...`. The
broker reads `=@` anywhere in that argument as a file reference and refuses
it, so the body may neither hold `=@` nor start with `@` (`body=@name`):
start it with other text, `thanks @name`.

A workflow run that ends `startup_failure` gives its reason only on the
run's web page, in its Annotations box: `gh run view` says only that the
workflow file may be at fault, and the run never started a job, so no
check run carries an annotation either. The page of a public repository
is in the `github` egress set: `curl
https://github.com/<owner>/<repo>/actions/runs/<id>` fetches it from the
workbench, but not from inside the agent's command sandbox, which has no
route to the proxy: `curl` is not one of the commands that leave it, so
Claude Code runs that call with the sandbox off for it, or as `l2 --net --
curl ...` (`l2` leaves the sandbox, and an L2 run with `--net` goes through
the same proxy). A private
repository's page needs a browser.

**Issues posted upstream.** Reporting a bug found in another project's
code means an issue in that project's public repository, outside
`WORKBENCH_GH_OWNERS`. The broker posts one only with a token kept for that
alone: a classic token with the `public_repo` scope and no other, in the
podman secret `WORKBENCH_GH_UPSTREAM_SECRET` names (`host/workbench help`).
Without that setting nothing is posted outside the owners. The broker checks
the token's scopes with GitHub before each post and refuses one that holds
any other scope. The commands are the ones `upstream_issues` lists in
`allowlist.json`, `gh issue create`, `comment` and `edit`, each with
`-R OWNER/REPO` (or the issue's URL) on a public repository, the body
inline or as `--body-file -`. `comment` and `edit` go to an issue, never a
pull request (gh takes either by its number), and `edit` changes only an
issue the token's own account opened. Before posting, the broker reads the
title and the body and refuses a post holding any of these: a token, key or
password; an email address other than a GitHub noreply one or one in a
domain kept for examples (`example.com`, `.test`, `.invalid`); a home or
session folder path (`/home/NAME`, `/Users/NAME`, `/root`, `/run/user/UID`,
an agent's worktree); a specific IP address (a range, a loopback address
and the documentation ranges are fine); a MAC address; an agent attribution
line; this host's name, unless it is a distribution's default such as
`fedora` or `localhost`; or any of the words `WORKBENCH_GH_PRIVATE_TERMS`
lists. Those are patterns, not a reading of the post: a project name, a
folder outside a home or another detail of your own passes unless you list
it, so read what an agent posts. A refusal names what it found, never the
text. Its log line leaves the title and the body out.

The guard (agent-policy, with the owners from `WORKBENCH_GH_OWNERS`) asks
before such a post in a hardened or a supervised session, so you see it
first. That is policy, not a boundary: the broker takes the post at every
level, and what holds at every level is the checks above. An unattended
session posts without asking, at most `WORKBENCH_GH_UPSTREAM_DAILY` times in
24 hours (default 3, counted in `${XDG_RUNTIME_DIR}/workbench-gh-state`,
which only the broker mounts, so the count outlives a broker the host
removes and starts again, until the host restarts; a post that fails keeps
its count, since GitHub may have taken it); past that the post is refused
and left for a person. Every other write outside the owners
stays refused.

**What the unattended level adds.** `allowlist.unattended.json` adds `gh
workflow run`, `gh label create` and `edit`, and `gh pr review`, which is
only ever an approval of a dependency bot's pull request: the broker reads
the pull request, its commits and its checks, and approves the head commit
itself only when a dependency bot opened it from a branch in the same
repository, every commit on it is the bot's own and signed by GitHub, and
every required check is green with no other failed or still running
(docs/MODES.md, "Unattended"). Branch protection still holds the merge to
its required checks; the approval adds nothing past that.

**A merge that would write workflow files.** The token holds no `workflow`
scope, so `gh pr merge --auto` fails ("refusing to allow a Personal Access
Token to create or update workflow") when `main` changed the same workflow
files after the branch point and the merge would write workflow content
neither side has. Merge `main` into the branch with git and push it over
ssh, which needs no scope, then enqueue again.

**Waiting on a pull request.** Between those steps come long waits: a
review slot, a test suite, the approval job, the merge queue. An agent in
the workbench cannot poll for itself: a script it writes runs in L2, which
has no broker, and a `gh` call inside a loop or a pipeline stays in the
command sandbox, which cannot reach the broker's socket. Both are right,
since the guard sees only `bash script.sh` and never what is inside it. So
the broker has one command of its own, under `broker_commands`:

```shell
gh wait pr 147 -R ivan-pinatti-labs/devcontainer-airlock
gh wait pr 147 -R ivan-pinatti-labs/devcontainer-airlock --timeout 600
```

It reads the pull request once a minute and returns as soon as anything an
agent acts on changes (state, draft, mergeable, review decision, a new
push, the merge queue, the overall check result, or the number of reviews,
comments, unresolved threads or replies on review threads), printing what
changed as JSON, with exit status 0. When nothing changes it returns at the
timeout (`--timeout`, in seconds, 3900 by default and at most: one review
slot and a margin), with exit status 124. Review threads are read a hundred
at a time, up to a thousand. It is read
only and held to `WORKBENCH_GH_OWNERS` like every other command. An agent
runs it in the background and is told when it returns, so it wakes on the
event rather than on a guess, and whatever it does next (mark ready, reply,
enqueue) is a command of its own that the guard and the allowlist see.

`git push` goes over ssh through the ssh-agent container, which signs the
login without ever handing over the key. The connection runs to
`ssh.github.com` on port 443 through the egress proxy, and GitHub's host key
is checked against keys fetched from GitHub's own API. `host/workbench
unlock` adds the key for twelve hours at a time, or as many as you give it
up to 48 (an unattended session unlocks it for the hours it was given).
Once that time is up the agent drops the key, and the next push fails with
`Permission denied (publickey)`. So that a session can see it coming, unlock
writes when the key goes to `/run/workbench-key/key-expires` (seconds since
the epoch, as `date +%s` counts), a folder of its own the workbenches get
read only (the ssh-agent's folder is one they can write, so nothing the
host writes goes there), the status line shows the time left (`ssh key
11h`, `ssh key 42m`, `ssh key locked`), and a restarted agent, which holds
no key, removes the file. Unlocks wait for each other, so the time written
is the one the agent kept.

## Android devices

An Android app built in L2 ends at an APK. Checking it on a real device
(install it, start it, read its log, look at the screen, tap through it)
goes through the **adb broker**, the one container the host gives the
device. It is off unless the host names one device, by its serial (`cat
/sys/bus/usb/devices/*/serial` on the host lists the connected ones), and
the package names it may install, as patterns. Only one adb server can hold
a device: if you ran `adb` on the host, stop its server first (`adb
kill-server`), or the broker starts and every command fails.
Starting the broker names the other processes running as your own user
that have the device's USB node open at its host path, by PID and command
name (another session's `adb` server is the usual one; a file browser on
the device is harmless). `make adb-broker-start` and `adb-broker-restart`,
at a terminal, offer to stop the `adb` servers among them (Enter for yes;
no answer in a minute is no), wait up to five seconds for them to let go,
and start either way, saying which one still holds the device; `up` and a
session start only say it, since they hold a lock other commands wait
on. A browser tab using WebUSB adb is named but never killed for you,
since its process is the whole browser. It can miss one:
a process whose descriptors the kernel hides from you, such as one under
another user ID in a container with a mapped user.

```bash
WORKBENCH_ADB_SERIAL=0123456789abcdef
WORKBENCH_ADB_PACKAGES=*.debug
```

in `~/.config/workbench/config` (a value runs to the end of its line, so no
comment after it), with the device plugged in over USB and USB debugging on.
On an SELinux host, install the broker's policy once (docs/IMAGES.md, "The
adb broker's device"). `host/workbench build` (or `pull`) makes its image, and the next `up` or
`make claude` starts it. The first command asks the device to trust the
broker's key, once; the key is kept in the `adb-broker-keys` volume. After
plugging the device in again, `make adb-broker-restart`; `make
adb-broker-stop` lets go of the device until `make adb-broker-start` (or
the next `up`). Changing
either setting replaces the running broker at the next `up`; unsetting the
serial stops it. A workbench that was already running when its image or
this setting changed has neither the `adb` client nor the socket: stop its
session and attach it again (or `host/workbench down`, then `up`). A
session gets its level's socket folder read only, so no workbench can put a
socket of its own in the broker's place for another.

Why a broker, and not the device in L2: a device holds personal data an
adb shell reads, and it has a network of its own, which `adb shell`,
`forward` and `reverse` would open to whatever runs in L2, past the egress
proxy. So the device is treated like the GitHub token: one container holds
it (`--device` with that one USB node, no network), and the workbench gets a
socket and a short list of commands.

| Command | Hardened | Supervised | Unattended |
| --- | --- | --- | --- |
| `adb devices`, `adb install APK` | yes | yes | yes |
| `adb start PKG`, `adb logcat PKG [LINES]` | yes | yes | yes |
| `adb screencap PKG OUT.png`, `adb ui PKG` (while PKG is in front) | yes | yes | yes |
| `adb input PKG tap X Y` (or `swipe`, `text`, `keyevent`), while PKG is in front | | yes | yes |
| `adb stop PKG` | | yes | yes |
| `adb uninstall PKG`, `adb clear PKG` | | yes | yes |

The lists are `images/adb-broker/allowlist*.json`, by level as for the gh
broker. What the broker holds in its code, whatever a list says:

- **One device.** Only `WORKBENCH_ADB_SERIAL` is ever addressed.
- **Its own packages only.** `install` reads the package name from the APK
  (aapt) and takes it only when it matches `WORKBENCH_ADB_PACKAGES` and is
  not on the device already, unless the broker installed it: nothing of the
  device owner's is replaced. Every other command names a package the broker
  installed, and only while that install is still the one on the device:
  the broker keeps each package's last update time from its own install (in
  the `adb-broker-keys` volume, a file per device serial, so a restart keeps
  them and another device starts with none), and one updated or
  installed since by anything else is dropped as the device owner's. An
  install whose time could not be read (the device dropped off just after)
  is refused to every command until it is installed again. `uninstall`
  and `clear` read the update time once more in the same device shell, just
  before `pm` runs, so an update landing after the broker's own check is
  caught there and nothing is removed or cleared, as long as it shows a new
  time: the time is kept to the second, so an update that leaves the same
  time is not seen (issue #385). That narrows the window without closing
  it: `pm` takes only a package name, so an update finishing between that
  read and `pm` itself is still cleared or removed. A time that
  read cannot get refuses the command and keeps the record. The log
  is that package's uid alone, and `ui` lists only that package's views (the
  status bar and notifications are left out).
- **The screen only while it is the package's.** `screencap`, `ui` and
  `input` run on the device behind a check, in the same device shell, that
  the package's activity is the one in front. Keys are a few that act
  inside an app (back, enter, tab, delete, the arrows and the like); home,
  app switch, power and volume are refused. What the check cannot see:
  a notification shown over the app, and another app beside it in split
  screen, are part of the screen and so of a screenshot; something that
  comes to the front between the check and the command, and is gone again
  before the check after it, is not caught at all (the second check only
  throws away a capture taken while the app had already lost the front);
  and a swipe from the
  edge of the screen can be a system gesture (home, recents, the
  notification shade) with gesture navigation on. After such a gesture the
  app is no longer in front, so every command that needs it is refused
  until it is again. The supervised level, where input starts, assumes
  someone is there.
- **Nothing open ended.** No free form `shell`, no `push` or `pull`, no
  `forward`, `reverse` or `tcpip`, no `root`, `remount`, `reboot` or
  `backup`.
- **Bounded.** A request is read with a deadline, and refused before its APK
  is read unless it is an install the level allows; a few are served at
  once, and the rest are told to try again.

The APK is read in the workbench and streamed to the broker once it has
taken the request, so the broker never reads a path; a screenshot comes
back the same way and is written in the workbench, to a new `.png` file,
never over an existing one. Every request is logged with its level, text
typed into an app left out: `podman logs adb-broker`. agent-policy asks
before anything that changes the device, in a hardened or supervised
session, on top of the lists. That prompt is policy, not a boundary: it
holds the agent's own commands, and anything else in the workbench that
reaches the broker's socket (an editor extension, a script) is held only by
the level's list and the broker's code. So at the supervised level the
package the broker installed can be uninstalled or its data cleared without
a prompt that way, as it can be stopped or touched. No other package is
reached at any level, but the data in that package goes with it, including
anything someone entered in the app on the device by hand.

What the broker does not hold: **an app it installs runs on the device,
with the device's own network.** Installing a build is running the
project's code outside the airlock, on a device whose network the egress
proxy never sees; that is why install asks first in a hardened session, and
why the package patterns are best kept to debug builds of your own.

Logs and the view tree are text in the agent's conversation, which the
transcript scrub (docs/SCRUB.md) covers like any other output. A screenshot
is an image: the scrub does not read pixels, so keep anything secret off the
screen while an agent looks at it.

## Review broker

`make cross-review` (from github-template) has the change reviewed blind by
the other vendor's agent before its pull request. In a workbench that is
two problems at once: the script is project code, so it runs in L2, and the
reviewer needs a login no workbench holds (a Claude workbench has no Codex
login, by design). The review broker answers both. It is a helper like the
gh broker: one container for the host, holding a Codex login of its own,
running the one review command it allows.

```shell
host/workbench review-login                  # once, on the host
git fetch --no-recurse-submodules origin +refs/heads/main:refs/remotes/origin/main
l2 --review -- make cross-review             # in a workbench
```

Fetch first, in the workbench, as a call of its own, from `origin` as the
repository the pull request targets (not a fork), and start the review
only once it succeeded. The script diffs the branch against `origin/main`,
and the L2 run cannot fetch it (no network, no ssh-agent), so `l2` passes
in the commit the clone's `refs/remotes/origin/main` points at, as
`REVIEW_BASE` (unless one is given with `--env`), and the review uses it
without trying a fetch of its own. That is whatever the clone last
fetched. After a sibling pull request merges, that copy is stale; a fetch
that failed (an ssh-agent holding no key, say) leaves it stale too. The
explicit destination updates `origin/main` even in a clone that fetches
only its own branch by default, and `--no-recurse-submodules` keeps git out
of submodule metadata an L2 run can write. The fetch is an ordinary git
command in the workbench, like the commit and the push around it; `l2`
does not add a fetch of its own, so a review never reaches the network
from the workbench unasked.

`review-login` runs Codex's device login in the broker's image, on its
network, into `~/.local/share/workbench/review/codex`, so the code to enter
is shown on the host and the login never passes through a workbench. Until
it has a login the broker does not start, and `airlock-review` in L2 says
to run `review-login`.

**What an L2 run gets.** `l2 --review` mounts the broker's socket folder
into that one run, and nothing else: no network, no credential. The script
pipes its prompt (the instructions and the diff) to `airlock-review`, in the
L2 image, which sends it with a tar of the tree at HEAD (the regular files
git holds there, not the files on disk; links and submodules left out) and
prints the answer. The request chooses the reviewer (`codex` only, so far),
the model (from `WORKBENCH_REVIEW_MODELS`, or Codex's default) and the
effort; the command line is the broker's. A run with `--review` can send
text to OpenAI through the broker and read back an answer, which is less
than `--net` already gives it. Every L2 engine has the broker's socket
folder, so a run given the engine (`l2 --engine`) can reach the broker too,
by starting a container that mounts it.

**What the reviewer sees.** Each review runs in a fresh folder on the
broker's tmpfs: the tree, and a `CODEX_HOME` holding a copy of the login and
nothing else, so no configuration, instruction file, skill, MCP server or
memory reaches it, and nothing it leaves reaches the next review. A tree
holding a `.codex` path (Codex project configuration), a link, a device or a
path outside itself is refused. A login Codex refreshed during the review is
copied back. The command is `codex exec --ephemeral` under the profile below,
with project docs, developer instructions, skills and web search off, and
memories, apps, plugins, the browser and computer use disabled.

**The login stays in the broker.** Codex's read only sandbox stops writes and
the network but not reads, and a diff carrying instructions could ask the
reviewer to print its login. So the review's `CODEX_HOME` holds a
`config.toml` giving Codex a permissions profile (`default_permissions`) whose
shell reads only the system folders, Codex's own folder and the tree: not
`CODEX_HOME` and not the login folder, and no network (measured with `codex
sandbox` under that configuration, 2026-11-28, and with `codex exec` in a live
review, 2026-11-29: asked to, the reviewer found no `CODEX_HOME`, no login
folder and no `/proc/1/root`, could not open a socket to any host, OpenAI's
included, and could read the tree but not write to it). A reply holding any 24
characters in a row of a token (of a JWT's payload or of its signature, each
on its own, since its header is the same in every token) the login was seen
holding, before the review and at each look during it, is withheld as well (a
token Codex rotated through between two looks is not among them), a second
line rather than the boundary, since a reworded token would pass it. A login
Codex refreshes is copied back within seconds, and again when the broker is
stopped or the review times out, after the reviewer is killed, so a stop mid
review loses no rotated token. The broker runs one review at a time, with at
most four waiting, at most `WORKBENCH_REVIEW_PER_HOUR` an hour (default 10),
each up to 15 minutes, with trees up to 50 MB, and logs each one with its
size, model, effort, duration and verdict line: `podman logs review-broker`.
A client that hangs up (its L2 run stopped or killed) has its review
stopped within seconds, the reviewer killed as on a timeout, or its wait
for the review before it ended.

**Its network.** The broker is on a network of its own, registered with the
egress proxy with the `openai` set and `always=no`, so unlike every other
registration it does not get `workbench`, `github` and `ghcr`: it reaches
OpenAI's hosts and nothing else. The device login (`host/workbench
review-login`) completes through it with that set alone (measured 2026-11-29).
Like every set, that allows hosts, not one client.

**Codex's sandbox in a container, measured** (2026-11-27, Codex 0.171.0):
with every capability dropped, `no-new-privileges` and a read only root,
`codex sandbox` reads and refuses writes and the network under the
`container_engine_t` label the socket helpers share. Under the default
label, bubblewrap cannot mount `/dev/pts`, so the broker needs that label.

The image carries only Codex's native build (copied out of the npm package
in a build stage, so no Node), at the version the Codex workbench pins.
`host/workbench restart-review-broker` restarts it after a rebuild. The
Claude reviewer (for changes Codex wrote) is not served yet; it still runs
on the host.

## Network

Each workspace has an internal podman network of its own (no route, no DNS)
holding its workbenches and its L2 engine. One egress proxy serves every
workspace on the host: it sits at `.2` on each of those networks, which is
their only way out, and on podman's own network for its way out. One
project's allowances never apply to another's: a request is matched to a
workspace by the subnet it comes from and by the proxy address it arrived
at, and gets only that workspace's sets. A container on one workspace
network has no route to another's (measured 2026-09-29: a connection from
one workspace to the proxy's address on another fails, and a request
reaching the proxy from podman's own network is refused with a 403).

`host/workbench up` registers the workspace with the proxy, a file per
workspace in `$XDG_RUNTIME_DIR/workbench/egress` holding its subnet and
sets, connects the proxy to its network and reloads squid; `down` does the
reverse. A reload leaves every open connection alone (measured: a tunnel
kept carrying data through two reloads, one workspace joining and one
leaving) and takes about 0.1 seconds. A set name the proxy does not know
stops that workspace's `up` and leaves the others as they were.

Restarting the proxy itself (`host/workbench restart-proxy`, after
rebuilding its image, or `helpers-down`) cuts every workspace off for the
few seconds it takes. It starts again with every registered workspace's
network, so nothing needs to be brought up again.

The shared services (the egress proxy, the package mirror, the gh broker
and the ssh-agent) follow the workspaces. The `up` that finds one of them
not running starts it, and the `down` that leaves no workbench or L2 engine
running on the host stops them all, so nothing runs that nothing uses. A
stopped workbench or engine does not count: `up` replaces one rather than
starting it again. Their
volumes stay, so the next start is warm. They stop at once (the gh broker
and the mirror's provisioning end on SIGTERM; a gh call still running
fails, and a provisioning cut short runs again at the next start), the
egress proxy last, since the mirror's backend goes out through it as it
stops. Stopping the ssh-agent drops the
unlocked key, so `host/workbench unlock` again after that. `up` and `down`
take a lock, so a `down` cannot stop the services under an `up` starting
another workspace.

A `build` or `pull` replaces the images, not the services already running
from the old ones, and a service on an older image fails in ways that do
not point to it: a proxy from before a new egress set refuses a workspace
that asks for it. So `build`, `pull`, `up` and every session start compare
each running shared service's image (the proxy, the gh broker, the
ssh-agent and the mirror's gate) with its local tag. When no workbench or
L2 engine is running, the ones behind are restarted on the new image, and
named. When one is, nothing is restarted, because the proxy's restart drops
every open connection and the ssh-agent's forgets the unlocked key: each
one behind is named, with the command that restarts it (`restart-proxy`,
`restart-broker`, `restart-ssh-agent` or `restart-mirror`), and the start
carries on. The `down` or session stop that leaves no workbench or L2
engine running stops them all anyway, so the next start takes the new
images without anyone running those. `host/workbench restart-shared`
restarts every one behind at once, sessions or not. `make workbench-update`
pulls the airlock clone (fast forward only) and the published images, then
restarts the workspace's workbenches. A running session is left alone, on
its old image until it is stopped and attached again, and keeps the shared
services in use, so `make workbench-update-all` then runs `restart-shared`.
The mirror's
backend is pinned by digest in `host/workbench`, so no `build` or `pull`
changes it.

### Egress sets

What a proxy allows is built from **egress sets**, one per service, in
`images/egress-proxy/sets/`:

| Set | Allows | Provider list, refreshed |
| --- | --- | --- |
| `workbench` (always) | the agents' APIs, VS Code server and extension downloads, their certificate checks | |
| `github` (always) | github.com, the API, codeload, ssh over 443, release and raw downloads | GitHub's ranges from `api.github.com/meta`, enforced |
| `ghcr` (always) | GitHub's container registry, where these images are published | GitHub's ranges, enforced |
| `python`, `node` | PyPI, npm | |
| `golang` | the Go module proxy and vulnerability database, and every Cloud Storage bucket (below) | |
| `ubuntu`, `nodesource`, `hashicorp` | apt repositories, for building images | |
| `debian` | Debian's apt archive. Plain http apt gets it from the package mirror without this set; list it to reach Debian itself (https sources, or the mirror off) | |
| `docker-hub`, `quay` | those registries and their download hosts (Docker Hub's blobs come from an S3 bucket) | |
| `gcr` | every request to `gcr.io`, Google Container Registry (the proxy allows the host, not particular paths or methods). Added to read a tag list and the upload time it gives each digest; image pulls fetch their layers from another host, which is not measured and not in the set | |
| `hashicorp`, `opentofu` | the Terraform and OpenTofu registries and downloads | |
| `alpine`, `fedora`, `trivy`, `sigstore` | Alpine and Fedora packages (and Alpine's GitLab, for aports issues), trivy's database, sigstore's trust root | |
| `flutter` | pub.dev, and every Cloud Storage bucket (below), where the Flutter tool gets the Dart SDK, its engine artifacts and the engine's Maven repository | |
| `android` | the Android SDK's downloads (its SDK manager) and Google's Maven repository | |
| `gradle` | the Gradle distribution the wrapper downloads, the plugin portal and its artifact host, and Maven Central | |
| `gitlab` | GitLab.com, to follow an upstream merge request or issue hosted there (its pages and API; the proxy allows the host, not methods) | |
| `github-lfs` | Git LFS on GitHub: its LFS API (`lfs.github.com`), the host downloads come from and the S3 bucket uploads go to, which is outside GitHub's ranges, so the set enforces none. `host/workbench init` lists it for a repository whose `.gitattributes` names the LFS filter, or did in a past commit, when Git LFS goes to GitHub | |
| `github-docs` | GitHub's docs (`docs.github.com`, and `gh.io`, the short links its error annotations use) and its status page (`www.githubstatus.com`), served from a CDN outside GitHub's ranges | |
| `aws` | AWS service APIs, and ECR Public with its CloudFront download host | AWS's ranges from `ip-ranges.amazonaws.com`, enforced |
| `sonarqube-cloud` | SonarQube for IDE in connected mode: SonarQube Cloud (EU region), its scanner and events hosts, SonarSource's analyzer downloads | |
| `claude-connectors` | Claude Code's claude.ai connectors, through Anthropic's MCP proxy: every connector the account has linked, not one alone | |
| `openai` | OpenAI's API and login hosts, the ones Codex reaches (all three already in `workbench`). Like every set it allows hosts, not one client, and a registration still gets `workbench`, `github` and `ghcr` beside it, unless it says `always=no`, as the review broker's does | |

`podman run --rm localhost/airlock-egress-proxy:local egress-refresh
--list` prints them with their descriptions. A repository lists the sets it
needs in `.devcontainer/egress-sets`, one per line (with no file: `python`
and `node`); `workbench`, `github` and `ghcr` are always added, and
`ubuntu` and `nodesource` too when the repository has an L2 image of its own
to build. An
unknown name stops the proxy from starting, and the error lists the known
ones.

A set is a small TOML file: a description, its domains (`example.com` for
that name alone, `*.example.com` for it and every name under it), and
optionally a provider whose published list is fetched by the proxy. Where a
set enforces its provider's ranges, a request passes only when its name is on
the set's list **and** the address the name resolves to lies inside those
ranges (measured 2026-09-25: `pypi.org` placed in a set bound to GitHub's
ranges was refused, `github.com` in the same set passed). Adding a service is
adding a file; adding a provider is a function in
`images/egress-proxy/bin/egress-refresh`.

The `android` and `gradle` sets serve tools that run on the JVM: Gradle, its
wrapper and the Android SDK manager. The JVM ignores `HTTPS_PROXY`, so with
the variable alone their requests go straight out and fail before the proxy
sees them. Give them the proxy as JVM properties, set inside L2 in the same
command as the build, from the `HTTPS_PROXY` `l2 --net` passes in (the
egress proxy, which under Claude Code it puts in place of the workbench's
local relay). `l2` does not pass `JAVA_TOOL_OPTIONS` on by itself, so
setting it in the workbench shell has no effect (measured 2026-12-08,
building a Flutter Android app in a container the engine started, given
`HTTPS_PROXY` from the L2 run):

```bash
l2 --net -- sh -c '
  p="${HTTPS_PROXY#http://}"
  export JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:+${JAVA_TOOL_OPTIONS} }-Dhttps.proxyHost=${p%:*} -Dhttps.proxyPort=${p##*:} -Dhttp.proxyHost=${p%:*} -Dhttp.proxyPort=${p##*:}"
  ./gradlew assembleDebug'
```

The Flutter tool and pub, which are not on the JVM, read `HTTPS_PROXY`
themselves.

### Keeping the lists current

The proxy fetches its providers' lists when it starts and every six hours
(`EGRESS_REFRESH_SECONDS`), merges overlapping ranges, and reloads squid in
place. The last good copy is kept in the `egress-cache` volume. A fetch that
fails falls back to that copy, saying how old it is; with no copy at all the
set keeps its static domains without the address check, and says so loudly.
That last case favours availability on purpose: a provider's API being down
should not stop anyone working while the domain list still holds.

### The proxy's own DNS

Workspaces have no DNS at all: they name a host to the proxy, and the proxy
resolves it. The proxy resolves only through its own resolver, on its
loopback, which no workspace can reach. unbound caches and DNSSEC validates,
and sends every query encrypted to Cloudflare's security resolvers,
`1.1.1.2` and `1.0.0.2`, which also refuse known malware domains.
`WORKBENCH_DNS` picks how: `doh` (the default), DNS over HTTPS on port 443
through dnscrypt-proxy, or `dot`, DNS over TLS on port 853 from unbound
itself, one process fewer where the network allows it. It takes effect at
the proxy's next start (`host/workbench restart-proxy`). The certificate is checked against
`security.cloudflare-dns.com`, so nothing on the way can read or change a
query or an answer, and nothing in the container asks podman's or the
host's resolver. Answers that point into private ranges are dropped.

Measured 2026-10-01: names resolve (`api.github.com`, `pypi.org`), a domain
with a broken DNSSEC chain (`dnssec-failed.org`) does not, Cloudflare's
malware test domain resolves to `0.0.0.0`, and the container's only
connections out were to `1.1.1.2:443`. DNS over TLS is not the default because
port 853 is blocked on many networks, as it was by the firewall of the host
this was measured on; DNS over HTTPS on 443 is not. With `dot` there and
853 blocked, the proxy starts, says no name resolves, and every request
fails until the setting is back to `doh`.
Port 53 on loopback is opened to the proxy's unprivileged account with
`net.ipv4.ip_unprivileged_port_start`, inside the container's own network
namespace only.

### The proxy

squid, tuned to decide and forward only (no cache, small lookup tables): 13
MB resident with seven sets and every AWS range loaded, measured 2026-09-25,
against 89 MB with squid's defaults. One proxy for every workspace rather
than one each: measured 2026-09-29 in an L2 engine, four workspaces took 146
MB resident behind four proxies (36 MB each, with its shell and conmon) and
37 MB behind one. tinyproxy, which Qubes OS uses for its
updates proxy, is lighter still (4 MB), but it can only match a host name,
and checking where that name resolves is what makes a provider's ranges
worth having. A refused request answers `403 Forbidden`, and `podman logs
egress-proxy` shows each decision (by client address, so by workspace) (`TCP_DENIED` or `TCP_TUNNEL`,
with the address the name resolved to), which is the first place to look
when a tool fails to download something.

The proxy decides by host name and address without inspecting TLS, so it
cannot stop data leaving through a host it allows (a gist on github.com, for
instance). It stops what is not on the list; it does not make the list safe.

The broadest host in any set is in `golang`: Go's module proxy hands its
downloads off to `storage.googleapis.com`, so that set opens every Cloud
Storage bucket there, not only the proxy's. `flutter` opens the same host,
for the Dart SDK and the engine artifacts the Flutter tool downloads from
its own bucket. Fetching Go modules from their own
repositories instead was tried and fails verification for some of them
(measured 2026-09-25: gitleaks v8.30.1 against the checksum database), so
there is no narrower way in.

So golang hooks do not use it. pre-commit builds them from source, which
means they need Go modules rather than a binary, and the L2 image carries
exactly those modules as a read only module proxy
(`images/l2/go-modules.txt`), fetched and verified against Go's checksum
database in a throwaway stage of the image build. The same installs then run
again from that proxy alone, offline, so a module missing from it fails the
image build. L2 runs with `GOPROXY` pointing there and nowhere else, and
does not ask the checksum database again: the check happened at build time,
and the image digest pins the result. (Asking it offline did not work:
measured 2026-09-26, a lookup recorded at one tree size could not be proved
against the later tree head without tiles the build never fetched.) A hook
pinned to a version missing from the list fails with "module lookup disabled
by GOPROXY=off": bump the list first, then the pin. Select `golang` only
to build Go against the network, as building the L2 image itself does.

## Package mirror

A read through mirror of the public registries, one for the host like the
egress proxy, on by default (`WORKBENCH_MIRROR=0` turns it off). Installs and
image pulls in L2 and the engine then go through it, and a workspace that
runs code nobody has reviewed can be given the mirror and nothing else.

```text
L2 run, engine  ──>  gate (.254 on every workspace network)  ──>  backend  ──>  egress proxy  ──>  registries
                     fixed paths, OSV filter                     Nexus CE      the upstream sets only
```

| Piece | Runs | Network |
| --- | --- | --- |
| `mirror-gate` | the only part clients reach: fixed paths per ecosystem, registry mirror ports, the malicious package filter | `.254` on each workspace network, and the mirror network |
| `mirror-nexus` | Nexus Repository Community Edition, the first backend: proxy repositories only | the mirror network only, never a workspace network |
| provisioning | a one shot run of the gate image each time the backend starts | the mirror network |

A session does not wait for the backend, which takes about twenty seconds to
boot. The gate starts at once and holds each request until the backend lists
every repository its routes name (`ready` in the routes file) and this
start's provisioning has succeeded (a file it writes in the `mirror-ready`
volume), waiting up to `BACKEND_WAIT_SECONDS` (default 300) each time it
waits: each call to the backend can wait twice (once for the start, once
more if the backend goes away under it), and a request that makes two calls
(an npm tarball checked for its age reads the package first) can wait for
each, then answers 503 with `Retry-After`. The provisioning runs in the
background meanwhile (`podman logs mirror-provision`). So an install right
at the start of a session waits for the backend (a client whose own timeout
is shorter, such as pip's 15 seconds, gives up and retries); one made once
the backend is ready does not wait at all. A provisioning that failed runs
again at the next start, which says so. The backend fails its DNS lookups at
once (`timeout:0`): the mirror network has no resolver, and each lookup used
to wait out five seconds.

### What clients see

`l2 --net` gives a run the gate's addresses (`AIRLOCK_MIRROR` in the
workbench says where it is):

| Ecosystem | Setting | Gate path |
| --- | --- | --- |
| PyPI (pip, uv, pre-commit's python hooks) | `PIP_INDEX_URL`, `UV_DEFAULT_INDEX` | `/pypi/simple/` |
| npm (and pre-commit's node hooks) | `NPM_CONFIG_REGISTRY` | `/npm/` |
| Go | `GOPROXY`; `GOSUMDB` stays on, the gate serves `sum.golang.org` too | `/go/` |
| Gradle (Maven Central, Google's Maven, the plugin portal, Flutter's engine artifacts) | `AIRLOCK_MIRROR`, read by the airlock's init script once the build copies it into its Gradle home ("Gradle and pub", below) | `/maven/central/`, `/maven/google/`, `/maven/gradle-plugins/`, `/maven/flutter/` |
| apt (Ubuntu, main and security) | the gate as the plain http proxy | `/apt/ubuntu/`, `/apt/ubuntu-security/` |
| apt (Debian, main and security) | the gate as the plain http proxy | `/apt/debian/`, `/apt/debian-security/` |
| Alpine apk | its sources switched to http (below), then the gate as the plain http proxy | `/apk/alpine/` |
| yum and dnf (Fedora) | its sources switched to http (below), then the gate as the plain http proxy | `/yum/fedora/` |
| docker.io, ghcr.io | the engine's registries.conf, mirrors on ports 5000 and 5001 | `/v2/` |

The engine gets the same for its own pulls and for the images it builds:
registry mirrors in a registries.conf drop-in, and the gate as its plain http
proxy, so apt in an image build is served from the mirror. pip and npm in an
image build still go through the egress proxy unless the Dockerfile points
them at the gate.

Ubuntu and Debian images name their archives over plain http, so the gate
serves them with no change in the Dockerfile. Alpine and Fedora images name
theirs over https, a tunnel the gate cannot open without breaking TLS, so
they reach upstream through the `alpine` and `fedora` sets instead. One line
early in the Dockerfile switches them to http and so to the mirror:

```dockerfile
# Alpine
RUN sed -i 's|^https://dl-cdn.alpinelinux.org/|http://dl-cdn.alpinelinux.org/|' /etc/apk/repositories
# Fedora: the two Fedora repositories, and off with Cisco's openh264 one,
# which has no http source to switch to
RUN sed -i -e 's|^metalink=|#metalink=|' \
      -e 's|^#baseurl=http://download.example/pub/fedora/linux/|baseurl=http://dl.fedoraproject.org/pub/fedora/linux/|' \
      /etc/yum.repos.d/fedora.repo /etc/yum.repos.d/fedora-updates.repo \
  && sed -i 's|^enabled=1|enabled=0|' /etc/yum.repos.d/fedora-cisco-openh264.repo
```

This is the trade apt already makes: the plain http hop is between the build
and the gate, on the workspace network, and the backend fetches upstream
over https. apk and dnf check every package's signature, so http cannot slip
a modified package past them. With the mirror off, the same http requests go
out through the egress proxy and need the `alpine` or `fedora` set, which is
also the override for a build that keeps https.

`mirror` in `.devcontainer/egress-sets` is not an egress set: it says the
workspace installs through the mirror, and `up` refuses it when the mirror is
off. A workspace that lists it and nothing else reaches no registry directly
(measured below: pypi.org refused through the proxy, installs through the
gate working).

### Gradle and pub

Gradle has no setting for a repository mirror, and `flutter build` gives no
way to pass `--init-script`. The L2 image carries
`/usr/local/share/airlock/mirror.init.gradle`, which, while `AIRLOCK_MIRROR`
is set, points the four public repositories a build names at the gate
(plain http, so it allows that for them alone) and leaves every other
repository as the build wrote it, as well as any of the four the build
gives an authentication scheme (preemptive Basic, say), whose credentials
would cross to the gate in the clear. Credentials without a scheme go only
to a server that asks for them, and the gate never does. Gradle reads the
script from the Gradle home's `init.d`, so a build copies it there first:

```bash
mkdir -p "${GRADLE_USER_HOME:-${HOME}/.gradle}/init.d"
cp /usr/local/share/airlock/mirror.init.gradle "${GRADLE_USER_HOME:-${HOME}/.gradle}/init.d/"
```

A JVM ignores `HTTP_PROXY` and `NO_PROXY`. A build that gives Gradle the
egress proxy, through `JAVA_TOOL_OPTIONS` or `systemProp.http.proxyHost` in
a `gradle.properties`, adds the gate to `http.nonProxyHosts` the same way,
or the gate's requests go to the egress proxy, which refuses them.

One gap it leaves: a plugin applied in `settings.gradle` itself, with no
`pluginManagement` repositories named, is fetched from the plugin portal
while the settings are still being read, before the script can name the
portal through the gate. On Gradle 6.0 and later, naming them
(`pluginManagement { repositories { gradlePluginPortal() } }`) closes it;
before 6.0 the script reaches the settings only once they are read, so a
plugin applied there always goes to the portal directly.

#### A build in a container of its own

A build that starts its own container (`l2 --engine --net`, then
`podman run`; without `--net` the run has no mirror settings at all) gets
none of the package settings above. podman does hand it the engine's
`HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY`, so its apt already goes
through the gate, but Gradle's JVM reads none of them. It reaches the gate
all the same, so a build opts in by passing
`AIRLOCK_MIRROR` on, and the init script through the run's `TMPDIR`, which
the engine mounts at the same path:

```bash
cp /usr/local/share/airlock/mirror.init.gradle "${TMPDIR}/"
podman run -e AIRLOCK_MIRROR \
  -v "${TMPDIR}/mirror.init.gradle:/etc/airlock/mirror.init.gradle:ro,Z" ... \
  sh -c 'd="${GRADLE_USER_HOME:-${HOME}/.gradle}/init.d" && mkdir -p "$d" && cp /etc/airlock/mirror.init.gradle "$d/" && ...'
```

A build that does not pass them goes through the egress proxy instead, so
it works where the workspace lists the `gradle`, `android` and `flutter`
sets and the build gives its JVM the proxy (`JAVA_TOOL_OPTIONS` with
`-Dhttps.proxyHost` and `-Dhttps.proxyPort`, since a JVM ignores
`HTTPS_PROXY`), fetches from upstream on every cold cache, and fails in a workspace
that lists only `mirror`.

#### pub is not mirrored

pub's only switch for a mirror, `PUB_HOSTED_URL`, makes it set aside a
project's `pubspec.lock`, whose packages name `https://pub.dev`. Measured
2026-12-09 on a Flutter app: `--enforce-lockfile` refused to resolve, and a
plain `pub get` changed 168 dependencies and wrote the mirror's address into
every entry of the lock file. pub keeps going out through the egress proxy
on the `flutter` set.

### The filter

The gate takes out of npm, PyPI and Go answers every version that OSV lists
as malicious (the OpenSSF malicious packages feed, entries named `MAL-`), and
refuses their downloads with a 403 that says why. `WORKBENCH_MIRROR_MIN_AGE`
also hides npm and Go versions published fewer days ago than that. The first
sync downloads each ecosystem's full OSV file once; later ones fetch only the
entries changed since, every six hours. The last good copy is kept in the
`mirror-osv` volume, and `/_status` on the gate says when each feed synced.

Vulnerabilities (CVE and GHSA entries) never block anything here; they are
reported, as everywhere in the organization. Docker Hub has no malicious
package feed in OSV, so images are not filtered; the registries are mirrored
for caching and for keeping the engine off the open network.

### Read through only

Every repository the provisioning keeps is a proxy of a public registry;
everything else, the hosted repositories Nexus ships with included, is
deleted. The anonymous account reads and nothing more, an upload is refused
(401 from the backend, 405 from the gate), and the admin password is replaced
by a random one kept in the `mirror-admin` volume, which only the
provisioning run mounts.

### Telemetry

Community Edition sends usage telemetry that cannot be turned off. Here it
has nowhere to go: the backend is on a network whose only way out is the
egress proxy, and the mirror's registration there holds only the upstream
registries' sets. No Sonatype host is on any set, so every attempt is refused
like any other host (Sonatype says the server works on without it).

### A different backend

The gate reads the mapping from its fixed paths to backend paths from a
routes file (`images/mirror-gate/routes/nexus.toml`), and the provisioning
lives beside it (`images/mirror-gate/backends/nexus/`). Moving to Pulp, say,
is a `pulp.toml` and a `backends/pulp/`; no client changes. The one Nexus
specific step with no stable API is setting its outbound proxy: the REST API
has no endpoint for it, so the provisioning uses the web UI's own
(`coreui_HttpSettings`), which a Nexus upgrade could change.

### Community Edition's terms

Nexus Repository CE is free under Sonatype's own license (the open source
core, under the EPL, lacks the npm, PyPI, Docker and Go formats). It is
limited to 40,000 components and 100,000 requests a day; failed requests
count too. Past either, it stops adding components until usage is back under
both, and keeps serving what it has.

### Measured

2026-09-29, in an L2 engine, with `host/workbench`'s own functions starting
the mirror beside a shared egress proxy, Nexus Repository CE 3.96.3 with a
1 GB heap, and two workspaces: one listing only `mirror`, one listing
`python`.

| Check | Result |
| --- | --- |
| first start: backend image pull, boot, provisioning, gate | 69 s; later starts 46 s |
| resident memory | backend 1.48 GB, gate 144 MB with every OSV feed loaded, proxy 36 MB |
| OSV feeds, first sync | npm 221,698 malicious entries, PyPI 11,762, Go 18, in under a minute |
| the `mirror` only workspace: npm, pip, go (checksum database on), docker.io, apt | all through the gate |
| the same workspace straight to pypi.org | refused |
| the `python` workspace straight to pypi.org | allowed |
| the `mirror` workspace to the gate's address on the other workspace's network, or to the backend | no route |
| hosts the mirror asked the proxy for in its first minutes | the Ubuntu archives and OSV's bucket allowed; `rhc.sonatype.com` (telemetry) refused |
| a version planted as malicious (left-pad 1.3.0, six 1.16.0, uuid v1.6.0) | left out of the npm metadata, PyPI index and Go list; its download refused with a 403 |
| an upload | 401 from the backend, 405 from the gate |

On the host itself (Fedora, SELinux enforcing, rootless podman), with a
group workspace already running: `up` with the mirror took 47 s, and npm,
pip, go, docker.io, ghcr.io, apt, apk and yum (Fedora 43 and 44) all
answered through the gate; the proxy log shows the backend asking for
`rhc.sonatype.com` once, refused. It also found that a low fixed address
for the gate collides with the workbenches, so the gate takes `.254`.

Sonatype's documented minimum heap is 2703 MB (2.3 GB resident, measured);
1 GB served these clients, and `WORKBENCH_MIRROR_HEAP` sets it.

The Maven repositories, 2026-12-09, with Nexus Repository CE 3.98.3 in an L2
engine provisioned from this `repositories.json` and reaching upstream
through the workspace's egress proxy, behind this gate:

| Check | Result |
| --- | --- |
| a POM, a JAR, a `maven-metadata.xml`, a plugin marker, a plugin artifact | all through `/maven/...` |
| a container nested in the L2 engine, to the host's gate | reached |
| a Flutter Android build (Obtainium) in its own container, empty Gradle home, the init script copied in | dependency resolution complete through the gate: 3,059 requests (Google's Maven 1,893, Central 1,089, the plugin portal 70, Flutter 7), none failed or missing |
| the same app with `PUB_HOSTED_URL` at a pub proxy | `--enforce-lockfile` refused; a plain `pub get` changed 168 dependencies and rewrote the lock file, so pub is not mirrored |

## Extensions

The editor's extensions run in the workbench with the same permissions as
the editor itself; VS Code has no sandbox for them. What limits them here:

- Only the extensions in `images/workbench/vscode/extensions.txt` exist,
  each pinned to an exact version released at least seven days earlier.
  Renovate moves the pins like any other: Renovate has no Marketplace
  datasource, so `.github/workflows/extension-index.yml` publishes each
  extension's stable releases, dated by the Marketplace, to the
  `extension-index` branch every day, and Renovate reads them from there
  and holds each one back for seven days. A patch or minor bump merges
  unattended when `Pin Only` sees nothing but the version move; a major,
  and adding or removing an extension, waits for a person.
- An extension another one depends on is pinned in the same file and listed
  before it, so it is installed from its pin rather than fetched at whatever
  version the Marketplace serves. The build fails if anything is installed
  that the file does not pin, which is how a new dependency shows up.
- Codex's extension is held below 26.1021 in `.github/renovate.json5`: that
  release fails the image's secret scan and pulls in an unpinned
  dependency. The hold comes off once a release scans clean.
- They are baked into a root owned, read only directory. Neither an
  extension nor anything else in the workbench can install, update or replace
  one. Auto update is off.
- They find no GitHub token and no ssh key, and reach only the hosts on the
  workspace's egress sets.
- The coding agents' own logins are readable in the workbench, which the
  agent extensions need. That is accepted: the worst case is someone using
  that subscription, and it can be revoked.

### SonarQube for IDE

`SonarSource.sonarlint-vscode` is in every workbench, with its telemetry off.
Its analysis runs in a JVM of its own, which ignores `HTTPS_PROXY` and which
VS Code's proxy settings never reach (measured 2026-10-01: with neither, it
failed with `UnknownHostException: sonarcloud.io`, as workbenches have no
DNS). So `workbench-init` writes the workspace's egress proxy into
`sonarlint.ls.vmargs` as JVM options when the workbench starts.

Without connected mode it analyzes with the rules it bundles, and needs no
egress set. For connected mode a repository adds the `sonarqube-cloud` egress set to its
`.devcontainer/egress-sets`: `sonarcloud.io` and `api.sonarcloud.io` (the
connection), `scanner.sonarcloud.io` (the server's analyzers, which bound
mode uses instead of the bundled ones: without it the project is left with
no Python rules at all), `events-api.sonarcloud.io` (a WebSocket for server
events) and `binaries.sonarsource.com` (the C#, C and C++ analyzers it
downloads). The set covers the EU region; a US region organization would
need `sonarqube.us` hosts in a set of their own. Opening a `git worktree`
logs a JGit "repository not found" error, harmless, since JGit cannot read
linked worktrees; a session's independent clone does not.

Since 6.0 the extension has an "AI Integrations" view that offers to wire
the coding agents to SonarQube. Leave it alone in the workbench; what it
would do, and what stops it:

- **The SonarQube CLI.** Installing it, and registering agents through it,
  is refused in a remote window, which is what VS Code's window into the
  workbench is. Were it offered, it would download and run a binary in the
  workbench itself rather than in L2, from `binaries.sonarsource.com` once
  the `sonarqube-cloud` set is on.
- **A SonarQube MCP server for Claude Code.** Allowed in a remote window: on
  a click it writes a `sonarqube` entry into `~/.claude.json`, with the
  connection's token in plain text in its `env`, and a
  `docker run --pull=always sonarsource/sonarqube-mcp` command the workbench
  could not run anyway. The managed settings deny a server of that name in
  every scope (`deniedMcpServers`), so Claude Code never starts it, and the
  image build fails if the pinned CLI stops knowing the setting. A token
  written there is still a token on disk: revoke it in SonarQube Cloud.
- **Codex.** The extension has no standalone MCP path for Codex, only the
  CLI one refused above. Codex's requirements can allowlist MCP servers but
  cannot deny one by name, so nothing is set there.

Nothing turns the view off: the extension has no setting for it, and it acts
only on a click.

Keep the extensions on the host's own VS Code to the Dev Containers extension:
anything installed there runs on the host.
