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
import java.util.ArrayList;
import java.util.Collection;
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
@SuppressWarnings("NullAway")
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
     * The Stop hook's run while a session has changed only production code. It reads no test classes, so it drops
     * nothing from a record: a recorded violation in a test would look fixed.
     */
    static final boolean PRODUCTION_ONLY = Boolean.getBoolean("harness.productionOnly");

    private static final boolean RECORDING = Boolean.getBoolean("archunit.freeze.store.default.allowStoreCreation");

    private static final Path ARCHUNIT_STORE = Path.of("src/test/resources/archunit_store");

    /** Each recorded rule's description and the file that holds its violations. */
    private static final Properties RECORDED_RULES = recordedRules();

    /** The records that differ from the last commit's. Empty without git. */
    private static final Set<Path> CHANGED_RECORDS =
            git("diff", "--name-only", "--relative", "--diff-filter=M", "HEAD", "--", ARCHUNIT_STORE.toString(),
                            "src/test/resources/harness_store", "src/test/resources/modulith_store")
                    .lines().map(Path::of).collect(Collectors.toSet());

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
        if (RECORDING || RECORDED_RULES.containsKey(rule.getDescription())) {
            return PRODUCTION_ONLY || CHANGED_RECORDS.contains(recordOf(rule.getDescription()))
                    ? freeze(rule).persistIn(new StoredAs(rule.getDescription()))
                    : freeze(rule);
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
        return RECORDED_RULES.stringPropertyNames().stream().filter(recorded -> recorded.startsWith(checks)).findFirst();
    }

    private static Path recordOf(String description) {
        return ARCHUNIT_STORE.resolve(RECORDED_RULES.getProperty(description, ""));
    }

    /** Reads and updates a rule's record under the description it was recorded with. */
    private static final class StoredAs implements ViolationStore {
        private final String description;

        private final ViolationStore store = new TextFileBasedViolationStore();

        private List<String> recorded = List.of();

        private boolean read;

        StoredAs(String description) {
            this.description = description;
        }

        @Override
        public void initialize(Properties properties) {
            store.initialize(properties);
        }

        @Override
        public boolean contains(ArchRule rule) {
            return store.contains(rule.as(description));
        }

        /** ArchUnit saves what it still finds. A run without the test classes only adds to the record, and drops nothing. */
        @Override
        public void save(ArchRule rule, List<String> violations) {
            if (!PRODUCTION_ONLY) {
                store.save(rule.as(description), violations);
                return;
            }
            // Not read first: ArchUnit is told to record everything again, which takes the test classes.
            if (!read) {
                return;
            }
            List<String> kept = new ArrayList<>(violations);
            recorded.forEach(kept::remove);
            kept.addAll(0, recorded);
            // A team can forbid writing to the store.
            if (!kept.equals(store.getViolations(rule.as(description)))) {
                store.save(rule.as(description), kept);
            }
        }

        @Override
        public List<String> getViolations(ArchRule rule) {
            recorded = store.getViolations(rule.as(description));
            read = true;
            List<String> known = withCommitted(recordOf(description), recorded);
            if (known.size() > recorded.size()) {
                // ArchUnit saves again when one of them is gone.
                store.save(rule.as(description), known);
            }
            return known;
        }
    }

    /**
     * A record's entries, and those that dropped out of it since the last commit: code that moves away and comes back
     * before the commit is not new. An entry drops out for good once the shorter record is committed.
     */
    static List<String> withCommitted(Path record, Collection<String> entries) {
        if (!CHANGED_RECORDS.contains(record)) {
            return new ArrayList<>(entries);
        }
        String committed = git("show", "HEAD:./" + record.toString().replace('\\', '/')).replace("\r\n", "\n");
        // ArchUnit puts a backslash before a line break inside an entry.
        List<String> known = Stream.of(committed.split("(?<!\\\\)\n"))
                .filter(entry -> !entry.isEmpty())
                .map(entry -> entry.replace("\\\n", "\n"))
                .collect(Collectors.toCollection(ArrayList::new));
        List<String> added = new ArrayList<>(entries);
        known.forEach(added::remove);
        known.addAll(added);
        return known;
    }

    private static String git(String... arguments) {
        try {
            Process git = new ProcessBuilder(Stream.concat(Stream.of("git"), Stream.of(arguments)).toList())
                    .redirectError(ProcessBuilder.Redirect.DISCARD)
                    .start();
            String output = new String(git.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
            return git.waitFor() == 0 ? output : "";
        } catch (IOException noGit) {
            return "";
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return "";
        }
    }

    /** The store files each rule under its description, in this properties file. */
    private static Properties recordedRules() {
        Path index = ARCHUNIT_STORE.resolve("stored.rules");
        Properties rules = new Properties();
        if (!Files.isRegularFile(index)) {
            return rules;
        }
        try (Reader reader = Files.newBufferedReader(index)) {
            rules.load(reader);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        return rules;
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
