package {{PACKAGE}};

import java.lang.annotation.Documented;
import java.lang.annotation.ElementType;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;
import org.junit.jupiter.api.parallel.ResourceAccessMode;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.junit.jupiter.api.parallel.Resources;
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest;
import org.springframework.context.annotation.Import;

/**
 * The project's one configuration for repository tests: the persistence slice on the production database, in the
 * container TestcontainersConfiguration declares, with the migrations run. Each test rolls back.
 *
 * Boot keeps a @ServiceConnection database (@AutoConfigureTestDatabase replaces only a database it configured itself),
 * so no replace = NONE is needed. Use @DataJdbcTest or @JdbcTest instead of @DataJpaTest for Spring Data JDBC or plain
 * JDBC. Boot 4 dependency (test scope): spring-boot-starter-data-jpa-test.
 */
@Target(ElementType.TYPE)
@Retention(RetentionPolicy.RUNTIME)
@Documented
@DataJpaTest
@Import(TestcontainersConfiguration.class)
@ResourceLock("spring-context")
// Spring reads system properties, the default locale and time zone while it starts and serves: a test that changes one
// holds its lock READ_WRITE, so it never runs beside these.
@ResourceLock(value = Resources.SYSTEM_PROPERTIES, mode = ResourceAccessMode.READ)
@ResourceLock(value = Resources.LOCALE, mode = ResourceAccessMode.READ)
@ResourceLock(value = Resources.TIME_ZONE, mode = ResourceAccessMode.READ)
public @interface PersistenceTest {}
