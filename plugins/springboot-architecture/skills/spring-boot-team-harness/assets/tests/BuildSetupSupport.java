package {{TEST_PACKAGE}};

import static {{TEST_PACKAGE}}.BuildSetupTests.*;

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
import org.springframework.boot.env.PropertiesPropertySourceLoader;
import org.springframework.boot.env.PropertySourceLoader;
import org.springframework.boot.env.YamlPropertySourceLoader;
import org.springframework.core.env.EnumerablePropertySource;
import org.springframework.core.env.PropertySource;
import org.springframework.core.io.FileSystemResource;
import org.w3c.dom.Element;
import org.w3c.dom.Node;
import {{TEST_PACKAGE}}.RuleChoices.Problem;

/** How BuildSetupTests' rules check: the conditions, predicates and records its rules call. */
@SuppressWarnings("NullAway")
final class BuildSetupSupport {

    private BuildSetupSupport() {}

    /** Boot artifacts that belong on the test classpath. */
    static final Pattern PROFILES_ON = Pattern.compile("(?:\\s-P\\s*|--activate-profiles[ =])[\"']?([\\w.,-]+)");

    static final Set<String> TEST_ONLY =
            Set.of("spring-boot-testcontainers", "spring-boot-docker-compose", "spring-boot-resttestclient",
                    "spring-boot-webtestclient", "spring-boot-restdocs", "spring-boot-starter-restdocs",
                    "spring-boot-test-autoconfigure");

    /**
     * HTTP client starters, with what main code uses from them. Tests often use one to call the running app; it
     * belongs in production only when main code builds a client with it.
     */
    static final Map<String, List<String>> HTTP_CLIENTS = Map.of(
            "spring-boot-starter-restclient", List.of("RestClient.Builder", "RestTemplateBuilder", "@HttpExchange",
                    "@ImportHttpServices"),
            "spring-boot-starter-webclient", List.of("WebClient.Builder", "@HttpExchange", "@ImportHttpServices"),
            "spring-boot-starter-webflux", List.of("WebClient", "org.springframework.web.reactive"));

    /** Set by the harness's Gradle script, which writes the build's declared dependencies there. */
    static final String DECLARED = System.getProperty("harness.declaredDependencies");

    static final String BUILD_FILE = System.getProperty("harness.buildFile", "pom.xml");

    static final JavaClasses MAIN = HarnessSupport.main().that(HarnessSupport.HANDWRITTEN);

    static final String SCHEDULED = "org.springframework.scheduling.annotation.Scheduled";

    static final String SCHEDULES = "org.springframework.scheduling.annotation.Schedules";

    static final List<String> EVENT_REGISTRIES = List.of(
            "org.springframework.modulith.events.jdbc.JdbcEventPublicationRepository",
            "org.springframework.modulith.events.jpa.JpaEventPublicationRepository",
            "org.springframework.modulith.events.mongodb.MongoDbEventPublicationRepository");

    static final String COMPLETED_PUBLICATIONS = "org.springframework.modulith.events.CompletedEventPublications";

    /** A bean of one of these types, or a SchedulingConfigurer, replaces Boot's one-thread scheduler. */
    static final List<String> OWN_SCHEDULERS = List.of(
            "org.springframework.scheduling.TaskScheduler", "java.util.concurrent.ScheduledExecutorService");

    static final Path MAIN_RESOURCES = Path.of("src/main/resources");

    static final Path TEST_RESOURCES = Path.of("src/test/resources");

    /** A config file, with its profile. */
    static final Pattern CONFIG_FILE = Pattern.compile("application-?(.*)\\.(?:properties|ya?ml)");

    static final Pattern DEVELOPMENT =
            Pattern.compile("(?i)(?<![a-z0-9])(?:dev(?!ops)|local|test|e2e|ci(?![a-z]))");

    /** A whole-value placeholder, with its default if it has one. */
    static final Pattern PLACEHOLDER = Pattern.compile("^\\$\\{[^:}]+(?::(.*))?}$");

    /**
     * Set by the harness's Gradle script: one line per Test task, "<task>", then each
     * junit.jupiter.execution.parallel.* system property the task sets, as key=value.
     */
    static final String TEST_FORKS = System.getProperty("harness.testForks");

    static final Pattern TEST_METHOD =
            Pattern.compile("@(?:[\\w.]+\\.)?(?:Test|ParameterizedTest|RepeatedTest|TestFactory|Property)\\b");

    static final Set<String> SERVER_DRIVERS = Set.of("org.postgresql:postgresql", "com.mysql:mysql-connector-j",
            "org.mariadb.jdbc:mariadb-java-client", "com.microsoft.sqlserver:mssql-jdbc", "com.oracle.database.jdbc:ojdbc");

    static final Set<String> EMBEDDED_DRIVERS = Set.of("com.h2database:h2", "org.hsqldb:hsqldb",
            "org.apache.derby:derby");

    static final Set<String> SCHEMA_FROM_HIBERNATE = Set.of("update", "create", "create-drop", "create-only");

    static List<Problem> schemaChangedOutsideMigrations() throws IOException {
        if (!hasMigrations()) {
            return List.of();
        }
        List<Problem> problems = new ArrayList<>();
        for (ConfigFile config : configs(MAIN_RESOURCES, TEST_RESOURCES)) {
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

    /** A profile's own mode wins over the base one. */
    static boolean completedPublicationsAreDeleted() throws IOException {
        List<Boolean> base = new ArrayList<>();
        List<Boolean> profiles = new ArrayList<>();
        for (ConfigFile config : productionConfigs()) {
            for (Setting setting : config.settings()) {
                if (setting.name().equals("spring.modulith.events.completionmode")) {
                    (config.profile().isEmpty() ? base : profiles).add(setting.allows("delete"::equals));
                }
            }
        }
        return profiles.isEmpty() ? base.contains(true) : !profiles.contains(false);
    }

    record Job(JavaMethod method, JavaAnnotation<?> scheduled) {

        /** As ArchUnit writes it, which the Stop hook matches with the files a session changed. */
        String name() {
            return "<" + method.getFullName() + ">";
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
    static Stream<Job> jobsOf(JavaMethod method) {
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

    static boolean runsItsOwnScheduler() {
        return MAIN.stream().anyMatch(type ->
                type.isAssignableTo("org.springframework.scheduling.annotation.SchedulingConfigurer")
                        || type.getMethods().stream()
                                .filter(method -> method.isAnnotatedWith("org.springframework.context.annotation.Bean"))
                                .anyMatch(method -> OWN_SCHEDULERS.stream()
                                        .anyMatch(method.getRawReturnType()::isAssignableTo)));
    }

    static List<Problem> testsSurefireLeavesOut() throws Exception {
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
    static Set<String> profilesCiSwitchesOn() throws IOException {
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

    static Element enclosing(Element element, String name) {
        Element parent = (Element) element.getParentNode();
        return parent.getTagName().equals(name) ? parent : enclosing(parent, name);
    }

    static boolean driverIn(Set<String> drivers, Dependency dependency) {
        String module = dependency.group() + ":" + dependency.artifact();
        return drivers.stream().anyMatch(module::startsWith);
    }

    record Dependency(String group, String artifact, String scope) {}

    /** The dependencies the build declares itself; managed versions and profiles don't count. */
    static List<Dependency> dependencies() throws Exception {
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

    static Element pom() throws Exception {
        var factory = DocumentBuilderFactory.newInstance();
        factory.setFeature(XMLConstants.FEATURE_SECURE_PROCESSING, true);
        factory.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
        return factory.newDocumentBuilder().parse(Path.of("pom.xml").toFile()).getDocumentElement();
    }

    static List<Element> children(Element parent, String name) {
        List<Element> found = new ArrayList<>();
        for (Node node = parent.getFirstChild(); node != null; node = node.getNextSibling()) {
            if (node instanceof Element element && element.getTagName().equals(name)) {
                found.add(element);
            }
        }
        return found;
    }

    static boolean inside(Element element, String name) {
        return element.getParentNode() instanceof Element parent
                && (parent.getTagName().equals(name) || inside(parent, name));
    }

    static String text(Element parent, String name) {
        return children(parent, name).stream()
                .map(element -> element.getTextContent().trim())
                .findFirst()
                .orElse("");
    }

    static boolean onlyTestsCallOverHttp(String artifact, List<Dependency> declared) {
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
                    .map(BuildSetupSupport::read)
                    .noneMatch(source -> uses.stream().anyMatch(source::contains));
        } catch (IOException e) {
            return false;
        }
    }

    static boolean buildsFlywayItself() throws IOException {
        try (Stream<Path> sources = Files.walk(Path.of("src/main/java"))) {
            return sources.filter(path -> path.toString().endsWith(".java"))
                    .map(BuildSetupSupport::read)
                    .anyMatch(source -> source.contains("Flyway.configure(") || source.contains("new Flyway("));
        }
    }

    static boolean hasMigrations() throws IOException {
        return hasFiles(Path.of("src/main/resources/db/migration")) || hasFiles(Path.of("src/main/resources/db/changelog"));
    }

    static boolean hasFiles(Path directory) throws IOException {
        if (!Files.isDirectory(directory)) {
            return false;
        }
        try (Stream<Path> files = Files.walk(directory)) {
            return files.anyMatch(Files::isRegularFile);
        }
    }

    /** One document of an application*.properties or .yml file, and the profile it needs, empty for every profile. */
    record ConfigFile(Path file, String profile, List<Setting> settings) {

        /** Whether every alternative of an on-profile expression, or the one profile named, is for development or tests. */
        boolean developmentOnly() {
            return Arrays.stream(profile.replaceAll("!\\s*prod\\w*", "dev")
                            .replaceAll("!\\s*(\\([^)]*\\)|[\\w.-]+)", "")
                            .split("[|,]"))
                    .allMatch(choice -> DEVELOPMENT.matcher(choice).find());
        }
    }

    /** A setting as the file writes it, with its key's relaxed name. */
    record Setting(String key, String value) {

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
    static List<ConfigFile> productionConfigs() throws IOException {
        return configs(MAIN_RESOURCES).stream()
                .filter(config -> !config.developmentOnly())
                .toList();
    }

    static List<ConfigFile> configs(Path... roots) throws IOException {
        List<ConfigFile> configs = new ArrayList<>();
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

    static List<ConfigFile> load(Path file) throws IOException {
        String name = file.getFileName().toString();
        PropertySourceLoader loader =
                name.endsWith(".properties") ? new PropertiesPropertySourceLoader() : new YamlPropertySourceLoader();
        List<ConfigFile> configs = new ArrayList<>();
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
                configs.add(new ConfigFile(file, Stream.of(CONFIG_FILE.matcher(name).replaceFirst("$1"), onProfile)
                        .filter(profile -> !profile.isEmpty())
                        .collect(Collectors.joining(" & ")), settings));
            }
        }
        return configs;
    }

    static String read(Path path) {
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
