#!/usr/bin/env bash
#
# host/workbench session: start, attach, shell, stop, list and prune
# (docs/SESSIONS.md). A session's containers, network and registrations are
# named after it, its clones are mounted read only with a folder of its own
# in each, and its record survives it being stopped.
# shellcheck source=tests/workbench/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

touch "${PODMAN_STATE}/secret/gh-devcontainer"
mkdir -p "${HOME}/.ssh/devcontainer"
touch "${HOME}/.ssh/devcontainer/id_ed25519"
image localhost/airlock-l2:local sha256:l2
export WORKBENCH_GH_OWNERS=acme TERM=xterm-256color
sessions="${HOME}/.local/share/workbench/sessions"
app="${WORKBENCH_ROOT}/app"
clone "${app}"
cd "${app}"

# session_name: the session the last run started, from what it printed.
session_name() { sed -n 's/^workbench: session \([^ ]*\) (.*/\1/p' "${__scratch}/out" | head -n 1; }

run "${wb}" session
check "session needs a subcommand" 1 err "workbench: host/workbench session start|attach|shell|stop|list|prune"
run "${wb}" session start
check "start needs an agent" 1 err "workbench: which agent? host/workbench session start claude|codex[-<account>] [--remote] [--resume ID] [--level LEVEL] [--hours N] [WORKSPACE]"
run "${wb}" session start claude --bogus
check "an unknown option is refused" 1 err "workbench: session start: unknown option --bogus"
run "${wb}" session start codex --remote
check "only Claude Code has a remote control mode" 1 err "workbench: only Claude Code has a remote control mode"
mkdir -p "${__scratch}/elsewhere"
run "${wb}" session start claude "${__scratch}/elsewhere"
check "a workspace outside WORKBENCH_ROOT is refused" 1 err \
  "workbench: ${__scratch}/elsewhere is not under WORKBENCH_ROOT (${WORKBENCH_ROOT}); the gh broker could not see it"
assert "and leaves no record" test ! -e "${sessions}"

run "${wb}" session start claude
s="$(session_name)"
id="$(sed -n 's/^claude_id=//p' "${sessions}/${s}/session")"
check "start names a new session and runs its agent" 0 out "workbench: session ${s} (claude, ${app})"
assert "named adjective-animal" grep -qE '^[a-z]+-[a-z]+$' <<<"${s}"
assert "its record is kept with the workbench's data" grep -qx "workspace=${app}" "${sessions}/${s}/session"
assert "readable by its owner only" test "$(stat -c %a "${sessions}/${s}")" = 700
check "its own network" 0 calls "podman network create --internal --disable-dns --subnet 10.203.1.0/24 workbench-net-s-${s}"
check "its own engine" 0 calls "podman run -d --name l2-engine-s-${s}"
check "its own workbench, labelled with the session" 0 calls \
  "podman run -d --name workbench-claude-s-${s} --label workbench.session.workspace=${app} --label workbench.agent=claude --label workbench.session=${s}"
check "the clone read only, its own folder in it read write" 0 calls \
  "-v ${app}:${app}:ro,Z -v ${app}/.claude/worktrees/${s}:${app}/.claude/worktrees/${s}:Z"
assert "that folder is made" test -d "${app}/.claude/worktrees/${s}"
check "told which session it is" 0 calls "-e AIRLOCK_SESSION=${s} -e AIRLOCK_WORKBENCH=workbench-claude-s-${s}"
check "the default account, and no color unless one is set" 0 calls \
  "-e AIRLOCK_ACCOUNT=claude -e AIRLOCK_STATUS_COLOR= --hostname"
check "the gh broker's hardened socket" 0 calls \
  "-v ${XDG_RUNTIME_DIR}/workbench/gh:/run/gh-broker -v"
refute "not the supervised one" "workbench-gh/supervised:/run/gh-broker -v"
refute "nor the unattended one" "workbench-gh/unattended:/run/gh-broker -v"
check "Claude Code gets the session's own conversation id" 0 calls \
  "podman exec -it -e TERM -e COLORTERM -w ${app} workbench-claude-s-${s} claude --session-id ${id}"
check "and when it exits, the session's containers go" 0 calls \
  "podman ps -a --filter label=workbench.session=${s} --format {{.Names}}"
check "its engine" 0 calls "podman rm -f -t 5 l2-engine-s-${s}"
check "and its network" 0 calls "podman network rm workbench-net-s-${s}"
assert "the workbench is gone" test ! -e "${PODMAN_STATE}/ctr/workbench-claude-s-${s}"
check "saying how to resume it" 0 out "workbench: session ${s} stopped; make attach-${s} resumes it"
check "the shared services stop with the last one" 0 out "workbench: nothing else running, so the shared services stopped too"
assert "the record stays" test -f "${sessions}/${s}/session"

# attach
run "${wb}" session attach
check "attach needs a session" 1 err "workbench: which session? host/workbench session attach NAME (host/workbench session list)"
run "${wb}" session attach --bogus
check "an unknown option is refused" 1 err "workbench: session attach: unknown option --bogus"
run "${wb}" session attach no-such
check "a session that does not exist" 1 err "workbench: no session no-such (host/workbench session list)"
WORKBENCH_STATUS_COLORS=claude=pink run "${wb}" session attach "${s}"
check "a color the status line does not know stops a session coming up" 1 err \
  "workbench: WORKBENCH_STATUS_COLORS: 'pink' is not a color"
refute "before its containers start" "podman run"
ls "${sessions}" >"${__scratch}/before"
WORKBENCH_STATUS_COLORS=claude=pink run "${wb}" session start claude
check "nor a session start" 1 err "workbench: WORKBENCH_STATUS_COLORS: 'pink' is not a color"
assert "which leaves no record" diff "${__scratch}/before" <(ls "${sessions}")
WORKBENCH_ACCOUNTS="personal -x" run "${wb}" session start claude
check "an account named against the rule stops a session start" 1 err \
  "workbench: WORKBENCH_ACCOUNTS: '-x' is not an account name"
refute "before its containers start" "podman run"
assert "and leaves no record" diff "${__scratch}/before" <(ls "${sessions}")
cp "${sessions}/${s}/session" "${__scratch}/kept"
sed -i 's/^agent=claude$/agent=claude--gone/' "${sessions}/${s}/session"
run "${wb}" session attach "${s}"
check "a session of an account the settings no longer allow is not brought back" 1 err \
  "workbench: session ${s} is claude--gone's, which is not claude, codex or one of them with -<one of WORKBENCH_ACCOUNTS>"
refute "nor its workbench started" "podman run"
cp "${__scratch}/kept" "${sessions}/${s}/session"
run "${wb}" session attach "${s}"
check "attach brings a stopped session back" 0 calls "podman run -d --name workbench-claude-s-${s}"
check "and resumes its conversation" 0 calls "workbench-claude-s-${s} claude --resume ${id}"
# A record edited by hand and saved with no final newline keeps its last line.
grep -v '^claude_id=' "${sessions}/${s}/session" >"${__scratch}/record"
printf 'claude_id=%s' "${id}" >>"${__scratch}/record"
cp "${__scratch}/record" "${sessions}/${s}/session"
run "${wb}" session attach "${s}"
check "its last line is read too" 0 calls "workbench-claude-s-${s} claude --resume ${id}"
rule "exec workbench-claude-s-${s} sh -c *" 'exit 2'
run "${wb}" session attach --remote "${s}"
check "with no transcript yet, it starts the same conversation again" 0 calls \
  "workbench-claude-s-${s} claude --session-id ${id} --remote-control"
unrule

container "workbench-claude-s-${s}" running "workbench.session=${s}"
run "${wb}" session attach "${s}"
check "a session whose agent still runs gets a shell beside it" 0 calls \
  "podman exec -it -e TERM -e COLORTERM -w ${app} workbench-claude-s-${s} bash"
check "found by its process" 0 calls "podman exec workbench-claude-s-${s} pgrep -f agent-clis/.*claude"
refute "nothing starts" "podman run -d"
rule "exec workbench-claude-s-${s} pgrep *" 'exit 1'
run "${wb}" session attach "${s}"
check "one whose terminal went away gets its agent again" 0 calls \
  "workbench-claude-s-${s} claude --resume ${id}"
refute "in the workbench already running" "podman run -d --name workbench-claude"
unrule

# The conversation the agent ended in: /resume or /clear inside moves it to
# another, the workbench's SessionStart hook writes that down, and attach
# follows it.
other=5d0e9c61-2f3a-4b8e-9a7c-1e6f4d2b8a03
rule "exec workbench-claude-s-${s} cat /tmp/airlock-conversation" "echo ${other}"
run "${wb}" session attach "${s}"
check "when the agent exits, it reads which conversation it ended in" 0 calls \
  "podman exec workbench-claude-s-${s} cat /tmp/airlock-conversation"
check "drops the transcript of the one it left, if it never got a message" 0 calls "done sh ${id}"
assert "and keeps the new one for the next attach" grep -qx "claude_id=${other}" "${sessions}/${s}/session"
unrule
run "${wb}" session attach "${s}"
check "which then resumes it" 0 calls "workbench-claude-s-${s} claude --resume ${other}"
check "the one it ends in is checked the same way" 0 calls "done sh ${other}"
rule "exec workbench-claude-s-${s} cat /tmp/airlock-conversation" "echo 'not an id'"
run "${wb}" session attach "${s}"
assert "anything but a conversation id is ignored" grep -qx "claude_id=${other}" "${sessions}/${s}/session"
unrule
middle=9e8d7c6b-5a49-4382-a1b0-c9d8e7f6a5b4
last=1f2e3d4c-5b6a-4798-8a9b-0c1d2e3f4a5b
rule "exec workbench-claude-s-${s} cat /tmp/airlock-conversation" "printf '%s\n' ${other} ${middle} ${last}"
run "${wb}" session attach "${s}"
check "every conversation it passed through is checked" 0 calls "done sh ${middle}"
assert "and the last one is kept" grep -qx "claude_id=${last}" "${sessions}/${s}/session"
unrule

# A conversation resumed by id in a new session (make claude resume=ID).
run "${wb}" session start claude --resume
check "--resume needs an id" 1 err "workbench: session start: --resume needs a conversation id"
run "${wb}" session start claude --resume=
check "an empty one is refused, not taken for none" 1 err "workbench: session start: --resume needs a conversation id"
run "${wb}" session start claude --resume ''
check "in either form" 1 err "workbench: session start: --resume needs a conversation id"
run "${wb}" session start codex --resume "${other}"
check "only Claude Code resumes one by id" 1 err "workbench: only Claude Code resumes a conversation by id"
run "${wb}" session start claude --resume 'x; id'
check "anything but a UUID is refused" 1 err "workbench: x; id is not a conversation id (a UUID, as claude --resume prints it)"
missing=2a7f3c19-8e4d-4b6a-b5c2-9d1e0f3a7c58
run "${wb}" session start claude --resume "${missing}"
check "so is one not in this workspace's history" 1 err \
  "workbench: no conversation ${missing} in the history of ${app}; resume it from the folder it was started in"
slug="$(printf '%s' "${app}" | tr -c 'A-Za-z0-9' -)"
mkdir -p "${HOME}/.local/share/workbench/claude/projects/-elsewhere"
printf '{"cwd":"/elsewhere"}\n' >"${HOME}/.local/share/workbench/claude/projects/-elsewhere/${other}.jsonl"
run "${wb}" session start claude --resume "${other}"
check "one from another project's history is refused too" 1 err "workbench: no conversation ${other} in the history of ${app}"
mkdir -p "${HOME}/.local/share/workbench/claude/projects/${slug}-x"
printf '{"cwd":"/elsewhere"}\n' >"${HOME}/.local/share/workbench/claude/projects/${slug}-x/${other}.jsonl"
run "${wb}" session start claude --resume "${other}"
check "even when its folder's name starts like this one's" 1 err "workbench: no conversation ${other} in the history of ${app}"
mkdir -p "${HOME}/.local/share/workbench/claude/projects/${slug}"
# It started here and then went elsewhere: where it started is what counts.
printf '{"cwd":"%s"}\n{"cwd":"/elsewhere"}\n' "${app}" >"${HOME}/.local/share/workbench/claude/projects/${slug}/${other}.jsonl"
run "${wb}" session start claude --resume "${other}"
r="$(session_name)"
check "a new session resumes it, wherever it went after it started" 0 calls "workbench-claude-s-${r} claude --resume ${other}"
assert "and keeps it as its own" grep -qx "claude_id=${other}" "${sessions}/${r}/session"
mkdir -p "${HOME}/host-claude/projects/$(printf '%s' "${app}" | tr -c 'A-Za-z0-9' -)"
printf '{"cwd":"%s"}\n' "${app}" >"${HOME}/host-claude/projects/$(printf '%s' "${app}" | tr -c 'A-Za-z0-9' -)/${missing}.jsonl"
mkdir -p "${HOME}/host-claude/projects/${slug}-left-out"
printf '{"cwd":"/elsewhere"}\n' >"${HOME}/host-claude/projects/${slug}-left-out/x.jsonl"
# Links left out for where they lead: out of projects, to a path with a
# colon, to nothing.
mkdir -p "${HOME}/outside" "${HOME}/host-claude/projects/with:colon"
ln -s "${HOME}/outside" "${HOME}/host-claude/projects/${slug}-out"
ln -s "${HOME}/host-claude/projects/with:colon" "${HOME}/host-claude/projects/${slug}-colon"
ln -s "${HOME}/host-claude/projects/gone" "${HOME}/host-claude/projects/${slug}-gone"
export WORKBENCH_HISTORY="claude=${HOME}/host-claude"
run "${wb}" session start claude --resume="${missing}"
check "one in the host history it shares too" 0 calls "claude --resume ${missing}"
assert "a left out folder is reported by the start alone, not the lookup too" \
  test "$(grep -c "not sharing ${HOME}/host-claude/projects/${slug}-left-out" "${__scratch}/err")" -eq 1
for f in out colon gone; do
  assert "so is a link left out for where it leads (${f})" \
    test "$(grep -c "not sharing ${HOME}/host-claude/projects/${slug}-${f}:" "${__scratch}/err")" -eq 1
done
rm "${HOME}/host-claude/projects/${slug}-out" "${HOME}/host-claude/projects/${slug}-colon" "${HOME}/host-claude/projects/${slug}-gone"
run "${wb}" session start claude --resume="${other}"
check "not one only in a workbench folder the host's is mounted over" 1 err "workbench: no conversation ${other} in the history of ${app}"
unset WORKBENCH_HISTORY

# Levels (docs/MODES.md).
run "${wb}" session start claude --level
check "--level needs a level" 1 err "workbench: session start: --level needs one of hardened supervised unattended"
run "${wb}" session start claude --level lenient
check "an unknown level is refused" 1 err "workbench: session start: no level 'lenient'; one of hardened supervised unattended (docs/MODES.md)"
run "${wb}" session start codex --level supervised
check "Codex runs hardened" 1 err "workbench: only Claude Code has the supervised level so far; Codex runs hardened (docs/MODES.md)"
run "${wb}" session start claude --hours
check "--hours needs hours" 1 err "workbench: session start: --hours needs a number of hours"
run "${wb}" session start claude --hours 12
check "hours are for an unattended session" 1 err "workbench: session start: --hours is for an unattended session"
run "${wb}" session start claude --level unattended --hours 72
check "two days at most" 1 err "workbench: session start: --hours is a whole number from 1 to 48, not '72'"

run "${wb}" session start claude --level supervised
check "a level needs the workbench image" 1 err "workbench: cannot read the image localhost/airlock-workbench-claude:local"
image localhost/airlock-workbench-claude:local sha256:wb
rule 'run --rm --network none --entrypoint cat *' 'exit 1'
run "${wb}" session start claude --level supervised
check "and the level in it" 1 err "workbench: the image localhost/airlock-workbench-claude:local has no supervised level; make workbench-pull, or workbench-build"
unrule
levels="${HOME}/.local/share/workbench/levels/wb"
rule 'run --rm --network none --entrypoint cat *' 'echo "{\"level\": true}"'
run "${wb}" session start claude --level supervised
a="$(session_name)"
check "a supervised session says so" 0 out "workbench: session ${a} (claude, ${app}, supervised)"
assert "and records it" grep -qx "level=supervised" "${sessions}/${a}/session"
check "its drop-in is copied out of the image" 0 calls \
  "podman run --rm --network none --entrypoint cat localhost/airlock-workbench-claude:local /usr/local/share/workbench/levels/supervised/50-agent-policy.json"
assert "kept beside the others of that image" grep -q level "${levels}/supervised/50-agent-policy.json"
check "and mounted over the image's own, read only, labelled for every session to share" 0 calls \
  "-v ${levels}/supervised/50-agent-policy.json:/etc/claude-code/managed-settings.d/50-agent-policy.json:ro,z -v ${levels}/supervised/guard-allow.json:/usr/local/libexec/agent-policy/guard-allow.json:ro,z"
check "the workbench knows its level" 0 calls "-e AGENT_POLICY_MODE=supervised"
check "supervised runs in auto mode" 0 calls "--permission-mode auto"
run "${wb}" session attach "${a}"
check "attach keeps the level" 0 calls "-v ${levels}/supervised/50-agent-policy.json:"
# A record from assisted, which supervised replaced, runs hardened.
sed -i 's/^level=supervised$/level=assisted/' "${sessions}/${a}/session"
rule 'ps --filter label=workbench.session *' "printf '%s\n' ${a}"
run "${wb}" restart-broker
check "restart-broker names a running one, whose gh it stops" 0 err \
  "workbench: session ${a} runs at a level the broker no longer serves, so its gh stops; stop it and attach it again, as hardened (docs/MODES.md)"
unrule
container "workbench-claude-s-${a}" running "workbench.session=${a}"
run "${wb}" session attach "${a}"
check "its workbench still running is not resumed" 1 err \
  "workbench: session ${a} runs at the assisted level, which supervised replaced; stop it (host/workbench session stop ${a}) and attach it again, as hardened"
gone "workbench-claude-s-${a}"
run "${wb}" session attach "${a}"
check "a stopped one attaches hardened" 0 calls "-e AGENT_POLICY_MODE=hardened"
refute "with no level's drop-in" "${levels}/supervised/50-agent-policy.json:"
assert "and its record says so" grep -qx "level=hardened" "${sessions}/${a}/session"
rule 'ps --filter label=workbench.session *' "printf '%s\n' ${a}"
run "${wb}" restart-broker
check "restart-broker restarts it" 0 out "workbench: gh broker restarted"
assert "so restart-broker no longer names it" sh -c '! grep -q "no longer serves" "$1"' _ "${__scratch}/err"
sed -i 's/^level=hardened$/level=supervised/' "${sessions}/${a}/session"
run "${wb}" restart-broker
check "and again" 0 out "workbench: gh broker restarted"
assert "but not one at a level it serves" sh -c '! grep -q "no longer serves" "$1"' _ "${__scratch}/err"
unrule
refute "copied once per image" "--entrypoint cat localhost"
unrule

# Unattended: hours the key is unlocked for, auto mode, and nothing that
# ends the session but the agent. timeout is stubbed, so a call to it is
# logged (and fails) and the refutes below would see one.
stub timeout 'exit 125'
# expire: every unattended session so far past its end, so the next unlock
# lasts only as long as it asks for.
expire() { sed -i 's/^ends=.*/ends=0/' "${sessions}"/*/session; }
# hours_of: the hours the session the last run started was given.
hours_of() { sed -n 's/^hours=//p' "${sessions}/$(session_name)/session"; }
run "${wb}" session start claude --level unattended --hours 24
u="$(session_name)"
check "an unattended session says how long its key lasts" 0 out "workbench: session ${u} (claude, ${app}, unattended, key for 24h)"
check "it gets the gh broker's unattended socket" 0 calls \
  "-v ${XDG_RUNTIME_DIR}/workbench-gh/unattended:/run/gh-broker -v"
refute "and not the hardened one" "-v ${XDG_RUNTIME_DIR}/workbench/gh:/run/gh-broker -v"
assert "and records it" grep -qx "hours=24" "${sessions}/${u}/session"
check "the key is unlocked for as long, in seconds" 0 calls "ssh-add -t 86400 /key/id"
assert "and the record says when it runs out" grep -qE '^ends=[0-9]+$' "${sessions}/${u}/session"
check "Claude Code runs in auto mode" 0 calls "claude --session-id"
check "never with permission checks bypassed" 0 calls "--permission-mode auto"
check "and nothing but its own exit ends it" 0 calls \
  "podman exec -it -e TERM -e COLORTERM -w ${app} workbench-claude-s-${u} claude"
refute "no time limit on the session" "timeout"
run "${wb}" session attach "${u}"
refute "attach puts none on it either" "timeout"
export WORKBENCH_VOICE=1
run "${wb}" session attach "${u}"
check "with voice too, someone may still be there" 0 calls "pactl load-module module-pipe-sink"
check "the voice session runs the agent itself" 0 calls \
  "podman exec -it -e TERM -e COLORTERM -e WORKBENCH_VOICE_MIC=/run/workbench-voice/mic-"
refute "with no time limit" "timeout"
check "and when it exits, the microphone pipe is unloaded" 0 calls "pactl unload-module 101"
unset WORKBENCH_VOICE
rm "${__scratch}/bin/timeout"
stub stty
export WORKBENCH_TTY=1
run "${wb}" session attach "${u}"
check "the terminal is put back after the agent, whatever ended it" 0 calls "stty sane"
check "every reporting mode the agent may have left on, off" 0 out $'\e[?1003l\e[?1006l\e[?1004l\e[?2004l'
unset WORKBENCH_TTY
rm "${__scratch}/bin/stty"
run "${wb}" session attach "${u}"
refute "not when it is no terminal" "stty"
# A hangup while the agent runs: its terminal went away. The agent runs
# until the hangup has been sent, as a closing terminal ends it too.
# shellcheck disable=SC2016 # expanded by the podman stub
rule '*exec -it -e TERM*' 'touch "${PODMAN_STATE}/agent-up"; for _ in $(seq 1 400); do [ -e "${PODMAN_STATE}/hung-up" ] && exit 0; "${REAL_SLEEP}" 0.05; done; exit 1'
: >"${STUB_LOG}"
bash "${__repo}/${wb}" session attach "${u}" >"${__scratch}/out" 2>"${__scratch}/err" &
hup=$!
# Slower under kcov, so a while.
for _ in $(seq 1 400); do
  [ -e "${PODMAN_STATE}/agent-up" ] && break
  "${REAL_SLEEP}" 0.05
done
kill -HUP "${hup}"
touch "${PODMAN_STATE}/hung-up"
__status=0
wait "${hup}" || __status=$?
check "a hangup stops the session, exiting 129" 129 calls "podman ps -a --filter label=workbench.session=${u} --format {{.Names}}"
check "its engine too" 129 calls "podman rm -f -t 5 l2-engine-s-${u}"
unrule
rm -f "${PODMAN_STATE}/agent-up" "${PODMAN_STATE}/hung-up"
expire
rule 'exec -it -e SSH_AUTH_SOCK=/sock/agent.sock devcontainer-ssh-agent ssh-add *' 'exit 1'
run "${wb}" session start claude --level unattended --hours 8
check "a key that was not unlocked starts nothing" 1 err \
  "workbench: the ssh key was not unlocked, so an unattended session could not push; nothing was started"
refute "no agent runs" "claude --session-id"
unrule
expire
run "${wb}" session start claude --level unattended
check "with no terminal for the menu, 12 hours" 0 calls "ssh-add -t 43200 /key/id"
expire
export WORKBENCH_MENU=1
run "${wb}" session start claude --level unattended <<<$'\e[C\e[C\e[C\e[X'
check "the menu: right arrows, past the end, then Enter" 0 calls "ssh-add -t 172800 /key/id"
check "drawn on standard error" 0 err "unlock the key for (arrows, Enter):"
run "${wb}" session start claude --level unattended <<<$'\e[D\e[Dq'
assert "left arrows stop at the first" test "$(hours_of)" = 8
assert "and an eight hour session leaves the key for the 48 hour one still running" \
  grep -qE 'ssh-add -t 17[0-9]{4} /key/id' "${STUB_LOG}"
expire
run "${wb}" session start claude --level unattended </dev/null
assert "and no input keeps the default" test "$(hours_of)" = 12
unset WORKBENCH_MENU

# shell and stop
run "${wb}" session shell
check "shell needs a session" 1 err "workbench: which session? host/workbench session shell NAME"
container "workbench-claude-s-${s}" running "workbench.session=${s}"
run "${wb}" session shell "${s}"
check "a shell in a running session" 0 calls "podman exec -it -e TERM -e COLORTERM -w ${app} workbench-claude-s-${s} bash"
run "${wb}" session stop
check "stop needs a session" 1 err "workbench: which session? host/workbench session stop NAME"
run "${wb}" session stop "${s}"
check "stop takes it down" 0 out "workbench: session ${s} stopped"
check "its containers" 0 calls "podman ps -a --filter label=workbench.session=${s}"
run "${wb}" session shell "${s}"
check "no shell in a stopped one" 1 err "workbench: session ${s} is not running; make attach-${s}"

# codex, with voice on: only Claude Code gets a microphone or an id.
export WORKBENCH_VOICE=1
rule 'exec -it * codex' 'exit 3'
run "${wb}" session start codex
c="$(session_name)"
unrule
check "codex runs codex" 3 calls "podman exec -it -e TERM -e COLORTERM -w ${app} workbench-codex-s-${c} codex"
check "the session ends with the agent's status, taken down all the same" 3 out \
  "workbench: session ${c} stopped; make attach-${c} resumes it"
refute "with no conversation id" "codex --session-id"
refute "and no voice" "pactl"

run "${wb}" session start claude
v="$(session_name)"
check "Claude Code with voice runs through the voice session" 0 calls \
  "-e WORKBENCH_VOICE_MIC=/run/workbench-voice/mic-"
check "still with its conversation id" 0 calls "workbench-claude-s-${v} claude --session-id"
unset WORKBENCH_VOICE

# list and prune
run "${wb}" session names
check "names lists the sessions" 0 out "${s}"
run "${wb}" session names --recent
check "--recent, those used lately" 0 out "${s}"
touch -d '10 days ago' "${sessions}/${s}/session"
run "${wb}" session names --recent
refute "not one left for longer" "${s}"
assert "so it is not listed" sh -c "! grep -qx '${s}' '${__scratch}/out'"
WORKBENCH_RECENT_DAYS=30 run "${wb}" session names --recent
check "WORKBENCH_RECENT_DAYS widens it" 0 out "${s}"
WORKBENCH_RECENT_DAYS=soon run "${wb}" session names --recent
check "in whole days" 1 err "workbench: WORKBENCH_RECENT_DAYS is 'soon'; use a whole number of days"
rule 'ps --filter label=workbench.session *' "printf '%s\n' ${s} ghost ''"
run "${wb}" session names --running
check "--running, those whose workbench runs" 0 out "${s}"
assert "only sessions with a record" sh -c "! grep -qx ghost '${__scratch}/out'"
unrule
run "${wb}" session names --all
check "nothing else" 1 err "workbench: host/workbench session names [--running|--recent]"
run "${wb}" session names --recent --running
check "and one filter at a time" 1 err "workbench: host/workbench session names [--running|--recent]"
# Using an old session makes it recent again: a run of it, or a shell beside
# its running agent.
run "${wb}" session attach "${s}"
run "${wb}" session names --recent
check "a run of an old session makes it recent" 0 out "${s}"
touch -d '10 days ago' "${sessions}/${s}/session"
container "workbench-claude-s-${s}" running "workbench.session=${s}"
run "${wb}" session attach "${s}"
check "a shell beside its running agent" 0 calls "podman exec -it -e TERM -e COLORTERM -w ${app} workbench-claude-s-${s} bash"
run "${wb}" session names --recent
check "does too" 0 out "${s}"
gone "workbench-claude-s-${s}"
run "${wb}" session list
check "list says each session's agent and state" 0 out "${s}"
assert "with a header" grep -qE '^SESSION +AGENT +STATE +WORKSPACE$' "${__scratch}/out"
assert "stopped" grep -qE "^${s} +claude +stopped +${app}$" "${__scratch}/out"
refute "a session with no clone lists none" "branch --show-current"

clone "${app}/.claude/worktrees/${s}"
git_s="${app}/.claude/worktrees/${s}/.git"
echo feat/x >"${git_s}/branch"
echo " M a" >"${git_s}/changes"
echo "abc one" >"${git_s}/ahead"
container "workbench-codex-s-${c}" running "workbench.session=${c}"
run "${wb}" session ls
assert "a running one" grep -qE "^${c} +codex +running +${app}$" "${__scratch}/out"
check "and each clone it made, with what is only there" 0 out \
  "    app: feat/x (uncommitted changes, commits not pushed)"
rm "${git_s}/changes"
run "${wb}" session list
check "only what is only there" 0 out "    app: feat/x (commits not pushed)"
rm "${git_s}/branch"
run "${wb}" session list
check "a clone on no branch says so, before the reason" 0 out "    app: no branch (commits not pushed)"
rm "${git_s}/ahead"
run "${wb}" session list
assert "a clean clone on no branch says nothing more" grep -qx "    app: no branch" "${__scratch}/out"

echo " M a" >"${git_s}/changes"
run "${wb}" session prune "${c}"
check "prune leaves a running session" 0 out "workbench: ${c} is running; stop it first (make stop-${c})"
run "${wb}" session prune
check "and a clone with something only there" 0 out \
  "workbench: keeping ${s}: app has uncommitted changes (${app}/.claude/worktrees/${s})"
assert "kept" test -d "${app}/.claude/worktrees/${s}"
check "every other stopped session is pruned" 0 out "workbench: removed session ${v}"
rm "${git_s}/changes"
touch "${git_s}/status-fails"
run "${wb}" session prune "${s}"
check "a git status that fails is a reason to keep it" 0 out "keeping ${s}: app has git status failed"
rm "${git_s}/status-fails"
touch "${git_s}/log-fails"
run "${wb}" session prune "${s}"
check "so is a git log that fails" 0 out "keeping ${s}: app has git log failed"
rm "${git_s}/log-fails"
touch "${PODMAN_STATE}/vol/l2-engine-s-${s}"
run "${wb}" session prune "${s}"
check "a session with nothing only there is removed" 0 out "workbench: removed session ${s}"
check "its clones from inside the user namespace" 0 calls "podman unshare rm -rf ${app}/.claude/worktrees/${s}"
assert "gone" test ! -e "${app}/.claude/worktrees/${s}"
check "its engine's volume" 0 calls "podman volume rm l2-engine-s-${s}"
assert "and its record" test ! -e "${sessions}/${s}"
gone "workbench-codex-s-${c}"
run "${wb}" session prune
check "then the last" 0 out "workbench: removed session ${c}"
run "${wb}" session prune
check "and then there is nothing to prune" 0 out "workbench: nothing to prune"
run "${wb}" session list
assert "nor anything to list" test "$(wc -l <"${__scratch}/out")" -eq 1

# A group: each of its clones read only with the session's folder, a
# worktree only one its git directory.
org="${WORKBENCH_ROOT}/org"
clone "${org}/one"
clone "${org}/two"
mkdir -p "${org}/two/.devcontainer"
touch "${org}/two/.devcontainer/workbench-worktree-only" "${org}/AGENTS.md"
mkdir -p "${org}/.claude/agents" "${org}/.claude/.cc-writes" "${org}/.claude/worktrees"
touch "${org}/.claude/settings.json" "${org}/.claude/.hidden"
run "${wb}" session start claude "${org}"
g="$(session_name)"
check "a group session" 0 out "workbench: session ${g} (claude, ${org})"
check "backed by a folder kept with the session" 0 calls "-v ${sessions}/${g}/root:${org}:Z"
check "each clone read only, with the session's folder" 0 calls \
  "-v ${org}/one:${org}/one:ro,Z -v ${org}/one/.claude/worktrees/${g}:${org}/one/.claude/worktrees/${g}:Z"
check "a worktree only clone's git directory too, and only that folder" 0 calls \
  "-v ${org}/two/.git:${org}/two/.git:ro,Z -v ${org}/two/.claude/worktrees/${g}:${org}/two/.claude/worktrees/${g}:Z -e GIT_CONFIG_KEY_0=safe.directory"
check "the folder's own agent files, read only" 0 calls "-v ${org}/AGENTS.md:${org}/AGENTS.md:ro,Z"
# Its .claude: a folder of the session's state, so Claude Code's sandbox can
# make its placeholders there, with each real entry mounted in read only.
assert "the folder's .claude is kept with the session" test -d "${sessions}/${g}/root/.claude"
check "each entry of the real .claude, read only" 0 calls \
  "-v ${org}/.claude/agents:${org}/.claude/agents:ro,Z"
check "dotfiles too" 0 calls "-v ${org}/.claude/.hidden:${org}/.claude/.hidden:ro,Z"
check "and files" 0 calls "-v ${org}/.claude/settings.json:${org}/.claude/settings.json:ro,Z"
assert "never the real folder whole" sh -c "! grep -q -- '-v ${org}/.claude:' '${STUB_LOG}'"
assert "nor its write scratch folder, which each session keeps" sh -c "! grep -q -- '.claude/.cc-writes:' '${STUB_LOG}'"
assert "nor worktrees" sh -c "! grep -q -- '-v ${org}/.claude/worktrees:' '${STUB_LOG}'"
clone "${org}/two/.claude/worktrees/${g}"
echo main >"${org}/two/.claude/worktrees/${g}/.git/branch"
run "${wb}" session list
check "list goes through every clone of the group" 0 out "    two: main"
run "${wb}" session prune
check "and so does prune" 0 calls "podman unshare rm -rf ${org}/two/.claude/worktrees/${g}"
assert "the other clone's folder too" test ! -e "${org}/one/.claude/worktrees/${g}"

# Every name taken.
for a in amber brave calm clever dusty eager fancy gentle happy jolly keen lively lucky merry mighty noble plucky quick quiet rapid shiny silent sleepy snowy sturdy sunny swift tidy witty zesty; do
  for b in badger beaver bison crane falcon ferret finch gecko heron ibis koala lemur lynx marten moose newt otter panda puffin quail raven robin seal stoat swan tapir toucan walrus wombat yak; do
    mkdir -p "${sessions}/${a}-${b}"
  done
done
run "${wb}" session start claude
check "a new session needs a free name" 1 err "workbench: no free session name; host/workbench session prune"

finish
