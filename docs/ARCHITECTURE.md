# How the pieces fit

One picture of devcontainer-airlock: what runs inside what, how the pieces
talk to each other, and how anything reaches the internet. It is the map;
[LAYERS.md](LAYERS.md) is the reference behind it (why each line is where it
is, what was measured, and the daily routine), and [IMAGES.md](IMAGES.md)
covers how the images are built.

<!-- cspell:words pipewire seccomp -->

![The host holds two shared helpers (the ssh-agent and the gh broker) and, per workspace, an egress proxy, one workbench per agent and an L2 engine that starts L2 containers. Workbenches reach the helpers only by unix socket and the internet only through the proxy.](architecture.svg)

Reading the picture:

- **Boxes inside boxes** are containers started by the one around them, or
  grouped by what they are shared with: the host starts everything, the
  helpers serve every workspace, and each workspace (the folder you start
  the workbench in, [below](#what-a-workspace-is)) has its own network,
  workbenches and engine. The egress proxy is drawn where a workspace meets
  it, but there is one for the host, on every workspace's network.
- **Amber** marks what holds a credential and the unix sockets that lead to
  it. A dashed amber line is optional: the microphone pipes of a voice
  session.
- **Green** is the network. Inside a workspace there is one internal network
  with no route out; the proxy is the only thing on it that also has one.
- **Violet dashed** is Claude Code's own command sandbox, an extra layer
  inside the workbench. It is policy, not the boundary.

## The pieces

| Piece | How many | Runs | Holds | Network |
| --- | --- | --- | --- | --- |
| host | one | podman, the VS Code window, PipeWire (the microphone, for voice) | the ssh key file, the GitHub token (a podman secret), your own logins | all of it, which is why nothing else runs here |
| ssh-agent | one per host | `ssh-agent`, read only, no capabilities | the ssh key, in memory for eight hours after `make unlock` | none |
| gh-broker | one per host | `gh`, for the commands in its allowlist | the GitHub token | straight to GitHub |
| review-broker | one per host, once logged in | `codex exec`, the one blind review command | a Codex login of its own | the `openai` set through the proxy, and nothing else |
| adb-broker | one per host, when a device is set | `adb`, for the few commands in its allowlist, on the one device | the Android device, its USB node and nothing else | none |
| egress-proxy | one per host | squid | nothing | every workspace's internal network, at `.2` on each, and out for the hosts of each workspace's egress sets |
| workbench | one per agent and login, per workspace, and one per session | the agent, the VS Code server and extensions, git, a `gh` client of the broker | that agent's own login | the internal network only |
| L2 engine | one per workspace, and one per session | rootless podman | nothing | the internal network only |
| mirror gate | one per host, on by default | the package mirror's front: fixed paths, registry mirror ports, the OSV malicious package filter | nothing | `.254` on every workspace network, and the mirror network |
| mirror backend | one per host, on by default | Nexus Repository CE, proxy repositories only | cached packages | the mirror network only; out through the egress proxy |
| L2 run | one per command, thrown away | hooks, tests, package installs, throwaway binaries | nothing | none (the proxy with `l2 --net`) |

## What a workspace is

A workspace is the folder you start the workbench in (`make claude`,
`host/workbench up`), and everything in the picture's "one per workspace"
box exists once for it, except the egress proxy drawn there, which is one for
the host. That folder is one of three things:

| The folder | Example | What is mounted |
| --- | --- | --- |
| a repository's main clone | `~/src/app` | the clone, with the worktrees inside it (`.claude/worktrees`); a worktree kept elsewhere is not mounted |
| one worktree of a repository | `~/src/app/.claude/worktrees/fix-login` | that worktree, and the clone's git directory |
| a folder holding several clones side by side | `~/src` | each clone on its own, never the folder as a whole ([LAYERS.md](LAYERS.md), "Several repositories at once") |

Run from inside a repository, the default is its main clone. A repository
marked worktree only (its main clone holds data other containers use) is
different: run from one of its worktrees, the default is that worktree, and
run from its main clone, or with the main clone named, the start is refused
and says to use a worktree. Run from a folder that is not in a checkout but
holds clones, it is that folder.

The containers are named after the folder: `<workspace>` in
`workbench-claude-<workspace>`, `l2-engine-<workspace>` and the others is
the folder's name (`app`, `src`), or `<clone>-<worktree>` for a worktree
under a clone's `.claude/worktrees` (`app-fix-login`), so two repositories'
worktrees of the same name never share containers. Any character other than
a letter, a digit, `_`, `.` or `-` becomes `_` in that name. Each container
records the folder it belongs to in a label, and a second folder whose name
maps to a running one's is refused and told which folder holds the name. A
container without that label (one made by hand, say) is not checked.

## What a session is

`make claude` and `make codex` start a session over the workspace
([SESSIONS.md](SESSIONS.md), [LAYERS.md](LAYERS.md), "Sessions"): the
picture's "one per workspace" box once more, for one agent run, with its own
internal network, workbench and L2 engine, named after the session
(`workbench-claude-s-brave-otter`). The workspace's clones are mounted read
only, and the session writes only in its own clone of each repository,
`<repo>/.claude/worktrees/<session>`. Shared with the other sessions: the
helpers, the egress proxy and the mirror (as for workspaces), the account's
agent folder with its login and settings, and the transcripts and memory.
Kept apart: the processes, the containers, the network and every file a
session writes in the repositories, which goes to its own clone only.
`make claude-shell` and `make codex-shell` still open the
workspace's own workbench, the one VS Code attaches to outside a session.

## How they talk to each other

The egress proxy is the one piece listening on a network port: 8888, on
each workspace's internal network, for outbound traffic. It tells the
workspaces apart by the network a request comes from. Everything else local is
a unix socket in a folder the host creates and mounts only where it belongs,
and SELinux lets these containers connect only to a socket held by one in
their own domain and category. Voice is not a socket either: two named
pipes, one carrying microphone audio in and one carrying `start` and `stop`
out.

| From | To | Over | Carries |
| --- | --- | --- | --- |
| workbench (`gh`) | gh-broker | `gh.sock`, one per session level | a `gh` command line; the broker checks it against the allowlist of the level whose socket it came in on and the owners, runs it with the token, and sends back the output |
| workbench (`adb`) | adb-broker | `adb.sock`, one per session level | one of the broker's fixed commands, and an APK to install; it runs on the device only for a package it installed itself, and sends back the output or a screenshot |
| workbench (`git`, `ssh`) | ssh-agent | `agent.sock` | signing requests; the key never leaves the agent |
| workbench (`l2`, `podman`) | L2 engine | `podman.sock` | the podman API: start an L2 run, build an L2 image |
| L2 engine | L2 run | inside the engine | the run gets the working tree, and nothing of the workbench (not its processes, not its localhost) |
| L2 run (`l2 --review`) | review-broker | `review.sock`, through the engine | a review prompt and the tree at HEAD; the answer comes back, never the login |
| PipeWire on the host | workbench | a named pipe | microphone audio for a session with voice (`make claude`), only while Claude Code records ([LAYERS.md](LAYERS.md), "Voice") |
| workbench (`rec`) | `host/workbench` | a second named pipe | the words `start` and `stop`, nothing else understood; they switch the microphone on and off |
| VS Code window | workbench | podman, from the host | the editor attaches to the running container; its server and extensions run there |

What is deliberately missing: L2 has no socket to the gh broker or the
agent, none to the engine unless a run asks for it (`l2 --engine`) and none
to the review broker unless a run asks for that (`l2 --review`) or for the
engine (every engine has the broker's socket folder, so a run that can start
containers can start one given it), and the workbench has no container
runtime of its own, only a client of the engine.

## How anything reaches the internet

| Who | Path | Allowed by |
| --- | --- | --- |
| an agent's own traffic (its API, the VS Code server, extensions) | workbench, then the egress proxy | the `workbench` egress set, always on |
| `git fetch`, `git push` | workbench ssh, tunnelled through the proxy to `ssh.github.com:443`, signed by the ssh-agent | the `github` egress set, always on; host keys checked strictly against GitHub's published ones |
| `gh` | workbench to the broker by socket, then the broker straight to GitHub | the broker's allowlist of commands and owners |
| package installs, tool downloads | an L2 run with `l2 --net`, or the engine pulling an image, through the proxy | the egress sets the repository lists in `.devcontainer/egress-sets` |
| the same, with the package mirror on | an L2 run or the engine to the mirror gate, the gate to its backend, the backend through the proxy | the gate's filter, and the mirror's own upstream sets ([LAYERS.md](LAYERS.md), "Package mirror") |
| everything else | the proxy | nothing: refused with a 403 |
| the proxy itself | out, to refresh GitHub's and other providers' address ranges | its own configuration |

So a workbench can reach only the always on sets and the ones its workspace
names, and
GitHub's API only through the broker's allowlist. An L2 run reaches nothing
unless it asks, and then only what the proxy allows.

## Claude Code's own sandbox

Claude Code runs every Bash call in a sandbox of its own (bubblewrap, a
seccomp filter and a proxy of its own). Inside the workbench it is an extra
layer: it blocks every unix socket and sends traffic through its own proxy,
so the commands that need a socket are excluded from it and run in the
workbench as normal, still asking before they run: `git`, `gh`,
`ssh-add -l`, `l2` and `podman`. A call leaves the sandbox only when every
part of it matches; `cd ... && git push`, a pipe into another tool, and
`git -C` or `git -c` stay inside and fail. [LAYERS.md](LAYERS.md), "The
coding agents", has the measurements. Codex keeps its own sandbox.

## What is the boundary, and what is only policy

The boundary is where things are: the token and the key are not in the
workbench, L2 holds nothing, and the only way out is the proxy. That holds
whatever an agent, an extension or a postinstall script decides to do.

The files the agents are held to (the hook that sends project code to L2,
the sandbox settings, the instructions they read) are policy. They keep a
well behaved agent on the right path, and a determined one could get around
them; that is why the boundary does not depend on them. [LAYERS.md](LAYERS.md)
says which is which, piece by piece.
