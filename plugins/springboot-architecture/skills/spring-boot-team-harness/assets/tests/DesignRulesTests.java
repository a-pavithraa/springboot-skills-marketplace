package {{TEST_PACKAGE}};

import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.classes;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.codeUnits;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.methods;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.noClasses;
import static {{TEST_PACKAGE}}.DesignRulesSupport.*;
import static {{TEST_PACKAGE}}.RuleChoices.chosen;

import com.tngtech.archunit.base.DescribedPredicate;
import org.junit.jupiter.api.Test;

/**
 * Structure rules from the design books, checked on the compiled classes: where dependencies may point, what a type
 * may hold, how much a method takes. Each rule names its source and says how to fix the code. Like CodeRulesTests,
 * violations baseline.py recorded in src/test/resources/archunit_store are tolerated and new ones fail.
 */
@SuppressWarnings("NullAway")
class DesignRulesTests {

    static final String BASE_PACKAGE = "{{BASE_PACKAGE}}";

    @Test
    void asyncListenersWaitForTheCommit() {
        chosen("DesignRulesTests.asyncListenersWaitForTheCommit", methods()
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
        chosen("DesignRulesTests.asyncListenersWaitForTheCommit", methods()
                .that()
                .areMetaAnnotatedWith("org.springframework.context.event.EventListener")
                .and()
                .areNotMetaAnnotatedWith("org.springframework.scheduling.annotation.Async")
                .and(LISTEN_TO_THE_PROJECTS_OWN_EVENTS)
                .and(RUN_ON_THE_MULTICASTERS_THREADS)
                .should()
                .beMetaAnnotatedWith("org.springframework.transaction.event.TransactionalEventListener")
                .because("this app's applicationEventMulticaster bean has an executor, so a plain @EventListener runs on "
                        + "another thread: perhaps before the publisher's transaction commits, and what it writes stays "
                        + "when the publisher rolls back. For work that belongs to the publisher's transaction, call a method "
                        + "instead. For work after the commit, use @TransactionalEventListener, which Spring Framework 6.1 "
                        + "and later keep on the publisher's thread; what it writes needs @Transactional(propagation = "
                        + "REQUIRES_NEW). Add fallbackExecution = true if the event is also published outside a transaction")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void threadsComeFromTheExecutor() {
        chosen("DesignRulesTests.threadsComeFromTheExecutor", noClasses()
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
        chosen("DesignRulesTests.parameterListsStayShort", codeUnits()
                .should(takeAtMostMaxParameters())
                .because("a method with more than " + MAX_PARAMETERS + " parameters, or a bean with that many "
                        + "collaborators, does more than one thing (Code Complete, 7.5; Clean Code, ch. 3 and 10). "
                        + "Group the parameters into a record, or split the class by responsibility")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void beansDoMoreThanPassCallsOn() {
        chosen("DesignRulesTests.beansDoMoreThanPassCallsOn", classes()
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
        chosen("DesignRulesTests.domainDependsOnNothingOuter", noClasses()
                .that(CHECKED_DOMAIN)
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
        chosen("DesignRulesTests.innerLayersDontDependOnTheWebLayer", noClasses()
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
    void vendorSdksLiveInOneModule() {
        chosen("DesignRulesTests.vendorSdksLiveInOneModule", classes()
                .should(keepEachVendorSdkInOneModule())
                .because("a vendor's types in several modules tie all of them to that vendor and copy its error "
                        + "handling (Clean Architecture: frameworks are details; Domain-Driven Design: "
                        + "anticorruption layer). Wrap the SDK in one module and expose the project's own types")
                .allowEmptyShould(true))
                .check(MAIN);
    }
}
