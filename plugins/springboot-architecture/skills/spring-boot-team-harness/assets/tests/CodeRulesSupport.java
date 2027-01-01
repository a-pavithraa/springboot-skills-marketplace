package {{TEST_PACKAGE}};

import static org.junit.jupiter.api.Assumptions.assumeFalse;
import static {{TEST_PACKAGE}}.CodeRulesTests.*;
import static {{TEST_PACKAGE}}.RuleChoices.chosen;

import com.tngtech.archunit.base.DescribedPredicate;
import com.tngtech.archunit.core.domain.JavaAccess;
import com.tngtech.archunit.core.domain.JavaAnnotation;
import com.tngtech.archunit.core.domain.JavaCall;
import com.tngtech.archunit.core.domain.JavaClass;
import com.tngtech.archunit.core.domain.JavaClasses;
import com.tngtech.archunit.core.domain.JavaCodeUnit;
import com.tngtech.archunit.core.domain.JavaCodeUnitAccess;
import com.tngtech.archunit.core.domain.JavaConstructor;
import com.tngtech.archunit.core.domain.JavaEnumConstant;
import com.tngtech.archunit.core.domain.JavaField;
import com.tngtech.archunit.core.domain.JavaFieldAccess;
import com.tngtech.archunit.core.domain.JavaMember;
import com.tngtech.archunit.core.domain.JavaMethod;
import com.tngtech.archunit.core.domain.JavaMethodCall;
import com.tngtech.archunit.core.domain.JavaMethodReference;
import com.tngtech.archunit.core.domain.JavaModifier;
import com.tngtech.archunit.core.domain.JavaParameter;
import com.tngtech.archunit.core.domain.JavaParameterizedType;
import com.tngtech.archunit.core.domain.JavaType;
import com.tngtech.archunit.core.domain.properties.HasAnnotations;
import com.tngtech.archunit.lang.ArchCondition;
import com.tngtech.archunit.lang.ConditionEvents;
import com.tngtech.archunit.lang.SimpleConditionEvent;
import java.io.IOException;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.io.UncheckedIOException;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Properties;
import java.util.Queue;
import java.util.Set;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Predicate;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/** How CodeRulesTests' rules check: the conditions, predicates and records its rules call. */
@SuppressWarnings("NullAway")
final class CodeRulesSupport {

    private CodeRulesSupport() {}

    static final JavaClasses MAIN = HarnessSupport.main().that(HarnessSupport.HANDWRITTEN);

    /** Read when the first rule asks for them: the test classes take most of the memory the rules need. */
    static final class Tests {
        static final JavaClasses CLASSES = HarnessSupport.tests().that(HarnessSupport.HANDWRITTEN);
    }

    /** junit-platform.properties turns on parallel execution: --parallel-tests, or the team's own setting. */
    static final boolean PARALLEL = parallelExecution();

    static final String RESOURCE_LOCK = "org.junit.jupiter.api.parallel.ResourceLock";

    static final String ISOLATED = "org.junit.jupiter.api.parallel.Isolated";

    /** Calls that change what every test in the JVM sees, and the JUnit resource (Resources.*) that guards each. */
    static final Map<String, String> GLOBAL_STATE = Map.of(
            "java.lang.System.setProperty", "SYSTEM_PROPERTIES",
            "java.lang.System.clearProperty", "SYSTEM_PROPERTIES",
            "java.lang.System.setProperties", "SYSTEM_PROPERTIES",
            "java.util.Locale.setDefault", "LOCALE",
            "java.util.TimeZone.setDefault", "TIME_ZONE",
            "java.lang.System.setOut", "",
            "java.lang.System.setErr", "");

    /** The value of each Resources constant, which is what ArchUnit reads from @ResourceLock. */
    static final Map<String, String> RESOURCES = Map.of(
            "SYSTEM_PROPERTIES", "java.lang.System.properties",
            "LOCALE", "java.util.Locale",
            "TIME_ZONE", "java.util.TimeZone");

    /** Spring applies these through a proxy, so a call from the same class skips them. */
    static final List<String> APPLIED_BY_PROXY = List.of(
            "org.springframework.transaction.annotation.Transactional",
            "jakarta.transaction.Transactional",
            "org.springframework.scheduling.annotation.Async",
            "org.springframework.cache.annotation.Cacheable",
            "org.springframework.cache.annotation.CacheEvict",
            "org.springframework.cache.annotation.CachePut",
            "org.springframework.security.access.prepost.PreAuthorize",
            "org.springframework.security.access.prepost.PostAuthorize",
            "org.springframework.resilience.annotation.Retryable",
            "org.springframework.resilience.annotation.ConcurrencyLimit",
            "org.springframework.retry.annotation.Retryable");

    /**
     * Each annotation that does nothing until something switches it on: the @Enable annotation, its bean post
     * processor registered by hand, or an auto-configuration that enables it when its class is on the classpath.
     */
    record Switch(String annotation, String enabler, String postProcessor, List<String> autoConfigurations) {}

    static final List<Switch> RESILIENCE = List.of(
            new Switch("org.springframework.resilience.annotation.Retryable",
                    "org.springframework.resilience.annotation.EnableResilientMethods",
                    "org.springframework.resilience.annotation.RetryAnnotationBeanPostProcessor", List.of()),
            new Switch("org.springframework.resilience.annotation.ConcurrencyLimit",
                    "org.springframework.resilience.annotation.EnableResilientMethods",
                    "org.springframework.resilience.annotation.ConcurrencyLimitBeanPostProcessor", List.of()));

    static final List<Switch> ASYNC_AND_SCHEDULING = List.of(
            new Switch("org.springframework.scheduling.annotation.Async",
                    "org.springframework.scheduling.annotation.EnableAsync",
                    "org.springframework.scheduling.annotation.AsyncAnnotationBeanPostProcessor",
                    List.of("org.springframework.modulith.events.config.EventPublicationAutoConfiguration")),
            new Switch("org.springframework.scheduling.annotation.Scheduled",
                    "org.springframework.scheduling.annotation.EnableScheduling",
                    "org.springframework.scheduling.annotation.ScheduledAnnotationBeanPostProcessor", List.of()));

    static final int MOST_TRANSACTIONS_NAMED = 10;

    static final Map<Switch, Boolean> SWITCHED_ON = new ConcurrentHashMap<>();

    /** Calls on these talk to another system over the network. */
    static final List<String> REMOTE_CLIENT_PACKAGES = List.of(
            "org.springframework.web.client", "org.springframework.web.reactive.function.client", "java.net.http");

    /**
     * Calls on types in those packages that send nothing, reading an answer that is already here included. The JDK's
     * client can wait in more places than send: closing it waits for running requests, and a WebSocket's builder connects.
     */
    static final Pattern SENDS_NOTHING = Pattern.compile(
            "java\\.net\\.http\\.(HttpRequest.*|HttpClient\\$Builder\\..*|HttpClient\\.new\\w+|HttpResponse.*|HttpHeaders.*)"
                    + "|(?!java\\.net\\.http\\.).*(Builder\\.\\w+|\\.(builder|create|mutate))");

    /** Calls on other libraries' clients that wait for an answer: the client, and the names of its methods. */
    static final Map<String, Pattern> WAITING_CLIENTS = Map.of(
            "okhttp3.Call", Pattern.compile("execute"),
            "org.springframework.mail.MailSender", Pattern.compile("send"),
            "jakarta.mail.Transport", Pattern.compile("connect|send|sendMessage"),
            "org.springframework.ai.model.Model", Pattern.compile("call|embed\\w*"),
            "org.springframework.ai.chat.client.ChatClient$CallResponseSpec", Pattern.compile(".*"));

    /** Hand a message to a broker or a WebSocket: JMS, Kafka, RabbitMQ, SQS, SNS, Spring Cloud Stream and STOMP. */
    static final List<String> MESSAGE_SENDERS = List.of(
            "org.springframework.jms.core.JmsOperations",
            "org.springframework.jms.core.JmsClient$OperationSpec",
            "org.springframework.kafka.core.KafkaOperations",
            "org.springframework.amqp.core.AmqpTemplate",
            "org.springframework.amqp.core.AsyncAmqpTemplate",
            "org.springframework.jms.core.JmsMessageOperations",
            "org.springframework.amqp.rabbit.core.RabbitMessageOperations",
            "org.springframework.messaging.simp.SimpMessageSendingOperations",
            "org.springframework.cloud.stream.function.StreamOperations",
            "io.awspring.cloud.sqs.operations.MessagingOperations",
            "io.awspring.cloud.sqs.operations.AsyncMessagingOperations",
            "io.awspring.cloud.sns.core.SnsOperations",
            "jakarta.jms.MessageProducer",
            "jakarta.jms.JMSProducer",
            "org.apache.kafka.clients.producer.Producer");

    static final Pattern SENDS_A_MESSAGE = Pattern.compile("send(Default|Async|Many|ManyAsync|Notification)?"
            + "|\\w*[cC]onvertAndSend(ToUser)?|\\w*[sS]endAndReceive\\w*");

    /** Methods of this project that make a remote call, directly or through other methods of this project. */
    static final Set<JavaMethod> REMOTE_CALLERS = remoteCallers();

    /**
     * Spring Data repositories, @Repository classes, and this project's interfaces that one of them implements, so a
     * hand-written repository interface with a JDBC or JPA implementation counts too.
     */
    static final DescribedPredicate<JavaClass> REPOSITORIES = DescribedPredicate.describe(
            "are repositories",
            type -> repository(type) || (type.isInterface() && type.getPackageName().startsWith(BASE_PACKAGE)
                    && type.getAllSubclasses().stream().anyMatch(CodeRulesSupport::repository)));

    static final Set<String> DATABASE_CLIENTS = Set.of("org.springframework.jdbc.core.simple.JdbcClient",
            "org.springframework.jdbc.core.JdbcTemplate", "org.springframework.jdbc.core.namedparam.NamedParameterJdbcTemplate",
            "org.springframework.data.jdbc.core.JdbcAggregateOperations",
            "org.springframework.data.mongodb.core.MongoOperations", "jakarta.persistence.EntityManager",
            "javax.sql.DataSource");

    // Described as REPOSITORIES is: the freeze store keys controllersDontUseRepositories by this text.
    static final DescribedPredicate<JavaClass> REPOSITORIES_OR_DATABASE_CLIENTS = DescribedPredicate.describe(
            "are repositories", type -> REPOSITORIES.test(type) || DATABASE_CLIENTS.contains(type.getName()));

    /** @ControllerAdvice classes and the classes they extend, which hold handlers for them. */
    static final DescribedPredicate<JavaClass> CONTROLLER_ADVICE = DescribedPredicate.describe(
            "are @ControllerAdvice classes",
            type -> advice(type) || type.getAllSubclasses().stream().anyMatch(CodeRulesSupport::advice));

    static final Set<String> TIME_TYPES = Set.of("java.time.Instant", "java.time.LocalDate",
            "java.time.LocalDateTime", "java.time.LocalTime", "java.time.ZonedDateTime", "java.time.OffsetDateTime");

    static final DescribedPredicate<JavaMethodCall> READS_THE_SYSTEM_CLOCK = DescribedPredicate.describe(
            "the target reads the system clock",
            call -> (call.getTargetOwner().getName().equals("java.time.Clock")
                            && Set.of("systemUTC", "systemDefaultZone", "system").contains(call.getName()))
                    || (TIME_TYPES.contains(call.getTargetOwner().getName())
                            && call.getName().equals("now")
                            && call.getTarget().getRawParameterTypes().isEmpty()));

    static final DescribedPredicate<JavaMethodCall> SLEEPS = DescribedPredicate.describe(
            "the target sleeps",
            call -> call.getName().equals("sleep")
                    && Set.of("java.lang.Thread", "java.util.concurrent.TimeUnit")
                            .contains(call.getTargetOwner().getName()));

    static final DescribedPredicate<JavaMethodCall> BYPASSES_SPRING_MVC = DescribedPredicate.describe(
            "the target calls a controller without Spring MVC",
            call -> (call.getTargetOwner().getName().equals("org.springframework.test.web.servlet.setup.MockMvcBuilders")
                            && call.getName().equals("standaloneSetup"))
                    || (call.getTargetOwner().getName().equals("org.springframework.test.web.servlet.assertj.MockMvcTester")
                            && call.getName().equals("of"))
                    || (Set.of("org.springframework.test.web.servlet.client.RestTestClient",
                                    "org.springframework.test.web.reactive.server.WebTestClient")
                            .contains(call.getTargetOwner().getName())
                            && call.getName().equals("bindToController")));

    /** The JDK's and Reactor's blocking calls without a deadline, Awaitility's forever() and a JVM-wide default limit. */
    static final DescribedPredicate<JavaMethodCall> WAITS_FOREVER = DescribedPredicate.describe(
            "the target waits with no deadline",
            call -> blocksWithoutALimit(call)
                    || (call.getTargetOwner().getName().equals("org.awaitility.core.ConditionFactory")
                            && call.getName().equals("forever"))
                    || (call.getTargetOwner().getName().equals("org.awaitility.Awaitility")
                            && call.getName().equals("setDefaultTimeout")));

    static final String MODULE_TEST = "org.springframework.modulith.test.ApplicationModuleTest";
    static final String SPRING_BOOT_TEST = "org.springframework.boot.test.context.SpringBootTest";
    static final String MOCKITO_BEAN = "org.springframework.test.context.bean.override.mockito.MockitoBean";
    static final String MOCKITO_SPY_BEAN =
            "org.springframework.test.context.bean.override.mockito.MockitoSpyBean";
    static final String TEST_BEAN = "org.springframework.test.context.bean.override.convention.TestBean";
    static final Set<String> CONTEXT_SETTINGS = Set.of(
            "org.springframework.test.context.TestPropertySource",
            "org.springframework.test.context.ActiveProfiles",
            "org.springframework.context.annotation.Import",
            "org.springframework.test.context.ContextConfiguration",
            "org.springframework.test.context.ContextHierarchy",
            "org.wiremock.spring.EnableWireMock",
            MOCKITO_BEAN,
            "org.springframework.test.context.bean.override.mockito.MockitoBeans",
            MOCKITO_SPY_BEAN,
            "org.springframework.test.context.bean.override.mockito.MockitoSpyBeans");
    // Boot 4 moved these out of spring-boot-test-autoconfigure; a Boot 3 build still has the old names.
    static final Set<String> AUTO_CONFIGURE_MOCK_MVC = Set.of(
            "org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc",
            "org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc");
    static final Set<String> WEB_MVC_TEST = Set.of(
            "org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest",
            "org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest");
    static final Set<String> WEB_CLIENTS = Set.of("org.springframework.test.web.servlet.MockMvc",
            "org.springframework.test.web.servlet.assertj.MockMvcTester",
            "org.springframework.test.web.servlet.client.RestTestClient",
            "org.springframework.test.web.reactive.server.WebTestClient");
    /** Annotations that give a test class a context of its own when it declares them itself. */

    /** The types a MAIN controller takes in its constructor: mocking one cuts off everything below the controller. */
    static final Set<String> CONTROLLER_COLLABORATORS = MAIN.stream()
            .filter(type -> type.isMetaAnnotatedWith("org.springframework.stereotype.Controller"))
            .flatMap(type -> type.getConstructors().stream())
            .flatMap(constructor -> constructor.getRawParameterTypes().stream())
            .filter(type -> MAIN.contain(type.getName()))
            .map(JavaClass::getName)
            .collect(Collectors.toSet());

    /** Names of the MAIN classes that declare a SecurityFilterChain bean. */
    static final Set<String> SECURITY_CONFIGURATIONS = MAIN.stream()
            .filter(type -> type.getMethods().stream().anyMatch(method ->
                    method.isAnnotatedWith("org.springframework.context.annotation.Bean")
                            && method.getRawReturnType().getName()
                                    .equals("org.springframework.security.web.SecurityFilterChain")))
            .map(JavaClass::getName)
            .collect(Collectors.toSet());

    /** Test classes Spring runs: annotated themselves, through a superclass, or as a @Nested class of one. */
    static final DescribedPredicate<JavaClass> SPRING_TESTS = DescribedPredicate.describe(
            "are Spring tests",
            type -> !type.isAnnotation() && !type.isInterface() && springTest(type));

    static final DescribedPredicate<JavaMethod> TEST_METHODS = DescribedPredicate.describe(
            "are test methods",
            method -> Stream.of("org.junit.jupiter.api.Test", "org.junit.jupiter.params.ParameterizedTest",
                            "org.junit.jupiter.api.RepeatedTest", "org.junit.jupiter.api.TestFactory",
                            "org.junit.jupiter.api.TestTemplate")
                    .anyMatch(method::isAnnotatedWith));

    static final List<String> TO_ONE =List.of("jakarta.persistence.ManyToOne", "jakarta.persistence.OneToOne");

    /** Each of these maps an enum column its own way, so @Enumerated doesn't apply. */
    static final List<String> CONVERTED = List.of(
            "jakarta.persistence.Convert",
            "jakarta.persistence.Transient",
            "org.hibernate.annotations.JdbcTypeCode",
            "org.hibernate.annotations.JdbcType",
            "org.hibernate.annotations.Type");

    /** Spring looks these parameters up itself, by an id or from the login, so the request can't set their fields. */
    static final List<String> LOOKED_UP_BY_SPRING = List.of(
            "org.springframework.web.bind.annotation.PathVariable",
            "org.springframework.web.bind.annotation.RequestParam",
            "org.springframework.security.core.annotation.AuthenticationPrincipal");

    static final String COMPONENT = "org.springframework.stereotype.Component";

    static final String CONFIGURATION_PROPERTIES =
            "org.springframework.boot.context.properties.ConfigurationProperties";

    static final String VALID = "jakarta.validation.Valid";

    static final Set<String> CONVERTED_TYPES = convertedTypes();

    /** The toString builders of Guava, Commons Lang and Spring: of the object itself they print the class's name. */
    static final Set<String> TO_STRING_BUILDERS =
            Set.of("MoreObjects", "ToStringHelper", "ToStringBuilder", "ToStringCreator");

    /** Request parameters Spring binds from the body, and validates only when the parameter is @Valid. */
    static final List<String> BOUND_FROM_THE_BODY = List.of(
            "org.springframework.web.bind.annotation.RequestBody", "org.springframework.web.bind.annotation.RequestPart");

    /** Words in a component name that say its value is a credential; matched on whole camelCase words. */
    static final Set<String> SECRET_WORDS = Set.of("password", "passwd", "secret", "secrets", "apikey",
            "credential", "credentials", "privatekey", "token", "jwt", "authorization", "bearer");

    static final Set<String> ABOUT_A_SECRET =
            Set.of("url", "uri", "endpoint", "header", "hint", "type", "name", "id", "expiry", "policy");

    /** nextPageToken says where the next page starts. */
    static final Pattern PAGE_TOKEN = Pattern.compile("(?:^page|Page)Token$");

    static final Pattern CAMEL_CASE_BOUNDARY = Pattern.compile("(?<=[a-z0-9])(?=[A-Z])|[_-]");

    /** Beans Spring makes once per instance of the app, so a value in one of their fields is per instance. */
    static final DescribedPredicate<JavaClass> SINGLETON_BEANS = DescribedPredicate.describe(
            "are singleton beans",
            type -> type.isMetaAnnotatedWith(COMPONENT)
                    && !type.isMetaAnnotatedWith("org.springframework.context.annotation.Configuration")
                    && !type.isMetaAnnotatedWith("org.springframework.context.annotation.Scope")
                    && !type.isMetaAnnotatedWith(CONFIGURATION_PROPERTIES)
                    && !type.isAssignableTo("org.springframework.context.Lifecycle"));

    /** Any annotation of this simple name marks a field as per-instance on purpose; the project declares it. */
    static final String PER_INSTANCE = "PerInstance";

    static final Set<String> COUNTERS = Set.of(
            "java.util.concurrent.atomic.AtomicInteger",
            "java.util.concurrent.atomic.AtomicLong",
            "java.util.concurrent.atomic.AtomicBoolean",
            "java.util.concurrent.atomic.LongAdder",
            "java.util.concurrent.atomic.DoubleAdder",
            "java.util.concurrent.atomic.LongAccumulator",
            "java.util.concurrent.atomic.DoubleAccumulator");

    static final Set<String> BOXED = Set.of("java.lang.Boolean", "java.lang.Integer", "java.lang.Long",
            "java.lang.Short", "java.lang.Byte", "java.lang.Double", "java.lang.Float", "java.lang.Character");

    static final List<String> TRANSACTIONAL = List.of(
            "org.springframework.transaction.annotation.Transactional", "jakarta.transaction.Transactional");

    /** Spring's Propagation and Jakarta's TxType values that run inside the caller's transaction. */
    static final Set<String> JOINING_PROPAGATIONS = Set.of("REQUIRED", "SUPPORTS", "MANDATORY");

    /** The values that ask for no transaction: Spring suspends the caller's, or refuses to run inside one. */
    static final Set<String> NO_TRANSACTION = Set.of("NOT_SUPPORTED", "NEVER");

    /** Each call starts something of its own, also from a caller with the same settings. */
    static final Set<String> NEW_TRANSACTION = Set.of("REQUIRES_NEW", "NESTED");

    static final String PRIMARY = "org.springframework.context.annotation.Primary";

    /** @Bean methods of this project that return a DataSource or a TransactionManager. */
    static final List<JavaMethod> DATA_SOURCE_BEANS = beanMethods("javax.sql.DataSource");

    static final List<JavaMethod> TRANSACTION_MANAGER_BEANS =
            beanMethods("org.springframework.transaction.TransactionManager");

    /**
     * A bean of one of these types, or @EnableSchedulerLock, says the team runs each scheduled job on one instance at
     * a time. The classes alone don't: Spring Integration ships LockRegistry to every project that uses it.
     */
    static final List<String> LOCK_PROVIDERS = List.of(
            "net.javacrumbs.shedlock.core.LockProvider", "org.springframework.integration.support.locks.LockRegistry");

    static final String ENABLE_SCHEDULER_LOCK = "net.javacrumbs.shedlock.spring.annotation.EnableSchedulerLock";

    static final List<String> LOCK_PACKAGES = List.of(
            "net.javacrumbs.shedlock", "org.springframework.integration.support.locks");

    static final String SCHEDULER_LOCK = "net.javacrumbs.shedlock.spring.annotation.SchedulerLock";

    static final String SCHEDULED = "org.springframework.scheduling.annotation.Scheduled";

    static final String SCHEDULES = "org.springframework.scheduling.annotation.Schedules";

    /**
     * On a class, these apply to each public method, so a call from the same class skips them too. A self-call in a
     * class-level @Transactional or secured class already runs inside the caller's transaction or check.
     */
    static final List<String> APPLIED_BY_PROXY_ON_CLASS = APPLIED_BY_PROXY.stream()
            .filter(annotation -> !annotation.endsWith(".Transactional") && !annotation.contains(".prepost."))
            .toList();

    static boolean writesToAString(JavaMethodCall call) {
        return call.getTarget().getRawParameterTypes().stream()
                        .anyMatch(type -> type.isEquivalentTo(PrintWriter.class))
                && call.getOrigin().getConstructorCallsFromSelf().stream()
                        .anyMatch(made -> made.getTargetOwner().isEquivalentTo(StringWriter.class));
    }

    static JavaClasses testClasses() {
        assumeFalse(HarnessSupport.PRODUCTION_ONLY, "reads the test classes, and no test changed");
        return Tests.CLASSES;
    }

    static JavaClasses productionAndTests() {
        return (HarnessSupport.PRODUCTION_ONLY ? HarnessSupport.main() : HarnessSupport.all())
                .that(HarnessSupport.HANDWRITTEN);
    }

    static ArchCondition<JavaMethod> validateBodiesThatDeclareConstraints() {
        return new ArchCondition<>("validate request bodies that declare constraints") {
            @Override
            public void check(JavaMethod method, ConditionEvents events) {
                for (JavaParameter parameter : method.getParameters()) {
                    if (BOUND_FROM_THE_BODY.stream().noneMatch(parameter::isAnnotatedWith)
                            || parameter.isAnnotatedWith(VALID)
                            || parameter.isMetaAnnotatedWith("org.springframework.validation.annotation.Validated")) {
                        continue;
                    }
                    parameter.getType().getAllInvolvedRawTypes().stream()
                            .filter(type -> type.getPackageName().startsWith(BASE_PACKAGE))
                            .filter(CodeRulesSupport::declaresConstraints)
                            .min(Comparator.comparing(JavaClass::getName))
                            .ifPresent(constrained -> events.add(SimpleConditionEvent.violated(method,
                                    method.getDescription() + " takes " + constrained.getSimpleName()
                                            + ", which declares constraints, without @Valid")));
                }
            }
        };
    }

    /** A jakarta.validation constraint, or @Valid, on the class, a field, a method or a parameter. */
    static boolean declaresConstraints(JavaClass type) {
        List<HasAnnotations<?>> elements = new ArrayList<>();
        elements.add(type);
        elements.addAll(type.getFields());
        elements.addAll(type.getMethods());
        type.getCodeUnits().forEach(codeUnit -> elements.addAll(codeUnit.getParameters()));
        return elements.stream().flatMap(element -> element.getAnnotations().stream()).anyMatch(annotation -> {
            JavaClass annotationType = annotation.getRawType();
            return annotationType.getName().equals(VALID)
                    || annotationType.getPackageName().equals("jakarta.validation.constraints")
                    || annotationType.isAnnotatedWith("jakarta.validation.Constraint");
        });
    }

    /**
     * javac writes a record's toString as one invokedynamic that prints every component, which ArchUnit doesn't see:
     * a final toString that reads nothing is that one. A hand-written toString is the developer's choice of what to
     * print, so it passes.
     */
    static ArchCondition<JavaClass> notPrintSecretsInToString() {
        return new ArchCondition<>("not print a secret component in the generated toString") {
            @Override
            public void check(JavaClass record, ConditionEvents events) {
                if (record.tryGetMethod("toString").filter(CodeRulesSupport::generatedForARecord).isEmpty()) {
                    return;
                }
                List<JavaField> secrets = record.getFields().stream()
                        .filter(field -> !field.getModifiers().contains(JavaModifier.STATIC))
                        .filter(field -> !field.getRawType().isPrimitive()
                                && !BOXED.contains(field.getRawType().getName()))
                        .filter(field -> namesASecret(field.getName()))
                        .toList();
                // A time says how long the secret lasts or when it was made, as in tokenTtl.
                if (secrets.stream().anyMatch(field -> !PAGE_TOKEN.matcher(field.getName()).find()
                        && !field.getRawType().getPackageName().equals("java.time")
                        && !leavesItsSecretsOut(field.getRawType()))) {
                    // All of them, and sorted: a recorded violation must read the same after an update and on every run.
                    events.add(SimpleConditionEvent.violated(record, record.getDescription()
                            + " has a generated toString that prints "
                            + secrets.stream().map(JavaField::getName).sorted().collect(Collectors.joining(", "))));
                }
            }
        };
    }

    /**
     * A field set only in constructors holds configuration, not state, and so does a @Value field. A field the
     * project marked @PerInstance is per-instance on purpose.
     */
    static boolean generatedForARecord(JavaMethod toString) {
        return toString.getModifiers().contains(JavaModifier.FINAL) && toString.getAccessesFromSelf().isEmpty();
    }

    /**
     * A type of this project whose own toString shows no secret, for all bytecode tells: it reads nothing, or the type
     * has a field named like a secret and it reads only the others. Any other method of the type, or its parent's
     * toString, can return anything, so it doesn't count.
     */
    static boolean leavesItsSecretsOut(JavaClass type) {
        Set<String> fields = type.getAllFields().stream().map(JavaField::getName).collect(Collectors.toSet());
        return MAIN.contain(type.getName())
                && type.tryGetMethod("toString")
                        .filter(toString -> !generatedForARecord(toString))
                        .map(JavaMethod::getAccessesFromSelf)
                        .filter(reads -> reads.isEmpty()
                                || fields.stream().anyMatch(CodeRulesSupport::namesASecret)
                                        && readsOnlyPlainFields(type, fields, reads))
                        .isPresent();
    }

    static boolean readsOnlyPlainFields(JavaClass type, Set<String> fields, Set<JavaAccess<?>> reads) {
        // Whatever it hands itself to, such as a toString built by reflection, can print the secret.
        boolean handsItselfOver = reads.stream()
                .filter(JavaCall.class::isInstance)
                .map(read -> ((JavaCall<?>) read).getTarget())
                .filter(target -> !target.getOwner().getPackageName().matches("java\\.(?!lang\\.reflect).*")
                        && (!TO_STRING_BUILDERS.contains(target.getOwner().getSimpleName())
                                || target.getName().equals("reflectionToString")))
                .flatMap(target -> target.getRawParameterTypes().stream())
                .anyMatch(parameter -> type.isAssignableTo(parameter.getBaseComponentType().getName()));
        return !handsItselfOver && reads.stream()
                .filter(read -> MAIN.contain(read.getTargetOwner().getName())
                        && type.isAssignableTo(read.getTargetOwner().getName()))
                .map(read -> read.getName().replaceFirst("^(?:get|is)(?=[A-Z])", ""))
                .allMatch(name -> fields.stream().anyMatch(field -> field.equalsIgnoreCase(name) && !namesASecret(field)));
    }

    /**
     * passwordExpired is a flag, apiKey and accessToken are secrets: the words, joined two at a time, decide. A last
     * word that names something about the secret, as in tokenUrl or apiKeyHeader, says the value isn't it. An
     * authorization header is the credential itself.
     */
    static boolean namesASecret(String name) {
        List<String> words = Stream.of(CAMEL_CASE_BOUNDARY.split(name))
                .map(word -> word.toLowerCase(Locale.ROOT))
                .filter(word -> !word.isEmpty())
                .toList();
        if (words.isEmpty()
                || ABOUT_A_SECRET.contains(words.get(words.size() - 1))
                        && !(words.contains("authorization") && words.get(words.size() - 1).equals("header"))) {
            return false;
        }
        for (int i = 0; i < words.size(); i++) {
            if (SECRET_WORDS.contains(words.get(i))
                    || (i + 1 < words.size() && SECRET_WORDS.contains(words.get(i) + words.get(i + 1)))) {
                return true;
            }
        }
        return false;
    }

    static ArchCondition<JavaField> notBeACounterOrFlag() {
        return new ArchCondition<>("not be a counter or a flag") {
            @Override
            public void check(JavaField field, ConditionEvents events) {
                String type = field.getRawType().getName();
                boolean marked = field.getAnnotations().stream()
                        .anyMatch(annotation -> annotation.getRawType().getSimpleName().equals(PER_INSTANCE));
                boolean configuration = field.isAnnotatedWith("org.springframework.beans.factory.annotation.Value")
                        || field.getAccessesToSelf().stream()
                                .filter(access -> access.getAccessType() == JavaFieldAccess.AccessType.SET)
                                .allMatch(access -> access.getOrigin().isConstructor());
                if (marked || (configuration && !COUNTERS.contains(type))) {
                    return;
                }
                if (COUNTERS.contains(type)) {
                    events.add(SimpleConditionEvent.violated(field,
                            field.getDescription() + " counts in this instance of the app only"));
                } else if (!field.getModifiers().contains(JavaModifier.FINAL)
                        && (field.getRawType().isPrimitive() || BOXED.contains(type))) {
                    events.add(SimpleConditionEvent.violated(field,
                            field.getDescription() + " keeps a value in this instance of the app only"));
                }
            }
        };
    }

    static ArchCondition<JavaClass> nameTheTransactionManagerIfSeveralDataSources() {
        boolean oneDefault = TRANSACTION_MANAGER_BEANS.size() == 1
                || TRANSACTION_MANAGER_BEANS.stream().anyMatch(bean -> bean.isAnnotatedWith(PRIMARY));
        boolean applies = DATA_SOURCE_BEANS.size() > 1 && !oneDefault;
        String dataSources = DATA_SOURCE_BEANS.stream()
                .map(bean -> bean.getOwner().getSimpleName() + "." + bean.getName() + "()")
                .sorted()
                .collect(Collectors.joining(", "));
        return new ArchCondition<>("name their transaction manager when the project has several DataSource beans") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                if (!applies) {
                    return;
                }
                unnamedTransactions(javaClass).forEach(reason -> events.add(SimpleConditionEvent.violated(
                        javaClass, javaClass.getDescription() + reason + dataSources)));
                for (JavaMethod method : javaClass.getMethods()) {
                    unnamedTransactions(method).forEach(reason -> events.add(SimpleConditionEvent.violated(
                            method, method.getDescription() + reason + dataSources)));
                }
            }
        };
    }

    /** Why each @Transactional on the element can't tell which database it guards; empty when it can. */
    static Stream<String> unnamedTransactions(HasAnnotations<?> annotated) {
        Stream<String> spring = annotated.tryGetAnnotationOfType(TRANSACTIONAL.get(0)).stream()
                .filter(annotation -> !namesAManager(annotation))
                .map(annotation -> " is @Transactional without a transactionManager, and the project has DataSource beans ");
        Stream<String> jakarta = annotated.tryGetAnnotationOfType(TRANSACTIONAL.get(1)).stream()
                .map(annotation -> " uses jakarta.transaction.Transactional, which can't name a manager; use Spring's "
                        + "@Transactional(transactionManager = ...), since the project has DataSource beans ");
        return Stream.concat(spring, jakarta);
    }

    /** Spring's value and transactionManager are aliases for the manager's bean name. */
    static boolean namesAManager(JavaAnnotation<?> annotation) {
        return Stream.of("transactionManager", "value")
                .flatMap(attribute -> annotation.tryGetExplicitlyDeclaredProperty(attribute).stream())
                .anyMatch(name -> !String.valueOf(name).isBlank());
    }

    static List<JavaMethod> beanMethods(String returnType) {
        return MAIN.stream()
                .flatMap(type -> type.getMethods().stream())
                .filter(method -> method.isAnnotatedWith("org.springframework.context.annotation.Bean"))
                .filter(method -> method.getRawReturnType().isAssignableTo(returnType))
                .toList();
    }

    static ArchCondition<JavaMethod> beLockedIfTheProjectLocksScheduledJobs() {
        // DefaultLockRegistry locks within one JVM, so a bean of that type is no decision to lock across instances.
        boolean applies = MAIN.stream().anyMatch(type -> type.isMetaAnnotatedWith(ENABLE_SCHEDULER_LOCK))
                || LOCK_PROVIDERS.stream()
                        .flatMap(provider -> beanMethods(provider).stream())
                        .anyMatch(bean -> !bean.getRawReturnType().getName()
                                .equals("org.springframework.integration.support.locks.DefaultLockRegistry"));
        return new ArchCondition<>("hold a distributed lock if scheduled, when the project locks its jobs") {
            @Override
            public void check(JavaMethod method, ConditionEvents events) {
                if (!applies || !scheduled(method) || method.isAnnotatedWith(SCHEDULER_LOCK)) {
                    return;
                }
                boolean locksByHand = method.getMethodCallsFromSelf().stream()
                        .map(call -> call.getTargetOwner().getPackageName())
                        .anyMatch(name -> LOCK_PACKAGES.stream().anyMatch(name::startsWith));
                if (!locksByHand) {
                    events.add(SimpleConditionEvent.violated(method,
                            method.getDescription() + " is @Scheduled without a distributed lock"));
                }
            }
        };
    }

    /** @Scheduled, @Schedules, or an annotation that carries @Scheduled. */
    static boolean scheduled(JavaMethod method) {
        return method.getAnnotations().stream().anyMatch(annotation -> {
            String type = annotation.getRawType().getName();
            return type.equals(SCHEDULED) || type.equals(SCHEDULES)
                    || annotation.getRawType().isAnnotatedWith(SCHEDULED);
        });
    }

    static final Set<String> CATCH_ALL =
            Set.of("java.lang.Exception", "java.lang.RuntimeException", "java.lang.Throwable");

    /** An @ExceptionHandler that takes every exception, or every unchecked one. */
    static boolean catchesAll(JavaMethod method) {
        // @ExceptionHandler({A.class, B.class}) with a parameter of their common type catches only those two.
        List<String> named = method.tryGetAnnotationOfType("org.springframework.web.bind.annotation.ExceptionHandler").stream()
                .flatMap(annotation -> Stream.of("value", "exception").flatMap(name -> annotation.get(name).stream()))
                .flatMap(types -> types instanceof JavaClass[] classes ? Stream.of(classes) : Stream.empty())
                .map(JavaClass::getName)
                .toList();
        if (!named.isEmpty()) {
            return named.stream().anyMatch(CATCH_ALL::contains);
        }
        return method.getRawParameterTypes().stream().anyMatch(type -> CATCH_ALL.contains(type.getName()));
    }

    static ArchCondition<JavaMethod> beDeclaredWhereSpringAnswersItsOwnErrors() {
        return new ArchCondition<>("be declared where Spring answers its own errors") {
            @Override
            public void check(JavaMethod method, ConditionEvents events) {
                JavaClass owner = method.getOwner();
                if (catchesAll(method)
                        && !owner.isAssignableTo("org.springframework.web.servlet.mvc.method.annotation.ResponseEntityExceptionHandler")
                        && !owner.isAssignableTo("org.springframework.web.reactive.result.method.annotation.ResponseEntityExceptionHandler")) {
                    events.add(SimpleConditionEvent.violated(method, method.getDescription()
                            + " catches every exception in a class that doesn't extend ResponseEntityExceptionHandler"));
                }
            }
        };
    }

    static ArchCondition<JavaMethod> notReadTheMessageOfACatchAll() {
        return new ArchCondition<>("not read the message of a catch-all exception") {
            @Override
            public void check(JavaMethod method, ConditionEvents events) {
                boolean broad = method.getRawParameterTypes().stream()
                        .anyMatch(type -> CATCH_ALL.contains(type.getName()));
                if (!broad || !catchesAll(method)) {
                    return;
                }
                method.getMethodCallsFromSelf().stream()
                        .filter(call -> call.getTargetOwner().isAssignableTo(Throwable.class))
                        .filter(call -> call.getName().equals("getMessage")
                                || call.getName().equals("getLocalizedMessage"))
                        .forEach(call -> events.add(SimpleConditionEvent.violated(call, call.getDescription())));
            }
        };
    }

    static ArchCondition<JavaMethod> notSleep() {
        return new ArchCondition<>("not sleep") {
            @Override
            public void check(JavaMethod method, ConditionEvents events) {
                method.getMethodCallsFromSelf().stream()
                        .filter(SLEEPS)
                        .forEach(call -> events.add(SimpleConditionEvent.violated(call, call.getDescription())));
            }
        };
    }

    static boolean blocksWithoutALimit(JavaMethodCall call) {
        JavaClass owner = call.getTargetOwner();
        List<String> parameters = call.getTarget().getRawParameterTypes().stream().map(JavaClass::getName).toList();
        boolean none = parameters.isEmpty();
        return switch (call.getName()) {
            case "await" -> none && (owner.isAssignableTo("java.util.concurrent.CountDownLatch")
                    || owner.isAssignableTo("java.util.concurrent.CyclicBarrier")
                    || owner.isAssignableTo("java.util.concurrent.locks.Condition"));
            case "awaitUninterruptibly" -> none && owner.isAssignableTo("java.util.concurrent.locks.Condition");
            case "acquire", "acquireUninterruptibly" -> (none || parameters.equals(List.of("int")))
                    && owner.isAssignableTo("java.util.concurrent.Semaphore");
            case "join" -> none && (owner.isAssignableTo(Thread.class)
                    || owner.isAssignableTo("java.util.concurrent.CompletableFuture")
                    || owner.isAssignableTo("java.util.concurrent.ForkJoinTask"));
            case "take" -> none && owner.isAssignableTo("java.util.concurrent.BlockingQueue");
            case "put" -> parameters.size() == 1 && owner.isAssignableTo("java.util.concurrent.BlockingQueue");
            case "get" -> none && owner.isAssignableTo("java.util.concurrent.Future");
            case "block", "blockFirst", "blockLast" -> none && (owner.isAssignableTo("reactor.core.publisher.Mono")
                    || owner.isAssignableTo("reactor.core.publisher.Flux"));
            case "wait" -> none;
            default -> false;
        };
    }

    static boolean concreteSpringBootTest(JavaClass test) {
        return !test.getModifiers().contains(JavaModifier.ABSTRACT)
                && selfAndAncestors(test).noneMatch(each -> each.isMetaAnnotatedWith(MODULE_TEST))
                && selfAndAncestors(test).anyMatch(each -> each.isMetaAnnotatedWith(SPRING_BOOT_TEST));
    }

    /** The annotations on the class and on its annotations, however deep. */
    static Stream<JavaAnnotation<?>> reachableAnnotations(HasAnnotations<?> annotated, Set<String> seen) {
        // seen only stops the recursion: two annotations of one type, such as the class's own @Import and one inside
        // @WebMvcTest, are both reported.
        return annotated.getAnnotations().stream()
                .flatMap(annotation -> Stream.concat(Stream.of(annotation),
                        seen.add(annotation.getRawType().getName())
                                ? reachableAnnotations(annotation.getRawType(), seen)
                                : Stream.empty()));
    }

    static Stream<JavaClass> classesIn(JavaAnnotation<?> annotation, String attribute) {
        return annotation.get(attribute).stream()
                .filter(JavaClass[].class::isInstance)
                .flatMap(value -> Stream.of((JavaClass[]) value));
    }

    /**
     * The types the test class mocks itself: its own fields and @MockitoBean(types = ...) on the class. Mocks from a
     * shared annotation or base class are where the harness tells teams to mock other systems, so they don't count.
     */
    static Stream<JavaClass> mockedTypes(JavaClass test) {
        return Stream.concat(
                test.getFields().stream()
                        .filter(field -> field.isAnnotatedWith(MOCKITO_BEAN) || field.isAnnotatedWith(MOCKITO_SPY_BEAN))
                        .map(JavaField::getRawType),
                test.getAnnotations().stream()
                        .flatMap(annotation -> annotation.getRawType().getName().equals(MOCKITO_BEAN + "s")
                                ? annotation.get("value").filter(Object[].class::isInstance).stream()
                                        .flatMap(mocks -> Stream.of((Object[]) mocks))
                                        .filter(JavaAnnotation.class::isInstance)
                                        .map(mock -> (JavaAnnotation<?>) mock)
                                : Stream.of(annotation))
                        .filter(annotation -> annotation.getRawType().getName().equals(MOCKITO_BEAN))
                        .flatMap(annotation -> classesIn(annotation, "types")));
    }

    static boolean mocksTheLayerBelowAController(JavaClass test) {
        if (!concreteSpringBootTest(test)) {
            return false;
        }
        boolean callsTheWebLayer = selfAndAncestors(test).anyMatch(type ->
                AUTO_CONFIGURE_MOCK_MVC.stream().anyMatch(type::isMetaAnnotatedWith)
                        || type.getFields().stream().anyMatch(field -> WEB_CLIENTS.contains(field.getRawType().getName())));
        return callsTheWebLayer && mockedTypes(test).anyMatch(type -> CONTROLLER_COLLABORATORS.contains(type.getName()));
    }

    static ArchCondition<JavaClass> notMockTheLayerBelowAController() {
        return new ArchCondition<>("not mock the layer below a controller") {
            @Override
            public void check(JavaClass test, ConditionEvents events) {
                if (mocksTheLayerBelowAController(test)) {
                    String mocked = mockedTypes(test)
                            .filter(type -> CONTROLLER_COLLABORATORS.contains(type.getName()))
                            .map(JavaClass::getSimpleName)
                            .distinct()
                            .sorted()
                            .collect(Collectors.joining(", "));
                    events.add(SimpleConditionEvent.violated(test, test.getDescription()
                            + " starts the whole application and mocks " + mocked + ", which a controller takes"));
                }
            }
        };
    }

    static ArchCondition<JavaClass> importTheAppsSecurity() {
        return new ArchCondition<>("import the app's security configuration") {
            @Override
            public void check(JavaClass test, ConditionEvents events) {
                if (SECURITY_CONFIGURATIONS.isEmpty() || test.getModifiers().contains(JavaModifier.ABSTRACT)
                        || selfAndAncestors(test).noneMatch(type -> WEB_MVC_TEST.stream()
                                .anyMatch(type::isMetaAnnotatedWith))) {
                    return;
                }
                boolean imports = selfAndAncestors(test)
                        .flatMap(type -> reachableAnnotations(type, new HashSet<>()))
                        .filter(annotation -> annotation.getRawType().getName()
                                .equals("org.springframework.context.annotation.Import"))
                        .flatMap(annotation -> classesIn(annotation, "value"))
                        .anyMatch(type -> SECURITY_CONFIGURATIONS.contains(type.getName()));
                if (!imports) {
                    String configurations = SECURITY_CONFIGURATIONS.stream()
                            .map(name -> name.substring(name.lastIndexOf('.') + 1))
                            .sorted()
                            .collect(Collectors.joining(" or "));
                    events.add(SimpleConditionEvent.violated(test, test.getDescription()
                            + " is a @WebMvcTest that doesn't import " + configurations));
                }
            }
        };
    }

    /** Only what the class declares itself counts: its shared annotation and base class are the one configuration. */
    static ArchCondition<JavaClass> notDeclareTheirOwnContextSettings() {
        return new ArchCondition<>("not declare their own context settings") {
            @Override
            public void check(JavaClass test, ConditionEvents events) {
                if (!concreteSpringBootTest(test) || mocksTheLayerBelowAController(test)) {
                    return;
                }
                for (JavaAnnotation<JavaClass> annotation : test.getAnnotations()) {
                    String name = annotation.getRawType().getName();
                    if (CONTEXT_SETTINGS.contains(name) || name.equals(TEST_BEAN)
                            || (name.startsWith("org.springframework.boot.")
                                    && annotation.getRawType().getSimpleName().startsWith("AutoConfigure"))) {
                        events.add(SimpleConditionEvent.violated(test, test.getDescription() + " declares @"
                                + annotation.getRawType().getSimpleName() + " itself"));
                    } else if (name.equals(SPRING_BOOT_TEST) && Stream.of("value", "properties", "args", "classes", "webEnvironment", "useMainMethod")
                                    .anyMatch(attribute -> annotation.hasExplicitlyDeclaredProperty(attribute))) {
                        events.add(SimpleConditionEvent.violated(test, test.getDescription()
                                + " declares @SpringBootTest with its own attributes"));
                    }
                }
                test.getFields().stream()
                        .filter(field -> Stream.of(MOCKITO_BEAN, MOCKITO_SPY_BEAN, TEST_BEAN).anyMatch(field::isAnnotatedWith))
                        .forEach(field -> events.add(SimpleConditionEvent.violated(field, field.getDescription()
                                + " is a @" + field.getAnnotations().stream()
                                        .map(annotation -> annotation.getRawType().getSimpleName())
                                        .filter(Set.of("MockitoBean", "MockitoSpyBean", "TestBean")::contains)
                                        .findFirst().orElseThrow()
                                + " of the test class itself")));
                test.getMethods().stream()
                        .filter(method -> method.isAnnotatedWith("org.springframework.test.context.DynamicPropertySource"))
                        .forEach(method -> events.add(SimpleConditionEvent.violated(method,
                                method.getDescription() + " is a @DynamicPropertySource of the test class itself")));
            }
        };
    }

    static final Set<String> TEST_TRANSACTIONS = Set.of(
            "org.springframework.transaction.annotation.Transactional", "jakarta.transaction.Transactional");

    static boolean onARealPort(JavaClass test) {
        return selfAndAncestors(test)
                .flatMap(type -> reachableAnnotations(type, new HashSet<>()))
                .filter(annotation -> annotation.getRawType().getName().equals(SPRING_BOOT_TEST))
                .flatMap(annotation -> annotation.get("webEnvironment").stream())
                .anyMatch(value -> value instanceof JavaEnumConstant constant
                        && Set.of("RANDOM_PORT", "DEFINED_PORT").contains(constant.name()));
    }

    static ArchCondition<JavaClass> notRollBackAServerTheyCallOverHttp() {
        return new ArchCondition<>("not roll back a server they call over HTTP") {
            @Override
            public void check(JavaClass test, ConditionEvents events) {
                if (test.getModifiers().contains(JavaModifier.ABSTRACT) || !onARealPort(test)) {
                    return;
                }
                String message = " rolls back a transaction the server never joined";
                if (selfAndAncestors(test).anyMatch(type -> TEST_TRANSACTIONS.stream().anyMatch(type::isMetaAnnotatedWith))) {
                    events.add(SimpleConditionEvent.violated(test, test.getDescription() + message));
                    return;
                }
                test.getMethods().stream()
                        .filter(method -> TEST_TRANSACTIONS.stream().anyMatch(method::isMetaAnnotatedWith))
                        .forEach(method -> events.add(SimpleConditionEvent.violated(method,
                                method.getDescription() + message)));
            }
        };
    }

    static ArchCondition<JavaClass> holdTheContextLock() {
        return new ArchCondition<>("hold @ResourceLock(\"spring-context\") or @Isolated") {
            @Override
            public void check(JavaClass test, ConditionEvents events) {
                if (test.getModifiers().contains(JavaModifier.ABSTRACT)) {
                    return;
                }
                if (!heldOn(test, "spring-context")) {
                    events.add(SimpleConditionEvent.violated(test, test.getDescription()
                            + " is a Spring test that holds neither @ResourceLock(\"spring-context\") nor @Isolated"));
                }
                Stream.concat(selfAndAncestors(test).flatMap(type -> reachableAnnotations(type, new HashSet<>())),
                                test.getMethods().stream().flatMap(method -> reachableAnnotations(method, new HashSet<>())))
                        .filter(annotation -> annotation.getRawType().getName()
                                .equals("org.junit.jupiter.api.parallel.Execution"))
                        .filter(annotation -> annotation.get("value")
                                .filter(JavaEnumConstant.class::isInstance)
                                .map(value -> ((JavaEnumConstant) value).name().equals("CONCURRENT"))
                                .orElse(false))
                        .findFirst()
                        .ifPresent(concurrent -> events.add(SimpleConditionEvent.violated(test, test.getDescription()
                                + " is a Spring test that runs with @Execution(CONCURRENT)")));
            }
        };
    }

    static ArchCondition<JavaClass> holdTheLockOfTheGlobalStateTheyChange() {
        return new ArchCondition<>("hold the lock of the global state they change") {
            @Override
            public void check(JavaClass test, ConditionEvents events) {
                for (JavaMethodCall call : test.getMethodCallsFromSelf()) {
                    String target = call.getTargetOwner().getName() + "." + call.getName();
                    String resource = GLOBAL_STATE.get(target);
                    if (resource == null) {
                        continue;
                    }
                    boolean held = resource.isEmpty()
                            ? isolated(test)
                            : heldOn(test, RESOURCES.get(resource)) || locks(call.getOrigin(), RESOURCES.get(resource));
                    if (!held) {
                        events.add(SimpleConditionEvent.violated(call, call.getDescription() + " without "
                                + (resource.isEmpty() ? "@Isolated" : "@ResourceLock(Resources." + resource + ")")));
                    }
                }
                boolean captures = selfAndAncestors(test)
                        .flatMap(type -> reachableAnnotations(type, new HashSet<>()))
                        .filter(annotation -> annotation.getRawType().getName()
                                .equals("org.junit.jupiter.api.extension.ExtendWith"))
                        .flatMap(annotation -> classesIn(annotation, "value"))
                        .anyMatch(extension -> extension.getName()
                                .equals("org.springframework.boot.test.system.OutputCaptureExtension"))
                        || test.getMethods().stream().anyMatch(method -> method.getRawParameterTypes().stream()
                                .anyMatch(type -> type.getName().equals("org.springframework.boot.test.system.CapturedOutput")));
                if (captures && !isolated(test)) {
                    events.add(SimpleConditionEvent.violated(test, test.getDescription()
                            + " captures System.out and System.err without @Isolated"));
                }
            }
        };
    }

    /** The class, an ancestor or an annotation on one holds @Isolated or @ResourceLock(resource). */
    static boolean heldOn(JavaClass test, String resource) {
        return isolated(test) || selfAndAncestors(test).anyMatch(type -> locks(type, resource));
    }

    static boolean isolated(JavaClass test) {
        return selfAndAncestors(test).anyMatch(type -> type.isMetaAnnotatedWith(ISOLATED));
    }

    static boolean locks(HasAnnotations<?> annotated, String resource) {
        return reachableAnnotations(annotated, new HashSet<>())
                .flatMap(annotation -> annotation.getRawType().getName().equals(RESOURCE_LOCK + "s")
                        ? annotation.get("value").filter(Object[].class::isInstance).stream()
                                .flatMap(locks -> Stream.of((Object[]) locks))
                                .filter(JavaAnnotation.class::isInstance)
                                .map(lock -> (JavaAnnotation<?>) lock)
                        : Stream.of(annotation))
                .anyMatch(annotation -> annotation.getRawType().getName().equals(RESOURCE_LOCK)
                        && annotation.get("value").map(resource::equals).orElse(false));
    }

    static boolean parallelExecution() {
        // A system property wins over junit-platform.properties in JUnit, and Surefire passes -D on to the test JVM.
        String set = System.getProperty("junit.jupiter.execution.parallel.enabled");
        if (set != null) {
            return Boolean.parseBoolean(set.trim());
        }
        try (var stream = CodeRulesTests.class.getClassLoader().getResourceAsStream("junit-platform.properties")) {
            if (stream == null) {
                return false;
            }
            Properties junit = new Properties();
            junit.load(stream);
            return Boolean.parseBoolean(junit.getProperty("junit.jupiter.execution.parallel.enabled", "false").trim());
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    static boolean springTest(JavaClass type) {
        return selfAndAncestors(type).anyMatch(each -> each.isMetaAnnotatedWith("org.springframework.test.context.BootstrapWith")
                || reachableAnnotations(each, new HashSet<>())
                        .filter(annotation -> annotation.getRawType().getName()
                                .equals("org.junit.jupiter.api.extension.ExtendWith"))
                        .flatMap(annotation -> classesIn(annotation, "value"))
                        .anyMatch(extension -> extension.getName()
                                .equals("org.springframework.test.context.junit.jupiter.SpringExtension")));
    }

    /** The class, its superclasses and, for an inner (@Nested) class, the same of the class around it. */
    static Stream<JavaClass> selfAndAncestors(JavaClass type) {
        Stream<JavaClass> own = Stream.concat(Stream.of(type), type.getAllRawSuperclasses().stream());
        return type.isInnerClass()
                ? Stream.concat(own, type.getEnclosingClass().stream().flatMap(CodeRulesSupport::selfAndAncestors))
                : own;
    }

    static ArchCondition<JavaClass> notDirtyTheContext() {
        return new ArchCondition<>("not dirty the Spring context") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                String dirties = "org.springframework.test.annotation.DirtiesContext";
                if (javaClass.isMetaAnnotatedWith(dirties)) {
                    events.add(SimpleConditionEvent.violated(javaClass,
                            javaClass.getDescription() + " is annotated with @DirtiesContext"));
                }
                javaClass.getMethods().stream()
                        .filter(method -> method.isMetaAnnotatedWith(dirties))
                        .forEach(method -> events.add(SimpleConditionEvent.violated(method,
                                method.getDescription() + " is annotated with @DirtiesContext")));
            }
        };
    }

    static ArchCondition<JavaClass> notStartTheirOwnContainers() {
        return new ArchCondition<>("not start their own containers") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                if (javaClass.isMetaAnnotatedWith("org.testcontainers.junit.jupiter.Testcontainers")) {
                    events.add(SimpleConditionEvent.violated(javaClass,
                            javaClass.getDescription() + " is annotated with @Testcontainers"));
                }
                javaClass.getFields().stream()
                        .filter(field -> field.isAnnotatedWith("org.testcontainers.junit.jupiter.Container"))
                        .forEach(field -> events.add(SimpleConditionEvent.violated(field,
                                field.getDescription() + " is a @Container")));
            }
        };
    }

    /** A slice test's @MockitoBean is the layer below by design, so only Mockito's @Mock counts. */
    static ArchCondition<JavaField> notMockAServiceOfTheirOwnModule() {
        return new ArchCondition<>("not mock a service of their own module") {
            @Override
            public void check(JavaField field, ConditionEvents events) {
                JavaClass mocked = field.getRawType();
                if (HarnessSupport.HAS_MODULES
                        && mocked.isAnnotatedWith("org.springframework.stereotype.Service") && inThisProject(mocked)
                        && HarnessSupport.moduleOf(mocked).equals(HarnessSupport.moduleOf(field.getOwner()))) {
                    events.add(SimpleConditionEvent.violated(field, field.getDescription() + " mocks "
                            + mocked.getSimpleName() + ", a service of module " + HarnessSupport.moduleOf(mocked)));
                }
            }
        };
    }

    /** The base package or one below it. A copy of DesignRulesTests's; change both. */
    static boolean inThisProject(JavaClass type) {
        String name = type.getPackageName();
        return name.equals(BASE_PACKAGE) || name.startsWith(BASE_PACKAGE + ".");
    }

    static boolean advice(JavaClass type) {
        return type.isMetaAnnotatedWith("org.springframework.web.bind.annotation.ControllerAdvice");
    }

    static boolean repository(JavaClass type) {
        return type.isAssignableTo("org.springframework.data.repository.Repository")
                || type.isMetaAnnotatedWith("org.springframework.stereotype.Repository");
    }

    static ArchCondition<JavaClass> notCallTheirOwnProxiedMethods() {
        return new ArchCondition<>(
                "not call their own @Transactional, @Async, @Cacheable, @Retryable or secured methods") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                List<JavaCodeUnitAccess<?>> calls = javaClass.getCodeUnits().stream()
                        .flatMap(unit -> calls(unit).stream()).toList();
                for (JavaCodeUnitAccess<?> call : calls) {
                    if (!call.getTargetOwner().equals(javaClass)) {
                        continue;
                    }
                    target(call)
                            .flatMap(method -> skippedAnnotation(javaClass, call, method))
                            .ifPresent(annotation -> events.add(SimpleConditionEvent.violated(
                                    call,
                                    call.getDescription() + " skips the proxy, so @"
                                            + simpleName(annotation) + " does nothing")));
                }
            }
        };
    }

    /**
     * Looks through the return type and the bound parameters, and into the fields of this project's own types, so an
     * entity inside a record counts. A path variable, a request parameter or the signed-in user binds nothing.
     */
    static ArchCondition<JavaMethod> notTakeOrReturnEntities() {
        return new ArchCondition<>("not take or return a JPA entity") {
            @Override
            public void check(JavaMethod method, ConditionEvents events) {
                Set<JavaClass> seen = new HashSet<>();
                Stream.concat(
                                Stream.of(method.getReturnType()),
                                method.getParameters().stream()
                                        .filter(parameter -> LOOKED_UP_BY_SPRING.stream()
                                                .noneMatch(parameter::isMetaAnnotatedWith))
                                        .map(JavaParameter::getType))
                        .flatMap(type -> entitiesIn(type, seen))
                        .forEach(entity -> events.add(SimpleConditionEvent.violated(
                                method, method.getDescription() + " exposes the entity " + entity.getSimpleName())));
            }
        };
    }

    static Stream<JavaClass> entitiesIn(JavaType type, Set<JavaClass> seen) {
        return type.getAllInvolvedRawTypes().stream().filter(seen::add).flatMap(raw -> {
            if (raw.isAnnotatedWith("jakarta.persistence.Entity")) {
                return Stream.of(raw);
            }
            if (!raw.getPackageName().startsWith(BASE_PACKAGE)) {
                return Stream.empty();
            }
            return raw.getFields().stream()
                    .filter(field -> !field.getModifiers().contains(JavaModifier.STATIC))
                    .flatMap(field -> entitiesIn(field.getType(), seen));
        });
    }

    static ArchCondition<JavaClass> haveTheirAnnotationsSwitchedOn(String which, List<Switch> switches) {
        return new ArchCondition<>("have their " + which + " switched on") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                if (javaClass.isAnnotation()) {
                    return;
                }
                for (Switch candidate : switches) {
                    String name = candidate.annotation();
                    boolean used = javaClass.isMetaAnnotatedWith(name)
                            || javaClass.getMethods().stream().anyMatch(method -> method.isMetaAnnotatedWith(name));
                    if (used && !SWITCHED_ON.computeIfAbsent(candidate, CodeRulesSupport::switchedOn)) {
                        events.add(SimpleConditionEvent.violated(javaClass, javaClass.getName() + " uses @"
                                + simpleName(name) + ", but nothing switches it on: add @"
                                + simpleName(candidate.enabler())));
                    }
                }
            }
        };
    }

    static boolean switchedOn(Switch candidate) {
        return candidate.autoConfigurations().stream().anyMatch(CodeRulesSupport::onClasspath)
                || MAIN.stream().anyMatch(javaClass -> javaClass.isMetaAnnotatedWith(candidate.enabler())
                        || javaClass.getDirectDependenciesFromSelf().stream().anyMatch(dependency ->
                                dependency.getTargetClass().getName().equals(candidate.postProcessor())));
    }

    static boolean onClasspath(String className) {
        try {
            Class.forName(className, false, CodeRulesTests.class.getClassLoader());
            return true;
        } catch (ClassNotFoundException e) {
            return false;
        }
    }

    static ArchCondition<JavaMethod> beInterceptableIfProxied() {
        return new ArchCondition<>("not be private, final or static if proxied") {
            @Override
            public void check(JavaMethod method, ConditionEvents events) {
                Set<JavaModifier> modifiers = method.getModifiers();
                Optional<JavaModifier> blocking = Stream.of(
                                JavaModifier.PRIVATE, JavaModifier.FINAL, JavaModifier.STATIC)
                        .filter(modifiers::contains)
                        .findFirst();
                if (blocking.isEmpty()) {
                    return;
                }
                APPLIED_BY_PROXY.stream()
                        .filter(method::isAnnotatedWith)
                        .findFirst()
                        .ifPresent(annotation -> events.add(SimpleConditionEvent.violated(method,
                                method.getDescription() + " is " + blocking.get().name().toLowerCase(Locale.ROOT)
                                        + ", so @" + simpleName(annotation) + " does nothing")));
            }
        };
    }

    static ArchCondition<JavaClass> haveAConstructorSpringCanChoose() {
        return new ArchCondition<>("have a constructor Spring can choose") {
            @Override
            public void check(JavaClass type, ConditionEvents events) {
                Set<JavaConstructor> constructors = type.getConstructors();
                boolean chosen = constructors.size() <= 1
                        || constructors.stream()
                                .anyMatch(constructor -> constructor.getRawParameterTypes().isEmpty()
                                        || constructor.isAnnotatedWith(
                                                "org.springframework.beans.factory.annotation.Autowired")
                                        || constructor.isAnnotatedWith("jakarta.inject.Inject"));
                if (!chosen) {
                    events.add(SimpleConditionEvent.violated(type, type.getDescription() + " has "
                            + constructors.size() + " constructors, none @Autowired and none without parameters"));
                }
            }
        };
    }

    /** What a method calls, by name or by handing on a method reference: list.forEach(this::send) calls send too. */
    static List<JavaCodeUnitAccess<?>> calls(JavaCodeUnit method) {
        return Stream.<JavaCodeUnitAccess<?>>concat(method.getMethodCallsFromSelf().stream(),
                method.getMethodReferencesFromSelf().stream()).toList();
    }

    static Optional<JavaMethod> target(JavaCodeUnitAccess<?> call) {
        return call.getTarget().resolveMember().filter(JavaMethod.class::isInstance).map(JavaMethod.class::cast);
    }

    /** In a lambda, or a method reference handed to the TransactionTemplate itself, which passes it a status. */
    static boolean inACallback(JavaCodeUnitAccess<?> call) {
        return call.isDeclaredInLambda()
                || (call instanceof JavaMethodReference && call.getTarget().getRawParameterTypes().stream()
                        .anyMatch(type -> type.isAssignableTo("org.springframework.transaction.TransactionStatus")));
    }

    static ArchCondition<JavaMethod> notCallRemoteClientsInsideATransaction() {
        return new ArchCondition<>("not call a remote client inside a transaction") {
            @Override
            public void check(JavaMethod method, ConditionEvents events) {
                for (JavaCodeUnitAccess<?> call : callsInATransaction(method, runsInATransaction(method))) {
                    if (remote(call)) {
                        events.add(SimpleConditionEvent.violated(call, call.getDescription()
                                + " is a remote call inside a transaction"));
                    } else if (makesARemoteCall(call)) {
                        events.add(SimpleConditionEvent.violated(call, call.getDescription()
                                + ", which makes a remote call, inside a transaction"));
                    }
                }
            }
        };
    }

    static boolean makesARemoteCall(JavaCodeUnitAccess<?> call) {
        return target(call).filter(REMOTE_CALLERS::contains).isPresent();
    }

    /** All calls of a method that is @Transactional, or the ones in its TransactionTemplate callbacks. */
    static List<JavaCodeUnitAccess<?>> callsInATransaction(JavaMethod method, boolean annotated) {
        int transactionStarts = method.getMethodCallsFromSelf().stream()
                .filter(CodeRulesSupport::opensATransaction)
                .mapToInt(JavaCodeUnitAccess::getLineNumber)
                .min()
                .orElse(Integer.MAX_VALUE);
        return inOrder(method).stream()
                .filter(call -> annotated || (inACallback(call) && call.getLineNumber() >= transactionStarts))
                .toList();
    }

    static List<JavaCodeUnitAccess<?>> inOrder(JavaMethod method) {
        return calls(method).stream()
                .sorted(Comparator.<JavaCodeUnitAccess<?>>comparingInt(JavaCodeUnitAccess::getLineNumber)
                        .thenComparing(JavaCodeUnitAccess::getDescription))
                .toList();
    }

    /** One transaction that leads to a call: where it starts, and the methods on the way to the call. */
    record Wait(JavaCodeUnitAccess<?> first, String client, List<JavaMethod> way) {

        String transaction() {
            return "<" + signature(way.get(0)) + ">";
        }

        String steps() {
            return way.stream()
                    .map(step -> step.getOwner().getSimpleName() + "." + step.getName() + "()")
                    .distinct() // a generic interface's method runs through one the compiler adds, with the same name
                    .collect(Collectors.joining(" > "));
        }
    }

    /** A call that matters on the way: the one looked for, or one that runs these methods. */
    record Step(JavaCodeUnitAccess<?> call, List<JavaMethod> runs) {}

    static String signature(JavaMethod method) {
        return method.getOwner().getName() + "." + method.getName() + method.getRawParameterTypes().stream()
                .map(JavaClass::getSimpleName)
                .collect(Collectors.joining(", ", "(", ")"));
    }

    /**
     * What transactionsDontWaitOnRemoteCalls leaves out: a call behind an interface or an abstract class, by Feign,
     * OkHttp, mail or Spring AI, or in a transaction that a superclass or @ApplicationModuleListener starts. One
     * violation per method that makes the call, however many transactions lead to it, since that is what to decide on.
     */
    static ArchCondition<JavaMethod> notReachARemoteSystemInsideATransaction() {
        return notReachInsideATransaction("not reach a remote system inside a transaction",
                CodeRulesSupport::startsATransaction, CodeRulesSupport::waitsForAnotherSystem);
    }

    /** A listener that runs after the commit is where sending belongs; one that runs before it is in the transaction. */
    static ArchCondition<JavaMethod> notSendAMessageInsideATransaction() {
        return notReachInsideATransaction("not send a message inside a transaction",
                method -> {
                    Optional<? extends JavaAnnotation<?>> listener = method.tryGetAnnotationOfType(
                            "org.springframework.transaction.event.TransactionalEventListener");
                    return listener.isPresent()
                            ? enumValue(listener.get(), "phase").equals(Optional.of("BEFORE_COMMIT"))
                            : startsATransaction(method) && !method.isAnnotatedWith(
                                    "org.springframework.modulith.events.ApplicationModuleListener");
                },
                call -> SENDS_A_MESSAGE.matcher(call.getName()).matches()
                        && MESSAGE_SENDERS.stream().anyMatch(call.getTargetOwner()::isAssignableTo));
    }

    /** One violation per method that makes such a call, with the transactions that lead to it. */
    static ArchCondition<JavaMethod> notReachInsideATransaction(
            String description, Predicate<JavaMethod> starts, Predicate<JavaCodeUnitAccess<?>> lookedFor) {
        return new ArchCondition<>(description) {
            private final Map<String, List<Wait>> waits = new TreeMap<>();

            private final Map<JavaMethod, List<Step>> steps = new HashMap<>();

            @Override
            public void init(Collection<JavaMethod> methods) {
                waits.clear();
            }

            @Override
            public void check(JavaMethod method, ConditionEvents events) {
                List<JavaCodeUnitAccess<?>> calls = callsInATransaction(method, starts.test(method));
                if (calls.isEmpty()) {
                    return;
                }
                Set<JavaMethod> reported = methodsTheOtherRuleFollows(method);
                Map<String, Wait> reached = new TreeMap<>();
                Set<JavaMethod> seen = new HashSet<>(Set.of(method));
                Queue<Wait> next = new ArrayDeque<>();
                calls.forEach(call -> next.add(new Wait(call, "", List.of(method))));
                while (!next.isEmpty()) {
                    Wait here = next.remove();
                    JavaMethod last = here.way().get(here.way().size() - 1);
                    for (Step step : last.equals(method) ? List.of(step(here.first())) : stepsOf(last)) {
                        if (!step.runs().isEmpty()) {
                            step.runs().stream().filter(seen::add).forEach(target -> next.add(new Wait(here.first(), "",
                                    Stream.concat(here.way().stream(), Stream.of(target)).toList())));
                        } else if (lookedFor.test(step.call()) && !(remote(step.call()) && reported.contains(last))) {
                            // The last call of a chain such as post().uri().retrieve() names it best.
                            String client = step.call().getTargetOwner().getSimpleName() + "." + step.call().getName() + "()";
                            reached.merge(signature(last), new Wait(here.first(), client, here.way()),
                                    (known, later) -> later.way().size() <= known.way().size() ? later : known);
                        }
                    }
                }
                reached.forEach((caller, wait) -> waits.computeIfAbsent(caller, first -> new ArrayList<>()).add(wait));
            }

            private List<Step> stepsOf(JavaMethod method) {
                return steps.computeIfAbsent(method, from -> inOrder(from).stream()
                        .map(call -> step(call))
                        .filter(step -> !step.runs().isEmpty() || lookedFor.test(step.call()))
                        .toList());
            }

            private Step step(JavaCodeUnitAccess<?> call) {
                return new Step(call, lookedFor.test(call) ? List.of() : methodsThatMayRun(call));
            }

            @Override
            public void finish(ConditionEvents events) {
                waits.forEach((caller, found) -> {
                    List<Wait> shortestFirst = found.stream()
                            .sorted(Comparator.comparingInt((Wait wait) -> wait.way().size()).thenComparing(Wait::transaction))
                            .toList();
                    Wait example = shortestFirst.get(0);
                    List<String> names = shortestFirst.stream().map(Wait::transaction).distinct().toList();
                    events.add(SimpleConditionEvent.violated(example.first(), "Method <" + caller + "> calls "
                            + example.client() + " inside " + names.size() + (names.size() == 1 ? " transaction: " : " transactions: ")
                            + names.stream().limit(MOST_TRANSACTIONS_NAMED).collect(Collectors.joining(", "))
                            + (names.size() > MOST_TRANSACTIONS_NAMED ? ", and more" : "") + ". One way there, from "
                            + example.first().getSourceCodeLocation() + ": " + example.steps()));
                });
            }
        };
    }

    /** Where transactionsDontWaitOnRemoteCalls looks for remote calls: this method's transaction, by the methods it names. */
    static Set<JavaMethod> methodsTheOtherRuleFollows(JavaMethod transaction) {
        List<JavaCodeUnitAccess<?>> calls = callsInATransaction(transaction, runsInATransaction(transaction));
        Set<JavaMethod> followed = new HashSet<>(calls.isEmpty() ? Set.of() : Set.of(transaction));
        Queue<JavaCodeUnitAccess<?>> next = new ArrayDeque<>(calls);
        while (!next.isEmpty()) {
            target(next.remove())
                    .filter(method -> inThisProject(method.getOwner()) && followed.add(method))
                    .ifPresent(method -> next.addAll(calls(method)));
        }
        return followed;
    }

    /**
     * This project's methods behind a call: the one it names, and for an interface or superclass the ones of every class
     * below it. An @Async one runs in the background, and Spring also reads that from the interface method.
     */
    static List<JavaMethod> methodsThatMayRun(JavaCodeUnitAccess<?> call) {
        JavaClass owner = call.getTargetOwner();
        if (!inThisProject(owner)) {
            return List.of();
        }
        return Stream.concat(Stream.of(owner), owner.getAllSubclasses().stream()).flatMap(type -> {
            List<JavaMethod> declared = type.getAllMethods().stream()
                    .filter(method -> method.getName().equals(call.getName())
                            && method.getRawParameterTypes().equals(call.getTarget().getRawParameterTypes()))
                    .toList();
            if (async(type) || declared.stream().anyMatch(method -> async(method) || async(method.getOwner()))) {
                return Stream.empty();
            }
            List<JavaMethod> own = declared.stream().filter(method -> method.getOwner().equals(type)).toList();
            return (own.isEmpty() ? declared : own).stream();
        }).distinct().sorted(Comparator.comparing(JavaMethod::getFullName)).toList();
    }

    static boolean async(HasAnnotations<?> declared) {
        return declared.isMetaAnnotatedWith("org.springframework.scheduling.annotation.Async");
    }

    static boolean waitsForAnotherSystem(JavaCodeUnitAccess<?> call) {
        JavaClass owner = call.getTargetOwner();
        return (remote(call) && !(owner.getPackageName().equals("java.net.http") && call.getName().equals("sendAsync")))
                || owner.isMetaAnnotatedWith("org.springframework.cloud.openfeign.FeignClient")
                || WAITING_CLIENTS.entrySet().stream().anyMatch(client -> owner.isAssignableTo(client.getKey())
                        && client.getValue().matcher(call.getName()).matches());
    }

    /**
     * A TransactionTemplate.execute or executeWithoutResult call. ArchUnit puts a lambda's calls on the method
     * that declares it, so the calls made in a lambda of that method count as inside the transaction, unless the
     * lambda sits above the first such call: a callback's body can't start before the call that receives it.
     */
    static boolean opensATransaction(JavaCodeUnitAccess<?> call) {
        return call.getTargetOwner().isAssignableTo("org.springframework.transaction.support.TransactionOperations")
                && call.getName().startsWith("execute");
    }

    static boolean transactional(JavaMethod method) {
        Predicate<String> annotated = name -> method.isAnnotatedWith(name)
                || (method.getModifiers().contains(JavaModifier.PUBLIC) && method.getOwner().isAnnotatedWith(name));
        return TRANSACTIONAL.stream().anyMatch(annotated);
    }

    /** Whether @Transactional, on the method or else on its class, starts or joins a transaction for its body. */
    static boolean runsInATransaction(JavaMethod method) {
        return runsInATransaction(method, List.of(method.getOwner()));
    }

    /** The same, also for @Transactional on a superclass, and for the transaction of an @ApplicationModuleListener. */
    static boolean startsATransaction(JavaMethod method) {
        return runsInATransaction(method, method.getOwner().getClassHierarchy())
                || method.tryGetAnnotationOfType("org.springframework.modulith.events.ApplicationModuleListener")
                        .filter(CodeRulesSupport::asksForATransaction)
                        .isPresent();
    }

    static boolean asksForATransaction(JavaAnnotation<?> annotation) {
        return propagation(annotation).filter(NO_TRANSACTION::contains).isEmpty();
    }

    static boolean runsInATransaction(JavaMethod method, List<JavaClass> types) {
        return TRANSACTIONAL.stream().anyMatch(type -> {
            Optional<? extends JavaAnnotation<?>> declared =
                    method.isAnnotatedWith(type) || !method.getModifiers().contains(JavaModifier.PUBLIC)
                            ? method.tryGetAnnotationOfType(type)
                            : types.stream().flatMap(owner -> owner.tryGetAnnotationOfType(type).stream()).findFirst();
            return declared.filter(CodeRulesSupport::asksForATransaction).isPresent();
        });
    }

    /** A call on Spring's or the JDK's HTTP clients, an HTTP interface, or an AWS SDK client. */
    static boolean remote(JavaCodeUnitAccess<?> call) {
        JavaClass owner = call.getTargetOwner();
        return ((REMOTE_CLIENT_PACKAGES.contains(owner.getPackageName())
                                || owner.isAssignableTo("software.amazon.awssdk.core.SdkClient"))
                        && maySend(call))
                || owner.isMetaAnnotatedWith("org.springframework.web.service.annotation.HttpExchange")
                || target(call)
                        .filter(target -> target.isMetaAnnotatedWith(
                                "org.springframework.web.service.annotation.HttpExchange"))
                        .isPresent();
    }

    static boolean maySend(JavaCodeUnitAccess<?> call) {
        JavaClass owner = call.getTargetOwner();
        return !owner.isAssignableTo(Throwable.class)
                && !SENDS_NOTHING.matcher(owner.getName() + "." + call.getName()).matches();
    }

    static Set<JavaMethod> remoteCallers() {
        Set<JavaMethod> callers = new HashSet<>();
        boolean grew = true;
        while (grew) {
            grew = false;
            for (JavaClass type : MAIN) {
                for (JavaMethod method : type.getMethods()) {
                    if (!callers.contains(method) && calls(method).stream().anyMatch(call -> remote(call)
                            || target(call).filter(callers::contains).isPresent())) {
                        callers.add(method);
                        grew = true;
                    }
                }
            }
        }
        return callers;
    }

    /**
     * create() and new RestTemplate() can't take timeouts. The static builder() can, so it counts only when the
     * class never sets a request factory or connector, which is where its timeouts would go.
     */
    static ArchCondition<JavaClass> buildHttpClientsWithTimeouts() {
        return new ArchCondition<>("build HTTP clients with timeouts") {
            @Override
            public void check(JavaClass javaClass, ConditionEvents events) {
                boolean setsTimeouts = javaClass.getMethodCallsFromSelf().stream()
                        .map(call -> call.getTarget().getName())
                        .anyMatch(name -> name.equals("requestFactory") || name.equals("clientConnector"));
                for (JavaMethodCall call : javaClass.getMethodCallsFromSelf()) {
                    String owner = call.getTargetOwner().getName();
                    String name = call.getTarget().getName();
                    boolean client = owner.equals("org.springframework.web.client.RestClient")
                            || owner.equals("org.springframework.web.reactive.function.client.WebClient");
                    if (client && (name.equals("create") || (name.equals("builder") && !setsTimeouts))) {
                        events.add(SimpleConditionEvent.violated(call, call.getDescription()));
                    }
                }
                javaClass.getConstructorCallsFromSelf().stream()
                        .filter(call -> call.getTargetOwner().getName().equals("org.springframework.web.client.RestTemplate")
                                && call.getTarget().getRawParameterTypes().isEmpty())
                        .forEach(call -> events.add(SimpleConditionEvent.violated(call, call.getDescription())));
            }
        };
    }

    static ArchCondition<JavaMember> beLazyIfToOne() {
        return new ArchCondition<>("be lazy if @ManyToOne or @OneToOne") {
            @Override
            public void check(JavaMember member, ConditionEvents events) {
                for (String association : TO_ONE) {
                    member.tryGetAnnotationOfType(association)
                            .filter(annotation -> !enumValue(annotation, "fetch").equals(Optional.of("LAZY")))
                            .ifPresent(annotation -> events.add(SimpleConditionEvent.violated(member,
                                    member.getDescription() + " is @" + simpleName(association)
                                            + " without fetch = LAZY")));
                }
            }
        };
    }

    static ArchCondition<JavaField> beStoredByNameIfPersistentEnums() {
        return new ArchCondition<>("be stored by name if a persistent enum") {
            @Override
            public void check(JavaField field, ConditionEvents events) {
                JavaClass owner = field.getOwner();
                boolean persistent = owner.isAnnotatedWith("jakarta.persistence.Entity")
                        || owner.isAnnotatedWith("jakarta.persistence.Embeddable")
                        || owner.isAnnotatedWith("jakarta.persistence.MappedSuperclass");
                if (!persistent
                        || field.getModifiers().contains(JavaModifier.STATIC)
                        || field.getModifiers().contains(JavaModifier.TRANSIENT)
                        || CONVERTED.stream().anyMatch(field::isAnnotatedWith)
                        || convertedByItsType(field)
                        || field.getType().getAllInvolvedRawTypes().stream().noneMatch(JavaClass::isEnum)) {
                    return;
                }
                boolean byName = field.tryGetAnnotationOfType("jakarta.persistence.Enumerated")
                        .flatMap(annotation -> enumValue(annotation, "value"))
                        .filter("STRING"::equals)
                        .isPresent();
                if (!byName) {
                    events.add(SimpleConditionEvent.violated(field,
                            field.getDescription() + " stores the enum by position"));
                }
            }
        };
    }

    /** JPA leaves out a field with @Enumerated, whatever converter its type has. */
    static boolean convertedByItsType(JavaField field) {
        return CONVERTED_TYPES.contains(field.getType().getName())
                && !field.isAnnotatedWith("jakarta.persistence.Enumerated");
    }

    /**
     * What each @Converter(autoApply = true) converts, which JPA uses for every field of that type: a type
     * argument of its AttributeConverter, or of the project's own base class, which may order them differently.
     */
    static Set<String> convertedTypes() {
        return MAIN.stream()
                .filter(type -> type.tryGetAnnotationOfType("jakarta.persistence.Converter")
                        .flatMap(annotation -> annotation.get("autoApply"))
                        .filter(Boolean.TRUE::equals)
                        .isPresent())
                .flatMap(type -> Stream.concat(type.getInterfaces().stream(), type.getSuperclass().stream()))
                .filter(JavaParameterizedType.class::isInstance)
                .filter(type -> type.toErasure().isAssignableTo("jakarta.persistence.AttributeConverter"))
                .flatMap(type -> ((JavaParameterizedType) type).getActualTypeArguments().stream())
                .map(JavaType::getName)
                .collect(Collectors.toSet());
    }

    /** Empty when the attribute isn't set and its default can't be read, which for these means the default. */
    static Optional<String> enumValue(JavaAnnotation<?> annotation, String attribute) {
        return annotation.get(attribute)
                .filter(JavaEnumConstant.class::isInstance)
                .map(value -> ((JavaEnumConstant) value).name());
    }

    /**
     * Through the proxy, the callee's @Transactional would only have joined the caller's transaction, so skipping it
     * changes nothing. Any other attribute (a new transaction, an isolation, a rollback rule, another manager) the
     * caller doesn't have too, or a writer called from a read-only transaction, still counts as skipped. A private
     * method has the transactions of the methods that call it.
     */
    static boolean joinsTheCallersTransaction(JavaCodeUnit caller, JavaMethod callee) {
        return joinsTheCallersTransaction(caller, callee, new HashSet<>());
    }

    static boolean joinsTheCallersTransaction(JavaCodeUnit caller, JavaMethod callee, Set<JavaCodeUnit> seen) {
        if (!(caller instanceof JavaMethod method)) {
            return false;
        }
        if (!transactional(method)) {
            seen.add(method);
            List<JavaCodeUnit> callers = method.getAccessesToSelf().stream().map(JavaAccess::getOrigin)
                    .filter(origin -> !seen.contains(origin)).distinct().toList();
            return method.getModifiers().contains(JavaModifier.PRIVATE) && !callers.isEmpty()
                    && callers.stream().allMatch(origin -> joinsTheCallersTransaction(origin, callee, seen));
        }
        if (TRANSACTIONAL.stream().anyMatch(type -> sameSettings(method, callee, type))) {
            return true;
        }
        boolean callerReadOnly = readOnly(method.isAnnotatedWith(TRANSACTIONAL.get(0))
                ? method.tryGetAnnotationOfType(TRANSACTIONAL.get(0)).flatMap(CodeRulesSupport::readOnlyFlag)
                : method.getOwner().tryGetAnnotationOfType(TRANSACTIONAL.get(0)).flatMap(CodeRulesSupport::readOnlyFlag));
        return TRANSACTIONAL.stream()
                .flatMap(type -> callee.tryGetAnnotationOfType(type).stream())
                .allMatch(annotation -> joins(annotation, callerReadOnly));
    }

    static boolean sameSettings(JavaMethod caller, JavaMethod callee, String type) {
        Optional<? extends JavaAnnotation<?>> own = caller.isAnnotatedWith(type) ? caller.tryGetAnnotationOfType(type)
                : caller.getOwner().tryGetAnnotationOfType(type);
        return own.isPresent() && callee.tryGetAnnotationOfType(type)
                .filter(annotation -> !propagation(annotation).map(NEW_TRANSACTION::contains).orElse(false))
                .filter(annotation -> annotation.getProperties().keySet().equals(own.get().getProperties().keySet())
                        && annotation.getProperties().entrySet().stream().allMatch(setting -> Objects.deepEquals(
                                setting.getValue(), own.get().getProperties().get(setting.getKey()))))
                .isPresent();
    }

    static boolean joins(JavaAnnotation<?> annotation, boolean callerReadOnly) {
        boolean onlyJoinsOrReads = annotation.getProperties().keySet().stream()
                .filter(name -> annotation.tryGetExplicitlyDeclaredProperty(name).isPresent())
                .allMatch(name -> name.equals(propagationAttribute(annotation)) || name.equals("readOnly"));
        return onlyJoinsOrReads
                && propagation(annotation).map(JOINING_PROPAGATIONS::contains).orElse(true)
                && (!callerReadOnly || readOnly(readOnlyFlag(annotation)));
    }

    static Optional<String> propagation(JavaAnnotation<?> annotation) {
        return enumValue(annotation, propagationAttribute(annotation));
    }

    static String propagationAttribute(JavaAnnotation<?> annotation) {
        return annotation.getRawType().getName().equals(TRANSACTIONAL.get(1)) ? "value" : "propagation";
    }

    static Optional<Object> readOnlyFlag(JavaAnnotation<?> annotation) {
        return annotation.tryGetExplicitlyDeclaredProperty("readOnly");
    }

    static boolean readOnly(Optional<Object> flag) {
        return flag.filter(Boolean.TRUE::equals).isPresent();
    }

    static String simpleName(String annotation) {
        return annotation.substring(annotation.lastIndexOf('.') + 1);
    }

    /** A call in a lambda of a method that uses a TransactionTemplate, to a method that would only have joined it. */
    static boolean joinsATransactionStartedInCode(JavaCodeUnitAccess<?> self, JavaMethod callee) {
        return inACallback(self)
                && self.getOrigin().getMethodCallsFromSelf().stream()
                        .anyMatch(call -> call.getTargetOwner()
                                .isAssignableTo("org.springframework.transaction.support.TransactionOperations"))
                && TRANSACTIONAL.stream()
                        .flatMap(type -> callee.tryGetAnnotationOfType(type).stream())
                        .allMatch(annotation -> joins(annotation, false));
    }

    /** An overload of an @Async method already runs on the executor when the first one, on the same one, calls it. */
    static boolean asyncOverload(JavaCodeUnit caller, JavaMethod callee, String async) {
        return caller.getName().equals(callee.getName())
                && caller.tryGetAnnotationOfType(async).map(annotation -> annotation.get("value"))
                        .equals(callee.tryGetAnnotationOfType(async).map(annotation -> annotation.get("value")));
    }

    static Optional<String> skippedAnnotation(JavaClass owner, JavaCodeUnitAccess<?> call, JavaMethod method) {
        JavaCodeUnit caller = call.getOrigin();
        return APPLIED_BY_PROXY.stream()
                .filter(method::isAnnotatedWith)
                .filter(annotation ->
                        !annotation.endsWith(".Transactional") || !joinsTheCallersTransaction(caller, method)
                                && !joinsATransactionStartedInCode(call, method))
                .filter(annotation -> !annotation.endsWith(".Async") || !asyncOverload(caller, method, annotation))
                .findFirst()
                .or(() -> method.getModifiers().contains(JavaModifier.PUBLIC)
                        ? APPLIED_BY_PROXY_ON_CLASS.stream().filter(owner::isAnnotatedWith).findFirst()
                        : Optional.empty());
    }
}
