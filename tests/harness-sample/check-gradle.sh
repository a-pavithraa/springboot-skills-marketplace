#!/usr/bin/env bash
# Applies the team harness to the sample project built with Gradle and proves its gates work there: ./gradlew build
# passes on clean code, each gate fails on a mistake planted for it, the Stop hook and baseline.py work on a real
# build, and the integrity check guards gradle/harness.gradle.
#   check-gradle.sh [groovy|kotlin]     build script DSL (default groovy)
# Gradle comes from $GRADLE (default gradle).
set -euo pipefail
DSL=${1:-groovy}
GRADLE=${GRADLE:-gradle}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
HARNESS="$REPO/plugins/springboot-architecture/skills/spring-boot-team-harness/scripts"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

cp -r "$HERE/project/." "$WORK/"
cd "$WORK"
rm pom.xml
if [ "$DSL" = kotlin ]; then
  BUILD=build.gradle.kts
  printf 'rootProject.name = "shop"\n' > settings.gradle.kts
  cat > build.gradle.kts <<'KTS'
plugins {
    java
    id("org.springframework.boot") version "4.2.1"
    id("io.spring.dependency-management") version "1.1.7"
}

group = "com.acme"
version = "0.0.1-SNAPSHOT"

java {
    toolchain {
        languageVersion = JavaLanguageVersion.of(25)
    }
}

repositories {
    mavenCentral()
}

sourceSets { create("api") }

dependencies {
    implementation(sourceSets["api"].output)
    implementation("org.springframework.boot:spring-boot-starter")
    testImplementation("org.springframework.boot:spring-boot-starter-test")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher")
}

tasks.withType<Test>().configureEach { failFast = true }
KTS
  dependency() { perl -0pi -e "s|(dependencies \\{\\n)|\$1    $1(\"$2\")\\n|" "$BUILD"; }
else
  BUILD=build.gradle
  printf "rootProject.name = 'shop'\n" > settings.gradle
  cat > build.gradle <<'GROOVY'
plugins {
    id 'java'
    id 'org.springframework.boot' version '4.2.1'
    id 'io.spring.dependency-management' version '1.1.7'
}

group = 'com.acme'
version = '0.0.1-SNAPSHOT'

java {
    toolchain {
        languageVersion = JavaLanguageVersion.of(25)
    }
}

repositories {
    mavenCentral()
}

sourceSets { api }

dependencies {
    implementation sourceSets.api.output
    implementation 'org.springframework.boot:spring-boot-starter'
    testImplementation 'org.springframework.boot:spring-boot-starter-test'
    testRuntimeOnly 'org.junit.platform:junit-platform-launcher'
}

tasks.withType(Test).configureEach { failFast = true }
GROOVY
  dependency() { perl -0pi -e "s|(dependencies \\{\\n)|\$1    $1 '$2'\\n|" "$BUILD"; }
fi
# Teams do what these builds do: a source set of their own, as for generated API classes, and a test run that stops at
# the first failure.
mkdir -p src/api/java/com/acme/api
printf 'package com.acme.api;\n\npublic class Api {}\n' > src/api/java/com/acme/api/Api.java
# The hooks and baseline.py call ./gradlew; this one runs the Gradle in use.
printf '#!/usr/bin/env bash\nexec %q "$@"\n' "$(command -v "$GRADLE")" > gradlew && chmod +x gradlew
printf '.gradle/\nbuild/\n' > .gitignore
git init -q && git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm sample
python3 "$HARNESS/apply_harness.py" . --nullaway all --guardrails > apply.log
./gradlew -q spotlessApply
rm apply.log
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm harness

failures=0
pass() { echo "ok   $1"; }
fail() { echo "FAIL $1"; failures=$((failures + 1)); }
reset() { git checkout -q -- . && git clean -qfd -e .gradle -e build; }

# Runs Gradle and expects it to fail with a line matching the pattern.
expect_failure() {
  local name=$1 pattern=$2; shift 2
  if ./gradlew "$@" > out.log 2>&1; then
    fail "$name: build passed"
  elif grep -Eq "$pattern" out.log; then
    pass "$name"
  else
    fail "$name: build failed for another reason"; tail -40 out.log
  fi
  reset
}

if grep -q 'gradle/harness.gradle' "$BUILD"; then pass "$BUILD applies gradle/harness.gradle"; else fail "$BUILD does not apply the script"; fi
# A syntax the next Gradle drops is a warning today, in a build that had none.
if ./gradlew build --warning-mode fail > out.log 2>&1; then pass "clean project: build passes, with no Gradle deprecation"
else fail "clean project: build failed"; tail -60 out.log; fi
reset

if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1 && ! grep -Eq "Not (recorded|checked)" baseline.log; then
  pass "clean project: baseline.py runs every rule and asks for no fix"
else fail "clean project: baseline.py failed or asked for a fix"; tail -30 baseline.log; fi
rm -f baseline.log
reset

mkdir -p src/main/java/com/acme/shop/orders
printf 'package com.acme.shop.orders;\n\npublic class Broken {\n    public String name() {\n        return null;\n    }\n}\n' \
  > src/main/java/com/acme/shop/orders/Broken.java
expect_failure "NullAway: null return" '\.java:[0-9]+: error: \[NullAway\]' compileJava

perl -pi -e 's|return catalog|System.out.println(sku);\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
echo 'CodeRulesTests.codeLogsInsteadOfPrinting=new-only' > src/test/resources/harness-rules.properties
expect_failure "CodeRulesTests: System.out" 'was violated' test --tests '*.CodeRulesTests'

echo "spring.aplication.name=typo" >> src/main/resources/application.properties
expect_failure "ConfigurationKeysTests: unknown key" 'spring\.aplication\.name' test --tests '*.ConfigurationKeysTests'

mkdir -p src/main/java/com/acme/shop/catalog/internal
printf 'package com.acme.shop.catalog.internal;\n\npublic class Discounts {\n    public static int percent() {\n        return 5;\n    }\n}\n' \
  > src/main/java/com/acme/shop/catalog/internal/Discounts.java
perl -pi -e 's|return catalog|int unused = com.acme.shop.catalog.internal.Discounts.percent();\n        return catalog|' \
  src/main/java/com/acme/shop/orders/Orders.java
expect_failure "ModuleBoundariesTests: use of another module's internal package" 'module-boundary violations are new|Violations' \
  test --tests '*.ModuleBoundariesTests'

dependency testImplementation org.springframework.boot:spring-boot-starter-restclient
if ./gradlew test --tests '*.BuildSetupTests' > out.log 2>&1; then
  pass "BuildSetupTests: a test-only HTTP client the application doesn't use is allowed"
else fail "BuildSetupTests: a test-only HTTP client the application doesn't use was rejected"; tail -40 out.log; fi
dependency implementation org.springframework:spring-web
printf 'package com.acme.shop.catalog;\n\nclass PriceFeed {\n    PriceFeed(org.springframework.web.client.RestClient.Builder builder) {}\n}\n' \
  > src/main/java/com/acme/shop/catalog/PriceFeed.java
echo 'BuildSetupTests.bootDependenciesAreNotTestOnly=new-only' > src/test/resources/harness-rules.properties
expect_failure "BuildSetupTests: a test-only HTTP client, read from the Gradle build" \
  "$BUILD: spring-boot-starter-restclient is on the test classpath only" test --tests '*.BuildSetupTests'

if [ "$BUILD" = build.gradle.kts ]; then echo 'tasks.named<Test>("test") { systemProperty("junit.jupiter.execution.parallel.enabled", "true") }' >> "$BUILD"
else echo "tasks.named('test') { systemProperty 'junit.jupiter.execution.parallel.enabled', 'true' }" >> "$BUILD"; fi
expect_failure "BuildSetupTests: a parallel key in a Test task" \
  "$BUILD: test systemProperty junit.jupiter.execution.parallel.enabled wins over" test --tests '*.BuildSetupTests'

# Two rules that can't be recorded fail on it while baseline.py records the others.
if [ "$BUILD" = build.gradle.kts ]; then echo 'tasks.named<Test>("test") { systemProperty("junit.jupiter.execution.parallel.enabled", "true") }' >> "$BUILD"
else echo "tasks.named('test') { systemProperty 'junit.jupiter.execution.parallel.enabled', 'true' }" >> "$BUILD"; fi
if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1 \
  && grep -q "Not recorded (fix these): BuildSetupTests.parallelSettingsLiveInOneFile, CodeRulesTests.springTestsHoldTheContextLock$" \
    baseline.log; then
  pass "baseline.py: runs every rule in a build that stops at the first failure"
else fail "baseline.py: failFast ended the run"; tail -30 baseline.log; fi
rm -f baseline.log
reset

# Another checkout, such as CI, reuses cached test results, and a changed Test task is never taken for unchanged.
other=$(mktemp -d)
if ./gradlew harnessCheck --build-cache > out.log 2>&1 && cp -r . "$other/shop" && rm -rf "$other/shop/build" \
  && (cd "$other/shop" && ./gradlew harnessCheck --build-cache --console=plain) > out.log 2>&1 \
  && grep -q '^> Task :harnessCheck FROM-CACHE' out.log; then
  pass "harnessCheck: another checkout reuses the cached result"
else fail "harnessCheck: another checkout ran it again"; tail -30 out.log; fi
rm -rf "$other"
if [ "$BUILD" = build.gradle.kts ]; then echo 'tasks.named<Test>("test") { systemProperty("junit.jupiter.execution.parallel.enabled", "true") }' >> "$BUILD"
else echo "tasks.named('test') { systemProperty 'junit.jupiter.execution.parallel.enabled', 'true' }" >> "$BUILD"; fi
if ./gradlew harnessCheck > out.log 2>&1; then fail "harnessCheck: a changed Test task counted as up to date"
elif grep -q 'wins over' out.log; then pass "harnessCheck: runs again when a Test task changed"
else fail "harnessCheck: failed for another reason"; tail -30 out.log; fi
reset

perl -pi -e 's|return catalog|System.out.println(sku);\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
echo "spring.aplication.name=typo" >> src/main/resources/application.properties
echo 'CodeRulesTests.codeLogsInsteadOfPrinting=new-only' > src/test/resources/harness-rules.properties
if ./gradlew harnessCheck > out.log 2>&1; then fail "harnessCheck: passed two mistakes"
elif grep -q 'was violated' out.log && grep -q 'spring\.aplication\.name' out.log; then
  pass "harnessCheck: finds both mistakes in a build that stops at the first failure"
else fail "harnessCheck: failFast hid a mistake"; tail -30 out.log; fi
reset

for name in First Second; do
  printf 'package com.acme.shop;\n\nclass %sFailsTests {\n    @org.junit.jupiter.api.Test\n    void fails() {\n        throw new IllegalStateException();\n    }\n}\n' $name \
    > src/test/java/com/acme/shop/${name}FailsTests.java
done
rm -rf build/test-results
PYTHONPATH=$HARNESS python3 -c 'import assess, pathlib, subprocess; subprocess.run(assess.suite_command(pathlib.Path.cwd()))' > out.log 2>&1
if [ "$(ls build/test-results/test/TEST-*FailsTests.xml | wc -l)" -eq 2 ]; then
  pass "assess.py: measures the whole suite of a build that stops at the first failure"
else fail "assess.py: the suite stopped at the first failure"; tail -20 out.log; fi
reset

# --parallel-tests: a Spring test without the lock fails, and a secret logged on a thread of its own names that
# thread and the test running then.
python3 "$HARNESS/apply_harness.py" . --parallel-tests > .git/apply.log
printf 'package com.acme.shop;\n\n@org.springframework.boot.test.context.SpringBootTest\nclass UnlockedTests {\n    @org.junit.jupiter.api.Test\n    void runs() {}\n}\n' \
  > src/test/java/com/acme/shop/UnlockedTests.java
expect_failure "CodeRulesTests: a Spring test without the lock, with tests side by side" \
  'Class <com.acme.shop.UnlockedTests> is a Spring test that holds neither' test --tests '*.CodeRulesTests'
python3 "$HARNESS/apply_harness.py" . --parallel-tests > .git/apply.log
cat > src/test/java/com/acme/shop/StrayLogTests.java <<'JAVA'
package com.acme.shop;

class StrayLogTests {
    @org.junit.jupiter.api.Test
    void logsFromAThreadOfItsOwn() throws InterruptedException {
        Thread stray = new Thread(() -> org.slf4j.LoggerFactory.getLogger(StrayLogTests.class).info("token=abc123"), "stray");
        stray.start();
        stray.join(5000);
    }
}
JAVA
expect_failure "LogLeakCheck: a secret logged on another thread names that thread and the test" 'logged a credential on thread stray while StrayLogTests.logsFromAThreadOfItsOwn' \
  test --tests '*.StrayLogTests'

cat > src/test/java/com/acme/shop/LeakyTests.java <<'JAVA'
package com.acme.shop;

class LeakyTests {
    @org.junit.jupiter.api.Test
    void logsAnEmail() {
        org.slf4j.LoggerFactory.getLogger(LeakyTests.class).info("signed in {}", "person@example.com");
    }
}
JAVA
expect_failure "LogLeakCheck: email in a log line" 'logged an email address' test --tests '*.LeakyTests'

# Integration tests in a source set of their own see the harness's test classes, but not ArchUnit.
# own-source-set block begin
if [ "$BUILD" = build.gradle.kts ]; then cat >> "$BUILD" <<'KTS'

sourceSets.create("integrationTest") {
    compileClasspath += sourceSets.main.get().output + sourceSets.test.get().output
    runtimeClasspath += sourceSets.main.get().output + sourceSets.test.get().output
}

dependencies {
    "integrationTestImplementation"("org.springframework.boot:spring-boot-starter-test")
    "integrationTestRuntimeOnly"("org.junit.platform:junit-platform-launcher")
}

tasks.register<Test>("integrationTest") {
    testClassesDirs = sourceSets["integrationTest"].output.classesDirs
    classpath = sourceSets["integrationTest"].runtimeClasspath
}
KTS
else cat >> "$BUILD" <<'GROOVY'

sourceSets {
    integrationTest {
        compileClasspath += sourceSets.main.output + sourceSets.test.output
        runtimeClasspath += sourceSets.main.output + sourceSets.test.output
    }
}

dependencies {
    integrationTestImplementation 'org.springframework.boot:spring-boot-starter-test'
    integrationTestRuntimeOnly 'org.junit.platform:junit-platform-launcher'
}

tasks.register('integrationTest', Test) {
    testClassesDirs = sourceSets.integrationTest.output.classesDirs
    classpath = sourceSets.integrationTest.runtimeClasspath
}
GROOVY
fi
mkdir -p src/integrationTest/java/com/acme/shop
cat > src/integrationTest/java/com/acme/shop/SignInIT.java <<'JAVA'
package com.acme.shop;

class SignInIT {
    @org.junit.jupiter.api.Test
    void signsIn() {
        org.slf4j.LoggerFactory.getLogger(SignInIT.class).info("signed in {}", 42);
    }
}
JAVA
if ./gradlew integrationTest > out.log 2>&1; then pass "a source set of its own, without ArchUnit: its tests pass"
else fail "a source set of its own, without ArchUnit: its tests fail"; tail -40 out.log; fi
perl -pi -e 's/, 42\)/, "person\@example.com")/' src/integrationTest/java/com/acme/shop/SignInIT.java
expect_failure "LogLeakCheck: email in a log line, in a source set without ArchUnit" 'logged an email address' integrationTest
# own-source-set block end

perl -pi -e 's|    private final Catalog catalog;|  private final Catalog catalog;|' src/main/java/com/acme/shop/orders/Orders.java
expect_failure "Spotless: unformatted code" 'spotless' build -x test

python3 "$HARNESS/apply_harness.py" . > .git/apply.log
if [ -z "$(git status --porcelain)" ]; then pass "rerunning apply_harness.py changes nothing"
else fail "rerunning apply_harness.py changed files"; git status --porcelain; cat .git/apply.log; fi
reset

hook() {  # [--session-start] [stop_hook_active]; fails when the hook blocks the turn
  local args=() active=false
  [ "${1:-}" = --session-start ] && { args=(--session-start); shift; }
  [ -n "${1:-}" ] && active=$1
  printf '{"session_id":"e2e","stop_hook_active":%s}' "$active" \
    | CLAUDE_PROJECT_DIR="$WORK" bash .claude/hooks/verify-on-stop.sh "${args[@]}" > hook.out 2>&1 \
    && ! grep -q '^{"decision":"block"' hook.out
}
hook --session-start
perl -0pi -e 's|(public BigDecimal total\(String sku, int quantity\) \{\n)|    \@org.springframework.scheduling.annotation.Async\n    public void warm() {}\n\n$1        warm();\n|' \
  src/main/java/com/acme/shop/orders/Orders.java
printf 'package com.acme.shop.orders;\npublic class Spare {   int   x;}\n' > src/main/java/com/acme/shop/orders/Spare.java
if hook; then fail "Stop hook: passed a class that calls its own @Async method"; cat hook.out
elif grep -q "skips the proxy, so @Async does nothing" hook.out; then pass "Stop hook: blocks a self-invoked @Async method"
else fail "Stop hook: blocked for another reason"; tail -30 hook.out; fi
if grep -q '^    int x;' src/main/java/com/acme/shop/orders/Spare.java && git diff --quiet -- src/main/java/com/acme/shop/catalog; then
  pass "Stop hook: formats the session's files and no others"
else fail "Stop hook: did not format only the session's files"; cat src/main/java/com/acme/shop/orders/Spare.java; fi
perl -0pi -e 's|        warm\(\);\n||' src/main/java/com/acme/shop/orders/Orders.java
perl -0pi -e 's|    \@org.springframework.scheduling.annotation.Async\n    public void warm\(\) \{\}\n\n||' src/main/java/com/acme/shop/orders/Orders.java
if hook true; then pass "Stop hook: lets the fixed code through"; else fail "Stop hook: blocked the fixed code"; tail -30 hook.out; fi
rm -f hook.out
reset

# Existing code that breaks the rules: baseline.py records it, the build passes, and new violations still fail.
mkdir -p src/main/java/com/acme/shop/catalog/internal
printf 'package com.acme.shop.catalog;\n\npublic class Legacy {\n    public String name() {\n        return null;\n    }\n}\n' \
  > src/main/java/com/acme/shop/catalog/Legacy.java
perl -pi -e 's|return catalog|System.out.println(sku);\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
printf 'package com.acme.shop.catalog.internal;\n\npublic class Discounts {\n    public static int percent() {\n        return 5;\n    }\n\n    public static int cap() {\n        return 50;\n    }\n}\n' \
  > src/main/java/com/acme/shop/catalog/internal/Discounts.java
perl -pi -e 's|return catalog|int legacy = com.acme.shop.catalog.internal.Discounts.percent();\n        return catalog|' \
  src/main/java/com/acme/shop/orders/Orders.java
echo 'spring.aplication.name=shop' >> src/main/resources/application.properties
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm legacy
if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1 && grep -q "marked @NullUnmarked in 1 files: 0 whole classes, 1 methods" baseline.log \
  && grep -q "recorded 1 module-boundary violations" baseline.log; then
  pass "baseline.py: marks the legacy method and records the legacy violations"
else fail "baseline.py failed"; tail -30 baseline.log; fi
rm -f baseline.log
if [ "$(cat src/test/resources/harness_store/*.txt)" = "src/main/resources/application.properties|spring.aplication.name|undefined" ]; then
  pass "baseline.py: records a configuration problem under its source file"
else fail "baseline.py: the build and configuration record is wrong"; head -50 src/test/resources/harness_store/*; fi
if ./gradlew build > out.log 2>&1; then pass "baseline: build passes on the legacy code"
else fail "baseline: build failed on the legacy code"; tail -60 out.log; fi
rm -f out.log
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm baseline
if grep -qx CodeRulesTests.timeComesFromAClock build/harness-rules-ran.txt \
  && grep -qx ModuleBoundariesTests.modulesRespectTheirBoundaries build/harness-rules-ran.txt; then
  pass "baseline.py: lists the rules it checked"
else fail "baseline.py: the list of checked rules is wrong"; cat build/harness-rules-ran.txt; fi
for build in build.gradle build.gradle.kts; do
  if [ -f $build ]; then printf 'tasks.named("test") { enabled = false }\n' >> $build; fi
done
if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1; then fail "baseline.py: passed a build that skips its tests, on old records"
elif grep -q "didn't run, so nothing shows what they would find" baseline.log; then
  pass "baseline.py: a build that skips its tests proves nothing, whatever is already recorded"
else fail "baseline.py: a build that skips its tests failed for another reason"; tail -30 baseline.log; fi
rm -f baseline.log
reset
printf 'package com.acme.shop.orders;\n\nclass Sizes {\n    static boolean same(Integer first, Integer second) {\n        return first == second;\n    }\n}\n' \
  > src/main/java/com/acme/shop/orders/Sizes.java
if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1 \
  && grep -q '^src/main/java/com/acme/shop/orders/Sizes.java:5: error: \[BoxedPrimitiveEquality\]' baseline.log; then
  pass "baseline.py: lists an error of Error Prone's to fix, and records the rest"
else fail "baseline.py: stopped at an error of Error Prone's, or hid it"; tail -30 baseline.log; fi
rm -f baseline.log
expect_failure "Error Prone: two boxed numbers compared with ==" 'error: \[BoxedPrimitiveEquality\]' compileJava
base=$(git rev-parse HEAD)
echo 'CodeRulesTests.codeLogsInsteadOfPrinting=error' > src/test/resources/harness-rules.properties
expect_failure "choices: at error a recorded violation fails" 'was violated' test --tests '*.CodeRulesTests'
echo 'CodeRulesTests.codeLogsInsteadOfPrinting=warn' > src/test/resources/harness-rules.properties
if GITHUB_STEP_SUMMARY=$PWD/build/summary.md ./gradlew test --tests '*.CodeRulesTests' > out.log 2>&1 \
  && grep -q '^.WARNING. harness: CodeRulesTests.codeLogsInsteadOfPrinting: 1 to decide on' out.log \
  && [ "$(grep -c '^::warning title=Team harness::' out.log)" -eq 1 ] \
  && grep -q 'Method <com.acme.shop.orders.Orders' build/summary.md \
  && grep -q 'Method <com.acme.shop.orders.Orders' build/harness-warnings/test/CodeRulesTests.codeLogsInsteadOfPrinting.txt; then
  pass "warnings: shown after the tests, in a file and on GitHub"
else fail "warnings: not shown"; tail -30 out.log; ls -R build/harness-warnings; fi
reset
perl -pi -e 's|return catalog|System.out.println(quantity);\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
echo 'CodeRulesTests.codeLogsInsteadOfPrinting=new-only' > src/test/resources/harness-rules.properties
expect_failure "baseline: a new violation still fails" 'was violated' test --tests '*.CodeRulesTests'
perl -pi -e 's|return catalog|int fresh = com.acme.shop.catalog.internal.Discounts.cap();\n        return catalog|' \
  src/main/java/com/acme/shop/orders/Orders.java
expect_failure "baseline: a new boundary violation still fails" '1 module-boundary violations are new' \
  test --tests '*.ModuleBoundariesTests'

perl -pi -e 's|option\("NullAway:JSpecifyMode", "true"\)|option("NullAway:JSpecifyMode", "false")|' gradle/harness.gradle
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "weaken the gates"
if bash .github/harness/check-protected.sh "$base" > out.log; then fail "integrity check: accepted a change to gradle/harness.gradle"; cat out.log
elif grep -q "::error file=gradle/harness.gradle::" out.log; then pass "integrity check: refuses a change to gradle/harness.gradle"
else fail "integrity check: failed for another reason"; cat out.log; fi
rm -f out.log

# The move-code skill's OpenRewrite init script, as the skill gives it to the agent.
tmp=$(mktemp -d)
cat > "$tmp/move.yml" <<'YAML'
type: specs.openrewrite.org/v1beta/recipe
name: local.Move
recipeList:
  - org.openrewrite.java.ChangeType:
      oldFullyQualifiedTypeName: com.acme.shop.orders.Orders
      newFullyQualifiedTypeName: com.acme.shop.orders.sales.Orders
YAML
sed -n '/^   ```groovy$/,/^   ```$/p' "$REPO/plugins/springboot-architecture/skills/move-code/SKILL.md" | sed '1d;$d; s/^   //' > "$tmp/rewrite.gradle"
if ./gradlew -q rewriteDryRun --init-script "$tmp/rewrite.gradle" -DmoveRecipe="$tmp/move.yml" > out.log 2>&1 \
  && grep -q "com.acme.shop.orders.sales" build/reports/rewrite/rewrite.patch; then
  pass "move-code: the init script previews the move without changing the build"
else fail "move-code: the init script dry run failed"; tail -30 out.log; fi
rm -rf "$tmp" out.log

# A team that adopts some parts gets no formatter, and the build still configures and runs the rules it has.
partial=$(mktemp -d)
git archive "$(git rev-list --max-parents=0 HEAD)" | tar -x -C "$partial"
if (
  cd "$partial" && git init -q \
    && python3 "$HARNESS/apply_harness.py" . --areas modules,correctness \
    && ! grep -q "SpotlessPlugin" gradle/harness.gradle \
    && ./gradlew harnessCheck
) > out.log 2>&1; then pass "--areas: no formatter is added, and the rules run"
else fail "--areas: a formatter was added or the rules failed"; tail -40 out.log; fi
rm -rf "$partial" out.log

# A build that fails on warnings, with code that Error Prone only warns about.
strict=$(mktemp -d)
git archive "$(git rev-list --max-parents=0 HEAD)" | tar -x -C "$strict"
if (
  cd "$strict" && git init -q
  if [ "$DSL" = kotlin ]; then echo 'tasks.withType<JavaCompile>().configureEach { options.compilerArgs.add("-Werror") }' >> "$BUILD"
  else echo "tasks.withType(JavaCompile).configureEach { options.compilerArgs << '-Werror' }" >> "$BUILD"; fi
  printf 'package com.acme.shop.orders;\n\nclass Sizes {\n    static int size(String text) {\n        int spare = 3;\n        return text.length();\n    }\n}\n' \
    > src/main/java/com/acme/shop/orders/Sizes.java
  python3 "$HARNESS/apply_harness.py" . --nullaway all && python3 "$HARNESS/baseline.py" . && ./gradlew -q compileJava --rerun
) > out.log 2>&1; then pass "a build that fails on warnings still compiles with the harness"
else fail "a build that fails on warnings doesn't compile with the harness"; tail -40 out.log; fi
rm -rf "$strict" out.log

echo
if [ "$failures" -eq 0 ]; then echo "All Gradle harness checks passed ($DSL DSL)."; else echo "$failures Gradle harness check(s) failed ($DSL DSL)."; exit 1; fi
