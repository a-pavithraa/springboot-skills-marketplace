package {{TEST_PACKAGE}};

import static org.assertj.core.api.Assertions.assertThat;

import com.tngtech.archunit.base.DescribedPredicate;
import com.tngtech.archunit.core.domain.JavaClass;
import com.tngtech.archunit.core.domain.JavaModifier;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayDeque;
import java.util.Arrays;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.IntStream;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.Isolated;
import org.springframework.asm.ClassReader;
import org.springframework.modulith.core.ApplicationModule;
import org.springframework.modulith.core.ApplicationModuleDetectionStrategy;
import org.springframework.modulith.core.ApplicationModules;
import org.springframework.modulith.core.JavaPackage;
import org.springframework.modulith.core.NamedInterface;

/**
 * Each direct subpackage of the application package is a module, or each package that MODULES names. Other modules may use only its top-level package
 * and its named interfaces; anything else is internal. Cycles between modules fail too, and so do modules that depend
 * on one their {@code allowedDependencies} leave out, OPEN modules that are more than a shared kernel, and named
 * interfaces that publish a module's layers instead of a capability.
 *
 * <p>Violations recorded in {@code src/test/resources/modulith_store} are older than the harness and tolerated. Only
 * the harness's baseline.py writes that record, once; a fixed violation drops out of it on the next run that passes.
 * Without the record, every violation fails.
 */
// Alone: while modules() has its property set, another test's ApplicationModules would take the named modules too.
@Isolated
class ModuleBoundariesTests {

    private static final String STORE_PATH = "src/test/resources/modulith_store";
    private static final Path STORE = Path.of(STORE_PATH);
    private static final int CONSTANT_CLASS = 7;
    private static final String RULE = "ModuleBoundariesTests.modulesRespectTheirBoundaries";

    // Packages under the application's, from apply_harness.py --modules. Empty: Spring Modulith finds the modules.
    private static final List<String> MODULES = List.of({{MODULES}});
    private static final List<String> NOT_MODULES = List.of({{NOT_MODULES}});

    private static final String DETECTION_STRATEGY = "spring.modulith.detection-strategy";

    @Test
    void modulesRespectTheirBoundaries() throws IOException {
        var violations = violations(modules());
        RuleChoices.Level level = RuleChoices.level(RULE);
        if ((level == RuleChoices.Level.NEW_ONLY || level == RuleChoices.Level.ADVICE)
                && Boolean.getBoolean("modulith.store.record") && Files.notExists(STORE)) {
            write(violations.keySet());
            return;
        }
        Set<String> before = Files.exists(STORE) ? Set.copyOf(Files.readAllLines(STORE)) : Set.of();
        Set<String> recorded = Set.copyOf(HarnessSupport.withCommitted(STORE, before));
        var stillPresent = recorded.stream()
                .filter(entry -> violations.keySet().stream().anyMatch(key -> Key.covers(entry, key)))
                .collect(Collectors.toSet());
        if (level == RuleChoices.Level.WARN) {
            RuleChoices.warn(RULE, violations.values());
        } else if (level == RuleChoices.Level.ERROR) {
            assertThat(violations.values()).as("module-boundary violations%s", cycleAdvice(violations.values())).isEmpty();
        } else {
            var unrecorded = violations.entrySet().stream()
                    .filter(violation -> recorded.stream().noneMatch(entry -> Key.covers(entry, violation.getKey())))
                    .map(Map.Entry::getValue)
                    .toList();
            if (level == RuleChoices.Level.ADVICE) {
                RuleChoices.warn(RULE, unrecorded);
            } else {
                assertThat(unrecorded)
                        .as("%d module-boundary violations are new (%d older ones are recorded in %s)%s",
                                unrecorded.size(), stillPresent.size(), STORE_PATH, cycleAdvice(unrecorded))
                        .isEmpty();
            }
        }
        // Last, so a run that fails leaves the record alone: undoing the change then passes again.
        if (!stillPresent.equals(before)) {
            write(stillPresent);
        }
    }

    private static ApplicationModules modules() {
        if (MODULES.isEmpty()) {
            return ApplicationModules.of({{APP_CLASS}}.class);
        }
        String before = System.setProperty(DETECTION_STRATEGY, NamedModules.class.getName());
        try {
            // A predicate of its own: Spring Modulith would return what it found for another test without the names.
            return ApplicationModules.of({{APP_CLASS}}.class, DescribedPredicate.describe("nothing", type -> false));
        } finally {
            if (before == null) {
                System.clearProperty(DETECTION_STRATEGY);
            } else {
                System.setProperty(DETECTION_STRATEGY, before);
            }
        }
    }

    /** The named modules, and each package added beside one since: it is a module too until apply_harness.py says otherwise. */
    static class NamedModules implements ApplicationModuleDetectionStrategy {

        @Override
        public Stream<JavaPackage> getModuleBasePackages(JavaPackage root) {
            MODULES.forEach(name -> below(root, name));
            return MODULES.stream().map(name -> name.substring(0, Math.max(name.lastIndexOf('.'), 0))).distinct()
                    .flatMap(parent -> below(root, parent).getDirectSubPackages().stream()
                            .filter(child -> isModule(parent.isEmpty() ? child.getLocalName() : parent + "." + child.getLocalName())));
        }

        /** Generated classes, such as an API client, have no folder there. */
        private static boolean isModule(String name) {
            return MODULES.contains(name) || !NOT_MODULES.contains(name)
                    && Files.isDirectory(Path.of("src/main/java/{{BASE_PATH}}", name.split("\\.")));
        }

        private static JavaPackage below(JavaPackage root, String name) {
            JavaPackage at = root;
            for (String part : name.isEmpty() ? new String[0] : name.split("\\.")) {
                at = at.getDirectSubPackages().stream()
                        .filter(child -> child.getLocalName().equals(part))
                        .findFirst()
                        .orElseThrow(() -> new IllegalStateException(
                                "The module %s has no classes. Rerun apply_harness.py --modules with today's modules".formatted(name)));
            }
            return at;
        }
    }

    /** Said once, since a tangled codebase has dozens of cycles. */
    private static String cycleAdvice(Collection<String> violations) {
        return violations.stream().noneMatch(violation -> violation.startsWith(CYCLE)) ? "" : BREAK_A_CYCLE;
    }

    /**
     * Spring Modulith's violations, published constructors that take internal types, and allowed dependencies nothing
     * uses, keyed by {@link Key}.
     */
    private static Map<String, String> violations(ApplicationModules modules) {
        var found = new LinkedHashMap<String, String>();
        var messages = modules.detectViolations().getMessages();
        messages.stream().filter(message -> !message.startsWith(CYCLE)).forEach(message -> found.putIfAbsent(Key.of(message), message));
        if (messages.stream().anyMatch(message -> message.startsWith(CYCLE))) {
            modules.getRootPackages().forEach(root -> found.putAll(dependenciesOnCycles(modules, root)));
        }
        internalTypesInPublicConstructors(modules).forEach(leak -> found.putIfAbsent("leak|" + leak, leak));
        unusedAllowedDependencies(modules).forEach((key, message) -> found.putIfAbsent(key, message));
        openModulesThatAreNotAKernel(modules).forEach((key, message) -> found.putIfAbsent(key, message));
        namedInterfacesThatExposeLayers(modules).forEach((key, message) -> found.putIfAbsent(key, message));
        return found;
    }

    /**
     * Each dependency on a cycle, not each cycle: ArchUnit stops at 100 of them, so in a tangled codebase one
     * dependency less would show cycles it left out before. Like Spring Modulith's own check, it takes each root
     * package by itself and leaves out open modules.
     */
    private static Map<String, String> dependenciesOnCycles(ApplicationModules modules, JavaPackage root) {
        var moduleOf = new LinkedHashMap<JavaClass, String>();
        // A root package lists only the classes directly in it.
        Stream.concat(root.stream(), modules.stream().flatMap(module -> module.getBasePackage().stream()))
                .distinct()
                .filter(type -> (type.getPackageName() + ".").startsWith(root.getName() + "."))
                .forEach(type -> modules.getModuleByType(type)
                        .filter(module -> !module.isOpen())
                        .ifPresent(module -> moduleOf.put(type, module.getIdentifier().toString())));
        var uses = new TreeMap<String, Map<String, Set<String>>>();
        moduleOf.forEach((type, from) -> type.getDirectDependenciesFromSelf().forEach(dependency -> {
            var to = moduleOf.get(dependency.getTargetClass());
            if (to != null && !to.equals(from)) {
                uses.computeIfAbsent(from, name -> new TreeMap<>()).computeIfAbsent(to, name -> new TreeSet<>())
                        .add(dependency.getDescription());
            }
        }));
        var found = new TreeMap<String, String>();
        uses.forEach((from, targets) -> targets.forEach((to, places) -> {
            var back = path(uses, to, from);
            if (!back.isEmpty()) {
                found.put("cycle|" + from + "|" + to, "%s module '%s' depends on '%s', which leads back: %s -> %s. %d uses, such as:%n  %s"
                        .formatted(CYCLE, from, to, from, String.join(" -> ", back), places.size(),
                                places.stream().limit(MAX_USES_SHOWN).collect(Collectors.joining("%n  ".formatted()))));
            }
        }));
        return found;
    }

    /** The shortest way from one module to another, both included; empty when there is none. */
    private static List<String> path(Map<String, Map<String, Set<String>>> uses, String from, String to) {
        var cameFrom = new LinkedHashMap<String, String>(Map.of(from, from));
        var queue = new ArrayDeque<String>(List.of(from));
        while (!queue.isEmpty() && !cameFrom.containsKey(to)) {
            var at = queue.remove();
            uses.getOrDefault(at, Map.of()).keySet().stream()
                    .filter(next -> cameFrom.putIfAbsent(next, at) == null)
                    .forEach(queue::add);
        }
        if (!cameFrom.containsKey(to)) {
            return List.of();
        }
        var path = new ArrayDeque<String>(List.of(to));
        while (!path.getFirst().equals(from)) {
            path.addFirst(cameFrom.get(path.getFirst()));
        }
        return List.copyOf(path);
    }

    private static final int MAX_USES_SHOWN = 5;

    private static final String CYCLE = "Cycle detected:";

    private static final String BREAK_A_CYCLE = ". To break a cycle, pick one dependency in it to remove. An event can replace a call "
            + "that needs no answer. Its listener depends on the module that declares it, so declare it in a module that "
            + "doesn't lead back to the listener's, or in the listener's own, as an interface the publisher's record "
            + "implements";

    private static final Set<String> LAYER_NAMES = Set.of("service", "services", "dto", "dtos", "model", "models",
            "domain", "repository", "repositories", "controller", "controllers", "web", "impl", "internal", "util",
            "utils", "common", "config");

    private static final int MAX_INTERFACES_OF_ONE_MODULE = 2;

    private static final int SMALLEST_MODULE_WITH_INTERNALS = 12;

    // Spring Modulith's reference says OPEN is for code moving to the recommended layout and "hints at sub-optimal
    // modularization" otherwise: it switches the internal-type check off for the whole module. The one steady use is a
    // shared kernel (Domain-Driven Design, ch. 14): value types and interfaces that depend on no other module and run
    // nothing. An OPEN module with controllers, repositories, entities, jobs, or a dependency on a closed module is a
    // feature module that has stepped out of the boundary check.
    private static Map<String, String> openModulesThatAreNotAKernel(ApplicationModules modules) {
        var found = new TreeMap<String, String>();
        for (var module : modules) {
            if (!module.isOpen()) {
                continue;
            }
            var name = module.getIdentifier().toString();
            module.getDirectDependencies(modules).stream()
                    .map(dependency -> dependency.getTargetModule())
                    .filter(target -> !target.isOpen())
                    .map(target -> target.getIdentifier().toString())
                    .distinct()
                    .forEach(target -> found.put("open|" + name + "|depends|" + target,
                            "Module '%s' is OPEN but depends on module '%s'. An open module is a shared kernel: close it and publish what others need in its top-level package or a named interface, or move the code that depends on '%s' out."
                                    .formatted(name, target, target)));
            module.getBasePackage().stream()
                    .map(ModuleBoundariesTests::kernelBreach)
                    .flatMap(Optional::stream)
                    .forEach(breach -> found.put("open|" + name + "|holds|" + breach.kind(),
                            "Module '%s' is OPEN but holds %s (%s). An open module is a shared kernel of value types and interfaces; close the module, or move %s to a feature module."
                                    .formatted(name, breach.kind(), breach.example(), breach.kind())));
        }
        return found;
    }

    private record Breach(String kind, String example) {}

    private static boolean topLevelType(JavaClass type) {
        return type.getEnclosingClass().isEmpty() && !type.getSimpleName().equals("package-info");
    }

    private static Optional<Breach> kernelBreach(JavaClass type) {
        if (type.isMetaAnnotatedWith("org.springframework.stereotype.Controller")) {
            return Optional.of(new Breach("a controller", type.getSimpleName()));
        }
        if (type.isAssignableTo("org.springframework.data.repository.Repository")
                || type.isMetaAnnotatedWith("org.springframework.stereotype.Repository")) {
            return Optional.of(new Breach("a repository", type.getSimpleName()));
        }
        if (type.isAnnotatedWith("jakarta.persistence.Entity")) {
            return Optional.of(new Breach("an entity", type.getSimpleName()));
        }
        if (type.getMethods().stream().anyMatch(method ->
                method.isMetaAnnotatedWith("org.springframework.scheduling.annotation.Scheduled"))) {
            return Optional.of(new Breach("a scheduled job", type.getSimpleName()));
        }
        return Optional.empty();
    }

    // A named interface is for selective exposure: an spi, the events, one capability. Named after a layer, it
    // publishes the module's structure, and a dependent that lists several of them has the module open in all but
    // name. A module that publishes over two thirds of its types has no internals to protect (A Philosophy of Software
    // Design, ch. 4: a deep module hides more than it shows); small modules are left alone, since a module of a few
    // records is all API by nature.
    private static Map<String, String> namedInterfacesThatExposeLayers(ApplicationModules modules) {
        var found = new TreeMap<String, String>();
        for (var module : modules) {
            var name = module.getIdentifier().toString();
            for (var namedInterface : module.getNamedInterfaces()) {
                if (!namedInterface.isUnnamed() && LAYER_NAMES.contains(namedInterface.getName().toLowerCase(Locale.ROOT))) {
                    found.put("layer-interface|" + name + "|" + namedInterface.getName(),
                            "Module '%s' publishes a named interface '%s', which names a layer, not a capability. Expose the types other modules need in the top-level package, or in one interface named for what it offers (events, spi, pricing)."
                                    .formatted(name, namedInterface.getName()));
                }
            }
            module.getBasePackage().getAnnotation(org.springframework.modulith.ApplicationModule.class)
                    .map(annotation -> annotation.allowedDependencies())
                    .stream()
                    .flatMap(Arrays::stream)
                    .filter(entry -> entry.endsWith("::*") || entry.endsWith(":: *") || entry.endsWith("**"))
                    .forEach(entry -> found.put("wildcard-allowance|" + name + "|" + entry.replaceAll("\\s", ""),
                            "Module '%s' allows '%s', every named interface of that module. List the one or two it uses, so a new interface there needs a decision here."
                                    .formatted(name, entry)));
            var perTarget = new TreeMap<String, Integer>();
            for (var allowed : module.getAllowedDependencies(modules)) {
                perTarget.merge(allowed.getTargetModule().getIdentifier().toString(), 1, Integer::sum);
            }
            perTarget.forEach((target, count) -> {
                if (count > MAX_INTERFACES_OF_ONE_MODULE) {
                    found.put("wide-allowance|" + name + "|" + target,
                            "Module '%s' depends on %d named interfaces of module '%s', which is the module's structure, not its API. Give '%s' one interface for what '%s' needs, or move the shared types to a module both may use."
                                    .formatted(name, count, target, target, name));
                }
            });
            if (module.isOpen()) {
                continue;
            }
            var all = module.getBasePackage().stream().filter(ModuleBoundariesTests::topLevelType).count();
            var published = module.getNamedInterfaces().stream()
                    .flatMap(NamedInterface::asJavaClasses)
                    .filter(ModuleBoundariesTests::topLevelType)
                    .distinct()
                    .count();
            if (all >= SMALLEST_MODULE_WITH_INTERNALS && published * 3 > all * 2) {
                found.put("shallow|" + name,
                        "Module '%s' publishes %d of its %d types, so it hides almost nothing. Keep the API in the top-level package and one or two named interfaces, and move the rest to internal packages."
                                .formatted(name, published, all));
            }
        }
        return found;
    }

    // An allowed dependency nothing uses lets a future dependency in without review: the guard hook and the integrity
    // check stop an agent widening allowedDependencies, but not using an entry that is already there.
    private static Map<String, String> unusedAllowedDependencies(ApplicationModules modules) {
        var unused = new TreeMap<String, String>();
        for (var module : modules) {
            var used = module.getDirectDependencies(modules).stream().toList();
            var named = module.getBasePackage().stream()
                    .flatMap(ModuleBoundariesTests::classesInConstantPool)
                    .collect(Collectors.toSet());
            for (var allowed : module.getAllowedDependencies(modules)) {
                var target = allowed.getTargetModule();
                var namedInterface = allowed.getTargetNamedInterface();
                if (used.stream().noneMatch(dependency -> dependency.getTargetModule().equals(target)
                                && (namedInterface == null || namedInterface.contains(dependency.getTargetType())))
                        && named.stream()
                                .flatMap(name -> target.getType(name).stream())
                                .noneMatch(type -> namedInterface == null || namedInterface.contains(type))) {
                    var entry = namedInterface == null || namedInterface.isUnnamed()
                            ? target.getIdentifier().toString()
                            : target.getIdentifier() + " :: " + namedInterface.getName();
                    unused.put("unused-allowance|" + module.getIdentifier() + "|" + entry,
                            "Module '%s' allows a dependency on '%s' that no code uses. Remove it from allowedDependencies."
                                    .formatted(module.getIdentifier(), entry));
                }
            }
        }
        return unused;
    }

    // javac copies a compile-time constant into the class that reads it, so a module whose only use of another is
    // such a constant has no dependency ArchUnit sees. javac still names the constant's class in the constant pool.
    private static Stream<String> classesInConstantPool(JavaClass type) {
        var source = type.getSource();
        if (source.isEmpty()) {
            return Stream.empty();
        }
        try (var in = source.get().getUri().toURL().openStream()) {
            var reader = new ClassReader(in);
            var buffer = new char[reader.getMaxStringLength()];
            return IntStream.range(1, reader.getItemCount())
                    .map(reader::getItem)
                    .filter(offset -> offset > 0 && reader.readByte(offset - 1) == CONSTANT_CLASS)
                    .mapToObj(offset -> reader.readUTF8(offset, buffer).replace('/', '.'))
                    .toList()
                    .stream();
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    // An empty record stays: it tells a rerun of baseline.py that the older violations were already taken.
    private static void write(Set<String> keys) throws IOException {
        Files.createDirectories(STORE.getParent());
        Files.writeString(STORE, keys.stream().sorted().map(key -> key + "\n").collect(Collectors.joining()));
    }

    // verify() lets other modules use any type a published class names in a public signature, so a public
    // constructor taking an internal bean would quietly publish that bean too. Generic and array parameters count, as
    // Optional<X>, List<X> or X[] hands X to the caller as well. A record's components are the data it returns,
    // published on purpose, so records are skipped.
    private static Set<String> internalTypesInPublicConstructors(ApplicationModules modules) {
        return modules.stream()
                .filter(module -> !module.isOpen())
                .flatMap(module -> module.getNamedInterfaces().stream()
                        .flatMap(NamedInterface::asJavaClasses)
                        .filter(published -> declaredPublished(module, published))
                        .filter(published -> !published.isRecord())
                        .flatMap(published -> published.getConstructors().stream())
                        .filter(constructor -> constructor.getModifiers().contains(JavaModifier.PUBLIC))
                        .flatMap(constructor -> constructor.getParameterTypes().stream()
                                .flatMap(type -> type.getAllInvolvedRawTypes().stream())
                                .distinct()
                                .filter(module::contains)
                                .filter(type -> !declaredPublished(module, type))
                                .map(type -> constructor.getFullName() + " takes internal " + type.getName())))
                .collect(Collectors.toCollection(TreeSet::new));
    }

    // NamedInterface.contains() already counts the types a published class names, so ask what was declared: the
    // module's root package, or an @NamedInterface on the class or its package.
    private static boolean declaredPublished(ApplicationModule module, JavaClass type) {
        var outermost = type;
        while (outermost.getEnclosingClass().isPresent()) {
            outermost = outermost.getEnclosingClass().get();
        }
        return type.getPackageName().equals(module.getBasePackage().getName())
                || outermost.isAnnotatedWith(org.springframework.modulith.NamedInterface.class)
                || type.getPackage().isAnnotatedWith(org.springframework.modulith.NamedInterface.class);
    }

    /**
     * What a violation is, without where it is: a comment added above a recorded violation must not make it new.
     * A dependency on a cycle, or one that {@code allowedDependencies} leaves out, is keyed by its two modules, so
     * another call along a recorded one passes.
     */
    static final class Key {

        private static final Pattern LOCATION = Pattern.compile(" in \\([^()]+\\.(?:java|kt):\\d+\\)");
        private static final Pattern DEPENDENCY = Pattern.compile("^Module '([^']+)' depends on module '([^']+)' via ");

        /** Releases up to 2.10 recorded a cycle as its modules, "cycle|a,b,c": it covers each dependency between them. */
        static boolean covers(String recorded, String key) {
            return recorded.equals(key) || recorded.startsWith("cycle|") && key.startsWith("cycle|")
                    && List.of(recorded.substring(6).split(",")).containsAll(List.of(key.substring(6).split("\\|")));
        }

        static String of(String message) {
            var dependency = DEPENDENCY.matcher(message);
            if (dependency.find()) {
                return "dependency|" + dependency.group(1) + "|" + dependency.group(2);
            }
            var flat = LOCATION.matcher(message).replaceAll("").replaceAll("\\s+", " ").strip();
            return (message.contains("depends on non-exposed type") ? "internal|" : "other|") + flat;
        }
    }
}
