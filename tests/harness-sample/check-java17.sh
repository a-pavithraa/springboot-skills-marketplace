#!/usr/bin/env bash
# Applies the team harness to the sample project set to Java 17 and proves it works on JDK 17, where Error Prone
# can't run: the install leaves NullAway out and says why, CI and AGENTS.md name JDK 17, verify passes, a rule gate
# still fails on a planted mistake, baseline.py runs, and a rerun changes nothing.
#   check-java17.sh     run it on JDK 17
# Maven comes from $MVN (default mvn).
set -euo pipefail
MVN=${MVN:-mvn}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
HARNESS="$REPO/plugins/springboot-architecture/skills/spring-boot-team-harness/scripts"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
cp -r "$HERE/project/." "$WORK/"
cd "$WORK"
perl -pi -e 's|<java.version>\d+</java.version>|<java.version>17</java.version>|' pom.xml
printf '#!/usr/bin/env bash\nexec %q "$@"\n' "$(command -v "$MVN")" > mvnw && chmod +x mvnw
git init -q && echo target/ > .git/info/exclude
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm sample
failures=0
pass() { echo "ok   $1"; }
fail() { echo "FAIL $1"; failures=$((failures + 1)); }

python3 "$HARNESS/apply_harness.py" . > .git/apply.log 2>&1
if grep -q "left NullAway out: the build targets Java 17" .git/apply.log; then pass "install: says it left NullAway out"
else fail "install: no note on NullAway"; cat .git/apply.log; fi
if grep -qE "ErrorProne|NullAway|error-prone" pom.xml || [ -e .mvn/jvm.config ]; then fail "install: Error Prone added"
else pass "install: no Error Prone or NullAway in the build"; fi
if grep -q 'java-version: "17"' .github/workflows/verify.yml && grep -q "built on JDK 17\." AGENTS.md; then
  pass "install: CI and AGENTS.md name JDK 17"
else fail "install: CI or AGENTS.md names another JDK"; fi
"$MVN" -B -q spotless:apply > /dev/null 2>&1
git add -A > /dev/null && git -c user.name=ci -c user.email=ci@example.com commit -qm harness

if "$MVN" -B verify > .git/out.log 2>&1; then pass "clean project: verify passes on JDK 17"
else fail "clean project: verify failed"; tail -60 .git/out.log; fi
python3 "$HARNESS/apply_harness.py" . > .git/apply.log 2>&1
if [ -z "$(git status --porcelain)" ]; then pass "rerunning apply_harness.py changes nothing"
else fail "a rerun changed files"; git status --porcelain; fi
if python3 "$HARNESS/baseline.py" . > .git/baseline.log 2>&1; then pass "baseline.py runs without NullAway"
else fail "baseline.py failed"; tail -30 .git/baseline.log; fi
git checkout -q -- . && git clean -qfd

perl -pi -e 's|return catalog|System.out.println(sku);\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
mkdir -p src/test/resources
echo 'CodeRulesTests.codeLogsInsteadOfPrinting=new-only' > src/test/resources/harness-rules.properties
if "$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > .git/out.log 2>&1; then
  fail "CodeRulesTests: System.out passed"
elif grep -q "codeLogsInsteadOfPrinting" .git/out.log; then pass "CodeRulesTests: fails on System.out"
else fail "CodeRulesTests: failed for another reason"; tail -40 .git/out.log; fi
git checkout -q -- . && git clean -qfd

# Boot turns virtual threads on only from Java 21, so here its scheduler keeps one thread for every job.
printf 'package com.acme.shop.orders;\n\nimport org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n\n@Component\nclass Jobs {\n    @Scheduled(fixedRate = 60000)\n    void prices() {}\n\n    @Scheduled(cron = "0 0 * * * *")\n    void stock() {}\n}\n' \
  > src/main/java/com/acme/shop/orders/Jobs.java
mkdir -p src/test/resources
echo 'BuildSetupTests.scheduledJobsDontShareOneThread=new-only' > src/test/resources/harness-rules.properties
printf 'spring.threads.virtual.enabled=true\n' >> src/main/resources/application.properties
if "$MVN" -B test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false > .git/out.log 2>&1; then
  fail "BuildSetupTests: virtual threads passed for two jobs on Java 17"
elif grep -q "runs them all on one scheduler thread" .git/out.log && ! grep -q "or spring.threads.virtual.enabled=true" .git/out.log; then
  pass "BuildSetupTests: virtual threads don't count on Java 17"
else fail "BuildSetupTests: failed for another reason"; tail -40 .git/out.log; fi

if [ "$failures" -eq 0 ]; then echo "The harness works without NullAway (JDK $(java -version 2>&1 | grep -v "Picked up" | head -1))"
else echo "$failures check(s) failed"; exit 1; fi
