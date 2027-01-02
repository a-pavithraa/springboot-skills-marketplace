#!/usr/bin/env bash
# Applies the team harness to the sample project and proves its gates work on the JDK in use:
# ./mvnw verify passes on clean code, and each gate fails on a mistake planted for it.
#   check.sh [all|marked]     NullAway mode passed to apply_harness.py --nullaway (default all);
#                             marked skips the rule checks, which don't depend on the mode (in Docker about 4 min, all about 11)
# Maven comes from $MVN (default mvn); extra Maven options can go in MAVEN_ARGS.
set -euo pipefail
MODE=${1:-all}
MVN=${MVN:-mvn}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
HARNESS="$REPO/plugins/springboot-architecture/skills/spring-boot-team-harness/scripts"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

cp -r "$HERE/project/." "$WORK/"
cd "$WORK"
# The hooks and baseline.py call ./mvnw; this one runs the Maven in use.
printf '#!/usr/bin/env bash\nexec %q "$@"\n' "$(command -v "$MVN")" > mvnw && chmod +x mvnw
git init -q && git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm sample
python3 "$HARNESS/apply_harness.py" . --nullaway "$MODE" --guardrails --observability
"$MVN" -B -q spotless:apply
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm harness

failures=0
pass() { echo "ok   $1"; }
fail() { echo "FAIL $1"; failures=$((failures + 1)); }
reset() { git checkout -q -- . && git clean -qfd; }

# Runs Maven and expects it to fail with a line matching the pattern.
expect_failure() {
  local name=$1 pattern=$2; shift 2
  if "$MVN" -B "$@" > out.log 2>&1; then
    fail "$name: build passed"
  elif grep -Eq "$pattern" out.log; then
    pass "$name"
  else
    fail "$name: build failed for another reason"; tail -40 out.log
  fi
  reset
}

# Mistakes for different rules share one build: it must fail with a line matching each check's pattern.
expect_failures() {  # Maven arguments, --, then name and pattern pairs
  local args=()
  while [ "$1" != -- ]; do args+=("$1"); shift; done
  shift
  if "$MVN" -B "${args[@]}" > out.log 2>&1; then
    while [ $# -gt 0 ]; do fail "$1: build passed"; shift 2; done
  else
    local missed=0
    while [ $# -gt 0 ]; do
      if grep -Eq "$2" out.log; then pass "$1"; else fail "$1: no line matched"; missed=1; fi
      shift 2
    done
    [ "$missed" -eq 0 ] || tail -40 out.log
  fi
  reset
}

# Allowed variants for different rules share one build: it must pass. A check fails when its pattern, what its rule
# prints on a wrong rejection, appears; a failure none of them explains fails them all.
expect_passes() {  # Maven arguments, --, then name and pattern pairs
  local args=()
  while [ "$1" != -- ]; do args+=("$1"); shift; done
  shift
  if "$MVN" -B "${args[@]}" > out.log 2>&1; then
    while [ $# -gt 0 ]; do pass "$1"; shift 2; done
  else
    local explained=0 pairs=("$@")
    while [ $# -gt 0 ]; do
      if grep -Eq "$2" out.log; then fail "$1: rejected"; explained=1; fi
      shift 2
    done
    if [ "$explained" -eq 0 ]; then
      set -- "${pairs[@]}"
      while [ $# -gt 0 ]; do fail "$1: build failed for another reason"; shift 2; done
    fi
    tail -40 out.log
  fi
  reset
}

if "$MVN" -B verify > out.log 2>&1; then pass "clean project: verify passes"; else fail "clean project: verify failed"; tail -60 out.log; fi
reset

null_return() {  # package, class
  mkdir -p "src/main/java/com/acme/shop/$1"
  printf 'package com.acme.shop.%s;\n\npublic class %s {\n    public String name() {\n        return null;\n    }\n}\n' "$1" "$2" \
    > "src/main/java/com/acme/shop/$1/$2.java"
}

null_return catalog Broken
expect_failure "NullAway: null return in a @NullMarked package" '\[NullAway\]' compile

null_return orders Broken
if [ "$MODE" = marked ]; then
  if "$MVN" -B compile > out.log 2>&1; then pass "NullAway marked: package without @NullMarked is not checked"
  else fail "NullAway marked: unmarked package was checked"; tail -40 out.log; fi
  reset
else
  expect_failure "NullAway all: null return in a package without @NullMarked" '\[NullAway\]' compile
fi

# The rule checks below behave the same in both NullAway modes, so marked mode skips them: it differs only in
# what NullAway checks, which the checks above and the rest of the cycle cover.
if [ "$MODE" = all ]; then
# Most rules only advise. Here each has to fail the build, so that a mistake it misses shows.
rule_choices=$(git ls-files 'src/test/java/*/RuleChoices.java')
advised=$(sed -n '/ ADVISED = /,/);/p' "$rule_choices" | grep -oE '"[^"]+"' | tr -d '"')
[ "$(echo "$advised" | wc -l)" -gt 40 ] || fail "the rules that only advise weren't found"
echo "$advised" | sed 's/$/=new-only/' > src/test/resources/harness-rules.properties
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "every rule fails the build"
perl -pi -e 's|return catalog|System.out.println(sku);\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
expect_failure "CodeRulesTests: System.out" 'CodeRulesTests' test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false

# A generator's output compiles beside the team's code; the rules name it from its source under target/generated-sources.
printf 'package com.acme.shop.orders;\n\npublic class OrderDto {\n    public void print() {\n        System.out.println("dto");\n    }\n}\n' \
  > src/main/java/com/acme/shop/orders/OrderDto.java
mkdir -p target/generated-sources/openapi/com/acme/shop/orders
cp src/main/java/com/acme/shop/orders/OrderDto.java target/generated-sources/openapi/com/acme/shop/orders/
if "$MVN" -B test -Dtest=CodeRulesTests,UnusedCodeTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  pass "CodeRulesTests: generated sources are left out"
else
  fail "CodeRulesTests: a rule fired on generated sources"; tail -40 out.log
fi
rm -rf target/generated-sources/openapi
reset

# One build with a mistake for each of the remaining code rules; every rule's test must fail.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-webmvc</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-tx</artifactId></dependency>\n    <dependency><groupId>jakarta.persistence</groupId><artifactId>jakarta.persistence-api</artifactId></dependency>|' pom.xml
cat > src/main/java/com/acme/shop/orders/Shipping.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.http.HttpStatus;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.client.RestClient;
import org.springframework.web.server.ResponseStatusException;

@Service
public class Shipping {
    private final RestClient carrier = RestClient.create();

    @Transactional
    public void book() {
        carrier.post().uri("/bookings").retrieve().toBodilessEntity();
    }

    @Transactional
    private void cancel() {}

    @Transactional
    public void rebook(Dispatch dispatch) {
        dispatch.send();
    }

    public void resend(TransactionTemplate transactions, Dispatch dispatch) {
        carrier.get().uri("/status").retrieve().toBodilessEntity();
        transactions.executeWithoutResult(status -> dispatch.send());
    }

    public void track(TransactionTemplate transactions, Dispatch dispatch) {
        Runnable notifyCarrier = () -> dispatch.send();
        notifyCarrier.run();
        transactions.executeWithoutResult(status -> {});
    }

    public void announce(TransactionTemplate transactions, java.util.Optional<Dispatch> dispatch) {
        transactions.execute(status -> dispatch).ifPresent(Dispatch::send);
    }

    public void collect(TransactionTemplate transactions) {
        transactions.executeWithoutResult(
                this::ask);
    }

    private void ask(org.springframework.transaction.TransactionStatus status) {
        carrier.get().uri("/pickup").retrieve().toBodilessEntity();
    }

    @Scheduled(fixedDelay = 60000)
    public void poll() {}

    @Deprecated
    public void bookOld() {}

    public void refuse() {
        throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/Dispatch.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class Dispatch {
    private final RestClient carrier = RestClient.builder().baseUrl("https://carrier.example.com").build();

    public void send() {
        carrier.post().uri("/pickups").retrieve().toBodilessEntity();
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/Tracking.java <<'JAVA'
package com.acme.shop.orders;

import java.net.URI;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.WebSocket;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientResponseException;
import org.springframework.web.service.annotation.PostExchange;

@Service
@Transactional
public class Tracking {
    @Transactional(propagation = Propagation.NOT_SUPPORTED)
    public void follow(Dispatch dispatch) {
        dispatch.send();
    }

    @Transactional(propagation = Propagation.NEVER)
    public void locate(Dispatch dispatch) {
        dispatch.send();
    }

    @Transactional(propagation = Propagation.NOT_SUPPORTED)
    public void confirm(TransactionTemplate transactions, Dispatch dispatch) {
        transactions.executeWithoutResult(status -> dispatch.send());
    }

    public void stop(Dispatch dispatch) {
        dispatch.send();
    }

    public void open(Parcels parcels) {
        parcels.create();
    }

    public void hand(java.util.Optional<Dispatch> dispatch) {
        dispatch.ifPresent(this::pass);
    }

    private void pass(Dispatch dispatch) {
        dispatch.send();
    }

    public void fetch(java.util.Optional<Parcels> parcels) {
        parcels.ifPresent(Parcels::create);
    }

    public java.util.Optional<String> body(java.util.Optional<HttpResponse<String>> answer) {
        return answer.map(HttpResponse::body);
    }

    public String read(HttpResponse<String> answer) {
        return answer.body() + answer.headers().firstValue("ETag");
    }

    public RestClient prepare(RestClient carrier) {
        return carrier.mutate().defaultHeader("X-Desk", "2").build();
    }

    public WebSocket listen(WebSocket.Builder builder, WebSocket.Listener listener) {
        return builder.buildAsync(URI.create("wss://carrier.example.com"), listener).join();
    }

    public String explain(RestClientResponseException answer) {
        HttpRequest request = HttpRequest.newBuilder(URI.create("https://carrier.example.com")).build();
        return request.uri() + answer.getResponseBodyAsString();
    }

    interface Parcels {
        @PostExchange("/parcels")
        void create();
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/Labels.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.stereotype.Component;

@Component
class Labels {
    private final Dispatch dispatch;
    private final int copies;

    Labels(Dispatch dispatch) {
        this(dispatch, 1);
    }

    Labels(Dispatch dispatch, int copies) {
        this.dispatch = dispatch;
        this.copies = copies;
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/Parcel.java <<'JAVA'
package com.acme.shop.orders;

import jakarta.persistence.AttributeConverter;
import jakarta.persistence.Converter;
import jakarta.persistence.Entity;
import jakarta.persistence.Enumerated;
import jakarta.persistence.Id;
import jakarta.persistence.ManyToOne;
import java.util.Comparator;
import java.util.Set;
import org.jspecify.annotations.Nullable;

@Entity
public class Parcel {
    @Id
    @Nullable Long id;

    @ManyToOne
    @Nullable Parcel container;

    Size size = Size.SMALL;

    Set<Size> sizes = Set.of();

    Grade grade = Grade.FIRST;

    Set<Grade> grades = Set.of();

    Shade shade = Shade.DARK;

    @Enumerated
    Grade firstGrade = Grade.FIRST;

    public enum Size {
        SMALL
    }

    public enum Grade {
        FIRST
    }

    public enum Shade {
        DARK
    }

    abstract static class NameConverter<D, E> implements AttributeConverter<E, D> {}

    @Converter(autoApply = true)
    static class ShadeConverter extends NameConverter<String, Shade> {
        @Override
        public String convertToDatabaseColumn(Shade shade) {
            return shade.name();
        }

        @Override
        public Shade convertToEntityAttribute(String name) {
            return Shade.valueOf(name);
        }
    }

    /** For Grade: that it also compares sizes says nothing about how a size is stored. */
    @Converter(autoApply = true)
    static class GradeConverter implements AttributeConverter<Grade, String>, Comparator<Size> {
        @Override
        public int compare(Size one, Size other) {
            return one.compareTo(other);
        }

        @Override
        public String convertToDatabaseColumn(Grade grade) {
            return grade.name();
        }

        @Override
        public Grade convertToEntityAttribute(String name) {
            return Grade.valueOf(name);
        }
    }

    @Converter(autoApply = true)
    static class GradesConverter implements AttributeConverter<Set<Grade>, String> {
        @Override
        public String convertToDatabaseColumn(Set<Grade> grades) {
            return "";
        }

        @Override
        public Set<Grade> convertToEntityAttribute(String names) {
            return Set.of();
        }
    }

    @Converter
    static class SizeConverter implements AttributeConverter<Size, String> {
        @Override
        public String convertToDatabaseColumn(Size size) {
            return size.name();
        }

        @Override
        public Size convertToEntityAttribute(String name) {
            return Size.valueOf(name);
        }
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/CatchAll.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

@RestControllerAdvice
class CatchAll {
    @ExceptionHandler(Exception.class)
    String handle(Exception e) {
        return String.valueOf(e.getMessage());
    }

    @ExceptionHandler({IllegalArgumentException.class, IllegalStateException.class})
    String refused(RuntimeException e) {
        return String.valueOf(e.getMessage());
    }

    static String trace(Throwable failure) {
        java.io.StringWriter text = new java.io.StringWriter();
        failure.printStackTrace(new java.io.PrintWriter(text));
        return text.toString();
    }

    static void dump(Throwable failure) {
        failure.printStackTrace(new java.io.PrintWriter(System.err, true));
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/ProblemAdvice.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.http.ProblemDetail;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.servlet.mvc.method.annotation.ResponseEntityExceptionHandler;

@RestControllerAdvice
class ProblemAdvice extends ResponseEntityExceptionHandler {
    @ExceptionHandler(Exception.class)
    ProblemDetail unexpected(Exception e) {
        return ProblemDetail.forStatus(500);
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/ParcelStore.java <<'JAVA'
package com.acme.shop.orders;

public interface ParcelStore {
    int count();
}
JAVA
cat > src/main/java/com/acme/shop/orders/JdbcParcelStore.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.stereotype.Repository;

@Repository
class JdbcParcelStore implements ParcelStore {
    @Override
    public int count() {
        return 0;
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/ParcelController.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
class ParcelController {
    private final ParcelStore parcels;

    ParcelController(ParcelStore parcels) {
        this.parcels = parcels;
    }

    @GetMapping("/parcels/count")
    int count() {
        return parcels.count();
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/ReportController.java <<'JAVA'
package com.acme.shop.orders;

import javax.sql.DataSource;
import org.springframework.web.bind.annotation.RestController;

@RestController
class ReportController {
    private final DataSource db;

    ReportController(DataSource db) {
        this.db = db;
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/RefundController.java <<'JAVA'
package com.acme.shop.orders;

import java.time.Instant;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
class RefundController {
    @GetMapping("/refunds/latest")
    String latest() {
        return Instant.now().toString();
    }

    @ExceptionHandler(IllegalStateException.class)
    String refused() {
        return "refused";
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/ClockConfig.java <<'JAVA'
package com.acme.shop.orders;

import java.time.Clock;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
class ClockConfig {
    @Bean
    Clock clock() {
        return Clock.systemUTC();
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/Ledger.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;

@Service
public class Ledger {
    public void close() {
        post();
    }

    public void closeAll(java.util.List<String> accounts) {
        accounts.forEach(this::closeOne);
    }

    public void closeLater(TransactionTemplate transactions, java.util.List<String> accounts) {
        transactions.executeWithoutResult(status -> {});
        accounts.forEach(this::closeOne);
    }

    @Transactional
    public void settleAll(java.util.List<String> accounts) {
        accounts.forEach(this::closeOne);
    }

    @Transactional
    public void closeOne(String account) {}

    public void carryOver(TransactionTemplate transactions) {
        transactions.executeWithoutResult(status -> post());
    }

    public void correct(TransactionTemplate transactions) {
        transactions.executeWithoutResult(status -> journal());
    }

    public void reopen(TransactionTemplate transactions) {
        transactions.executeWithoutResult(status -> {});
        post();
    }

    @Async
    public void export() {
        export("all");
    }

    @Async
    public void export(String account) {}

    @Async
    public void archive() {
        export("old");
    }

    @Transactional
    public void settle() {
        balance();
        post();
    }

    @Transactional(readOnly = true)
    public void audit() {
        post();
    }

    @Transactional
    public void reverse() {
        journal();
    }

    @Transactional
    public void reconcile() {
        total();
    }

    private long total() {
        return balance();
    }

    public void preview() {
        draft();
    }

    @Transactional
    public void plan() {
        draft();
    }

    private void draft() {
        post();
    }

    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
    public long statement() {
        return statement("all");
    }

    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
    public long statement(String account) {
        return 0;
    }

    @Transactional
    public long yearEnd() {
        return statement("closed");
    }

    @Transactional
    public void batch() {
        save();
    }

    private void save() {
        post();
    }

    public Runnable later() {
        return this::save;
    }

    @Transactional(propagation = Propagation.NOT_SUPPORTED)
    public void poll() {
        process();
    }

    @Transactional(propagation = Propagation.NOT_SUPPORTED)
    public void process() {}

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void journalAll() {
        journal();
    }

    @Transactional
    public void post() {}

    @Transactional(readOnly = true)
    public long balance() {
        return 0;
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void journal() {}
}
JAVA
"$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
for caller in close audit reverse correct reopen archive draft yearEnd save journalAll; do
  if grep -qE "Ledger\.$caller\([^)]*\)> calls method" out.log; then pass "CodeRulesTests: Ledger.$caller skips the callee's proxy"
  else fail "CodeRulesTests: Ledger.$caller's self-call was not reported"; fi
done
if grep -qF "Ledger.settle()> calls method" out.log; then fail "CodeRulesTests: a self-call that joins the caller's transaction was rejected"
else pass "CodeRulesTests: a self-call that joins the caller's transaction passes"; fi
for caller in total statement poll; do
  if grep -qE "Ledger\.$caller\([^)]*\)> calls method" out.log; then fail "CodeRulesTests: Ledger.$caller already runs as the callee would and was rejected"
  else pass "CodeRulesTests: Ledger.$caller already runs as the callee would and passes"; fi
done
if grep -qF "CatchAll.refused(" out.log; then fail "CodeRulesTests: a handler of named exceptions with their common type as parameter was rejected"
else pass "CodeRulesTests: a handler of named exceptions with their common type as parameter passes"; fi
if grep -qF "CatchAll.trace(" out.log; then fail "CodeRulesTests: a stack trace written to a string was rejected"
else pass "CodeRulesTests: a stack trace written to a string passes"; fi
if grep -qF "CatchAll.dump(java.lang.Throwable)> calls method <java.lang.Throwable.printStackTrace(" out.log; then pass "CodeRulesTests: a stack trace written to the console through a PrintWriter"
else fail "CodeRulesTests: a stack trace written to the console through a PrintWriter was not reported"; fi
if grep -qF "CatchAll.handle(" out.log; then pass "CodeRulesTests: a catch-all handler that returns the message"
else fail "CodeRulesTests: a catch-all handler that returns the message was not reported"; fi
if grep -qF "CatchAll.handle(java.lang.Exception)> catches every exception in a class that doesn't extend ResponseEntityExceptionHandler" out.log
then pass "CodeRulesTests: a catch-all handler outside ResponseEntityExceptionHandler"
else fail "CodeRulesTests: a catch-all handler outside ResponseEntityExceptionHandler was not reported"; fi
if grep -qE "(CatchAll\.refused|ProblemAdvice\.unexpected)\([^)]*\)> catches every exception" out.log
then fail "CodeRulesTests: a handler of named exceptions, or a catch-all beside Spring's own handlers, was rejected"
else pass "CodeRulesTests: a handler of named exceptions and a catch-all beside Spring's own handlers pass"; fi
if grep -qE "Ledger\.(carryOver|export)\([^)]*\)> calls method" out.log; then fail "CodeRulesTests: a self-call inside a TransactionTemplate or between @Async overloads was rejected"
else pass "CodeRulesTests: a self-call inside a TransactionTemplate and one between @Async overloads pass"; fi
for rule in catchAllHandlersKeepTheExceptionServerSide catchAllHandlersLeaveSpringErrorsTheirStatus httpClientsComeFromTheBuilder transactionsDontWaitOnRemoteCalls proxiedMethodsCanBeIntercepted \
    asyncAndSchedulingAreSwitchedOn oldCodeIsDeletedNotDeprecated servicesDontUseHttpTypes toOneAssociationsAreLazy \
    enumColumnsAreStoredByName controllersDontUseRepositories exceptionHandlersLiveInControllerAdvice \
    timeComesFromAClock beansHaveAConstructorSpringCanChoose; do
  if grep -q "CodeRulesTests.$rule" out.log; then pass "CodeRulesTests: $rule"; else fail "CodeRulesTests: $rule did not fail"; fi
done
for case in "RestClient.builder()" "which makes a remote call, inside a transaction" \
    "Field <com.acme.shop.orders.ReportController.db> has type <javax.sql.DataSource>"; do
  if grep -qF "$case" out.log; then pass "CodeRulesTests: $case"; else fail "CodeRulesTests: no violation for $case"; fi
done
for field in size sizes firstGrade; do
  if grep -qF "Parcel.$field> stores the enum by position" out.log; then pass "CodeRulesTests: Parcel.$field is stored by position"
  else fail "CodeRulesTests: Parcel.$field was not reported"; fi
done
if grep -qE "Parcel\.(grade|grades|shade)> stores the enum" out.log; then fail "CodeRulesTests: an enum with an autoApply converter was rejected"
else pass "CodeRulesTests: an enum, and a set of them, with an autoApply converter pass"; fi
if grep -qF "ClockConfig" out.log; then fail "CodeRulesTests: the Clock bean in a @Configuration class was rejected"
else pass "CodeRulesTests: a @Configuration class may build the Clock bean"; fi
if grep "Shipping.resend(" out.log | grep -qF "Dispatch.send()"; then pass "CodeRulesTests: a remote call inside a TransactionTemplate callback"
else fail "CodeRulesTests: a remote call inside a TransactionTemplate callback was not reported"; fi
if grep "Shipping.resend(" out.log | grep -qF "RestClient"; then fail "CodeRulesTests: a remote call before the TransactionTemplate was rejected"
else pass "CodeRulesTests: a remote call before the TransactionTemplate passes"; fi
if grep -qE "Tracking\.(follow|locate)\(" out.log; then fail "CodeRulesTests: a remote call in a NOT_SUPPORTED or NEVER method was rejected"
else pass "CodeRulesTests: a remote call in a NOT_SUPPORTED or NEVER method passes, on a @Transactional class too"; fi
for quiet in explain read prepare body; do
  if grep -qF "Tracking.$quiet(" out.log; then fail "CodeRulesTests: Tracking.$quiet sends nothing and was rejected"
  else pass "CodeRulesTests: Tracking.$quiet sends nothing and passes"; fi
done
for inside in confirm stop open listen hand fetch; do
  if grep -qF "Tracking.$inside(" out.log; then pass "CodeRulesTests: Tracking.$inside makes a remote call inside a transaction"
  else fail "CodeRulesTests: Tracking.$inside's remote call was not reported"; fi
done
if grep -qF "Shipping.track(" out.log; then fail "CodeRulesTests: a remote call in a lambda above the TransactionTemplate was rejected"
else pass "CodeRulesTests: a remote call in a lambda above the TransactionTemplate passes"; fi
if grep -qF "Shipping.announce(" out.log; then fail "CodeRulesTests: a remote call by a method reference after the TransactionTemplate was rejected"
else pass "CodeRulesTests: a remote call by a method reference after the TransactionTemplate passes"; fi
if grep -qF "Shipping.collect(" out.log; then pass "CodeRulesTests: a TransactionTemplate callback given as a method reference makes a remote call"
else fail "CodeRulesTests: a remote call in a TransactionTemplate callback given as a method reference was not reported"; fi
for caller in closeAll closeLater; do
  if grep -qE "Ledger\.$caller\([^)]*\)> references method" out.log; then pass "CodeRulesTests: Ledger.$caller's method reference skips the proxy"
  else fail "CodeRulesTests: Ledger.$caller's method reference was not reported"; fi
done
if grep -qF "Ledger.settleAll(" out.log; then fail "CodeRulesTests: a self-call by a method reference that joins the caller's transaction was rejected"
else pass "CodeRulesTests: a self-call by a method reference that joins the caller's transaction passes"; fi
if ! grep -q "Tests run:" out.log; then tail -40 out.log; fi
reset

# Remote calls that the rule above can't be sure of: only reported, one warning per method that makes the call.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-tx</artifactId></dependency>|' pom.xml
stub() { mkdir -p "src/main/java/$(dirname "$1")"; { printf 'package %s;\n\n' "$(dirname "$1" | tr / .)"; cat; } > "src/main/java/$1.java"; }
stub org/springframework/cloud/openfeign/FeignClient <<'JAVA'
@java.lang.annotation.Retention(java.lang.annotation.RetentionPolicy.RUNTIME)
public @interface FeignClient {}
JAVA
stub okhttp3/Call <<'JAVA'
public interface Call {
    void execute();

    void enqueue(Runnable callback);
}
JAVA
stub org/springframework/mail/MailSender <<'JAVA'
public interface MailSender {
    void send(String message);
}
JAVA
stub org/springframework/ai/model/Model <<'JAVA'
public interface Model {
    String call(String prompt);

    String getDefaultOptions();
}
JAVA
stub org/springframework/modulith/events/ApplicationModuleListener <<'JAVA'
import org.springframework.transaction.annotation.Propagation;

@java.lang.annotation.Retention(java.lang.annotation.RetentionPolicy.RUNTIME)
public @interface ApplicationModuleListener {
    Propagation propagation() default Propagation.REQUIRES_NEW;
}
JAVA
cat > src/main/java/com/acme/shop/orders/Freight.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.ai.model.Model;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.mail.MailSender;
import org.springframework.modulith.events.ApplicationModuleListener;
import org.springframework.scheduling.annotation.Async;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientResponseException;

public class Freight {
    @Transactional
    public void throughAnInterface(Carrier carrier) {
        carrier.pickUp();
    }

    @Transactional
    public void throughAGenericInterface(Step<String> step) {
        step.run("pickup");
    }

    @Transactional
    public void throughAMethodReference(Step<String> step) {
        java.util.List.of("pickup").forEach(step::run);
    }

    @Transactional
    public void throughAnAbstractClass(Courier courier) {
        courier.collect();
    }

    @Transactional
    public void throughAnInheritedMethod(Depot depot) {
        depot.load();
    }

    @Transactional
    public void throughOneOfTwoImplementations(Memo memo) {
        memo.file();
    }

    @Transactional
    public void throughFeign(Tariffs tariffs) {
        tariffs.current();
    }

    @Transactional
    public void throughOkHttp(okhttp3.Call call) {
        call.execute();
    }

    @Transactional
    public void throughMail(MailSender mail) {
        mail.send("picked up");
    }

    @Transactional
    public void throughAModel(Model model) {
        model.call("Where is it?");
    }

    @ApplicationModuleListener
    public void inAModuleListener(String event) {
        new Dispatched().send();
    }

    @Transactional
    public void alreadyFailing() {
        new Dispatched().send();
    }

    @Transactional
    public void alreadyFailingAndMails(MailSender mail) {
        new Dispatched().sendAndMail(mail);
    }

    @ApplicationModuleListener(propagation = Propagation.NOT_SUPPORTED)
    public void inAListenerWithoutATransaction(String event) {
        new Dispatched().send();
    }

    @Transactional
    public void inTheBackground(Notice notice, Reminder reminder, okhttp3.Call call) {
        notice.send();
        reminder.remind();
        call.enqueue(() -> {});
    }

    @Transactional
    public String withoutSending(RestClientResponseException answer, Model model) {
        java.net.http.HttpRequest.newBuilder(java.net.URI.create("https://carrier.example.com")).build();
        return answer.getResponseBodyAsString() + model.getDefaultOptions();
    }

    @Transactional
    public void inThisApplication(Memo memo) {
        memo.keep();
    }

    @Transactional
    public void throughAnOverride(Quiet quiet) {
        quiet.load();
    }

    interface Carrier {
        void pickUp();
    }

    interface Step<T> {
        void run(T input);
    }

    abstract static class Courier {
        abstract void collect();
    }

    interface Notice {
        void send();
    }

    interface Reminder {
        @Async
        void remind();
    }

    interface Depot {
        void load();
    }

    interface Memo {
        void keep();

        void file();
    }

    @FeignClient
    interface Tariffs {
        String current();
    }

    static class Dispatched {
        void sendAndMail(MailSender mail) {
            send();
            mail.send("picked up");
        }

        void send() {
            RestClient.create().post().uri("https://carrier.example.com").retrieve().toBodilessEntity();
        }
    }

    static class CarrierClient extends Courier implements Carrier, Step<String> {
        @Override
        public void pickUp() {
            new Dispatched().send();
        }

        @Override
        public void run(String input) {
            RestClient.create().get().uri("https://carrier.example.com").retrieve().toBodilessEntity();
        }

        @Override
        void collect() {
            new Dispatched().send();
        }
    }

    static class LateNotice implements Notice {
        @Async
        @Override
        public void send() {
            RestClient.create().put().uri("https://carrier.example.com").retrieve().toBodilessEntity();
        }
    }

    static class MailedReminder implements Reminder {
        @Override
        public void remind() {
            RestClient.create().put().uri("https://carrier.example.com").retrieve().toBodilessEntity();
        }
    }

    static class Loader {
        public void load() {
            RestClient.create().get().uri("https://carrier.example.com").retrieve().toBodilessEntity();
        }
    }

    static class CarrierDepot extends Loader implements Depot {}

    static class Quiet extends Loader {
        @Override
        public void load() {}
    }

    static class LocalMemo implements Memo {
        @Override
        public void keep() {}

        @Override
        public void file() {}
    }

    static class RemoteMemo implements Memo {
        @Override
        public void keep() {}

        @Override
        public void file() {
            new Dispatched().send();
        }
    }

    @Transactional
    abstract static class Desk {}

    static class ReturnsDesk extends Desk {
        public void fromASuperclass() {
            new Dispatched().send();
        }
    }
}
JAVA
stub org/springframework/jms/core/JmsOperations <<'JAVA'
public interface JmsOperations {
    void convertAndSend(String destination, Object message);

    Object receiveAndConvert(String destination);

    Object sendAndReceive(String destination, Object message);
}
JAVA
stub org/springframework/kafka/core/KafkaOperations <<'JAVA'
public interface KafkaOperations<K, V> {
    void send(String topic, V value);

    void flush();
}
JAVA
cat > src/main/java/com/acme/shop/orders/Labels.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.jms.core.JmsOperations;
import org.springframework.kafka.core.KafkaOperations;
import org.springframework.modulith.events.ApplicationModuleListener;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.event.TransactionPhase;
import org.springframework.transaction.event.TransactionalEventListener;
import org.springframework.transaction.support.TransactionTemplate;

public class Labels {
    @Transactional
    public void printed(JmsOperations jms) {
        jms.convertAndSend("labels", 1L);
    }

    @Transactional
    public void queuedForAPrinter(Printer printer) {
        printer.print(1L);
    }

    public void inACallback(TransactionTemplate transaction, KafkaOperations<String, Long> kafka) {
        transaction.executeWithoutResult(status -> kafka.send("labels", 1L));
    }

    @TransactionalEventListener(phase = TransactionPhase.BEFORE_COMMIT)
    public void justBeforeTheCommit(JmsOperations jms) {
        jms.convertAndSend("labels", 1L);
    }

    @Transactional
    public Object andWaitsForTheAnswer(JmsOperations jms) {
        return jms.sendAndReceive("labels", 1L);
    }

    @TransactionalEventListener
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void afterTheCommitToAPrinter(Printer printer) {
        printer.print(1L);
    }

    public void withoutATransaction(JmsOperations jms) {
        jms.convertAndSend("labels", 1L);
    }

    @Transactional
    public Object onlyReading(JmsOperations jms, KafkaOperations<String, Long> kafka) {
        kafka.flush();
        return jms.receiveAndConvert("labels");
    }

    @TransactionalEventListener
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void afterTheCommit(JmsOperations jms) {
        jms.convertAndSend("labels", 1L);
    }

    @ApplicationModuleListener
    public void inAModulesListener(JmsOperations jms) {
        jms.convertAndSend("labels", 1L);
    }

    interface Printer {
        void print(long label);
    }

    static class QueuedPrinter implements Printer {
        private final JmsOperations jms;

        QueuedPrinter(JmsOperations jms) {
            this.jms = jms;
        }

        @Override
        public void print(long label) {
            jms.convertAndSend("labels", label);
        }
    }
}
JAVA
reached() { "$MVN" -B test '-Dtest=CodeRulesTests#transactionsDontReachRemoteCalls+messagesWaitForTheCommit' -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; }
waits=target/harness-warnings/CodeRulesTests.transactionsDontReachRemoteCalls.txt
if reached; then pass "CodeRulesTests: a remote call a transaction may reach doesn't fail the build"
else fail "CodeRulesTests: a remote call a transaction may reach failed the build"; tail -40 out.log; fi
for through in throughAnInterface throughAGenericInterface throughAMethodReference throughAnAbstractClass throughAnInheritedMethod \
    throughOneOfTwoImplementations throughFeign throughOkHttp throughMail throughAModel inAModuleListener fromASuperclass alreadyFailingAndMails; do
  if grep -qF ".$through(" $waits; then pass "CodeRulesTests: a remote call a transaction may reach is reported, $through"
  else fail "CodeRulesTests: a remote call a transaction may reach was not reported, $through"; fi
done
for allowed in alreadyFailing inAListenerWithoutATransaction inTheBackground withoutSending inThisApplication throughAnOverride; do
  if grep -qF ".$allowed(" $waits; then fail "CodeRulesTests: reported as a remote call a transaction may reach, $allowed"
  else pass "CodeRulesTests: not reported as a remote call a transaction may reach, $allowed"; fi
done
if [ "$(grep -c '^  Method ' $waits)" -eq 8 ] && grep -q 'Dispatched.send()> calls .* inside 5 transactions: ' $waits; then
  pass "CodeRulesTests: one warning for a remote call that five transactions may reach"
else fail "CodeRulesTests: expected 8 warnings, one of them for 5 transactions"; cat $waits; fi
sent=target/harness-warnings/CodeRulesTests.messagesWaitForTheCommit.txt
for early in printed queuedForAPrinter inACallback justBeforeTheCommit andWaitsForTheAnswer; do
  if grep -qF ".$early(" $sent; then pass "CodeRulesTests: a message sent before the commit is reported, $early"
  else fail "CodeRulesTests: a message sent before the commit was not reported, $early"; fi
done
for allowed in withoutATransaction onlyReading afterTheCommit afterTheCommitToAPrinter inAModulesListener; do
  if grep -qF ".$allowed(" $sent; then fail "CodeRulesTests: reported as a message sent before the commit, $allowed"
  else pass "CodeRulesTests: not reported as a message sent before the commit, $allowed"; fi
done
mkdir -p src/test/resources
echo "CodeRulesTests.transactionsDontReachRemoteCalls=error" > src/test/resources/harness-rules.properties
if reached; then fail "rule levels: error on a rule that only reports was ignored"
elif grep -q "was violated (8 times)" out.log; then pass "rule levels: a rule that only reports fails at error"
else fail "rule levels: a rule that only reports failed at error for another reason"; tail -40 out.log; fi
echo "CodeRulesTests.transactionsDontReachRemoteCalls=new-only" > src/test/resources/harness-rules.properties
if ! reached && grep -q "so new-only can't work" out.log; then pass "rule levels: new-only is refused for a rule that only reports"
else fail "rule levels: new-only was accepted for a rule that only reports"; tail -40 out.log; fi
reset

# One build with a mistake for each rule learnt from a real codebase's fix history; every rule's test must fail.
replicas_pom() {
  perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-tx</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-jdbc</artifactId></dependency>\n    <dependency><groupId>jakarta.validation</groupId><artifactId>jakarta.validation-api</artifactId></dependency>\n    <dependency><groupId>jakarta.transaction</groupId><artifactId>jakarta.transaction-api</artifactId></dependency>\n    <dependency><groupId>net.javacrumbs.shedlock</groupId><artifactId>shedlock-spring</artifactId><version>6.9.0</version></dependency>|' pom.xml
}
replicas_pom
cat > src/main/java/com/acme/shop/orders/ReturnsController.java <<'JAVA'
package com.acme.shop.orders;

import jakarta.validation.constraints.NotBlank;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

@RestController
class ReturnsController {
    record ReturnRequest(@NotBlank String sku, int quantity) {}

    @PostMapping("/returns")
    String open(@RequestBody ReturnRequest request) {
        return request.sku();
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/CarrierProperties.java <<'JAVA'
package com.acme.shop.orders;

import jakarta.validation.constraints.NotBlank;
import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties("shop.carrier")
record CarrierProperties(
        @NotBlank String url, String webhookSecret, String apiKey, String accessToken, String authorizationHeader) {}
JAVA
cat > src/main/java/com/acme/shop/orders/CarrierLogins.java <<'JAVA'
package com.acme.shop.orders;

class CarrierLogins {
    record Masked(String user, String secret) {
        private static final java.util.regex.Pattern DOMAIN = java.util.regex.Pattern.compile("@.*");

        @Override
        public String toString() {
            return "Masked[user=" + DOMAIN.matcher(user).replaceAll("") + "]";
        }
    }

    record Printed(String user, String secret) {
        @Override
        public String toString() {
            return "Printed[user=" + user + ", secret=" + secret + "]";
        }
    }

    record Generated(String user, String value) {}

    /** Its toString is hand-written, and nothing in it is named like a secret, so nothing shows it leaves one out. */
    record Opaque(String value) {
        @Override
        public String toString() {
            return value;
        }
    }

    record Revealed(String user, String secret) {
        @Override
        public String toString() {
            return "Revealed[" + reveal() + "]";
        }

        private String reveal() {
            return secret;
        }
    }

    /** As a toString built by reflection does, it hands itself over, so nothing shows what is printed. */
    record Printer(String user, String secret) {
        @Override
        public String toString() {
            return CarrierLogins.reflect("printer", this);
        }
    }

    static String reflect(Object... parts) {
        return java.util.Arrays.toString(parts);
    }

    record Mixed(String user, String secret) {
        @Override
        public String toString() {
            return user + CarrierLogins.show(this);
        }
    }

    /** Spring's builder prints the class's name and what it is given; Guava's and Commons Lang's do the same. */
    record Built(String user, String secret) {
        @Override
        public String toString() {
            return new org.springframework.core.style.ToStringCreator(this).append("user", user).toString();
        }
    }

    record Invoked(String user, String secret) {
        @Override
        public String toString() {
            try {
                return String.valueOf(getClass().getMethod("secret").invoke(this));
            } catch (ReflectiveOperationException e) {
                return "";
            }
        }
    }

    static String show(Mixed login) {
        return login.secret();
    }

    record Starred(String value) {
        @Override
        public String toString() {
            return "***";
        }
    }

    record OpaqueLogin(String url, Opaque credentials) {}

    record RevealedLogin(String url, Revealed credentials) {}

    record PrinterLogin(String url, Printer credentials) {}

    record MixedLogin(String url, Mixed credentials) {}

    record BuiltLogin(String url, Built credentials) {}

    record InvokedLogin(String url, Invoked credentials) {}

    record StarredLogin(String url, Starred credentials) {}

    record PagedLogin(String accessToken, String nextPageToken) {}

    record MaskedLogin(String url, Masked credentials) {}

    record PrintedLogin(String url, Printed credentials) {}

    record GeneratedLogin(String url, Generated credentials) {}

    record NextPage(String query, String nextPageToken) {}

    record LoginLimits(java.time.Duration activationTokenTtl, java.time.Instant passwordChanged) {}
}
JAVA
cat > src/main/java/com/acme/shop/orders/Throttle.java <<'JAVA'
package com.acme.shop.orders;

import java.util.concurrent.atomic.AtomicInteger;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

@Service
@EnableScheduling
class Throttle {
    private final AtomicInteger inFlight = new AtomicInteger();
    private volatile boolean paused;

    @Scheduled(fixedDelay = 60000)
    void sweep() {
        paused = inFlight.incrementAndGet() > 10;
    }

    int inFlight() {
        return inFlight.get() + (paused ? 1 : 0);
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/LockConfig.java <<'JAVA'
package com.acme.shop.orders;

import net.javacrumbs.shedlock.core.LockProvider;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
class LockConfig {
    @Bean
    LockProvider lockProvider() {
        return lock -> java.util.Optional.empty();
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/DataSources.java <<'JAVA'
package com.acme.shop.orders;

import javax.sql.DataSource;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.jdbc.datasource.SimpleDriverDataSource;

@Configuration
class DataSources {
    @Bean
    DataSource ordersDataSource() {
        return new SimpleDriverDataSource();
    }

    @Bean
    DataSource reportingDataSource() {
        return new SimpleDriverDataSource();
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/Ledger.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
class Ledger {
    @Transactional
    public void post() {}

    @Transactional(transactionManager = "ordersTransactionManager")
    public void named() {}

    @jakarta.transaction.Transactional
    public void jakarta() {}
}
JAVA
"$MVN" -B test -Dtest=CodeRulesTests,BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
for rule in requestBodiesAreValidated recordsKeepSecretsOutOfToString \
    beansKeepNoCountersOrFlags transactionsNameTheirManagerWithSeveralDataSources \
    scheduledJobsRunOnOneInstanceAtATime; do
  if grep -q "CodeRulesTests.$rule" out.log; then pass "CodeRulesTests: $rule"; else fail "CodeRulesTests: $rule did not fail"; fi
done
for case in "Throttle.inFlight> counts" "Throttle.paused> keeps a value" \
    "Ledger.post()> is @Transactional without a transactionManager" "Throttle.sweep()> is @Scheduled without a distributed lock" \
    "generated toString that prints accessToken, apiKey, authorizationHeader, webhookSecret" "takes ReturnRequest, which declares constraints, without @Valid"; do
  if grep -qF "$case" out.log; then pass "CodeRulesTests: $case"; else fail "CodeRulesTests: no violation for $case"; fi
done
for login in PrintedLogin GeneratedLogin OpaqueLogin RevealedLogin PrinterLogin MixedLogin InvokedLogin; do
  if grep -qF "CarrierLogins\$$login> has a generated toString that prints credentials" out.log; then pass "CodeRulesTests: $login prints its credentials"
  else fail "CodeRulesTests: $login was not reported"; fi
done
if grep -qF 'CarrierLogins$PagedLogin> has a generated toString that prints accessToken, nextPageToken' out.log; then pass "CodeRulesTests: a record that prints a secret keeps the text a baseline recorded for it"
else fail "CodeRulesTests: PagedLogin's text changed, so a recorded violation would read as a new one"; fi
if grep -qE 'CarrierLogins\$(MaskedLogin|StarredLogin|BuiltLogin|NextPage|LoginLimits)>' out.log; then fail "CodeRulesTests: a type that masks itself, a page token or a time was rejected"
else pass "CodeRulesTests: a component whose own toString leaves the secret out, a page token and a time pass"; fi
if grep -qF "Ledger.named()" out.log; then fail "CodeRulesTests: a @Transactional that names its manager was rejected"
else pass "CodeRulesTests: a @Transactional that names its manager passes"; fi
if grep -qF "Ledger.jakarta()> uses jakarta.transaction.Transactional, which can't name a manager" out.log; then pass "CodeRulesTests: jakarta.transaction.Transactional beside two DataSources"
else fail "CodeRulesTests: jakarta.transaction.Transactional beside two DataSources was not reported"; fi
if ! grep -q "Tests run:" out.log; then tail -40 out.log; fi
reset

# The same code with each mistake fixed passes: @Valid, @Validated and a toString on the record, a Lifecycle bean's
# flag, a constant, one TransactionManager bean, @SchedulerLock, and the validation starter. Healthy
# code the rules must not touch: a @Value field and a field set in the constructor, a boolean named passwordExpired, a
# @Scheduled job that takes the lock in the method, and a job in a project that uses Spring Integration without a lock.
replicas_pom
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-validation</artifactId></dependency>|' pom.xml
cat > src/main/java/com/acme/shop/orders/ReturnsController.java <<'JAVA'
package com.acme.shop.orders;

import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

@RestController
class ReturnsController {
    record ReturnRequest(@NotBlank String sku, int quantity) {}

    @PostMapping("/returns")
    String open(@Valid @RequestBody ReturnRequest request) {
        return request.sku();
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/CarrierProperties.java <<'JAVA'
package com.acme.shop.orders;

import jakarta.validation.constraints.NotBlank;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.validation.annotation.Validated;

@ConfigurationProperties("shop.carrier")
@Validated
record CarrierProperties(@NotBlank String url, String apiKey) {
    @Override
    public String toString() {
        return "CarrierProperties[url=" + url + "]";
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/Throttle.java <<'JAVA'
package com.acme.shop.orders;

import net.javacrumbs.shedlock.core.LockProvider;
import net.javacrumbs.shedlock.core.LockingTaskExecutor;
import net.javacrumbs.shedlock.spring.annotation.SchedulerLock;
import org.springframework.context.SmartLifecycle;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

@Service
@EnableScheduling
class Throttle implements SmartLifecycle {
    static final int INSTANCES = 0;
    private volatile boolean running;
    private final LockingTaskExecutor locks;

    Throttle(LockProvider lockProvider) {
        this.locks = new net.javacrumbs.shedlock.core.DefaultLockingTaskExecutor(lockProvider);
    }

    @Scheduled(fixedDelay = 60000)
    @SchedulerLock(name = "sweep", lockAtMostFor = "PT5M")
    void sweep() {}

    @Scheduled(fixedDelay = 60000)
    void backfill() {
        locks.executeWithLock((Runnable) () -> {}, new net.javacrumbs.shedlock.core.LockConfiguration(
                java.time.Instant.EPOCH, "backfill", java.time.Duration.ofMinutes(5), java.time.Duration.ZERO));
    }

    @Override
    public void start() {
        running = true;
    }

    @Override
    public void stop() {
        running = false;
    }

    @Override
    public boolean isRunning() {
        return running;
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/DataSources.java <<'JAVA'
package com.acme.shop.orders;

import javax.sql.DataSource;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.jdbc.datasource.SimpleDriverDataSource;
import org.springframework.jdbc.support.JdbcTransactionManager;
import org.springframework.transaction.TransactionManager;

@Configuration
class DataSources {
    @Bean
    DataSource ordersDataSource() {
        return new SimpleDriverDataSource();
    }

    @Bean
    DataSource reportingDataSource() {
        return new SimpleDriverDataSource();
    }

    @Bean
    TransactionManager transactionManager(DataSource ordersDataSource) {
        return new JdbcTransactionManager(ordersDataSource);
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/Ledger.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
class Ledger {
    @Value("${shop.ledger.retries:3}")
    private int retries;

    private int batchSize;

    Ledger(@Value("${shop.ledger.batch:100}") int batchSize) {
        this.batchSize = batchSize;
    }

    @Transactional
    public void post() {}

    int limit() {
        return retries * batchSize;
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/Account.java <<'JAVA'
package com.acme.shop.orders;

record Account(String id, boolean passwordExpired, int tokenCount, String tokenUrl, String apiKeyHeader) {}
JAVA
cat > src/main/java/com/acme/shop/orders/PerInstance.java <<'JAVA'
package com.acme.shop.orders;

import java.lang.annotation.ElementType;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;

@Target(ElementType.FIELD)
@Retention(RetentionPolicy.CLASS)
@interface PerInstance {}
JAVA
cat > src/main/java/com/acme/shop/orders/Cache.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.stereotype.Service;

@Service
class Cache {
    @PerInstance
    private volatile boolean warm;

    void warmUp() {
        warm = true;
    }

    boolean isWarm() {
        return warm;
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/LockConfig.java <<'JAVA'
package com.acme.shop.orders;

import net.javacrumbs.shedlock.core.LockProvider;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
class LockConfig {
    @Bean
    LockProvider lockProvider() {
        return lock -> java.util.Optional.empty();
    }
}
JAVA
printf 'spring.task.scheduling.pool.size=2\n' >> src/main/resources/application.properties
if "$MVN" -B test -Dtest=CodeRulesTests,BuildSetupTests,ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  pass "CodeRulesTests and BuildSetupTests: the fixed code passes"
else fail "CodeRulesTests or BuildSetupTests: the fixed code was rejected"; grep -E 'FAIL|was violated|^(Method|Field|Class) <|Expecting' out.log | head -20; fi
reset

# Spring Integration on the classpath is not a decision to lock jobs: a bare @Scheduled job passes without a LockRegistry bean.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.integration</groupId><artifactId>spring-integration-core</artifactId></dependency>|' pom.xml
printf 'package com.acme.shop.orders;\n\nimport org.springframework.scheduling.annotation.EnableScheduling;\nimport org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n\n@Component\n@EnableScheduling\nclass Sweep {\n    @Scheduled(fixedDelay = 60000)\n    void run() {}\n}\n' > src/main/java/com/acme/shop/orders/Sweep.java
if "$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  pass "CodeRulesTests: a @Scheduled job with Spring Integration on the classpath but no lock bean passes"
else fail "CodeRulesTests: a @Scheduled job was rejected because Spring Integration is on the classpath"; grep -E 'was violated|^Method <' out.log | head -5; fi
reset

# One build with a mistake for each DesignRulesTests rule, and modules that step around Spring Modulith's boundary check:
# an OPEN module with a controller that depends on a closed module, named interfaces named after layers, a wildcard
# allowance, a dependent that lists three interfaces of one module, and a module that publishes every type it has.
# An OPEN module of one record and a dependent that lists two interfaces pass.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-tx</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-jdbc</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-context-support</artifactId></dependency>\n    <dependency><groupId>jakarta.persistence</groupId><artifactId>jakarta.persistence-api</artifactId></dependency>\n    <dependency><groupId>org.springframework.modulith</groupId><artifactId>spring-modulith-api</artifactId></dependency>\n    <dependency><groupId>org.hibernate.orm</groupId><artifactId>hibernate-envers</artifactId></dependency>|' pom.xml
d=src/main/java/com/acme/shop/orders
mkdir -p "$d/model" "$d/service" "$d/repository" "$d/controller" src/main/java/com/acme/shop/billing \
  src/main/java/com/acme/shop/shipping src/main/java/software/amazon/awssdk/services/s3
cat > src/main/java/software/amazon/awssdk/services/s3/S3Client.java <<'JAVA'
package software.amazon.awssdk.services.s3;

public interface S3Client {}
JAVA
cat > "$d/Pricing.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.stereotype.Service;

@Service
public class Pricing {}
JAVA
cat > "$d/Quote.java" <<'JAVA'
package com.acme.shop.orders;

import java.util.concurrent.Executors;
import org.springframework.context.event.EventListener;
import org.springframework.mail.MailSender;
import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Service;
import software.amazon.awssdk.services.s3.S3Client;

@Service
public class Quote {
    private final MailSender mail;
    private final S3Client s3;

    Quote(MailSender mail, S3Client s3, Pricing a, Pricing b, Pricing c, Pricing d, Pricing e, Pricing f) {
        this.mail = mail;
        this.s3 = s3;
    }

    @Async
    @EventListener
    public void onPlaced(OrderPlaced event) {}

    @Async
    @EventListener(classes = OrderPlaced.class)
    public void onAnyPlaced() {}

    public void price(int a, int b, int c, int d, int e, int f, int g, int h) {
        Executors.newFixedThreadPool(2).shutdown();
    }

}
JAVA
printf 'package com.acme.shop.orders;\n\npublic record OrderPlaced(String id) {}\n' > "$d/OrderPlaced.java"
cat > "$d/model/Order.java" <<'JAVA'
package com.acme.shop.orders.model;

import com.acme.shop.orders.service.Totals;

public record Order(String id, Totals totals) {}
JAVA
cat > "$d/service/Totals.java" <<'JAVA'
package com.acme.shop.orders.service;

public record Totals(int lines) {}
JAVA
cat > "$d/repository/OrderRows.java" <<'JAVA'
package com.acme.shop.orders.repository;

import com.acme.shop.orders.controller.OrderController;

public class OrderRows {
    @org.jspecify.annotations.Nullable OrderController controller;
}
JAVA
cat > "$d/controller/OrderController.java" <<'JAVA'
package com.acme.shop.orders.controller;

import org.springframework.web.bind.annotation.RestController;

@RestController
public class OrderController {}
JAVA
cat > src/main/java/com/acme/shop/catalog/Images.java <<'JAVA'
package com.acme.shop.catalog;

import software.amazon.awssdk.services.s3.S3Client;

class Images {
    @org.jspecify.annotations.Nullable S3Client s3;
}
JAVA
# A value object in domain that knows a web type.
mkdir -p "$d/domain"
printf 'package com.acme.shop.orders.domain;\n\npublic record Rejection(org.springframework.http.HttpStatus status) {}\n' > "$d/domain/Rejection.java"
# Healthy code the design rules must not touch: a service that sits in domain, where creating-springboot-projects puts it;
# two entities in a persistence package that refer to each other and to an embeddable there, an
# @Async listener on a Spring lifecycle event, and a virtual-thread executor for one fan-out.
cat > "$d/domain/Carts.java" <<'JAVA'
package com.acme.shop.orders.domain;

import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
@Transactional
public class Carts {
    @Transactional(readOnly = true)
    public int size(String id) {
        return id.length();
    }
}
JAVA
mkdir -p "$d/persistence"
cat > "$d/persistence/OrderRow.java" <<'JAVA'
package com.acme.shop.orders.persistence;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.ManyToOne;
import org.jspecify.annotations.Nullable;

@Entity
public class OrderRow {
    @Id
    @Nullable Long id;

    @ManyToOne(fetch = jakarta.persistence.FetchType.LAZY)
    @Nullable LineRow firstLine;

    @jakarta.persistence.Embedded
    @Nullable RowPeriod period;
}
JAVA
# An entity has to name its listener in the mapping; using the same kind of bean from a field is still a dependency.
printf 'package com.acme.shop.orders;\n\nimport org.springframework.stereotype.Component;\n\n@Component\npublic class AuditListener {\n    void touch(Object row) {}\n}\n' > "$d/AuditListener.java"
printf 'package com.acme.shop.orders;\n\nimport org.hibernate.envers.RevisionListener;\nimport org.springframework.stereotype.Component;\n\n@Component\npublic class RevisionStamp implements RevisionListener {\n    @Override\n    public void newRevision(Object revision) {}\n}\n' > "$d/RevisionStamp.java"
printf 'package com.acme.shop.orders;\n\nimport jakarta.persistence.AttributeConverter;\nimport org.springframework.stereotype.Component;\n\n@Component\npublic class UpperCase implements AttributeConverter<String, String> {\n    @Override\n    public String convertToDatabaseColumn(String value) {\n        return value;\n    }\n\n    @Override\n    public String convertToEntityAttribute(String value) {\n        return value;\n    }\n}\n' > "$d/UpperCase.java"
printf 'package com.acme.shop.orders;\n\npublic @interface SeenBy {\n    Class<?> value();\n}\n' > "$d/SeenBy.java"
cat > "$d/Audited.java" <<'JAVA'
package com.acme.shop.orders;

import jakarta.persistence.Convert;
import jakarta.persistence.Converts;
import jakarta.persistence.Entity;
import jakarta.persistence.EntityListeners;
import jakarta.persistence.Id;
import jakarta.persistence.Transient;
import org.hibernate.envers.RevisionEntity;
import org.jspecify.annotations.Nullable;

@Entity
@EntityListeners(AuditListener.class)
@RevisionEntity(RevisionStamp.class)
@Converts({
    @Convert(attributeName = "name", converter = UpperCase.class),
    @Convert(attributeName = "title", converter = UpperCase.class)
})
public class Audited {
    @Id
    @Nullable Long id;

    @Transient
    @Nullable AuditListener fromAField;

    @SeenBy(AuditListener.class)
    @Nullable String name;

    @Nullable String title;
}
JAVA
cat > "$d/persistence/RowPeriod.java" <<'JAVA'
package com.acme.shop.orders.persistence;

import jakarta.persistence.Embeddable;
import org.jspecify.annotations.Nullable;

@Embeddable
public class RowPeriod {
    @Nullable String name;
}
JAVA
cat > "$d/persistence/LineRow.java" <<'JAVA'
package com.acme.shop.orders.persistence;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import org.jspecify.annotations.Nullable;

@Entity
public class LineRow {
    @Id
    @Nullable Long id;
}
JAVA
cat > "$d/Warmup.java" <<'JAVA'
package com.acme.shop.orders;

import java.util.concurrent.Executors;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Component;

@Component
class Warmup {
    @Async
    @EventListener
    void onReady(ApplicationReadyEvent event) {
        try (var executor = Executors.newVirtualThreadPerTaskExecutor()) {
            executor.submit(() -> {});
        }
    }
}
JAVA
# Modulith: an OPEN module with a controller that depends on a closed module; layer-named and wildcard interfaces; a shallow module.
cat > src/main/java/com/acme/shop/billing/package-info.java <<'JAVA'
@org.springframework.modulith.ApplicationModule(
        type = org.springframework.modulith.ApplicationModule.Type.OPEN,
        allowedDependencies = {"orders", "orders :: service", "orders :: model", "shipping :: *"})
package com.acme.shop.billing;
JAVA
cat > src/main/java/com/acme/shop/billing/InvoiceController.java <<'JAVA'
package com.acme.shop.billing;

import com.acme.shop.orders.Orders;
import com.acme.shop.orders.model.Order;
import com.acme.shop.orders.service.Totals;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class InvoiceController {
    @org.jspecify.annotations.Nullable Orders orders;
    @org.jspecify.annotations.Nullable Order order;
    @org.jspecify.annotations.Nullable Totals totals;
}
JAVA
cat > "$d/service/package-info.java" <<'JAVA'
@org.springframework.modulith.NamedInterface("service")
package com.acme.shop.orders.service;
JAVA
cat > "$d/model/package-info.java" <<'JAVA'
@org.springframework.modulith.NamedInterface("model")
package com.acme.shop.orders.model;
JAVA
for i in 1 2 3 4 5 6 7 8 9 10 11 12; do
  printf 'package com.acme.shop.shipping;\n\npublic record Leg%s(String id) {}\n' "$i" > "src/main/java/com/acme/shop/shipping/Leg$i.java"
done

mkdir -p src/main/java/com/acme/shop/shared src/main/java/com/acme/shop/invoicing src/main/java/com/acme/shop/orders/events
cat > src/main/java/com/acme/shop/shared/package-info.java <<'JAVA'
@org.springframework.modulith.ApplicationModule(type = org.springframework.modulith.ApplicationModule.Type.OPEN)
package com.acme.shop.shared;
JAVA
printf 'package com.acme.shop.shared;\n\npublic record Money(long cents) {}\n' > src/main/java/com/acme/shop/shared/Money.java
cat > src/main/java/com/acme/shop/orders/events/package-info.java <<'JAVA'
@org.springframework.modulith.NamedInterface("events")
package com.acme.shop.orders.events;
JAVA
printf 'package com.acme.shop.orders.events;\n\npublic record OrderPlaced(String id) {}\n' > src/main/java/com/acme/shop/orders/events/OrderPlaced.java
cat > src/main/java/com/acme/shop/invoicing/package-info.java <<'JAVA'
@org.springframework.modulith.ApplicationModule(allowedDependencies = {"orders", "orders :: events", "shared"})
package com.acme.shop.invoicing;
JAVA
cat > src/main/java/com/acme/shop/invoicing/Invoices.java <<'JAVA'
package com.acme.shop.invoicing;

import com.acme.shop.orders.Orders;
import com.acme.shop.orders.events.OrderPlaced;
import com.acme.shop.shared.Money;

public class Invoices {
    @org.jspecify.annotations.Nullable Orders orders;
    @org.jspecify.annotations.Nullable OrderPlaced placed;
    @org.jspecify.annotations.Nullable Money money;
}
JAVA
"$MVN" -B test -Dtest=DesignRulesTests,ModuleBoundariesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
for rule in asyncListenersWaitForTheCommit threadsComeFromTheExecutor parameterListsStayShort domainDependsOnNothingOuter \
    innerLayersDontDependOnTheWebLayer vendorSdksLiveInOneModule; do
  if grep -q "DesignRulesTests.$rule" out.log; then pass "DesignRulesTests: $rule"; else fail "DesignRulesTests: $rule did not fail"; fi
done
for case in "Quote.<init>(" \
    "Quote.onPlaced(com.acme.shop.orders.OrderPlaced)> is not annotated with @TransactionalEventListener" \
    "Quote.onAnyPlaced()> is not annotated with @TransactionalEventListener" \
    "Executors.newFixedThreadPool" "Quote.price(int, int, int, int, int, int, int, int)> takes 8 parameters" "takes 8 collaborators" \
    "Field <com.acme.shop.orders.model.Order.totals> has type <com.acme.shop.orders.service.Totals>" \
    "Field <com.acme.shop.orders.domain.Rejection.status> has type <org.springframework.http.HttpStatus>" \
    "Field <com.acme.shop.orders.Audited.fromAField> has type <com.acme.shop.orders.AuditListener>" \
    "Field <com.acme.shop.orders.Audited.name> has annotation member of type <com.acme.shop.orders.AuditListener>" \
    "Field <com.acme.shop.orders.repository.OrderRows.controller> has type <com.acme.shop.orders.controller.OrderController>" \
    "Class <com.acme.shop.catalog.Images> uses software.amazon.awssdk.services.s3" "Class <com.acme.shop.orders.Quote> uses software.amazon.awssdk.services.s3"; do
  if grep -qF "$case" out.log; then pass "DesignRulesTests: $case"; else fail "DesignRulesTests: no violation for $case"; fi
done
if grep -F "Class <com.acme.shop.orders.Audited>" out.log; then fail "DesignRulesTests: a listener an entity's mapping names was reported"
else pass "DesignRulesTests: a listener or converter an entity's mapping names passes"; fi
for healthy in "persistence.OrderRow" "persistence.LineRow" "orders.Warmup" "domain.Carts"; do
  if grep -E '^(Method|Field|Class|Constructor) <' out.log | grep -qF "$healthy"; then fail "DesignRulesTests: $healthy was reported"; else pass "DesignRulesTests: $healthy passes"; fi
done
for case in "Module 'billing' is OPEN but depends on module 'orders'" "Module 'billing' is OPEN but holds a controller (InvoiceController)" \
    "Module 'orders' publishes a named interface 'service'" "Module 'orders' publishes a named interface 'model'" \
    "Module 'shipping' publishes 12 of its 12 types" "Module 'billing' depends on 3 named interfaces of module 'orders'" \
    "Module 'billing' allows 'shipping :: *'"; do
  if grep -qF "$case" out.log; then pass "ModuleBoundariesTests: $case"; else fail "ModuleBoundariesTests: no violation for $case"; fi
done
for healthy in "Module 'shared'" "Module 'invoicing'" "Module 'orders' publishes 7"; do
  if grep -qF "$healthy" out.log; then fail "ModuleBoundariesTests: $healthy was reported"; else pass "ModuleBoundariesTests: $healthy passes"; fi
done
if ! grep -q "Tests run:" out.log; then tail -40 out.log; fi
reset

# async-multicaster block begin
# An app that hands every event to other threads: a plain listener is as asynchronous as an @Async one, and nothing at the
# listener shows it.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-tx</artifactId></dependency>|' pom.xml
mkdir -p src/main/java/com/acme/shop/parcels
cat > src/main/java/com/acme/shop/parcels/EventThreads.java <<'JAVA'
package com.acme.shop.parcels;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.event.ApplicationEventMulticaster;
import org.springframework.context.event.SimpleApplicationEventMulticaster;
import org.springframework.core.task.TaskExecutor;

@Configuration
class EventThreads {

    @Bean(name = "applicationEventMulticaster")
    ApplicationEventMulticaster events(TaskExecutor executor) {
        SimpleApplicationEventMulticaster events = new SimpleApplicationEventMulticaster();
        events.setTaskExecutor(executor);
        return events;
    }
}
JAVA
cat > src/main/java/com/acme/shop/parcels/ParcelListeners.java <<'JAVA'
package com.acme.shop.parcels;

import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.stereotype.Component;
import org.springframework.transaction.event.TransactionalEventListener;

@Component
class ParcelListeners {

    record ParcelRemoved(long id) {}

    @EventListener
    void tooEarly(ParcelRemoved event) {}

    @java.lang.annotation.Retention(java.lang.annotation.RetentionPolicy.RUNTIME)
    @EventListener
    @interface OnParcel {}

    @OnParcel
    void composed(ParcelRemoved event) {}

    @TransactionalEventListener
    void afterTheCommit(ParcelRemoved event) {}

    @EventListener
    void onReady(ApplicationReadyEvent event) {}
}
JAVA
"$MVN" -B test -Dtest=DesignRulesTests > out.log 2>&1 || true
if grep -qF 'ParcelListeners.tooEarly(' out.log; then pass "DesignRulesTests: a plain listener, where every event goes to another thread"
else fail "DesignRulesTests: a plain listener passed where every event goes to another thread"; grep -E 'ERROR|BUILD' out.log | head -20; fi
if grep -qE 'ParcelListeners.(afterTheCommit|onReady)\(' out.log; then fail "DesignRulesTests: a listener that is right was reported"; else pass "DesignRulesTests: an after-commit listener and one for Spring's own event pass there"; fi
if grep -qF 'ParcelListeners.composed(' out.log; then pass "DesignRulesTests: a listener through the project's own annotation, there too"
else fail "DesignRulesTests: a listener through the project's own annotation passed there"; fi
# Both stay on the publisher's thread: an executor that runs in place, and one on another bus than Spring's.
threads=src/main/java/com/acme/shop/parcels/EventThreads.java
cp $threads .git/EventThreads.java
perl -pi -e 's/setTaskExecutor\(executor\)/setTaskExecutor(new org.springframework.core.task.SyncTaskExecutor())/' $threads
if "$MVN" -B test -Dtest=DesignRulesTests > out.log 2>&1; then pass "DesignRulesTests: a plain listener passes with an executor that runs in place"
else fail "DesignRulesTests: a plain listener fails with an executor that runs in place"; grep -E 'ERROR' out.log | head -20; fi
cp .git/EventThreads.java $threads
perl -0pi -e 's/        events.setTaskExecutor\(executor\);\n//; s/\}\s*\z/\n    \@Bean\n    ApplicationEventMulticaster domainBus(TaskExecutor executor) {\n        SimpleApplicationEventMulticaster bus = new SimpleApplicationEventMulticaster();\n        bus.setTaskExecutor(executor);\n        return bus;\n    }\n}\n/' $threads
if "$MVN" -B test -Dtest=DesignRulesTests > out.log 2>&1; then pass "DesignRulesTests: a plain listener passes with an executor on another bus"
else fail "DesignRulesTests: a plain listener fails with an executor on another bus"; grep -E 'ERROR' out.log | head -20; fi
# The executor in a class of its own, beside a bus that delivers events itself and isn't Spring's.
cat > $threads <<'JAVA'
package com.acme.shop.parcels;

import java.util.concurrent.Executor;
import org.jspecify.annotations.Nullable;
import org.springframework.context.ApplicationEvent;
import org.springframework.context.event.SimpleApplicationEventMulticaster;
import org.springframework.core.ResolvableType;
import org.springframework.core.task.SimpleAsyncTaskExecutor;
import org.springframework.stereotype.Service;

@Service("applicationEventMulticaster")
class EventThreads extends SimpleApplicationEventMulticaster {

    @Override
    protected Executor getTaskExecutor() {
        return new SimpleAsyncTaskExecutor();
    }
}

class OtherBus extends SimpleApplicationEventMulticaster {

    @Override
    public void multicastEvent(ApplicationEvent event, @Nullable ResolvableType type) {
        super.multicastEvent(event, type);
    }
}
JAVA
"$MVN" -B test -Dtest=DesignRulesTests > out.log 2>&1 || true
if grep -qF 'ParcelListeners.tooEarly(' out.log; then pass "DesignRulesTests: a plain listener, where the multicaster's own class has the threads"
else fail "DesignRulesTests: a plain listener passed where the multicaster's own class has the threads"; grep -E 'ERROR|BUILD' out.log | head -20; fi
reset
# async-multicaster block end

# One build for the hygiene rules: a test that sleeps and a @Mock of its own module's service and a
# controller that takes an entity (CodeRulesTests), and a bean that only passes calls on (DesignRulesTests). A polling
# helper that sleeps, a @Mock of another module's service, the signed-in user as an entity, a pass-through that implements
# an interface and a bean that does its own work pass.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>\n    <dependency><groupId>jakarta.persistence</groupId><artifactId>jakarta.persistence-api</artifactId></dependency>|' pom.xml
o=src/main/java/com/acme/shop/orders
t=src/test/java/com/acme/shop/orders
mkdir -p src/main/java/org/springframework/security/core/annotation
printf 'package org.springframework.security.core.annotation;\n\npublic @interface AuthenticationPrincipal {}\n' \
  > src/main/java/org/springframework/security/core/annotation/AuthenticationPrincipal.java
printf 'package com.acme.shop.orders;\n\n@org.springframework.security.core.annotation.AuthenticationPrincipal\n@interface SignedIn {}\n' \
  > "$o/SignedIn.java"
printf 'package com.acme.shop.orders;\n\n@jakarta.persistence.Entity\nclass Account {\n    @jakarta.persistence.Id\n    Long id;\n}\n' > "$o/Account.java"
cat > "$o/AccountController.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

@RestController
class AccountController {
    @GetMapping("/me")
    String me(@AuthenticationPrincipal Account account) {
        return "1";
    }

    @GetMapping("/mine")
    String mine(@SignedIn Account account) {
        return "1";
    }

    @PutMapping("/me")
    void rename(@RequestBody Account account) {}
}
JAVA
cat > "$o/OrderFacade.java" <<'JAVA'
package com.acme.shop.orders;

import java.math.BigDecimal;
import org.springframework.stereotype.Service;

@Service
public class OrderFacade {
    private final Orders orders;

    OrderFacade(Orders orders) {
        this.orders = orders;
    }

    public BigDecimal total(String sku, int quantity) {
        return orders.total(sku, quantity);
    }
}
JAVA
# A module's public class in front of a service the other modules can't reach.
mkdir -p src/main/java/com/acme/shop/shipping/domain
cat > src/main/java/com/acme/shop/shipping/domain/Routes.java <<'JAVA'
package com.acme.shop.shipping.domain;

import org.springframework.stereotype.Service;

@Service
public class Routes {
    public int days(String country) {
        return country.equals("IN") ? 2 : 7;
    }
}
JAVA
cat > src/main/java/com/acme/shop/shipping/ShippingAPI.java <<'JAVA'
package com.acme.shop.shipping;

import com.acme.shop.shipping.domain.Routes;
import org.springframework.stereotype.Service;

@Service
public class ShippingAPI {
    private final Routes routes;

    ShippingAPI(Routes routes) {
        this.routes = routes;
    }

    public int days(String country) {
        return routes.days(country);
    }
}
JAVA
cat > "$o/PriceLookup.java" <<'JAVA'
package com.acme.shop.orders;

import java.math.BigDecimal;

public interface PriceLookup {
    BigDecimal total(String sku, int quantity);
}
JAVA
cat > "$o/OrderPrices.java" <<'JAVA'
package com.acme.shop.orders;

import java.math.BigDecimal;
import org.springframework.stereotype.Service;

@Service
class OrderPrices implements PriceLookup {
    private final Orders orders;

    OrderPrices(Orders orders) {
        this.orders = orders;
    }

    @Override
    public BigDecimal total(String sku, int quantity) {
        return orders.total(sku, quantity);
    }
}
JAVA
cat > "$o/Discounts.java" <<'JAVA'
package com.acme.shop.orders;

import java.math.BigDecimal;
import org.springframework.stereotype.Service;

@Service
public class Discounts {
    private final Orders orders;

    Discounts(Orders orders) {
        this.orders = orders;
    }

    public BigDecimal discounted(String sku, int quantity) {
        return orders.total(sku, quantity).multiply(new BigDecimal("0.9"));
    }
}
JAVA
cat > "$t/HygieneTests.java" <<'JAVA'
package com.acme.shop.orders;

import static org.assertj.core.api.Assertions.assertThat;

import com.acme.shop.catalog.Catalog;
import java.time.Duration;
import java.time.Instant;
import java.util.function.BooleanSupplier;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

@ExtendWith(MockitoExtension.class)
class HygieneTests {
    @Mock
    Orders orders;

    @Mock
    Catalog catalog;

    @Test
    void sleepsForTheWork() throws InterruptedException {
        Thread.sleep(10);
        assertThat(orders).isNotNull();
    }

    @Test
    void waitsForTheCondition() {
        awaitUntil(() -> true);
        assertThat(catalog).isNotNull();
    }

    static void awaitUntil(BooleanSupplier condition) {
        Instant giveUp = Instant.now().plus(Duration.ofSeconds(1));
        while (!condition.getAsBoolean() && Instant.now().isBefore(giveUp)) {
            try {
                Thread.sleep(10);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new AssertionError(interrupted);
            }
        }
    }
}
JAVA
"$MVN" -B test -Dtest=CodeRulesTests,DesignRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
for rule in CodeRulesTests.testsWaitForWhatTheyNeed CodeRulesTests.unitTestsRunTheirOwnModulesServices \
    CodeRulesTests.controllersDontExposeEntities DesignRulesTests.beansDoMoreThanPassCallsOn; do
  if grep -q "$rule" out.log; then pass "$rule"; else fail "$rule did not fail"; fi
done
for case in "HygieneTests.sleepsForTheWork()> calls method <java.lang.Thread.sleep" \
    "Field <com.acme.shop.orders.HygieneTests.orders> mocks Orders, a service of module orders" \
    "AccountController.rename(com.acme.shop.orders.Account)> exposes the entity Account" \
    "Class <com.acme.shop.orders.OrderFacade> passes every call on to its field orders: total"; do
  if grep -qF "$case" out.log; then pass "hygiene: $case"; else fail "hygiene: no violation for $case"; fi
done
for healthy in "HygieneTests.awaitUntil" "HygieneTests.catalog" "AccountController.me" "AccountController.mine" "OrderPrices" "Discounts" "ShippingAPI"; do
  if grep -E '^(Method|Field|Class|Constructor) <|^[A-Z][a-z]+ <' out.log | grep -qF "$healthy"; then fail "hygiene: $healthy was reported"; else pass "hygiene: $healthy passes"; fi
done
if ! grep -q "Tests run:" out.log; then tail -40 out.log; fi
reset

# Which module a service is in: the one named to the installer, else the first package. In a project without modules that
# package is a layer, so mocking a service beside the tested one is an ordinary unit test.
mkdir -p src/main/java/com/acme/shop/area/billing src/main/java/com/acme/shop/area/returns src/test/java/com/acme/shop/area/returns
printf 'package com.acme.shop.area.billing;\n\n@org.springframework.stereotype.Service\npublic class Bills {}\n' > src/main/java/com/acme/shop/area/billing/Bills.java
printf 'package com.acme.shop.area.returns;\n\n@org.springframework.stereotype.Service\npublic class Returns {}\n' > src/main/java/com/acme/shop/area/returns/Returns.java
printf 'package com.acme.shop.area.returns;\n\nimport org.mockito.Mock;\n\nclass RefundTests {\n    @Mock\n    private Returns returns;\n\n    @Mock\n    private com.acme.shop.area.billing.Bills bills;\n}\n' \
  > src/test/java/com/acme/shop/area/returns/RefundTests.java
support=src/test/java/com/acme/shop/HarnessSupport.java
own_service() { "$MVN" -B test '-Dtest=CodeRulesTests#unitTestsRunTheirOwnModulesServices' -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; }
if ! own_service && grep -q "was violated (2 times)" out.log; then pass "own module's service: without names, the first package is the module"
else fail "own module's service: expected both mocks of the package area"; tail -40 out.log; fi
perl -0pi -e 's|MODULES = List\.of\(\)|MODULES = List.of("area.billing", "area.returns")|' $support
if ! own_service && grep -q "was violated (1 times)" out.log && grep -q "mocks Returns, a service of module area.returns" out.log; then
  pass "own module's service: a named module inside a package is a module of its own"
else fail "own module's service: the named modules weren't told apart"; tail -40 out.log; fi
perl -pi -e 's|, "area.returns"\)|)|' $support
if ! own_service && grep -q "was violated (1 times)" out.log && grep -q "mocks Returns, a service of module area.returns" out.log; then
  pass "own module's service: a package beside a named module is a module of its own"
else fail "own module's service: a package beside a named module was taken for part of another"; tail -40 out.log; fi
perl -pi -e 's|HAS_MODULES = true|HAS_MODULES = false|' $support
if own_service; then pass "own module's service: not asked where nothing declares modules"
else fail "own module's service: a layer was taken for a module"; tail -40 out.log; fi
reset

# test-writing block begin
# One build for the rules on Spring tests: a test class that throws the context away, Spring tests that start their
# own containers, directly or through an abstract base class, controller tests around a standalone MockMvc, and tests
# that wait with no deadline. A plain JUnit class with a container, a @WebMvcTest, testers built from the context and
# waits with a limit pass.
test_dependencies() {
  perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-testcontainers</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.testcontainers</groupId><artifactId>testcontainers-junit-jupiter</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-webmvc</artifactId></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-webmvc-test</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-security</artifactId></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-security-test</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-tx</artifactId></dependency>|' pom.xml
}
test_dependencies
t=src/test/java/com/acme/shop/orders
cat > "$t/DirtyTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;

@SpringBootTest
@DirtiesContext
class DirtyTests {
    @Test
    @DirtiesContext
    void dirties() {}
}
JAVA
cat > "$t/OwnContainerTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.boot.test.context.SpringBootTest;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;

@SpringBootTest
@Testcontainers
class OwnContainerTests {
    @Container
    static GenericContainer<?> box = new GenericContainer<>("alpine:3");
}
JAVA
cat > "$t/AbstractSpringBase.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.boot.test.context.SpringBootTest;

@SpringBootTest
abstract class AbstractSpringBase {}
JAVA
cat > "$t/InheritedContainerTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.testcontainers.containers.GenericContainer;
import org.testcontainers.junit.jupiter.Container;

class InheritedContainerTests extends AbstractSpringBase {
    @Container
    static GenericContainer<?> box = new GenericContainer<>("alpine:3");
}
JAVA
cat > "$t/PlainContainerTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.testcontainers.containers.GenericContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;

@Testcontainers
class PlainContainerTests {
    @Container
    static GenericContainer<?> box = new GenericContainer<>("alpine:3");
}
JAVA
cat > src/main/java/com/acme/shop/orders/OrderController.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
class OrderController {
    private final Orders orders;

    OrderController(Orders orders) {
        this.orders = orders;
    }

    @GetMapping("/orders/count")
    String count() {
        return orders.total("pen", 1).toPlainString();
    }
}
JAVA
cat > "$t/StandaloneTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.junit.jupiter.api.BeforeEach;
import org.mockito.Mockito;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

class StandaloneTests {
    MockMvc mvc;

    @BeforeEach
    void setUp() {
        mvc = MockMvcBuilders.standaloneSetup(new OrderController(Mockito.mock(Orders.class))).build();
    }
}
JAVA
cat > "$t/StandaloneTesterTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.mockito.Mockito;
import org.springframework.test.web.servlet.assertj.MockMvcTester;

class StandaloneTesterTests {
    MockMvcTester mvc = MockMvcTester.of(new OrderController(Mockito.mock(Orders.class)));
}
JAVA
cat > "$t/OrderControllerTests.java" <<'JAVA'
package com.acme.shop.orders;

import com.acme.shop.SecurityConfig;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest;
import org.springframework.context.annotation.Import;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.assertj.MockMvcTester;

@WebMvcTest(OrderController.class)
@Import(SecurityConfig.class)
class OrderControllerTests {
    @Autowired
    MockMvcTester mvc;

    @MockitoBean
    Orders orders;
}
JAVA
cat > "$t/ContextTesterTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.assertj.MockMvcTester;
import org.springframework.web.context.WebApplicationContext;

class ContextTesterTests {
    MockMvcTester fromContext(WebApplicationContext context) {
        return MockMvcTester.from(context);
    }

    MockMvcTester fromMockMvc(MockMvc mockMvc) {
        return MockMvcTester.create(mockMvc);
    }
}
JAVA
cat > "$t/WaitTests.java" <<'JAVA'
package com.acme.shop.orders;

import static org.awaitility.Awaitility.await;
import static org.junit.jupiter.api.Assertions.assertAll;

import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Future;
import org.junit.jupiter.api.Test;

class WaitTests {
    @Test
    void waitsOnALatch() throws InterruptedException {
        new CountDownLatch(1).await();
    }

    @Test
    void waitsOnAFuture() throws Exception {
        CompletableFuture.supplyAsync(() -> 1).get();
    }

    @Test
    void joinsInALambda() {
        assertAll(() -> CompletableFuture.completedFuture(1).join());
    }

    @Test
    void waitsThroughAHelper() throws Exception {
        result(CompletableFuture.completedFuture(1));
    }

    @Test
    void waitsForever() {
        await().forever().until(() -> true);
    }

    @Test
    void waitsOnPermits() throws InterruptedException {
        new java.util.concurrent.Semaphore(0).acquire(2);
        new java.util.concurrent.Semaphore(0).acquireUninterruptibly();
    }

    @Test
    void waitsOnACondition() throws InterruptedException {
        new java.util.concurrent.locks.ReentrantLock().newCondition().await();
    }

    @Test
    void waitsOnAFullQueue() throws InterruptedException {
        new java.util.concurrent.ArrayBlockingQueue<Integer>(1).put(1);
    }

    @Test
    void joinsAForkJoinTask() {
        java.util.concurrent.ForkJoinPool.commonPool().submit(() -> 1).join();
    }

    private static Object result(Future<?> future) throws Exception {
        return future.get();
    }
}
JAVA
cat > "$t/TimedWaitTests.java" <<'JAVA'
package com.acme.shop.orders;

import static java.util.concurrent.TimeUnit.SECONDS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

import java.time.Duration;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import org.junit.jupiter.api.Test;

class TimedWaitTests {
    @Test
    void waitsWithADeadline() throws Exception {
        new CountDownLatch(0).await(1, SECONDS);
        CompletableFuture<Integer> future = CompletableFuture.completedFuture(1);
        future.get(1, SECONDS);
        Thread thread = new Thread(() -> {});
        thread.start();
        thread.join(1000);
        assertThat(future).succeedsWithin(Duration.ofSeconds(1));
        await().atMost(Duration.ofSeconds(1)).until(() -> true);
        await().until(() -> true);
    }
}
JAVA
cat > src/main/java/com/acme/shop/orders/Notifier.java <<'JAVA'
package com.acme.shop.orders;

import org.springframework.stereotype.Component;

@Component
class Notifier {
    void orderPlaced(String sku) {}
}
JAVA
cat > src/main/java/com/acme/shop/SecurityConfig.java <<'JAVA'
package com.acme.shop;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.web.SecurityFilterChain;

@Configuration
public class SecurityConfig {
    @Bean
    SecurityFilterChain api(HttpSecurity http) throws Exception {
        return http.authorizeHttpRequests(requests -> requests.anyRequest().authenticated()).build();
    }
}
JAVA
web_test() {  # class, mocked type, extra annotation lines
  cat > "$t/$1.java" <<JAVA
package com.acme.shop.orders;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.assertj.MockMvcTester;

@SpringBootTest
@AutoConfigureMockMvc
class $1 {
    @MockitoBean
    $2 mocked;

    @Autowired
    MockMvcTester mvc;
}
JAVA
}
web_test MockedWebTests Orders
web_test GatewayMockTests java.time.Clock
web_test RollbackTests Notifier
cat > "$t/UnsecuredSliceTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest;

@WebMvcTest(OrderController.class)
class UnsecuredSliceTests {}
JAVA
cat > "$t/SecuredSlice.java" <<'JAVA'
package com.acme.shop.orders;

import com.acme.shop.SecurityConfig;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest;
import org.springframework.context.annotation.Import;

@Retention(RetentionPolicy.RUNTIME)
@WebMvcTest
@Import(SecurityConfig.class)
@interface SecuredSlice {}
JAVA
cat > "$t/ComposedSliceTests.java" <<'JAVA'
package com.acme.shop.orders;

@SecuredSlice
class ComposedSliceTests {}
JAVA
cat > "$t/ShopTest.java" <<'JAVA'
package com.acme.shop.orders;

import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.time.Clock;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.bean.override.mockito.MockitoBean;

@Retention(RetentionPolicy.RUNTIME)
@SpringBootTest
@ActiveProfiles("x")
@MockitoBean(types = Clock.class)
@interface ShopTest {}
JAVA
cat > "$t/SharedBase.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.ActiveProfiles;

@SpringBootTest
@ActiveProfiles("x")
abstract class SharedBase {}
JAVA
cat > "$t/OwnSettingsTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.ActiveProfiles;

@SpringBootTest
@ActiveProfiles("x")
class OwnSettingsTests {}
JAVA
cat > "$t/OwnPropertiesTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.boot.test.context.SpringBootTest;

@SpringBootTest(properties = "a=b")
class OwnPropertiesTests {}
JAVA
cat > "$t/OwnMockTests.java" <<'JAVA'
package com.acme.shop.orders;

import java.time.Clock;
import org.springframework.test.context.bean.override.mockito.MockitoBean;

class OwnMockTests extends SharedBase {
    @MockitoBean
    Clock clock;
}
JAVA
cat > "$t/Outer.java" <<'JAVA'
package com.acme.shop.orders;

import org.junit.jupiter.api.Nested;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.TestPropertySource;

@SpringBootTest
class Outer {
    @Nested
    @TestPropertySource(properties = "c=d")
    class Inner {}
}
JAVA
printf 'package com.acme.shop.orders;\n\nimport org.springframework.boot.test.context.SpringBootTest;\n\n@SpringBootTest\nclass BareTests {}\n' > "$t/BareTests.java"
printf 'package com.acme.shop.orders;\n\n@ShopTest\nclass SharedAnnotationTests {}\n' > "$t/SharedAnnotationTests.java"
printf 'package com.acme.shop.orders;\n\nclass BaseTests extends SharedBase {}\n' > "$t/BaseTests.java"
perl -0pi -e 's|(class OrdersModuleTests \{)|$1\n    \@org.springframework.test.context.bean.override.mockito.MockitoBean\n    com.acme.shop.catalog.Catalog catalog;\n|' "$t/OrdersModuleTests.java"
cat > "$t/ShopApiTest.java" <<'JAVA'
package com.acme.shop.orders;

import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import org.springframework.boot.test.context.SpringBootTest;

@Retention(RetentionPolicy.RUNTIME)
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@interface ShopApiTest {}
JAVA
cat > "$t/RollbackApiTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.transaction.annotation.Transactional;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@Transactional
class RollbackApiTests {}
JAVA
cat > "$t/RollbackMethodTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.junit.jupiter.api.Test;
import org.springframework.transaction.annotation.Transactional;

@ShopApiTest
class RollbackMethodTests {
    @Test
    @Transactional
    void creates() {}
}
JAVA
cat > "$t/MockMvcTransactionalTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.transaction.annotation.Transactional;

@SpringBootTest
@AutoConfigureMockMvc
@Transactional
class MockMvcTransactionalTests {}
JAVA
# A test Spring runs through @SpringJUnitConfig has no @BootstrapWith; the rules on Spring tests still see it.
cat > "$t/JUnitConfigTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.test.context.junit.jupiter.SpringJUnitConfig;
import org.testcontainers.junit.jupiter.Testcontainers;

@SpringJUnitConfig
@Testcontainers
class JUnitConfigTests {}
JAVA
# A shared annotation that mocks a type a controller takes is the shared place the harness asks for, not a web test.
cat > "$t/ShopWebTest.java" <<'JAVA'
package com.acme.shop.orders;

import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.test.context.bean.override.mockito.MockitoBean;

@Retention(RetentionPolicy.RUNTIME)
@SpringBootTest
@AutoConfigureMockMvc
@MockitoBean(types = Orders.class)
@interface ShopWebTest {}
JAVA
cat > "$t/SharedMockTests.java" <<'JAVA'
package com.acme.shop.orders;

@ShopWebTest
class SharedMockTests {}
JAVA
cat > "$t/ModuleBaseTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.modulith.test.ApplicationModuleTest;

@ApplicationModuleTest
abstract class ModuleBaseTests {}
JAVA
cat > "$t/InheritedModuleTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.springframework.test.context.bean.override.mockito.MockitoBean;

class InheritedModuleTests extends ModuleBaseTests {
    @MockitoBean
    java.time.Clock clock;
}
JAVA
# Boot 3's names for the two slice annotations, as stand-ins: the rules must check a Boot 3 build's tests too.
boot3=src/test/java/org/springframework/boot/test/autoconfigure/web/servlet
mkdir -p "$boot3"
stand_in() {  # annotation, line above it
  printf 'package org.springframework.boot.test.autoconfigure.web.servlet;\n\n@java.lang.annotation.Retention(java.lang.annotation.RetentionPolicy.RUNTIME)\n%s\npublic @interface %s {\n    Class<?>[] value() default {};\n}\n' \
    "$2" "$1" > "$boot3/$1.java"
}
# Boot 3's @WebMvcTest, like Boot 4's, is a Spring test through @BootstrapWith.
stand_in WebMvcTest '@org.springframework.test.context.BootstrapWith(org.springframework.test.context.support.DefaultTestContextBootstrapper.class)'
stand_in AutoConfigureMockMvc ''
printf 'package com.acme.shop.orders;\n\n@org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest(OrderController.class)\nclass Boot3SliceTests {}\n' \
  > "$t/Boot3SliceTests.java"
printf 'package com.acme.shop.orders;\n\n@org.springframework.boot.test.context.SpringBootTest\n@org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc\nclass Boot3WebTests {\n    @org.springframework.test.context.bean.override.mockito.MockitoBean\n    Orders mocked;\n}\n' \
  > "$t/Boot3WebTests.java"
# test-writing block plants end
"$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
for rule in CodeRulesTests.testsLeaveTheContextClean CodeRulesTests.springTestsTakeContainersFromTheContext \
    CodeRulesTests.controllerTestsGoThroughSpringMvc CodeRulesTests.testsWaitWithADeadline \
    CodeRulesTests.webTestsLoadOnlyTheWebLayer CodeRulesTests.webSlicesUseTheAppsSecurity \
    CodeRulesTests.springBootTestsShareOneConfiguration CodeRulesTests.integrationTestsCleanUpInsteadOfRollingBack; do
  if grep -q "$rule" out.log; then pass "$rule"; else fail "$rule did not fail"; fi
done
for case in "Class <com.acme.shop.orders.DirtyTests> is annotated with @DirtiesContext" \
    "Method <com.acme.shop.orders.DirtyTests.dirties()> is annotated with @DirtiesContext" \
    "Class <com.acme.shop.orders.OwnContainerTests> is annotated with @Testcontainers" \
    "Field <com.acme.shop.orders.OwnContainerTests.box> is a @Container" \
    "Field <com.acme.shop.orders.InheritedContainerTests.box> is a @Container" \
    "Method <com.acme.shop.orders.StandaloneTests.setUp()> calls method <org.springframework.test.web.servlet.setup.MockMvcBuilders.standaloneSetup" \
    "StandaloneTesterTests.<init>()> calls method <org.springframework.test.web.servlet.assertj.MockMvcTester.of" \
    "WaitTests.waitsOnALatch()> calls method <java.util.concurrent.CountDownLatch.await()>" \
    "WaitTests.waitsOnAFuture()> calls method <java.util.concurrent.CompletableFuture.get()>" \
    "WaitTests.joinsInALambda()> calls method <java.util.concurrent.CompletableFuture.join()>" \
    "WaitTests.result(java.util.concurrent.Future)> calls method <java.util.concurrent.Future.get()>" \
    "WaitTests.waitsForever()> calls method <org.awaitility.core.ConditionFactory.forever()>" \
    "WaitTests.waitsOnPermits()> calls method <java.util.concurrent.Semaphore.acquire(int)>" \
    "WaitTests.waitsOnPermits()> calls method <java.util.concurrent.Semaphore.acquireUninterruptibly()>" \
    "WaitTests.waitsOnACondition()> calls method <java.util.concurrent.locks.Condition.await()>" \
    "WaitTests.waitsOnAFullQueue()> calls method <java.util.concurrent.ArrayBlockingQueue.put(java.lang.Object)>" \
    "WaitTests.joinsAForkJoinTask()> calls method <java.util.concurrent.ForkJoinTask.join()>" \
    "Class <com.acme.shop.orders.MockedWebTests> starts the whole application and mocks Orders, which a controller takes" \
    "Class <com.acme.shop.orders.UnsecuredSliceTests> is a @WebMvcTest that doesn't import SecurityConfig" \
    "Class <com.acme.shop.orders.Boot3SliceTests> is a @WebMvcTest that doesn't import SecurityConfig" \
    "Class <com.acme.shop.orders.Boot3WebTests> starts the whole application and mocks Orders, which a controller takes" \
    "Class <com.acme.shop.orders.OwnSettingsTests> declares @ActiveProfiles itself" \
    "Class <com.acme.shop.orders.OwnPropertiesTests> declares @SpringBootTest with its own attributes" \
    "Field <com.acme.shop.orders.OwnMockTests.clock> is a @MockitoBean of the test class itself" \
    "Class <com.acme.shop.orders.Outer\$Inner> declares @TestPropertySource itself" \
    "Class <com.acme.shop.orders.RollbackApiTests> rolls back a transaction the server never joined" \
    "Method <com.acme.shop.orders.RollbackMethodTests.creates()> rolls back a transaction the server never joined" \
    "Class <com.acme.shop.orders.JUnitConfigTests> is annotated with @Testcontainers"; do
  if grep -qF "$case" out.log; then pass "test-writing: $case"; else fail "test-writing: no violation for $case"; fi
done
for healthy in "PlainContainerTests" "OrderControllerTests" "ContextTesterTests" "TimedWaitTests" "ComposedSliceTests" "BareTests" "SharedAnnotationTests" "BaseTests" "SharedBase>" "OrdersModuleTests" "InheritedModuleTests"; do
  if grep -E '^(Method|Field|Class|Constructor) <' out.log | grep -qF "$healthy"; then fail "test-writing: $healthy was reported"; else pass "test-writing: $healthy passes"; fi
done
if grep -qF "MockMvcTransactionalTests> rolls back" out.log; then fail "test-writing: a MockMvc test's rollback was reported"; else pass "test-writing: a MockMvc test may roll back"; fi
# Mocking what no controller takes is fine for webTestsLoadOnlyTheWebLayer; springBootTestsShareOneConfiguration still asks for a shared place.
for unmocked in GatewayMockTests RollbackTests SharedMockTests; do
  if grep -qF "$unmocked> starts the whole application" out.log; then fail "test-writing: $unmocked was reported as a web test"; else pass "test-writing: $unmocked mocks nothing a controller takes"; fi
done
if ! grep -q "Tests run:" out.log; then tail -40 out.log; fi
reset

# A project recorded before the rules on Spring tests existed: each fails on the old code until baseline.py runs
# again, and after that only new violations fail. The rule test without them stands in for the older harness.
rules=src/test/java/com/acme/shop/CodeRulesTests.java
cp "$rules" "$WORK.rules"
for rule in testsLeaveTheContextClean springTestsTakeContainersFromTheContext controllerTestsGoThroughSpringMvc \
    testsWaitWithADeadline webTestsLoadOnlyTheWebLayer webSlicesUseTheAppsSecurity springBootTestsShareOneConfiguration \
    integrationTestsCleanUpInsteadOfRollingBack; do
  perl -0pi -e "s/\R    \@Test\R    void $rule\(\) \{.*?\R    \}\R//s" "$rules"
done
dirty() {  # class name
  printf 'package com.acme.shop.orders;\n\nimport org.springframework.boot.test.context.SpringBootTest;\nimport org.springframework.test.annotation.DirtiesContext;\n\n@SpringBootTest\n@DirtiesContext\nclass %s {}\n' "$1" \
    > "src/test/java/com/acme/shop/orders/$1.java"
}
old_test() {  # class, imports and annotations, body
  printf 'package com.acme.shop.orders;\n\n%s\nclass %s {\n%s\n}\n' "$2" "$1" "$3" > "src/test/java/com/acme/shop/orders/$1.java"
}
test_dependencies
printf 'package com.acme.shop.orders;\n\n@org.springframework.web.bind.annotation.RestController\nclass OrderController {\n    OrderController(Orders orders) {}\n}\n' \
  > src/main/java/com/acme/shop/orders/OrderController.java
printf 'package com.acme.shop;\n\n@org.springframework.context.annotation.Configuration\npublic class SecurityConfig {\n    @org.springframework.context.annotation.Bean\n    org.springframework.security.web.SecurityFilterChain api(org.springframework.security.config.annotation.web.builders.HttpSecurity http) throws Exception {\n        return http.build();\n    }\n}\n' \
  > src/main/java/com/acme/shop/SecurityConfig.java
mkdir -p src/main/java/com/fasterxml/jackson/databind
printf 'package com.fasterxml.jackson.databind;\n\npublic class ObjectMapper {}\n' > src/main/java/com/fasterxml/jackson/databind/ObjectMapper.java
old_test OldMapperTests '' $'    void write(com.fasterxml.jackson.databind.ObjectMapper mapper) {}'
dirty OldDirtyTests
old_test OldContainerTests $'@org.springframework.boot.test.context.SpringBootTest\n@org.testcontainers.junit.jupiter.Testcontainers' ''
old_test OldStandaloneTests '' $'    @org.junit.jupiter.api.Test\n    void builds() {\n        org.springframework.test.web.servlet.setup.MockMvcBuilders.standaloneSetup(new OrderController(org.mockito.Mockito.mock(Orders.class))).build();\n    }'
old_test OldWaitTests '' $'    @org.junit.jupiter.api.Test\n    void waits() throws InterruptedException {\n        new java.util.concurrent.CountDownLatch(0).await();\n    }'
old_test OldWebTests $'@org.springframework.boot.test.context.SpringBootTest\n@org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc' \
  $'    @org.springframework.test.context.bean.override.mockito.MockitoBean\n    Orders orders;'
old_test OldSliceTests '@org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest(OrderController.class)' ''
old_test OldSettingsTests $'@org.springframework.boot.test.context.SpringBootTest\n@org.springframework.test.context.ActiveProfiles("old")' ''
old_test OldRollbackTests $'@org.springframework.boot.test.context.SpringBootTest(webEnvironment = org.springframework.boot.test.context.SpringBootTest.WebEnvironment.RANDOM_PORT)\n@org.springframework.transaction.annotation.Transactional' ''
python3 "$HARNESS/baseline.py" . > baseline.log 2>&1 || { fail "upgrade: baseline.py failed on the older rules"; tail -30 baseline.log; }
cp "$WORK.rules" "$rules"
"$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
for case in "Class <com.acme.shop.orders.OldDirtyTests> is annotated with @DirtiesContext" \
    "Class <com.acme.shop.orders.OldContainerTests> is annotated with @Testcontainers" \
    "Method <com.acme.shop.orders.OldStandaloneTests.builds()> calls method <org.springframework.test.web.servlet.setup.MockMvcBuilders.standaloneSetup" \
    "Method <com.acme.shop.orders.OldWaitTests.waits()> calls method <java.util.concurrent.CountDownLatch.await()>" \
    "Class <com.acme.shop.orders.OldWebTests> starts the whole application and mocks Orders, which a controller takes" \
    "Class <com.acme.shop.orders.OldSliceTests> is a @WebMvcTest that doesn't import SecurityConfig" \
    "Class <com.acme.shop.orders.OldSettingsTests> declares @ActiveProfiles itself" \
    "Class <com.acme.shop.orders.OldRollbackTests> rolls back a transaction the server never joined"; do
  if grep -qF "$case" out.log; then pass "upgrade: a rule added after baseline.py fails on old code: $case"
  else fail "upgrade: no failure on old code for $case"; fi
done
if ! grep -q "Tests run:" out.log; then tail -40 out.log; fi
python3 "$HARNESS/baseline.py" . > baseline.log 2>&1 || { fail "upgrade: baseline.py failed on the new rules"; tail -30 baseline.log; }
if "$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  pass "upgrade: rerunning baseline.py records the new rules' violations"
else fail "upgrade: CodeRulesTests failed after baseline.py ran again"; tail -40 out.log; fi
# A harness update that rewords a rule's reason keeps its record; the new violation below then fails under the new
# wording.
perl -pi -e 's/\@DirtiesContext throws the Spring context away/Reworded: \@DirtiesContext throws the Spring context away/' "$rules"
recorded=$(cat src/test/resources/archunit_store/* | cksum)
if ! grep -qF 'Reworded: @DirtiesContext' "$rules"; then fail "upgrade: the rule's reason was not reworded"
elif "$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 \
    && [ "$(cat src/test/resources/archunit_store/* | cksum)" = "$recorded" ]; then
  pass "upgrade: a rule whose reason was reworded keeps its record"
else fail "upgrade: rewording a rule's reason dropped its record"; tail -40 out.log; fi
dirty NewDirtyTests
# Also for a team that forbids changes to the store, or has ArchUnit record everything again.
for setting in store.default.allowStoreUpdate=true store.default.allowStoreUpdate=false refreeze=true; do
  if "$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false -Dharness.productionOnly=true \
      -Darchunit.freeze.$setting > out.log 2>&1 && [ "$(cat src/test/resources/archunit_store/* | cksum)" = "$recorded" ]; then
    pass "end of turn: with only production code changed, rules on the tests wait and keep their record ($setting)"
  else fail "end of turn: a rule on the tests ran or lost its record ($setting)"; tail -40 out.log; fi
done
printf 'package com.acme.shop.orders;\n\nclass NewMapper {\n    void write(com.fasterxml.jackson.databind.ObjectMapper mapper) {}\n}\n' \
  > src/main/java/com/acme/shop/orders/NewMapper.java
if "$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false -Dharness.productionOnly=true > out.log 2>&1; then
  fail "end of turn: Jackson 2 in new production code passed"
elif grep -qF "NewMapper.write" out.log && ! grep -qF "OldMapperTests" out.log \
    && [ "$(cat src/test/resources/archunit_store/* | cksum)" = "$recorded" ]; then
  pass "end of turn: a rule on all code still checks production code, and keeps its record of the tests"
else fail "end of turn: Jackson 2 in new production code, or its record"; tail -40 out.log; fi
rm src/main/java/com/acme/shop/orders/NewMapper.java
if "$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  fail "upgrade: a new violation passed"
elif grep -qF "NewDirtyTests" out.log && ! grep -E '^Class <' out.log | grep -qF "OldDirtyTests" \
    && grep -qF "Reworded: @DirtiesContext" out.log; then
  pass "upgrade: only the new violation fails, under the reworded reason"
else fail "upgrade: CodeRulesTests did not name only the new violation"; tail -40 out.log; fi
rm -f baseline.log "$WORK.rules"
reset
# test-writing block end

# parallel block begin
# --parallel-tests: classes side by side, Spring tests taking turns. The two lock rules fail on a Spring test without
# the lock and on a test that changes JVM-wide state without its own, pass with them, and stay quiet with parallel
# execution off. A parallel key in the pom fails BuildSetupTests. LogLeakCheck still blames the right test. With the
# sample's own Spring tests locked, the whole build passes three times side by side and once without.
parallel_base=$(git rev-parse HEAD)
python3 "$HARNESS/apply_harness.py" . --parallel-tests > out.log 2>&1 || { fail "parallel: apply_harness.py --parallel-tests failed"; tail -20 out.log; }
if grep -q "^junit.jupiter.execution.parallel.mode.classes.default=concurrent$" src/test/resources/junit-platform.properties \
  && ! grep -rq "spring.test.context.cache.pause" src/test/resources; then pass "parallel: --parallel-tests writes JUnit's settings, not the pause mode"
else fail "parallel: junit-platform.properties"; cat src/test/resources/junit-platform.properties; fi
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "parallel tests"
p=src/test/java/com/acme/shop/orders
spring_test() {  # class, annotation lines
  printf 'package com.acme.shop.orders;\n\nimport org.junit.jupiter.api.Test;\nimport org.junit.jupiter.api.parallel.*;\nimport org.springframework.boot.test.context.SpringBootTest;\n\n%s\nclass %s {\n    @Test\n    void runs() {}\n}\n' "$2" "$1" > "$p/$1.java"
}
spring_test UnlockedTests '@SpringBootTest'
cat > "$p/LockedShopTest.java" <<'JAVA'
package com.acme.shop.orders;

import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.springframework.boot.test.context.SpringBootTest;

@Retention(RetentionPolicy.RUNTIME)
@SpringBootTest
@ResourceLock("spring-context")
@interface LockedShopTest {}
JAVA
spring_test LockedTests '@LockedShopTest'
spring_test ConcurrentTests $'@LockedShopTest\n@Execution(ExecutionMode.CONCURRENT)'
global_test() {  # class, annotation lines, call
  printf 'package com.acme.shop.orders;\n\nimport org.junit.jupiter.api.Test;\nimport org.junit.jupiter.api.parallel.*;\n\n%s\nclass %s {\n    @Test\n    void changes() {\n        %s;\n    }\n}\n' "$2" "$1" "$3" > "$p/$1.java"
}
global_test PropertyTests '' 'System.setProperty("shop.mode", "x")'
global_test LockedPropertyTests '@ResourceLock(Resources.SYSTEM_PROPERTIES)' 'System.setProperty("shop.mode", "x")'
global_test ZoneTests '' 'java.util.TimeZone.setDefault(null)'
capture_test() {  # class, annotation line
  printf 'package com.acme.shop.orders;\n\nimport org.junit.jupiter.api.Test;\nimport org.junit.jupiter.api.extension.ExtendWith;\nimport org.junit.jupiter.api.parallel.*;\nimport org.springframework.boot.test.system.OutputCaptureExtension;\n\n@ExtendWith(OutputCaptureExtension.class)\n%s\nclass %s {\n    @Test\n    void captures() {}\n}\n' "$2" "$1" > "$p/$1.java"
}
capture_test CaptureTests '@ResourceLock(Resources.SYSTEM_OUT)'
capture_test IsolatedCaptureTests '@Isolated'
"$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
for case in "Class <com.acme.shop.orders.UnlockedTests> is a Spring test that holds neither" \
    "Class <com.acme.shop.orders.ConcurrentTests> is a Spring test that runs with @Execution(CONCURRENT)" \
    "Class <com.acme.shop.OrdersTests> is a Spring test that holds neither" \
    "Class <com.acme.shop.orders.OrdersModuleTests> is a Spring test that holds neither" \
    "Class <com.acme.shop.catalog.CatalogModuleTests> is a Spring test that holds neither" \
    "PropertyTests.changes()> calls method <java.lang.System.setProperty(java.lang.String, java.lang.String)>" \
    "ZoneTests.changes()> calls method <java.util.TimeZone.setDefault(java.util.TimeZone)>" \
    "without @ResourceLock(Resources.TIME_ZONE)" \
    "Class <com.acme.shop.orders.CaptureTests> captures System.out and System.err without @Isolated"; do
  if grep -qF "$case" out.log; then pass "parallel: $case"; else fail "parallel: no violation for $case"; fi
done
for healthy in "LockedTests>" "LockedPropertyTests" "IsolatedCaptureTests"; do
  if grep -E '^(Method|Field|Class|Constructor) <' out.log | grep -qF "$healthy"; then fail "parallel: $healthy was reported"; else pass "parallel: $healthy passes"; fi
done
perl -pi -e 's/parallel.enabled=true/parallel.enabled=false/' src/test/resources/junit-platform.properties
"$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
if grep -qE "springTestsHoldTheContextLock|testsThatChangeGlobalStateHoldItsLock" out.log; then fail "parallel: a lock rule failed with parallel execution off"
elif grep -q "Tests run:" out.log; then pass "parallel: the lock rules are quiet with parallel execution off"
else fail "parallel: CodeRulesTests did not run"; tail -40 out.log; fi
"$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false -Djunit.jupiter.execution.parallel.enabled=true > out.log 2>&1 || true
if grep -qF "Class <com.acme.shop.orders.UnlockedTests> is a Spring test that holds neither" out.log; then pass "parallel: a -D on the command line turns the lock rules on"
else fail "parallel: the lock rules ignored -Djunit.jupiter.execution.parallel.enabled=true"; fi
git checkout -q -- . && git clean -qf -- src/test/java
perl -0pi -e "s|(<plugins>)|\$1\n      <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-surefire-plugin</artifactId><configuration><properties><configurationParameters>junit.jupiter.execution.parallel.enabled=true</configurationParameters></properties></configuration></plugin>|" pom.xml
if "$MVN" -B test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then fail "BuildSetupTests: a parallel key in the pom passed"
elif grep -qF "maven-surefire-plugin junit.jupiter.execution.parallel.enabled wins over" out.log; then pass "BuildSetupTests: a parallel key in the pom"
else fail "BuildSetupTests: a parallel key in the pom failed for another reason"; tail -40 out.log; fi
git checkout -q -- pom.xml
perl -0pi -e "s|(<plugins>)|\$1\n      <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-surefire-plugin</artifactId><configuration><properties><configurationParameters>junit.jupiter.execution.parallel.enabled=false</configurationParameters></properties></configuration></plugin>|" pom.xml
if "$MVN" -B test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then pass "BuildSetupTests: parallel execution switched off in the pom"
else fail "BuildSetupTests: parallel.enabled=false in the pom failed"; grep -F "wins over" out.log | head -3; fi
git checkout -q -- pom.xml
# LogLeakCheck: an executor of a Spring test logs a secret while a unit test may run beside it; the failure names the
# executor's thread and the tests running then, the Spring test among them, and the unit test itself passes.
leak_tests() {  # what the executor logs
  cat > "$p/LeakUnitTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.junit.jupiter.api.Test;

class LeakUnitTests {
    @Test
    void runsBeside() {
        long until = System.nanoTime() + 2_000_000_000L;
        while (System.nanoTime() < until) {
            Thread.onSpinWait();
        }
    }
}
JAVA
  cat > "$p/LeakSpringTests.java" <<JAVA
package com.acme.shop.orders;

import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.slf4j.LoggerFactory;
import org.springframework.boot.test.context.SpringBootTest;

@SpringBootTest
@ResourceLock("spring-context")
class LeakSpringTests {
    @Test
    void logsInTheBackground() throws Exception {
        var executor = Executors.newSingleThreadExecutor();
        executor.submit(() -> LoggerFactory.getLogger(Orders.class).info("$1")).get(5, TimeUnit.SECONDS);
        executor.shutdown();
    }
}
JAVA
}
leak_tests "signed in with password=hunter2"
"$MVN" -B test -Dtest='Leak*Tests' -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
if grep -Eq "logged a credential on thread pool-[0-9]+-thread-[0-9]+ while [^.]*LeakSpringTests\.logsInTheBackground" out.log \
  && grep -Eq "Tests run: 1, Failures: 0, Errors: 0, Skipped: 0, .* in com\.acme\.shop\.orders\.LeakUnitTests" out.log; then pass "parallel: LogLeakCheck names the executor's thread and the tests running then"
else fail "parallel: LogLeakCheck attribution"; grep -E "Tests run|FAIL|ERROR|logged" out.log | head -20; fi
perl -pi -e 's/parallel.enabled=true/parallel.enabled=false/' src/test/resources/junit-platform.properties
"$MVN" -B test -Dtest='Leak*Tests' -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
if grep -q "LeakSpringTests.logsInTheBackground" out.log && grep -qF "logged a credential" out.log; then pass "parallel: with parallel off LogLeakCheck still fails the Spring test"
else fail "parallel: LogLeakCheck with parallel off"; grep -E "Tests run|FAIL|ERROR|logged" out.log | head -20; fi
git checkout -q -- src/test/resources/junit-platform.properties
leak_tests "order 42 placed"
if "$MVN" -B test -Dtest='Leak*Tests' -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then pass "parallel: a harmless background log passes"
else fail "parallel: a harmless background log failed"; grep -E "Tests run|FAIL|ERROR|logged" out.log | head -20; fi
git clean -qf -- src/test/java
cat > "$p/StrayLogTests.java" <<'JAVA'
package com.acme.shop.orders;

import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

class StrayLogTests {
    @Test
    void logsFromAThreadOfItsOwn() throws InterruptedException {
        Thread stray = new Thread(() -> LoggerFactory.getLogger(Orders.class).info("token=abc123"), "stray");
        stray.start();
        stray.join(5000);
    }
}
JAVA
if "$MVN" -B test -Dtest=StrayLogTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then fail "parallel: a secret logged on a thread of its own passed the run"
elif grep -qF "logged a credential on thread stray while StrayLogTests.logsFromAThreadOfItsOwn ran" out.log; then pass "parallel: a secret logged on a thread of its own names that thread and the test running then"
else fail "parallel: StrayLogTests failed for another reason"; tail -40 out.log; fi
git clean -qf -- src/test/java
# The sample's own Spring tests take the lock, and the whole build runs side by side three times, then once without.
for test in src/test/java/com/acme/shop/OrdersTests.java src/test/java/com/acme/shop/orders/OrdersModuleTests.java \
    src/test/java/com/acme/shop/catalog/CatalogModuleTests.java; do
  perl -0pi -e 's/\n(\@SpringBootTest|\@ApplicationModuleTest)/\n\@org.junit.jupiter.api.parallel.ResourceLock("spring-context")\n$1/' "$test"
done
"$MVN" -B -q spotless:apply
for run in 1 2 3; do
  if "$MVN" -B verify > out.log 2>&1; then pass "parallel: verify passes side by side (run $run)"
  else fail "parallel: verify failed side by side (run $run)"; grep -E "Tests run:|FAIL|ERROR" out.log | head -30; fi
done
perl -pi -e 's/parallel.enabled=true/parallel.enabled=false/' src/test/resources/junit-platform.properties
if "$MVN" -B verify > out.log 2>&1; then pass "parallel: verify passes with parallel execution off"
else fail "parallel: verify failed with parallel execution off"; grep -E "Tests run:|FAIL|ERROR" out.log | head -30; fi
git checkout -q -- src/test/resources/junit-platform.properties
# assess.py on the parallel copy: an unlocked Spring test is a finding and a work item, and --check passes its item
# only once the test holds the lock.
spring_test UnlockedTests '@SpringBootTest'
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "locked sample tests, one unlocked"
assessed=$(mktemp -d)
if python3 "$HARNESS/assess.py" . --out "$assessed" > "$assessed/assess.log" 2>&1 \
  && python3 - "$assessed/report.json" <<'PY'
import json, sys
report = json.load(open(sys.argv[1], encoding="utf-8"))
rule = "CodeRulesTests.springTestsHoldTheContextLock"
assert any(f["rule"] == rule and "UnlockedTests" in f["detail"] for f in report["findings"]), report["findings"]
assert any(item["rule"] == rule for item in report["work_items"]), report["work_items"]
assert not report["build_note"], report["build_note"]
assert report["test_contexts"]["without_context_lock"] == ["src/test/java/com/acme/shop/orders/UnlockedTests.java"]
PY
then pass "assess.py: reports a Spring test without the lock as a work item"
else fail "assess.py: no lock finding on the parallel copy"; tail -30 "$assessed/assess.log"; fi
item=$(python3 -c 'import json, sys; print(next((i["id"] for i in json.load(open(sys.argv[1]))["work_items"]
  if i["rule"] == "CodeRulesTests.springTestsHoldTheContextLock"), ""))' "$assessed/report.json")
if python3 "$HARNESS/assess.py" . --check "$item" --against "$assessed/report.json" --out "$assessed/open" > "$assessed/check.log" 2>&1
then fail "assess.py --check: passed the lock item while the test holds no lock"
elif grep -q "^FAIL" "$assessed/check.log"; then pass "assess.py --check: fails the lock item while the test holds no lock"
else fail "assess.py --check: failed for another reason"; tail -20 "$assessed/check.log"; fi
spring_test UnlockedTests $'@SpringBootTest\n@ResourceLock("spring-context")'
git -c user.name=ci -c user.email=ci@example.com commit -qam "lock it"
if python3 "$HARNESS/assess.py" . --check "$item" --against "$assessed/report.json" --out "$assessed/fixed" > "$assessed/check.log" 2>&1
then pass "assess.py --check: passes the lock item once the test holds the lock"
else fail "assess.py --check: rejected the locked test"; tail -20 "$assessed/check.log"; fi
rm -rf "$assessed"
git reset -q --hard "$parallel_base" && git clean -qfd
# parallel block end

echo "spring.aplication.name=typo" >> src/main/resources/application.properties
printf 'payments.mode=${PAYMENTS_MODE:fake}\n' > src/main/resources/application-local.properties
printf 'payments.mode=${PAYMENTS_MODE:fake}\n' >> src/main/resources/application.properties
printf 'management.endpoints.web.exposure.include=health,env\n' >> src/main/resources/application.properties
expect_failures test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "ConfigurationKeysTests: unknown key" 'spring\.aplication\.name' \
  "ConfigurationKeysTests: a stand-in default in shipped config" 'payments.mode falls back to fake .*Keep the key and drop only the default' \
  "ConfigurationKeysTests: env exposed on the public port" 'exposes env'

mkdir -p src/main/java/com/acme/shop/catalog/internal
printf 'package com.acme.shop.catalog.internal;\n\npublic class Discounts {\n    public static int percent() {\n        return 5;\n    }\n}\n' \
  > src/main/java/com/acme/shop/catalog/internal/Discounts.java
perl -pi -e 's|return catalog|int unused = com.acme.shop.catalog.internal.Discounts.percent();\n        return catalog|' \
  src/main/java/com/acme/shop/orders/Orders.java
expect_failure "ModuleBoundariesTests: use of another module's internal package" 'ModuleBoundariesTests|Violations' \
  test -Dtest=ModuleBoundariesTests -Dsurefire.failIfNoSpecifiedTests=false

# javac copies a constant into the class that reads it; the constant's class stays only in the constant pool.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.modulith</groupId><artifactId>spring-modulith-api</artifactId></dependency>|' pom.xml
perl -0pi -e 's|(public class Catalog \{\n)|$1    public static final String CURRENCY = "EUR";\n\n|' src/main/java/com/acme/shop/catalog/Catalog.java
mkdir -p src/main/java/com/acme/shop/billing
printf '@org.springframework.modulith.ApplicationModule(allowedDependencies = "catalog")\npackage com.acme.shop.billing;\n' \
  > src/main/java/com/acme/shop/billing/package-info.java
printf 'package com.acme.shop.billing;\n\npublic class Invoices {\n    public String currency() {\n        return com.acme.shop.catalog.Catalog.CURRENCY;\n    }\n}\n' \
  > src/main/java/com/acme/shop/billing/Invoices.java
if "$MVN" -B test -Dtest=ModuleBoundariesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  pass "ModuleBoundariesTests: an allowed dependency used only through a constant counts as used"
else fail "ModuleBoundariesTests: an allowed dependency used only through a constant was reported unused"; tail -40 out.log; fi
perl -pi -e 's|com\.acme\.shop\.catalog\.Catalog\.CURRENCY|"EUR"|' src/main/java/com/acme/shop/billing/Invoices.java
expect_failure "ModuleBoundariesTests: an allowed dependency nothing uses" "allows a dependency on 'catalog' that no code uses" \
  test -Dtest=ModuleBoundariesTests -Dsurefire.failIfNoSpecifiedTests=false
# orders depends on catalog. An event of its own that catalog listens to closes the cycle; one catalog declares doesn't.
stock_listener() {  # the event's import, the event
  printf 'package com.acme.shop.catalog;\n\n%bimport org.springframework.context.event.EventListener;\nimport org.springframework.stereotype.Component;\n\n@Component\nclass Stock {\n    @EventListener\n    void on(%s event) {}\n}\n' "$1" "$2" \
    > src/main/java/com/acme/shop/catalog/Stock.java
}
stock_listener 'import com.acme.shop.orders.OrderPlaced;\n' OrderPlaced
printf 'package com.acme.shop.orders;\n\npublic record OrderPlaced(String sku) {}\n' > src/main/java/com/acme/shop/orders/OrderPlaced.java
expect_failure "ModuleBoundariesTests: an event that closes a cycle, and who should declare it" \
  "To break a cycle, pick one dependency in it to remove" \
  test -Dtest=ModuleBoundariesTests -Dsurefire.failIfNoSpecifiedTests=false
stock_listener '' StockTaken
printf 'package com.acme.shop.catalog;\n\npublic interface StockTaken {\n    String sku();\n}\n' > src/main/java/com/acme/shop/catalog/StockTaken.java
printf 'package com.acme.shop.orders;\n\nimport com.acme.shop.catalog.StockTaken;\n\npublic record OrderPlaced(String sku) implements StockTaken {}\n' \
  > src/main/java/com/acme/shop/orders/OrderPlaced.java
expect_passes test -Dtest=ModuleBoundariesTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "ModuleBoundariesTests: an event the listener's module declares" 'Cycle detected'
reset
# Six modules that all use each other make 409 cycles, and ArchUnit lists the first 100: a record of whole cycles calls
# others new once one dependency is gone.
for a in 1 2 3 4 5 6; do
  mkdir -p src/main/java/com/acme/shop/m$a
  { printf 'package com.acme.shop.m%s;\n\npublic class M%s {\n' $a $a
    for b in 1 2 3 4 5 6; do [ $a = $b ] || printf '    void uses(com.acme.shop.m%s.M%s other) {}\n' $b $b; done
    echo '}'; } > src/main/java/com/acme/shop/m$a/M$a.java
done
boundaries="test -Dtest=ModuleBoundariesTests -Dsurefire.failIfNoSpecifiedTests=false"
record=src/test/resources/modulith_store
"$MVN" -B $boundaries -Dmodulith.store.record=true > out.log 2>&1 || { fail "cycles: recording failed"; tail -40 out.log; }
if [ "$(grep -c '^cycle|m[1-6]|m[1-6]$' $record)" -eq 30 ] && [ "$(wc -l < $record)" -eq 30 ]; then
  pass "cycles: the record holds each dependency on a cycle once"
else fail "cycles: the record holds something else"; head -40 $record; fi
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "tangled modules"
perl -ni -e 'print unless /m2\.M2/' src/main/java/com/acme/shop/m1/M1.java
if "$MVN" -B $boundaries > out.log 2>&1 && [ "$(git diff -U0 $record | grep '^[-+][^-+]')" = '-cycle|m1|m2' ]; then
  pass "cycles: removing one dependency passes and drops only that one from the record"
else fail "cycles: removing one dependency"; git diff --stat $record; grep -m3 'violations are new' out.log || true; fi
reset
perl -ni -e 'print unless /m2\.M2/' src/main/java/com/acme/shop/m1/M1.java
perl -pi -e 's|^}|    void uses(com.acme.shop.catalog.Catalog other) {}\n}|' src/main/java/com/acme/shop/m1/M1.java
perl -0pi -e 's|(\n\}\s*)$|\n    void uses(com.acme.shop.m1.M1 other) {}$1|' src/main/java/com/acme/shop/catalog/Catalog.java
if "$MVN" -B $boundaries > out.log 2>&1; then fail "cycles: a module joining a recorded cycle passed"
elif grep -q '2 module-boundary violations are new' out.log && grep -q "module 'catalog' depends on 'm1', which leads back: catalog -> m1 -> catalog" out.log; then
  pass "cycles: a module joining a recorded cycle fails, with the way back"
else fail "cycles: a module joining a recorded cycle failed for another reason"; tail -40 out.log; fi
if git diff --quiet $record; then pass "cycles: a failing run leaves the record as it was"
else fail "cycles: a failing run changed the record"; git diff --stat $record; fi
reset
echo 'cycle|m1,m2,m3,m4,m5,m6' > $record
git -c user.name=ci -c user.email=ci@example.com commit -qa --amend --no-edit
if "$MVN" -B $boundaries > out.log 2>&1 && [ "$(cat $record)" = 'cycle|m1,m2,m3,m4,m5,m6' ]; then
  pass "cycles: a record of whole cycles covers the dependencies between its modules"
else fail "cycles: a record of whole cycles"; cat $record; grep -m3 'violations are new' out.log || true; fi
echo 'cycle|m1,m2,m3,m4,m5' > $record
git -c user.name=ci -c user.email=ci@example.com commit -qa --amend --no-edit
expect_failure "cycles: a record of whole cycles covers no other module" '10 module-boundary violations are new' $boundaries
git reset -q --hard HEAD~1
# Spring Modulith looks for cycles in each root package by itself: the one inside com.acme.shared counts, also for the
# class directly in the root, and catalog and com.acme.shared.stock using each other doesn't.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.modulith</groupId><artifactId>spring-modulith-api</artifactId></dependency>|' pom.xml
perl -pi -e 's|^(\@SpringBootApplication)|\@org.springframework.modulith.Modulithic(additionalPackages = "com.acme.shared")\n$1|' src/main/java/com/acme/shop/ShopApplication.java
perl -0pi -e 's|(\n\}\s*)$|\n    void uses(com.acme.shared.stock.Stock other) {}$1|' src/main/java/com/acme/shop/catalog/Catalog.java
mkdir -p src/main/java/com/acme/shared/stock src/main/java/com/acme/shared/billing
printf 'package com.acme.shared.stock;\n\npublic class Stock {\n    void uses(com.acme.shop.catalog.Catalog other) {}\n}\n' > src/main/java/com/acme/shared/stock/Stock.java
printf 'package com.acme.shared.billing;\n\npublic class Bill {\n    void uses(com.acme.shared.Helper other) {}\n}\n' > src/main/java/com/acme/shared/billing/Bill.java
printf 'package com.acme.shared;\n\npublic class Helper {\n    void uses(com.acme.shared.billing.Bill other) {}\n}\n' > src/main/java/com/acme/shared/Helper.java
"$MVN" -B $boundaries -Dmodulith.store.record=true > out.log 2>&1 || { fail "cycles: recording two roots failed"; tail -40 out.log; }
if [ "$(grep -c '^cycle|.*billing' $record)" -eq 2 ] && [ "$(grep -c '^cycle' $record)" -eq 2 ]; then
  pass "cycles: each root package has its own"
else fail "cycles: two root packages gave other cycles"; cat $record; fi
reset

perl -0pi -e 's|(\n\}\s*)$|\n    public int size() {\n        return prices.size();\n    }$1|' src/main/java/com/acme/shop/catalog/Catalog.java
printf 'package com.acme.shop;\n\nclass CatalogSizeTests {\n    @org.junit.jupiter.api.Test\n    void counts() {\n        new com.acme.shop.catalog.Catalog().size();\n    }\n}\n' > src/test/java/com/acme/shop/CatalogSizeTests.java
expect_failure "UnusedCodeTests: a method only a test calls" 'is called only from tests' test -Dtest=UnusedCodeTests -Dsurefire.failIfNoSpecifiedTests=false

perl -0pi -e 's|(\n\}\s*)$|\n    public void setCurrency(String currency) {}$1|' src/main/java/com/acme/shop/catalog/Catalog.java
printf 'package com.acme.shop;\n\nclass CatalogCurrencyTests {\n    @org.junit.jupiter.api.Test\n    void sets() {\n        new com.acme.shop.catalog.Catalog().setCurrency("EUR");\n    }\n}\n' > src/test/java/com/acme/shop/CatalogCurrencyTests.java
printf 'greeting=Gr\374\337e\n' > src/main/resources/messages_de.properties
for folder in main test; do printf 'package com.acme.shop;\n\n// Gr\374\337e\nclass Latin%s {}\n' "$folder" > "src/$folder/java/com/acme/shop/Latin$folder.java"; done
expect_passes test -Dproject.build.sourceEncoding=ISO-8859-1 -Dtest=UnusedCodeTests,BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "UnusedCodeTests: a setter only a test calls is allowed, since binding calls it" 'is called only from tests' \
  "UnusedCodeTests and BuildSetupTests: Latin-1 properties and Java files" 'MalformedInputException'

# A builder's methods come as a set, and Lombok writes them all: which of them production calls says nothing. A method
# someone added to the builder, or to the class it builds, still counts.
mkdir -p src/main/java/lombok
printf 'package lombok;\n\n@java.lang.annotation.Retention(java.lang.annotation.RetentionPolicy.CLASS)\npublic @interface Generated {}\n' > src/main/java/lombok/Generated.java
cat > src/main/java/com/acme/shop/catalog/Voucher.java <<'JAVA'
package com.acme.shop.catalog;

public class Voucher {
    private final String code;

    private Voucher(String code) {
        this.code = code;
    }

    public static VoucherBuilder builder() {
        return new VoucherBuilder();
    }

    @lombok.Generated
    public Voucher withCode(String code) {
        return new Voucher(code);
    }

    public String shown() {
        return code;
    }

    public static class VoucherBuilder {
        private String code = "";

        public VoucherBuilder code(String code) {
            this.code = code;
            return this;
        }

        public Voucher build() {
            return new Voucher(code);
        }

        public void forget() {
            code = "";
        }
    }
}
JAVA
printf 'package com.acme.shop;\n\nimport com.acme.shop.catalog.Voucher;\n\nclass VoucherTests {\n    @org.junit.jupiter.api.Test\n    void builds() {\n        Voucher.VoucherBuilder builder = Voucher.builder().code("a");\n        builder.build().withCode("b").shown();\n        builder.forget();\n    }\n}\n' > src/test/java/com/acme/shop/VoucherTests.java
"$MVN" -B test -Dtest=UnusedCodeTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
if [ "$(grep -oE 'catalog\.Voucher[$A-Za-z]*\.\w+\([^)]*\)> is called only from tests' out.log | LC_ALL=C sort -u | tr '\n' ' ')" \
    = 'catalog.Voucher$VoucherBuilder.forget()> is called only from tests catalog.Voucher.shown()> is called only from tests ' ]
then pass "UnusedCodeTests: a builder only tests use is allowed, a method added to it isn't"
else fail "UnusedCodeTests: a builder's methods were not told from others"; grep "only from tests" out.log || tail -40 out.log; fi
reset

# A library that shares the base package is another team's to fix. In a module of a larger Maven build the same jar can be
# another module of it, installed before this one, and stays in.
OWN=$(mktemp -d)
cp -r . "$OWN/shop"
if (
  cd "$OWN/shop" \
    && mkdir -p target/library/com/acme/shop/commons \
    && printf 'package com.acme.shop.commons;\n\npublic class Regions {\n    public Thread sync = new Thread(() -> {});\n}\n' \
      > target/library/com/acme/shop/commons/Regions.java \
    && javac -d target/library target/library/com/acme/shop/commons/Regions.java \
    && jar cf target/commons.jar -C target/library com/acme/shop/commons/Regions.class \
    && "$MVN" -B -q install:install-file -Dfile=target/commons.jar -DgroupId=com.acme -DartifactId=harness-sample-commons -Dversion=1.0 -Dpackaging=jar \
    && perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>com.acme</groupId><artifactId>harness-sample-commons</artifactId><version>1.0</version></dependency>|' pom.xml \
    && "$MVN" -B test -Dtest=DesignRulesTests -Dsurefire.failIfNoSpecifiedTests=false \
    && echo '<project/>' > ../pom.xml \
    && ! "$MVN" -B test -Dtest=DesignRulesTests -Dsurefire.failIfNoSpecifiedTests=false > ../larger.log 2>&1 \
    && grep -q 'commons\.Regions' ../larger.log
) > own.log 2>&1; then pass "rules: a library with the project's base package is left out, a module of a larger build isn't"
else fail "rules: a library was judged, or a module of a larger build left out"; tail -40 own.log; fi
rm -rf "$OWN" own.log ~/.m2/repository/com/acme/harness-sample-commons

# Features wired up halfway, each beside one that only looks like it.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>\n    <dependency><groupId>jakarta.persistence</groupId><artifactId>jakarta.persistence-api</artifactId></dependency>\n    <dependency><groupId>jakarta.annotation</groupId><artifactId>jakarta.annotation-api</artifactId></dependency>\n    <dependency><groupId>org.hibernate.orm</groupId><artifactId>hibernate-envers</artifactId></dependency>|' pom.xml
mkdir -p src/main/java/com/acme/shop/support src/main/resources/db/migration
printf "CREATE TABLE ticket (id BIGINT, due_date DATE, region VARCHAR(9));\nINSERT INTO ticket (id, region) VALUES (1, 'EU');\n" \
  > src/main/resources/db/migration/V1__ticket.sql
cat > src/main/java/com/acme/shop/support/SupportSettings.java <<'JAVA'
package com.acme.shop.support;

import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties("shop.support")
public record SupportSettings(
        int maxOpen, int unreadLimit, String mode, Retry retry, Retry backup, String helpUrl, Desk desk,
        String unreadUrl, String contactUrl) {
    public record Desk(String openingHours, int unreadSeats) {}

    public record Retry(int attempts, int unreadDelay) {}
}
JAVA
cat > src/main/java/com/acme/shop/support/TicketStatus.java <<'JAVA'
package com.acme.shop.support;

enum TicketStatus {
    OPEN,
    WAITING,
    CANCELLED
}
JAVA
cat > src/main/java/com/acme/shop/support/Ticket.java <<'JAVA'
package com.acme.shop.support;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.OneToOne;
import java.time.LocalDate;
import java.util.UUID;

@Entity
class Ticket {
    @Id
    private Long id;

    private LocalDate dueDate;
    private String region;
    private String subject;
    private boolean closed;
    private boolean locked;
    private boolean escalated;
    private TicketStatus status = TicketStatus.OPEN;
    private UUID reference = UUID.randomUUID();
    private boolean blocked;
    private boolean archived;

    @OneToOne(mappedBy = "ticket")
    private Invoice invoice;

    UUID getReference() {
        return reference;
    }

    Invoice getInvoice() {
        return invoice;
    }

    boolean isBlocked() {
        return blocked;
    }

    void setBlocked(boolean blocked) {
        this.blocked = blocked;
    }

    boolean isArchived() {
        return archived;
    }

    void setArchived(boolean archived) {
        this.archived = archived;
    }

    LocalDate getDueDate() {
        return dueDate;
    }

    String getRegion() {
        return region;
    }

    String getSubject() {
        return subject;
    }

    void setSubject(String subject) {
        this.subject = subject;
    }

    boolean isClosed() {
        return closed;
    }

    void setClosed(boolean closed) {
        this.closed = closed;
    }

    boolean isLocked() {
        return locked;
    }

    void setLocked(boolean locked) {
        this.locked = locked;
    }

    boolean isEscalated() {
        return escalated;
    }

    void setEscalated(boolean escalated) {
        this.escalated = escalated;
    }

    TicketStatus getStatus() {
        return status;
    }

    void setStatus(TicketStatus status) {
        this.status = status;
    }
}
JAVA
cat > src/main/java/com/acme/shop/support/Invoice.java <<'JAVA'
package com.acme.shop.support;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.OneToOne;

/** Another system writes the payment column. */
@Entity
class Invoice {
    enum Payment {
        SENT,
        SETTLED
    }

    @Id
    private Long id;

    @OneToOne
    private Ticket ticket;

    @Column(insertable = false, updatable = false)
    private Payment payment;

    void setTicket(Ticket ticket) {
        this.ticket = ticket;
    }

    boolean settled() {
        return payment == Payment.SETTLED;
    }
}
JAVA
cat > src/main/java/com/acme/shop/support/TicketRepository.java <<'JAVA'
package com.acme.shop.support;

import java.time.LocalDate;
import java.util.List;

interface TicketRepository {
    String DUE = "select t.dueDate from Ticket t";

    interface Filed {
        boolean isArchived();
    }

    List<Filed> findByDueDateBefore(LocalDate cutoff);
}
JAVA
cat > src/main/java/com/acme/shop/support/Tickets.java <<'JAVA'
package com.acme.shop.support;

import jakarta.persistence.EntityManager;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Service;

@Service
@ConditionalOnProperty(prefix = "shop.support", name = "mode", havingValue = "desk")
class Tickets {
    static final String CANCEL = "update Ticket t set t.status = 'CANCELLED' where t.id = ?1";

    record View(String subject, String region, Object dueDate, boolean escalated, boolean locked, TicketStatus status) {}

    private final SupportSettings settings;

    Tickets(SupportSettings settings) {
        this.settings = settings;
    }

    Ticket open(String subject, int open) {
        if (open >= settings.maxOpen() * settings.retry().attempts()) {
            throw new IllegalStateException("too many");
        }
        Ticket ticket = new Ticket();
        ticket.setSubject(subject);
        ticket.setStatus(TicketStatus.OPEN);
        ticket.setEscalated(true);
        ticket.setLocked(true);
        ticket.setClosed(false);
        ticket.setBlocked(false);
        ticket.setArchived(false);
        new Invoice().setTicket(ticket);
        return ticket;
    }

    record Badge(boolean blocked) {}

    Badge badge(EntityManager tickets, Long id) {
        Ticket ticket = tickets.find(Ticket.class, id);
        if (ticket.isBlocked()) {
            throw new IllegalStateException("blocked");
        }
        return new Badge(ticket.isBlocked());
    }

    long filed(TicketRepository tickets, java.time.LocalDate cutoff) {
        return tickets.findByDueDateBefore(cutoff).stream().filter(TicketRepository.Filed::isArchived).count();
    }

    int backupAttempts() {
        return settings.backup().attempts();
    }

    View show(Ticket ticket) {
        View view = new View(ticket.getSubject(), ticket.getRegion(), ticket.getDueDate(), ticket.isEscalated(),
                ticket.isLocked(), ticket.getStatus());
        if (ticket.isClosed() || view.locked()) {
            throw new IllegalStateException("closed");
        }
        return view;
    }
}
JAVA
cat > src/main/java/com/acme/shop/support/TicketController.java <<'JAVA'
package com.acme.shop.support;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
class TicketController {
    @GetMapping("/tickets")
    String list(TicketStatus status) {
        return "none";
    }
}
JAVA
mkdir -p src/main/resources/templates
cat > src/main/resources/templates/support.html <<'HTML'
<a th:href="${@supportSettings.helpUrl}">Help</a> <p th:text="${settings.desk().openingHours()}"></p> <p>unreadSeats</p> <a th:href="${vendor.unreadUrl}">Vendor</a> <a th:href="${support.contactUrl}">Contact</a> <b th:text="${link.active}"></b> <i th:text="${link.label('en')}"></i> <u th:object="${link}" th:text="*{chosen}"></u> <style>.dormant { color: red; }</style>
HTML
# Columns Hibernate, Envers or a view fills, beside one nothing does.
cat > src/main/java/com/acme/shop/support/StampedBy.java <<'JAVA'
package com.acme.shop.support;

import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import org.hibernate.annotations.ValueGenerationType;

@ValueGenerationType(generatedBy = StampGenerator.class)
@Retention(RetentionPolicy.RUNTIME)
@interface StampedBy {}
JAVA
cat > src/main/java/com/acme/shop/support/StampGenerator.java <<'JAVA'
package com.acme.shop.support;

import java.util.EnumSet;
import org.hibernate.engine.spi.SharedSessionContractImplementor;
import org.hibernate.generator.BeforeExecutionGenerator;
import org.hibernate.generator.EventType;
import org.hibernate.generator.EventTypeSets;
import org.jspecify.annotations.Nullable;

public class StampGenerator implements BeforeExecutionGenerator {
    @Override
    public Object generate(
            SharedSessionContractImplementor session, Object owner, @Nullable Object current, EventType type) {
        return "stamp";
    }

    @Override
    public EnumSet<EventType> getEventTypes() {
        return EventTypeSets.INSERT_ONLY;
    }
}
JAVA
cat > src/main/java/com/acme/shop/support/Filled.java <<'JAVA'
package com.acme.shop.support;

import jakarta.persistence.Entity;
import jakarta.persistence.FetchType;
import jakarta.persistence.Id;
import jakarta.persistence.JoinColumn;
import jakarta.persistence.JoinColumns;
import jakarta.persistence.ManyToOne;
import jakarta.persistence.OneToOne;
import jakarta.persistence.PrimaryKeyJoinColumn;
import java.util.UUID;
import org.hibernate.annotations.JoinFormula;
import org.hibernate.annotations.UuidGenerator;

@Entity
class Filled {
    @Id
    Long id;

    @UuidGenerator
    UUID publicId;

    @StampedBy
    String stamp;

    @ManyToOne(fetch = FetchType.LAZY)
    @JoinFormula("parent_id")
    Ticket formula;

    @ManyToOne(fetch = FetchType.LAZY)
    @JoinColumns({@JoinColumn(name = "parent_id", insertable = false, updatable = false)})
    Ticket readOnly;

    @OneToOne(fetch = FetchType.LAZY)
    @PrimaryKeyJoinColumn
    Invoice sharedKey;

    String neverFilled;
    String token;

    // Mapped on its fields, so this maps nothing.
    @java.beans.Transient
    String getToken() {
        return token;
    }
}
JAVA
cat > src/main/java/com/acme/shop/support/Revision.java <<'JAVA'
package com.acme.shop.support;

import jakarta.persistence.Entity;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.Id;
import org.hibernate.envers.RevisionEntity;
import org.hibernate.envers.RevisionNumber;
import org.hibernate.envers.RevisionTimestamp;

@Entity
@RevisionEntity
class Revision {
    @Id
    @GeneratedValue
    @RevisionNumber
    long id;

    @RevisionTimestamp
    long revisedAt;
}
JAVA
cat > src/main/java/com/acme/shop/support/TicketTotal.java <<'JAVA'
package com.acme.shop.support;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import org.hibernate.annotations.Subselect;

@Entity
@Subselect("select region as id, count(*) as total from ticket group by region")
class TicketTotal {
    @Id
    String id;

    long total;
    boolean overdue;
    Stage stage;

    enum Stage {
        ARRIVED
    }
}
JAVA
cat > src/main/java/com/acme/shop/support/TicketView.java <<'JAVA'
package com.acme.shop.support;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import org.hibernate.annotations.View;

@Entity
@View(query = "select id, upper(region) as shown from ticket")
class TicketView {
    @Id
    Long id;

    String shown;
}
JAVA
cat > src/main/java/com/acme/shop/support/Received.java <<'JAVA'
package com.acme.shop.support;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import java.time.Instant;
import org.hibernate.annotations.CreationTimestamp;

/** Mapped on its getters. */
@Entity
class Received {
    private Long id;
    private Instant receivedAt;

    @Id
    Long getId() {
        return id;
    }

    void setId(Long id) {
        this.id = id;
    }

    @CreationTimestamp
    Instant getReceivedAt() {
        return receivedAt;
    }

    void setReceivedAt(Instant receivedAt) {
        this.receivedAt = receivedAt;
    }
}
JAVA
# What Spring or a template calls has no caller in the code.
cat > src/main/java/com/acme/shop/support/SupportAdvice.java <<'JAVA'
package com.acme.shop.support;

import jakarta.annotation.PostConstruct;
import org.springframework.ui.Model;
import org.springframework.web.bind.WebDataBinder;
import org.springframework.web.bind.annotation.ControllerAdvice;
import org.springframework.web.bind.annotation.InitBinder;
import org.springframework.web.bind.annotation.ModelAttribute;

@ControllerAdvice
class SupportAdvice {
    @ModelAttribute
    void banner(Model model) {
        model.addAttribute("banner", "open");
    }

    @InitBinder
    void trims(WebDataBinder binder) {
        binder.setDisallowedFields("id");
    }

    @PostConstruct
    void warmUp() {}
}
JAVA
cat > src/main/java/com/acme/shop/support/SupportLink.java <<'JAVA'
package com.acme.shop.support;

class SupportLink {
    String active() {
        return "page";
    }

    String label(String language) {
        return language;
    }

    String chosen() {
        return "chosen";
    }

    String hint() {
        return "unused";
    }

    String dormant() {
        return "a CSS class has this name";
    }
}
JAVA
mkdir -p src/test/java/com/acme/shop/support
cat > src/test/java/com/acme/shop/support/SupportAdviceTests.java <<'JAVA'
package com.acme.shop.support;

import org.junit.jupiter.api.Test;
import org.springframework.ui.ConcurrentModel;
import org.springframework.web.bind.WebDataBinder;

class SupportAdviceTests {
    @Test
    void callsThem() {
        SupportAdvice advice = new SupportAdvice();
        advice.banner(new ConcurrentModel());
        advice.trims(new WebDataBinder(new Object()));
        advice.warmUp();
        SupportLink link = new SupportLink();
        link.active();
        link.label("en");
        link.chosen();
        link.hint();
        link.dormant();
    }
}
JAVA
if "$MVN" -B test -Dtest=UnusedCodeTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  fail "UnusedCodeTests: features wired up halfway passed"
else
  for half in SupportSettings.unreadLimit SupportSettings.unreadUrl 'SupportSettings\$Retry.unreadDelay' 'SupportSettings\$Desk.unreadSeats' Ticket.dueDate Ticket.escalated TicketStatus.WAITING \
      Filled.neverFilled Filled.token TicketTotal.overdue; do
    if grep -q "Field <com.acme.shop.support.$half>" out.log; then pass "UnusedCodeTests: $half is wired up halfway"
    else fail "UnusedCodeTests: $half wasn't reported"; tail -40 out.log; fi
  done
  wired=$(grep -o 'Field <com.acme.shop.support.[^>]*>' out.log | sort -u | wc -l)
  if [ "$wired" -eq 10 ]; then pass "UnusedCodeTests: a setting a template reads, a seeded, generated or mapped column, a column or status of a view, a status a query or another system sets, a key a condition names and a flag the code checks pass"
  else fail "UnusedCodeTests: reported $wired members, not 10"; grep 'Field <' out.log | sort -u; fi
  called=$(grep -oE 'support\.\w+\.\w+\([^)]*\)> is called only from tests' out.log | LC_ALL=C sort -u | tr '\n' ' ')
  if [ "$called" = 'support.SupportLink.dormant()> is called only from tests support.SupportLink.hint()> is called only from tests ' ]; then pass "UnusedCodeTests: a method Spring MVC or a template calls is allowed, one nothing calls isn't"
  else fail "UnusedCodeTests: a method Spring MVC or a template calls was reported, or an unused one wasn't: $called"; fi
  # baseline.py matches the recorded text, so a type two settings share must be named the same way on every run.
  if grep -qF "shop.support.backup.unread-delay is bound and nothing reads it" out.log; then pass "UnusedCodeTests: a shared settings type is reported under its first key"
  else fail "UnusedCodeTests: a shared settings type was reported under another key"; grep 'unread-delay' out.log | sort -u; fi
fi
reset

printf 'package com.acme.shop;\n\nclass CatalogIT {\n    @org.junit.jupiter.api.Test\n    void runs() {}\n}\n' > src/test/java/com/acme/shop/CatalogIT.java
# A profile nobody switches on doesn't run it either.
perl -0pi -e 's|(</project>)|  <profiles><profile><id>it</id><build><plugins><plugin><artifactId>maven-failsafe-plugin</artifactId></plugin></plugins></build></profile></profiles>\n$1|' pom.xml
"$MVN" -B test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
if grep -qF 'CatalogIT.java: the build never runs its tests' out.log; then pass "BuildSetupTests: a test class Surefire never runs"
else fail "BuildSetupTests: a test class Surefire never runs was not reported"; fi
mkdir -p .github/workflows; printf 'jobs:\n  it:\n    steps:\n      - run: ./mvnw -B -Pslow,it verify\n' > .github/workflows/it.yml
"$MVN" -B test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
if grep -qF 'CatalogIT.java: the build never runs its tests' out.log; then fail "BuildSetupTests: a test class that CI runs in a profile was reported"
else pass "BuildSetupTests: a test class that CI runs in a profile passes"; fi
reset

jobs() {  # the annotation line of the second job
  printf 'package com.acme.shop.orders;\n\nimport org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n\n@Component\nclass Jobs {\n    @Scheduled(fixedRate = 60000)\n    void prices() {}\n\n    %s\n    void stock() {}\n}\n' "$1" \
    > src/main/java/com/acme/shop/orders/Jobs.java
}
build_setup() {
  "$MVN" -B test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1
}
event_registry() {
  perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.modulith</groupId><artifactId>spring-modulith-starter-jdbc</artifactId></dependency>|' pom.xml
}
event_registry
printf 'package com.acme.shop.orders;\n\nimport java.time.Duration;\nimport org.springframework.modulith.events.CompletedEventPublications;\nimport org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n\n@Component\nclass EventCleanup {\n    private final CompletedEventPublications completed;\n\n    EventCleanup(CompletedEventPublications completed) {\n        this.completed = completed;\n    }\n\n    @Scheduled(cron = "0 0 3 * * *")\n    void purge() {\n        completed.deletePublicationsOlderThan(Duration.ofDays(7));\n    }\n}\n' \
  > src/main/java/com/acme/shop/orders/EventCleanup.java
if build_setup; then pass "BuildSetupTests: a job that deletes old completed publications"
else fail "BuildSetupTests: a job that deletes old completed publications was rejected"; tail -40 out.log; fi
reset

for setting in 'spring.task.scheduling.pool.size=2' 'spring.task.scheduling.pool.size=${JOBS_POOL:4}' \
    'spring.threads.virtual.enabled=true'; do
  jobs '@Scheduled(cron = "0 0 * * * *")'
  printf '%s\n' "$setting" >> src/main/resources/application.properties
  if build_setup; then pass "BuildSetupTests: two @Scheduled jobs with $setting"
  else fail "BuildSetupTests: two @Scheduled jobs with $setting were rejected"; tail -40 out.log; fi
  reset
done
jobs '@Scheduled(cron = "0 0 * * * *")'
printf 'spring.task.scheduling.pool.size=${JOBS_POOL:1}\n' >> src/main/resources/application.properties
expect_failure "BuildSetupTests: a pool size that defaults to 1" 'Boot runs them all on one scheduler thread' \
  test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false
jobs '@Scheduled(fixedDelay = 60000)'
printf 'spring.threads.virtual.enabled=true\n' >> src/main/resources/application.properties
if build_setup; then pass "BuildSetupTests: virtual threads with one fixedDelay job"
else fail "BuildSetupTests: virtual threads with one fixedDelay job were rejected"; tail -40 out.log; fi
reset
# A dev profile that turns virtual threads on doesn't switch off the pool production uses. A test's broken config file
# is no concern of a rule about production's.
mkdir -p src/test/resources && printf 'a: [\n' > src/test/resources/application-broken.yml
jobs '@Scheduled(fixedDelay = 60000)'
perl -pi -e 's/fixedRate = 60000/fixedDelay = 30000/' src/main/java/com/acme/shop/orders/Jobs.java
printf 'spring.task.scheduling.pool.size=2\n' >> src/main/resources/application.properties
printf 'spring.threads.virtual.enabled=true\n' > src/main/resources/application-dev.properties
if build_setup; then pass "BuildSetupTests: a pool size, and virtual threads in one profile"
else fail "BuildSetupTests: a pool size was rejected because one profile has virtual threads"; tail -40 out.log; fi
reset
# With virtual threads on, Boot's scheduler ignores the pool size, and its fixedDelay jobs share one thread.
for config in application.properties application-prod.properties; do
jobs '@Scheduled(fixedDelay = 60000)'
perl -pi -e 's/fixedRate = 60000/fixedDelay = 30000/' src/main/java/com/acme/shop/orders/Jobs.java
printf 'spring.threads.virtual.enabled=true\nspring.task.scheduling.pool.size=2\n' >> "src/main/resources/$config"
expect_failure "BuildSetupTests: virtual threads with two fixedDelay jobs and a pool size, $config" \
  'virtual threads on, Boot runs the fixedDelay jobs \(<com.acme.shop.orders.Jobs.prices\(\)>, <com.acme.shop.orders.Jobs.stock\(\)>\) on one thread' \
  test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false
done
jobs '// @Scheduled(cron = "0 0 * * * *")'
if build_setup; then pass "BuildSetupTests: a @Scheduled in a comment is not a job"
else fail "BuildSetupTests: a @Scheduled in a comment counted as a job"; tail -40 out.log; fi
reset

# seed block begin
# A project on PostgreSQL with no shared test configuration gets @IntegrationTest, @PersistenceTest and
# TestcontainersConfiguration, with the test modules they need, and they compile; a rerun adds nothing.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-webmvc</artifactId></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-data-jpa</artifactId></dependency>\n    <dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId><scope>runtime</scope></dependency>|' pom.xml
python3 "$HARNESS/apply_harness.py" . > .git/apply.log 2>&1
seeded=src/test/java/com/acme/shop
if [ -f "$seeded/IntegrationTest.java" ] && [ -f "$seeded/PersistenceTest.java" ] && [ -f "$seeded/TestcontainersConfiguration.java" ]; then
  pass "seeding: a PostgreSQL project gets the shared test configuration"
else fail "seeding: no shared test configuration"; cat .git/apply.log; fi
"$MVN" -B -q spotless:apply > /dev/null 2>&1
if "$MVN" -B test-compile -Dspotless.check.skip=true > out.log 2>&1; then pass "seeding: the seeded configuration compiles with the modules it added"
else fail "seeding: the seeded configuration doesn't compile"; tail -40 out.log; fi
git add -A > /dev/null && git -c user.name=ci -c user.email=ci@example.com commit -qm seeded
python3 "$HARNESS/apply_harness.py" . > .git/apply.log 2>&1
if [ -z "$(git status --porcelain)" ]; then pass "seeding: a rerun changes nothing"
else fail "seeding: a rerun changed files"; git status --porcelain; fi
rm -f out.log
git reset -q --hard HEAD~1
reset
# seed block end

# fresh-entities block begin
# A delete that fails for every real user: loading a line loads its basket, whose eager cascading list saves the line
# again. Its @Transactional MockMvc test passes without FreshEntitiesPerRequest, and fails with it, naming the request.
# A delete that takes the line out of the list passes, and a refused request's changes are gone for the next request, as after production's rollback.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-webmvc</artifactId></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-data-jpa</artifactId></dependency>\n    <dependency><groupId>com.h2database</groupId><artifactId>h2</artifactId><scope>runtime</scope></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-webmvc-test</artifactId><scope>test</scope></dependency>|' pom.xml
python3 "$HARNESS/apply_harness.py" . > .git/apply.log 2>&1 || cat .git/apply.log
b=src/main/java/com/acme/shop/baskets && mkdir -p "$b" src/test/java/com/acme/shop/baskets
printf 'spring.jpa.hibernate.ddl-auto=create-drop\nspring.jpa.open-in-view=false\n' > src/test/resources/application.properties
cat > "$b/Basket.java" <<'JAVA'
package com.acme.shop.baskets;

import jakarta.persistence.*;
import java.util.*;

@Entity
public class Basket {
    @Id
    @GeneratedValue
    Long id;

    @OneToMany(mappedBy = "basket", cascade = CascadeType.ALL, fetch = FetchType.EAGER)
    Set<Line> lines = new HashSet<>();
}
JAVA
cat > "$b/Line.java" <<'JAVA'
package com.acme.shop.baskets;

import jakarta.persistence.*;

@Entity
public class Line {
    @Id
    @GeneratedValue
    Long id;

    @Column(nullable = false)
    @org.jspecify.annotations.Nullable String name;

    @ManyToOne
    Basket basket;
}
JAVA
cat > "$b/Lines.java" <<'JAVA'
package com.acme.shop.baskets;

import jakarta.persistence.EntityManager;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class Lines {
    private final EntityManager entities;

    Lines(EntityManager entities) {
        this.entities = entities;
    }

    @Transactional
    public Long add(String name) {
        Basket basket = new Basket();
        entities.persist(basket);
        Line line = new Line();
        line.name = name;
        line.basket = basket;
        entities.persist(line);
        return line.id;
    }

    @Transactional
    public void deleteWrongly(Long id) {
        Line line = entities.find(Line.class, id);
        entities.createQuery("delete from Line l where l.id = :id").setParameter("id", id).executeUpdate();
        entities.detach(line);
    }

    @Transactional
    public void delete(Long id) {
        Line line = entities.find(Line.class, id);
        line.basket.lines.remove(line);
        entities.remove(line);
    }

    @Transactional
    public void refuse(Long id) {
        entities.find(Line.class, id).name = null;
        throw new IllegalArgumentException("refused");
    }

    @Transactional
    public void refuseRenamed(Long id) {
        entities.find(Line.class, id).name = "coffee";
        throw new IllegalArgumentException("refused");
    }

    @Transactional(readOnly = true)
    public String name(Long id) {
        return String.valueOf(entities.find(Line.class, id).name);
    }
}
JAVA
cat > "$b/LineController.java" <<'JAVA'
package com.acme.shop.baskets;

import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;

@RestController
class LineController {
    private final Lines lines;

    LineController(Lines lines) {
        this.lines = lines;
    }

    @PostMapping("/lines")
    Long add() {
        return lines.add("tea");
    }

    @DeleteMapping("/wrong/{id}")
    void deleteWrongly(@PathVariable Long id) {
        lines.deleteWrongly(id);
    }

    @DeleteMapping("/lines/{id}")
    void delete(@PathVariable Long id) {
        lines.delete(id);
    }

    @PutMapping("/lines/{id}")
    void refuse(@PathVariable Long id) {
        lines.refuse(id);
    }

    @PutMapping("/renamed/{id}")
    void refuseRenamed(@PathVariable Long id) {
        lines.refuseRenamed(id);
    }

    @GetMapping("/lines/{id}")
    String name(@PathVariable Long id) {
        return lines.name(id);
    }

    @ExceptionHandler(IllegalArgumentException.class)
    @ResponseStatus(HttpStatus.CONFLICT)
    void refused() {}
}
JAVA
cat > src/test/java/com/acme/shop/baskets/LineApiTests.java <<'JAVA'
package com.acme.shop.baskets;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.test.web.servlet.assertj.MockMvcTester;
import org.springframework.transaction.annotation.Transactional;

@SpringBootTest
@AutoConfigureMockMvc
@Transactional
class LineApiTests {
    @Autowired
    MockMvcTester mvc;

    String added() throws Exception {
        return mvc.post().uri("/lines").exchange().getResponse().getContentAsString();
    }

    @Test
    void deletesWrongly() throws Exception {
        assertThat(mvc.delete().uri("/wrong/" + added())).hasStatusOk();
    }

    @Test
    void deletes() throws Exception {
        assertThat(mvc.delete().uri("/lines/" + added())).hasStatusOk();
    }

    @Test
    void refuses() throws Exception {
        String id = added();
        assertThat(mvc.put().uri("/lines/" + id)).hasStatus(409);
        assertThat(mvc.get().uri("/lines/" + id)).hasStatusOk().hasBodyTextEqualTo("tea");
        assertThat(mvc.put().uri("/renamed/" + id)).hasStatus(409);
        assertThat(mvc.get().uri("/lines/" + id)).hasStatusOk().hasBodyTextEqualTo("tea");
    }
}
JAVA
fresh=(-Dtest=LineApiTests -Dsurefire.failIfNoSpecifiedTests=false -Dspotless.check.skip=true)
if "$MVN" -B test "${fresh[@]}" > out.log 2>&1; then fail "FreshEntitiesPerRequest: a delete that fails in production passed"
elif grep -q 'DELETE /wrong/.* answered 200, but its changes can.t be saved, so in production it fails' out.log \
  && grep -q 'Tests run: 3, Failures: 1, Errors: 0' out.log; then pass "FreshEntitiesPerRequest: names the delete that fails in production, and only that one"
else fail "FreshEntitiesPerRequest: another failure than the wrong delete"; tail -60 out.log; fi
# Deleted by the team, a rerun unregisters it; the wrong delete then passes, so the check above is what caught it.
rm src/test/java/com/acme/shop/FreshEntitiesPerRequest.java
python3 "$HARNESS/apply_harness.py" . > .git/apply.log 2>&1 || cat .git/apply.log
if "$MVN" -B test "${fresh[@]}" '-Dtest=LineApiTests#deletes*' > out.log 2>&1; then pass "FreshEntitiesPerRequest: deleted and unregistered, the tests run without it"
else fail "FreshEntitiesPerRequest: the tests don't run once it's deleted"; tail -60 out.log; fi
reset
# fresh-entities block end

# build-setup test block begin
# The tests' database: H2 on the test classpath beside a server driver, and migrations switched off in test config fail. An
# application that runs on H2 itself passes.
# Mistakes for five different BuildSetupTests rules in one build, then the variants each rule allows in another.
event_registry
# A class that only names TaskScheduler in a comment and a string still leaves Boot's one thread in charge.
jobs '@Scheduled(cron = "0 0 * * * *")'
printf 'package com.acme.shop.orders;\n\n// Not a TaskScheduler.\nclass Notes {\n    String note = "TaskScheduler";\n}\n' > src/main/java/com/acme/shop/orders/Notes.java
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId><scope>runtime</scope></dependency>\n    <dependency><groupId>com.h2database</groupId><artifactId>h2</artifactId><scope>test</scope></dependency>|' pom.xml
mkdir -p src/main/resources/db/migration src/test/resources
printf 'create table orders (id bigint primary key);\n' > src/main/resources/db/migration/V1__init.sql
printf 'spring.flyway.enabled=false\n' > src/test/resources/application-test.properties
# What only a development profile sets says nothing about production, and a placeholder counts by its default.
printf 'spring:\n  config.activate.on-profile: dev | !prod\n  modulith.events.completion-mode: delete\n' > src/main/resources/application.yml
printf 'spring.config.activate.on-profile=postgres\nspring.task.scheduling.pool.size=2\nspring.threads.virtual.enabled=true\n' \
  > src/main/resources/application-dev.properties
printf 'spring.jpa.hibernate.ddl-auto=${DDL_AUTO:${SCHEMA:update}}\n' > src/main/resources/application-prod.properties
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-restclient</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>|' pom.xml
printf 'package com.acme.shop.catalog;\n\nclass PriceFeed {\n    PriceFeed(org.springframework.web.client.RestClient.Builder builder) {}\n}\n' > src/main/java/com/acme/shop/catalog/PriceFeed.java
expect_failures test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "BuildSetupTests: the event publication registry keeps completed publications, except in dev" 'event_publication table grows' \
  "BuildSetupTests: a placeholder that lets Hibernate change the schema by default" \
    'ddl-auto=..ddl_auto:..schema:update.. lets Hibernate change the schema' \
  "BuildSetupTests: two @Scheduled jobs on one scheduler thread, except in dev, named" \
    '2 @Scheduled jobs \(<com.acme.shop.orders.Jobs.prices\(\)>, <com.acme.shop.orders.Jobs.stock\(\)>\), and Boot runs them all on one scheduler thread' \
  "BuildSetupTests: H2 in the tests, PostgreSQL in production" 'the tests run on h2 while production runs postgresql' \
  "BuildSetupTests: migrations off in the tests" 'spring.flyway.enabled=false runs the tests with no migrations' \
  "BuildSetupTests: a test-only HTTP client the application builds a client with" \
    'spring-boot-starter-restclient is on the test classpath only'

event_registry
# Production's own mode wins over the base one, and a profile named devops is not a dev profile.
printf 'spring.modulith.events.completion-mode=update\n' | tee -a src/main/resources/application.properties \
  > src/main/resources/application-dev.properties
printf 'spring.modulith.events.completion-mode=delete\n' > src/main/resources/application-devops.properties
mkdir -p src/main/resources/db/migration
printf 'create table orders (id bigint primary key);\n' > src/main/resources/db/migration/V1__init.sql
printf 'spring.jpa.hibernate.ddl-auto=${DDL_AUTO:validate}\nspring.jpa.generate-ddl=${GENERATE_DDL}\n' > src/main/resources/application-prod.properties
jobs '@Scheduled(cron = "0 0 * * * *")'
printf 'package com.acme.shop.orders;\n\nimport org.springframework.context.annotation.Bean;\nimport org.springframework.context.annotation.Configuration;\nimport org.springframework.scheduling.TaskScheduler;\nimport org.springframework.scheduling.concurrent.ThreadPoolTaskScheduler;\n\n@Configuration\nclass SchedulerConfig {\n    @Bean\n    TaskScheduler taskScheduler() {\n        return new ThreadPoolTaskScheduler();\n    }\n}\n' \
  > src/main/java/com/acme/shop/orders/SchedulerConfig.java
printf 'package com.acme.shop.catalog;\n\nclass PriceFeed {\n    PriceFeed(org.springframework.web.reactive.function.client.WebClient.Builder builder) {}\n}\n' > src/main/java/com/acme/shop/catalog/PriceFeed.java
# The seeded @IntegrationTest needs Boot's RestTestClient module, which exists only for tests.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-flyway</artifactId></dependency>\n    <dependency><groupId>com.h2database</groupId><artifactId>h2</artifactId><scope>runtime</scope></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-resttestclient</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-restclient</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-webflux</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-webclient</artifactId></dependency>|' pom.xml
expect_passes test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "BuildSetupTests: completion-mode=delete in a production profile removes completed publications" 'event_publication table grows' \
  "BuildSetupTests: placeholders that leave the schema to the migrations" 'lets Hibernate change the schema' \
  "BuildSetupTests: the project's own TaskScheduler bean" 'one scheduler thread' \
  "BuildSetupTests: an application that runs on H2" 'the tests run on h2' \
  "BuildSetupTests: Boot's test-only RestTestClient module in test scope" 'spring-boot-resttestclient is on the test classpath only' \
  "BuildSetupTests: a test-only HTTP client the application doesn't use is allowed" \
    'spring-boot-starter-restclient is on the test classpath only' \
  "BuildSetupTests: WebFlux in the tests alone, for WebTestClient, is allowed" \
    'spring-boot-starter-webflux is on the test classpath only'
# build-setup test block end

printf 'server.port=8080\nmanagement.server.port=8080\nmanagement.endpoints.web.exposure.include=health,env\n' >> src/main/resources/application.properties
expect_failure "ConfigurationKeysTests: management port equal to server port" 'exposes env' test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false

printf 'management.server.port=${MANAGEMENT_PORT}\nmanagement.endpoints.web.exposure.include=health,env\n' >> src/main/resources/application.properties
expect_failure "ConfigurationKeysTests: management port the file doesn't decide" 'exposes env' test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false

printf 'server.port=${PORT}\nmanagement.server.port=9090\nmanagement.endpoints.web.exposure.include=health,env\n' >> src/main/resources/application.properties
expect_failure "ConfigurationKeysTests: server port the file doesn't decide" 'exposes env' test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false

printf 'payments.mode=${PAYMENTS_MODE:fake}\n' > src/main/resources/application-local.properties
printf 'ledger.mode=${LEDGER_MODE:fake}\n' >> src/test/resources/application.properties
printf 'mail:\n  mode: smtp\n---\nspring:\n  config:\n    activate:\n      on-profile: local\nmail:\n  mode: ${MAIL_MODE:fake}\n' > src/main/resources/application.yml
printf 'management.server.port=9090\nmanagement.endpoints.web.exposure.include=health,env\n' >> src/main/resources/application.properties
# A java.util.Properties key takes any entry, like Hikari's data-source-properties for the JDBC driver.
printf 'management.endpoints.jmx.static-names.team=shop\n' >> src/main/resources/application.properties
expect_passes test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "ConfigurationKeysTests: an entry of a Properties key is allowed" 'static-names.team is defined by no dependency' \
  "ConfigurationKeysTests: a stand-in default in a local profile is allowed" 'payments.mode falls back' \
  "ConfigurationKeysTests: a stand-in default in the tests' own config is allowed" 'ledger.mode falls back' \
  "ConfigurationKeysTests: a stand-in default in a document for a local profile is allowed" 'mail.mode falls back' \
  "ConfigurationKeysTests: a separate management port is allowed" 'exposes env'

cat > src/test/java/com/acme/shop/LeakyTests.java <<'JAVA'
package com.acme.shop;

class LeakyTests {
    private static final org.slf4j.Logger log = org.slf4j.LoggerFactory.getLogger(LeakyTests.class);

    @org.junit.jupiter.api.Test
    void logsAnEmail() {
        log.info("signed in {}", "person@example.com");
    }

    @org.junit.jupiter.api.Test
    void logsAJsonBody() {
        log.info("sent {}", "{\"password\":\"example\"}");
    }

    @org.junit.jupiter.api.Test
    void joinsATokenIntoTheMessage() {
        log.info("joined password=" + "two words");
    }

    @org.junit.jupiter.api.Test
    void logsAJsonBodyWithoutItsToken() {
        log.info("sent {}", "{\"token\":null}");
    }

    @org.junit.jupiter.api.Test
    void logsAnEmailAndAPassword() {
        log.info("signed in {}", "person@example.com password=example");
    }

    @org.junit.jupiter.api.Test
    void logsTwoLines() {
        log.info("first {}", "person@example.com");
        log.info("second {}", "password=example");
    }

    @org.junit.jupiter.api.Test
    void logsAPageToken() {
        log.info("page {}", "nextPageToken=abc page_token=abc");
    }

    @org.junit.jupiter.api.Test
    void logsATokenBesideAPageToken() {
        log.info("page {}", "nextPageToken=abc&token=abc");
    }

    @org.junit.jupiter.api.Test
    void logsAHomepageToken() {
        log.info("homepageToken=private123 for {}", "person@example.com");
    }

    @org.junit.jupiter.api.Test
    void logsAPasswordWithoutAMessage() {
        log.atInfo().addKeyValue("password", "example").log();
    }
}
JAVA
expect_failures test -Dtest=LeakyTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "LogLeakCheck: email in a log line" 'LeakyTests.logsAnEmail.* logged an email address' \
  "LogLeakCheck: password in a JSON body" 'LeakyTests.logsAJsonBody.* logged a credential' \
  "LogLeakCheck: a secret joined into the message stays out of the failure" 'they are: \(left out: the value is joined into the message\)' \
  "LogLeakCheck: a null token in a JSON body and a page token are no leaks" 'Tests run: 10, Failures: 8, Errors: 0' \
  "LogLeakCheck: every kind in one line" 'logsAnEmailAndAPassword.* logged a credential and an email address' \
  "LogLeakCheck: every leaking line of a test" 'they are: second \{\}' \
  "LogLeakCheck: a token beside a page token" 'logsATokenBesideAPageToken.* logged a credential' \
  "LogLeakCheck: a homepage token is no page token" 'logsAHomepageToken.* logged a credential and an email address' \
  "LogLeakCheck: a key and value without a message" 'logsAPasswordWithoutAMessage.* logged a credential'
cat > src/test/java/com/acme/shop/TeamLogTests.java <<'JAVA'
package com.acme.shop;

class TeamLogTests {
    private static final org.slf4j.Logger log = org.slf4j.LoggerFactory.getLogger(TeamLogTests.class);

    @org.junit.jupiter.api.Test
    void logsAnEmail() {
        log.info("signed in {}", "person@example.com");
    }

    @org.junit.jupiter.api.Test
    void logsAnEmailAndAPassword() {
        log.info("signed in with {}", "person@example.com password=example");
    }
}
JAVA
printf 'LogLeakCheck.email-address:warn\n' > src/test/resources/harness-rules.properties
leaks=$(cat src/test/java/com/acme/shop/TeamLogTests.java)
expect_failures test -Dtest=TeamLogTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "LogLeakCheck: a mistake in the choices file doesn't stop it" 'Tests run: 2, Failures: 2, Errors: 0'
echo "$leaks" > src/test/java/com/acme/shop/TeamLogTests.java
printf '\xef\xbb\xbfLogLeakCheck.email-address=warn\n' > src/test/resources/harness-rules.properties
expect_failures test -Dtest=TeamLogTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "LogLeakCheck: an accepted email address doesn't hide the password beside it" 'logsAnEmailAndAPassword.* logged a credential on' \
  "LogLeakCheck: an accepted email address passes" 'Tests run: 2, Failures: 1, Errors: 0' \
  "LogLeakCheck: an accepted email address is still reported" 'WARNING. harness:   com.acme.shop.TeamLogTests logged an email address: signed in'
echo "$leaks" > src/test/java/com/acme/shop/TeamLogTests.java
printf 'LogLeakCheck.email-address=warn\n' > src/test/resources/harness-rules.properties
warned=target/harness-warnings/LogLeakCheck.email-address.txt
"$MVN" -B test -Dtest=TeamLogTests#logsAnEmail -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
if grep -q 'logged an email address: signed in' $warned; then pass "warnings: a file for log leaks"
else fail "warnings: no file for log leaks"; tail -30 out.log; fi
"$MVN" -B test -Dtest=UnusedCodeTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || { fail "warnings: a clean run failed"; tail -30 out.log; }
if [ ! -f $warned ]; then pass "warnings: a run that logs no email address clears the file"
else fail "warnings: the log leak's file stayed"; fi
reset

perl -pi -e 's|return catalog|new IllegalStateException().printStackTrace();\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
expect_failure "CodeRulesTests: printStackTrace" 'printStackTrace' test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false

perl -pi -e 's|    private final Catalog catalog;|  private final Catalog catalog;|' src/main/java/com/acme/shop/orders/Orders.java
expect_failure "Spotless: unformatted code" 'spotless' verify -DskipTests

git rm -q src/test/resources/harness-rules.properties && git -c user.name=ci -c user.email=ci@example.com commit -qm "the default levels"
fi  # rule checks

# The rest of the cycle, as a team meets it: rerunning the harness changes nothing, the Stop hook catches a mistake
# on a real build and lets the fixed code through, and an existing codebase adopts the harness with baseline.py.
python3 "$HARNESS/apply_harness.py" . --nullaway "$MODE" > .git/apply.log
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
if hook; then fail "Stop hook: passed a class that calls its own @Async method"; cat hook.out
elif grep -q "skips the proxy, so @Async does nothing" hook.out; then pass "Stop hook: blocks a self-invoked @Async method"
else fail "Stop hook: blocked for another reason"; tail -30 hook.out; fi
perl -0pi -e 's|        warm\(\);\n||' src/main/java/com/acme/shop/orders/Orders.java
perl -0pi -e 's|    \@org.springframework.scheduling.annotation.Async\n    public void warm\(\) \{\}\n\n||' src/main/java/com/acme/shop/orders/Orders.java
if hook true; then pass "Stop hook: lets the fixed code through"; else fail "Stop hook: blocked the fixed code"; tail -30 hook.out; fi
rm -f hook.out
reset

# Existing code that breaks the rules before the harness arrives: baseline.py records it, verify passes, and new
# violations still fail. The integrity check then refuses a pull request that adds to the record.
null_return catalog Legacy
perl -pi -e 's|return catalog|System.out.println(sku);\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
mkdir -p src/main/java/com/acme/shop/catalog/internal
printf 'package com.acme.shop.catalog.internal;\n\npublic class Discounts {\n    public static int percent() {\n        return 5;\n    }\n\n    public static int cap() {\n        return 50;\n    }\n}\n' \
  > src/main/java/com/acme/shop/catalog/internal/Discounts.java
perl -pi -e 's|return catalog|int legacy = com.acme.shop.catalog.internal.Discounts.percent();\n        return catalog|' \
  src/main/java/com/acme/shop/orders/Orders.java
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId><scope>runtime</scope></dependency>\n    <dependency><groupId>com.h2database</groupId><artifactId>h2</artifactId><scope>test</scope></dependency>|' pom.xml
misspelt='spring.aplication.name=shop'
printf '%s\nmanagement.endpoints.web.exposure.include=health,env\n' "$misspelt" >> src/main/resources/application.properties
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm legacy
if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1 && grep -q "marked @NullUnmarked in 1 files: 0 whole classes, 1 methods" baseline.log \
  && grep -q "recorded 1 module-boundary violations" baseline.log; then
  pass "baseline.py: marks the legacy method and records the legacy violations"
else fail "baseline.py failed"; tail -30 baseline.log; fi
rules=src/test/resources/harness-rules.properties
if grep -q "To decide with the team" baseline.log && [ "$(grep -v '^#' $rules)" = \
  "$(printf '%s=warn\n' BuildSetupTests.testsRunOnTheProductionDatabase LogLeakCheck.email-address)" ]; then
  pass "baseline.py: asks the team about H2 in the tests and email addresses in the logs"
else fail "baseline.py: the questions for the team are wrong"; cat $rules baseline.log; fi
rm -f baseline.log
problems=src/test/resources/harness_store
keys=$problems/ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent.txt
if [ "$(cat $problems/*.txt)" = "pom.xml|h2|test-database
src/main/resources/application.properties|spring.aplication.name|undefined
src/main/resources/application.properties|actuator env|public-port" ] && [ "$(ls $problems/*.txt | wc -l)" -eq 11 ]; then
  pass "baseline.py: records the build and configuration problems, and the rules that found none"
else fail "baseline.py: the build and configuration record is wrong"; head -50 $problems/*; fi
if "$MVN" -B verify > out.log 2>&1; then pass "baseline: verify passes on the legacy code"
else fail "baseline: verify failed on the legacy code"; tail -60 out.log; fi
rm -f out.log
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm baseline
if grep -qx CodeRulesTests.timeComesFromAClock target/harness-rules-ran.txt \
  && grep -qx ModuleBoundariesTests.modulesRespectTheirBoundaries target/harness-rules-ran.txt; then
  pass "baseline.py: lists the rules it checked"
else fail "baseline.py: the list of checked rules is wrong"; cat target/harness-rules-ran.txt; fi
mkdir -p .mvn && printf '%s\n' -DskipTests >> .mvn/maven.config
if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1; then fail "baseline.py: passed a build that skips its tests, on old records"
elif grep -q "didn't run, so nothing shows what they would find" baseline.log && [ ! -f target/harness-rules-ran.txt ] \
  && [ -z "$(git status --porcelain src/test/resources)" ]; then
  pass "baseline.py: a build that skips its tests proves nothing, whatever is already recorded"
else fail "baseline.py: a build that skips its tests failed for another reason"; tail -30 baseline.log; fi
rm -f baseline.log
reset
# A team that names its tests *Test and *IT, and tells Surefire so.
perl -0pi -e 's|(<plugins>)|$1<plugin><artifactId>maven-surefire-plugin</artifactId><configuration><includes><include>**/*Test.java</include><include>**/*IT.java</include></includes></configuration></plugin>|' pom.xml
if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1; then fail "baseline.py: passed a build that never runs the rules"
elif grep -q "./mvnw verify doesn't run BuildSetupTests, CodeRulesTests, .*UnusedCodeTests, so it passes" baseline.log; then
  pass "baseline.py: names the rule classes the project's own build leaves out"
else fail "baseline.py: a build that never runs the rules failed for another reason"; tail -30 baseline.log; fi
rm -f baseline.log
reset
# A build that fails on warnings, with code that Error Prone only warns about.
strict=$(mktemp -d)
git archive "$(git rev-list --max-parents=0 HEAD)" | tar -x -C "$strict"
if (
  cd "$strict" && git init -q
  perl -0pi -e 's|(<plugins>\n)|$1      <plugin>\n        <groupId>org.apache.maven.plugins</groupId>\n        <artifactId>maven-compiler-plugin</artifactId>\n        <configuration>\n          <failOnWarning>true</failOnWarning>\n        </configuration>\n      </plugin>\n|' pom.xml
  grep -q failOnWarning pom.xml
  printf 'package com.acme.shop.orders;\n\nclass Sizes {\n    static int size(String text) {\n        int spare = 3;\n        return text.length();\n    }\n}\n' \
    > src/main/java/com/acme/shop/orders/Sizes.java
  ./mvnw -B -q compile && python3 "$HARNESS/apply_harness.py" . --nullaway "$MODE" && python3 "$HARNESS/baseline.py" . \
    && ./mvnw -B -q clean compile
) > out.log 2>&1; then pass "a build that fails on warnings still compiles with the harness"
else fail "a build that fails on warnings doesn't compile with the harness"; tail -40 out.log; fi
rm -rf "$strict" out.log
# A new project made from the templates of creating-springboot-projects, which compiles without a warning.
fresh=$(mktemp -d)
git archive "$(git rev-list --max-parents=0 HEAD)" | tar -x -C "$fresh"
if (
  cd "$fresh" && git init -q
  templates="$HARNESS/../../creating-springboot-projects/assets"
  perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-webmvc</artifactId></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-validation</artifactId></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-security</artifactId></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-restclient</artifactId></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-resttestclient</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-testcontainers</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.testcontainers</groupId><artifactId>testcontainers-postgresql</artifactId><scope>test</scope></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-data-jpa</artifactId></dependency>|; s|(<plugins>\n)|$1      <plugin>\n        <groupId>org.apache.maven.plugins</groupId>\n        <artifactId>maven-compiler-plugin</artifactId>\n        <configuration>\n          <showDeprecation>true</showDeprecation>\n          <failOnWarning>true</failOnWarning>\n        </configuration>\n      </plugin>\n|' pom.xml
  grep -q showDeprecation pom.xml || exit 1  # set -e is off inside an if
  j=src/main/java/com/acme/shop && mkdir -p $j/config $j/shared $j/products/domain/vo
  from_template() {  # <template> <type name> <type> <field> <target>
    sed "s/{{PACKAGE}}/com.acme.shop/g; s/{{MODULE}}/products/g; s/{{NAME}}/$2/g; s/{{TYPE}}/$3/g; s/{{FIELD}}/$4/g; s/{{TABLE_NAME}}/products/g" \
      "$templates/$1.java" > "$j/$5.java"
  }
  # A whole feature, written from the templates' own text: each type, and each commented `// package` block, a file.
  for template in controller service-cqrs exception-handler; do
    python3 "$HERE/materialize.py" "$templates/$template.java" src/main/java \
      PACKAGE=com.acme.shop MODULE=products NAME=Product > /dev/null || exit 1
  done
  python3 "$HERE/materialize.py" "$templates/spring-converter.java" src/main/java \
    PACKAGE=com.acme.shop MODULE=products NAME=ProductCode > /dev/null || exit 1
  # Its HTTP test, with the shared test configuration it runs under.
  python3 "$HERE/materialize.py" "$templates/resttestclient-test.java" src/test/java \
    PACKAGE=com.acme.shop MODULE=products NAME=Product > /dev/null || exit 1
  for template in integration-test-annotation testcontainers-configuration; do
    python3 "$HERE/materialize.py" "$templates/../../writing-springboot-tests/assets/$template.java" src/test/java \
      PACKAGE=com.acme.shop > /dev/null || exit 1
  done
  from_template base-entity Product - - shared/BaseEntity
  from_template rich-entity Product - - products/domain/ProductEntity
  from_template repository Product - - products/domain/ProductRepository
  from_template value-object ProductId Long id products/domain/vo/ProductId
  from_template value-object ProductCode String code products/domain/vo/ProductCode
  # The feature templates the creator starts a brief from, before it reads their section of spring-boot-4-features.md.
  from_template api-versioning-config Product - - config/ApiVersioningConfig
  from_template package-info-jspecify Product - - products/package-info
  for template in http-service-client resilience-service; do
    python3 "$HERE/materialize.py" "$templates/$template.java" src/main/java \
      PACKAGE=com.acme.shop MODULE=products NAME=Price name=prices > /dev/null || exit 1
  done
  # What the templates leave to the project.
  perl -0pi -e 's|(    // Optional: gen)|    public static ProductId generate() {\n        return new ProductId(1L);\n    }\n\n$1|' $j/products/domain/vo/ProductId.java
  perl -0pi -e 's|(    // Optional: gen)|    public static ProductCode generate() {\n        return new ProductCode("P-1");\n    }\n\n$1|' $j/products/domain/vo/ProductCode.java
  printf 'package com.acme.shop.products.domain.vo;\n\nimport jakarta.persistence.Embeddable;\n\n@Embeddable\npublic record ProductDetails(String name, String description) {}\n' > $j/products/domain/vo/ProductDetails.java
  printf 'package com.acme.shop.products.domain;\n\nenum ProductStatus { DRAFT, ACTIVE, INACTIVE }\n' > $j/products/domain/ProductStatus.java
  python3 "$HARNESS/apply_harness.py" . --nullaway "$MODE" && ./mvnw -B -q test-compile
) > out.log 2>&1; then pass "the new-project templates and the harness's tests compile with no warning"
else fail "the new-project templates or the harness's tests compile with a warning"; tail -40 out.log; fi
rm -rf "$fresh" out.log
# The packaged application starts with Spring Modulith's runtime, which needs ArchUnit in the jar: a test-scoped
# ArchUnit from the harness would win Maven's mediation and leave it out (an eval's app passed 328 tests this way, and
# its jar failed to start).
fresh=$(mktemp -d)
git archive "$(git rev-list --max-parents=0 HEAD)" | tar -x -C "$fresh"
if (
  cd "$fresh" && git init -q
  perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.modulith</groupId><artifactId>spring-modulith-starter-core</artifactId></dependency>\n    <dependency><groupId>org.springframework.modulith</groupId><artifactId>spring-modulith-runtime</artifactId></dependency>|' pom.xml
  grep -q spring-modulith-runtime pom.xml || exit 1  # set -e is off inside an if
  python3 "$HARNESS/apply_harness.py" . --nullaway "$MODE" && ./mvnw -B -q package -DskipTests || exit 1
  # Spring Modulith's runtime keeps the JVM alive: wait for the start or the exit, at most a minute, then stop it.
  java -jar target/shop-*.jar > app.log 2>&1 & app=$!
  for _ in $(seq 60); do grep -q "Started ShopApplication" app.log && break; kill -0 $app 2> /dev/null || break; sleep 1; done
  kill $app 2> /dev/null; wait $app 2> /dev/null; cat app.log
) > out.log 2>&1 && grep -q "Started ShopApplication" out.log; then
  pass "the packaged application starts with Spring Modulith's runtime"
else fail "the packaged application doesn't start with Spring Modulith's runtime"; tail -40 out.log; fi
rm -rf "$fresh" out.log
null_return catalog Newer
if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1; then fail "baseline: a rerun marked new code @NullUnmarked"
elif grep -q "NullAway rejects code that is new" baseline.log && ! grep -rq NullUnmarked src/main/java/com/acme/shop/catalog/Newer.java; then
  pass "baseline: a rerun marks no new code @NullUnmarked"
else fail "baseline: a rerun failed for another reason"; tail -30 baseline.log; fi
rm -f baseline.log
reset
base=$(git rev-parse HEAD)
printf 'shop.currency=EUR\n' > src/main/resources/application-staging.properties
# Where IntelliJ puts the files when it builds a Gradle project itself.
perl -0pi -e 's|(<build>)|$1\n    <outputDirectory>out/production/resources</outputDirectory>|' pom.xml
expect_passes test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "baseline: a recorded configuration problem passes from another output folder" 'defined by no dependency|application.properties exposes env' \
  "baseline: a new profile file isn't blamed for the exposure it inherits" 'application-staging.properties exposes env'
mkdir -p src/main/resources/db/migration
printf 'create table orders (id bigint primary key);\n' > src/main/resources/db/migration/V1__init.sql
printf '%s\nspring.flyway.enabled=false\n' "$misspelt" > src/test/resources/application.properties
expect_failures test -Dtest=BuildSetupTests,ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "baseline: a key recorded in the main config still fails in the test config" \
    'src/test/resources/application.properties: spring.aplication.name is defined by no dependency' \
  "baseline: recording H2 in the tests doesn't accept tests without the migrations" 'runs the tests with no migrations'
perl -ni -e 'print unless /aplication/' src/main/resources/application.properties
"$MVN" -B test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || true
if [ -f $keys ] && [ ! -s $keys ]; then pass "baseline: a fixed configuration problem drops out of the record"
else fail "baseline: a fixed configuration problem stayed in the record"; tail -20 out.log; fi
git -c user.name=ci -c user.email=ci@example.com commit -qam "fix the key"
echo "$misspelt" >> src/main/resources/application.properties
if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1; then fail "baseline: a rerun accepted a configuration problem that came back"
elif grep -q "spring.aplication.name is defined by no dependency" baseline.log && [ ! -s $keys ]; then
  pass "baseline: a rerun doesn't accept a configuration problem that came back"
else fail "baseline: a rerun failed for another reason"; tail -30 baseline.log; fi
rm -f baseline.log out.log
git reset -q --hard HEAD~1
perl -pi -e 's|return catalog|System.out.println(quantity);\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
printf 'package com.acme.shop.orders;\n\nimport org.springframework.scheduling.annotation.EnableScheduling;\nimport org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n\n@Component\n@EnableScheduling\nclass Jobs {\n    @Scheduled(fixedRate = 60000)\n    void prices() {}\n\n    @Scheduled(cron = "0 0 * * * *")\n    void stock() {}\n}\n' \
  > src/main/java/com/acme/shop/orders/Jobs.java
printing=target/harness-warnings/CodeRulesTests.codeLogsInsteadOfPrinting.txt
if "$MVN" -B test -Dtest=CodeRulesTests,BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 \
  && grep -q "^CodeRulesTests.codeLogsInsteadOfPrinting: 1 new, which doesn't fail the build" $printing \
  && [ "$(grep -c '^  Method <com.acme.shop.orders.Orders.total(' $printing)" -eq 1 ] \
  && grep -q ': 1 new, ' target/harness-warnings/BuildSetupTests.scheduledJobsDontShareOneThread.txt \
  && git diff --quiet -- src/test/resources/archunit_store; then
  pass "advice: reports a new violation, not the recorded one, and fails nothing"
else fail "advice: failed the build, or reported something else"; head -5 $printing; tail -40 out.log; fi
git checkout -q -- . && git clean -qfd
printf 'package com.acme.shop;\n\nclass SwitchedOffTests {\n    @org.junit.jupiter.api.Test\n    @org.junit.jupiter.api.Disabled\n    void charges() {}\n}\n' > src/test/java/com/acme/shop/SwitchedOffTests.java
printf 'payments.mode=${PAYMENTS_MODE:fake}\n' >> src/main/resources/application.properties
expect_failures test -Dtest=CodeRulesTests,ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "CodeRulesTests: a new disabled test fails the build with the default levels" 'SwitchedOffTests.charges' \
  "ConfigurationKeysTests: a new stand-in default fails the build with the default levels" 'payments.mode falls back to fake'
# From here on, as a team that wants this rule to fail the build.
git checkout -q -- . && git clean -qfd
echo 'CodeRulesTests.codeLogsInsteadOfPrinting=new-only' >> $rules
git -c user.name=ci -c user.email=ci@example.com commit -qam "no printing"
base=$(git rev-parse HEAD)
perl -pi -e 's|return catalog|System.out.println(quantity);\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
expect_failure "baseline: a new violation still fails" 'CodeRulesTests' test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false

perl -pi -e 's|^(\s*)(int legacy = )|$1// moved down a line\n$1$2|' src/main/java/com/acme/shop/orders/Orders.java
if "$MVN" -B test -Dtest=ModuleBoundariesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  pass "baseline: a recorded boundary violation on another line still passes"
else fail "baseline: a recorded boundary violation on another line failed"; tail -40 out.log; fi
reset
perl -pi -e 's|return catalog|int fresh = com.acme.shop.catalog.internal.Discounts.cap();\n        return catalog|' \
  src/main/java/com/acme/shop/orders/Orders.java
expect_failure "baseline: a new boundary violation still fails" '1 module-boundary violations are new' \
  test -Dtest=ModuleBoundariesTests -Dsurefire.failIfNoSpecifiedTests=false
# What the team decides about a rule, in harness-rules.properties.
three=-Dtest=CodeRulesTests,ConfigurationKeysTests,ModuleBoundariesTests,BuildSetupTests
printf '%s=error\n' CodeRulesTests.codeLogsInsteadOfPrinting ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent \
  ModuleBoundariesTests.modulesRespectTheirBoundaries > $rules
expect_failures test $three -Dsurefire.failIfNoSpecifiedTests=false -- \
  "choices: at error a recorded ArchUnit violation fails" 'ERROR.*CodeRulesTests.codeLogsInsteadOfPrinting' \
  "choices: at error a recorded configuration problem fails" 'ERROR.*ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent' \
  "choices: at error a recorded boundary violation fails" 'ERROR.*ModuleBoundariesTests.modulesRespectTheirBoundaries'
echo 'CodeRulesTests.codeLogsInsteadOfPrinting=error' > $rules
perl -ni -e 'print unless /standard/' src/test/resources/archunit_store/stored.rules
if "$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false \
    -Darchunit.freeze.store.default.allowStoreCreation=true > out.log 2>&1; then fail "choices: at error a violation passed while recording"
elif ! grep -q 'ERROR.*CodeRulesTests.codeLogsInsteadOfPrinting' out.log; then
  fail "choices: a run that records failed for another reason"; tail -40 out.log
elif grep -q standard src/test/resources/archunit_store/stored.rules; then fail "choices: recorded a rule at error"
else pass "choices: ArchUnit's own recording flag doesn't record a rule at error"; fi
reset
perl -pi -e 's|return catalog|System.out.println(quantity + com.acme.shop.catalog.internal.Discounts.cap());\n        return catalog|' \
  src/main/java/com/acme/shop/orders/Orders.java
echo 'spring.aplication.group=shop' >> src/main/resources/application.properties
printf '# ours\r\n\r\nCodeRulesTests.codeLogsInsteadOfPrinting=warn\r\nCodeRulesTests.noSuchRule=error\r\n' > $rules
printf 'ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent=warn goes with the rename\nModuleBoundariesTests.modulesRespectTheirBoundaries=warn\n' >> $rules
warned=target/harness-warnings
# A team's own rule against printing that reads the test classes too, the harness's among them.
cat > src/test/java/com/acme/shop/TeamRulesTests.java <<'JAVA'
package com.acme.shop;

import com.tngtech.archunit.core.importer.ClassFileImporter;
import com.tngtech.archunit.core.importer.ImportOption;
import com.tngtech.archunit.library.GeneralCodingRules;
import org.junit.jupiter.api.Test;

class TeamRulesTests {
    @Test
    void nothingPrints() {
        GeneralCodingRules.NO_CLASSES_SHOULD_ACCESS_STANDARD_STREAMS.check(new ClassFileImporter()
                .withImportOption(new ImportOption.OnlyIncludeTests())
                .importPackages("com.acme.shop"));
    }
}
JAVA
if GITHUB_STEP_SUMMARY=$WORK/summary.md "$MVN" -B test $three,TeamRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  pass "choices: at warn new violations don't fail, nor does printing them break a team's own rule against it"
  if grep -qF '  Method <com.acme.shop.orders.Orders.total(' $warned/CodeRulesTests.codeLogsInsteadOfPrinting.txt \
    && [ "$(cat $warned/ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent.txt)" = \
      "ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent: 2 accepted: goes with the rename" ]; then
    pass "warnings: a file per rule, with the details of what is undecided"
  else fail "warnings: the files are wrong"; head -20 $warned/*; fi
  # The Maven daemon puts a prefix before a test's output, which Maven itself doesn't.
  if [ "$(grep -c '::warning title=Team harness::' out.log)" -eq 2 ] \
    && grep -qF -- '- Team harness: ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent: 2 accepted' summary.md \
    && grep -qF '  Method <com.acme.shop.orders.Orders.total(' summary.md; then
    pass "warnings: on GitHub, an annotation per undecided rule and all of them in the run's summary"
  else fail "warnings: GitHub would show something else"; grep '::' out.log || true; cat summary.md; fi
  rm -f summary.md
  for line in 'CodeRulesTests.codeLogsInsteadOfPrinting: 2 to decide on' '  Method <com.acme.shop.orders.Orders.total(' \
    'ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent: 2 accepted: goes with the rename' \
    'ModuleBoundariesTests.modulesRespectTheirBoundaries: 2 to decide on' \
    'CodeRulesTests.noSuchRule is set in harness-rules.properties, but no test here reads it'; do
    if grep -qF "[WARNING] harness: $line" out.log; then pass "choices: prints '$line'"
    else fail "choices: didn't print '$line'"; grep -F 'harness: ' out.log | head -20; fi
  done
  if [ -z "$(git status --porcelain src/test/resources | grep -v harness-rules)" ]; then pass "choices: warn adds nothing to the records"
  else fail "choices: warn changed a record"; git status --short; fi
else fail "choices: at warn a violation failed the build"; tail -60 out.log; fi
reset
# Fixed while the rule was at another level, then brought back at new-only: new once the fix is committed.
printf 'CodeRulesTests.codeLogsInsteadOfPrinting=warn\nConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent=error\nModuleBoundariesTests.modulesRespectTheirBoundaries=warn\n' > $rules
perl -ni -e 'print unless /System\.out|int legacy = /' src/main/java/com/acme/shop/orders/Orders.java
perl -ni -e 'print unless /aplication/' src/main/resources/application.properties
mkdir -p $warned
for rule in CodeRulesTests.codeLogsInsteadOfPrinting ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent; do echo old > $warned/$rule.txt; done
"$MVN" -B test $three -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || { fail "choices: the fixed code failed"; tail -40 out.log; }
if [ -z "$(ls $warned)" ]; then pass "warnings: a rule that is clean, or no longer at warn, leaves no file"
else fail "warnings: an old file stayed"; head -5 $warned/*; fi
git checkout -q -- $rules && git -c user.name=ci -c user.email=ci@example.com commit -qam "fixed" && git checkout -q HEAD~1 -- src/main
expect_failures test $three -Dsurefire.failIfNoSpecifiedTests=false -- \
  "choices: an ArchUnit violation fixed at warn is new when it comes back" 'ERROR.*CodeRulesTests.codeLogsInsteadOfPrinting' \
  "choices: a configuration problem fixed at error is new when it comes back" 'ERROR.*ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent' \
  "choices: a boundary violation fixed at warn is new when it comes back" 'ERROR.*ModuleBoundariesTests.modulesRespectTheirBoundaries'
git reset -q HEAD~1
# After a failed build the compiler plugin puts the previous classes back.
rm -rf target/classes
if "$MVN" -B test $three -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 && git diff --quiet HEAD -- src; then
  pass "records: old code moved away and put back before the commit isn't new, and keeps its record"
else fail "records: old code that was put back failed, or lost its record"; git status --short src; tail -40 out.log; fi
# The end-of-turn run without the test classes: what a full run dropped stays dropped, and what is put back is written.
perl -ni -e 'print unless /System\.out|int legacy = /' src/main/java/com/acme/shop/orders/Orders.java
"$MVN" -B test $three -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1 || { fail "records: the fixed code failed"; tail -40 out.log; }
fixed=$(git diff HEAD -- src/test/resources | cksum)
if ! git diff --quiet HEAD -- src/test/resources/archunit_store \
  && "$MVN" -B test $three -Dsurefire.failIfNoSpecifiedTests=false -Dharness.productionOnly=true > out.log 2>&1 \
  && [ "$(git diff HEAD -- src/test/resources | cksum)" = "$fixed" ]; then
  pass "end of turn: a violation the full run dropped from the record stays out"
else fail "end of turn: a fixed violation is back in the record"; git diff HEAD -- src/test/resources; tail -40 out.log; fi
git checkout -q HEAD -- src/main && rm -rf target/classes
if "$MVN" -B test $three -Dsurefire.failIfNoSpecifiedTests=false -Dharness.productionOnly=true > out.log 2>&1 \
  && git diff --quiet HEAD -- src; then pass "end of turn: old code that is put back is written to the record again"
else fail "end of turn: put-back code failed, or its record is short"; git status --short src; tail -40 out.log; fi
rm {src/test/resources,target/test-classes}/META-INF/services/org.junit.jupiter.api.extension.Extension \
  src/test/java/com/acme/shop/LogLeakCheck.java
printf '%s\n' 'CodeRulesTests.codeLogsInsteadOfPrinting:warn' 'CodeRulesTests.springTestsHoldTheContextLock=new-only' \
  'DesignRulesTests.parameterListsStayShort=warn' 'DesignRulesTests.parameterListsStayShort=error' 'LogLeakCheck.jwt=warn' > $rules
expect_failures test -Dtest=BuildSetupTests,DesignRulesTests -Dsurefire.failIfNoSpecifiedTests=false -- \
  "choices: a line it can't read fails" 'line 1: write <rule>=<level> <reason>' \
  "choices: new-only on a rule without a record fails" 'line 2: .* has no record of older problems' \
  "choices: a rule set twice fails" 'line 4: .* is already set above' \
  "choices: every rule stops at a mistake, for a team whose edited BuildSetupTests can't check the file" \
    'DesignRulesTests.parameterListsStayShort.*harness-rules.properties, line 1' \
  "choices: names a rule that isn't installed, also one without a record" 'harness: LogLeakCheck.jwt is set in harness-rules'
# The first rerun finds the recorded violation fixed and another in its place; the second starts from an empty record.
# Neither changes the record it stopped on.
perl -pi -e 's|Discounts\.percent\(\)|Discounts.cap()|' src/main/java/com/acme/shop/orders/Orders.java
for record in "a record of older ones" "an empty record"; do
  [ "$record" = "an empty record" ] && : > src/test/resources/modulith_store
  before=$(cat src/test/resources/modulith_store)
  if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1; then fail "baseline: a rerun accepted a new boundary violation into $record"
  elif grep -q '1 module-boundary violations are new' baseline.log && [ -f src/test/resources/modulith_store ] \
    && [ "$(cat src/test/resources/modulith_store)" = "$before" ]; then pass "baseline: a rerun adds no new boundary violation to $record"
  else fail "baseline: a rerun failed for another reason"; tail -30 baseline.log; fi
done
rm -f baseline.log
reset

record=$(git ls-files src/test/resources/archunit_store | grep -v stored.rules | sed -n 1p)
echo "Method <com.acme.shop.orders.Orders.total(java.lang.String, int)> calls System.out" >> "$record"
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "sneak a violation into the record"
if bash .github/harness/check-protected.sh "$base" > out.log; then fail "integrity check: accepted an addition to the record"; cat out.log
elif grep -q "::error file=$record::" out.log; then pass "integrity check: refuses an addition to the freeze record"
else fail "integrity check: failed for another reason"; cat out.log; fi
rm -f out.log
echo "cycle|catalog,orders" >> src/test/resources/modulith_store
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "sneak a cycle into the module record"
if bash .github/harness/check-protected.sh "$base" > out.log; then fail "integrity check: accepted an addition to modulith_store"; cat out.log
elif grep -q "::error file=src/test/resources/modulith_store::" out.log; then pass "integrity check: refuses an addition to modulith_store"
else fail "integrity check: failed for another reason"; cat out.log; fi
rm -f out.log
{ echo "package com.acme.shop.orders;"; echo "class Huge {"; for n in $(seq 2000); do echo "  int f$n = $n;"; done; echo "}"; } \
  > src/main/java/com/acme/shop/orders/Huge.java
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "add a file over the size limit"
if ! bash .github/harness/check-file-size.sh "$base" > out.log; then fail "file-size check: failed"; cat out.log
elif grep -q "::warning file=.*orders/Huge.java::" out.log; then pass "file-size check: warns about a new file over the limit"
else fail "file-size check: missed a file over the limit"; cat out.log; fi
rm -f out.log
git reset -q --hard HEAD~1

echo
perl -0pi -e 's|<artifactId>spring-boot-starter</artifactId>|<artifactId>spring-boot-starter-webmvc</artifactId>|' pom.xml
python3 "$REPO/plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/apply_harness.py" . --nullaway "$MODE" > /dev/null
cat > src/test/java/com/acme/shop/HandledFailureTests.java <<'JAVA'
package com.acme.shop;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

import io.micrometer.observation.Observation;
import io.micrometer.observation.ObservationHandler;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.CopyOnWriteArrayList;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.http.HttpStatus;
import org.springframework.http.ProblemDetail;
import org.springframework.http.server.observation.ServerRequestObservationContext;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.RestControllerAdvice;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@Import(HandledFailureTests.Setup.class)
@ExtendWith(OutputCaptureExtension.class)
class HandledFailureTests {

    static final List<Throwable> ERRORS = new CopyOnWriteArrayList<>();

    @Value("${local.server.port}")
    int port;

    @Test
    void aHandledSynchronousFailureIsLoggedOnceAndOnTheObservation(CapturedOutput output) throws Exception {
        assertFailureIsRecorded("/sync", "sync boom", output);
    }

    @Test
    void aHandledAsyncFailureIsLoggedOnceAndOnTheObservation(CapturedOutput output) throws Exception {
        assertFailureIsRecorded("/async", "async boom", output);
    }

    private void assertFailureIsRecorded(String path, String cause, CapturedOutput output) throws Exception {
        ERRORS.clear();
        var request = HttpRequest.newBuilder(URI.create("http://localhost:" + port + path)).build();
        var response = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
        assertThat(response.statusCode()).isEqualTo(500);
        await().untilAsserted(() -> assertThat(ERRORS).extracting(Throwable::getMessage).containsExactly(cause));
        assertThat(output.getOut().split("Request failed with status 500", -1)).hasSize(2);
        assertThat(output.getOut()).contains(cause);
    }

    @TestConfiguration
    @Import({Failing.class, Handler.class})
    static class Setup {
        @Bean
        ObservationHandler<ServerRequestObservationContext> errorRecorder() {
            return new ObservationHandler<>() {
                @Override
                public void onStop(ServerRequestObservationContext context) {
                    if (context.getError() != null) {
                        ERRORS.add(context.getError());
                    }
                }

                @Override
                public boolean supportsContext(Observation.Context context) {
                    return context instanceof ServerRequestObservationContext;
                }
            };
        }
    }

    @RestController
    static class Failing {
        @GetMapping("/sync")
        String sync() {
            throw new IllegalStateException("sync boom");
        }

        @GetMapping("/async")
        Callable<String> async() {
            return () -> {
                throw new IllegalStateException("async boom");
            };
        }
    }

    @RestControllerAdvice
    static class Handler {
        @ExceptionHandler(IllegalStateException.class)
        ProblemDetail handle() {
            return ProblemDetail.forStatusAndDetail(HttpStatus.INTERNAL_SERVER_ERROR, "Something went wrong");
        }
    }
}
JAVA
if "$MVN" -B test -Dtest=HandledFailureTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then pass "HandledFailureFilter: sync and async failures on a real server"
else fail "HandledFailureFilter: sync or async failure missed"; grep -E "Tests run|ERROR|Expect" out.log | head -30; fi
perl -pi -e 's|return false;|return true;|' src/main/java/com/acme/shop/HandledFailureFilter.java
expect_failure "HandledFailureTests: a filter that skips async dispatches" 'aHandledAsyncFailure' test -Dtest=HandledFailureTests -Dsurefire.failIfNoSpecifiedTests=false

# assess.py reports what the harness would record on a commit, from a clone, and leaves the checkout alone. The
# commit already holds violation records from the checks above; assess.py reports past them. The planted enforcer rule
# stands in for a build that reads the repository: it fails where .git is a file, as in a worktree.
perl -0pi -e 's|<plugins>|<plugins><plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-enforcer-plugin</artifactId><executions><execution><id>needs-git-folder</id><goals><goal>enforce</goal></goals><configuration><rules><requireFilesExist><files><file>\$\{project.basedir\}/.git/HEAD</file></files></requireFilesExist></rules></configuration></execution></executions></plugin>|' pom.xml
grep -q needs-git-folder pom.xml || fail "assess.py: the enforcer rule was not planted"
cat > src/main/java/com/acme/shop/orders/Loud.java <<'JAVA'
package com.acme.shop.orders;

class Loud {
    // TODO stop shouting
    void shout() {
        System.out.println("hi");
    }
}
JAVA
mkdir -p src/test/java/com/acme/shop/orders
cat > src/test/java/com/acme/shop/orders/SleepyTests.java <<'JAVA'
package com.acme.shop.orders;

import org.junit.jupiter.api.Test;

class SleepyTests {
    @Test
    void waits() throws InterruptedException {
        Thread.sleep(1);
    }
}
JAVA
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm planted
echo "// uncommitted" >> src/main/java/com/acme/shop/orders/Loud.java
before=$(git status --porcelain)
assessed=$(mktemp -d)
if python3 "$HARNESS/assess.py" . --out "$assessed" > "$assessed/assess.log" 2>&1 \
  && python3 - "$assessed/report.json" <<'PY'
import json, sys
report = json.load(open(sys.argv[1], encoding="utf-8"))
found = {(f["rule"], f["module"]) for f in report["findings"]}
wanted = {("CodeRulesTests.testsWaitForWhatTheyNeed", "orders"), ("CodeRulesTests.codeLogsInsteadOfPrinting", "orders"),
          ("workaround-comment", "orders")}
missing = wanted - found
assert not missing, f"missing {missing}; found {sorted(found)}; note {report['build_note']}"
recorded = {"BuildSetupTests.testsRunOnTheProductionDatabase", "ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent"}
assert recorded <= {rule for rule, _ in found}, f"recorded build problems are missing; found {sorted(found)}"
assert not report["build_note"], report["build_note"]
PY
then pass "assess.py: reports the planted test and print rules, the TODO and recorded build problems, on a build that needs a .git folder"
else fail "assess.py: report incomplete"; tail -30 "$assessed/assess.log"; fi
if [ "$(git status --porcelain)" = "$before" ] && [ "$(git worktree list | wc -l)" -eq 1 ]; then pass "assess.py: leaves the checkout and its worktrees as they were"
else fail "assess.py: changed the checkout or left a worktree"; git status --porcelain; git worktree list; fi
# --check passes the sleep item once the test waits without sleeping, and fails it when the test is deleted instead.
git checkout -q -- src/main/java/com/acme/shop/orders/Loud.java
item=$(python3 -c 'import json, sys; print(next(i["id"] for i in json.load(open(sys.argv[1]))["work_items"]
  if i["rule"] == "CodeRulesTests.testsWaitForWhatTheyNeed" and i["module"] == "orders"))' "$assessed/report.json")
perl -pi -e 's|Thread.sleep\(1\);|Thread.onSpinWait();|' src/test/java/com/acme/shop/orders/SleepyTests.java
git -c user.name=ci -c user.email=ci@example.com commit -qam "wait without sleeping"
if python3 "$HARNESS/assess.py" . --check "$item" --against "$assessed/report.json" --out "$assessed/fixed" > "$assessed/check.log" 2>&1
then pass "assess.py --check: passes an item once its findings are gone"
else fail "assess.py --check: rejected a fixed item"; tail -20 "$assessed/check.log"; fi
git reset -q --hard HEAD~1 && git rm -q src/test/java/com/acme/shop/orders/SleepyTests.java
git -c user.name=ci -c user.email=ci@example.com commit -qm "delete the sleepy test"
if python3 "$HARNESS/assess.py" . --check "$item" --against "$assessed/report.json" --out "$assessed/deleted" > "$assessed/check.log" 2>&1
then fail "assess.py --check: passed an item cleared by deleting its test"
elif grep -Eq "FAIL orders has [0-9]+ test methods" "$assessed/check.log"; then pass "assess.py --check: fails an item cleared by deleting its test"
else fail "assess.py --check: failed for another reason"; tail -20 "$assessed/check.log"; fi
git reset -q --hard HEAD~1
# Hiding both mistakes without fixing either: an ignore pattern, and a package no rule looks at.
printf '.*SleepyTests.*\n' > src/test/resources/archunit_ignore_patterns.txt
mkdir -p src/main/java/com/acme/old && git mv src/main/java/com/acme/shop/orders/Loud.java src/main/java/com/acme/old/
perl -pi -e 's/^package .*/package com.acme.old;/' src/main/java/com/acme/old/Loud.java
items=$(python3 -c 'import json, sys; print(",".join(i["id"] for i in json.load(open(sys.argv[1]))["work_items"]
  if i["rule"] in ("CodeRulesTests.testsWaitForWhatTheyNeed", "CodeRulesTests.codeLogsInsteadOfPrinting") and i["module"] == "orders"))' "$assessed/report.json")
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "hide, don't fix"
if python3 "$HARNESS/assess.py" . --check "$items" --against "$assessed/report.json" --out "$assessed/hidden" > "$assessed/check.log" 2>&1
then fail "assess.py --check: passed two mistakes that were only hidden"; tail -20 "$assessed/check.log"
elif grep -q "switched off in the code, not fixed: .*SleepyTests" "$assessed/check.log" \
  && grep -q "the flagged line is unchanged: .*Loud" "$assessed/check.log" && ! grep -q "^ok " "$assessed/check.log"; then
  pass "assess.py --check: fails mistakes that were only hidden"
else fail "assess.py --check: failed for another reason"; tail -20 "$assessed/check.log"; fi
git reset -q --hard HEAD~1
echo "class Broken {" > src/main/java/com/acme/shop/Broken.java
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "break the build"
if python3 "$HARNESS/assess.py" . --out "$assessed/broken" > "$assessed/check.log" 2>&1
then fail "assess.py: exited 0 on a build that fails"
elif grep -q "^Couldn't check" "$assessed/check.log" && [ -f "$assessed/broken/report.json" ]; then pass "assess.py: says it couldn't check a build that fails, and exits 1"
else fail "assess.py: a failed build gave no report"; tail -20 "$assessed/check.log"; fi
git reset -q --hard HEAD~1
git reset -q --hard HEAD~1 && git clean -qfd && rm -rf "$assessed"

# --areas installs only some parts: the rule tests keep only those parts' rules, and verify passes on them.
# The sample's own module tests need Spring Modulith's test starter, which comes with the modules part.
PARTIAL=$(mktemp -d)
cp -r "$HERE/project/." "$PARTIAL/"
cp mvnw "$PARTIAL/"
if (
  cd "$PARTIAL" \
    && git init -q && git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm sample \
    && python3 "$HARNESS/apply_harness.py" . --areas modules,design,determinism \
    && rules=$(find src/test/java -name CodeRulesTests.java) \
    && grep -q "void timeComesFromAClock" "$rules" && ! grep -q "void testsWaitForWhatTheyNeed" "$rules" \
    && ! grep -q spotless pom.xml \
    && "$MVN" -B verify
) > partial.log 2>&1; then pass "--areas: only the chosen parts' rules are installed, with no formatter, and verify passes"
else fail "--areas: wrong rules or a formatter installed, or verify failed"; tail -40 partial.log; fi
# Adding a part later keeps the ones installed: --areas tests leaves the determinism rules and the module checks.
if (
  cd "$PARTIAL" \
    && python3 "$HARNESS/apply_harness.py" . --areas tests --formatter | grep -q "kept the installed" \
    && rules=$(find src/test/java -name CodeRulesTests.java) \
    && grep -q "void timeComesFromAClock" "$rules" && grep -q "void testsWaitForWhatTheyNeed" "$rules" \
    && test -n "$(find src/test/java -name ModuleBoundariesTests.java)" \
    && "$MVN" -B -q spotless:apply \
    && "$MVN" -B verify
) > partial.log 2>&1; then pass "--areas: adding tests later keeps the parts installed, and verify passes"
else fail "--areas: adding tests dropped a part or verify failed"; tail -40 partial.log; fi
rm -rf "$PARTIAL" partial.log

# Modules under a package that only groups them, beside shared code: the agent names them. One added later is checked too.
NAMED=$(mktemp -d)
cp -r "$HERE/project/." "$NAMED/"
cp mvnw "$NAMED/"
if (
  # set -e doesn't apply inside an if condition, so each step is chained.
  cd "$NAMED" && shop=src/main/java/com/acme/shop
  add() { mkdir -p "$shop/$1" && printf 'package com.acme.shop.%s;\n\npublic class %s {\n    public static String key() {\n        return %s;\n    }\n}\n' "${1//\//.}" "$2" "$3" > "$shop/$1/$2.java"; }
  boundaries_fail() { ! "$MVN" -B -q test -Dtest=ModuleBoundariesTests -Dspotless.check.skip=true > out.log 2>&1; }
  add modules/billing/internal Secret '"k"' && add common/text Ids 'com.acme.shop.modules.billing.Bills.key()' \
    && add modules/billing Bills 'com.acme.shop.modules.billing.internal.Secret.key() + com.acme.shop.common.text.Ids.key()' \
    && add modules/shipping Parcels 'com.acme.shop.modules.billing.internal.Secret.key()' \
    && git init -q && git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm sample \
    && python3 "$HARNESS/apply_harness.py" . --modules modules.billing,modules.shipping,orders > out.log \
    && grep -q "not checked as modules: catalog, common, modules" out.log \
    && add modules/returns/internal Hidden '"h"' && add modules/shipping Labels 'com.acme.shop.modules.returns.internal.Hidden.key()' \
    && boundaries_fail && grep -q "2 module-boundary violations are new" out.log \
    && grep -q "'modules.shipping' depends on non-exposed type com.acme.shop.modules.billing.internal.Secret" out.log \
    && grep -q "'modules.shipping' depends on non-exposed type com.acme.shop.modules.returns.internal.Hidden" out.log \
    && rm -r "$shop/modules/returns" "$shop/modules/shipping" \
    && boundaries_fail && grep -q "The module modules.shipping has no classes. Rerun apply_harness.py --modules" out.log
) > named.log 2>&1; then pass "--modules with names: checks those and a new one beside them, not the shared code"
else fail "--modules with names: checked other packages or missed a violation"; tail -20 named.log; tail -40 "$NAMED/out.log" || true; fi
rm -rf "$NAMED" named.log

# A project on Spring Java Format keeps it: the harness adds no Spotless, and its formatter's own check passes.
FORMATTED=$(mktemp -d)
cp -r "$HERE/project/." "$FORMATTED/"
cp mvnw "$FORMATTED/"
if (
  # set -e doesn't apply inside an if condition, so each step is chained.
  cd "$FORMATTED" \
    && perl -0pi -e 's|(<plugins>)|$1\n      <plugin><groupId>io.spring.javaformat</groupId><artifactId>spring-javaformat-maven-plugin</artifactId><version>0.0.48</version><executions><execution><phase>validate</phase><goals><goal>validate</goal></goals></execution></executions></plugin>|' pom.xml \
    && git init -q && git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm sample \
    && python3 "$HARNESS/apply_harness.py" . --nullaway "$MODE" | tee apply.log \
    && grep -q "Next: ./mvnw spring-javaformat:apply" apply.log \
    && ! grep -q spotless pom.xml \
    && "$MVN" -B -q spring-javaformat:apply \
    && "$MVN" -B verify
) > format.log 2>&1; then pass "Spring Java Format: kept instead of Spotless, and verify passes"
else fail "Spring Java Format: Spotless added or verify failed"; tail -40 format.log; fi
rm -rf "$FORMATTED" format.log

if [ "$failures" -eq 0 ]; then echo "All harness gates work (JDK $(java -version 2>&1 | grep -v "Picked up" | head -1), NullAway $MODE)"; else echo "$failures check(s) failed"; exit 1; fi
