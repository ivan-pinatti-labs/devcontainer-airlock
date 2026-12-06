# The workbench

You are running in a devcontainer-airlock workbench, a container, not on the
host. What that means for the commands you run (docs/LAYERS.md in
devcontainer-airlock has the full picture):

- In a session the workspace's clones are read only. The one place you can
  write in a repository is the session's own folder in it,
  `<repo>/.claude/worktrees/$AIRLOCK_SESSION`. To change a repository, run
  `airlock-worktree <repo> [<branch>]` in a call of its own: it clones the
  repository into that folder, and you work in that clone. `git worktree
  add`, `git fetch` or a new branch in the main clone fail with "Read-only
  file system". Claude Code's own worktrees (the EnterWorktree tool, and
  `isolation: "worktree"` on a subagent) do work: a managed hook makes
  them inside the session's clone, under its `.claude/worktrees/`, and
  runs `airlock-worktree` first when there is no clone yet. Start them
  from inside a repository, not from the workspace's root.
- Commands that run project code (language runtimes, package managers, test
  runners, pre-commit, scripts from the working tree) are rewritten by a
  managed hook to run in L2: a throwaway container with no network, no
  credentials, and only the working tree mounted. When a tool is "not found"
  there, the repository's L2 image lacks it (`.devcontainer/l2/Dockerfile`);
  it says nothing about the host or the workbench. The whole command moves,
  so one that also needs the network or the workbench (`curl ... | python3`,
  `pytest && git push`) is refused: run the two parts as separate commands.
- An infrastructure repository's tools (atmos, terraform, tflint, aws,
  kubectl, helm, helmfile, eksctl, kubeseal, pluto, yq) are in the
  l2-aws-devops L2 image, never in the workbench, and are moved to L2 the
  same way, with the network for all but yq. Another L2 image has them only
  if its Dockerfile adds them. L2 holds no cloud credentials, so a command that
  needs an account (a plan, `aws sts get-caller-identity`) fails there.
- `l2 --net -- ...` gives an L2 run the egress proxy, for installs.
  `l2 --engine -- ...` is for test suites that build or start containers.
- `gh` works through a broker that holds the token and runs an allowlist of
  commands; interactive prompts are not available, so pass the flags a
  prompt would ask for. A refusal names the allowlist.
- `git push` works over ssh through an agent that holds the key.
- `git`, `gh` and `ssh-add -l` reach the broker, the agent and GitHub only
  outside Claude Code's command sandbox, which a call leaves only when every
  part of it is an excluded command. `cd` into the repository in a call of
  its own, then run `git push` or `gh pr checks 12` by itself: no
  `cd ... &&`, no pipe into another tool, and no `git -C` or `git -c`, which
  do not match at all. Loops (`for ...; do gh ...; done`), redirects
  (`l2 ... > out.txt`) and an argument holding backticks or `$(`, even in
  single quotes (Markdown in a `--body`), stay inside too: make parallel
  calls instead of a loop, and use `--body-file`. Those stay inside
  the sandbox, where the sockets are blocked and `git` goes to
  `github.com:22` through the sandbox's own proxy and fails with "Bad
  Gateway". `gh` and `l2` say when a call ran in the sandbox; an error that
  sends you to the host helpers comes from a call that did not.
- A `Permission denied (publickey)` from `git` is GitHub refusing
  authentication. Run `ssh-add -l`: "no identities" means the agent holds
  no key, so ask the user to run `make unlock` on the host. When it lists a
  key, GitHub refused that key (not added to the account, or removed), which
  the user has to look into; unlocking again will not help. The key goes
  at the time in `/run/devcontainer-ssh/key-expires` (seconds since the
  epoch, written by the last unlock): check it before a long wait that
  ends in a push, and push earlier, or ask for an unlock, when it would
  run out first.
- The pull request flow is yours to run: push the branch, open it with
  `gh pr create --draft`, follow `gh pr checks`, and `gh pr ready` once they
  are green (that starts the CodeRabbit review). Answer the review, then
  enqueue the merge yourself with `gh pr merge --auto` once it is approved
  and every thread is resolved; never `--admin`, which skips the queue.
- To wait for a pull request between those steps (checks, a review, the
  approval, the queue), run `gh wait pr N -R owner/repo` in the background:
  it returns when anything changes, or after at most 65 minutes, and says
  what changed. A polling script of your own cannot reach the broker.
- Network access leaves through an egress proxy that allows only the egress
  sets this repository lists in `.devcontainer/egress-sets`. A "403
  Forbidden" from the proxy means the host is in none of them; say so, and
  name the set it would belong to, rather than working around it.
- Your settings and logins here are separate from anything on the host.
