#!/usr/bin/env bash
# Claude Code and Codex hook that checks the agent's own changes before a turn ends.
#
#   verify-on-stop.sh --session-start [folder]   SessionStart: records the code the session starts from.
#   verify-on-stop.sh [folder]                   Stop: if this session changed the code, formats it (checks it on
#                                                Spring Java Format) and runs the gates that need no Docker (compile
#                                                with NullAway, then the rules, configuration-key and module tests).
#
# It blocks the turn only on errors in files this session changed, so the agent fixes its own mistakes and
# never code it didn't touch. What a rule only advises goes to the agent once, to fix or to answer. When the build fails
# only elsewhere, it tells the user the change couldn't be fully verified. The full build still runs in CI. folder is the Maven or Gradle project, relative to the repository root.
#
# Each run appends one JSON line to .git/harness/events.jsonl (time, session, result, gates, seconds, number of changed
# files; no paths or contents), which the harness's report.py summarises.
set -u
start=false
if [ "${1:-}" = "--session-start" ]; then
  start=true
  shift
fi
# Codex sets no project folder variable and runs hooks in the session's folder, which can be a subfolder.
cd "${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel 2> /dev/null || pwd)}/${1:-.}" || exit 0
input=$(cat)
git rev-parse --git-dir > /dev/null 2>&1 || exit 0

FAST_TESTS="CodeRulesTests,DesignRulesTests,ConfigurationKeysTests,BuildSetupTests,ModuleBoundariesTests,ModularityTests,ArchUnitTests,ArchitectureRulesTest,*ArchRuleTests"
# gradle/harness.gradle holds the same gates for a Gradle build, and harnessCheck runs FAST_TESTS there.
if [ ! -f pom.xml ] && { [ -f build.gradle ] || [ -f build.gradle.kts ]; }; then
  GRADLE=true
  VERIFY="./gradlew build"
  BUILD_FILES="build.gradle build.gradle.kts settings.gradle settings.gradle.kts gradle/libs.versions.toml gradle/harness.gradle"
  # How BuildSetupTests names the build file in its messages.
  BUILD_FILE_LINE='build\.gradle(\.kts)?: '
else
  GRADLE=false
  VERIFY="./mvnw verify"
  # The Maven daemon, when the developer has one, saves each check a JVM start; HARNESS_MAVEN names another Maven.
  MAVEN=${HARNESS_MAVEN:-$(command -v mvnd > /dev/null && echo mvnd || echo ./mvnw)}
  BUILD_FILES="pom.xml"
  BUILD_FILE_LINE='pom\.xml: '
fi
# An agent's shell doesn't activate mise, so its default Java can be older than the one the project pins.
if command -v mise > /dev/null; then
  for pin in mise.toml .mise.toml .tool-versions .java-version; do
    cat "$pin" "$(git rev-parse --show-toplevel)/$pin" 2> /dev/null | grep -q "$([ "$pin" = .java-version ] && echo . || echo java)" || continue
    pinned=$(mise where java 2> /dev/null) && [ -n "$pinned" ] && export JAVA_HOME="$pinned"
    break
  done
fi
STAMPS="$(git rev-parse --git-dir)/harness"
mkdir -p "$STAMPS"
session=$(printf '%s' "$input" | grep -o '"session_id" *: *"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"$/\1/')
SESSION="$STAMPS/session-${session:-unknown}"
START="$STAMPS/start-${session:-unknown}"
PASSED="$STAMPS/passed"
FAILED="$STAMPS/failed"
EVENTS="$STAMPS/events.jsonl"
# What the rules at warn found in the code that passed.
WARNINGS="$STAMPS/warnings"
# What the agent was told to look at in this session, and what of it still needs an answer.
TOLD="$STAMPS/told-${session:-unknown}"
OPEN="$STAMPS/open-${session:-unknown}"
# How often it was sent back for that since the user last spoke.
ROUNDS="$STAMPS/rounds-${session:-unknown}"

# record <result> [gates] [changed files]: one line per run, capped at the last 2000.
record() {
  printf '{"ts":"%s","hook":"stop","session":"%s","result":"%s","gates":"%s","seconds":%d,"files":%d}\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(printf '%s' "${session:-unknown}" | tr -cd 'A-Za-z0-9_-')" "$1" "${2:-}" \
    "$SECONDS" "${3:-0}" >> "$EVENTS" 2> /dev/null || return 0
  if [ "$(wc -l < "$EVENTS")" -gt 2500 ]; then
    tail -n 2000 "$EVENTS" > "$EVENTS.tmp" && mv "$EVENTS.tmp" "$EVENTS"
  fi
}

# stdin as the inside of a JSON string.
json_text() {
  awk 'BEGIN { ORS = "" }
       { gsub(/\r/, ""); gsub(/\\/, "&&"); gsub(/"/, "\\\""); gsub(/\t/, "\\t"); if (NR > 1) print "\\n"; print }'
}

# Which gates a set of diagnostics comes from.
gates() {
  local text
  text=$(cat)
  {
    printf '%s\n' "$text" | grep -q '\[NullAway\]' && echo nullaway
    printf '%s\n' "$text" | grep -qE 'was violated|^[[:space:]]*(Method|Field|Class|Constructor) <|CodeRulesTests|DesignRulesTests' && echo rules
    printf '%s\n' "$text" | grep -qE 'is defined by no dependency|is deprecated|ConfigurationKeysTests' && echo config-keys
    printf '%s\n' "$text" | grep -qE "$BUILD_FILE_LINE|lets Hibernate change the schema|writes Flyway|BuildSetupTests" && echo build-setup
    printf '%s\n' "$text" | grep -qE 'ModuleBoundariesTests|ModularityTests|Modulith' && echo modules
    printf '%s\n' "$text" | grep -v '\[NullAway\]' | grep -qE '\[ERROR\] .*\.java:\[[0-9]+|\.java:[0-9]+: error:' && echo compile
  } | paste -sd, -
}

# One line per file under src plus the build files, committed or not: "<content hash> <path>".
manifest() {
  local files
  # shellcheck disable=SC2086 # BUILD_FILES is a list of paths without spaces.
  files=$(git ls-files -co --exclude-standard -- src $BUILD_FILES | sort -u | while IFS= read -r file; do
    [ -f "$file" ] && printf '%s\n' "$file"
  done)
  [ -n "$files" ] || return 0
  # --stdin-paths reads paths from the repository root, not from this folder.
  paste -d ' ' <(printf '%s\n' "$files" | sed "s#^#$(git rev-parse --show-prefix)#" | git hash-object --stdin-paths) \
    <(printf '%s\n' "$files")
}

current=$(manifest)
if $start || [ ! -f "$SESSION" ]; then
  printf '%s\n' "$current" > "$SESSION"
  # The commit the session starts from, so the file-size check still treats a file the session commits as new.
  git rev-parse -q --verify HEAD > "$START" || rm -f "$START"
  ls -t "$STAMPS"/session-* 2> /dev/null | tail -n +21 | while IFS= read -r old; do
    rm -f "$old" "$STAMPS/start-${old##*/session-}" "$STAMPS/told-${old##*/session-}" "$STAMPS/open-${old##*/session-}" \
      "$STAMPS/rounds-${old##*/session-}"
  done
  if $start; then
    record started
    exit 0
  fi
  # The session began before the hooks were installed, or its starting point was pruned: this turn's changes are
  # unknown, so say so instead of passing them silently. Later turns compare with what this turn left.
  record no-baseline
  echo '{"systemMessage": "Harness: this session has no recorded starting point, so this turn'"'"'s changes were not checked. Later turns are. Run '"$VERIFY"' to check them now."}'
  exit 0
fi
# Pruning keeps the 20 most recently used session files, so a long session isn't pruned while it runs.
touch "$SESSION"
if [ "$(cat "$SESSION")" = "$current" ]; then
  record no-change
  exit 0
fi

state=$(printf '%s\n' "$current" | git hash-object --stdin)
# The session owns the files that differ from its starting point before formatting, so a legacy file that Spotless
# would touch never becomes the session's.
changed=$(diff <(cat "$SESSION") <(printf '%s\n' "$current") | sed -n 's/^[<>] [0-9a-f]* //p' | sort -u | grep . || true)
count=$(printf '%s\n' "$changed" | grep -c . || true)

# How a diagnostic names a file: compiler errors by path, ArchUnit by class name, other checks by file name.
names() {
  while IFS= read -r file; do
    case "$file" in
      src/main/java/*.java | src/test/java/*.java)
        class=$(printf '%s' "$file" | sed -E 's#^src/(main|test)/java/##; s#\.java$##; s#/#.#g')
        printf '%s\n<%s.\n<%s>\n<%s$\n' "$file" "$class" "$class" "$class" ;;
      *.java) printf '%s\n' "$file" ;;
      pom.xml | build.gradle | build.gradle.kts) printf '%s: \n' "$file" ;;
      *) printf '%s:\n' "${file##*/}" ;;
    esac
  done
}
owned=$(printf '%s\n' "$changed" | names)

# file_sizes: the files this session took over the size limit. Not kept with the rules' warnings: another session that
# started from other code can have passed on the same state.
file_sizes() {
  local check started
  check="$(git rev-parse --show-toplevel)/.github/harness/check-file-size.sh"
  started=$(cat "$START" 2> /dev/null)
  [ ! -f "$check" ] || printf '%s\n' "$changed" | bash "$check" "${started:-HEAD}" -
}

# warnings: what a rule at warn found in a file this session changed, under the rule's heading, and its large files. A
# rule the team accepted with a reason has only a heading, so it says nothing here.
warnings() {
  { cat "$WARNINGS"; file_sizes; } | owned="$owned" awk '
    BEGIN { count = split(ENVIRON["owned"], names, "\n") }
    /^[^ ]/ { heading = $0; next }
    { for (i = 1; i <= count; i++) if (names[i] != "" && index($0, names[i])) {
        if (heading != "") print heading
        heading = ""; print; next } }'
}

# to_answer: of those warnings, the first 20 this session wasn't told, plus the ones told last time that are still there
# and whose class the agent's message doesn't name. Line numbers move, so a warning is known by the rest of its text, and
# equal ones by their order.
to_answer() {
  touch "$TOLD" "$OPEN"
  {
    # The message as one line of JSON text, empty when the agent sends none.
    printf '%s\n' "$(printf '%s' "$input" | grep -oE '"last_assistant_message" *: *"([^"\\]|\\.)*"' | head -1 \
      | sed -E 's/^"last_assistant_message" *: *"//; s/"$//; s/\\[nrt]/ /g')"
    warnings
  } | changed="$changed" told="$TOLD" open="$OPEN" awk '
    function place(text, class) { return match(text, "(^|[^A-Za-z0-9_])" class "([^A-Za-z0-9_]|$)") }
    BEGIN {
      while ((getline line < ENVIRON["told"]) > 0) seen[line] = 1
      while ((getline line < ENVIRON["open"]) > 0) { split(line, part, "\t"); waiting[part[2]] = part[1] }
      close(ENVIRON["told"]); close(ENVIRON["open"])
      printf "" > ENVIRON["open"]
      count = split(ENVIRON["changed"], classes, "\n")
      for (i = 1; i <= count; i++) { sub(/.*\//, "", classes[i]); sub(/\..*/, "", classes[i]); gsub(/[^A-Za-z0-9_-]/, ".", classes[i]) }
    }
    NR == 1 { message = $0; next }
    /^[^ ]/ { heading = $0; next }
    {
      rule = heading; sub(/:.*/, "", rule); key = rule $0; gsub(/\.java:[0-9]+/, ".java", key); gsub(/\t/, " ", key)
      key = key " #" (++times[key])
      if (key in seen) {
        if (!(key in waiting) || message == "" || place(message, waiting[key])) next
        $0 = $0 " (your last message did not say what you decided)"
      } else {
        if (shown == 20) next
        shown++
        print key >> ENVIRON["told"]
        first = 0
        for (i = 1; i <= count; i++) if ((at = place($0, classes[i])) && (!first || at < first)) { first = at; class = classes[i] }
        if (first) print class "\t" key >> ENVIRON["open"]
      }
      if (heading != last) print heading
      last = heading; print
    }'
}

# advise: gives the agent that advice, if there is any. Codex reads no other feedback from a Stop hook than a block, so
# Claude Code gets the same. Three times a turn at most: code that keeps changing could go on for ever. The rest waits.
advise() {
  local advice rounds=0
  printf '%s' "$input" | grep -q '"stop_hook_active" *: *true' && rounds=$(cat "$ROUNDS" 2> /dev/null || echo 0)
  [ "$rounds" -lt 3 ] || return 0
  advice=$(to_answer)
  [ -n "$advice" ] || return 0
  echo $((rounds + 1)) > "$ROUNDS"
  record advised "" "$count"
  printf '{"decision":"block","reason":"%s"}\n' "$(printf '%s\n' "Harness: the gates pass. This is advice on code you changed, not a failure. Look at each: fix it, or if it doesn't apply, say so in one line of your final message, with the class and the file and line your reason rests on. If it is the team's to decide, ask the user; don't edit harness-rules.properties." "$advice" | json_text)"
}

# The rules that read the test classes take a third of the time and most of the memory. They wait for the full build
# while the session has changed nothing but production code. A pass without them doesn't count for a session that needs them.
scope=""
printf '%s\n' "$changed" | grep -qv '^src/main/' || scope=" production"
passed=$(cat "$PASSED" 2> /dev/null)
if [ -f "$WARNINGS" ] && { [ "$passed" = "$state" ] || [ "$passed" = "$state${scope:- none}" ]; }; then
  record already-passed
  advise
  exit 0
fi
# Claude already tried once on this exact code and couldn't fix it: let it stop and report the failure.
if printf '%s' "$input" | grep -q '"stop_hook_active" *: *true' && [ -f "$FAILED" ] && [ "$(cat "$FAILED")" = "$state" ]; then
  record gave-up
  exit 0
fi

# Gradle indents test failures, and repeats compiler errors indented under "What went wrong".
errors() {
  sed 's/^[[:space:]]*//' | grep -vF '[WARNING] harness: ' \
    | grep -E "\[ERROR\]|\.java:[0-9]+: error:|was violated|^(Method|Field|Class|Constructor) <|is defined by no dependency|is deprecated|$BUILD_FILE_LINE|lets Hibernate change the schema|writes Flyway" \
    | grep -vE 'Re-run Maven|-> \[Help|To see the full stack trace|^\[ERROR\] *$|^\[ERROR\] +[A-Za-z_$][A-Za-z0-9_$]*\.[A-Za-z_$][A-Za-z0-9_$]*:[0-9]+ ' \
    | awk '!seen[$0]++'
}

block() {
  printf '%s\n' "$state" > "$FAILED"
  record blocked "$3" "$count"
  printf '{"decision":"block","reason":"%s"}\n' "$({ echo "$1"; printf '%s\n' "$2" | head -60; } | json_text)"
  exit 0
}

# stop_if_not_run <output>: a build that never reached the code, such as one on too old a JDK, is not the agent's to fix.
stop_if_not_run() {
  printf '%s\n' "$1" | grep -qE 'There were failing tests|Tests run: .*(Failures|Errors): [1-9]' && return 0
  [ -z "$(printf '%s\n' "$1" | errors)" ] \
    || printf '%s\n' "$1" | grep -qE 'release version [0-9.]+ not supported|invalid target release|UnsupportedClassVersionError' \
    || return 0
  record unverified environment "$count"
  printf '{"systemMessage":"%s"}\n' "$({ echo "Harness: the build could not run, so this turn's changes were not checked. Check its output first, then the JDK: JAVA_HOME=${JAVA_HOME:-unset}. It printed:"
    printf '%s\n' "$1" | grep . | grep -v '^NOTE: Picked up' | head -10; } | json_text)"
  exit 0
}

# Spotless matches these regexes against absolute paths: only the session's Java files get formatted.
# The case loops live in functions because Bash 3.2, the macOS default, can't parse case inside $( ).
format_patterns() {
  while IFS= read -r file; do
    case "$file" in
      *.java) [ -f "$file" ] && printf '.*%s\n' "$(printf '%s' "$file" | sed 's/[.^$*+?()[{|\\]/\\&/g; s#/#[\\\\/]#g')" ;;
    esac
  done
}
to_format=$(printf '%s\n' "$changed" | format_patterns | paste -sd, -)
session_unformatted() {
  printf '%s\n' "$changed" | grep '\.java$' | while IFS= read -r file; do
    printf '%s\n' "$1" | tr '\\' '/' | grep -F "$file"
  done
}
# Gradle's Spotless takes the session's files by path, through the harness script's harnessFiles property.
java_files=$(printf '%s\n' "$changed" | grep '\.java$' | while IFS= read -r file; do
  [ -f "$file" ] && printf '%s\n' "$file"
done | paste -sd, -)
if $GRADLE; then
  if [ -z "$java_files" ] || grep -qs 'adds no formatter' gradle/harness.gradle; then
    :
  # apply_harness.py resolved the formatter, catalog aliases included, and configured Spotless only for it.
  elif ! grep -Eqs '^[[:space:]]*spotless[[:space:]]*\{' gradle/harness.gradle; then
    if ! output=$(./gradlew -q checkFormat 2>&1); then
      mine=$(session_unformatted "$output")
      [ -z "$mine" ] || block "Code isn't formatted. Run ./gradlew format, then finish:" "$mine" format
    fi
  else
    output=$(./gradlew -q spotlessApply -PharnessFiles="$java_files" 2>&1) || {
      stop_if_not_run "$output"
      block "Formatting with ./gradlew spotlessApply failed. Fix the cause, then finish:" \
        "$(printf '%s\n' "$output" | errors)" format
    }
  fi
elif [ -n "$to_format" ] && grep -Eq '<artifactId>[[:space:]]*(spring-javaformat|formatter)-maven-plugin' pom.xml 2> /dev/null; then
  # The team's own formatter formats the whole project or nothing, so the session's files are only checked.
  if grep -Eq '<artifactId>[[:space:]]*spring-javaformat-maven-plugin' pom.xml; then
    check=spring-javaformat:validate fix=spring-javaformat:apply
  else
    # shortcut: formatter:validate stops at the first unformatted file, which may not be the session's.
    check=formatter:validate fix=formatter:format
  fi
  if ! output=$("$MAVEN" -q -B "$check" 2>&1); then
    mine=$(session_unformatted "$output")
    [ -z "$mine" ] || block "Code isn't formatted. Run ./mvnw $fix, then finish:" "$mine" format
  fi
elif [ -n "$to_format" ] && sed '/<pluginManagement>/,/<\/pluginManagement>/d' pom.xml 2> /dev/null \
    | grep -Eq '<artifactId>[[:space:]]*spotless-maven-plugin'; then
  output=$("$MAVEN" -q -B spotless:apply -DspotlessFiles="$to_format" 2>&1) || {
    stop_if_not_run "$output"
    block "Formatting with ./mvnw spotless:apply failed. Fix the cause, then finish:" \
      "$(printf '%s\n' "$output" | errors)" format
  }
fi
state=$(manifest | git hash-object --stdin)
if $GRADLE; then
  run_gates() { ./gradlew -q harnessCheck ${scope:+-Pharness.productionOnly=true}; }
else
  # No rule needs the front end that frontend-maven-plugin builds, here or in a parent pom. These are its goals' switches.
  skip=""
  for goal in installnodenpm installyarn installnodepnpm installnodecorepack installbun npm yarn bower bun corepack ember \
      grunt gulp jspm karma npx pnpm webpack; do
    skip="$skip -Dskip.$goal"
  done
  # These JVMs live for seconds, too short for the slower, better compiler to pay off. The daemon would keep the option for
  # the developer's own builds.
  case "$MAVEN" in
    *mvnd | *mvnd.cmd | *mvnd.exe) ;;
    *) export JDK_JAVA_OPTIONS="${JDK_JAVA_OPTIONS:-} -XX:TieredStopAtLevel=1" ;;
  esac
  # shellcheck disable=SC2086 # The switches have no spaces.
  run_gates() {
    "$MAVEN" -q -B test -Dtest="$FAST_TESTS" -Dsurefire.failIfNoSpecifiedTests=false \
      ${scope:+-Dharness.productionOnly=true} $skip
  }
fi

if output=$(run_gates 2>&1); then
  cat "$($GRADLE && echo build/harness-warnings/harnessCheck || echo target/harness-warnings)"/*.txt 2> /dev/null \
    | tr -d '\r' > "$WARNINGS"
  printf '%s\n' "$state$scope" > "$PASSED"
  rm -f "$FAILED"
  record passed "" "$count"
  advise
  exit 0
fi

stop_if_not_run "$output"
found=$(printf '%s\n' "$output" | errors)
mine=$( [ -n "$owned" ] && printf '%s\n' "$found" | grep -F -f <(printf '%s\n' "$owned") || true)
if [ -n "$mine" ]; then
  block "The harness gates failed on code you changed. Fix the cause (don't suppress or skip it), then finish:" \
    "$(printf '%s\n' "$found" | grep -F -e 'was violated' -f <(printf '%s\n' "$mine"))" "$(printf '%s\n' "$mine" | gates)"
fi
printf '%s\n' "$state" > "$FAILED"
record unverified "$(printf '%s\n' "$output" | gates)" "$count"
# shellcheck disable=SC2086 # BUILD_FILES is a list of paths without spaces.
build_change=$(printf '%s\n' "$changed" | grep -xF -f <(printf '%s\n' $BUILD_FILES) | head -1)
if [ "$build_change" = pom.xml ]; then
  echo '{"systemMessage": "Harness: this session changed pom.xml and the build now fails only in files the session did not change. The change could not be fully verified: check whether the pom change caused it with ./mvnw verify."}'
elif [ -n "$build_change" ]; then
  echo '{"systemMessage": "Harness: this session changed '"$build_change"' and the build now fails only in files the session did not change. The change could not be fully verified: check whether that change caused it with '"$VERIFY"'."}'
else
  echo '{"systemMessage": "Harness: the build already fails on code this session did not change, so the change could not be fully verified. Run '"$VERIFY"' to see the failures."}'
fi
exit 0
