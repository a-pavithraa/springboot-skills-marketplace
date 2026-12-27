package {{TEST_PACKAGE}};

import static org.assertj.core.api.Assertions.assertThat;

import {{TEST_PACKAGE}}.RuleChoices.Problem;
import com.tngtech.archunit.core.domain.JavaAnnotation;
import com.tngtech.archunit.core.domain.JavaClasses;
import com.tngtech.archunit.core.domain.JavaMethod;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.MalformedInputException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.function.Predicate;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.Stream;
import javax.xml.XMLConstants;
import javax.xml.parsers.DocumentBuilderFactory;
import org.junit.jupiter.api.Test;
import org.springframework.boot.env.PropertiesPropertySourceLoader;
import org.springframework.boot.env.PropertySourceLoader;
import org.springframework.boot.env.YamlPropertySourceLoader;
import org.springframework.core.env.EnumerablePropertySource;
import org.springframework.core.env.PropertySource;
import org.springframework.core.io.FileSystemResource;
import org.springframework.util.ClassUtils;
import org.w3c.dom.Element;
import org.w3c.dom.Node;

/**
 * Shortcuts that make the tests pass while production runs without the feature: a dependency added only to the
 * test classpath, Boot 3's auto-configuration brought back, and a schema that doesn't come from the migrations.
 */
class BuildSetupTests {

    /** Boot artifacts that belong on the test classpath. */
    private static final Pattern PROFILES_ON = Pattern.compile("(?:\\s-P\\s*|--activate-profiles[ =])[\"']?([\\w.,-]+)");

    private static final Set<String> TEST_ONLY =
            Set.of("spring-boot-testcontainers", "spring-boot-docker-compose", "spring-boot-resttestclient",
                    "spring-boot-webtestclient", "spring-boot-restdocs", "spring-boot-starter-restdocs",
                    "spring-boot-test-autoconfigure");

    /**
     * HTTP client starters, with what main code uses from them. Tests often use one to call the running app; it
     * belongs in production only when main code builds a client with it.
     */
    private static final Map<String, List<String>> HTTP_CLIENTS = Map.of(
            "spring-boot-starter-restclient", List.of("RestClient.Builder", "RestTemplateBuilder", "@HttpExchange",
                    "@ImportHttpServices"),
            "spring-boot-starter-webclient", List.of("WebClient.Builder", "@HttpExchange", "@ImportHttpServices"),
            "spring-boot-starter-webflux", List.of("WebClient", "org.springframework.web.reactive", "@HttpExchange",
                    "@ImportHttpServices"));

    /** Set by the harness's Gradle script, which writes the build's declared dependencies there. */
    private static final String DECLARED = System.getProperty("harness.declaredDependencies");

    private static final String BUILD_FILE = System.getProperty("harness.buildFile", "pom.xml");

    private static final JavaClasses MAIN = HarnessSupport.main().that(HarnessSupport.HANDWRITTEN);

    private static final String SCHEDULED = "org.springframework.scheduling.annotation.Scheduled";

    private static final String SCHEDULES = "org.springframework.scheduling.annotation.Schedules";

    private static final List<String> EVENT_REGISTRIES = List.of(
            "org.springframework.modulith.events.jdbc.JdbcEventPublicationRepository",
            "org.springframework.modulith.events.jpa.JpaEventPublicationRepository",
            "org.springframework.modulith.events.mongodb.MongoDbEventPublicationRepository");

    private static final String COMPLETED_PUBLICATIONS = "org.springframework.modulith.events.CompletedEventPublications";

    /** A bean of one of these types, or a SchedulingConfigurer, replaces Boot's one-thread scheduler. */
    private static final List<String> OWN_SCHEDULERS = List.of(
            "org.springframework.scheduling.TaskScheduler", "java.util.concurrent.ScheduledExecutorService");

    private static final Path MAIN_RESOURCES = Path.of("src/main/resources");

    private static final Path TEST_RESOURCES = Path.of("src/test/resources");

    /** A config file, with its profile. */
    private static final Pattern CONFIG_FILE = Pattern.compile("application-?(.*)\\.(?:properties|ya?ml)");

    private static final Pattern DEVELOPMENT =
            Pattern.compile("(?i)(?<![a-z0-9])(?:dev(?!ops)|local|test|e2e|ci(?![a-z]))");

    /** A whole-value placeholder, with its default if it has one. */
    private static final Pattern PLACEHOLDER = Pattern.compile("^\\$\\{[^:}]+(?::(.*))?}$");

    /**
     * Set by the harness's Gradle script: one line per Test task, "<task> forkEvery=<n> maxParallelForks=<n>", then
     * each junit.jupiter.execution.parallel.* system property the task sets, as key=value.
     */
    private static final String TEST_FORKS = System.getProperty("harness.testForks");

    private static final Pattern TEST_METHOD =
            Pattern.compile("@(?:[\\w.]+\\.)?(?:Test|ParameterizedTest|RepeatedTest|TestFactory|Property)\\b");

    private static final Set<String> SERVER_DRIVERS = Set.of("org.postgresql:postgresql", "com.mysql:mysql-connector-j",
            "org.mariadb.jdbc:mariadb-java-client", "com.microsoft.sqlserver:mssql-jdbc", "com.oracle.database.jdbc:ojdbc");

    private static final Set<String> EMBEDDED_DRIVERS = Set.of("com.h2database:h2", "org.hsqldb:hsqldb",
            "org.apache.derby:derby");

    private static final Set<String> SCHEMA_FROM_HIBERNATE = Set.of("update", "create", "create-drop", "create-only");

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
    void bootAutoConfigurationIsModular() throws Exception {
        List<Problem> problems = dependencies().stream()
                .filter(dependency -> dependency.group().equals("org.springframework.boot")
                        && dependency.artifact().contains("-classic"))
                .map(dependency -> new Problem(Path.of(BUILD_FILE), dependency.artifact() + "|classic",
                        BUILD_FILE + ": " + dependency.artifact() + " brings back Boot 3's all-in-one auto-configuration and "
                                + "hides which modules the application needs. Remove it and add the starter for the feature "
                                + "that stopped working, for example spring-boot-starter-flyway"))
                .toList();
        assertThat(RuleChoices.unrecorded("BuildSetupTests.bootAutoConfigurationIsModular", problems)).isEmpty();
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

    private static List<Problem> schemaChangedOutsideMigrations() throws IOException {
        if (!hasMigrations()) {
            return List.of();
        }
        List<Problem> problems = new ArrayList<>();
        for (Config config : configs(MAIN_RESOURCES, TEST_RESOURCES)) {
            for (Setting setting : config.settings()) {
                boolean hibernate = Set.of("spring.jpa.hibernate.ddlauto", "spring.jpa.properties.hibernate.hbm2ddl.auto")
                                .contains(setting.name())
                        && setting.decides(SCHEMA_FROM_HIBERNATE::contains);
                boolean generated = setting.name().equals("spring.jpa.generateddl") && setting.decides("true"::equals);
                if (hibernate || generated) {
                    String written = setting.key() + "=" + setting.value().toLowerCase();
                    problems.add(new Problem(config.file(), written + "|schema-from-hibernate",
                            config.file() + ": " + written + " lets Hibernate change the schema, so it "
                                    + "drifts from the migrations. Write a migration, and set ddl-auto to validate or "
                                    + "none"));
                }
            }
        }
        try (Stream<Path> sources = Files.walk(Path.of("src/main/java"))) {
            sources.filter(path -> path.toString().endsWith(".java"))
                    .filter(path -> read(path).contains("flyway_schema_history"))
                    .forEach(path -> problems.add(new Problem(path, "flyway_schema_history|written",
                            path + " writes Flyway's history table, so Flyway skips migrations "
                                    + "that never ran. Let Flyway run them")));
        }
        return problems;
    }

    /**
     * Boot's scheduler has one thread, so one slow job delays the rest. With virtual threads it ignores the pool size
     * and starts a thread per run, except for fixedDelay jobs, which share one thread. Before Java 21 it has none.
     */
    @Test
    void scheduledJobsDontShareOneThread() throws IOException {
        List<Job> jobs = MAIN.stream()
                .flatMap(type -> type.getMethods().stream())
                .flatMap(BuildSetupTests::jobsOf)
                .sorted(Comparator.comparing(Job::name))
                .toList();
        boolean pooled = false;
        boolean virtual = false;
        boolean poolIgnored = false;
        for (Config config : productionConfigs()) {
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

    /** A profile's own mode wins over the base one. */
    private static boolean completedPublicationsAreDeleted() throws IOException {
        List<Boolean> base = new ArrayList<>();
        List<Boolean> profiles = new ArrayList<>();
        for (Config config : productionConfigs()) {
            for (Setting setting : config.settings()) {
                if (setting.name().equals("spring.modulith.events.completionmode")) {
                    (config.profile().isEmpty() ? base : profiles).add(setting.allows("delete"::equals));
                }
            }
        }
        return profiles.isEmpty() ? base.contains(true) : !profiles.contains(false);
    }

    private record Job(JavaMethod method, JavaAnnotation<?> scheduled) {

        String name() {
            return method.getOwner().getSimpleName() + "." + method.getName() + "()";
        }

        boolean fixedDelay() {
            return scheduled.tryGetExplicitlyDeclaredProperty("fixedDelay")
                            .filter(delay -> !delay.equals(-1L))
                            .isPresent()
                    || scheduled.tryGetExplicitlyDeclaredProperty("fixedDelayString")
                            .filter(delay -> !String.valueOf(delay).isEmpty())
                            .isPresent();
        }
    }

    /** One job per trigger: @Scheduled, each entry of @Schedules, or an annotation that carries @Scheduled. */
    private static Stream<Job> jobsOf(JavaMethod method) {
        return method.getAnnotations().stream().flatMap(annotation -> {
            String type = annotation.getRawType().getName();
            if (type.equals(SCHEDULED)) {
                return Stream.of(new Job(method, annotation));
            }
            if (type.equals(SCHEDULES)) {
                return annotation.get("value").filter(Object[].class::isInstance).stream()
                        .flatMap(entries -> Arrays.stream((Object[]) entries))
                        .filter(JavaAnnotation.class::isInstance)
                        .map(entry -> new Job(method, (JavaAnnotation<?>) entry));
            }
            Optional<? extends JavaAnnotation<?>> carried = annotation.getRawType().tryGetAnnotationOfType(SCHEDULED);
            return carried.stream().map(scheduled -> new Job(method, scheduled));
        });
    }

    private static boolean runsItsOwnScheduler() {
        return MAIN.stream().anyMatch(type ->
                type.isAssignableTo("org.springframework.scheduling.annotation.SchedulingConfigurer")
                        || type.getMethods().stream()
                                .filter(method -> method.isAnnotatedWith("org.springframework.context.annotation.Bean"))
                                .anyMatch(method -> OWN_SCHEDULERS.stream()
                                        .anyMatch(method.getRawReturnType()::isAssignableTo)));
    }

    @Test
    void testJvmsAreReused() throws Exception {
        List<String> settings = new ArrayList<>();
        if (TEST_FORKS != null) {
            for (String line : Files.readAllLines(Path.of(TEST_FORKS))) {
                Matcher every = Pattern.compile("^(\\S+) forkEvery=(\\d+)").matcher(line);
                if (every.find() && Long.parseLong(every.group(2)) > 0) {
                    settings.add(every.group(1) + ".forkEvery=" + every.group(2));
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
                for (String name : List.of("reuseForks", "forkMode")) {
                    var found = plugin.getElementsByTagName(name);
                    for (int j = 0; j < found.getLength(); j++) {
                        String value = found.item(j).getTextContent().trim();
                        if ((name.equals("reuseForks") && value.equals("false"))
                                || (name.equals("forkMode") && Set.of("always", "pertest").contains(value))) {
                            settings.add(artifact + " " + name + "=" + value);
                        }
                    }
                }
            }
        }
        List<Problem> problems = settings.stream()
                .map(setting -> new Problem(Path.of(BUILD_FILE), setting.replaceAll("=.*", "") + "|jvm-per-class",
                        BUILD_FILE + ": " + setting + " starts a new JVM for every test class, so Spring "
                                + "can't reuse a context between classes and every class starts the application and its "
                                + "containers again. Remove it. To run tests side by side, either keep one JVM and rerun "
                                + "apply_harness.py with --parallel-tests, which the harness prefers, or use several JVMs that "
                                + "are reused (forkCount=2 with reuseForks=true), each with its own contexts and containers"))
                .toList();
        assertThat(RuleChoices.unrecorded("BuildSetupTests.testJvmsAreReused", problems)).isEmpty();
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
        for (Config config : hasMigrations() ? configs(TEST_RESOURCES) : List.<Config>of()) {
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

    private static List<Problem> testsSurefireLeavesOut() throws Exception {
        if (DECLARED != null || !Files.isDirectory(Path.of("src/test/java")) || !children(pom(), "parent").stream()
                .allMatch(parent -> text(parent, "artifactId").equals("spring-boot-starter-parent"))) {
            return List.of();
        }
        boolean failsafe = false;
        Set<String> ciProfiles = profilesCiSwitchesOn();
        var plugins = pom().getElementsByTagName("plugin");
        for (int i = 0; i < plugins.getLength(); i++) {
            Element plugin = (Element) plugins.item(i);
            if (inside(plugin, "profile") && !ciProfiles.contains(text(enclosing(plugin, "profile"), "id"))) {
                continue;
            }
            boolean surefire = text(plugin, "artifactId").equals("maven-surefire-plugin");
            boolean failsafePlugin = text(plugin, "artifactId").equals("maven-failsafe-plugin");
            if ((surefire || failsafePlugin) && plugin.getElementsByTagName("include").getLength() > 0) {
                return List.of();
            }
            failsafe |= failsafePlugin && !inside(plugin, "pluginManagement");
        }
        List<Problem> problems = new ArrayList<>();
        try (Stream<Path> sources = Files.walk(Path.of("src/test/java"))) {
            for (Path source : sources.filter(path -> path.toString().endsWith(".java")).sorted().toList()) {
                String name = source.getFileName().toString().replace(".java", "");
                String code = read(source).replaceAll("/\\*[\\s\\S]*?\\*/|//.*", "");
                if (!name.matches("Test.*|.*(Test|Tests|TestCase)")
                        && !(failsafe && name.matches("IT.*|.*(IT|ITCase)"))
                        && TEST_METHOD.matcher(code).find()
                        && !code.matches("(?s).*\\b(abstract\\s+class|interface|@interface)\\s+" + name + "\\b.*")) {
                    problems.add(new Problem(source, "tests|never-run",
                            source + ": the build never runs its tests, since Surefire runs only classes named "
                                    + "*Test, *Tests, *TestCase or Test*. Rename it to " + name.replaceFirst("(IT|ITCase)$", "")
                                    + "Tests" + (failsafe ? "" : ", or run *IT classes with maven-failsafe-plugin")));
                }
            }
        }
        return problems;
    }

    /** The Maven profiles a CI file at the repository's root names after -P: what runs there isn't "never run". */
    private static Set<String> profilesCiSwitchesOn() throws IOException {
        Path root = Path.of("").toAbsolutePath();
        while (root.getParent() != null && !Files.exists(root.resolve(".git"))) {
            root = root.getParent();
        }
        List<Path> files = new ArrayList<>(List.of(root.resolve(".gitlab-ci.yml"), root.resolve("Jenkinsfile")));
        if (Files.isDirectory(root.resolve(".github/workflows"))) {
            try (Stream<Path> workflows = Files.list(root.resolve(".github/workflows"))) {
                workflows.forEach(files::add);
            }
        }
        return files.stream().filter(Files::isRegularFile)
                .flatMap(file -> PROFILES_ON.matcher(read(file)).results())
                .flatMap(names -> Stream.of(names.group(1).split(",")))
                .collect(Collectors.toSet());
    }

    private static Element enclosing(Element element, String name) {
        Element parent = (Element) element.getParentNode();
        return parent.getTagName().equals(name) ? parent : enclosing(parent, name);
    }

    private static boolean driverIn(Set<String> drivers, Dependency dependency) {
        String module = dependency.group() + ":" + dependency.artifact();
        return drivers.stream().anyMatch(module::startsWith);
    }

    private record Dependency(String group, String artifact, String scope) {}

    /** The dependencies the build declares itself; managed versions and profiles don't count. */
    private static List<Dependency> dependencies() throws Exception {
        if (DECLARED != null) {
            return Files.readAllLines(Path.of(DECLARED)).stream()
                    .filter(line -> !line.isBlank())
                    .map(line -> {
                        String[] scopeAndModule = line.split(" ", 2);
                        String[] module = scopeAndModule[1].split(":", 2);
                        String scope = scopeAndModule[0].equals("compile") ? "" : scopeAndModule[0];
                        return new Dependency(module[0], module[1], scope);
                    })
                    .toList();
        }
        Element project = pom();
        List<Dependency> dependencies = new ArrayList<>();
        for (Element list : children(project, "dependencies")) {
            for (Element dependency : children(list, "dependency")) {
                dependencies.add(new Dependency(
                        text(dependency, "groupId"), text(dependency, "artifactId"), text(dependency, "scope")));
            }
        }
        return dependencies;
    }

    private static Element pom() throws Exception {
        var factory = DocumentBuilderFactory.newInstance();
        factory.setFeature(XMLConstants.FEATURE_SECURE_PROCESSING, true);
        factory.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
        return factory.newDocumentBuilder().parse(Path.of("pom.xml").toFile()).getDocumentElement();
    }

    private static List<Element> children(Element parent, String name) {
        List<Element> found = new ArrayList<>();
        for (Node node = parent.getFirstChild(); node != null; node = node.getNextSibling()) {
            if (node instanceof Element element && element.getTagName().equals(name)) {
                found.add(element);
            }
        }
        return found;
    }

    private static boolean inside(Element element, String name) {
        return element.getParentNode() instanceof Element parent
                && (parent.getTagName().equals(name) || inside(parent, name));
    }

    private static String text(Element parent, String name) {
        return children(parent, name).stream()
                .map(element -> element.getTextContent().trim())
                .findFirst()
                .orElse("");
    }

    private static boolean onlyTestsCallOverHttp(String artifact, List<Dependency> declared) {
        boolean webClient = declared.stream().anyMatch(dependency ->
                dependency.artifact().equals("spring-boot-starter-webclient") && !dependency.scope().equals("test"));
        if (artifact.equals("spring-boot-starter-webflux") && webClient) {
            return true;
        }
        List<String> uses = HTTP_CLIENTS.get(artifact);
        if (uses == null) {
            return false;
        }
        try (Stream<Path> sources = Files.walk(Path.of("src/main/java"))) {
            return sources.filter(path -> path.toString().endsWith(".java"))
                    .map(BuildSetupTests::read)
                    .noneMatch(source -> uses.stream().anyMatch(source::contains));
        } catch (IOException e) {
            return false;
        }
    }

    private static boolean buildsFlywayItself() throws IOException {
        try (Stream<Path> sources = Files.walk(Path.of("src/main/java"))) {
            return sources.filter(path -> path.toString().endsWith(".java"))
                    .map(BuildSetupTests::read)
                    .anyMatch(source -> source.contains("Flyway.configure(") || source.contains("new Flyway("));
        }
    }

    private static boolean hasMigrations() throws IOException {
        return hasFiles(Path.of("src/main/resources/db/migration")) || hasFiles(Path.of("src/main/resources/db/changelog"));
    }

    private static boolean hasFiles(Path directory) throws IOException {
        if (!Files.isDirectory(directory)) {
            return false;
        }
        try (Stream<Path> files = Files.walk(directory)) {
            return files.anyMatch(Files::isRegularFile);
        }
    }

    /** One document of an application*.properties or .yml file, and the profile it needs, empty for every profile. */
    private record Config(Path file, String profile, List<Setting> settings) {

        /** Whether every alternative of an on-profile expression, or the one profile named, is for development or tests. */
        boolean developmentOnly() {
            return Arrays.stream(profile.replaceAll("!\\s*prod\\w*", "dev")
                            .replaceAll("!\\s*(\\([^)]*\\)|[\\w.-]+)", "")
                            .split("[|,]"))
                    .allMatch(choice -> DEVELOPMENT.matcher(choice).find());
        }
    }

    /** A setting as the file writes it, with its key's relaxed name. */
    private record Setting(String key, String value) {

        String name() {
            return key.toLowerCase().replaceAll("[-_]", "");
        }

        /** Whether the literal, or the placeholder's default, is one of these. */
        boolean decides(Predicate<String> these) {
            return decided().filter(these).isPresent();
        }

        /** Also true for a placeholder with no default: the app doesn't start until it is set, so someone chose it. */
        boolean allows(Predicate<String> these) {
            return decided().filter(these.negate()).isEmpty();
        }

        /** The literal, or the default a placeholder ends at; empty when it has none. */
        private Optional<String> decided() {
            Matcher placeholder = PLACEHOLDER.matcher(value);
            if (!placeholder.matches()) {
                return Optional.of(value.toLowerCase());
            }
            return Optional.ofNullable(placeholder.group(1)).flatMap(other -> new Setting(key, other.strip()).decided());
        }
    }

    /** The settings production may run with: in src/main, and not only for a development or test profile. */
    private static List<Config> productionConfigs() throws IOException {
        return configs(MAIN_RESOURCES).stream()
                .filter(config -> !config.developmentOnly())
                .toList();
    }

    private static List<Config> configs(Path... roots) throws IOException {
        List<Config> configs = new ArrayList<>();
        for (Path resources : roots) {
            if (!Files.isDirectory(resources)) {
                continue;
            }
            try (Stream<Path> found = Files.list(resources)) {
                for (Path file : found.filter(path -> CONFIG_FILE.matcher(path.getFileName().toString()).matches())
                        .toList()) {
                    configs.addAll(load(file));
                }
            }
        }
        return configs;
    }

    private static List<Config> load(Path file) throws IOException {
        String name = file.getFileName().toString();
        PropertySourceLoader loader =
                name.endsWith(".properties") ? new PropertiesPropertySourceLoader() : new YamlPropertySourceLoader();
        List<Config> configs = new ArrayList<>();
        for (PropertySource<?> source : loader.load(name, new FileSystemResource(file))) {
            if (source instanceof EnumerablePropertySource<?> enumerable) {
                List<Setting> settings = Arrays.stream(enumerable.getPropertyNames())
                        .map(key -> new Setting(key, String.valueOf(enumerable.getProperty(key)).strip()))
                        .toList();
                String onProfile = settings.stream()
                        .filter(setting -> setting.name().startsWith("spring.config.activate.onprofile"))
                        .map(Setting::value)
                        .collect(Collectors.joining(","));
                // A profile's file with a condition of its own needs both.
                configs.add(new Config(file, Stream.of(CONFIG_FILE.matcher(name).replaceFirst("$1"), onProfile)
                        .filter(profile -> !profile.isEmpty())
                        .collect(Collectors.joining(" & ")), settings));
            }
        }
        return configs;
    }

    private static String read(Path path) {
        try {
            try {
                return Files.readString(path);
            } catch (MalformedInputException e) {
                return Files.readString(path, StandardCharsets.ISO_8859_1);
            }
        } catch (IOException e) {
            throw new UncheckedIOException("Cannot read " + path, e);
        }
    }
}
