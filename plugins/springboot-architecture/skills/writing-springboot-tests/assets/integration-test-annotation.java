package {{PACKAGE}};

import java.lang.annotation.Documented;
import java.lang.annotation.ElementType;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;
import org.junit.jupiter.api.parallel.ResourceAccessMode;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.junit.jupiter.api.parallel.Resources;
import org.springframework.boot.resttestclient.autoconfigure.AutoConfigureRestTestClient;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.annotation.Import;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.jdbc.Sql;
import org.springframework.test.context.jdbc.SqlConfig;

import static org.springframework.boot.test.context.SpringBootTest.WebEnvironment.RANDOM_PORT;
import static org.springframework.test.context.jdbc.Sql.ExecutionPhase.AFTER_TEST_METHOD;
import static org.springframework.test.context.jdbc.Sql.ExecutionPhase.BEFORE_TEST_CLASS;
import static org.springframework.test.context.jdbc.SqlConfig.TransactionMode.ISOLATED;

/**
 * The project's one configuration for tests of the whole application: put it on the test class and nothing else.
 * Spring keeps one application context per distinct configuration, so every test class that adds a @MockitoBean,
 * properties, a profile or an @Import of its own starts the whole application again. Change this annotation with
 * the team instead: mock other systems here, once, with @MockitoBean(types = ...), and @Autowired the mock in the
 * test. A group of tests that needs other settings gets a second annotation like this one.
 *
 * @ResourceLock keeps Spring tests one at a time when JUnit runs test classes side by side; unit tests still run
 * beside them. Boot 4 dependencies (test scope): spring-boot-resttestclient, spring-boot-testcontainers.
 */
@Target(ElementType.TYPE)
@Retention(RetentionPolicy.RUNTIME)
@Documented
@SpringBootTest(webEnvironment = RANDOM_PORT)
@AutoConfigureRestTestClient
@Import(TestcontainersConfiguration.class)
// The suite's WireMock servers, one per provider, no fixed port (org.wiremock.integrations:wiremock-spring-boot):
// @EnableWireMock({@ConfigureWireMock(name = "payments", baseUrlProperties = "payments.base-url")})
@ActiveProfiles("test")
// The server commits each request on its own thread, so @Transactional on a test rolls nothing back: reset.sql
// empties the tables, in its own transaction, before each class (what a killed run left) and after each test (which
// runs even when the test fails). Not before each test: Spring runs a class's own @Sql first, and the reset would
// wipe its rows.
@Sql(scripts = "/sql/reset.sql", executionPhase = BEFORE_TEST_CLASS, config = @SqlConfig(transactionMode = ISOLATED, separator = IntegrationTest.WHOLE_SCRIPT))
@Sql(scripts = "/sql/reset.sql", executionPhase = AFTER_TEST_METHOD, config = @SqlConfig(transactionMode = ISOLATED, separator = IntegrationTest.WHOLE_SCRIPT))
@ResourceLock("spring-context")
// Spring reads system properties, the default locale and time zone while it starts and serves: a test that changes one
// holds its lock READ_WRITE, so it never runs beside these.
@ResourceLock(value = Resources.SYSTEM_PROPERTIES, mode = ResourceAccessMode.READ)
@ResourceLock(value = Resources.LOCALE, mode = ResourceAccessMode.READ)
@ResourceLock(value = Resources.TIME_ZONE, mode = ResourceAccessMode.READ)
public @interface IntegrationTest {
    // ScriptUtils' end-of-script marker: reset.sql's guard is a DO $$ ... $$ block, which a split on ';' would cut.
    String WHOLE_SCRIPT = "^^^ END OF SCRIPT ^^^";
}
