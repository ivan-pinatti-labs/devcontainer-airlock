# Tasks for this repository: the workbench targets every repository in the
# organization gets (host/workbench.mk), used here straight from this clone,
# and the coverage gate of the code this repository writes.
#
# checkmake reads only the first physical line of a .PHONY declaration, so
# every .PHONY here is written on one line.
.PHONY: all help coverage print-shell-scripts cross-review

# Bare `make` shows the target list rather than doing something surprising.
all: help

include host/workbench.mk

help:
	@printf '%s\n' 'Usage:' '  make <target>' '' \
		'Targets:' \
		'  coverage                    Python, shell and JavaScript coverage in containers, 100% or fail.' \
		'  print-shell-scripts         The shell scripts coverage measures, found by SHELL_SCRIPTS.' \
		'  cross-review                Blind review of this branch by the other vendor'"'"'s agent' \
		'                              (REVIEWER=codex|claude; AGENTS.md, "Review before a pull request").' \
		''
	@$(MAKE) --no-print-directory workbench-help

# Coverage of the code this repository writes, held at 100%: the Python
# (lines and branches, .coveragerc) under coverage.py, the JavaScript (lines,
# branches and functions) under node's own test runner, and the shell scripts
# SHELL_SCRIPTS finds (lines; kcov reports no branches for shell) under kcov.
# Writes the reports SonarQube Cloud reads into $(COVERAGE_DIR):
# coverage.xml (Python), lcov.info (JavaScript) and shell.xml (shell, in
# SonarQube's generic format), and fails if any language is under 100%.
# It also runs images/l2/mirror.init.gradle in a real Gradle, the current one
# and Gradle 5, against a stand in gate (tests/gradle/run.sh): Gradle reports
# no coverage, so those are pass or fail.
# .github/workflows/sonarqube.yml runs this, and so does the `coverage`
# pre-push hook.
#
# Every Python and JavaScript source is named here by its path, and every
# shell script is found by the rule at SHELL_SCRIPTS: a script no test ran
# would otherwise be left out of its report rather than counted as
# uncovered. scripts/kcov_to_sonar.py holds the Python and shell lists to
# 100% of their lines; for JS_SOURCES, each file must have its own SF:
# record in lcov.info.
#
# The tools run in containers that cannot see this checkout. The files git
# would commit (tracked, plus new ones not ignored) go in on standard input
# as a tar stream, and the only host path a container gets is an empty
# scratch directory for its report. Nothing else is mounted: no home
# directory, no SSH agent, no token, and podman passes no environment
# variable that is not named. Every container drops every capability; the
# kcov and node ones also get no network and a read only root filesystem;
# the Gradle ones no network (their images declare a volume, which a read
# only root cannot take in a nested engine).
# The Python container needs the network for its pip install, from a lock
# with hashes. The images are pinned by digest, and Renovate moves the
# digests.
#
# The scratch directory comes from mktemp, so it lands in TMPDIR. In a
# workbench run this as `l2 --engine --net -- make coverage`: the engine can
# only mount paths under the TMPDIR it sets.
#
# Every report is written before any verdict is given, so CI can still hand
# SonarQube the reports of a run that falls short.
COVERAGE_DIR ?= coverage
PODMAN ?= $(if $(CONTAINER_HOST),podman-remote,podman)
# renovate: datasource=docker depName=docker.io/library/python
PYTHON_IMAGE ?= docker.io/library/python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
# renovate: datasource=docker depName=docker.io/library/node
NODE_IMAGE ?= docker.io/library/node:24-trixie@sha256:6e5d4c38403930b420404f190be8563396dca2bd156a6cb4722707b0efcf6fc1
# renovate: datasource=docker depName=docker.io/kcov/kcov
KCOV_IMAGE ?= docker.io/kcov/kcov:latest@sha256:3eb522881b4e02bda3509bc492ee50dfee37fc16f6b3ec027594b5370ab12f5e
# renovate: datasource=docker depName=docker.io/library/gradle
GRADLE_IMAGE ?= docker.io/library/gradle:8.14.3-jdk21@sha256:21bd311ed01360c189b8870c6b6e988199ff10f72d445d02fb39d3cff9da91d7
# Gradle before 6.0, held there on purpose: the init script's legacy path.
GRADLE_LEGACY_IMAGE ?= docker.io/library/gradle:5.6.4-jdk11@sha256:0b4c60a9e861a51c626bf23cbd0af903dc862ee7028a16bf174279332e3721ed

# The Python sources. Files ending in .py are listed too, so a module no test
# imports fails the gate instead of dropping out of the report.
PYTHON_SOURCES := \
	host/scrub-scan \
	images/adb-broker/broker.py \
	images/egress-proxy/bin/egress-refresh \
	images/gh-broker/broker.py \
	images/l2/bin/airlock-review \
	images/l2/bin/l2-prepare-hooks \
	images/mirror-gate/backends/nexus/provision \
	images/mirror-gate/bin/mirror-gate \
	images/mirror-gate/lib/filters.py \
	images/mirror-gate/lib/osvdb.py \
	images/review-broker/broker.py \
	images/workbench/bin/adb \
	images/workbench/bin/gh \
	images/workbench/bin/route-to-l2 \
	scripts/extension-index.py \
	scripts/kcov_to_sonar.py
# The shell scripts, held at 100%, found rather than listed: every file git
# would commit (minus any deleted in the working tree) that ends in .sh or
# .bash, or whose first line is a shebang running sh, bash or dash, outside
# tests/ (those are the tests). SHELL_EXCLUDE takes out vendored or third
# party scripts, each with its reason; SHELL_EXTRA adds a shell file neither
# the extension nor a shebang identifies. Both are empty today. A new script
# is therefore measured from the commit that adds it, and fails the gate
# until its tests reach every line. tests/test_coverage_hook.py checks this
# rule with a Python copy of it. Each script has tests/<name>.test.sh (its
# file name less any .sh), or a folder tests/<name>/ of *.test.sh files (one
# per command of host/workbench), which runs it.
#
# A script the image installs only after filling in a template (git-hook) is
# tested in the form it is installed in: its test renders it into a
# directory named kcov-rendered, at the template's own path below that, and
# runs it from there. kcov is told to keep any file under kcov-rendered, and
# scripts/kcov_to_sonar.py counts its lines for the template. That reads
# every test's own report besides kcov's merged one, which leaves out a file
# that was gone (with the test's scratch directory) by the time it merged. Rendering only
# fills in placeholders within a line, so line N of one is line N of the
# other, which the test checks.
#
# Recursive (=) rather than simple (:=), so git runs only for the targets
# that use the list, not for every workbench target.
SHELL_EXCLUDE :=
SHELL_EXTRA :=
# A script name outside [A-Za-z0-9._/+-] would reach the recipes as shell text
# (a committed `x;id;#.sh` would run `id`), so discovery marks it UNSAFE: and
# make stops here instead.
_shell_safe = $(if $(filter UNSAFE:,$(1)),$(error a shell script name holds a character outside A-Za-z0-9._/+-; rename it),$(1))
SHELL_SCRIPTS = $(call _shell_safe,$(sort $(filter-out $(SHELL_EXCLUDE),$(shell \
	git ls-files -z --cached --others --exclude-standard --deduplicate \
	| xargs -0 -r sh -c 'for f do if [ -f "$$f" ]; then printf "./%s\0" "$$f"; fi; done' sh \
	| xargs -0 -r awk 'FNR == 1 { if (FILENAME ~ /^\.\/tests\//) { nextfile } if (FILENAME ~ /\.(sh|bash)$$/ || $$0 ~ /^#![[:space:]]*([^[:space:]]*\/)?(env[[:space:]]+(-[^[:space:]]+[[:space:]]+)*)?(ba|da)?sh([[:space:]]|$$)/) print (FILENAME ~ /^[A-Za-z0-9._\/+-]+$$/ ? substr(FILENAME, 3) : "UNSAFE:"); nextfile }' \
	| grep -v '^tests/')) $(SHELL_EXTRA)))
JS_SOURCES := images/workbench/bin/airlock-relay
# Lines kcov counts as code that bash never reports running, because they
# hold no command of their own: an empty case arm, `fi ;;`, and the end of a
# loop or a { } group read or written through a redirection. kcov leaves
# out every line holding one of these.
KCOV_STRUCTURE := done <,) ;;,fi ;;,} >

comma := ,
space := $(subst ,, )

# Builds $$out/src.tar: the files git would commit (tracked, plus new ones
# not ignored), minus any deleted in the working tree, each step checked,
# so the containers never measure a partial tree.
_sources := git ls-files -z --cached --others --exclude-standard --deduplicate \
		>"$$out/all" || exit 1; \
	xargs -0 sh -c 'for f do if [ -e "$$f" ] || [ -L "$$f" ]; then printf "%s\0" "$$f"; fi; done' sh \
		<"$$out/all" >"$$out/list" || exit 1; \
	tar --create --owner=0 --group=0 --numeric-owner --null --files-from="$$out/list" --file="$$out/src.tar" || exit 1
_unpack := set -e; mkdir /tmp/w; tar -x --no-same-owner -C /tmp/w; cd /tmp/w
_locked := --cap-drop=ALL --security-opt no-new-privileges
_sealed := $(_locked) --network=none --read-only --tmpfs /tmp

coverage:
	@set -u; out="$$(mktemp -d)"; trap 'rm -rf "$$out"' EXIT; \
	$(_sources); \
	mkdir "$$out/python" "$$out/shell" "$$out/js"; py=0; sh=0; js=0; gr=0; \
	$(PODMAN) run <"$$out/src.tar" --rm --interactive $(_locked) \
		-v "$$out/python:/out:rw,Z" "$(PYTHON_IMAGE)" sh -c '$(_unpack); \
			pip install --quiet --disable-pip-version-check --root-user-action=ignore \
				--require-hashes --only-binary=:all: -r tests/requirements.txt; \
			status=0; coverage run -m pytest tests -q -p no:cacheprovider || status=1; \
			coverage xml -q -o /out/coverage.xml || status=1; \
			coverage report || status=1; \
			python3 scripts/kcov_to_sonar.py /tmp/w /out/coverage.xml /tmp/python.xml \
				$(PYTHON_SOURCES) || status=1; \
			exit $$status' || py=$$?; \
	$(PODMAN) run <"$$out/src.tar" --rm --interactive $(_sealed) \
		-v "$$out/shell:/out:rw,Z" "$(KCOV_IMAGE)" sh -c '$(_unpack); \
			status=0; \
			for t in $(foreach s,$(SHELL_SCRIPTS),$(wildcard tests/$(basename $(notdir $(s))).test.sh tests/$(basename $(notdir $(s)))/*.test.sh)); do \
				kcov --exclude-line="$(KCOV_STRUCTURE)" --include-pattern=$(subst $(space),$(comma),$(addprefix /tmp/w/,$(SHELL_SCRIPTS)) /kcov-rendered/) \
					/out/kcov "$$t" || status=1; \
			done; \
			reports="$$(printf "%s," /out/kcov/*/cobertura.xml)"; \
			python3 scripts/kcov_to_sonar.py /tmp/w "$${reports%,}" \
				/out/shell.xml $(SHELL_SCRIPTS) || status=1; \
			exit $$status' || sh=$$?; \
	$(PODMAN) run <"$$out/src.tar" --rm --interactive $(_sealed) \
		-v "$$out/js:/out:rw,Z" "$(NODE_IMAGE)" sh -c '$(_unpack); \
			status=0; node --test --experimental-test-coverage \
				$(addprefix --test-coverage-include=,$(JS_SOURCES)) \
				--test-coverage-lines=100 --test-coverage-branches=100 \
				--test-coverage-functions=100 \
				--test-reporter=spec --test-reporter-destination=stdout \
				--test-reporter=lcov --test-reporter-destination=/tmp/lcov.info \
				"tests/*.test.js" || status=$$?; \
			if [ -f /tmp/lcov.info ]; then \
				sed "s|^SF:/tmp/w/|SF:|" /tmp/lcov.info > /out/lcov.info || status=1; \
				for f in $(JS_SOURCES); do \
					grep -qx "SF:$$f" /out/lcov.info || { echo "$$f: not in the report, so no test ran it"; status=1; }; \
				done; \
			else echo "node wrote no lcov report; see its error above"; status=1; fi; \
			exit $$status' || js=$$?; \
	for g in "modern $(GRADLE_IMAGE)" "legacy $(GRADLE_LEGACY_IMAGE)"; do \
		$(PODMAN) run <"$$out/src.tar" --rm --interactive $(_locked) --network=none "$${g#* }" \
			sh -c '$(_unpack); bash tests/gradle/run.sh '"$${g%% *}" || gr=1; \
	done; \
	mkdir -p "$(COVERAGE_DIR)" && rm -f "$(COVERAGE_DIR)/coverage.xml" "$(COVERAGE_DIR)/shell.xml" "$(COVERAGE_DIR)/lcov.info" || exit 1; \
	for report in "$$out/python/coverage.xml" "$$out/shell/shell.xml" "$$out/js/lcov.info"; do \
		if [ -f "$$report" ]; then cp "$$report" "$(COVERAGE_DIR)"/ || exit 1; fi; \
	done; \
	echo "coverage: python exit $$py, shell exit $$sh, javascript exit $$js, gradle exit $$gr"; \
	test "$$py" -eq 0 && test "$$sh" -eq 0 && test "$$js" -eq 0 && test "$$gr" -eq 0 && \
		test -s "$(COVERAGE_DIR)/coverage.xml" && test -s "$(COVERAGE_DIR)/shell.xml" && test -s "$(COVERAGE_DIR)/lcov.info"

# The shell scripts `make coverage` measures, one per line.
print-shell-scripts:
	@printf '%s\n' $(SHELL_SCRIPTS)

# The cross-review hook from pre-commit-checklists, which the manual stage
# alone runs. It runs where the reviewer CLIs and their logins are, or in L2
# through the airlock's review broker (`l2 --review -- make cross-review`).
# --all-files keeps pre-commit from setting unstaged changes aside, so the
# hook can refuse a dirty tree.
cross-review:
	pre-commit run cross-review --hook-stage manual --all-files
