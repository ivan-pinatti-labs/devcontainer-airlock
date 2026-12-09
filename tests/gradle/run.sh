#!/bin/bash
# Runs images/l2/mirror.init.gradle in a real Gradle, with no network: a
# stand-in gate (FakeGate.java) serves one fixture artifact and records
# whether each request carried credentials. `make coverage` runs it in the
# Gradle images it pins, the current one with `modern` and Gradle 5 with
# `legacy` (the path before beforeSettings and allowInsecureProtocol).
#
# Usage: tests/gradle/run.sh modern|legacy   (from the repository's root)
set -o nounset
set -o pipefail

kind="${1:?modern or legacy}"
here="$(cd "$(dirname "$0")" && pwd)"
init="$(cd "${here}/../.." && pwd)/images/l2/mirror.init.gradle"
work="${TMPDIR:-/tmp}/gradle-tests"
port=8099
gate="http://127.0.0.1:${port}"
rm -rf "${work}"
mkdir -p "${work}/home/init.d" "${work}/projects"
cp "${init}" "${work}/home/init.d/"
export GRADLE_USER_HOME="${work}/home" HOME="${work}"
log="${work}/gate.log"
: >"${log}"

failed=0
ok() { echo "ok ${1}"; }
bad() {
  echo "FAIL ${1}"
  failed=$((failed + 1))
}
# expect NAME TEXT FILE: FILE holds TEXT.
expect() { if grep -qF -- "${2}" "${3}"; then ok "${1}"; else bad "${1}: '${2}' not in output" && sed 's/^/  | /' "${3}" | tail -25; fi; }
# refute NAME TEXT FILE: FILE does not hold TEXT.
refute() { if grep -qF -- "${2}" "${3}"; then bad "${1}: '${2}' in output" && grep -F -- "${2}" "${3}" | head -5; else ok "${1}"; fi; }

java "${here}/FakeGate.java" "${port}" "${here}/repo" "${log}" >"${work}/gate.out" 2>&1 &
gate_pid=$!
trap 'kill "${gate_pid}" 2>/dev/null' EXIT
for _ in $(seq 1 100); do
  grep -q listening "${work}/gate.out" 2>/dev/null && break
  sleep 0.2
done
grep -q listening "${work}/gate.out" || {
  cat "${work}/gate.out"
  echo "FAIL the fake gate never listened"
  exit 1
}

# project NAME: a project folder with the build file on stdin and an empty
# settings file unless one is there already. Prints its path.
project() {
  local d="${work}/projects/${1}"
  mkdir -p "${d}"
  cat >"${d}/build.gradle"
  [ -f "${d}/settings.gradle" ] || : >"${d}/settings.gradle"
  echo "${d}"
}
# gradle_in DIR ARGS...: Gradle in DIR, output in DIR/out, its status kept.
gradle_in() {
  local d="$1"
  shift
  (cd "${d}" && gradle --no-daemon --quiet --stacktrace "$@") >"${d}/out" 2>&1
}

show_repos='
task show {
  doLast {
    repositories.each { r ->
      def insecure = r.hasProperty("allowInsecureProtocol") ? r.allowInsecureProtocol : "n/a"
      println "REPO ${r.name} ${r.url} insecure=${insecure}"
    }
  }
}'

# 1. No mirror: nothing changes.
d="$(
  project no-mirror <<EOF
repositories { mavenCentral() }
${show_repos}
EOF
)"
(unset AIRLOCK_MIRROR && gradle_in "${d}" show)
expect "without a mirror, Maven Central keeps its address" "https://repo.maven.apache.org/maven2/" "${d}/out"
refute "and nothing goes to a gate" "/maven/" "${d}/out"

export AIRLOCK_MIRROR="${gate}"

# 2. The four public repositories go to the gate, anything else stays, and a
# dependency resolves through the gate with no credentials.
: >"${log}"
d="$(
  project redirect <<EOF
repositories {
  mavenCentral()
  google()
  maven { url "https://example.com/m2/" }
}
configurations { c }
dependencies { c "org.example:lib:1.0" }
${show_repos}
task resolve { doLast { println "FILES " + configurations.c.files*.name } }
EOF
)"
gradle_in "${d}" show resolve
expect "Maven Central goes to the gate" "${gate}/maven/central/" "${d}/out"
expect "so does Google's Maven" "${gate}/maven/google/" "${d}/out"
expect "another repository keeps its address" "https://example.com/m2/" "${d}/out"
expect "a dependency resolves through the gate" "FILES [lib-1.0.jar]" "${d}/out"
expect "the gate served it" "GET /maven/central/org/example/lib/1.0/lib-1.0.pom anonymous" "${log}"
if [ "${kind}" = modern ]; then
  expect "with plain http allowed for the gate's repositories" "${gate}/maven/central/ insecure=true" "${d}/out"
  expect "and not for the others" "https://example.com/m2/ insecure=false" "${d}/out"
fi

# 3. A repository named with an authentication scheme keeps its address.
d="$(
  project authenticated <<EOF
repositories {
  maven {
    url "https://repo.maven.apache.org/maven2/"
    credentials { username "u"; password "p" }
    authentication { basic(BasicAuthentication) }
  }
}
println "AT ADD " + repositories.collect { it.url }
${show_repos}
EOF
)"
gradle_in "${d}" show
expect "an authenticated Maven Central keeps its own address from the start" "AT ADD [https://repo.maven.apache.org/maven2/]" "${d}/out"
expect "and after" "REPO maven https://repo.maven.apache.org/maven2/" "${d}/out"

# 3b. A project's own buildscript repositories go through the gate too.
d="$(
  project project-buildscript <<'EOF'
buildscript { repositories { mavenCentral() } }
println "PROJECT BUILDSCRIPT " + buildscript.repositories.collect { it.url }
EOF
)"
gradle_in "${d}" help
expect "a project's buildscript repositories go through the gate" "PROJECT BUILDSCRIPT [${gate}/maven/central/]" "${d}/out"

# 4. Credentials given after naming the repository, then a detached
# configuration resolved while the build is still being read: the
# repository is back on its own address first, and nothing reaches the gate
# with credentials. A named configuration resolved in a task, the same.
: >"${log}"
d="$(
  project late-credentials <<'EOF'
def central = repositories.mavenCentral()
central.credentials { username "u"; password "p" }
central.authentication { basic(BasicAuthentication) }
def detached = configurations.detachedConfiguration(dependencies.create("org.example:lib:1.0"))
detached.incoming.artifactView { lenient(true) }.files.files
println "LATE ${central.url}"
configurations { c }
dependencies { c "org.example:lib:1.0" }
task resolve { doLast { configurations.c.incoming.artifactView { lenient(true) }.files.files; println "NAMED ${central.url}" } }
EOF
)"
gradle_in "${d}" resolve
expect "late credentials: back on its own address before the detached resolution" "LATE https://repo.maven.apache.org/maven2/" "${d}/out"
expect "and for a named configuration" "NAMED https://repo.maven.apache.org/maven2/" "${d}/out"
refute "no request reached the gate with credentials" " auth" "${log}"

# 4b. Credentials with no authentication scheme go to the gate (Gradle sends
# them only when asked). Where the backend asks, the real gate answers 403
# with no challenge (tests/test_mirror_gate.py), and Gradle sends nothing
# after a 403. The 401 control shows the log would catch a leak: there
# Gradle does answer with them.
: >"${log}"
d="$(
  project challenge <<'EOF'
repositories {
  maven {
    url "https://repo.maven.apache.org/maven2/"
    credentials { username "u"; password "p" }
  }
}
configurations { c }
dependencies {
  c "org.example:denied:1.0"
  c "org.example:challenge:1.0"
}
task resolve { doLast { configurations.c.incoming.artifactView { lenient(true) }.files.files } }
EOF
)"
gradle_in "${d}" resolve
expect "credentials without a scheme go to the gate" "GET /maven/central/org/example/denied/1.0/denied-1.0.pom anonymous" "${log}"
refute "after the gate's 403 Gradle sends none" "denied-1.0.pom auth" "${log}"
expect "while a 401 challenge would have drawn them" "challenge-1.0.pom auth" "${log}"

# 4c. An authentication scheme given inside a configuration's own
# beforeResolve, which Gradle runs after the build wide listener: the
# repository is back on its own address the moment it gets the scheme.
: >"${log}"
d="$(
  project scheme-in-before-resolve <<'EOF'
def central = repositories.mavenCentral()
configurations { c }
dependencies { c "org.example:lib:1.0" }
configurations.c.incoming.beforeResolve {
  central.credentials { username "u"; password "p" }
  central.authentication { basic(BasicAuthentication) }
}
task resolve { doLast { configurations.c.incoming.artifactView { lenient(true) }.files.files; println "IN BEFORE RESOLVE ${central.url}" } }
EOF
)"
gradle_in "${d}" resolve
expect "a scheme given in beforeResolve: back on its own address" "IN BEFORE RESOLVE https://repo.maven.apache.org/maven2/" "${d}/out"
refute "and nothing reached the gate with credentials" " auth" "${log}"

# 4d. A scheme given after the build pointed the repository at another
# https host: that address stays (the scheme does not undo the build's own
# choice), and the exemption is gone by the time anything resolves.
d="$(
  project scheme-after-repoint <<'EOF'
def central = repositories.mavenCentral()
central.url = "https://example.com/m2/"
central.credentials { username "u"; password "p" }
central.authentication { basic(BasicAuthentication) }
task show {
  doLast {
    def insecure = central.hasProperty("allowInsecureProtocol") ? central.allowInsecureProtocol : "n/a"
    println "SCHEME AFTER REPOINT ${central.url} insecure=${insecure}"
  }
}
EOF
)"
gradle_in "${d}" show
expect "a scheme after a repoint keeps the build's address" "SCHEME AFTER REPOINT https://example.com/m2/" "${d}/out"
if [ "${kind}" = modern ]; then
  expect "without the gate's exemption" "https://example.com/m2/ insecure=false" "${d}/out"
fi

# 4d'. The same after the build is evaluated, so the afterEvaluate recheck
# has already run: the recheck before the resolution itself takes the
# exemption away, and the build's address stays.
d="$(
  project scheme-after-repoint-resolved <<'EOF'
def central = repositories.mavenCentral()
configurations { c }
dependencies { c "org.example:lib:1.0" }
gradle.projectsEvaluated {
  central.url = "https://example.com/m2/"
  central.credentials { username "u"; password "p" }
  central.authentication { basic(BasicAuthentication) }
}
task resolve {
  doLast {
    configurations.c.incoming.artifactView { lenient(true) }.files.files
    def insecure = central.hasProperty("allowInsecureProtocol") ? central.allowInsecureProtocol : "n/a"
    println "RESOLVED AFTER REPOINT ${central.url} insecure=${insecure}"
  }
}
EOF
)"
gradle_in "${d}" resolve
expect "repointed and given a scheme after evaluation: the build's address at resolution" "RESOLVED AFTER REPOINT https://example.com/m2/" "${d}/out"
if [ "${kind}" = modern ]; then
  expect "and no exemption by then" "RESOLVED AFTER REPOINT https://example.com/m2/ insecure=false" "${d}/out"
fi

# 4e. Pointed away, given a scheme, then pointed back at the gate: the
# recheck before resolving puts it on its own address, and nothing reaches
# the gate with credentials.
: >"${log}"
d="$(
  project scheme-then-back-to-gate <<'EOF'
def central = repositories.mavenCentral()
def atGate = central.url
central.url = "https://example.com/m2/"
central.credentials { username "u"; password "p" }
central.authentication { basic(BasicAuthentication) }
central.url = atGate
configurations { c }
dependencies { c "org.example:lib:1.0" }
task resolve { doLast { configurations.c.incoming.artifactView { lenient(true) }.files.files; println "BACK TO GATE ${central.url}" } }
EOF
)"
gradle_in "${d}" resolve
expect "back at the gate with a scheme: on its own address again" "BACK TO GATE https://repo.maven.apache.org/maven2/" "${d}/out"
refute "and nothing reached the gate with credentials" " auth" "${log}"

# 5. A repository pointed elsewhere after naming it loses the exemption.
if [ "${kind}" = modern ]; then
  d="$(
    project repointed <<EOF
def central = repositories.mavenCentral()
central.url = "http://example.invalid/m2/"
task show { doLast { println "REPOINTED insecure=\${central.allowInsecureProtocol}" } }
EOF
  )"
  gradle_in "${d}" show
  expect "a repointed repository loses plain http" "REPOINTED insecure=false" "${d}/out"

  # 5b. Pointed at another plain http host and resolved while the build is
  # still being read: the exemption is gone by that resolution, not only
  # once the build is evaluated, so Gradle refuses the host. (A loopback
  # host would prove nothing: Gradle takes those as secure.)
  d="$(
    project repointed-resolved <<'EOF'
def central = repositories.mavenCentral()
central.url = "http://example.invalid/m2/"
def detached = configurations.detachedConfiguration(dependencies.create("org.example:lib:1.0"))
detached.incoming.artifactView { lenient(true) }.files.files
EOF
  )"
  gradle_in "${d}" help
  expect "a repointed http host is refused at its first resolution" \
    "Using insecure protocols with repositories, without explicit opt-in, is unsupported" "${d}/out"
fi

# 6. Lazy credentials with their properties unset: the build is not made to
# resolve them (help needs none). credentials(Class) is Gradle 6.6.
if [ "${kind}" = modern ]; then
  d="$(
    project lazy-credentials <<'EOF'
repositories {
  maven {
    name = "central"
    url = "https://repo.maven.apache.org/maven2/"
    credentials(PasswordCredentials)
  }
}
EOF
  )"
  if gradle_in "${d}" help; then ok "lazy credentials left unread"; else bad "lazy credentials left unread" && tail -20 "${d}/out"; fi
fi

# 7. No plugin repository named: the portal is named through the gate.
mkdir -p "${work}/projects/implicit-portal"
cat >"${work}/projects/implicit-portal/settings.gradle" <<'EOF'
gradle.settingsEvaluated { s -> println "PLUGIN REPOS " + s.pluginManagement.repositories.collect { it.url } }
EOF
d="$(project implicit-portal </dev/null)"
gradle_in "${d}" help
expect "the implicit plugin portal goes through the gate" "PLUGIN REPOS [${gate}/maven/gradle-plugins/]" "${d}/out"

# 7b. Plugin repositories named: redirected (on Gradle 5 once the settings
# are read), and no portal added beside them.
mkdir -p "${work}/projects/named-plugin-repos"
cat >"${work}/projects/named-plugin-repos/settings.gradle" <<'EOF'
pluginManagement { repositories { google() } }
gradle.settingsEvaluated { s -> println "PLUGIN REPOS " + s.pluginManagement.repositories.collect { it.url } }
EOF
d="$(project named-plugin-repos </dev/null)"
gradle_in "${d}" help
expect "named plugin repositories go through the gate, alone" "PLUGIN REPOS [${gate}/maven/google/]" "${d}/out"

# 7c. Settings' own buildscript repositories and, on Gradle 6.8 and later,
# central repositories.
if [ "${kind}" = modern ]; then
  mkdir -p "${work}/projects/settings-repos"
  cat >"${work}/projects/settings-repos/settings.gradle" <<'EOF'
buildscript { repositories { mavenCentral() } }
dependencyResolutionManagement { repositories { google() } }
gradle.settingsEvaluated { s ->
  println "SETTINGS BUILDSCRIPT " + s.buildscript.repositories.collect { it.url }
  println "CENTRAL REPOS " + s.dependencyResolutionManagement.repositories.collect { it.url }
}
EOF
  d="$(project settings-repos </dev/null)"
  gradle_in "${d}" help
  expect "settings' buildscript repositories go through the gate" "SETTINGS BUILDSCRIPT [${gate}/maven/central/]" "${d}/out"
  expect "so do central repositories" "CENTRAL REPOS [${gate}/maven/google/]" "${d}/out"
fi

# 7d. Credentials given only once the build is evaluated, just before a
# named configuration resolves: the resolution listener alone puts the
# repository back on its own address.
: >"${log}"
d="$(
  project credentials-after-evaluation <<'EOF'
def central = repositories.mavenCentral()
configurations { c }
dependencies { c "org.example:lib:1.0" }
gradle.projectsEvaluated {
  central.credentials { username "u"; password "p" }
  central.authentication { basic(BasicAuthentication) }
}
task resolve { doLast { configurations.c.incoming.artifactView { lenient(true) }.files.files; println "AFTER ${central.url}" } }
EOF
)"
gradle_in "${d}" resolve
expect "credentials added after evaluation: back on its own address" "AFTER https://repo.maven.apache.org/maven2/" "${d}/out"
refute "and none reached the gate" " auth" "${log}"

# 8. A plugin repository given credentials inside pluginManagement, and a
# plugin applied in settings.gradle: it resolves (and fails, offline)
# without sending them to the gate.
if [ "${kind}" = modern ]; then
  : >"${log}"
  mkdir -p "${work}/projects/plugin-credentials"
  cat >"${work}/projects/plugin-credentials/settings.gradle" <<'EOF'
pluginManagement {
  def central = repositories.mavenCentral()
  central.credentials { username "u"; password "p" }
  central.authentication { basic(BasicAuthentication) }
}
plugins { id "org.example.greeting" version "1.0" }
EOF
  d="$(project plugin-credentials </dev/null)"
  gradle_in "${d}" help || true
  refute "a settings plugin's credentials never reach the gate" " auth" "${log}"
fi

echo "${failed} failed"
[ "${failed}" -eq 0 ]
