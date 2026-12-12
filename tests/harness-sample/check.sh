#!/usr/bin/env bash
# Applies the team harness to the sample project and proves its gates work on the JDK in use:
# ./mvnw verify passes on clean code, and each gate fails on a mistake planted for it.
#   check.sh [all|marked]     NullAway mode passed to apply_harness.py --nullaway (default all)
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
python3 "$HARNESS/apply_harness.py" . --nullaway "$MODE" --observability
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
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-tx</artifactId></dependency>\n    <dependency><groupId>jakarta.persistence</groupId><artifactId>jakarta.persistence-api</artifactId></dependency>|' pom.xml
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

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.ManyToOne;
import org.jspecify.annotations.Nullable;

@Entity
public class Parcel {
    @Id
    @Nullable Long id;

    @ManyToOne
    @Nullable Parcel container;

    Size size = Size.SMALL;

    public enum Size {
        SMALL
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

import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

@Service
public class Ledger {
    public void close() {
        post();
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
for caller in close audit reverse; do
  if grep -qF "Ledger.$caller()> calls method" out.log; then pass "CodeRulesTests: Ledger.$caller skips the callee's transaction"
  else fail "CodeRulesTests: Ledger.$caller's self-call was not reported"; fi
done
if grep -qF "Ledger.settle()> calls method" out.log; then fail "CodeRulesTests: a self-call that joins the caller's transaction was rejected"
else pass "CodeRulesTests: a self-call that joins the caller's transaction passes"; fi
for rule in catchAllHandlersKeepTheExceptionServerSide httpClientsComeFromTheBuilder transactionsDontWaitOnRemoteCalls proxiedMethodsCanBeIntercepted \
    asyncAndSchedulingAreSwitchedOn oldCodeIsDeletedNotDeprecated servicesDontUseHttpTypes toOneAssociationsAreLazy \
    enumColumnsAreStoredByName controllersDontUseRepositories exceptionHandlersLiveInControllerAdvice \
    timeComesFromAClock beansHaveAConstructorSpringCanChoose; do
  if grep -q "CodeRulesTests.$rule" out.log; then pass "CodeRulesTests: $rule"; else fail "CodeRulesTests: $rule did not fail"; fi
done
for case in "RestClient.builder()" "which makes a remote call, inside a transaction"; do
  if grep -qF "$case" out.log; then pass "CodeRulesTests: $case"; else fail "CodeRulesTests: no violation for $case"; fi
done
if grep -qF "ClockConfig" out.log; then fail "CodeRulesTests: the Clock bean in a @Configuration class was rejected"
else pass "CodeRulesTests: a @Configuration class may build the Clock bean"; fi
if grep "Shipping.resend(" out.log | grep -qF "Dispatch.send()"; then pass "CodeRulesTests: a remote call inside a TransactionTemplate callback"
else fail "CodeRulesTests: a remote call inside a TransactionTemplate callback was not reported"; fi
if grep "Shipping.resend(" out.log | grep -qF "RestClient"; then fail "CodeRulesTests: a remote call before the TransactionTemplate was rejected"
else pass "CodeRulesTests: a remote call before the TransactionTemplate passes"; fi
if grep -qF "Shipping.track(" out.log; then fail "CodeRulesTests: a remote call in a lambda above the TransactionTemplate was rejected"
else pass "CodeRulesTests: a remote call in a lambda above the TransactionTemplate passes"; fi
if ! grep -q "Tests run:" out.log; then tail -40 out.log; fi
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
record CarrierProperties(@NotBlank String url, String apiKey) {}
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
    static int instances = 0;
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
for rule in requestBodiesAreValidated configurationPropertiesAreValidated recordsKeepSecretsOutOfToString \
    beansKeepNoCountersOrFlags staticFieldsAreFinal transactionsNameTheirManagerWithSeveralDataSources \
    scheduledJobsRunOnOneInstanceAtATime; do
  if grep -q "CodeRulesTests.$rule" out.log; then pass "CodeRulesTests: $rule"; else fail "CodeRulesTests: $rule did not fail"; fi
done
for rule in backgroundWorkFinishesOnShutdown constraintsHaveAValidator; do
  if grep -q "BuildSetupTests.$rule" out.log; then pass "BuildSetupTests: $rule"; else fail "BuildSetupTests: $rule did not fail"; fi
done
for case in "Throttle.inFlight> counts" "Throttle.paused> keeps a value" "Throttle.instances> does not have modifier FINAL" \
    "Ledger.post()> is @Transactional without a transactionManager" "Throttle.sweep()> is @Scheduled without a distributed lock" \
    "CarrierProperties> is not annotated with @Validated" "generated toString that prints apiKey" \
    "takes ReturnRequest, which declares constraints, without @Valid" "CarrierProperties, ReturnRequest declare jakarta.validation constraints"; do
  if grep -qF "$case" out.log; then pass "CodeRulesTests: $case"; else fail "CodeRulesTests: no violation for $case"; fi
done
if grep -qF "Ledger.named()" out.log; then fail "CodeRulesTests: a @Transactional that names its manager was rejected"
else pass "CodeRulesTests: a @Transactional that names its manager passes"; fi
if grep -qF "Ledger.jakarta()> uses jakarta.transaction.Transactional, which can't name a manager" out.log; then pass "CodeRulesTests: jakarta.transaction.Transactional beside two DataSources"
else fail "CodeRulesTests: jakarta.transaction.Transactional beside two DataSources was not reported"; fi
if ! grep -q "Tests run:" out.log; then tail -40 out.log; fi
reset

# The same code with each mistake fixed passes: @Valid, @Validated and a toString on the record, a Lifecycle bean's
# flag, a constant, one TransactionManager bean, @SchedulerLock, the validation starter and await-termination. Healthy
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

record Account(String id, boolean passwordExpired, int tokenCount) {}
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
printf 'spring.task.scheduling.shutdown.await-termination=true\nspring.task.scheduling.shutdown.await-termination-period=20s\nspring.task.scheduling.pool.size=2\n' >> src/main/resources/application.properties
if "$MVN" -B test -Dtest=CodeRulesTests,BuildSetupTests,ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  pass "CodeRulesTests and BuildSetupTests: the fixed code passes"
else fail "CodeRulesTests or BuildSetupTests: the fixed code was rejected"; grep -E 'FAIL|was violated|^(Method|Field|Class) <|Expecting' out.log | head -20; fi
reset

# Spring Integration on the classpath is not a decision to lock jobs: a bare @Scheduled job passes without a LockRegistry bean.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.integration</groupId><artifactId>spring-integration-core</artifactId></dependency>|' pom.xml
printf 'package com.acme.shop.orders;\n\nimport org.springframework.scheduling.annotation.EnableScheduling;\nimport org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n\n@Component\n@EnableScheduling\nclass Sweep {\n    @Scheduled(fixedDelay = 60000)\n    void run() {}\n}\n' > src/main/java/com/acme/shop/orders/Sweep.java
printf 'spring.task.scheduling.shutdown.await-termination=true\nspring.task.scheduling.shutdown.await-termination-period=20s\n' >> src/main/resources/application.properties
if "$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  pass "CodeRulesTests: a @Scheduled job with Spring Integration on the classpath but no lock bean passes"
else fail "CodeRulesTests: a @Scheduled job was rejected because Spring Integration is on the classpath"; grep -E 'was violated|^Method <' out.log | head -5; fi
reset

# One build with a mistake for each DesignRulesTests rule, and modules that step around Spring Modulith's boundary check:
# an OPEN module with a controller that depends on a closed module, named interfaces named after layers, a wildcard
# allowance, a dependent that lists three interfaces of one module, and a module that publishes every type it has.
# An OPEN module of one record and a dependent that lists two interfaces pass.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-tx</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-jdbc</artifactId></dependency>\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-context-support</artifactId></dependency>\n    <dependency><groupId>jakarta.persistence</groupId><artifactId>jakarta.persistence-api</artifactId></dependency>\n    <dependency><groupId>org.springframework.modulith</groupId><artifactId>spring-modulith-api</artifactId></dependency>|' pom.xml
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

import java.util.Optional;
import java.util.concurrent.Executors;
import org.springframework.context.event.EventListener;
import org.springframework.mail.MailSender;
import org.springframework.mail.SimpleMailMessage;
import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import software.amazon.awssdk.services.s3.S3Client;

@Service
public class Quote {
    private final Pricing pricing = new Pricing();
    private final MailSender mail;
    private final S3Client s3;
    private Optional<String> note = Optional.empty();

    Quote(MailSender mail, S3Client s3, Pricing a, Pricing b, Pricing c, Pricing d, Pricing e, Pricing f) {
        this.mail = mail;
        this.s3 = s3;
    }

    @Transactional
    public void confirm() {
        mail.send(new SimpleMailMessage());
    }

    @Async
    @EventListener
    public void onPlaced(OrderPlaced event) {}

    @Async
    @EventListener(classes = OrderPlaced.class)
    public void onAnyPlaced() {}

    public void describe(Optional<String> label) {
        note = label;
    }

    public void price(int a, int b, int c, int d, int e, int f, int g, int h) {
        Executors.newFixedThreadPool(2).shutdown();
    }

}
JAVA
printf 'package com.acme.shop.orders;\n\npublic record OrderPlaced(String id) {}\n' > "$d/OrderPlaced.java"
cat > "$d/QuoteRefused.java" <<'JAVA'
package com.acme.shop.orders;

public class QuoteRefused extends Exception {}
JAVA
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

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class OrderController {
    private final JdbcClient db;

    OrderController(JdbcClient db) {
        this.db = db;
    }

    @GetMapping("/orders/count")
    int count() {
        return db.sql("select count(*) from orders").query(Integer.class).single();
    }
}
JAVA
cat > src/main/java/com/acme/shop/catalog/Images.java <<'JAVA'
package com.acme.shop.catalog;

import software.amazon.awssdk.services.s3.S3Client;

class Images {
    @org.jspecify.annotations.Nullable S3Client s3;
}
JAVA
# Healthy code the design rules must not touch: two entities in a persistence package that refer to each other, an
# @Async listener on a Spring lifecycle event, and a virtual-thread executor for one fan-out.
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
for rule in beansAreInjectedNotConstructed transactionsDontSendMessages asyncListenersWaitForTheCommit exceptionsAreUnchecked \
    optionalIsAReturnType threadsComeFromTheExecutor parameterListsStayShort domainDependsOnNothingOuter \
    innerLayersDontDependOnTheWebLayer webLayerDoesntTouchTheDatabase vendorSdksLiveInOneModule; do
  if grep -q "DesignRulesTests.$rule" out.log; then pass "DesignRulesTests: $rule"; else fail "DesignRulesTests: $rule did not fail"; fi
done
for case in "Quote.<init>(" "builds the bean Pricing by hand" "Quote.confirm()> calls method <org.springframework.mail.MailSender.send" \
    "Quote.onPlaced(com.acme.shop.orders.OrderPlaced)> is not annotated with @TransactionalEventListener" \
    "Quote.onAnyPlaced()> is not annotated with @TransactionalEventListener" \
    "Class <com.acme.shop.orders.QuoteRefused> is not assignable to java.lang.RuntimeException" \
    "Field <com.acme.shop.orders.Quote.note> has raw type java.util.Optional" "Quote.describe(java.util.Optional)> takes an Optional parameter" \
    "Executors.newFixedThreadPool" "Quote.price(int, int, int, int, int, int, int, int)> takes 8 parameters" "takes 8 collaborators" \
    "Field <com.acme.shop.orders.model.Order.totals> has type <com.acme.shop.orders.service.Totals>" \
    "Field <com.acme.shop.orders.repository.OrderRows.controller> has type <com.acme.shop.orders.controller.OrderController>" \
    "Field <com.acme.shop.orders.controller.OrderController.db> has type <org.springframework.jdbc.core.simple.JdbcClient>" \
    "Class <com.acme.shop.catalog.Images> uses software.amazon.awssdk.services.s3" "Class <com.acme.shop.orders.Quote> uses software.amazon.awssdk.services.s3"; do
  if grep -qF "$case" out.log; then pass "DesignRulesTests: $case"; else fail "DesignRulesTests: no violation for $case"; fi
done
for healthy in "persistence.OrderRow" "persistence.LineRow" "orders.Warmup"; do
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

# One build for the hygiene rules: a test that sleeps and a @Mock of its own module's service (CodeRulesTests), @Timed
# on a controller and a message listener (CodeRulesTests), and a bean that only passes calls on (DesignRulesTests).
# A polling helper that sleeps, a @Mock of another module's service, @Timed on a service, a pass-through that
# implements an interface and a bean that does its own work pass.
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>\n    <dependency><groupId>io.micrometer</groupId><artifactId>micrometer-core</artifactId></dependency>|' pom.xml
o=src/main/java/com/acme/shop/orders
t=src/test/java/com/acme/shop/orders
mkdir -p src/main/java/org/springframework/kafka/annotation
cat > src/main/java/org/springframework/kafka/annotation/KafkaListener.java <<'JAVA'
package org.springframework.kafka.annotation;

public @interface KafkaListener {}
JAVA
cat > "$o/PriceController.java" <<'JAVA'
package com.acme.shop.orders;

import io.micrometer.core.annotation.Timed;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
class PriceController {
    @Timed("prices")
    @GetMapping("/price")
    String price() {
        return "1";
    }
}
JAVA
cat > "$o/PriceListener.java" <<'JAVA'
package com.acme.shop.orders;

import io.micrometer.core.annotation.Timed;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Component;

@Component
class PriceListener {
    @KafkaListener
    @Timed("price.events")
    void onPrice(String event) {}
}
JAVA
cat > "$o/TimedWork.java" <<'JAVA'
package com.acme.shop.orders;

import io.micrometer.core.annotation.Timed;
import org.springframework.stereotype.Component;

@Component
class TimedWork {
    @Timed("work")
    void work() {}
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
    CodeRulesTests.entryPointsAreNotTimedByHand DesignRulesTests.beansDoMoreThanPassCallsOn; do
  if grep -q "$rule" out.log; then pass "$rule"; else fail "$rule did not fail"; fi
done
for case in "HygieneTests.sleepsForTheWork()> calls method <java.lang.Thread.sleep" \
    "Field <com.acme.shop.orders.HygieneTests.orders> mocks Orders, a service of module orders" \
    "PriceController.price()> is a controller method annotated with @Timed" \
    "PriceListener.onPrice(java.lang.String)> is a message listener annotated with @Timed" \
    "Class <com.acme.shop.orders.OrderFacade> passes every call on to its field orders: total"; do
  if grep -qF "$case" out.log; then pass "hygiene: $case"; else fail "hygiene: no violation for $case"; fi
done
for healthy in "HygieneTests.awaitUntil" "HygieneTests.catalog" "TimedWork" "OrderPrices" "Discounts"; do
  if grep -E '^(Method|Field|Class|Constructor) <|^[A-Z][a-z]+ <' out.log | grep -qF "$healthy"; then fail "hygiene: $healthy was reported"; else pass "hygiene: $healthy passes"; fi
done
if ! grep -q "Tests run:" out.log; then tail -40 out.log; fi
reset

echo "spring.aplication.name=typo" >> src/main/resources/application.properties
expect_failure "ConfigurationKeysTests: unknown key" 'spring\.aplication\.name' test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false

printf 'payments.mode=${PAYMENTS_MODE:fake}\n' > src/main/resources/application-local.properties
if "$MVN" -B test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  pass "ConfigurationKeysTests: a stand-in default in a local profile is allowed"
else fail "ConfigurationKeysTests: a stand-in default in a local profile was rejected"; tail -40 out.log; fi
printf 'payments.mode=${PAYMENTS_MODE:fake}\n' >> src/main/resources/application.properties
expect_failure "ConfigurationKeysTests: a stand-in default in shipped config" 'payments.mode falls back to fake' \
  test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false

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

perl -0pi -e 's|(\n\}\s*)$|\n    public int size() {\n        return prices.size();\n    }$1|' src/main/java/com/acme/shop/catalog/Catalog.java
printf 'package com.acme.shop;\n\nclass CatalogSizeTests {\n    @org.junit.jupiter.api.Test\n    void counts() {\n        new com.acme.shop.catalog.Catalog().size();\n    }\n}\n' > src/test/java/com/acme/shop/CatalogSizeTests.java
expect_failure "UnusedCodeTests: a method only a test calls" 'is called only from tests' test -Dtest=UnusedCodeTests -Dsurefire.failIfNoSpecifiedTests=false

perl -0pi -e 's|(\n\}\s*)$|\n    public void setCurrency(String currency) {}$1|' src/main/java/com/acme/shop/catalog/Catalog.java
printf 'package com.acme.shop;\n\nclass CatalogCurrencyTests {\n    @org.junit.jupiter.api.Test\n    void sets() {\n        new com.acme.shop.catalog.Catalog().setCurrency("EUR");\n    }\n}\n' > src/test/java/com/acme/shop/CatalogCurrencyTests.java
if "$MVN" -B test -Dtest=UnusedCodeTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then pass "UnusedCodeTests: a setter only a test calls is allowed, since binding calls it"
else fail "UnusedCodeTests: a setter only a test calls was rejected"; tail -40 out.log; fi
reset

jobs() {  # the annotation line of the second job; the shutdown settings keep backgroundWorkFinishesOnShutdown out of these cases
  printf 'package com.acme.shop.orders;\n\nimport org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n\n@Component\nclass Jobs {\n    @Scheduled(fixedRate = 60000)\n    void prices() {}\n\n    %s\n    void stock() {}\n}\n' "$1" \
    > src/main/java/com/acme/shop/orders/Jobs.java
  printf 'spring.task.scheduling.shutdown.await-termination=true\nspring.task.scheduling.shutdown.await-termination-period=20s\n' >> src/main/resources/application.properties
}
build_setup() {
  "$MVN" -B test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1
}
event_registry() {
  perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.modulith</groupId><artifactId>spring-modulith-starter-jdbc</artifactId></dependency>|' pom.xml
}
event_registry
expect_failure "BuildSetupTests: the event publication registry keeps completed publications" \
  'event_publication table grows' test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false
event_registry
printf 'spring.modulith.events.completion-mode=delete\n' >> src/main/resources/application.properties
if build_setup; then pass "BuildSetupTests: completion-mode=delete removes completed publications"
else fail "BuildSetupTests: completion-mode=delete was rejected"; tail -40 out.log; fi
reset
event_registry
printf 'package com.acme.shop.orders;\n\nimport java.time.Duration;\nimport org.springframework.modulith.events.CompletedEventPublications;\nimport org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n\n@Component\nclass EventCleanup {\n    private final CompletedEventPublications completed;\n\n    EventCleanup(CompletedEventPublications completed) {\n        this.completed = completed;\n    }\n\n    @Scheduled(cron = "0 0 3 * * *")\n    void purge() {\n        completed.deletePublicationsOlderThan(Duration.ofDays(7));\n    }\n}\n' \
  > src/main/java/com/acme/shop/orders/EventCleanup.java
printf 'spring.task.scheduling.shutdown.await-termination=true\nspring.task.scheduling.shutdown.await-termination-period=20s\n' >> src/main/resources/application.properties
if build_setup; then pass "BuildSetupTests: a job that deletes old completed publications"
else fail "BuildSetupTests: a job that deletes old completed publications was rejected"; tail -40 out.log; fi
reset

# A class that only names TaskScheduler in a comment and a string still leaves Boot's one thread in charge.
jobs '@Scheduled(cron = "0 0 * * * *")'
printf 'package com.acme.shop.orders;\n\n// Not a TaskScheduler.\nclass Notes {\n    String note = "TaskScheduler";\n}\n' > src/main/java/com/acme/shop/orders/Notes.java
expect_failure "BuildSetupTests: two @Scheduled jobs on one scheduler thread, named" \
  '2 @Scheduled jobs \(Jobs.prices\(\), Jobs.stock\(\)\), and Boot runs them all on one scheduler thread' \
  test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false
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
expect_failure "BuildSetupTests: virtual threads with a fixedDelay job" "virtual threads don't help fixedDelay jobs \(Jobs.stock\(\)\)" \
  test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false
jobs '// @Scheduled(cron = "0 0 * * * *")'
if build_setup; then pass "BuildSetupTests: a @Scheduled in a comment is not a job"
else fail "BuildSetupTests: a @Scheduled in a comment counted as a job"; tail -40 out.log; fi
reset
jobs '@Scheduled(cron = "0 0 * * * *")'
printf 'package com.acme.shop.orders;\n\nimport org.springframework.context.annotation.Bean;\nimport org.springframework.context.annotation.Configuration;\nimport org.springframework.scheduling.TaskScheduler;\nimport org.springframework.scheduling.concurrent.ThreadPoolTaskScheduler;\n\n@Configuration\nclass SchedulerConfig {\n    @Bean\n    TaskScheduler taskScheduler() {\n        return new ThreadPoolTaskScheduler();\n    }\n}\n' \
  > src/main/java/com/acme/shop/orders/SchedulerConfig.java
if build_setup; then pass "BuildSetupTests: the project's own TaskScheduler bean"
else fail "BuildSetupTests: the project's own TaskScheduler bean was ignored"; tail -40 out.log; fi
reset

perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-restclient</artifactId><scope>test</scope></dependency>|' pom.xml
if "$MVN" -B test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then pass "BuildSetupTests: a test-only HTTP client the application doesn't use is allowed"
else fail "BuildSetupTests: a test-only HTTP client the application doesn't use was rejected"; tail -40 out.log; fi
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework</groupId><artifactId>spring-web</artifactId></dependency>|' pom.xml
printf 'package com.acme.shop.catalog;\n\nclass PriceFeed {\n    PriceFeed(org.springframework.web.client.RestClient.Builder builder) {}\n}\n' > src/main/java/com/acme/shop/catalog/PriceFeed.java
expect_failure "BuildSetupTests: a test-only HTTP client the application builds a client with" 'spring-boot-starter-restclient is on the test classpath only' \
  test -Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false

printf 'management.endpoints.web.exposure.include=health,env\n' >> src/main/resources/application.properties
expect_failure "ConfigurationKeysTests: env exposed on the public port" 'exposes env' test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false

printf 'server.port=8080\nmanagement.server.port=8080\nmanagement.endpoints.web.exposure.include=health,env\n' >> src/main/resources/application.properties
expect_failure "ConfigurationKeysTests: management port equal to server port" 'exposes env' test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false

printf 'management.server.port=${MANAGEMENT_PORT}\nmanagement.endpoints.web.exposure.include=health,env\n' >> src/main/resources/application.properties
expect_failure "ConfigurationKeysTests: management port the file doesn't decide" 'exposes env' test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false

printf 'server.port=${PORT}\nmanagement.server.port=9090\nmanagement.endpoints.web.exposure.include=health,env\n' >> src/main/resources/application.properties
expect_failure "ConfigurationKeysTests: server port the file doesn't decide" 'exposes env' test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false

printf 'management.server.port=9090\nmanagement.endpoints.web.exposure.include=health,env\n' >> src/main/resources/application.properties
if "$MVN" -B test -Dtest=ConfigurationKeysTests -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then pass "ConfigurationKeysTests: a separate management port is allowed"
else fail "ConfigurationKeysTests: a separate management port was rejected"; tail -40 out.log; fi
reset

cat > src/test/java/com/acme/shop/LeakyTests.java <<'JAVA'
package com.acme.shop;

class LeakyTests {
    @org.junit.jupiter.api.Test
    void logsAnEmail() {
        org.slf4j.LoggerFactory.getLogger(LeakyTests.class).info("signed in {}", "person@example.com");
    }
}
JAVA
expect_failure "LogLeakCheck: email in a log line" 'logged an email address' test -Dtest=LeakyTests -Dsurefire.failIfNoSpecifiedTests=false

perl -pi -e 's|return catalog|new IllegalStateException().printStackTrace();\n        return catalog|' src/main/java/com/acme/shop/orders/Orders.java
expect_failure "CodeRulesTests: printStackTrace" 'printStackTrace' test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false

cat > src/main/java/com/acme/shop/orders/TelemetryConfig.java <<'JAVA'
package com.acme.shop.orders;

import io.opentelemetry.api.OpenTelemetry;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
class TelemetryConfig {
    @Bean
    OpenTelemetry openTelemetry() {
        return OpenTelemetry.noop();
    }
}
JAVA
expect_failure "CodeRulesTests: hand-built OpenTelemetry bean" 'openTelemetry' test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false

perl -pi -e 's|    private final Catalog catalog;|  private final Catalog catalog;|' src/main/java/com/acme/shop/orders/Orders.java
expect_failure "Spotless: unformatted code" 'spotless' verify -DskipTests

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
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm legacy
if python3 "$HARNESS/baseline.py" . > baseline.log 2>&1 && grep -q "marked @NullUnmarked in 1 files: 0 whole classes, 1 methods" baseline.log \
  && grep -q "recorded 1 module-boundary violations" baseline.log; then
  pass "baseline.py: marks the legacy method and records the legacy violations"
else fail "baseline.py failed"; tail -30 baseline.log; fi
rm -f baseline.log
if "$MVN" -B verify > out.log 2>&1; then pass "baseline: verify passes on the legacy code"
else fail "baseline: verify failed on the legacy code"; tail -60 out.log; fi
rm -f out.log
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm baseline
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

record=$(git ls-files src/test/resources/archunit_store | grep -v stored.rules | head -1)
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
{ echo "package com.acme.shop.orders;"; echo "class Huge {"; for n in $(seq 1500); do echo "  int f$n = $n;"; done; echo "}"; } \
  > src/main/java/com/acme/shop/orders/Huge.java
git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm "add a file over the size limit"
if bash .github/harness/check-file-size.sh "$base" > out.log; then fail "file-size check: accepted a 20 KB file"; cat out.log
elif grep -q "orders/Huge.java is" out.log; then pass "file-size check: refuses a new file over the limit"
else fail "file-size check: failed for another reason"; cat out.log; fi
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

# assess.py reports what the harness would record on a commit, from a worktree, and leaves the checkout alone. The
# commit already holds violation records from the checks above; assess.py reports past them.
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
assert not report["build_note"], report["build_note"]
PY
then pass "assess.py: reports the planted test and print rules and the TODO from a worktree"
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
    && "$MVN" -B -q spotless:apply \
    && "$MVN" -B verify
) > partial.log 2>&1; then pass "--areas: only the chosen parts' rules are installed, and verify passes"
else fail "--areas: wrong rules installed or verify failed"; tail -40 partial.log; fi
rm -rf "$PARTIAL" partial.log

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
