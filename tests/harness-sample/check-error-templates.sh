#!/usr/bin/env bash
# Runs the error templates of creating-springboot-projects, in their own text, behind a real server and in front of
# another service that fails in every way it can, and checks what the client gets: the status, no word of the other
# service's answer, and a retry only where one can help.
#   check-error-templates.sh
# Maven comes from $MVN (default mvn), Python from $PYTHON (default python3). JDK 21 or later; no Docker.
set -euo pipefail
MVN=${MVN:-mvn}
PYTHON=${PYTHON:-python3}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
TEMPLATES="$REPO/plugins/springboot-architecture/skills/creating-springboot-projects/assets"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

dependency() {  # <artifactId> [scope]
  starter=$1 scope=${2:-compile} perl -0pi -e \
    's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>$ENV{starter}</artifactId><scope>$ENV{scope}</scope></dependency>|' pom.xml
}
from_template() {
  "$PYTHON" "$HERE/materialize.py" "$TEMPLATES/$1.java" src/main/java \
    PACKAGE=com.acme.shop MODULE=products NAME=Product name=products > /dev/null
}
check() {  # <what it proves> <Maven arguments>
  local name=$1; shift
  # Maven also succeeds when told to skip the tests, such as by MAVEN_ARGS: a test run counts once it names its tests.
  if "$MVN" -B "$@" > out.log 2>&1 && { [ "$1" != test ] || grep -qE "Tests run: [1-9][0-9]*, .*Skipped: 0$" out.log; }
  then echo "ok   $name"
  else echo "FAIL $name"; grep -E "^\[ERROR\]" out.log | head -60 | grep . || tail -40 out.log; fi
}
project() {  # <folder>: the sample with the error handler and what it needs
  cp -r "$HERE/project/." "$WORK/$1/"
  cd "$WORK/$1"
  rm -r src/test/java/com/acme/shop/*  # the sample's own tests need Spring Modulith
  for starter in webmvc validation restclient; do dependency "spring-boot-starter-$starter"; done
  dependency spring-boot-resttestclient test
  from_template exception-handler
}
handler=src/main/java/com/acme/shop/config/GlobalExceptionHandler.java

# A project without Spring Security follows the template's instruction: no security method, no security imports.
without_security() {
  project without-security
  perl -0pi -e 's|^import org\.springframework\.security\..*\n||mg; s|    /\*\*(?:(?!\*/).)*?\*/\s+\@ExceptionHandler\(\{AccessDeniedException.*?\n    \}\n\n||s' $handler
  check "without Spring Security, the handler compiles once its security method is gone" -q compile
}
error_handler() {
  project error-handler
  dependency spring-boot-starter-security
  cp "$HERE/error-templates/OpenSecurity.java" "$HERE/error-templates/ErrorHandlerTests.java" src/test/java/com/acme/shop/
  check "each kind of failure reaches the client with the right status and fields" test -Dtest=ErrorHandlerTests
}
calls() {  # <folder> <HTTP client> [a starter that brings it]
  project "$1"
  [ -z "${3:-}" ] || dependency "$3"
  dependency spring-boot-starter-security
  from_template http-service-client
  from_template resilience-service
  rm src/main/java/com/acme/shop/config/CustomClientConfig.java  # the other way to declare the same client
  cp "$HERE/error-templates/OpenSecurity.java" "$HERE/error-templates/CallFailureTests.java" src/test/java/com/acme/shop/
  check "with $2, another service's failure becomes this service's own answer, retried only when it can pass" \
    test -Dtest=CallFailureTests -Dhttp.client="$2"
}
calls_jdk() { calls calls-jdk Java-http-client; }
# Spring Boot prefers Reactor Netty to the JDK's client as soon as WebClient brings it in. Its timeouts look different.
calls_netty() { calls calls-netty ReactorNetty spring-boot-starter-webclient; }

# Side by side, each in a project of its own. One that stops before its check prints no "ok".
jobs=(without_security error_handler calls_jdk calls_netty)
for job in "${jobs[@]}"; do
  mkdir "$WORK/$(echo "$job" | tr _ -)"
  "$job" > "$WORK/$job.txt" 2>&1 &
done
wait
failures=0
for job in "${jobs[@]}"; do
  cat "$WORK/$job.txt"
  grep -q "^ok " "$WORK/$job.txt" || { failures=$((failures + 1)); grep -q "^FAIL" "$WORK/$job.txt" || echo "FAIL $job stopped early"; }
done
[ "$failures" -eq 0 ] || { echo "$failures check(s) failed"; exit 1; }
