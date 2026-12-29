package {{TEST_PACKAGE}};

import static com.tngtech.archunit.library.freeze.FreezingArchRule.freeze;

import com.tngtech.archunit.base.DescribedPredicate;
import com.tngtech.archunit.core.domain.JavaClass;
import com.tngtech.archunit.core.domain.JavaClasses;
import com.tngtech.archunit.core.importer.ClassFileImporter;
import com.tngtech.archunit.core.importer.ImportOption;
import com.tngtech.archunit.core.importer.Location;
import com.tngtech.archunit.lang.ArchRule;
import com.tngtech.archunit.library.freeze.TextFileBasedViolationStore;
import com.tngtech.archunit.library.freeze.ViolationStore;
import java.io.IOException;
import java.io.Reader;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Comparator;
import java.util.List;
import java.util.Objects;
import java.util.Optional;
import java.util.Properties;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/**
 * What the rule tests share. Reading the compiled classes takes most of a rule test's time, so main() and all() each
 * read them once for the whole test run: use them in the project's own ArchUnit tests too, instead of a new
 * ClassFileImporter.
 */
final class HarnessSupport {

    static final String BASE_PACKAGE = "{{BASE_PACKAGE}}";

    /** Whether the project has modules, as apply_harness.py was told or found. If not, a package may as well be a layer. */
    static final boolean HAS_MODULES = {{HAS_MODULES}};

    private static final List<String> MODULES = List.of({{MODULES}});

    private static final Pattern PACKAGE = Pattern.compile("^\\s*package\\s+([\\w.]+)\\s*;", Pattern.MULTILINE);

    /** A class in a repository's jar: com/acme/shop-commons/1.0/shop-commons-1.0.jar!/com/acme/shop/commons/Regions.class. */
    private static final Pattern IN_A_LIBRARY =
            Pattern.compile(".*/([^/]+)/(?!target/)[^/]+/(?:[0-9a-f]{20,40}/)?\\1-[^/]+\\.jar!/.*");

    /** Built on its own, one module of a larger Maven build reads the others from the repository, like a library. */
    private static final boolean PART_OF_A_LARGER_BUILD = Stream.iterate(
                    Path.of("").toAbsolutePath().getParent(), Objects::nonNull, Path::getParent)
            .anyMatch(folder -> Files.exists(folder.resolve("pom.xml")));

    /** Leaves out a library whose package is below ours: another team fixes it. */
    private static final ImportOption OURS = location ->
            PART_OF_A_LARGER_BUILD || !IN_A_LIBRARY.matcher(location.asURI().toString()).matches();

    /** Leaves out generated classes. */
    static final DescribedPredicate<JavaClass> HANDWRITTEN = handwritten();

    /**
     * The Stop hook's run while a session has changed only production code. It reads no test classes, so it leaves every
     * record as it is: a recorded violation in a test would look fixed.
     */
    static final boolean PRODUCTION_ONLY = Boolean.getBoolean("harness.productionOnly");

    private static final boolean RECORDING = Boolean.getBoolean("archunit.freeze.store.default.allowStoreCreation");

    private static final Set<String> RECORDED_RULES = recordedRules();

    private HarnessSupport() {}

    /** The production classes, read without the tests: a rule that asks for callers or subclasses sees no test. */
    static JavaClasses main() {
        return Main.CLASSES;
    }

    /** The test classes. */
    static JavaClasses tests() {
        return All.TESTS;
    }

    /**
     * The module named to apply_harness.py that the class is in, the innermost one; or the package beside a named one; or
     * else the first package below the base.
     */
    static String moduleOf(JavaClass type) {
        String name = type.getPackageName();
        if (name.equals(BASE_PACKAGE)) {
            return "(root)";
        }
        if (!name.startsWith(BASE_PACKAGE + ".")) {
            return "(outside)";
        }
        String below = name.substring(BASE_PACKAGE.length() + 1);
        return MODULES.stream()
                .filter(module -> (below + ".").startsWith(module + "."))
                .max(Comparator.comparingInt(String::length))
                .or(() -> MODULES.stream()
                        .map(module -> module.substring(0, module.lastIndexOf('.') + 1))
                        .filter(parent -> !parent.isEmpty() && below.startsWith(parent))
                        .max(Comparator.comparingInt(String::length))
                        .map(parent -> parent + below.substring(parent.length()).replaceFirst("\\..*", "")))
                .orElseGet(() -> below.replaceFirst("\\..*", ""));
    }

    /** Production and test classes together, so a method's callers include the tests. */
    static JavaClasses all() {
        return All.CLASSES;
    }

    private static final class Main {
        static final JavaClasses CLASSES = new ClassFileImporter()
                .withImportOption(ImportOption.Predefined.DO_NOT_INCLUDE_TESTS)
                .withImportOption(OURS)
                .importPackages(BASE_PACKAGE);
    }

    private static final class All {
        static final JavaClasses CLASSES = new ClassFileImporter().withImportOption(OURS).importPackages(BASE_PACKAGE);

        static final JavaClasses TESTS = CLASSES.that(DescribedPredicate.describe("are test classes", type -> type.getSource()
                .map(source -> ImportOption.Predefined.ONLY_INCLUDE_TESTS.includes(Location.of(source.getUri())))
                .orElse(false)));
    }

    /**
     * The rule, tolerating the violations baseline.py recorded for it. ArchUnit would otherwise record a new rule's
     * violations on its first run, so a rule with no record fails on every violation until baseline.py runs.
     */
    static ArchRule frozenIfRecorded(ArchRule rule) {
        if (RECORDING || RECORDED_RULES.contains(rule.getDescription())) {
            return PRODUCTION_ONLY ? freeze(rule).persistIn(new StoredAs(rule.getDescription())) : freeze(rule);
        }
        return recordedBeforeRewording(rule.getDescription())
                .<ArchRule>map(recorded -> freeze(rule).persistIn(new StoredAs(recorded)))
                .orElse(rule);
    }

    /**
     * The store keys a rule by its whole description, so rewording a rule's reason in a harness update would orphan
     * its record and fail on every recorded violation. What the rule checks, the text before "because", still matches.
     */
    private static Optional<String> recordedBeforeRewording(String description) {
        int reason = description.indexOf(", because ");
        if (reason < 0) {
            return Optional.empty();
        }
        String checks = description.substring(0, reason + ", because ".length());
        return RECORDED_RULES.stream().filter(recorded -> recorded.startsWith(checks)).findFirst();
    }

    /** Reads and updates a rule's record under the description it was recorded with. */
    private record StoredAs(String description, ViolationStore store) implements ViolationStore {
        StoredAs(String description) {
            this(description, new TextFileBasedViolationStore());
        }

        @Override
        public void initialize(Properties properties) {
            store.initialize(properties);
        }

        @Override
        public boolean contains(ArchRule rule) {
            return store.contains(rule.as(description));
        }

        @Override
        public void save(ArchRule rule, List<String> violations) {
            if (!PRODUCTION_ONLY) {
                store.save(rule.as(description), violations);
            }
        }

        @Override
        public List<String> getViolations(ArchRule rule) {
            return store.getViolations(rule.as(description));
        }
    }

    /** The store files each rule under its description, in this properties file. */
    private static Set<String> recordedRules() {
        Path index = Path.of("src/test/resources/archunit_store/stored.rules");
        if (!Files.isRegularFile(index)) {
            return Set.of();
        }
        Properties rules = new Properties();
        try (Reader reader = Files.newBufferedReader(index)) {
            rules.load(reader);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        return rules.stringPropertyNames();
    }

    /**
     * Leaves out classes compiled from target/generated-sources or build/generated, such as OpenAPI models and MapStruct
     * mappers: the generator writes them, so its configuration is where they change. Their class files sit beside the
     * team's and @Generated isn't kept in bytecode, so they're named from the generated source files.
     */
    private static DescribedPredicate<JavaClass> handwritten() {
        Set<String> generated = Stream.of(Path.of("target/generated-sources"), Path.of("build/generated"))
                .filter(Files::isDirectory)
                .flatMap(HarnessSupport::javaFiles)
                .map(HarnessSupport::className)
                .collect(Collectors.toSet());
        return DescribedPredicate.describe("are written by hand", type -> {
            String name = type.getName();
            return !generated.contains(name.contains("$") ? name.substring(0, name.indexOf('$')) : name);
        });
    }

    private static Stream<Path> javaFiles(Path root) {
        try (Stream<Path> files = Files.walk(root)) {
            return files.filter(file -> file.toString().endsWith(".java")).toList().stream();
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    private static String className(Path source) {
        String simpleName = source.getFileName().toString().replaceFirst("\\.java$", "");
        try {
            // Only the ASCII package line matters, and Latin-1 reads a source in any encoding.
            return PACKAGE.matcher(Files.readString(source, StandardCharsets.ISO_8859_1)).results().findFirst()
                    .map(found -> found.group(1) + "." + simpleName)
                    .orElse(simpleName);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }
}
