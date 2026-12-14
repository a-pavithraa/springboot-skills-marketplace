#!/usr/bin/env bash
# Proves the seeded @IntegrationTest keeps tests independent on a shared Postgres: rows one test commits through the
# server, an update, a delete and background work never reach the next test, in any order; migration history and
# reference rows survive; reset.sql refuses any database but the test one.
#   check-test-isolation.sh
# Runs on the host, not in check-in-docker.sh: the tests start a Postgres container, so they need Docker and JDK 25
# here. Maven comes from $MVN (default mvn), Python from $PYTHON (default python3).
set -euo pipefail
MVN=${MVN:-mvn}
PYTHON=${PYTHON:-python3}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
HARNESS="$REPO/plugins/springboot-architecture/skills/spring-boot-team-harness/scripts"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

cp -r "$HERE/project/." "$WORK/"
cd "$WORK"
perl -0pi -e 's|(<dependencies>)|$1\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-webmvc</artifactId></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-jdbc</artifactId></dependency>\n    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-flyway</artifactId></dependency>\n    <dependency><groupId>org.flywaydb</groupId><artifactId>flyway-database-postgresql</artifactId></dependency>\n    <dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId><scope>runtime</scope></dependency>|' pom.xml

mkdir -p src/main/resources/db/migration src/test/resources/sql src/main/java/com/acme/shop/inventory \
  src/test/java/com/acme/shop/inventory
cat > src/main/resources/db/migration/V1__inventory.sql <<'SQL'
CREATE TABLE products (code varchar(20) PRIMARY KEY, stock int NOT NULL);
CREATE TABLE orders (id bigserial PRIMARY KEY, order_key varchar(40) NOT NULL UNIQUE, product_code varchar(20));
CREATE TABLE receipts (order_key varchar(40) NOT NULL);
SQL
cat > src/main/resources/db/migration/V2__countries.sql <<'SQL'
CREATE TABLE countries (code char(2) PRIMARY KEY);
INSERT INTO countries VALUES ('NL');
SQL
echo "INSERT INTO products VALUES ('P-1', 10);" > src/test/resources/sql/products.sql

cat > src/main/java/com/acme/shop/inventory/InventoryController.java <<'JAVA'
package com.acme.shop.inventory;

import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestController;

@RestController
class InventoryController {
    private final JdbcClient jdbc;
    private final ReceiptWriter receipts;

    InventoryController(JdbcClient jdbc, ReceiptWriter receipts) {
        this.jdbc = jdbc;
        this.receipts = receipts;
    }

    @PostMapping("/orders/{key}")
    @ResponseStatus(HttpStatus.CREATED)
    void place(@PathVariable String key) {
        jdbc.sql("INSERT INTO orders (order_key, product_code) VALUES (?, 'P-1')").param(key).update();
        receipts.write(key);
    }

    @PutMapping("/products/{code}/stock/{stock}")
    void stock(@PathVariable String code, @PathVariable int stock) {
        jdbc.sql("UPDATE products SET stock = ? WHERE code = ?").params(stock, code).update();
    }

    @DeleteMapping("/products/{code}")
    void delete(@PathVariable String code) {
        jdbc.sql("DELETE FROM products WHERE code = ?").param(code).update();
    }
}
JAVA
cat > src/main/java/com/acme/shop/inventory/ReceiptWriter.java <<'JAVA'
package com.acme.shop.inventory;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.scheduling.annotation.Async;
import org.springframework.scheduling.annotation.EnableAsync;
import org.springframework.stereotype.Component;

@Component
@EnableAsync
class ReceiptWriter {
    private final JdbcClient jdbc;

    ReceiptWriter(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    @Async
    public void write(String key) {
        jdbc.sql("INSERT INTO receipts VALUES (?)").param(key).update();
    }
}
JAVA

isolation_test() {  # class name, body
  cat > "src/test/java/com/acme/shop/inventory/$1.java" <<JAVA
package com.acme.shop.inventory;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.awaitility.Awaitility.await;

import com.acme.shop.IntegrationTest;
import java.sql.DriverManager;
import java.time.Duration;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.jdbc.datasource.init.ScriptUtils;
import org.springframework.test.context.jdbc.Sql;
import org.springframework.test.web.servlet.client.RestTestClient;
import org.testcontainers.postgresql.PostgreSQLContainer;

@IntegrationTest
@Sql("/sql/products.sql")
class $1 {
    @Autowired
    RestTestClient client;

    @Autowired
    JdbcClient jdbc;

    @Autowired
    PostgreSQLContainer postgres;

$2
}
JAVA
}
same_key='    @Test
    void placesTheOrderAndItsReceipt() {
        client.post().uri("/orders/K-1").exchange().expectStatus().isCreated();
        await().atMost(Duration.ofSeconds(5)).untilAsserted(() -> assertThat(
                jdbc.sql("SELECT count(*) FROM receipts WHERE order_key = '"'"'K-1'"'"'").query(Integer.class).single())
                .isEqualTo(1));
    }'
isolation_test FirstOrderIsolationTests "$same_key"
isolation_test SecondOrderIsolationTests "$same_key"
isolation_test StockChangeIsolationTests '    @Test
    void changesTheStock() {
        client.put().uri("/products/P-1/stock/3").exchange().expectStatus().isOk();
    }'
isolation_test StockReadIsolationTests '    @Test
    void readsTheFixtureStock() {
        assertThat(jdbc.sql("SELECT stock FROM products WHERE code = '"'"'P-1'"'"'").query(Integer.class).single()).isEqualTo(10);
    }'
isolation_test DeleteIsolationTests '    @Test
    void deletesTheProduct() {
        client.delete().uri("/products/P-1").exchange().expectStatus().isOk();
    }'
isolation_test FixtureIsolationTests '    @Test
    void findsTheFixtureProduct() {
        assertThat(jdbc.sql("SELECT count(*) FROM products WHERE code = '"'"'P-1'"'"'").query(Integer.class).single()).isOne();
    }'
isolation_test HistoryIsolationTests '    @Test
    void keepsMigrationHistoryAndReferenceRows() {
        assertThat(jdbc.sql("SELECT count(*) FROM flyway_schema_history WHERE success").query(Integer.class).single())
                .isEqualTo(2);
        assertThat(jdbc.sql("SELECT code FROM countries").query(String.class).list()).containsExactly("NL");
    }'
isolation_test GuardIsolationTests '    @Test
    void refusesAnotherDatabase() throws Exception {
        jdbc.sql("DROP DATABASE IF EXISTS other").update();
        jdbc.sql("CREATE DATABASE other").update();
        try (var other = DriverManager.getConnection(postgres.getJdbcUrl().replaceFirst("/test", "/other"),
                postgres.getUsername(), postgres.getPassword())) {
            assertThatThrownBy(() -> ScriptUtils.executeSqlScript(other, new org.springframework.core.io.support
                    .EncodedResource(new ClassPathResource("sql/reset.sql")), false, false, "--",
                    IntegrationTest.WHOLE_SCRIPT, "/*", "*/"))
                    .hasStackTraceContaining("reset.sql runs only on the test database, not other");
        }
    }'

git init -q && git add -A && git -c user.name=ci -c user.email=ci@example.com commit -qm sample
"$PYTHON" "$HARNESS/apply_harness.py" . > apply.log
if [ ! -f src/test/resources/sql/reset.sql ]; then echo "FAIL apply_harness.py seeded no reset.sql"; cat apply.log; exit 1; fi
"$MVN" -B -q spotless:apply

failures=0
run() {  # name, extra Maven arguments
  if "$MVN" -B test -Dtest='*IsolationTests' -Dsurefire.failIfNoSpecifiedTests=false "${@:2}" > out.log 2>&1 \
      && grep -Eq "Tests run: [1-9][0-9]*, Failures: 0, Errors: 0, Skipped: 0$" out.log; then
    echo "ok   $1"
  else
    echo "FAIL $1"; failures=$((failures + 1)); grep -E "Tests run:|FAIL|Expect|expected|ERROR" out.log | head -30
  fi
}
run "isolation: in the default order"
random="-Djunit.jupiter.testclass.order.default=org.junit.jupiter.api.ClassOrderer\$Random"
run "isolation: in a random class order" "$random" -Djunit.jupiter.execution.order.random.seed=1
run "isolation: in another random class order" "$random" -Djunit.jupiter.execution.order.random.seed=2
run "isolation: the second order test alone" -Dtest=SecondOrderIsolationTests

# Without the reset, the same tests must catch the leaked rows.
perl -0pi -e 's/\@Sql\(\s*scripts\s*=\s*"\/sql\/reset\.sql".*?\)\)\s*\n//gs' src/test/java/com/acme/shop/IntegrationTest.java
if grep -q 'scripts = "/sql/reset.sql"' src/test/java/com/acme/shop/IntegrationTest.java; then
  echo "FAIL isolation: couldn't remove the reset to test without it"; failures=$((failures + 1))
fi
if "$MVN" -B test -Dtest='*IsolationTests' -Dsurefire.failIfNoSpecifiedTests=false > out.log 2>&1; then
  echo "FAIL isolation: the tests passed without the reset"; failures=$((failures + 1))
elif grep -Eq "Tests run: [0-9]+, Failures: [1-9]|Tests run: [0-9]+, Failures: [0-9]+, Errors: [1-9]" out.log; then
  echo "ok   isolation: without the reset, a leaked row fails a test"
else
  echo "FAIL isolation: without the reset the build failed for another reason"; failures=$((failures + 1))
  grep -E "ERROR" out.log | head -20
fi
echo "failures=$failures"
[ "$failures" -eq 0 ]
