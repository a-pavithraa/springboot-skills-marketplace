package {{TEST_PACKAGE}};

import static com.tngtech.archunit.core.domain.properties.CanBeAnnotated.Predicates.metaAnnotatedWith;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.classes;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.codeUnits;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.methods;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.noClasses;
import static com.tngtech.archunit.library.freeze.FreezingArchRule.freeze;

import com.tngtech.archunit.base.DescribedPredicate;
import com.tngtech.archunit.core.domain.JavaClass;
import com.tngtech.archunit.core.domain.JavaClasses;
import com.tngtech.archunit.core.domain.JavaCodeUnit;
import com.tngtech.archunit.core.domain.JavaConstructorCall;
import com.tngtech.archunit.core.domain.JavaFieldAccess;
import com.tngtech.archunit.core.domain.JavaMethod;
import com.tngtech.archunit.core.domain.JavaMethodCall;
import com.tngtech.archunit.core.domain.JavaModifier;
import com.tngtech.archunit.core.importer.ClassFileImporter;
import com.tngtech.archunit.core.importer.ImportOption;
import com.tngtech.archunit.lang.ArchCondition;
import com.tngtech.archunit.lang.ArchRule;
import com.tngtech.archunit.lang.ConditionEvents;
import com.tngtech.archunit.lang.SimpleConditionEvent;
import com.tngtech.archunit.library.freeze.TextFileBasedViolationStore;
import com.tngtech.archunit.library.freeze.ViolationStore;
import java.io.IOException;
import java.io.Reader;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Properties;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;

/**
 * Structure rules from the design books, checked on the compiled classes: where dependencies may point, what a type
 * may hold, how much a method takes. Each rule names its source and says how to fix the code. Like CodeRulesTests,
 * violations baseline.py recorded in src/test/resources/archunit_store are tolerated and new ones fail. The freeze and
 * generated-source helpers at the end are copies of CodeRulesTests's, since each test file stands alone in a project;
 * change both.
 */
class DesignRulesTests {

    private static final String BASE_PACKAGE = "{{BASE_PACKAGE}}";

    private static final Pattern PACKAGE = Pattern.compile("^\\s*package\\s+([\\w.]+)\\s*;", Pattern.MULTILINE);

    private static final DescribedPredicate<JavaClass> HANDWRITTEN = handwritten();

    private static final JavaClasses MAIN = new ClassFileImporter()
            .withImportOption(ImportOption.Predefined.DO_NOT_INCLUDE_TESTS)
            .importPackages(BASE_PACKAGE)
            .that(HANDWRITTEN);

    private static final boolean RECORDING = Boolean.getBoolean("archunit.freeze.store.default.allowStoreCreation");

    private static final Set<String> RECORDED_RULES = recordedRules();

    private static final String COMPONENT = "org.springframework.stereotype.Component";

    private static final String CONFIGURATION = "org.springframework.context.annotation.Configuration";

    private static final String BEAN = "org.springframework.context.annotation.Bean";

    private static final List<String> TRANSACTIONAL = List.of(
            "org.springframework.transaction.annotation.Transactional", "jakarta.transaction.Transactional");

    /** Sending through one of these inside a transaction is a dual write: the message and the commit can disagree. */
    private static final List<String> MESSAGE_SENDERS = List.of(
            "org.springframework.kafka.core.KafkaOperations",
            "org.springframework.amqp.core.AmqpTemplate",
            "org.springframework.jms.core.JmsOperations",
            "io.awspring.cloud.sqs.operations.SqsOperations",
            "io.awspring.cloud.sns.core.SnsOperations",
            "org.springframework.mail.MailSender");

    /** Threads started here run outside the executor Boot sizes, names, observes and stops on shutdown. */
    private static final DescribedPredicate<JavaMethodCall> STARTS_ITS_OWN_THREAD = DescribedPredicate.describe(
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
    private static final DescribedPredicate<JavaMethod> LISTEN_TO_THE_PROJECTS_OWN_EVENTS = DescribedPredicate.describe(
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
                    .anyMatch(DesignRulesTests::inThisProject));

    private static final int MAX_PARAMETERS = 7;

    /**
     * The domain layer, by the names projects give it, matched on the package below the base package so a base
     * package such as com.acme.gateway names no layer. Entities count as domain wherever they sit.
     */
    private static final DescribedPredicate<JavaClass> DOMAIN = DescribedPredicate.describe(
            "are domain types",
            type -> inLayer(type, "domain", "model") || type.isAnnotatedWith("jakarta.persistence.Entity"));

    private static final List<String> OUTER_LAYERS = List.of("controller", "web", "rest", "service", "application",
            "repository", "persistence", "infrastructure", "config", "client", "gateway", "adapter");

    private static final DescribedPredicate<JavaClass> OUTER = DescribedPredicate.describe(
            "are in an outer layer", type -> inLayer(type, OUTER_LAYERS.toArray(String[]::new)));

    private static final DescribedPredicate<JavaClass> INNER = DescribedPredicate.describe(
            "are in an inner layer", type -> inLayer(type, "repository", "persistence", "service", "application"));

    /** Checked on the project's own classes only: a stereotype lookup on a JDK stub class misfires. */
    private static final DescribedPredicate<JavaClass> PROJECT_BEANS = DescribedPredicate.describe(
            "are beans of this project",
            type -> inThisProject(type) && type.isMetaAnnotatedWith(COMPONENT));

    private static final DescribedPredicate<JavaClass> WEB = DescribedPredicate.describe(
            "are in the web layer", type -> inLayer(type, "controller", "web", "rest"));

    /** Delivery and infrastructure types the domain layer must not know (Clean Architecture's Dependency Rule). */
    private static final List<String> NOT_IN_THE_DOMAIN = List.of(
            "org.springframework.web..", "org.springframework.http..", "jakarta.servlet..",
            "org.springframework.security..", "org.springframework.transaction..",
            "org.springframework.scheduling..", "org.springframework.cache..", "org.springframework.jdbc..",
            "java.sql..", "javax.sql..", "io.micrometer..");

    private static final List<String> DATA_ACCESS = List.of(
            "org.springframework.jdbc.core.simple.JdbcClient", "org.springframework.jdbc.core.JdbcTemplate",
            "org.springframework.jdbc.core.namedparam.NamedParameterJdbcTemplate",
            "org.springframework.data.jdbc.core.JdbcAggregateOperations",
            "org.springframework.data.mongodb.core.MongoOperations", "jakarta.persistence.EntityManager",
            "javax.sql.DataSource");

    /**
     * One vendor's service, which belongs behind one module's adapter. The service package, not the SDK root: S3 in one
     * module and SQS in another is a sound design.
     */
    private static final List<String> VENDOR_SDK_ROOTS = List.of(
            "software.amazon.awssdk.services.", "com.amazonaws.services.", "com.google.cloud.", "com.azure.",
            "com.stripe.", "com.twilio.", "com.sendgrid.", "com.auth0.", "com.slack.api.", "org.zendesk.");

    /** Shared by every client of the vendor, so no module owns them. */
    private static final Set<String> VENDOR_SDK_COMMON = Set.of("com.azure.core", "com.azure.identity",
            "software.amazon.awssdk.services.sts", "com.google.cloud.core");

    @Test
    void beansAreInjectedNotConstructed() {
        frozenIfRecorded(classes()
                .that()
                .areNotMetaAnnotatedWith(CONFIGURATION)
                .should(notConstructSpringBeans())
                .because("a bean built with new has no proxy, so its @Transactional, @Async and @Cacheable do nothing, "
                        + "and it gets none of its own dependencies (Working Effectively with Legacy Code: "
                        + "construction is the seam). Take it as a constructor parameter")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void transactionsDontSendMessages() {
        frozenIfRecorded(methods()
                .should(notSendMessagesInsideATransaction())
                .because("a message sent inside a transaction goes out even when the transaction rolls back, and one "
                        + "sent after the commit is lost when the send fails: a dual write (Designing Data-Intensive "
                        + "Applications, ch. 11). Publish an ApplicationEvent and deliver it with "
                        + "@ApplicationModuleListener and Spring Modulith's event publication registry, which stores "
                        + "the event with the commit and retries the send, or write an outbox row in the same "
                        + "transaction. @TransactionalEventListener alone sends after the commit at most once")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void asyncListenersWaitForTheCommit() {
        frozenIfRecorded(methods()
                .that()
                .areAnnotatedWith("org.springframework.scheduling.annotation.Async")
                .and()
                .areAnnotatedWith("org.springframework.context.event.EventListener")
                .and(LISTEN_TO_THE_PROJECTS_OWN_EVENTS)
                .should()
                .beAnnotatedWith("org.springframework.transaction.event.TransactionalEventListener")
                .because("an @Async @EventListener runs before the publisher's transaction commits, so it doesn't "
                        + "find the rows yet, or acts on an event the publisher then rolls back. Use "
                        + "@ApplicationModuleListener, or @TransactionalEventListener with @Async; add "
                        + "fallbackExecution = true if the event is also published outside a transaction")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void exceptionsAreUnchecked() {
        frozenIfRecorded(classes()
                .that()
                .areAssignableTo(Exception.class)
                .should()
                .beAssignableTo(RuntimeException.class)
                .because("a checked exception forces every caller to catch or declare it, and the callers wrap or "
                        + "swallow it (Effective Java, Item 71; Clean Code, ch. 7). Extend RuntimeException and map it "
                        + "to a status in the @RestControllerAdvice")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void optionalIsAReturnType() {
        frozenIfRecorded(classes()
                .should(keepOptionalForReturnValues())
                .because("Optional is for return values. A field or parameter of that type can still be null, makes "
                        + "every caller wrap, and costs an allocation per instance (Effective Java, Item 55). Mark the "
                        + "field or parameter @Nullable instead, or overload the method")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void threadsComeFromTheExecutor() {
        frozenIfRecorded(noClasses()
                .that()
                .areNotMetaAnnotatedWith(CONFIGURATION)
                .should()
                .callMethodWhere(STARTS_ITS_OWN_THREAD)
                .orShould()
                .callConstructor(Thread.class, Runnable.class)
                .orShould()
                .callConstructor(Thread.class, Runnable.class, String.class)
                .because("a thread started here is unbounded, unnamed, outside tracing, and not stopped on shutdown "
                        + "(Effective Java, Item 80; Release It!: bulkheads). Inject the TaskExecutor Boot configures, "
                        + "or a @Bean executor built in a @Configuration class with spring.task.execution.* settings. "
                        + "A try-with-resources newVirtualThreadPerTaskExecutor() for one fan-out passes")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void parameterListsStayShort() {
        frozenIfRecorded(codeUnits()
                .should(takeAtMostMaxParameters())
                .because("a method with more than " + MAX_PARAMETERS + " parameters, or a bean with that many "
                        + "collaborators, does more than one thing (Code Complete, 7.5; Clean Code, ch. 3 and 10). "
                        + "Group the parameters into a record, or split the class by responsibility")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void beansDoMoreThanPassCallsOn() {
        frozenIfRecorded(classes()
                .that(PROJECT_BEANS)
                .should(doMoreThanPassCallsOn())
                .because("a bean whose every method only calls one method of one collaborator adds a type to learn "
                        + "and a file to read, and hides nothing (A Philosophy of Software Design, ch. 7: pass-through "
                        + "methods). Delete it and call the collaborator directly, or move into it the logic its callers "
                        + "repeat. A bean that implements an interface, adds a transaction or other annotation, or is a "
                        + "controller or entry point passes")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void domainDependsOnNothingOuter() {
        frozenIfRecorded(noClasses()
                .that(DOMAIN)
                .should()
                .dependOnClassesThat(OUTER.and(DescribedPredicate.not(DOMAIN)))
                .orShould()
                .dependOnClassesThat()
                .resideInAnyPackage(NOT_IN_THE_DOMAIN.toArray(String[]::new))
                .orShould()
                .dependOnClassesThat(PROJECT_BEANS.and(DescribedPredicate.not(DOMAIN)))
                .because("the domain is what the rest of the application depends on; when it depends back on "
                        + "controllers, services, repositories or Spring's web and data types, nothing can be changed "
                        + "or tested alone (Clean Architecture: the Dependency Rule; Domain-Driven Design, ch. 4). "
                        + "Move the logic that needs them to the service, and pass the domain type what it needs")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void innerLayersDontDependOnTheWebLayer() {
        frozenIfRecorded(noClasses()
                .that(INNER)
                .should()
                .dependOnClassesThat(WEB)
                .because("dependencies point inward: controllers call services, which call repositories, never the "
                        + "other way (Clean Architecture: the Dependency Rule). Move what the inner class needs into "
                        + "its own layer")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void webLayerDoesntTouchTheDatabase() {
        frozenIfRecorded(noClasses()
                .that(metaAnnotatedWith("org.springframework.stereotype.Controller"))
                .should()
                .dependOnClassesThat()
                .haveNameMatching(DATA_ACCESS.stream().map(Pattern::quote).collect(Collectors.joining("|")))
                .because("a controller that queries the database skips the service, so the rule and the transaction "
                        + "it belongs in live in the HTTP layer and can't be reused by a job or a listener. Call a "
                        + "service, and keep the query in a repository")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void vendorSdksLiveInOneModule() {
        frozenIfRecorded(classes()
                .should(keepEachVendorSdkInOneModule())
                .because("a vendor's types in several modules tie all of them to that vendor and copy its error "
                        + "handling (Clean Architecture: frameworks are details; Domain-Driven Design: "
                        + "anticorruption layer). Wrap the SDK in one module and expose the project's own types")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    private static ArchCondition<JavaClass> notConstructSpringBeans() {
        return new ArchCondition<>("not construct Spring beans by hand") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                boolean liteConfiguration = javaClass.getMethods().stream().anyMatch(method -> method.isAnnotatedWith(BEAN));
                if (liteConfiguration) {
                    return;
                }
                for (JavaConstructorCall call : javaClass.getConstructorCallsFromSelf()) {
                    JavaClass target = call.getTargetOwner();
                    if (!target.equals(javaClass) && target.isMetaAnnotatedWith(COMPONENT)
                            && !target.isMetaAnnotatedWith(CONFIGURATION)) {
                        events.add(SimpleConditionEvent.violated(call,
                                call.getDescription() + " builds the bean " + target.getSimpleName() + " by hand"));
                    }
                }
            }
        };
    }

    private static ArchCondition<JavaMethod> notSendMessagesInsideATransaction() {
        return new ArchCondition<>("not send a message inside a transaction") {
            @Override
            public void check(JavaMethod method, ConditionEvents events) {
                if (!transactional(method)) {
                    return;
                }
                for (JavaMethodCall call : method.getMethodCallsFromSelf()) {
                    if (MESSAGE_SENDERS.stream().anyMatch(call.getTargetOwner()::isAssignableTo)) {
                        events.add(SimpleConditionEvent.violated(call,
                                call.getDescription() + " sends a message inside a transaction"));
                    }
                }
            }
        };
    }

    private static boolean transactional(JavaMethod method) {
        return TRANSACTIONAL.stream().anyMatch(name -> method.isAnnotatedWith(name)
                || (method.getModifiers().contains(JavaModifier.PUBLIC) && method.getOwner().isAnnotatedWith(name)));
    }

    private static ArchCondition<JavaClass> keepOptionalForReturnValues() {
        return new ArchCondition<>("keep Optional for return values") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                javaClass.getFields().stream()
                        .filter(field -> field.getRawType().isEquivalentTo(Optional.class))
                        .forEach(field -> events.add(SimpleConditionEvent.violated(field,
                                field.getDescription() + " has raw type java.util.Optional")));
                for (JavaCodeUnit codeUnit : javaClass.getCodeUnits()) {
                    if (codeUnit.getModifiers().contains(JavaModifier.SYNTHETIC)
                            || codeUnit.getModifiers().contains(JavaModifier.BRIDGE)) {
                        continue;
                    }
                    if (codeUnit.getRawParameterTypes().stream().anyMatch(type -> type.isEquivalentTo(Optional.class))) {
                        events.add(SimpleConditionEvent.violated(codeUnit,
                                codeUnit.getDescription() + " takes an Optional parameter"));
                    }
                }
            }
        };
    }

    /**
     * Records' canonical constructors are the data, not a parameter list, and a @Bean method takes what it wires.
     * Constructors count only on beans, where each parameter is a collaborator.
     */
    private static ArchCondition<JavaCodeUnit> takeAtMostMaxParameters() {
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
    private static ArchCondition<JavaClass> doMoreThanPassCallsOn() {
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
                            || !read.getTarget().getRawType().isAssignableTo(target.getName())) {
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

    /** The base package or one below it; com.acme.shopping is not under com.acme.shop. */
    private static boolean inThisProject(JavaClass type) {
        String name = type.getPackageName();
        return name.equals(BASE_PACKAGE) || name.startsWith(BASE_PACKAGE + ".");
    }

    /** Whether a segment of the type's package below the base package is one of the layer names. */
    private static boolean inLayer(JavaClass type, String... layers) {
        String name = type.getPackageName();
        if (!inThisProject(type)) {
            return false;
        }
        List<String> segments = Arrays.asList(name.substring(BASE_PACKAGE.length()).split("\\."));
        return Stream.of(layers).anyMatch(segments::contains);
    }

    /** Groups classes by the first package under the base package: the module in a Modulith layout, else the layer. */
    private static ArchCondition<JavaClass> keepEachVendorSdkInOneModule() {
        Map<String, Set<String>> modulesBySdk = new TreeMap<>();
        for (JavaClass type : MAIN) {
            if (type.isMetaAnnotatedWith(CONFIGURATION)) {
                continue;
            }
            type.getDirectDependenciesFromSelf().stream()
                    .map(dependency -> dependency.getTargetClass().getPackageName())
                    .flatMap(DesignRulesTests::vendorService)
                    .distinct()
                    .forEach(sdk -> modulesBySdk.computeIfAbsent(sdk, key -> new TreeSet<>()).add(moduleOf(type)));
        }
        return new ArchCondition<>("keep each vendor SDK under one top-level package") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                if (javaClass.isMetaAnnotatedWith(CONFIGURATION)) {
                    return;
                }
                javaClass.getDirectDependenciesFromSelf().stream()
                        .map(dependency -> dependency.getTargetClass().getPackageName())
                        .flatMap(DesignRulesTests::vendorService)
                        .distinct()
                        .filter(sdk -> Objects.requireNonNull(modulesBySdk.get(sdk)).size() > 1)
                        .forEach(sdk -> events.add(SimpleConditionEvent.violated(javaClass, javaClass.getDescription()
                                + " uses " + sdk + ", which another top-level package uses too")));
            }
        };
    }

    /** The vendor's service package: the root and one more segment. */
    private static Stream<String> vendorService(String packageName) {
        return VENDOR_SDK_ROOTS.stream()
                .filter(packageName::startsWith)
                .map(root -> {
                    String rest = packageName.substring(root.length());
                    int dot = rest.indexOf('.');
                    return root + (dot < 0 ? rest : rest.substring(0, dot));
                })
                .filter(service -> !VENDOR_SDK_COMMON.contains(service));
    }

    private static String moduleOf(JavaClass type) {
        if (!inThisProject(type)) {
            return "(outside)";
        }
        String rest = type.getPackageName().substring(Math.min(type.getPackageName().length(), BASE_PACKAGE.length() + 1));
        int dot = rest.indexOf('.');
        return rest.isEmpty() ? "(root)" : dot < 0 ? rest : rest.substring(0, dot);
    }

    /**
     * Leaves out classes compiled from target/generated-sources or build/generated, such as OpenAPI models and MapStruct
     * mappers: the generator writes them, so its configuration is where they change. Their class files sit beside the
     * team's and @Generated isn't kept in bytecode, so they're named from the generated source files.
     */
    private static DescribedPredicate<JavaClass> handwritten() {
        Set<String> generated = Stream.of(Path.of("target/generated-sources"), Path.of("build/generated"))
                .filter(Files::isDirectory)
                .flatMap(DesignRulesTests::javaFiles)
                .map(DesignRulesTests::className)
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
            return PACKAGE.matcher(Files.readString(source)).results().findFirst()
                    .map(found -> found.group(1) + "." + simpleName)
                    .orElse(simpleName);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    private static ArchRule frozenIfRecorded(ArchRule rule) {
        if (RECORDING || RECORDED_RULES.contains(rule.getDescription())) {
            return freeze(rule);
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
            store.save(rule.as(description), violations);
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
}
