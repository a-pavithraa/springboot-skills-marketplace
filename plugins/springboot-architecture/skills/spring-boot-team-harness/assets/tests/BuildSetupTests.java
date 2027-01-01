package {{TEST_PACKAGE}};

import static org.assertj.core.api.Assertions.assertThat;
import static {{TEST_PACKAGE}}.BuildSetupSupport.*;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import org.junit.jupiter.api.Test;
import org.springframework.util.ClassUtils;
import org.w3c.dom.Element;
import org.w3c.dom.Node;
import {{TEST_PACKAGE}}.RuleChoices.Problem;

/**
 * Shortcuts that make the tests pass while production runs without the feature: a dependency added only to the
 * test classpath, migrations that never run, and a schema that doesn't come from them.
 */
@SuppressWarnings("NullAway")
class BuildSetupTests {

    /** Not a rule a team can choose a level for: it checks the file that holds those choices. */
    @Test
    void teamChoicesAreReadable() throws IOException {
        RuleChoices.unread().forEach(rule -> RuleChoices.print(rule + " is set in harness-rules.properties, but no test here "
                + "reads it: it is misspelt, not installed, or its test was edited before choices existed"));
        assertThat(RuleChoices.mistakes()).isEmpty();
    }

    @Test
    void bootDependenciesAreNotTestOnly() throws Exception {
        List<Dependency> declared = dependencies();
        List<Problem> problems = declared.stream()
                .filter(dependency -> dependency.group().equals("org.springframework.boot")
                        && dependency.scope().equals("test")
                        && !dependency.artifact().endsWith("-test")
                        && !TEST_ONLY.contains(dependency.artifact())
                        && !onlyTestsCallOverHttp(dependency.artifact(), declared))
                .map(dependency -> new Problem(Path.of(BUILD_FILE), dependency.artifact() + "|test-only",
                        BUILD_FILE + ": " + dependency.artifact() + " is on the test classpath only, so the tests pass with it "
                                + "and the application runs without it. "
                                + (DECLARED == null ? "Remove <scope>test</scope>" : "Declare it with implementation")))
                .toList();
        assertThat(RuleChoices.unrecorded("BuildSetupTests.bootDependenciesAreNotTestOnly", problems)).isEmpty();
    }

    @Test
    void flywayMigrationsRun() throws Exception {
        // An app with more than one database often builds Flyway itself for one of them, and then it migrates.
        boolean runs = !hasFiles(Path.of("src/main/resources/db/migration")) || buildsFlywayItself()
                || dependencies().stream()
                        .anyMatch(dependency -> dependency.group().equals("org.springframework.boot")
                                && !dependency.scope().equals("test")
                                && (dependency.artifact().equals("spring-boot-starter-flyway")
                                        || dependency.artifact().equals("spring-boot-flyway")));
        List<Problem> problems = runs ? List.of() : List.of(new Problem(Path.of(BUILD_FILE), "flyway-starter|missing",
                BUILD_FILE + ": src/main/resources/db/migration has migrations, but Boot 4 runs them only with "
                        + "spring-boot-starter-flyway; flyway-core alone never migrates. Add the starter"));
        assertThat(RuleChoices.unrecorded("BuildSetupTests.flywayMigrationsRun", problems)).isEmpty();
    }

    @Test
    void schemaComesFromMigrations() throws IOException {
        assertThat(RuleChoices.unrecorded("BuildSetupTests.schemaComesFromMigrations", schemaChangedOutsideMigrations()))
                .isEmpty();
    }

    /**
     * Boot's scheduler has one thread, so one slow job delays the rest. With virtual threads it ignores the pool size
     * and starts a thread per run, except for fixedDelay jobs, which share one thread. Before Java 21 it has none.
     */
    @Test
    void scheduledJobsDontShareOneThread() throws IOException {
        List<Job> jobs = MAIN.stream()
                .flatMap(type -> type.getMethods().stream())
                .flatMap(BuildSetupSupport::jobsOf)
                .sorted(Comparator.comparing(Job::name))
                .toList();
        boolean pooled = false;
        boolean virtual = false;
        boolean poolIgnored = false;
        for (ConfigFile config : productionConfigs()) {
            boolean pooledHere = config.settings().stream()
                    .anyMatch(setting -> setting.name().equals("spring.task.scheduling.pool.size")
                            && setting.allows(size -> size.matches("\\d+") && Integer.parseInt(size) > 1));
            boolean virtualHere = Runtime.version().feature() >= 21
                    && config.settings().stream()
                            .anyMatch(setting -> setting.name().equals("spring.threads.virtual.enabled")
                                    && setting.allows("true"::equals));
            // One profile's virtual threads don't undo the pool the others use.
            poolIgnored |= virtualHere && (config.profile().isEmpty() || pooledHere);
            pooled |= pooledHere;
            virtual |= virtualHere;
        }
        List<String> fixedDelay = jobs.stream().filter(Job::fixedDelay).map(Job::name).toList();
        poolIgnored |= virtual && !pooled;
        boolean share = poolIgnored ? fixedDelay.size() > 1 : jobs.size() > 1 && !pooled;
        List<Problem> problems = !share || runsItsOwnScheduler()
                ? List.of()
                : List.of(new Problem(Path.of("src/main/java"), "@Scheduled|one-thread", poolIgnored
                        ? "with virtual threads on, Boot runs the fixedDelay jobs (" + String.join(", ", fixedDelay)
                                + ") on one thread and ignores spring.task.scheduling.pool.size, so one slow job "
                                + "delays the rest. Declare a ThreadPoolTaskScheduler bean with a thread per job, or use "
                                + "fixedRate or cron for a job whose runs may overlap"
                        : "src/main/java has " + jobs.size() + " @Scheduled jobs ("
                                + jobs.stream().map(Job::name).collect(Collectors.joining(", "))
                                + "), and Boot runs them all on one scheduler thread, so one slow job delays the rest. Set "
                                + "spring.task.scheduling.pool.size (a dev or test profile's doesn't count) to the number of "
                                + "jobs that may run at once"
                                + (fixedDelay.size() > 1 || Runtime.version().feature() < 21
                                        ? "" : ", or spring.threads.virtual.enabled=true")));
        assertThat(RuleChoices.unrecorded("BuildSetupTests.scheduledJobsDontShareOneThread", problems)).isEmpty();
    }

    /**
     * Spring Modulith's event publication registry keeps each completed publication by default (completion-mode
     * update, and archive moves it to another table), so the table only grows.
     */
    @Test
    void completedEventPublicationsAreRemoved() throws IOException {
        boolean registry = EVENT_REGISTRIES.stream()
                .anyMatch(name -> ClassUtils.isPresent(name, BuildSetupTests.class.getClassLoader()));
        boolean purged = !registry
                || completedPublicationsAreDeleted()
                || MAIN.stream()
                        .flatMap(type -> type.getMethodCallsFromSelf().stream())
                        .anyMatch(call -> call.getTargetOwner().isAssignableTo(COMPLETED_PUBLICATIONS)
                                && call.getName().startsWith("delete"));
        List<Problem> problems = purged ? List.of() : List.of(new Problem(Path.of("src/main/resources"),
                "spring.modulith.events.completion-mode|publications-kept",
                "Spring Modulith stores every event publication and keeps the completed ones, so the "
                        + "event_publication table grows with every event the app publishes. Set "
                        + "spring.modulith.events.completion-mode=delete (a dev or test profile's doesn't count), or "
                        + "delete old ones on a schedule with "
                        + "CompletedEventPublications.deletePublicationsOlderThan(...)"));
        assertThat(RuleChoices.unrecorded("BuildSetupTests.completedEventPublicationsAreRemoved", problems)).isEmpty();
    }

    /** Never recorded: a tolerated setting here would have the lock rules check the wrong one. */
    @Test
    void parallelSettingsLiveInOneFile() throws Exception {
        List<String> settings = new ArrayList<>();
        // Switching it off is left alone: the lock rules then check more than they need to, never less.
        Pattern parallel = Pattern.compile("junit\\.jupiter\\.execution\\.parallel\\.(?!enabled[\\s=]+false\\b)[\\w.-]+");
        if (TEST_FORKS != null) {
            for (String line : Files.readAllLines(Path.of(TEST_FORKS))) {
                Matcher found = parallel.matcher(line);
                while (found.find()) {
                    settings.add(line.split(" ", 2)[0] + " systemProperty " + found.group());
                }
            }
        } else if (DECLARED == null) {
            var plugins = pom().getElementsByTagName("plugin");
            for (int i = 0; i < plugins.getLength(); i++) {
                Element plugin = (Element) plugins.item(i);
                String artifact = text(plugin, "artifactId");
                if (!artifact.equals("maven-surefire-plugin") && !artifact.equals("maven-failsafe-plugin")) {
                    continue;
                }
                var elements = plugin.getElementsByTagName("*");
                for (int j = 0; j < elements.getLength(); j++) {
                    Node element = elements.item(j);
                    Matcher found = parallel.matcher(element.getNodeName() + " "
                            + (element.getChildNodes().getLength() == 1 ? element.getTextContent() : ""));
                    while (found.find()) {
                        settings.add(artifact + " " + found.group());
                    }
                }
            }
        }
        List<Problem> problems = settings.stream()
                .distinct()
                .map(setting -> new Problem(Path.of(BUILD_FILE), setting + "|parallel-setting", BUILD_FILE + ": " + setting + " wins over src/test/resources/junit-platform.properties,"
                        + " where the rules that make Spring tests take turns read whether tests run side by side, so "
                        + "they would check the wrong setting. Move it to junit-platform.properties"))
                .toList();
        assertThat(RuleChoices.unrecorded("BuildSetupTests.parallelSettingsLiveInOneFile", problems)).isEmpty();
    }

    @Test
    void testsRunOnTheProductionDatabase() throws Exception {
        List<Problem> problems = new ArrayList<>();
        List<Dependency> dependencies = dependencies();
        Optional<String> server = dependencies.stream()
                .filter(dependency -> !dependency.scope().equals("test") && driverIn(SERVER_DRIVERS, dependency))
                .map(Dependency::artifact)
                .findFirst();
        dependencies.stream()
                .filter(dependency -> dependency.scope().equals("test") && driverIn(EMBEDDED_DRIVERS, dependency))
                .filter(dependency -> server.isPresent())
                .forEach(dependency -> problems.add(new Problem(Path.of(BUILD_FILE), dependency.artifact() + "|test-database",
                        BUILD_FILE + ": the tests run on " + dependency.artifact()
                                + " while production runs " + server.get() + " with its migrations, so SQL, types, constraints "
                                + "and the schema the tests pass with are not production's. Run them on the production "
                                + "database in a container: TestcontainersConfiguration with @ServiceConnection "
                                + "(writing-springboot-tests), with the migrations on")));
        assertThat(RuleChoices.unrecorded("BuildSetupTests.testsRunOnTheProductionDatabase", problems)).isEmpty();
    }

    /** A rule of its own: a team that accepts another database in its tests hasn't accepted skipping the migrations. */
    @Test
    void testsRunTheMigrations() throws IOException {
        List<Problem> problems = new ArrayList<>();
        for (ConfigFile config : hasMigrations() ? configs(TEST_RESOURCES) : List.<ConfigFile>of()) {
            for (Setting setting : config.settings()) {
                if (Set.of("spring.flyway.enabled", "spring.liquibase.enabled").contains(setting.name())
                        && setting.decides("false"::equals)) {
                    problems.add(new Problem(config.file(), setting.key() + "|migrations-off",
                            config.file() + ": " + setting.key() + "=" + setting.value() + " runs the tests with no "
                                    + "migrations while production runs them, so the schema the tests pass with is not "
                                    + "production's. "
                                    + "Remove it and let the migrations run on the test database, in a container: "
                                    + "TestcontainersConfiguration with @ServiceConnection (writing-springboot-tests)"));
                }
            }
        }
        assertThat(RuleChoices.unrecorded("BuildSetupTests.testsRunTheMigrations", problems)).isEmpty();
    }

    /** Surefire picks test classes by file name and says nothing about the ones it leaves out. Gradle runs them all. */
    @Test
    void testsRunInTheBuild() throws Exception {
        assertThat(RuleChoices.unrecorded("BuildSetupTests.testsRunInTheBuild", testsSurefireLeavesOut())).isEmpty();
    }
}
