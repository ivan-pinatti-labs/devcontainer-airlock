# make targets for the workbench, for any repository's Makefile to include:
#
#   WORKBENCH_HOME ?= <path to a devcontainer-airlock clone>
#   -include $(WORKBENCH_HOME)/host/workbench.mk
#
# Each target calls host/workbench next to this file, for the repository
# `make` runs in (its main clone, so its worktrees are included). Every target
# is named for the workbench, so none collides with a repository's own
# (`up` and `down` are often taken). `make <Tab><Tab>` lists them.
#
# host/workbench on its own starts Claude Code with neither voice nor remote
# control. These targets are the daily ones: `claude` has voice (push to
# talk, the microphone routed only while space is held) and remote control,
# and `claude-plain` has neither. `make claude VOICE=0` turns voice off for one
# run, `REMOTE=0` remote control. `claude-remote` stays for old habits.
# Codex has no voice mode.
#
# checkmake reads only the first physical line of a .PHONY declaration, so
# this one stays on one line.
.PHONY: claude codex sessions prune claude-shell codex-shell claude-remote claude-plain claude-supervised claude-unattended unlock scrub scrub-check scrub-list scrub-rotated scrub-show workbench-help workbench-up workbench-down workbench-status workbench-build workbench-pull workbench-update workbench-update-all adb-broker-start adb-broker-restart adb-broker-stop

WORKBENCH := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))/workbench
VOICE ?= 1
REMOTE ?= 1
# `make claude resume=<id>` (or RESUME=) continues that Claude Code
# conversation in a new session: the id Claude Code prints when it exits.
# host/workbench checks it is one before anything starts.
resume ?=
RESUME ?= $(resume)
# Through the environment, so no quote in it can break the recipe's shell.
export RESUME
RESUME_ARG = $(if $(RESUME),--resume "$$RESUME")
# `make claude-unattended HOURS=24` skips its menu of how long the key stays
# unlocked; `make unlock HOURS=24` unlocks for that long instead of 12 hours
# (at most 48).
HOURS ?=
export HOURS
HOURS_ARG = $(if $(HOURS),--hours "$$HOURS")

# A repository's own `help` target lists these by depending on this one.
workbench-help:
	@printf '%s\n' \
		'Workbench:' \
		'  claude                      A new Claude Code session, here, with voice (hold space) and remote control (REMOTE=0: without).' \
		'                              resume=<id>: continue that conversation instead (any claude target).' \
		'  claude-remote               The same as claude, whatever REMOTE says.' \
		'  claude-plain                Claude Code with neither voice nor remote control.' \
		'  claude-supervised           Claude Code that asks only for a judgment, with you driving (docs/MODES.md).' \
		'  claude-unattended           Claude Code with nobody to ask, the ssh key unlocked 8 to 48 hours (a menu, or HOURS=).' \
		'  codex                       A new Codex session, here.' \
		'  sessions                    Every session: running or stopped, and its clones and branches.' \
		'  attach-<session>            Resume a running or recent session (shell-, stop- for running ones).' \
		'  session-attach S=<name>     Any session by name (session-shell, -stop, -prune the same way).' \
		'  prune                       Remove stopped sessions with nothing left only in them.' \
		'  claude-shell                A terminal in the Claude workbench.' \
		'  codex-shell                 A terminal in the Codex workbench.' \
		'  unlock                      Unlock the ssh key for git push, for 12 hours (HOURS= up to 48).' \
		'  scrub                       Find secrets the agents wrote into their history, redact them, list those not rotated.' \
		'  scrub-check                 A dry run: what scrub would redact or leave, changing nothing (ENTROPY=1: every random string).' \
		'                              Both take SCRUB_DIR=<folder>: only the conversations that ran there or below it.' \
		'  scrub-list                  The secrets not rotated yet, as a table (ALL=1: rotated too; FILES=1: where).' \
		'  scrub-rotated ID=<n>        Mark secret <n> of that list rotated (several: ID="3 5"; every one: ID=all).' \
		'  scrub-show ID=<n>           The text around secret <n> where it was, to tell what it was (several: ID="3 5").' \
		'  workbench-up                Start this repository workbenches and L2 engine, and the shared services.' \
		'  workbench-down              Stop them; the shared services too when nothing else uses them.' \
		'  workbench-status            What is running.' \
		'  workbench-build             Build every image locally.' \
		'  workbench-pull              Or pull the published images instead.' \
		'  workbench-update            Pull the airlock clone and its published images, then restart this repository workbenches (running sessions keep their image until restarted).' \
		'  workbench-update-all        The same, then restart every shared service (brokers, proxy, ssh-agent) left on an older image, sessions or not.' \
		'  adb-broker-start            Start the adb broker if it is not running (one running with other settings is replaced).' \
		'  adb-broker-restart          Restart it (after a rebuild, or plugging the device in again); offers to stop an adb server in the way.' \
		'  adb-broker-stop             Stop it, letting go of the device until the next start.'
	@$(foreach a,$(WORKBENCH_ACCOUNT_TARGETS),printf '  %-27s %s\n' 'claude-$(a), codex-$(a)' 'The same, logged in as $(a) (-shell, and claude-$(a)-remote, -plain, -supervised, -unattended).';)

# A variable of its own, never WORKBENCH_ACCOUNTS itself: make would export
# the usable names in its place, and the launcher would no longer see, and
# name, the others.
# One more set of targets per account in WORKBENCH_ACCOUNTS (claude-personal,
# codex-personal and their shells), so Tab lists them too.
WORKBENCH_ACCOUNT_TARGETS := $(shell $(WORKBENCH) accounts 2>/dev/null)
define workbench_account
.PHONY: claude-$(1) codex-$(1) claude-$(1)-shell codex-$(1)-shell claude-$(1)-remote claude-$(1)-plain claude-$(1)-supervised claude-$(1)-unattended
claude-$(1):
	@WORKBENCH_VOICE=$$(VOICE) $$(WORKBENCH) session start claude-$(1) $$(if $$(filter 1,$$(REMOTE)),--remote) $$(RESUME_ARG)
codex-$(1):
	@$$(WORKBENCH) session start codex-$(1)
claude-$(1)-shell:
	@$$(WORKBENCH) shell claude-$(1)
codex-$(1)-shell:
	@$$(WORKBENCH) shell codex-$(1)
claude-$(1)-remote:
	@WORKBENCH_VOICE=$$(VOICE) $$(WORKBENCH) session start claude-$(1) --remote $$(RESUME_ARG)
claude-$(1)-plain:
	@WORKBENCH_VOICE=0 $$(WORKBENCH) session start claude-$(1) $$(RESUME_ARG)
claude-$(1)-supervised:
	@WORKBENCH_VOICE=$$(VOICE) $$(WORKBENCH) session start claude-$(1) --level supervised $$(if $$(filter 1,$$(REMOTE)),--remote) $$(RESUME_ARG)
claude-$(1)-unattended:
	@WORKBENCH_VOICE=$$(VOICE) $$(WORKBENCH) session start claude-$(1) --level unattended $$(if $$(filter 1,$$(REMOTE)),--remote) $$(HOURS_ARG) $$(RESUME_ARG)
endef
$(foreach a,$(WORKBENCH_ACCOUNT_TARGETS),$(eval $(call workbench_account,$(a))))

claude:
	@WORKBENCH_VOICE=$(VOICE) $(WORKBENCH) session start claude $(if $(filter 1,$(REMOTE)),--remote) $(RESUME_ARG)

claude-remote:
	@WORKBENCH_VOICE=$(VOICE) $(WORKBENCH) session start claude --remote $(RESUME_ARG)

claude-plain:
	@WORKBENCH_VOICE=0 $(WORKBENCH) session start claude $(RESUME_ARG)

# The session levels (docs/MODES.md). Every one has voice (VOICE=0: without):
# an unattended run is often started with you still at the keyboard. Remote
# control stays, to look in from a phone.
claude-supervised:
	@WORKBENCH_VOICE=$(VOICE) $(WORKBENCH) session start claude --level supervised $(if $(filter 1,$(REMOTE)),--remote) $(RESUME_ARG)

claude-unattended:
	@WORKBENCH_VOICE=$(VOICE) $(WORKBENCH) session start claude --level unattended $(if $(filter 1,$(REMOTE)),--remote) $(HOURS_ARG) $(RESUME_ARG)

codex:
	@$(WORKBENCH) session start codex

claude-shell:
	@$(WORKBENCH) shell claude

codex-shell:
	@$(WORKBENCH) shell codex

# The ssh-agent has to be running to take the key, so start the helpers
# first; they are left alone when they already run.
unlock:
	@$(WORKBENCH) helpers >/dev/null
	@$(WORKBENCH) unlock $(if $(HOURS),"$$HOURS")

# Secrets the agents wrote into their history (docs/SCRUB.md). Every session
# start and end already scans what changed; these look at everything.
ID ?=
# ENTROPY=1: list each random looking string rather than their count.
ENTROPY ?=
# SCRUB_DIR=<folder>: only the conversations that ran there or below it.
# Not DIR, which a repository's own Makefile may well set.
SCRUB_DIR ?=
# scrub-list: ALL=1 shows the rotated secrets too, FILES=1 the files each was
# in; only the value 1 counts, so a repository's own ALL or FILES does not.
ALL ?=
FILES ?=
# $(call scrub_flag,VALUE,FLAG): FLAG when VALUE is exactly 1, nothing otherwise
# (not for "1 2", say).
scrub_flag = $(if $(filter 1,$(1)),$(if $(word 2,$(1)),,$(2)))
export ID SCRUB_DIR
scrub:
	@$(WORKBENCH) scrub $(if $(ENTROPY),--entropy) $(if $(SCRUB_DIR),--dir "$$SCRUB_DIR")

scrub-check:
	@$(WORKBENCH) scrub --check $(if $(ENTROPY),--entropy) $(if $(SCRUB_DIR),--dir "$$SCRUB_DIR")

scrub-list:
	@$(WORKBENCH) scrub list $(call scrub_flag,$(ALL),--all) $(call scrub_flag,$(FILES),--files)

scrub-rotated:
	@$(WORKBENCH) scrub rotated $(if $(ID),$$ID,$(error which secret? ID=<n>, several as ID="3 5", or ID=all))

scrub-show:
	@$(WORKBENCH) scrub show $(if $(ID),$$ID,$(error which secret? ID=<n>, several as ID="3 5"))

workbench-up:
	@$(WORKBENCH) up

workbench-down:
	@$(WORKBENCH) down

workbench-status:
	@$(WORKBENCH) status

workbench-build:
	@$(WORKBENCH) build

workbench-pull:
	@$(WORKBENCH) pull

# The newest airlock in one step: the devcontainer-airlock clone this file is
# in pulled (fast forward only, so a branch that has diverged from its
# upstream stops it before anything restarts; one only ahead of it goes on,
# with its own commits), the published images pulled, and this
# repository's workbenches restarted on them. A running session is left
# alone (down never stops one), on its old image until it is stopped and
# attached again. With no other workbench or session running, the shared
# services restart with the workspace. The steps are chained with &&, so
# one that fails stops the rest even under an including Makefile's
# .ONESHELL, and each after the git pull runs the pulled host/workbench. Git
# runs without the repository variables a hook or wrapper may have exported
# (host/workbench clears the same ones), which would point it at another
# repository. The images are the latest published, which a merge to main
# publishes once its build finishes, so right after a merge they can still be
# the ones before it; workbench-build, then down and up, builds instead.
WORKBENCH_GIT := env -u GIT_DIR -u GIT_COMMON_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_NAMESPACE -u GIT_CEILING_DIRECTORIES git
workbench-update:
	@$(WORKBENCH_GIT) -C "$(dir $(WORKBENCH))" pull --ff-only && \
		$(WORKBENCH) pull && \
		$(WORKBENCH) down && \
		$(WORKBENCH) up

# The same, then every shared service still on an older image (a running
# session keeps them in use) restarted anyway: each session is
# cut off for the seconds that takes, and the ssh-agent forgets the key.
workbench-update-all: workbench-update
	@$(WORKBENCH) restart-shared

# The adb broker (docs/LAYERS.md, Android devices).
adb-broker-start:
	@$(WORKBENCH) start-adb-broker

adb-broker-restart:
	@$(WORKBENCH) restart-adb-broker

adb-broker-stop:
	@$(WORKBENCH) stop-adb-broker

# Sessions (docs/SESSIONS.md): each `make claude` or `make codex` is one,
# with a random name. These act on one by name, and Tab lists the names.
# Targets named after a session, so Tab completes the name, only for the
# sessions in use: attach- for the running ones and those used in the last
# few days (WORKBENCH_RECENT_DAYS, default 3), shell- and stop- for the
# running ones. Any session at all goes by name instead: make session-attach
# S=<name>, and session-shell, session-stop and session-prune the same way
# (make sessions lists them).
WORKBENCH_RUNNING := $(shell $(WORKBENCH) session names --running 2>/dev/null)
WORKBENCH_RECENT := $(shell $(WORKBENCH) session names --recent 2>/dev/null)
define workbench_attach
.PHONY: attach-$(1)
attach-$(1):
	@WORKBENCH_VOICE=$$(VOICE) $$(WORKBENCH) session attach $(1) $$(if $$(filter 1,$$(REMOTE)),--remote)
endef
define workbench_running
.PHONY: shell-$(1) stop-$(1)
shell-$(1):
	@$$(WORKBENCH) session shell $(1)
stop-$(1):
	@$$(WORKBENCH) session stop $(1)
endef
$(foreach s,$(sort $(WORKBENCH_RUNNING) $(WORKBENCH_RECENT)),$(eval $(call workbench_attach,$(s))))
$(foreach s,$(WORKBENCH_RUNNING),$(eval $(call workbench_running,$(s))))

S ?=
export S
WORKBENCH_S = $(if $(S),"$$S",$(error which session? S=<name>; make sessions lists them))
.PHONY: session-attach session-shell session-stop session-prune
session-attach:
	@WORKBENCH_VOICE=$(VOICE) $(WORKBENCH) session attach $(WORKBENCH_S) $(if $(filter 1,$(REMOTE)),--remote)
session-shell:
	@$(WORKBENCH) session shell $(WORKBENCH_S)
session-stop:
	@$(WORKBENCH) session stop $(WORKBENCH_S)
session-prune:
	@$(WORKBENCH) session prune $(WORKBENCH_S)

sessions:
	@$(WORKBENCH) session list

prune:
	@$(WORKBENCH) session prune
