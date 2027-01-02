package {{TEST_PACKAGE}};

import static {{TEST_PACKAGE}}.DesignRulesTests.*;

import com.tngtech.archunit.base.DescribedPredicate;
import com.tngtech.archunit.core.domain.Dependency;
import com.tngtech.archunit.core.domain.JavaAnnotation;
import com.tngtech.archunit.core.domain.JavaClass;
import com.tngtech.archunit.core.domain.JavaClasses;
import com.tngtech.archunit.core.domain.JavaCodeUnit;
import com.tngtech.archunit.core.domain.JavaFieldAccess;
import com.tngtech.archunit.core.domain.JavaMethod;
import com.tngtech.archunit.core.domain.JavaMethodCall;
import com.tngtech.archunit.core.domain.JavaModifier;
import com.tngtech.archunit.core.domain.properties.HasAnnotations;
import com.tngtech.archunit.lang.ArchCondition;
import com.tngtech.archunit.lang.ConditionEvents;
import com.tngtech.archunit.lang.SimpleConditionEvent;
import com.tngtech.archunit.lang.conditions.AnyDependencyCondition;
import com.tngtech.archunit.lang.conditions.ArchConditions;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/** How DesignRulesTests' rules check: the conditions, predicates and records its rules call. */
@SuppressWarnings("NullAway")
final class DesignRulesSupport {

    private DesignRulesSupport() {}

    static final JavaClasses MAIN = HarnessSupport.main().that(HarnessSupport.HANDWRITTEN);

    static final String COMPONENT = "org.springframework.stereotype.Component";

    static final String CONFIGURATION = "org.springframework.context.annotation.Configuration";

    static final String BEAN = "org.springframework.context.annotation.Bean";

    /** Threads started here run outside the executor Boot sizes, names, observes and stops on shutdown. */
    static final DescribedPredicate<JavaMethodCall> STARTS_ITS_OWN_THREAD = DescribedPredicate.describe(
            "start a thread outside Boot's executor",
            call -> {
                String owner = call.getTargetOwner().getName();
                String name = call.getName();
                return (owner.equals("java.util.concurrent.Executors") && name.startsWith("new")
                                && !name.equals("newVirtualThreadPerTaskExecutor"))
                        || (owner.equals("java.lang.Thread") && Set.of("ofPlatform", "ofVirtual", "startVirtualThread")
                                .contains(name))
                        || (owner.equals("java.util.concurrent.CompletableFuture")
                                && Set.of("supplyAsync", "runAsync").contains(name)
                                && call.getTarget().getRawParameterTypes().size() == 1)
                        || (owner.equals("java.util.concurrent.ForkJoinPool") && name.equals("commonPool"));
            });

    /** Spring's own events (context started, application ready) are never published inside a transaction. */
    static final DescribedPredicate<JavaMethod> LISTEN_TO_THE_PROJECTS_OWN_EVENTS = DescribedPredicate.describe(
            "listen to the project's own events",
            method -> Stream.concat(
                            method.getRawParameterTypes().stream(),
                            method.getAnnotations().stream()
                                    .filter(annotation -> annotation.getRawType().getName()
                                            .equals("org.springframework.context.event.EventListener"))
                                    .flatMap(annotation -> Stream.of("classes", "value")
                                            .flatMap(attribute -> annotation.get(attribute).stream()))
                                    .filter(Object[].class::isInstance)
                                    .flatMap(classes -> Arrays.stream((Object[]) classes))
                                    .filter(JavaClass.class::isInstance)
                                    .map(JavaClass.class::cast))
                    .anyMatch(DesignRulesSupport::inThisProject));

    private static final String MULTICASTER = "applicationEventMulticaster";

    private static final String SIMPLE_MULTICASTER = "org.springframework.context.event.SimpleApplicationEventMulticaster";

    /** Spring looks the bean up by this name; with an executor, it calls every plain listener on another thread. */
    static final DescribedPredicate<JavaMethod> RUN_ON_THE_MULTICASTERS_THREADS = DescribedPredicate.describe(
            "run on the event multicaster's threads", method -> Multicaster.HAS_THREADS);

    /** Worked out once, and only when a plain listener asks. Another bus beside Spring's says nothing about listeners. */
    private static final class Multicaster {
        static final boolean HAS_THREADS = MAIN.stream()
                .anyMatch(type -> isTheBean(type) && handsOver(Stream.of(type), type.getCodeUnits().stream())
                        || type.getMethods().stream().anyMatch(method -> makesTheBean(method)
                                && handsOver(made(method), Stream.of(method))));

        private static boolean isTheBean(JavaClass type) {
            return type.getAnnotations().stream()
                    .filter(annotation -> annotation.getRawType().isMetaAnnotatedWith(COMPONENT)
                            || annotation.getRawType().getName().equals(COMPONENT))
                    .anyMatch(annotation -> named(annotation.getProperties(), ""));
        }

        private static boolean makesTheBean(JavaMethod method) {
            return method.isAnnotatedWith(BEAN)
                    && named(method.getAnnotationOfType(BEAN).getProperties(), method.getName());
        }

        private static Stream<JavaClass> made(JavaMethod factory) {
            return Stream.concat(
                    Stream.of(factory.getRawReturnType()),
                    factory.getConstructorCallsFromSelf().stream().map(call -> call.getTargetOwner()));
        }

        /** Whether the multicaster gets an executor here or in its own class, and leaves the delivery to Spring. */
        private static boolean handsOver(Stream<JavaClass> multicasters, Stream<? extends JavaCodeUnit> setup) {
            List<JavaClass> own = multicasters
                    .filter(type -> type.isAssignableTo("org.springframework.context.event.ApplicationEventMulticaster"))
                    .flatMap(type -> Stream.concat(Stream.of(type), type.getAllRawSuperclasses().stream()))
                    .filter(type -> !type.getPackageName().equals("org.springframework.context.event")
                            && !type.isEquivalentTo(Object.class))
                    .distinct()
                    .toList();
            List<JavaCodeUnit> code = Stream.concat(setup, own.stream().flatMap(type -> type.getCodeUnits().stream()))
                    .<JavaCodeUnit>map(unit -> unit)
                    .distinct()
                    .toList();
            // One that overrides the delivery may keep to the thread or wait for the commit.
            return own.stream()
                            .flatMap(type -> type.getMethods().stream())
                            .noneMatch(method -> method.getName().equals("multicastEvent"))
                    && code.stream().noneMatch(Multicaster::runsInPlace)
                    && (code.stream().anyMatch(Multicaster::setsAnExecutor)
                            || own.stream()
                                    .flatMap(type -> type.getMethods().stream())
                                    .anyMatch(method -> method.getName().equals("getTaskExecutor")));
        }

        private static boolean setsAnExecutor(JavaCodeUnit unit) {
            return unit.getMethodCallsFromSelf().stream()
                    .anyMatch(call -> call.getName().equals("setTaskExecutor")
                            && call.getTargetOwner().isAssignableTo(SIMPLE_MULTICASTER));
        }

        private static boolean runsInPlace(JavaCodeUnit unit) {
            return Stream.concat(
                            unit.getRawParameterTypes().stream(),
                            unit.getConstructorCallsFromSelf().stream().map(call -> call.getTargetOwner()))
                    .anyMatch(type -> type.getName().equals("org.springframework.core.task.SyncTaskExecutor"));
        }

        private static boolean named(Map<String, Object> annotation, String unnamed) {
            List<Object> names = Stream.of("name", "value")
                    .map(annotation::get)
                    .filter(Objects::nonNull)
                    .flatMap(value -> value instanceof Object[] several ? Arrays.stream(several) : Stream.of(value))
                    .filter(name -> !name.equals(""))
                    .toList();
            return names.isEmpty() ? unnamed.equals(MULTICASTER) : names.contains(MULTICASTER);
        }
    }

    static final int MAX_PARAMETERS = 7;

    /**
     * The domain layer, by the names projects give it, matched on the package below the base package so a base
     * package such as com.acme.gateway names no layer. Entities count as domain wherever they sit.
     */
    static final DescribedPredicate<JavaClass> DOMAIN = DescribedPredicate.describe(
            "are domain types",
            type -> inLayer(type, "domain", "model") || type.isAnnotatedWith("jakarta.persistence.Entity"));

    /**
     * The domain types the rule checks. A JPA entity in an adapter's package, as in infra.persistence.entity, is the
     * adapter's own row type: the domain is elsewhere. Other domain types may still use one, so DOMAIN keeps it. A
     * bean in a domain package is a service: in a module laid out as domain and rest, that is where services live.
     */
    static final DescribedPredicate<JavaClass> CHECKED_DOMAIN = DescribedPredicate.describe(
            "are domain types", // names the rule's record, so it stays as it was
            type -> DOMAIN.test(type) && !type.isMetaAnnotatedWith(COMPONENT) && (inLayer(type, "domain")
                    || !inLayer(type, "persistence", "infrastructure", "infra", "adapter")));

    static final List<String> OUTER_LAYERS = List.of("controller", "web", "rest", "service", "application",
            "repository", "persistence", "infrastructure", "config", "client", "gateway", "adapter");

    static final DescribedPredicate<JavaClass> OUTER = DescribedPredicate.describe(
            "are in an outer layer", type -> inLayer(type, OUTER_LAYERS.toArray(String[]::new)));

    /**
     * Leaves out a class that a JPA or Hibernate annotation names: an entity can't register a listener otherwise, as in
     * @EntityListeners and @RevisionEntity. ArchUnit's own condition keeps the rule's text, which names its record.
     */
    static ArchCondition<JavaClass> dependBeyondTheMappingOn(DescribedPredicate<JavaClass> types) {
        return ((AnyDependencyCondition) ArchConditions.dependOnClassesThat(types))
                .ignoreDependency(DescribedPredicate.describe("named by the mapping", DesignRulesSupport::namedByTheMapping));
    }

    static boolean namedByTheMapping(Dependency dependency) {
        JavaClass type = dependency.getOriginClass();
        return Stream.of(Stream.of(type), type.getFields().stream(), type.getMethods().stream())
                .<HasAnnotations<?>>flatMap(elements -> elements)
                .filter(element -> dependency.getDescription()
                        .startsWith(element.getDescription() + " has annotation member of type"))
                .flatMap(element -> element.getAnnotations().stream())
                .filter(annotation -> annotation.getRawType().getPackageName()
                        .matches("(jakarta\\.persistence|org\\.hibernate)(\\..*)?"))
                .flatMap(DesignRulesSupport::values)
                .anyMatch(dependency.getTargetClass()::equals);
    }

    /** Every value of an annotation, those of the annotations in it included, as in @Converts({@Convert(..)}). */
    static Stream<Object> values(Object value) {
        return value instanceof JavaAnnotation<?> annotation
                ? annotation.getProperties().values().stream().flatMap(DesignRulesSupport::values)
                : value instanceof Object[] several ? Stream.of(several).flatMap(DesignRulesSupport::values) : Stream.of(value);
    }

    static final DescribedPredicate<JavaClass> INNER = DescribedPredicate.describe(
            "are in an inner layer", type -> inLayer(type, "repository", "persistence", "service", "application"));

    /** Checked on the project's own classes only: a stereotype lookup on a JDK stub class misfires. */
    static final DescribedPredicate<JavaClass> PROJECT_BEANS = DescribedPredicate.describe(
            "are beans of this project",
            type -> inThisProject(type) && type.isMetaAnnotatedWith(COMPONENT));

    static final DescribedPredicate<JavaClass> WEB = DescribedPredicate.describe(
            "are in the web layer", type -> inLayer(type, "controller", "web", "rest"));

    /** Delivery and infrastructure types the domain layer must not know (Clean Architecture's Dependency Rule). */
    static final List<String> NOT_IN_THE_DOMAIN = List.of(
            "org.springframework.web..", "org.springframework.http..", "jakarta.servlet..",
            "org.springframework.security..", "org.springframework.transaction..",
            "org.springframework.scheduling..", "org.springframework.cache..", "org.springframework.jdbc..",
            "java.sql..", "javax.sql..", "io.micrometer..");

    /**
     * One vendor's service, which belongs behind one module's adapter. The service package, not the SDK root: S3 in one
     * module and SQS in another is a sound design.
     */
    static final List<String> VENDOR_SDK_ROOTS = List.of(
            "software.amazon.awssdk.services.", "com.amazonaws.services.", "com.google.cloud.", "com.azure.",
            "com.stripe.", "com.twilio.", "com.sendgrid.", "com.auth0.", "com.slack.api.", "org.zendesk.");

    /** Shared by every client of the vendor, so no module owns them. */
    static final Set<String> VENDOR_SDK_COMMON = Set.of("com.azure.core", "com.azure.identity",
            "software.amazon.awssdk.services.sts", "com.google.cloud.core");

    /**
     * Records' canonical constructors are the data, not a parameter list, and a @Bean method takes what it wires.
     * Constructors count only on beans, where each parameter is a collaborator.
     */
    static ArchCondition<JavaCodeUnit> takeAtMostMaxParameters() {
        return new ArchCondition<>("take at most " + MAX_PARAMETERS + " parameters") {
            @Override
            public void check(JavaCodeUnit codeUnit, ConditionEvents events) {
                JavaClass owner = codeUnit.getOwner();
                int count = codeUnit.getRawParameterTypes().size();
                boolean exempt = codeUnit.getModifiers().contains(JavaModifier.SYNTHETIC)
                        || codeUnit.getModifiers().contains(JavaModifier.BRIDGE)
                        || codeUnit.isAnnotatedWith(BEAN)
                        || owner.isRecord()
                        || owner.isAnnotatedWith("jakarta.persistence.Entity")
                        || owner.isAnnotatedWith("org.springframework.boot.context.properties.ConfigurationProperties")
                        || (codeUnit.isConstructor() && !owner.isMetaAnnotatedWith(COMPONENT));
                if (!exempt && count > MAX_PARAMETERS) {
                    events.add(SimpleConditionEvent.violated(codeUnit, codeUnit.getDescription() + " takes " + count
                            + (codeUnit.isConstructor() ? " collaborators" : " parameters")));
                }
            }
        };
    }

    /**
     * Each public method reads one field of the bean, calls one method on it and nothing else. An interface it implements
     * or an annotation beyond its stereotype is a reason to exist (a seam, a transaction, an entry point), so those pass.
     */
    static ArchCondition<JavaClass> doMoreThanPassCallsOn() {
        return new ArchCondition<>("do more than pass calls on") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                boolean annotated = javaClass.getAnnotations().stream()
                        .map(annotation -> annotation.getRawType())
                        .anyMatch(type -> !type.getName().equals(COMPONENT) && !type.isMetaAnnotatedWith(COMPONENT));
                if (javaClass.isInterface() || !javaClass.getRawInterfaces().isEmpty() || annotated
                        || javaClass.isMetaAnnotatedWith("org.springframework.stereotype.Controller")
                        || javaClass.isMetaAnnotatedWith(CONFIGURATION)
                        || javaClass.getMethods().stream().anyMatch(method -> !method.getAnnotations().isEmpty())) {
                    return;
                }
                List<JavaMethod> methods = javaClass.getMethods().stream()
                        .filter(method -> method.getModifiers().contains(JavaModifier.PUBLIC))
                        .filter(method -> !method.getModifiers().contains(JavaModifier.STATIC)
                                && !method.getModifiers().contains(JavaModifier.SYNTHETIC)
                                && !method.getModifiers().contains(JavaModifier.BRIDGE))
                        .toList();
                Set<String> delegates = new TreeSet<>();
                for (JavaMethod method : methods) {
                    Set<JavaMethodCall> calls = method.getMethodCallsFromSelf();
                    Set<JavaFieldAccess> reads = method.getFieldAccesses();
                    if (calls.size() != 1 || reads.size() != 1 || !method.getConstructorCallsFromSelf().isEmpty()) {
                        return;
                    }
                    JavaFieldAccess read = reads.iterator().next();
                    JavaClass target = calls.iterator().next().getTargetOwner();
                    if (!read.getTargetOwner().equals(javaClass)
                            || !read.getTarget().getRawType().isAssignableTo(target.getName())
                            || isTheModulesWayIn(javaClass, target)) {
                        return;
                    }
                    delegates.add(read.getTarget().getName());
                }
                if (delegates.size() == 1) {
                    events.add(SimpleConditionEvent.violated(javaClass, javaClass.getDescription()
                            + " passes every call on to its field " + delegates.iterator().next() + ": "
                            + methods.stream().map(JavaMethod::getName).sorted().collect(Collectors.joining(", "))));
                }
            }
        };
    }

    /** Whether the bean sits at the root of its module and the collaborator below it, where other modules can't call it. */
    static boolean isTheModulesWayIn(JavaClass bean, JavaClass collaborator) {
        String module = bean.getPackageName();
        return module.equals(BASE_PACKAGE + "." + HarnessSupport.moduleOf(bean))
                && collaborator.getPackageName().startsWith(module + ".");
    }

    /** The base package or one below it; com.acme.shopping is not under com.acme.shop. */
    static boolean inThisProject(JavaClass type) {
        String name = type.getPackageName();
        return name.equals(BASE_PACKAGE) || name.startsWith(BASE_PACKAGE + ".");
    }

    /** Whether a segment of the type's package below the base package is one of the layer names. */
    static boolean inLayer(JavaClass type, String... layers) {
        String name = type.getPackageName();
        if (!inThisProject(type)) {
            return false;
        }
        List<String> segments = Arrays.asList(name.substring(BASE_PACKAGE.length()).split("\\."));
        return Stream.of(layers).anyMatch(segments::contains);
    }

    /** Groups classes by module, or by the first package under the base package where nothing declares modules: the layer. */
    static ArchCondition<JavaClass> keepEachVendorSdkInOneModule() {
        Map<String, Set<String>> modulesBySdk = new TreeMap<>();
        for (JavaClass type : MAIN) {
            if (type.isMetaAnnotatedWith(CONFIGURATION)) {
                continue;
            }
            type.getDirectDependenciesFromSelf().stream()
                    .map(dependency -> dependency.getTargetClass().getPackageName())
                    .flatMap(DesignRulesSupport::vendorService)
                    .distinct()
                    .forEach(sdk -> modulesBySdk.computeIfAbsent(sdk, key -> new TreeSet<>()).add(HarnessSupport.moduleOf(type)));
        }
        return new ArchCondition<>("keep each vendor SDK under one top-level package") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                if (javaClass.isMetaAnnotatedWith(CONFIGURATION)) {
                    return;
                }
                javaClass.getDirectDependenciesFromSelf().stream()
                        .map(dependency -> dependency.getTargetClass().getPackageName())
                        .flatMap(DesignRulesSupport::vendorService)
                        .distinct()
                        .filter(sdk -> Objects.requireNonNull(modulesBySdk.get(sdk)).size() > 1)
                        .forEach(sdk -> events.add(SimpleConditionEvent.violated(javaClass, javaClass.getDescription()
                                + " uses " + sdk + ", which another top-level package uses too")));
            }
        };
    }

    /** The vendor's service package: the root and one more segment. */
    static Stream<String> vendorService(String packageName) {
        return VENDOR_SDK_ROOTS.stream()
                .filter(packageName::startsWith)
                .map(root -> {
                    String rest = packageName.substring(root.length());
                    int dot = rest.indexOf('.');
                    return root + (dot < 0 ? rest : rest.substring(0, dot));
                })
                .filter(service -> !VENDOR_SDK_COMMON.contains(service));
    }
}
