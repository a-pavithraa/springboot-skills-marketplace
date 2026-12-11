"""Regression tests for creating-springboot-projects/scripts/align_progen_project.py.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = (Path(__file__).resolve().parents[2] / "plugins/springboot-architecture/skills"
          / "creating-springboot-projects/scripts/align_progen_project.py")

AUTH_UTILS = """package com.acme.users;

import org.springframework.security.core.Authentication;

public final class AuthUtils {
    public static Long getCurrentUserId() {
        return null;
    }
}
"""
TOKEN_HELPER = """package com.acme.users;

import jakarta.servlet.http.HttpServletRequest;

public class TokenHelper {
    public String getToken(HttpServletRequest request) {
        return null;
    }

    public String getUsernameFromToken(String token) {
        return null;
    }
}
"""
HANDLER = """package com.acme.config;

import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

class GlobalExceptionHandler {
    private static final Logger LOG = LoggerFactory.getLogger(GlobalExceptionHandler.class);

    ProblemDetail handle(Exception e) {
        return handleException(e, "Internal Server Error", List.of(e.getMessage()), HttpStatus.INTERNAL_SERVER_ERROR);
    }

    private ProblemDetail handleException(Exception e, String title) {
        LOG.error("Error:", e);
        return null;
    }
}
"""
AUTH_CONTROLLER = 'class AuthController { void a() { LOG.info("Login request for email: {}", req.email()); } }\n'
USER_CONTROLLER = """package com.acme.users;

class UserRestController {
    void a() { LOG.info("Registration request for email: {}", req.email()); }

    public record RegistrationRequest(
            @NotBlank(message = "Name is required") String name,

            @NotBlank(message = "Password is required") String password) {}

    public record RegistrationResponse(String name, Role role) {}
}
"""
APPLICATION = "package com.acme;\n\n@SpringBootApplication\npublic class Application {}\n"
PROPERTIES = """package com.acme;

@ConfigurationProperties(prefix = "app")
public record ApplicationProperties(@Valid CorsProperties cors, @Valid JwtProperties jwt) {

    public record JwtProperties(@DefaultValue("app") String issuer, @NotEmpty String secret) {}
}
"""
USER_ENTITY = "package com.acme.users;\n\n@Entity\npublic class UserEntity extends BaseEntity {}\n"
USER_SERVICE = """package com.acme.users;

import java.time.Instant;
import java.util.Optional;

class UserService {
    void createUser(CreateUserCmd cmd) {
        var user = new UserEntity();
        user.setCreatedAt(Instant.now());
        userRepository.save(user);
    }
}
"""
ARCH_TESTS = 'class ArchUnitTests {\n    public static final String BASE_PACKAGE = "dev.sivalabs.feedbackhub";\n}\n'
APP_PROPERTIES = "app.jwt.issuer=shop\napp.jwt.secret=secretsecretsecret12345678901234567890\n"
SECRET = "app.jwt.secret=secretsecretsecret12345678901234567890"
LOCAL_PROPERTIES = "spring.main.lazy-initialization=true\n"
COMPOSE = "services:\n  app:\n    environment:\n      SPRING_DATASOURCE_PASSWORD: postgres\n    ports:\n"
V001 = """create table users
(
    id bigint not null
);

insert into users(id, email, password) values
(1, 'admin@gmail.com', '$2a$10$hash');
"""
MAIN = "src/main/java/com/acme/"
FILES = {
    MAIN + "users/AuthUtils.java": AUTH_UTILS,
    MAIN + "users/TokenHelper.java": TOKEN_HELPER,
    MAIN + "config/GlobalExceptionHandler.java": HANDLER,
    MAIN + "users/AuthController.java": AUTH_CONTROLLER,
    MAIN + "users/UserRestController.java": USER_CONTROLLER,
    MAIN + "Application.java": APPLICATION,
    MAIN + "ApplicationProperties.java": PROPERTIES,
    MAIN + "users/UserEntity.java": USER_ENTITY,
    MAIN + "users/UserService.java": USER_SERVICE,
    "src/test/java/com/acme/ArchUnitTests.java": ARCH_TESTS,
    "src/main/resources/application.properties": APP_PROPERTIES,
    "src/main/resources/application-local.properties": LOCAL_PROPERTIES,
    "src/main/resources/db/migration/V001__create_users_table.sql": V001,
    "compose.yml": COMPOSE,
}


class AlignProgenProjectTests(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        for relative, text in FILES.items():
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def run_script(self):
        return subprocess.run([sys.executable, str(SCRIPT), str(self.root)], capture_output=True, text=True)

    def read(self, name):
        return (self.root / MAIN / name).read_text(encoding="utf-8")

    def read_project(self, relative):
        return (self.root / relative).read_text(encoding="utf-8")

    def test_every_edit_is_applied(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("public static @Nullable Long getCurrentUserId()", self.read("users/AuthUtils.java"))
        helper = self.read("users/TokenHelper.java")
        self.assertEqual(helper.count("public @Nullable String"), 2)
        self.assertEqual(helper.count("import org.jspecify.annotations.Nullable;"), 1)
        handler = self.read("config/GlobalExceptionHandler.java")
        self.assertNotIn("getMessage", handler)
        self.assertNotIn("LOG", handler)
        self.assertNotIn("slf4j", handler)
        self.assertNotIn("email", self.read("users/AuthController.java"))
        self.assertNotIn("for email", self.read("users/UserRestController.java"))
        self.assertIn("\nclass UserEntity", self.read("users/UserEntity.java"))
        service = self.read("users/UserService.java")
        self.assertNotIn("Instant", service)
        self.assertIn("import java.util.Optional;", service)
        self.assertIn('BASE_PACKAGE = "com.acme"', self.read_project("src/test/java/com/acme/ArchUnitTests.java"))

    def test_records_mask_credentials_in_to_string(self):
        self.run_script()
        controller = self.read("users/UserRestController.java")
        self.assertIn('return "RegistrationRequest[name=" + name + ", password=***]";', controller)
        self.assertNotIn("RegistrationResponse[", controller)
        properties = self.read("ApplicationProperties.java")
        self.assertIn('return "JwtProperties[issuer=" + issuer + ", secret=***]";', properties)
        self.assertIn('return "ApplicationProperties[cors=" + cors + ", jwt=***]";', properties)
        self.assertEqual(properties.count("toString"), 2)

    def test_the_jwt_secret_comes_from_the_environment_outside_local_and_tests(self):
        self.run_script()
        self.assertIn("app.jwt.secret=${JWT_SECRET}\n", self.read_project("src/main/resources/application.properties"))
        self.assertIn(SECRET, self.read_project("src/main/resources/application-local.properties"))
        self.assertIn(SECRET, self.read_project("src/test/resources/application-test.properties"))
        self.assertIn("JWT_SECRET: ${JWT_SECRET:?set JWT_SECRET}", self.read_project("compose.yml"))

    def test_sample_users_are_seeded_in_the_local_profile_only(self):
        self.run_script()
        migration = self.read_project("src/main/resources/db/migration/V001__create_users_table.sql")
        self.assertNotIn("insert", migration)
        self.assertTrue(migration.endswith(");\n"))
        self.assertIn("'admin@gmail.com'", self.read_project("src/main/resources/db/local/R__local_users.sql"))
        self.assertIn("spring.flyway.locations=classpath:/db/migration,classpath:/db/local",
                      self.read_project("src/main/resources/application-local.properties"))

    def test_a_second_run_changes_nothing(self):
        self.run_script()
        files = [path for path in self.root.rglob("*") if path.is_file()]
        first = {path: path.read_text(encoding="utf-8") for path in files}
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("changed", result.stdout)
        self.assertEqual(first, {path: path.read_text(encoding="utf-8") for path in files})

    def test_changed_code_is_reported_and_left_alone(self):
        changed = "class TokenHelper { Optional<String> getToken() { return Optional.empty(); } }\n"
        (self.root / MAIN / "users/TokenHelper.java").write_text(changed, encoding="utf-8")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("skipped  TokenHelper.java", result.stdout)
        self.assertEqual(self.read("users/TokenHelper.java"), changed)


if __name__ == "__main__":
    unittest.main()
