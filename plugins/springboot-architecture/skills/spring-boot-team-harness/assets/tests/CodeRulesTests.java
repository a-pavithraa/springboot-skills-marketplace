package {{TEST_PACKAGE}};

import static com.tngtech.archunit.base.DescribedPredicate.not;
import static com.tngtech.archunit.core.domain.JavaClass.Predicates.assignableTo;
import static com.tngtech.archunit.core.domain.properties.CanBeAnnotated.Predicates.metaAnnotatedWith;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.classes;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.fields;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.members;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.methods;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.noClasses;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.noFields;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.noMembers;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.noMethods;
import static com.tngtech.archunit.library.GeneralCodingRules.NO_CLASSES_SHOULD_ACCESS_STANDARD_STREAMS;
import static {{TEST_PACKAGE}}.CodeRulesSupport.*;
import static {{TEST_PACKAGE}}.RuleChoices.chosen;

import com.tngtech.archunit.base.DescribedPredicate;
import com.tngtech.archunit.core.domain.JavaMethodCall;
import java.util.Set;
import org.junit.jupiter.api.Test;

/**
 * Mistakes that compile, pass most tests, and break at runtime or on the next upgrade. Each failure message says
 * how to fix it. On a codebase that baseline.py recorded, the violations it found in src/test/resources/archunit_store
 * are tolerated; new ones fail, and fixed ones drop out of the record. Without that record every violation fails, and
 * so does every violation of a rule added after baseline.py ran, until it runs again: ArchUnit would otherwise record
 * a new rule's violations on its first run, including the ones a change in progress just added.
 */
@SuppressWarnings("NullAway")
class CodeRulesTests {

    static final String BASE_PACKAGE = "{{BASE_PACKAGE}}";

    @Test
    void proxiedMethodsAreNotCalledFromTheirOwnClass() {
        chosen("CodeRulesTests.proxiedMethodsAreNotCalledFromTheirOwnClass", classes()
                .should(notCallTheirOwnProxiedMethods())
                .because("the call skips the proxy, so the annotation does nothing. Move the method to another "
                        + "bean and inject it")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void controllersDontStartTransactions() {
        chosen("CodeRulesTests.controllersDontStartTransactions", noMethods()
                .that()
                .areDeclaredInClassesThat(metaAnnotatedWith("org.springframework.stereotype.Controller"))
                .should()
                .beAnnotatedWith("org.springframework.transaction.annotation.Transactional")
                .orShould()
                .beAnnotatedWith("jakarta.transaction.Transactional")
                .because("transactions belong in the service the controller calls. Move @Transactional there")
                .allowEmptyShould(true))
                .check(MAIN);
        chosen("CodeRulesTests.controllersDontStartTransactions", noClasses()
                .that(metaAnnotatedWith("org.springframework.stereotype.Controller"))
                .should()
                .beAnnotatedWith("org.springframework.transaction.annotation.Transactional")
                .orShould()
                .beAnnotatedWith("jakarta.transaction.Transactional")
                .because("on a class, it makes every endpoint transactional. Move @Transactional to the service "
                        + "the controller calls")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void controllersDontUseRepositories() {
        chosen("CodeRulesTests.controllersDontUseRepositories", noClasses()
                .that(metaAnnotatedWith("org.springframework.stereotype.Controller"))
                .should()
                .dependOnClassesThat(REPOSITORIES_OR_DATABASE_CLIENTS)
                .because("business rules and transactions live in services. Call a service instead")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void controllersDontExposeEntities() {
        chosen("CodeRulesTests.controllersDontExposeEntities", methods()
                .that()
                .areMetaAnnotatedWith("org.springframework.web.bind.annotation.RequestMapping")
                .should(notTakeOrReturnEntities())
                .because("an entity in the API exposes every column, lets a request set any of them, ties the API to "
                        + "the schema, and fails on lazy associations. Take and return a record, and map it in the "
                        + "service")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void manyToManyAssociationsAreSets() {
        chosen("CodeRulesTests.manyToManyAssociationsAreSets", fields()
                .that()
                .areAnnotatedWith("jakarta.persistence.ManyToMany")
                .should()
                .haveRawType(assignableTo(Set.class))
                .because("with a List, removing one element deletes every join row of the owner and inserts the "
                        + "others again. Use a Set, such as a LinkedHashSet to keep the order")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void resilienceAnnotationsAreSwitchedOn() {
        chosen("CodeRulesTests.resilienceAnnotationsAreSwitchedOn", classes()
                .should(haveTheirAnnotationsSwitchedOn("resilience annotations", RESILIENCE))
                .because("@Retryable and @ConcurrencyLimit do nothing until @EnableResilientMethods is on a "
                        + "@Configuration class. Add it")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void asyncAndSchedulingAreSwitchedOn() {
        chosen("CodeRulesTests.asyncAndSchedulingAreSwitchedOn", classes()
                .should(haveTheirAnnotationsSwitchedOn("@Async and @Scheduled annotations", ASYNC_AND_SCHEDULING))
                .because("@Async runs the method on the caller's thread, and @Scheduled never runs it, until "
                        + "@EnableAsync or @EnableScheduling is on a @Configuration class. Add it")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void proxiedMethodsCanBeIntercepted() {
        chosen("CodeRulesTests.proxiedMethodsCanBeIntercepted", methods()
                .should(beInterceptableIfProxied())
                .because("the proxy can't intercept a private, final or static method, so the annotation does "
                        + "nothing. Make the method public and not final, or move the annotation to one that is")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void exceptionsGoToTheLogger() {
        chosen("CodeRulesTests.exceptionsGoToTheLogger", noClasses()
                .should()
                .callMethodWhere(DescribedPredicate.<JavaMethodCall>describe(
                        "target name 'printStackTrace'", // names the rule's record, so it stays as it was
                        call -> call.getName().equals("printStackTrace") && !writesToAString(call)))
                .because("printStackTrace skips log levels and the trace id, so the failure can't be found. "
                        + "Log it with org.slf4j.Logger")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void catchAllHandlersKeepTheExceptionServerSide() {
        chosen("CodeRulesTests.catchAllHandlersKeepTheExceptionServerSide", methods()
                .that()
                .areMetaAnnotatedWith("org.springframework.web.bind.annotation.ExceptionHandler")
                .should(notReadTheMessageOfACatchAll())
                .because("the message of an unexpected exception holds internals and can hold personal data, and "
                        + "logging only the message drops the stack trace. Return a generic ProblemDetail, and "
                        + "keep the exception and its cause in the server log")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void catchAllHandlersLeaveSpringErrorsTheirStatus() {
        chosen("CodeRulesTests.catchAllHandlersLeaveSpringErrorsTheirStatus", methods()
                .that()
                .areMetaAnnotatedWith("org.springframework.web.bind.annotation.ExceptionHandler")
                .should(beDeclaredWhereSpringAnswersItsOwnErrors())
                .because("Spring MVC answers its own errors with a 4xx, and a catch-all can turn each one the class "
                        + "doesn't list into a 500: an unreadable body or a wrong parameter type, and with Exception or "
                        + "Throwable also an unknown path or a wrong method. Extend ResponseEntityExceptionHandler, which "
                        + "answers them with their own status before the catch-all sees them, unless the class keeps "
                        + "their status another way")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void exceptionHandlersLiveInControllerAdvice() {
        chosen("CodeRulesTests.exceptionHandlersLiveInControllerAdvice", methods()
                .that()
                .areMetaAnnotatedWith("org.springframework.web.bind.annotation.ExceptionHandler")
                .should()
                .beDeclaredInClassesThat(CONTROLLER_ADVICE)
                .because("a handler in a controller maps every exception of its type to one status, so an upstream "
                        + "outage reads as a client error and skips the application's own mapping. Move it to the "
                        + "@RestControllerAdvice")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void timeComesFromAClock() {
        chosen("CodeRulesTests.timeComesFromAClock", noClasses()
                .that()
                .areNotMetaAnnotatedWith("org.springframework.context.annotation.Configuration")
                .should()
                .callMethodWhere(READS_THE_SYSTEM_CLOCK)
                .because("a test can't set the time this code sees. Inject a java.time.Clock bean, declared in a "
                        + "@Configuration class, and pass it to now(clock)")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void httpClientsComeFromTheBuilder() {
        chosen("CodeRulesTests.httpClientsComeFromTheBuilder", classes()
                .should(buildHttpClientsWithTimeouts())
                .because("a client built this way has no connect or read timeout, so a slow server holds the "
                        + "caller's thread, and it skips Boot's metrics and tracing. Build it from the injected "
                        + "RestClient.Builder or WebClient.Builder, with timeouts in spring.http.clients.*")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void transactionsDontWaitOnRemoteCalls() {
        chosen("CodeRulesTests.transactionsDontWaitOnRemoteCalls", methods()
                .should(notCallRemoteClientsInsideATransaction())
                .because("the transaction holds a database connection for as long as the remote call takes, so a "
                        + "slow server drains the connection pool. Make the call before or after the transaction, "
                        + "in a method without @Transactional, outside the TransactionTemplate callback")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    /**
     * Only reported, unless the team sets it to error: which class runs behind an interface, and whether a call is made
     * at all, such as one that fills a cache, can't be read from the code.
     */
    @Test
    void transactionsDontReachRemoteCalls() {
        chosen("CodeRulesTests.transactionsDontReachRemoteCalls", methods()
                .should(notReachARemoteSystemInsideATransaction())
                .because("a transaction may hold its database connection while another system answers, so a slow "
                        + "server can drain the connection pool. Follow the calls named here: if they really happen, "
                        + "make the remote call before or after the transaction")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    /** Only reported, like the rule above: a sender that joins the transaction, or an outbox, makes the same call safe. */
    @Test
    void messagesWaitForTheCommit() {
        chosen("CodeRulesTests.messagesWaitForTheCommit", methods()
                .should(notSendAMessageInsideATransaction())
                .because("the message can arrive before the transaction commits, so whoever reads it doesn't find the "
                        + "rows yet, and a rollback leaves a message about nothing. Publish an event and send the "
                        + "message from a listener that runs after the commit, or store it with the rows in an outbox "
                        + "if it must not get lost. A sender that waits for this commit, such as a transacted session "
                        + "Spring synchronizes with it, is fine")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void toOneAssociationsAreLazy() {
        chosen("CodeRulesTests.toOneAssociationsAreLazy", members()
                .should(beLazyIfToOne())
                .because("@ManyToOne and @OneToOne load the associated row with every query by default, one query "
                        + "per row for a list. Set fetch = FetchType.LAZY, and fetch the association in the query "
                        + "that needs it")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void enumColumnsAreStoredByName() {
        chosen("CodeRulesTests.enumColumnsAreStoredByName", fields()
                .should(beStoredByNameIfPersistentEnums())
                .because("without @Enumerated(EnumType.STRING) the column holds the constant's position, so adding "
                        + "or reordering a constant changes what existing rows mean. Add @Enumerated(EnumType.STRING), "
                        + "with a migration that converts existing values")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void servicesDontUseHttpTypes() {
        chosen("CodeRulesTests.servicesDontUseHttpTypes", noClasses()
                .that(metaAnnotatedWith("org.springframework.stereotype.Service"))
                .should()
                .dependOnClassesThat()
                .haveFullyQualifiedName("org.springframework.web.server.ResponseStatusException")
                .orShould()
                .dependOnClassesThat()
                .resideInAPackage("jakarta.servlet..")
                .because("the service then answers in HTTP terms, which breaks when a listener or a scheduled job "
                        + "calls it. Throw the project's own exception and map it to a status in the "
                        + "@RestControllerAdvice; pass request values in as parameters")
                .allowEmptyShould(true))
                .check(MAIN);
        chosen("CodeRulesTests.servicesDontUseHttpTypes", noMethods()
                .that()
                .areDeclaredInClassesThat(metaAnnotatedWith("org.springframework.stereotype.Service"))
                .should()
                .haveRawReturnType("org.springframework.http.ResponseEntity")
                .because("status codes and headers belong to the controller. Return the result, and build the "
                        + "ResponseEntity in the controller")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void oldCodeIsDeletedNotDeprecated() {
        chosen("CodeRulesTests.oldCodeIsDeletedNotDeprecated", noClasses()
                .should()
                .beAnnotatedWith(Deprecated.class)
                .because("nothing outside this repository calls it. Update every caller in this change and delete "
                        + "the old code. To retire an endpoint, deprecate the controller method")
                .allowEmptyShould(true))
                .check(MAIN);
        chosen("CodeRulesTests.oldCodeIsDeletedNotDeprecated", noMembers()
                .that()
                .areDeclaredInClassesThat(not(metaAnnotatedWith("org.springframework.stereotype.Controller")))
                .should()
                .beAnnotatedWith(Deprecated.class)
                .because("nothing outside this repository calls it. Update every caller in this change and delete "
                        + "the old code")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void dependenciesAreInjectedThroughConstructors() {
        chosen("CodeRulesTests.dependenciesAreInjectedThroughConstructors", noFields()
                .should()
                .beAnnotatedWith("org.springframework.beans.factory.annotation.Autowired")
                .because("a final field set in the constructor can't be null and works in plain unit tests. "
                        + "Take the dependency as a constructor parameter")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void beansHaveAConstructorSpringCanChoose() {
        chosen("CodeRulesTests.beansHaveAConstructorSpringCanChoose", classes()
                .that()
                .areMetaAnnotatedWith(COMPONENT)
                .and()
                .areNotMetaAnnotatedWith(CONFIGURATION_PROPERTIES)
                .should(haveAConstructorSpringCanChoose())
                .because("Spring can't pick one of several constructors when none is marked @Autowired and none "
                        + "takes no parameters, so the context fails to start, and a test that builds the class "
                        + "with new passes. Keep one constructor, or mark the one Spring should use @Autowired")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void codeLogsInsteadOfPrinting() {
        chosen("CodeRulesTests.codeLogsInsteadOfPrinting", NO_CLASSES_SHOULD_ACCESS_STANDARD_STREAMS
                .because("output on System.out or System.err skips log levels and structured logging. Use an "
                        + "org.slf4j.Logger")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void jsonUsesJackson3() {
        chosen("CodeRulesTests.jsonUsesJackson3", noClasses()
                .should()
                .dependOnClassesThat()
                .resideInAnyPackage("com.fasterxml.jackson.databind..", "com.fasterxml.jackson.core..")
                .because("Spring Boot 4 configures Jackson 3 and ignores Jackson 2 customizers, serializers and "
                        + "ObjectMappers. Use tools.jackson.databind and tools.jackson.core; annotations stay in "
                        + "com.fasterxml.jackson.annotation")
                .allowEmptyShould(true))
                .check(productionAndTests());
    }

    @Test
    void nullnessUsesJSpecify() {
        chosen("CodeRulesTests.nullnessUsesJSpecify", noClasses()
                .should()
                .dependOnClassesThat()
                .haveFullyQualifiedName("org.springframework.lang.Nullable")
                .orShould()
                .dependOnClassesThat()
                .haveFullyQualifiedName("org.springframework.lang.NonNull")
                .because("Spring Framework 7 deprecates its own nullness annotations and NullAway checks JSpecify's. "
                        + "Use org.jspecify.annotations.Nullable")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void testsUseJUnit5() {
        chosen("CodeRulesTests.testsUseJUnit5", noClasses()
                .should()
                .dependOnClassesThat()
                .resideInAnyPackage("org.junit", "org.junit.runner..", "org.junit.rules..")
                .because("Spring Boot runs only JUnit Jupiter, so a JUnit 4 test is silently skipped. Use "
                        + "org.junit.jupiter.api and AssertJ")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void testsAreNotDisabled() {
        chosen("CodeRulesTests.testsAreNotDisabled", noClasses()
                .should()
                .beAnnotatedWith("org.junit.jupiter.api.Disabled")
                .because("a disabled test keeps the build green while it checks nothing. Fix the test or delete it")
                .allowEmptyShould(true))
                .check(testClasses());
        chosen("CodeRulesTests.testsAreNotDisabled", noMethods()
                .should()
                .beAnnotatedWith("org.junit.jupiter.api.Disabled")
                .because("a disabled test keeps the build green while it checks nothing. Fix the test or delete it")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void testsWaitForWhatTheyNeed() {
        chosen("CodeRulesTests.testsWaitForWhatTheyNeed", methods()
                .that(TEST_METHODS)
                .should(notSleep())
                .because("a test that sleeps guesses how long the work takes: too short and it fails at random, too "
                        + "long and every run waits (deslop-please: time-in-test). Wait for the thing itself: join the "
                        + "future, poll with Awaitility until the condition holds, or pass a Clock the test sets. A "
                        + "helper that polls a condition with a deadline passes")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void unitTestsRunTheirOwnModulesServices() {
        chosen("CodeRulesTests.unitTestsRunTheirOwnModulesServices", fields()
                .that()
                .areAnnotatedWith("org.mockito.Mock")
                .should(notMockAServiceOfTheirOwnModule())
                .because("a test that mocks another service of its own module tests the module in pieces: every "
                        + "refactor between the two breaks it, and a bug in how they call each other goes untested "
                        + "(test at the module's interface, not past it). Construct the real service with its own "
                        + "boundaries mocked, or test both through the module's entry point. Mock boundaries only: "
                        + "clients, gateways, repositories, event publishers and other modules' services")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void testsLeaveTheContextClean() {
        chosen("CodeRulesTests.testsLeaveTheContextClean", classes()
                .should(notDirtyTheContext())
                .because("@DirtiesContext throws the Spring context away, so the next test class builds the whole "
                        + "application again. Leave the context as you found it: roll back, delete what the test "
                        + "wrote, or reset the bean it changed. Enabling JMX in a test is the one case Spring "
                        + "documents for it")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void springTestsTakeContainersFromTheContext() {
        chosen("CodeRulesTests.springTestsTakeContainersFromTheContext", classes()
                .that(SPRING_TESTS)
                .should(notStartTheirOwnContainers())
                .because("a container the test class starts stops when the class ends, while Spring keeps the "
                        + "context that points at it cached, and every such class builds its own context. Declare the "
                        + "container once as a @Bean @ServiceConnection in TestcontainersConfiguration and import that "
                        + "(writing-springboot-tests: testcontainers-configuration.java); a static @Container field, "
                        + "with @ServiceConnection or not, still gives the class a container and a context of its own. "
                        + "A bean container lives as long as its context, so "
                        + "each cached context starts its own: keep the configurations few")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void controllerTestsGoThroughSpringMvc() {
        chosen("CodeRulesTests.controllerTestsGoThroughSpringMvc", noClasses()
                .should()
                .callMethodWhere(BYPASSES_SPRING_MVC)
                .because("a standalone MockMvc calls the controller without the security filters, Boot's JSON "
                        + "settings, validation setup and argument resolvers production uses, so a broken route, a 401 "
                        + "or a date format passes. Use @WebMvcTest(TheController.class) and @MockitoBean the layer "
                        + "below; import the security configuration when the app has one")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void webTestsLoadOnlyTheWebLayer() {
        chosen("CodeRulesTests.webTestsLoadOnlyTheWebLayer", classes()
                .that(SPRING_TESTS)
                .should(notMockTheLayerBelowAController())
                .because("this test starts the whole application and then replaces the services under the "
                        + "controller with mocks, so it costs a full context and still tests only the web layer; each "
                        + "different set of mocks is one more context. Use @WebMvcTest(TheController.class) with the "
                        + "same @MockitoBean fields and the app's security configuration imported. A test that needs "
                        + "the real services and database is an @IntegrationTest with nothing mocked but other systems")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void webSlicesUseTheAppsSecurity() {
        chosen("CodeRulesTests.webSlicesUseTheAppsSecurity", classes()
                .that(SPRING_TESTS)
                .should(importTheAppsSecurity())
                .because("a @WebMvcTest loads SecurityFilterChain types but not the @Configuration class that "
                        + "declares the app's chain, so this test runs Boot's default security, not the app's: a route "
                        + "open to everyone or closed to a role passes either way. @Import the class that declares the "
                        + "SecurityFilterChain bean for this controller's routes; when the chain uses oauth2Login, also "
                        + "give the test a ClientRegistrationRepository (@MockitoBean, or the personas-oidc template)")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void springBootTestsShareOneConfiguration() {
        chosen("CodeRulesTests.springBootTestsShareOneConfiguration", classes()
                .that(SPRING_TESTS)
                .should(notDeclareTheirOwnContextSettings())
                .because("Spring keeps one application context per distinct configuration, and every extra "
                        + "full-application context costs seconds, its own connection pool against the shared database "
                        + "and its own background threads. Take settings from the project's shared test annotation "
                        + "(@IntegrationTest) or base class, and mock only other systems there, once, with "
                        + "@MockitoBean(types = ...): a mock on the shared annotation replaces the real bean in every "
                        + "test that uses it. A full-application test that needs to mock one of this app's own beans is "
                        + "usually a slice or a unit test. A test that uses only repositories goes on the persistence "
                        + "annotation (@PersistenceTest): it loads the data layer alone and rolls each test back. Keep "
                        + "it on @IntegrationTest when it needs a commit: an after-commit listener, REQUIRES_NEW, or "
                        + "rows another thread reads. If a group of tests truly needs different wiring, declare a "
                        + "second composed annotation for it, so the extra context is a named choice")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void integrationTestsCleanUpInsteadOfRollingBack() {
        chosen("CodeRulesTests.integrationTestsCleanUpInsteadOfRollingBack", classes()
                .that(SPRING_TESTS)
                .should(notRollBackAServerTheyCallOverHttp())
                .because("over a real port the server handles each request on its own thread and commits it, so "
                        + "rolling back the test's transaction removes nothing and the next test sees this one's rows. "
                        + "Drop @Transactional; @IntegrationTest resets the database before each test (sql/reset.sql). "
                        + "Assert on the rows this test created, found by their id, not on table counts")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void springTestsHoldTheContextLock() {
        // Never recorded: a recorded race is still a race.
        if (!PARALLEL) {
            return;
        }
        chosen("CodeRulesTests.springTestsHoldTheContextLock", classes()
                .that(SPRING_TESTS)
                .should(holdTheContextLock())
                .because("tests run side by side in this project (junit-platform.properties), and Spring tests share "
                        + "cached contexts, mocks and the database, so they must run one at a time: a @MockitoBean is "
                        + "reset after every test method, so two classes on one context reset each other's mocks; "
                        + "a Spring test "
                        + "running beside another can also have its context paused under it, because Spring registers "
                        + "a class's use of a context only after handing it out. Use the shared test annotation, which "
                        + "holds @ResourceLock(\"spring-context\"), or add that lock")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void testsThatChangeGlobalStateHoldItsLock() {
        // Never recorded: a recorded race is still a race.
        if (!PARALLEL) {
            return;
        }
        chosen("CodeRulesTests.testsThatChangeGlobalStateHoldItsLock", classes()
                .that(DescribedPredicate.describe("hold tests",
                        type -> type.getMethods().stream().anyMatch(TEST_METHODS)))
                .should(holdTheLockOfTheGlobalStateTheyChange())
                .because("it changes state every test in the JVM sees, and tests run side by side here, so another "
                        + "test reads your value. Hold @ResourceLock(Resources.<X>) on the class or method (the "
                        + "shared Spring test annotations hold READ locks on system properties, locale and time zone, "
                        + "and a unit test that reads them holds one too), or inject "
                        + "what you set (a Clock, a Locale, a property) instead. Output capture replaces System.out "
                        + "for the whole JVM, and a SYSTEM_OUT lock protects only tests that take it too, so a test "
                        + "that captures output needs @Isolated")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void testsWaitWithADeadline() {
        chosen("CodeRulesTests.testsWaitWithADeadline", noClasses()
                .should()
                .callMethodWhere(WAITS_FOREVER)
                .because("a test that waits with no deadline hangs the build when the work never finishes, and CI "
                        + "kills it with no message. Give every wait a limit: latch.await(5, SECONDS), "
                        + "future.get(5, SECONDS), thread.join(5000), queue.poll(5, SECONDS), "
                        + "assertThat(future).succeedsWithin(Duration.ofSeconds(5)), or Awaitility's "
                        + "await().atMost(...).until(...) for a state the code reaches later. Awaitility's own default "
                        + "limit is 10 seconds; don't raise it globally")
                .allowEmptyShould(true))
                .check(testClasses());
    }

    @Test
    void requestBodiesAreValidated() {
        chosen("CodeRulesTests.requestBodiesAreValidated", methods()
                .that()
                .areDeclaredInClassesThat(metaAnnotatedWith("org.springframework.stereotype.Controller"))
                .should(validateBodiesThatDeclareConstraints())
                .because("Spring runs the body's constraints only when the parameter is @Valid. Without it the request "
                        + "is bound and the constraints are ignored, so the service gets the value they forbid. Add "
                        + "@Valid to the parameter")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void recordsKeepSecretsOutOfToString() {
        chosen("CodeRulesTests.recordsKeepSecretsOutOfToString", classes()
                .that()
                .areRecords()
                .should(notPrintSecretsInToString())
                .because("a log line or an error message that includes the record prints the credential. Write a "
                        + "toString that leaves it out")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void beansKeepNoCountersOrFlags() {
        chosen("CodeRulesTests.beansKeepNoCountersOrFlags", fields()
                .that()
                .areDeclaredInClassesThat(SINGLETON_BEANS)
                .and()
                .areNotStatic()
                .should(notBeACounterOrFlag())
                .because("a value kept in a bean lives in one instance of the app. With two replicas each has its "
                        + "own: a limit lets through twice as much, a flag changed on one instance stays stale on the "
                        + "other, and a count resets on every deploy. Keep it in the database, in a row the instances "
                        + "share; a metric belongs in a Micrometer MeterRegistry. If it is per-instance by design, "
                        + "such as a warm-up flag, annotate the field with the project's own @PerInstance (any "
                        + "annotation of that name with CLASS or RUNTIME retention) and say why in the pull request")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void transactionsNameTheirManagerWithSeveralDataSources() {
        chosen("CodeRulesTests.transactionsNameTheirManagerWithSeveralDataSources", classes()
                .should(nameTheTransactionManagerIfSeveralDataSources())
                .because("with more than one DataSource bean, @Transactional can't tell which database it guards. "
                        + "Boot creates no TransactionManager when no DataSource is @Primary, so the first "
                        + "transactional call fails; with a @Primary one it creates that database's manager, so a "
                        + "transaction around writes to the other database commits nothing atomically. Set "
                        + "transactionManager = \"...\" on each @Transactional, or declare one TransactionManager "
                        + "bean (or mark one @Primary) and keep the other database free of @Transactional")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void scheduledJobsRunOnOneInstanceAtATime() {
        chosen("CodeRulesTests.scheduledJobsRunOnOneInstanceAtATime", methods()
                .should(beLockedIfTheProjectLocksScheduledJobs())
                .because("the project runs its scheduled jobs under a distributed lock, so a job without one runs on "
                        + "every instance at once: double sends, double reads, and rows two instances both claim. Add "
                        + "@SchedulerLock(name = ..., lockAtMostFor = ...), or take the lock in the method through the "
                        + "LockingTaskExecutor or LockRegistry. If the job's writes claim rows so a second run does "
                        + "nothing, say so to the user")
                .allowEmptyShould(true))
                .check(MAIN);
    }
}
