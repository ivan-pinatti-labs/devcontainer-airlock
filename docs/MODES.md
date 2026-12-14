# Session levels

<!-- cspell:words anthropics -->

A Claude Code session runs at one of three levels. The level decides how far
the agent may go without asking you. It does not move the boundary: at every
level the agent runs in the workbench, holds no GitHub token and no ssh key,
reaches GitHub only through the gh broker's allowlist and the network only
through the egress proxy, and runs project code only in L2. On GitHub the
level also picks which of the broker's lists holds the agent; unattended's
adds a few commands to the cycle, each held by the broker's code ("How a
session gets its level" below). Codex runs hardened for now.

| Level        | Start it with            | Who is there       | The agent                                         |
| ------------ | ------------------------ | ------------------ | ------------------------------------------------- |
| `hardened`   | `make claude`            | you, at every step | asks as the policy is written                     |
| `supervised` | `make claude-supervised` | you, driving       | asks only for a judgment; auto mode does the rest |
| `unattended` | `make claude-unattended` | nobody             | never asks; does the cycle, refuses the rest      |

The rules behind each level are agent-policy's modes; its `docs/POLICY.md`,
"Modes", lists them one by one.

## Hardened

The default, and what every session was before levels. Reads, builds,
tests, commits, pushes and the pull request flow up to `gh pr merge --auto`
run without asking; anything that changes more (a release, discarding work,
a `gh api` write, removing a container) asks; anything irreversible or that
touches credentials is refused and handed to you.

## Supervised

For a session you drive, without a prompt on every other line. Most prompts
in a hardened session are not decisions: the guard cannot see where a path
in a variable leads (`gh pr view 1 > "$f"; grep x "$f"`), cannot read a
line, or asks for a review reply the gh broker already limits. Supervised
leaves those out, so a prompt means a decision. Claude Code runs in its own
auto mode (`--permission-mode auto`), as for unattended (below).

- **Left to auto mode's classifier:** what the guard cannot judge (a read
  or a write of a path it cannot resolve, a line it cannot parse, a nested
  script it cannot read) and an AWS write.
- **Allowed:** `gh api` POST and PATCH, and GraphQL mutations. The broker
  passes only a reply to a review comment and resolving a thread among
  them, and refuses the rest.
- **Still asks:** what needs a judgment. A release, discarding work,
  pushing straight to `main`, applying infrastructure, `gh api` PUT and
  DELETE, `curl` or `wget` sending data, `git push --tags`, a `kubeseal`
  argument the guard cannot read, the `aws s3` writes, and any `gh` write
  to a repository outside your own owners, an issue posted upstream
  included, as in hardened.
- **Refused:** whatever hardened refuses. A refusal written beside a part of
  the line the guard cannot read is still a refusal.

The guard takes supervised only when the session declares it
(`AGENT_POLICY_MODE=supervised`) and runs in a container; anywhere else it
runs hardened and says so on every command.

## Unattended

For overnight or weekend runs, with nobody to answer a prompt. A prompt
would only stall the run, so nothing asks:

- **Allowed:** the development cycle. Commits, pushes, pull requests,
  replying to and resolving review threads, enqueueing a merge, `gh workflow
  run`, closing an issue, labels, tags and releases (`git push --tags`, `gh
  release create`), deleting a merged branch, and cleaning up the session's
  own containers.
- **Allowed, and checked by the gh broker:** approving a dependency bot's
  pull request the bot lane leaves for a person, a major bump included,
  once the agent has verified it (its tests, the upstream release notes).
  The broker takes `gh pr review` only as an approval with a body:
  `gh pr review N -R OWNER/REPO --approve --body-file -` (or the pull
  request's URL in place of `N -R`, `-a` for `--approve`, `--body TEXT`
  or `-b` inline, `-F -` for `--body-file -`), and never
  `--request-changes` or `--comment`. It approves only a pull request
  `renovate[bot]` or `dependabot[bot]` opened, from a branch in the same
  repository, whose every commit is the bot's own and signed by GitHub, so
  nothing anyone else pushed to the branch rides on the approval, and
  whose every check the base branch requires has reported on the head
  commit and is green, with no other check failed or still running (a
  cancelled run, such as a superseded one, is left aside). A base branch
  that requires no check is refused, since nothing then has to have
  passed. The approval lands on that commit, so a
  later push leaves it stale. The agent writes its body, which is meant to
  say what it verified; the broker only refuses a blank one. GitHub
  already refuses an approval of the token owner's own pull request, so an
  agent never approves its own work.
- **Allowed, and checked by the gh broker:** an issue in a public repository
  outside your own owners (`gh issue create`, `comment` or `edit`), to
  report a bug found upstream, when the host has set an upstream token. The
  broker refuses a post holding a credential, an email address, a home or
  session folder path, a specific IP or MAC address, an attribution line,
  the host's name or a word you listed, and takes at most
  `WORKBENCH_GH_UPSTREAM_DAILY` (3) in 24 hours. Those are patterns, so
  read what an agent posts; docs/LAYERS.md ("GitHub access") says what each
  covers. Any other write outside your owners is refused.
- **Refused:** everything else that would ask under hardened. Discarding
  work (`git reset --hard`, `restore`, `clean`), `git worktree remove
  --force`, deleting a tag, pushing straight to `main`, `find -exec`, a
  request body sent with `curl`, privileged containers, `gh api` PUT and
  DELETE, repository settings and secrets. And, as at every level, force
  pushes, skipping hooks, `--admin` merges and anything that reads
  credentials.

`make claude-unattended` asks how long to unlock the ssh key for, from a
menu you move through with the arrow keys and Enter: 8, 12 (the default),
24 or 48 hours. `make claude-unattended HOURS=24` skips the menu. Then it:

1. asks for the key's passphrase once and unlocks the key for that long,
   so a push within those hours does not find it locked. Every session shares
   one ssh-agent, and adding the key again replaces its lifetime, so an
   unlock (this one or `make unlock`) never ends before an unattended
   session's own hours do: each records when its key runs out (`ends=`);
2. runs Claude Code in its own auto mode (`--permission-mode auto`), where
   its classifier judges what no rule names. Permission checks are never
   bypassed: `--dangerously-skip-permissions` is turned off for every
   level by the managed settings (`disableBypassPermissionsMode`).
   That classifier runs locally: the managed settings set
   `CLAUDE_CODE_AUTO_MODE_SERVER=0`, which turns off Claude Code's
   server-side classifier. On the server path a classifier outage ("gave no
   verdict") blocked every Bash call, allow listed ones such as `sleep` and
   `date` included, so an unattended agent could not even arm a wait
   (anthropics/claude-code#97870 and #97854, measured with Claude Code
   2.1.294). On the local path, allow rules resolve before any classifier
   call. Claude Code reads the variable when it starts, and the managed
   settings are baked into the workbench image, so it takes a new image
   (`make workbench-build`, or `make workbench-pull` once it is published)
   and a new session; a session already running stays on the server path.
   Nothing promises the variable survives a CLI update, so the image build
   checks that the pinned CLI still names it and fails if not. That only
   proves the name is still there: a release that kept the name and changed
   what it does would pass, which is why the CLI's release notes are worth
   reading on each bump.

The hours are the key's, not the session's. Nothing ends the session but
the agent exiting, `make stop-<session>` or its terminal closing. When the
key's unlock runs out (these hours, or longer if a later `make unlock` or
another session extended it) only the key locks again, so pushes fail until
`make unlock`.

It has voice, as `make claude` does (`VOICE=0`: without), since a run is
often started with you still at the keyboard.

`make attach-<session>` brings an unattended session back at the same
level. The key is not unlocked again; `make unlock HOURS=<n>` does that.

An agent waiting on a pull request (checks, a review, the merge queue) uses
`gh wait pr` in the background, so it wakes on the change instead of
needing you (docs/LAYERS.md, "GitHub access").

## How a session gets its level

The workbench image carries all three. The hardened drop-in is installed as
usual; the supervised and unattended drop-ins, each with its guard allow
file, sit in `/usr/local/share/workbench/levels/`. For a session of another
level, `host/workbench` copies that level's two files out of the image once
per image, into `~/.local/share/workbench/levels/`, which no container
mounts, and mounts them read only over the hardened ones. The session
record keeps the level (`level=`), and an unattended one its key's hours
(`hours=`), so attach starts it the same way. The workbench sees its level
as `AGENT_POLICY_MODE`.

The gh broker listens on a socket per level, and the session gets only its
own level's socket mounted: `${XDG_RUNTIME_DIR}/workbench/gh` for hardened,
`${XDG_RUNTIME_DIR}/workbench-gh/<level>` for the others. The broker holds
each request to the allowlist of the socket it came in on:
`images/gh-broker/allowlist.json` for hardened, plus
`allowlist.supervised.json` for supervised, plus `allowlist.unattended.json`
for unattended (docs/LAYERS.md, "GitHub access"). The supervised file adds
nothing yet; the unattended one adds what "Unattended" above lists (workflow
runs, labels and the bot approval). A broker started before a level
existed has no socket for it, and `host/workbench helpers` says so;
`host/workbench restart-broker` replaces it.

The adb broker, when the host gives it a device, works the same way, from
`${XDG_RUNTIME_DIR}/workbench-adb/<level>`: a hardened session may install
and look, a supervised one may also touch the screen, stop the app, uninstall it
or clear its data, and an unattended one runs the same commands, each only
for a package the broker installed. agent-policy asks before the agent's own
commands that change the device in a hardened or supervised session; that is
policy on top of the lists, not part of them (docs/LAYERS.md, "Android
devices").

`supervised` replaced an earlier `assisted` level. A stopped session
recorded as `assisted` attaches as hardened, which asks more, never less,
and its record then says hardened. One whose workbench still runs keeps
that level's mounts and settings: attach refuses it until it is stopped,
and its `gh` stops when the broker restarts, which `restart-broker` names.

## Not yet

- A GitHub token of its own per level, so an unattended run could hold
  narrower rights than a hardened one. Every level uses the same token
  today, and its level's allowlist is the limit.
- Codex at the supervised and unattended levels.
