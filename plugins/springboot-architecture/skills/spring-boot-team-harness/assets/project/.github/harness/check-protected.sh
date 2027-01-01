#!/usr/bin/env bash
# Fails a pull request that changes what the build accepts without saying so. The guard hook refuses these edits
# during a Claude Code or Codex session, but it is advisory: a Bash command, another agent or a person can make them
# anyway. This check is the backstop, and it runs the same way for every tool.
#
# Usage: check-protected.sh <base-commit>
# Set HARNESS_RULE_CHANGE=true (the harness-rule-change label on the pull request) to accept the changes on purpose;
# they are still listed, so the reviewer sees them.
#
# A pull request fails when it:
#   - adds lines or files to src/test/resources/archunit_store (removing fixed violations is fine)
#   - adds lines to src/test/resources/modulith_store (removing fixed violations is fine)
#   - adds lines to a file in src/test/resources/harness_store (removing fixed problems is fine)
#   - lowers a rule's level in src/test/resources/harness-rules.properties, or adds a line there it can't read (raising
#     a level or adding a reason is fine)
#   - widens a module's boundary rules in package-info.java: adds to allowedDependencies, removes it, or changes
#     @ApplicationModule otherwise (removing entries from allowedDependencies is fine)
#   - changes archunit.properties
#   - adds lines to archunit_ignore_patterns.txt (removing patterns is fine)
#   - changes or deletes an existing rule test (adding a new one is fine)
#   - changes or deletes a migration that is on the base branch (adding a new one is fine)
#   - changes or deletes the harness hooks, this script or its workflow, or the verify workflow the harness added
#   - changes or deletes .claude/harness.lock
#   - unregisters a harness hook, or narrows when it runs, in .claude/settings.json or .codex/hooks.json
#   - changes the harness's plugin block in a pom.xml (NullAway, Spotless), or removes a line from .mvn/jvm.config
#   - changes or deletes gradle/harness.gradle, or stops a Gradle build file applying it
#   - stops LogLeakCheck running, by unregistering it or turning off JUnit's extension autodetection
#   - stops FreshEntitiesPerRequest running, by unregistering it in spring.factories
#   - adds @NullUnmarked to Java code, which NullAway then skips

set -u
base=${1:?usage: check-protected.sh <base-commit>}
# A test the team names *ArchRuleTests (see the add-rule skill) or *PropertyTests (a rule over every input, see
# writing-springboot-tests) holds a rule of its own, and is protected like the harness's.
rule_tests='HarnessSupport|RuleChoices|CodeRulesTests|DesignRulesTests|ConfigurationKeysTests|BuildSetupTests|UnusedCodeTests|ModuleBoundariesTests|CodeRulesSupport|DesignRulesSupport|ConfigurationKeysSupport|BuildSetupSupport|UnusedCodeSupport|ModuleBoundariesSupport|ModularityTests|ArchUnitTests|ArchitectureRulesTest|LogLeakCheck|FreshEntitiesPerRequest|[A-Za-z0-9]+ArchRuleTests|[A-Za-z0-9]+PropertyTests'
extensions=META-INF/services/org.junit.jupiter.api.extension.Extension
fork=$(git merge-base "$base" HEAD)
problems=()

problem() {
  problems+=("$1"$'\t'"$2")
}

# log_leak_check_registered <commit> <services-file>
log_leak_check_registered() {
  git show "$1:$2" 2> /dev/null | grep -Eq '^[[:space:]]*[^#[:space:]]+\.LogLeakCheck[[:space:]]*$'
}

# fresh_entities_registered <commit> <spring.factories>: under how many of its two keys Spring finds the class. A
# backslash continues a line, and the last assignment of a key wins.
fresh_entities_registered() {
  git show "$1:$2" 2> /dev/null | tr -d '\r' | awk '
    { sub(/^[ \t]+/, ""); line = line $0 }
    line !~ /^[ \t]*[#!]/ && sub(/\\$/, "", line) { next }
    { key = line; sub(/[ \t=:].*/, "", key); value[key] = substr(line, length(key) + 1); line = "" }
    END {
      split("ContextCustomizerFactory TestExecutionListener", names, " ")
      for (n in names)
        found += value["org.springframework.test.context." names[n]] ~ /\.FreshEntitiesPerRequest([ \t,]|$)/
      print found + 0
    }'
}

# autodetection_on <commit> <properties-file>. The last assignment wins, as in java.util.Properties.
autodetection_on() {
  git show "$1:$2" 2> /dev/null | grep -E '^[[:space:]]*junit\.jupiter\.extensions\.autodetection\.enabled[[:space:]=:]' \
    | tail -1 | grep -Eiq '[[:space:]=:]true[[:space:]]*$'
}

# module_rules <commit> <package-info>: the @ApplicationModule annotation on one line, without whitespace. Other
# annotations between it and the package line, such as @NullMarked, are left out. awk, not sed: macOS's sed has no
# word boundary, and an empty result on both sides would let any change through.
module_rules() {
  git show "$1:$2" 2> /dev/null \
    | awk '/^[[:space:]]*@(org\.springframework\.modulith\.)?ApplicationModule([^[:alnum:]_]|$)/ { on = 1 }
           on && /^[[:space:]]*package[[:space:]]/ { exit }
           on' \
    | awk 'NR == 1 || !/^[[:space:]]*@/' | tr -d '[:space:]'
}

# hook_entries <commit> <file>: each registration of a .claude/hooks/ script, one per line: event, matcher, command.
# A file that is missing or isn't valid JSON registers nothing.
hook_entries() {
  git show "$1:$2" 2> /dev/null | python3 -c '
import json, sys
try:
    hooks = json.load(sys.stdin).get("hooks") or {}
    for event, groups in hooks.items():
        for group in groups:
            for hook in group.get("hooks") or []:
                if ".claude/hooks/" in str(hook.get("command", "")):
                    print(event, group.get("matcher", ""), hook["command"], sep="\t")
except (ValueError, AttributeError, TypeError):
    pass
' | sort -u
}

# plugins_block <commit> <pom>: the plugins the harness added, between its markers; empty when there are none.
plugins_block() {
  git show "$1:$2" 2> /dev/null | tr -d '\r' | sed -n '/<!-- harness:begin plugins -->/,/<!-- harness:end plugins -->/p'
}

# applies_harness <commit> <build-file>: true when a Gradle build file applies the harness's script.
applies_harness() {
  git show "$1:$2" 2> /dev/null | grep -Eq '^[[:space:]]*apply[[:space:](]+from[[:space:]]*[:=][[:space:]]*["'"'"'][^"'"'"']*gradle/harness\.gradle["'"'"']'
}

# harness_owned <commit> <path>: true when the harness wrote the file, as its lock records.
harness_owned() {
  git show "$1:.claude/harness.lock" 2> /dev/null | grep -Fq "\"$2\":"
}

# lowered_levels <choices-file>: each rule whose level is lower than on the base branch, and each line that isn't
# <rule>=<level> <reason>. An unnamed rule tolerates what is recorded, and fails on the rest unless RuleChoices only advises on
# it; one that has no record fails on everything, and one that can't tell a mistake for sure only reports.
lowered_levels() {
  local mark choices advised
  mark=$(printf '\357\273\277')
  # The one of this module: another can have an older harness.
  choices=$(git ls-tree -r --name-only "$fork" | under="${1%resources/harness-rules.properties}java/" \
    awk 'index($0, ENVIRON["under"]) == 1 && /\/RuleChoices\.java$/ { print; exit }')
  advised=$([ -z "$choices" ] || git show "$fork:$choices" | sed -n '/ ADVISED = /,/);/p' | grep -oE '"[^"]+"' | tr -d '"' | tr '\n' ' ')
  { git show "$fork:$1" 2> /dev/null | tr -d '\r' | sed "1s/^$mark//; s/^/B/"
    git show "HEAD:$1" 2> /dev/null | tr -d '\r' | sed "1s/^$mark//; s/^/H/"; } | awk -v advised=" $advised" '
    function unnamed(rule) {
      if (rule == "CodeRulesTests.messagesWaitForTheCommit") return 1
      if (rule == "CodeRulesTests.transactionsDontReachRemoteCalls") return 1
      return rule ~ /^LogLeakCheck\.|\.(springTestsHoldTheContextLock|testsThatChangeGlobalStateHoldItsLock|parallelSettingsLiveInOneFile)$/ ? 4 \
        : index(advised, " " rule " ") ? 2 : 3
    }
    {
      side = substr($0, 1, 1); line = substr($0, 2)
      if (line ~ /^[[:space:]]*$/ || line ~ /^#/) next
      if (line !~ /^[A-Za-z0-9]+\.[A-Za-z0-9-]+=(error|new-only|advice|warn)( .*)?$/) { if (side == "H") print line; next }
      rule = substr(line, 1, index(line, "=") - 1); level = substr(line, index(line, "=") + 1); sub(/ .*/, "", level)
      rank = level == "error" ? 4 : level == "new-only" ? 3 : level == "advice" ? 2 : 1
      rules[rule] = 1
      if (side == "B") before[rule] = rank
      else if (!(rule in after) || rank < after[rule]) after[rule] = rank
    }
    END {
      for (rule in rules)
        if ((rule in after ? after[rule] : unnamed(rule)) < (rule in before ? before[rule] : unnamed(rule))) print rule
    }' | sort
}

allowed_value='allowedDependencies=(\{[^}]*\}|"[^"]*")'

# allowed_entries <rules>: the quoted entries of allowedDependencies, one per line, sorted.
allowed_entries() {
  printf '%s' "$1" | grep -oE "$allowed_value" | grep -o '"[^"]*"' | sort -u
}

# plain_names <rules>: true when allowedDependencies holds only quoted module names. A constant, a concatenation, a
# comment or a Unicode escape can name a module that the quoted entries don't show.
plain_names() {
  printf '%s' "$1" | grep -oE "$allowed_value" | sed 's/^allowedDependencies=//' \
    | grep -Eqx '\{("[^"\\]*"(,"[^"\\]*")*,?)?\}|"[^"\\]*"'
}

# narrowed <base-rules> <head-rules>: true when head only drops entries from a non-empty allowedDependencies.
narrowed() {
  local before after
  before=$(allowed_entries "$1")
  after=$(allowed_entries "$2")
  plain_names "$2" && [ -n "$before" ] && [ -n "$after" ] && [ -z "$(comm -13 <(echo "$before") <(echo "$after"))" ] \
    && [ "$(printf '%s' "$1" | sed -E "s/$allowed_value//")" = "$(printf '%s' "$2" | sed -E "s/$allowed_value//")" ]
}

while IFS=$'\t' read -r status path; do
  [ -n "$path" ] || continue
  case "$path" in
    */archunit_store/* | archunit_store/*)
      if [ "$status" = A ]; then
        problem "$path" "records rule violations as accepted. Fix the violation instead."
      elif [ "$status" = M ] && [ "$(git diff --numstat "$base"...HEAD -- "$path" | cut -f1)" != 0 ]; then
        problem "$path" "adds entries to the ArchUnit freeze record, which accepts new violations. Fix them instead."
      fi ;;
    */modulith_store | modulith_store)
      if [ "$status" != D ] && [ "$(git diff --numstat "$base"...HEAD -- "$path" | cut -f1)" != 0 ]; then
        problem "$path" "adds entries to the module-boundary record, which accepts new violations. Fix them instead."
      fi ;;
    */harness_store/* | harness_store/*)
      if [ "$status" != D ] && [ "$(git diff --numstat "$base"...HEAD -- "$path" | cut -f1)" != 0 ]; then
        problem "$path" "adds entries to the record of build and configuration problems, which accepts new ones. Fix them instead."
      fi ;;
    */harness-rules.properties)
      lowered=$(lowered_levels "$path")
      [ -z "$lowered" ] || problem "$path" "lets the build pass on violations it refused before, or can't be read: $(printf '%s' "$lowered" | tr '\n' ',' | sed 's/,/, /g'). Fix the violations instead." ;;
    */package-info.java)
      before=$(module_rules "$fork" "$path")
      if [ -n "$before" ] && [ "$status" != A ]; then
        after=$(module_rules HEAD "$path")
        [ "$before" = "$after" ] || narrowed "$before" "$after" \
          || problem "$path" "changes the module's boundary rules (allowedDependencies or its type), which lets new dependencies through."
      fi ;;
    */archunit.properties | archunit.properties)
      problem "$path" "changes how the ArchUnit freeze record works." ;;
    */archunit_ignore_patterns.txt | archunit_ignore_patterns.txt)
      if [ "$status" != D ] && [ "$(git diff --numstat "$base"...HEAD -- "$path" | cut -f1)" != 0 ]; then
        problem "$path" "adds patterns that hide ArchUnit violations. Fix the violations instead."
      fi ;;
    */db/migration/*)
      [ "$status" = A ] || problem "$path" "is on the base branch, so it may already have run; Flyway fails when its checksum changes. Add a new migration instead." ;;
    */"$extensions")
      if log_leak_check_registered "$fork" "$path" && ! log_leak_check_registered HEAD "$path"; then
        problem "$path" "stops LogLeakCheck running, so nothing fails on personal data in logs."
      fi ;;
    */src/test/resources/META-INF/spring.factories | src/test/resources/META-INF/spring.factories)
      if [ "$(fresh_entities_registered HEAD "$path")" -lt "$(fresh_entities_registered "$fork" "$path")" ]; then
        problem "$path" "stops FreshEntitiesPerRequest running, so a test that rolls back can pass on a request that fails in production."
      fi ;;
    */junit-platform.properties)
      if log_leak_check_registered "$fork" "${path%/*}/$extensions" && autodetection_on "$fork" "$path" \
        && ! autodetection_on HEAD "$path"; then
        problem "$path" "turns off extension autodetection, which stops LogLeakCheck running."
      fi ;;
    .claude/hooks/* | .github/harness/* | .github/workflows/harness-integrity.yml)
      problem "$path" "is part of the harness's own enforcement." ;;
    .github/workflows/verify.yml | .github/workflows/harness-verify.yml)
      harness_owned "$fork" "$path" && problem "$path" "runs the build on every pull request, so the gates hold for code nobody ran locally." ;;
    .claude/harness.lock)
      [ "$status" = A ] || problem "$path" "lists the files the harness owns, which the file-size check leaves out. Only a rerun of the harness changes it." ;;
    .claude/settings.json | .codex/hooks.json)
      [ -z "$(comm -23 <(hook_entries "$fork" "$path") <(hook_entries HEAD "$path"))" ] \
        || problem "$path" "unregisters a harness hook or narrows when it runs, so agents' changes go unchecked." ;;
    pom.xml | */pom.xml)
      before=$(plugins_block "$fork" "$path")
      [ -z "$before" ] || [ "$before" = "$(plugins_block HEAD "$path")" ] \
        || problem "$path" "changes the harness's plugin block (NullAway, Spotless), which changes what the build accepts." ;;
    gradle/harness.gradle | */gradle/harness.gradle)
      [ "$status" = A ] || problem "$path" "holds the harness's build gates (NullAway, Spotless), so changing it changes what the build accepts." ;;
    build.gradle | */build.gradle | build.gradle.kts | */build.gradle.kts)
      if applies_harness "$fork" "$path" && ! applies_harness HEAD "$path"; then
        problem "$path" "stops applying gradle/harness.gradle, which turns off NullAway and the formatter check."
      fi ;;
    .mvn/jvm.config | */.mvn/jvm.config)
      [ -z "$(comm -23 <(git show "$fork:$path" 2> /dev/null | tr -d '\r' | sort -u) \
        <(git show "HEAD:$path" 2> /dev/null | tr -d '\r' | sort -u))" ] \
        || problem "$path" "removes a JVM option the compiler needs to run Error Prone and NullAway." ;;
    *)
      if [ "$status" != A ] && printf '%s' "${path##*/}" | grep -Eqx "($rule_tests)\.java"; then
        problem "$path" "holds the team's build rules; changing it changes what every build accepts."
      fi ;;
  esac
done < <(git diff --name-status --no-renames "$base"...HEAD) || true

# baseline.py marks the classes NullAway rejects when the harness is adopted. A mark added after that hides the code
# from NullAway, including what is added to the class later.
while IFS= read -r path; do
  problem "$path" "marks code @NullUnmarked, so NullAway skips it. Annotate with @Nullable and handle the null instead."
done < <(git diff --no-renames -U0 "$base"...HEAD -- '*.java' \
  | awk '/^\+\+\+ b\// { file = substr($0, 7) }
         /^\+[^+]/ && /@(org\.jspecify\.annotations\.)?NullUnmarked([^A-Za-z0-9_]|$)/ { print file }' \
  | sort -u) || true

if [ ${#problems[@]} -eq 0 ]; then
  echo "Harness integrity: no protected files changed."
  exit 0
fi

level=error
[ "${HARNESS_RULE_CHANGE:-false}" = true ] && level=warning
for entry in "${problems[@]}"; do
  echo "::$level file=${entry%%$'\t'*}::${entry%%$'\t'*} ${entry#*$'\t'}"
done
if [ "$level" = warning ]; then
  echo "Harness integrity: ${#problems[@]} protected file(s) changed, accepted by the harness-rule-change label."
  exit 0
fi
echo "Harness integrity: ${#problems[@]} protected file(s) changed. If the change is intended, a maintainer adds the" \
  "harness-rule-change label to the pull request."
exit 1
