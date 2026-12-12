#!/usr/bin/env bash
#
# host/workbench up: which folder is the workspace, and what of it the
# workbenches and the engine mount: a clone, a worktree, a clone developed
# from worktrees only, a folder of clones (a group), and the session
# history shared with the host.
# shellcheck source=tests/workbench/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

touch "${PODMAN_STATE}/secret/gh-devcontainer"
export WORKBENCH_GH_OWNERS=acme WORKBENCH_AGENTS=claude WORKBENCH_MIRROR=0
src="${WORKBENCH_ROOT}"
# up_in DIR [WORKSPACE]: up from DIR, with no workbench or engine running.
up_in() {
  gone workbench-claude-app workbench-codex-app l2-engine-app
  cd "${1}"
  run "${wb}" up ${2:+"${2}"}
  cd "${src}"
}

app="${src}/app"
clone "${app}"
mkdir -p "${app}/sub"
up_in "${app}/sub"
check "the clone you are in, from a folder in it" 0 out "workbench: up for ${app} "
check "is mounted at its own path" 0 calls "-v ${app}:${app}:Z -v ${XDG_RUNTIME_DIR}/workbench/app:/run/l2-engine:Z"
refute "with no mirror, nothing joins it" "mirror-gate"
check "and no gate in the proxy settings" 0 calls \
  "-e HTTPS_PROXY=http://10.203.1.2:8888 -e HTTP_PROXY=http://10.203.1.2:8888 -e NO_PROXY=localhost,127.0.0.1 -e https_proxy"

wt="$(worktree "${app}" fix)"
up_in "${wt}"
check "a worktree's workspace is its main clone" 0 out "workbench: up for ${app} "

up_in "${src}" "${wt}"
check "a worktree named is its own workspace" 0 out "workbench: up for ${wt} (L2 engine l2-engine-app-fix)"
check "with its clone's git directory mounted too" 0 calls "-v ${wt}:${wt}:Z -v ${app}/.git:${app}/.git:Z"

mkdir -p "${app}/.devcontainer"
touch "${app}/.devcontainer/workbench-worktree-only"
up_in "${wt}"
check "a clone marked worktree only: the worktree you are in" 0 out "workbench: up for ${wt} "
up_in "${app}"
check "never its main clone" 1 err \
  "workbench: ${app} is developed from worktrees only (.devcontainer/workbench-worktree-only): its main clone holds data other containers use. Run this from a worktree, git -C ${app} worktree add .claude/worktrees/<name>"
refute "and nothing starts" "podman run"
up_in "${wt}" "${app}"
check "nor when it is named, even from a worktree" 1 err "workbench: ${app} is developed from worktrees only"
rm "${app}/.devcontainer/workbench-worktree-only"
mkdir -p "${wt}/.devcontainer"
touch "${wt}/.devcontainer/workbench-worktree-only"
up_in "${wt}"
check "the marker in the worktree you are in counts too" 0 out "workbench: up for ${wt} "
rm "${wt}/.devcontainer/workbench-worktree-only"
on_remote "${app}" origin/main .devcontainer/workbench-worktree-only
up_in "${wt}"
check "and on the remote's default branch, not pulled yet" 0 out "workbench: up for ${wt} "
rm -r "${app}/.git/remote-tree"

plain="${src}/notes"
mkdir -p "${plain}"
up_in "${plain}"
check "a folder outside git is its own workspace" 0 out "workbench: up for ${plain} "
refute "with no git directory to add" "-v ${plain}/.git"

up_in "${src}" "${__scratch}"
check "a workspace outside WORKBENCH_ROOT is refused" 1 err \
  "workbench: ${__scratch} is not under WORKBENCH_ROOT (${src}); the gh broker could not see it"

# A group: a folder of clones, not itself in git.
org="${src}/org"
clone "${org}/one"
clone "${org}/two"
mkdir -p "${org}/two/.devcontainer" "${org}/data" "${org}/.claude"
touch "${org}/two/.devcontainer/workbench-worktree-only" "${org}/AGENTS.md"
worktree "${org}/two" t1 >/dev/null
state="${HOME}/.local/share/workbench/groups/org-$(printf '%s' "${org}" | sha256sum | cut -c1-12)"
gone workbench-claude-org l2-engine-org
up_in "${org}"
check "a folder of clones is a group workspace" 0 out "workbench: up for ${org} (L2 engine l2-engine-org)"
check "backed by a folder kept with the state" 0 calls "-v ${state}/root:${org}:Z"
check "each clone mounted on its own" 0 calls "-v ${org}/one:${org}/one:Z"
check "a worktree only clone brings its git directory and worktrees" 0 calls \
  "-v ${org}/two/.git:${org}/two/.git:Z -v ${org}/two/.claude/worktrees:${org}/two/.claude/worktrees:Z -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=${org}/two"
check "said safe to git" 0 calls "-e GIT_CONFIG_COUNT=1"
check "and the folder's own agent files" 0 calls "-v ${org}/AGENTS.md:${org}/AGENTS.md:Z -v ${org}/.claude:${org}/.claude:Z"
check "an empty server list stands in for .mcp.json" 0 calls "-v ${state}/.mcp.json:${org}/.mcp.json:ro,Z"
assert "kept with the state" grep -qx '{"mcpServers":{}}' "${state}/.mcp.json"
refute "the other folders are never mounted" "-v ${org}/data"
refute "nor the worktree only clone whole" "-v ${org}/two:${org}/two:Z"
echo '{"mcpServers":{"x":{}}}' >"${org}/.mcp.json"
gone workbench-claude-org l2-engine-org
up_in "${org}"
check "the folder's own .mcp.json, read only" 0 calls "-v ${org}/.mcp.json:${org}/.mcp.json:ro,Z"
rm -r "${org}/two/.devcontainer" "${org}/.mcp.json"
gone workbench-claude-org l2-engine-org
up_in "${org}"
refute "with no worktree only clone, no git settings" "GIT_CONFIG_COUNT"

mkdir -p "${src}/empty/folder"
up_in "${src}/empty"
check "a folder with no clones is a plain workspace" 0 calls "-v ${src}/empty:${src}/empty:Z"

# Session history shared with the host.
hist="${HOME}/host-claude/projects"
slug="$(printf '%s' "${app}" | tr -c 'A-Za-z0-9' -)"
export WORKBENCH_HISTORY="codex=/nowhere claude=~/host-claude"
up_in "${app}"
check "WORKBENCH_HISTORY needs the host folder" 1 err "workbench: WORKBENCH_HISTORY: no ${hist}"
mkdir -p "${hist}/${slug}-sub" "${hist}/${slug}-other" "${hist}/${slug}-new" "${hist}/unrelated"
echo "{\"cwd\":\"${app}/sub\"}" >"${hist}/${slug}-sub/a.jsonl"
# Named like a folder under the workspace, but its session started in the
# sibling /…/app-other (here ${app}/../other, normalized first).
printf '%s\n' "{\"cwd\":\"${app}/../other\"}" "{\"cwd\":\"${app}\"}" >"${hist}/${slug}-other/b.jsonl"
# A folder whose name is not the one its session's start directory gives,
# but whose session started under the workspace: shared. Claude Code names
# folders per character and shortens long ones, so no name is computed here.
mkdir -p "${hist}/${slug}-renamed"
echo "{\"cwd\":\"${app}/sub\"}" >"${hist}/${slug}-renamed/f.jsonl"
up_in "${app}"
check "a folder named unlike its start directory is shared when that is in the workspace" 0 calls \
  "-v ${hist}/${slug}-renamed:/home/dev/.claude/projects/${slug}-renamed:Z"
assert "the workspace's own folder is made" test -d "${hist}/${slug}"
check "and mounted, with no transcripts yet" 0 calls "-v ${hist}/${slug}:/home/dev/.claude/projects/${slug}:Z"
check "a folder whose sessions all ran under the workspace" 0 calls \
  "-v ${hist}/${slug}-sub:/home/dev/.claude/projects/${slug}-sub:Z"
refute "not one whose session started outside the workspace, whatever came after" "${slug}-other"
check "and says why" 0 err \
  "workbench: WORKBENCH_HISTORY: not sharing ${hist}/${slug}-other: a session in it started in ${app}/../other"
refute "nor one with no transcripts that is not the workspace's" "${slug}-new"
refute "nor anything else" "unrelated"
assert "each mount point is made as the user, first" test -d "${HOME}/.local/share/workbench/claude/projects/${slug}-sub"
# Where a session went after it started does not matter: its folder is
# still the one it started in.
mkdir -p "${hist}/${slug}-moved" "${hist}/${slug}-outside"
printf '%s\n' "{\"cwd\":\"${app}/moved\"}" "{\"cwd\":\"/elsewhere\"}" >"${hist}/${slug}-moved/c.jsonl"
echo "{\"cwd\":\"${app}/../outside\"}" >"${hist}/${slug}-outside/d.jsonl"
up_in "${app}"
check "a session that later left the workspace is still shared" 0 calls \
  "-v ${hist}/${slug}-moved:/home/dev/.claude/projects/${slug}-moved:Z"
refute "one that started outside it is not" "${slug}-outside:"
check "and says so" 0 err "a session in it started in ${app}/../outside"
WORKBENCH_AGENTS=codex up_in "${app}"
refute "codex shares no history" "/home/dev/.claude/projects"

# A copy of a repository whose own history folder the host user made a
# link to the original's: shared, though its sessions started elsewhere. A
# link under a suffix of the copy's name still has to pass the check.
orig="${src}/orig"
copy="${src}/copy"
# up_fresh DIR: up_in, with neither workbench of this part running.
up_fresh() {
  gone workbench-claude-orig l2-engine-orig workbench-claude-copy l2-engine-copy
  up_in "${1}"
}
clone "${orig}"
clone "${copy}"
orig_slug="$(printf '%s' "${orig}" | tr -c 'A-Za-z0-9' -)"
copy_slug="$(printf '%s' "${copy}" | tr -c 'A-Za-z0-9' -)"
mkdir -p "${hist}/${orig_slug}" "${hist}/stray"
echo "{\"cwd\":\"${orig}\"}" >"${hist}/${orig_slug}/g.jsonl"
echo "{\"cwd\":\"${src}/stray\"}" >"${hist}/stray/h.jsonl"
ln -s "${hist}/${orig_slug}" "${hist}/${copy_slug}"
ln -s "${hist}/stray" "${hist}/${copy_slug}-stray"
up_fresh "${copy}"
check "the workspace's own folder as a host link is shared, wherever its sessions started" 0 calls \
  "-v ${hist}/${orig_slug}:/home/dev/.claude/projects/${copy_slug}:Z"
assert "and stays a link" test -L "${hist}/${copy_slug}"
refute "a link under another name is held to the check" "${copy_slug}-stray:"
check "and says why" 0 err "workbench: WORKBENCH_HISTORY: not sharing ${hist}/${copy_slug}-stray: a session in it started in ${src}/stray"
# The copy's sessions land in the original's folder with the copy's path.
echo "{\"cwd\":\"${copy}\"}" >"${hist}/${orig_slug}/i.jsonl"
up_fresh "${orig}"
check "the original still shares its folder once the copy has used it" 0 calls \
  "-v ${hist}/${orig_slug}:/home/dev/.claude/projects/${orig_slug}:Z"
# A session from a path whose folder is not a link to it still refuses it.
echo "{\"cwd\":\"${src}/stray\"}" >"${hist}/${orig_slug}/j.jsonl"
up_fresh "${orig}"
refute "but not with a session from a path that does not link to it" "/home/dev/.claude/projects/${orig_slug}:"
check "and says why" 0 err "workbench: WORKBENCH_HISTORY: not sharing ${hist}/${orig_slug}: a session in it started in ${src}/stray"
rm "${hist}/${orig_slug}/j.jsonl"
# A link under a suffix does not vouch for itself: its sessions, started in
# the path its own name gives, are not the workspace's because of it.
mkdir -p "${hist}/archive" "${src}/archive"
echo "{\"cwd\":\"${orig}-x\"}" >"${hist}/archive/k.jsonl"
echo "{\"cwd\":\"${orig}-y\"}" >"${src}/archive/l.jsonl"
ln -s "${hist}/archive" "${hist}/${orig_slug}-x"
ln -s "${src}/archive" "${hist}/${orig_slug}-y"
up_fresh "${orig}"
refute "a suffixed link does not vouch for itself" "${orig_slug}-x:"
check "and says why" 0 err "workbench: WORKBENCH_HISTORY: not sharing ${hist}/${orig_slug}-x: a session in it started in ${orig}-x"
refute "nor is a suffixed link out of the projects folder mounted" "${src}/archive:"
check "and says why" 0 err "workbench: WORKBENCH_HISTORY: not sharing ${hist}/${orig_slug}-y: it links outside ${hist}"
touch "${src}/a-file"
ln -s "${src}/a-file" "${hist}/${orig_slug}-z"
up_fresh "${orig}"
check "a link to a file is named, not skipped quietly" 0 err "workbench: WORKBENCH_HISTORY: not sharing ${hist}/${orig_slug}-z: it links to no folder"
rm "${hist}/${orig_slug}-x" "${hist}/${orig_slug}-y" "${hist}/${orig_slug}-z"
# The copy rule is the original's own folder's alone: a folder under a
# suffix that a third path links to is still held to the check.
mkdir -p "${hist}/${orig_slug}-backup"
echo "{\"cwd\":\"${src}/private\"}" >"${hist}/${orig_slug}-backup/m.jsonl"
ln -s "${hist}/${orig_slug}-backup" "${hist}/$(printf '%s' "${src}/private" | tr -c 'A-Za-z0-9' -)"
up_fresh "${orig}"
refute "a suffixed folder another path links to is not shared" "${orig_slug}-backup:"
check "and says why" 0 err "workbench: WORKBENCH_HISTORY: not sharing ${hist}/${orig_slug}-backup: a session in it started in ${src}/private"
rm -r "${hist}/${orig_slug}-backup"
# podman -v splits on colons.
mkdir -p "${hist}/archive:2026"
rm "${hist}/${copy_slug}"
ln -s "${hist}/archive:2026" "${hist}/${copy_slug}"
up_fresh "${copy}"
refute "a target with a colon is not mounted" "archive:2026"
check "and says why" 0 err "holds a colon, which podman -v cannot take"
rm "${hist}/${copy_slug}"
ln -s "${hist}/${orig_slug}" "${hist}/${copy_slug}"
# A link out of the projects folder is refused: it would be mounted and
# relabelled whole.
rm "${hist}/${copy_slug}"
mkdir -p "${src}/elsewhere"
ln -s "${src}/elsewhere" "${hist}/${copy_slug}"
up_fresh "${copy}"
refute "a link out of the projects folder is not mounted" "${src}/elsewhere:"
check "and says why" 0 err "workbench: WORKBENCH_HISTORY: not sharing ${hist}/${copy_slug}: it links outside ${hist}"
rm "${hist}/${copy_slug}"
ln -s "${hist}/nowhere" "${hist}/${copy_slug}"
up_fresh "${copy}"
check "a link to nothing is not replaced, nor mounted" 0 out "workbench: up for ${copy} "
assert "it stays as the host user left it" test -L "${hist}/${copy_slug}"
refute "nothing mounted for it" "/home/dev/.claude/projects/${copy_slug}:"
check "and says so" 0 err "workbench: WORKBENCH_HISTORY: not sharing ${hist}/${copy_slug}: it links to no folder"
unset WORKBENCH_HISTORY

finish
