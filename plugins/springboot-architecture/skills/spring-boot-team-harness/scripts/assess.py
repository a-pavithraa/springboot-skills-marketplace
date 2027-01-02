#!/usr/bin/env python3
"""Show what the harness would find in a project, without changing the project.

Usage:
    python3 assess.py <project-dir> [--out <dir>] [--days 90] [--no-build] [--measure-contexts] [--random-order [SEED]]
    python3 assess.py <project-dir> --against <report.json> [--check <item,...>]
    python3 assess.py --render <dir>

It checks out the project's last commit in a temporary git clone, applies the harness there and runs baseline.py,
which records what fails today: the classes NullAway rejects, the ArchUnit rule violations and the module-boundary
violations, including those a record in the commit already tolerates. Code already marked @NullUnmarked isn't
reported. Those are the gate findings, and also what adopting the harness would freeze on day one. Uncommitted
changes are not assessed. Then it scans the project's own files for signals no gate checks: comment density,
commented-out code, comments that state a constraint or a workaround, suppressions, how many Spring test contexts
the tests start, and how often each module changed in the last --days days. Tests and background work that only a
reader can judge are listed for the agent under to_read, and count as no finding.

It writes report.json to --out (default: a new folder in the system temp directory) and no page: a rule match is not a
bug, so nothing is shown until the agent has read the code behind it. --no-build skips the clone and the build,
for a quick look at the signals alone. A build that fails leaves the gate findings unknown, not zero: the run says
"Couldn't check", still writes what it could read, and exits 1.
The agent then writes conclusions.json beside report.json: the commit it checked, a verdict for each cause that can
misbehave at runtime and for the five largest (checked: id, bug | real | guarded | false-positive | unknown, why, the
path:line that settles it, and optionally proved: the command run and what it printed), a verdict for the whole
codebase, at most three conclusions (what it saw, why it matters, what isn't known, how to check, and the work items,
findings or rules they rest on), the work items to do first and why, starter questions, and before a first install the
setup it recommends (setup: when to install each part and why, and the steps to adopt it). --render <dir> refuses a file that misses a required cause or names an id or file the
report doesn't have, and otherwise writes report.html with it.

The report groups the findings into causes, what one change fixes, and into work items, one per rule and module; the
page hands causes to an agent with the fix-audit skill. --against <earlier report.json> says what changed since: fixed,
new, accepted, loosened, or no longer checked. --check C-1,W-2 with it
confirms causes or work items on the last commit: it exits 1 unless each has no findings left, no new finding
appeared under its rule or in its modules, and its modules kept all their test methods.
"""

import argparse
import contextlib
import hashlib
import html
import json
import os
import random
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ElementTree
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
MODULITH_STORE = "src/test/resources/modulith_store"
HARNESS_STORE = "src/test/resources/harness_store"
RULE_TESTS = ("CodeRulesTests", "DesignRulesTests", "UnusedCodeTests")
sys.path.insert(0, str(SCRIPTS))
from apply_harness import (AREAS as INSTALLABLE, own_error_prone, DUAL_BUILD_LIMIT, GRADLE_BUILD_FILES, RULE_METHOD,  # noqa: E402
                           RULE_TEST_FILES, YAML_COMMENT, YAML_KEY, always_installed, boot_version_of, build_of, checks_modules, find_application,
                           formatter, gradle_declared, gradle_formatter, gradle_nullaway_mode, GRADLE_SCRIPT, installed_rule_areas, last_install_options, maven_boot_version, module_list, named_modules, no_application,
                           nullaway_mode, nullaway_stays_out, repository_root, rule_area, runs_nullaway)
from baseline import (ARCHUNIT_STORE, BOUNDARY_RULE, CHOICE, EMAIL_IN_LOGS, NEVER_RECORDED, RULE_CHOICES, RULES_RAN,  # noqa: E402
                      TRADE_OFFS, build_folder, declared_rules, java_code, masked, nullaway_only, rule_names, rules_run, test_reports)

AREAS = (*INSTALLABLE, "comments")
# The harness's own tests, timed apart: a suite measured before it was installed didn't run them.
HARNESS_TESTS = {source.stem for source in (SCRIPTS.parent / "assets" / "tests").glob("*Tests.java")}
FIX_AUDIT = "/springboot-architecture:fix-audit"
AREA_ABOUT = {
    "modules": "Spring Modulith boundaries: what each module publishes and which modules may use it.",
    "design": "Shape: short parameter lists, one module per vendor SDK, beans that do "
              "more than pass calls on, no code kept only for tests.",
    "correctness": "Spring and JPA mistakes that compile and then misbehave: self-calls past the proxy, handlers "
                   "outside the advice, secrets in toString, jobs that run on every instance.",
    "null-safety": "NullAway at compile time: nothing dereferences a value that may be null.",
    "tests": "Tests that can fail: JUnit 5, none disabled, no sleeping, no mocking the module's own services.",
    "determinism": "Time from a Clock and threads from the executor, so a test or a replay gives the same answer.",
    "observability": "Logs, traces and metrics the platform measures, and the observability pack.",
    "comments": "Heuristics over comments: workarounds, rules in prose, commented-out code, suppressions.",
}
# Findings that come from no ArchUnit rule: NullAway, Spring Modulith's checks and the comment heuristics.
FIXED_RULES = {
    "NullAway": ("NullAway rejects the class", "NullAway proves at compile time that nothing dereferences a value that "
                 "may be null. Applied, each method it rejects today is marked @NullUnmarked (the whole class when the "
                 "error sits outside a method), so it is skipped until someone annotates it with @Nullable and "
                 "handles the null; the rest of the class and new code are checked from the start."),
    "ModuleBoundariesTests.cycle": ("Modules depend on each other in a cycle", "Neither module can change, be tested "
                                    "or be extracted without the other. Replace a call that needs no answer with an "
                                    "event, declared where it doesn't close the cycle again, or move the shared type "
                                    "to a module that depends on none of them."),
    "ModuleBoundariesTests.dependency": ("A module uses one it isn't allowed to", "allowedDependencies in "
                                         "package-info.java lists which modules each may use, and this crosses a "
                                         "boundary nobody agreed to. Go through the published API or an event, or "
                                         "allow the dependency on purpose."),
    "ModuleBoundariesTests.internal": ("A module reaches into another's internals", "It uses a type the other module "
                                       "doesn't publish, so a refactor inside that module breaks this one. Use its "
                                       "published API, or publish the type in a named interface."),
    "ModuleBoundariesTests.leak": ("A published constructor takes an internal type", "Other modules can't call it "
                                   "without reaching into the internals. Take a published type instead."),
    "ModuleBoundariesTests.open": ("An open module that isn't a shared kernel", "An open module lets every module use "
                                   "anything in it. That suits value types and interfaces, not controllers, "
                                   "repositories, entities, jobs or dependencies on closed modules. Close it and "
                                   "publish what others need."),
    "ModuleBoundariesTests.layer-interface": ("A named interface named after a layer", "Publishing a 'service' or "
                                              "'repository' interface exposes the module's structure, not a "
                                              "capability, and its users couple to all of it. Publish the few types "
                                              "others need, named for what they do."),
    "ModuleBoundariesTests.wildcard-allowance": ("An allowance for every named interface of a module", "'module::*' "
                                                 "lets a new interface there be used without review. List the one or "
                                                 "two this module uses."),
    "ModuleBoundariesTests.wide-allowance": ("A module uses many named interfaces of another", "Several interfaces "
                                             "of one module mean depending on its structure. Give that module one "
                                             "interface for what this module needs."),
    "ModuleBoundariesTests.shallow": ("A module publishes almost everything", "It hides almost nothing, so every "
                                      "change inside it changes its API. Keep the API to the few types others use."),
    "ModuleBoundariesTests.unused-allowance": ("An allowed dependency nothing uses", "An unused allowance lets a "
                                               "future dependency in without review. Remove it."),
    "ModuleBoundariesTests.other": ("Another Spring Modulith violation", "Spring Modulith reports a dependency its "
                                    "module model doesn't allow."),
    "ErrorProne": ("Error Prone reports a likely bug", "Error Prone flags code that compiles but is almost always "
                   "wrong: a null check on a value that can't be null, a result that is thrown away. Applied, the "
                   "build fails on it, so fix each one before adopting the harness."),
    "suppression": ("@SuppressWarnings in main code", "Each one hides a warning from the compiler or a checker. Fix "
                    "the cause, or keep it with the reason the code can't show."),
    "workaround-comment": ("A comment that excuses a shortcut", "TODO, FIXME, 'for now' and 'ideally' are debt kept "
                           "in prose that no check tracks, and an agent copies the shortcut they excuse. Fix the code "
                           "and delete the comment with it, or file the debt."),
    "constraint-comment": ("A comment that states a rule", "'Do not', 'must' and 'never' in a comment are a rule an "
                           "agent can break without noticing. Encode it as a test or a type with the add-rule skill, "
                           "then delete the comment."),
    "stale-comment": ("A comment that names code that is gone", "It points at a class, file or method no source "
                      "declares any more, so a reader or an agent follows it to nothing. Check the name is really "
                      "gone, then rewrite or delete the comment."),
    "commented-out-code": ("Commented-out code", "Git keeps the history. Dead code in comments misleads readers and "
                           "agents alike: delete it."),
    "test-without-assertion": ("No recognized assertion", "The scan found no assertion, verify or rule check in the "
                               "test or in a helper it calls. If there is none, it passes whatever the code does as "
                               "long as nothing throws: assert the outcome. Read it first: a matcher or helper the scan "
                               "doesn't know may do the asserting."),
    "test-echoes-mock": ("Expected value also appears in a stub", "Every value it asserts is one a stub was told to "
                         "return. That may mean it checks only the mock, or that the stub's arguments carry the "
                         "contract, such as a cutoff the code must compute: read the stub and the call together, and "
                         "assert what the code does with the value where it only passes it on."),
    "test-swallows-exception": ("A test that swallows an exception", "An empty catch turns a failure into a pass. Use "
                                "assertThrows, or let the exception fail the test."),
    "test-expects-any-exception": ("A test that accepts any exception", "assertThrows(Exception.class) also passes "
                                   "on a NullPointerException from a bug. Name the exception the code throws."),
    "test-assumes": ("A test that skips itself on an assumption", "When the assumption fails the test is skipped, not "
                     "failed, and CI stays green. Make the setup certain, or say why it may skip."),
    "test-counts-the-whole-table": ("A Spring test that counts a whole table", "Its expected count includes every "
                                    "row another test left or the reset kept, so it fails or passes by test order. "
                                    "Assert on the record this test created, found by its id."),
    "whole-application-repository-test": ("A whole-application test of repositories alone", "It starts the whole "
                                          "application, web, security and every client, in a context no other kind "
                                          "of test shares, to test repositories: it starts that context for what it "
                                          "never uses, and an unrelated bean can break it. Put it on the project's "
                                          "persistence annotation (@PersistenceTest), which every repository test "
                                          "shares: the data layer only, each test rolled back. If it needs a commit "
                                          "(an after-commit listener, REQUIRES_NEW, rows another thread reads), or "
                                          "waits for a scheduled job or a listener to write its rows, which a slice "
                                          "doesn't run, put it on @IntegrationTest instead."),
    "test-depends-on-order": ("A test that fails in another order", "It passed in the default order and failed in a "
                              "random one, so it needs what another test left behind, or leaves something another "
                              "needs. Make it set up and clean up its own state; rerun with the same seed to see it "
                              "fail. Tests can't run side by side until none does."),
    "async-code-without-test-reference": ("Background work with no direct test reference", "Code that runs later, on another "
                                          "thread or a schedule, and no test names its class. A test may still prove "
                                          "its outcome without naming it: look for one that waits for the effect "
                                          "before writing a new one."),
    "failed-events-never-retried": ("Event publication recovery may be incomplete",
                                    "Spring Modulith stores each event publication "
                                    "in the database, and one whose listener failed, or whose instance died while "
                                    "it ran, stays there: the work it stands for never happens unless something "
                                    "resubmits it. On Spring Modulith 2, set spring.modulith.events.staleness."
                                    "processing (longer than the slowest listener), "
                                    "spring.modulith.events.staleness.published and "
                                    "spring.modulith.events.staleness.resubmitted, in "
                                    "the configuration production runs with, so publications "
                                    "a crashed instance left are marked failed, and call "
                                    "FailedEventPublications.resubmit(...) from a scheduled job that runs on one "
                                    "instance at a time (ShedLock, or one designated instance): two instances "
                                    "resubmitting at once can both run the same publication (spring-modulith#1971). "
                                    "Republish on restart and the predicate or duration overloads of "
                                    "resubmitIncompletePublications also run events another instance is still "
                                    "processing, so keep them to deployments of one instance; on Spring Modulith 1.x, "
                                    "resubmit from one instance or behind a lock. An event can run twice either way, "
                                    "so make the listeners idempotent. If the retry or the staleness setting lives in "
                                    "a deployment file of this repository, cite that file as the guard; if it lives "
                                    "outside the repository, the verdict is unknown, saying where."),
    "background-work-before-commit": ("A transaction starts background work before it commits",
                                      "An @Async method runs on another thread, outside the transaction. It can miss "
                                      "rows that aren't committed yet, and it can run even when the transaction "
                                      "rolls back, so a mail goes out for a change that never happened. Publish an "
                                      "event and do the work in an @Async @TransactionalEventListener, which waits "
                                      "for the commit; an @EventListener doesn't. It does nothing when the event is "
                                      "published outside a transaction, so check every publisher first. Where the "
                                      "method only stores work for later, call it without @Async so it commits with "
                                      "the change."),
    "optional-client-method-throws-on-404": ("A missing resource throws where the client promises an Optional",
                                             "A @GetExchange method that returns Optional still throws on a 404: "
                                             "HttpClientErrorException.NotFound, or WebClientResponseException.NotFound "
                                             "with WebClient. Only a 2xx without a body gives an empty one, so the "
                                             "caller's branch for a missing resource never runs and its own client "
                                             "gets a 500. Return the plain type and catch NotFound where the client is "
                                             "called, or register NotFoundRestClientAdapterDecorator, which covers the "
                                             "whole group: a List method of it then returns null. It is no bug when the "
                                             "API answers 204 for nothing, a shared library registers the decorator, or "
                                             "each caller catches the parent exception and reads the status."),
    "retry-repeats-every-failure": ("A retry repeats failures that can't pass",
                                    "A @Retryable that names no exception, or a parent of them all, also repeats a 404 "
                                    "or a 400, which fails the same way each time: the caller waits for every attempt. "
                                    "Retry only what can pass, such as a refused connection, a timeout, a 502, 503 or "
                                    "504: translate those into an exception of your own where the client is called, and "
                                    "name it in includes (retryFor in Spring Retry). IOException.class alone misses a "
                                    "503. Check first whether the call writes: after a timeout the other service may "
                                    "have done it already, so a retried POST can charge or book twice, and naming fewer "
                                    "exceptions doesn't change that; only a key by which the other service drops the "
                                    "second request does. Both retries look through the causes, so an exception of your "
                                    "own that keeps the 4xx as its cause is repeated as well."),
    "comments.prune": ("Comments to prune", "Commented-out code, workaround comments and suppressions of one module, "
                       "pruned together. Where a workaround comment names a real defect, fix the defect with it."),
}
# What each harness rule finds, said as the problem in the code: a reader scanning the page shouldn't need the rule's
# method name to know what is wrong. A rule missing here falls back to its name.
# BuildSetupTests and ConfigurationKeysTests say why in each failure message, not in a .because text.
BUILD_RULE_WHY = {
    "bootDependenciesAreNotTestOnly": "the tests pass with the starter while the application runs without it",
    "flywayMigrationsRun": "Boot 4 runs migrations only with spring-boot-starter-flyway; flyway-core alone never "
                           "migrates",
    "schemaComesFromMigrations": "a schema Hibernate creates or updates drifts from the migrations production runs",
    "scheduledJobsDontShareOneThread": "Boot's scheduler has one thread, so one slow job delays the rest",
    "completedEventPublicationsAreRemoved": "the event publication registry keeps every completed publication, so "
                                            "its table only grows",
    "testsRunOnTheProductionDatabase": "on another database, the SQL, types, constraints and schema the tests pass "
                                       "with are not production's",
    "testsRunTheMigrations": "with the migrations off, the schema the tests pass with is not production's",
    "testsRunInTheBuild": "Surefire picks test classes by name, so a test named otherwise never runs and its build "
                          "stays green",
    "parallelSettingsLiveInOneFile": "a parallel setting in the build file wins over junit-platform.properties, "
                                     "where the rules that make Spring tests take turns read it",
    "teamChoicesAreReadable": "a line nobody can read in harness-rules.properties drops the team's decision about a rule",
    "everyBootKeyIsDefinedAndCurrent": "Boot ignores a key no dependency defines, and a deprecated key stops working "
                                       "in a later version, so the setting silently has no effect",
    "shippedConfigKeepsActuatorPrivate": "an actuator endpoint on the public port, or health details shown to "
                                         "anyone, leaks secrets and internals",
    "shippedConfigHasNoStandInDefaults": "a placeholder that falls back to a stand-in value lets a deploy that "
                                         "forgets the variable run on it",
}

PROBLEMS = {
    "proxiedMethodsAreNotCalledFromTheirOwnClass": "A class calls its own @Transactional or @Async method, which skips it",
    "controllersDontStartTransactions": "A controller starts a transaction",
    "controllersDontUseRepositories": "A controller reads or writes the database directly",
    "controllersDontExposeEntities": "An API sends or accepts a database entity",
    "manyToManyAssociationsAreSets": "A many-to-many list rewrites every join row on one removal",
    "resilienceAnnotationsAreSwitchedOn": "@Retryable or @ConcurrencyLimit is never switched on",
    "asyncAndSchedulingAreSwitchedOn": "@Async or @Scheduled is never switched on",
    "proxiedMethodsCanBeIntercepted": "@Transactional or @Async on a private, final or static method does nothing",
    "exceptionsGoToTheLogger": "An exception is printed with printStackTrace instead of logged",
    "catchAllHandlersKeepTheExceptionServerSide": "An error handler sends the exception's message to the client",
    "catchAllHandlersLeaveSpringErrorsTheirStatus": "A catch-all error handler turns a client's mistake into a 500",
    "exceptionHandlersLiveInControllerAdvice": "An error handler lives in one controller, not the shared advice",
    "timeComesFromAClock": "Code reads the current time directly, so tests can't set it",
    "httpClientsComeFromTheBuilder": "An HTTP client is built without timeouts or tracing",
    "transactionsDontWaitOnRemoteCalls": "A transaction stays open while it calls a remote service",
    "transactionsDontReachRemoteCalls": "A transaction may stay open while another system answers",
    "messagesWaitForTheCommit": "A message may be sent before its transaction commits",
    "toOneAssociationsAreLazy": "A to-one association loads eagerly, one extra query per row",
    "enumColumnsAreStoredByName": "An enum column stores the constant's position, not its name",
    "servicesDontUseHttpTypes": "A service takes or returns HTTP types",
    "oldCodeIsDeletedNotDeprecated": "Deprecated code that nothing calls is still there",
    "dependenciesAreInjectedThroughConstructors": "A dependency is injected into a field, not the constructor",
    "beansHaveAConstructorSpringCanChoose": "Spring can't tell which constructor to use",
    "codeLogsInsteadOfPrinting": "Code prints to System.out or System.err instead of logging",
    "jsonUsesJackson3": "Code uses Jackson 2, which Spring Boot 4 ignores",
    "nullnessUsesJSpecify": "Null annotations come from Spring, not JSpecify",
    "testsUseJUnit5": "A JUnit 4 test that Spring Boot never runs",
    "testsAreNotDisabled": "A disabled test",
    "testsWaitForWhatTheyNeed": "A test sleeps instead of waiting for what it needs",
    "unitTestsRunTheirOwnModulesServices": "A test mocks a service of its own module",
    "testsLeaveTheContextClean": "Tests throw the Spring context away",
    "springTestsTakeContainersFromTheContext": "A Spring test starts its own containers",
    "controllerTestsGoThroughSpringMvc": "A controller test bypasses Spring MVC",
    "testsWaitWithADeadline": "A test waits with no deadline",
    "webTestsLoadOnlyTheWebLayer": "A full-application test that mocks the services under a controller",
    "springBootTestsShareOneConfiguration": "A Spring test with its own context settings",
    "webSlicesUseTheAppsSecurity": "A web slice without the app's security",
    "integrationTestsCleanUpInsteadOfRollingBack": "A real-port test that expects a rollback",
    "springTestsHoldTheContextLock": "A Spring test that can run beside another one",
    "testsThatChangeGlobalStateHoldItsLock": "A test changes JVM-wide state while other tests run beside it",
    "bootDependenciesAreNotTestOnly": "A Boot starter is on the test classpath only",
    "flywayMigrationsRun": "Flyway migrations that Boot never runs",
    "schemaComesFromMigrations": "The schema comes from Hibernate, not the migrations",
    "scheduledJobsDontShareOneThread": "Scheduled jobs share one thread",
    "completedEventPublicationsAreRemoved": "Completed event publications pile up",
    "testsRunInTheBuild": "A test class the build never runs",
    "testsRunOnTheProductionDatabase": "Tests run on another database than production",
    "testsRunTheMigrations": "Tests run without the migrations production runs",
    "everyBootKeyIsDefinedAndCurrent": "A configuration key Boot ignores or has deprecated",
    "shippedConfigKeepsActuatorPrivate": "Actuator exposes internals on the public port",
    "shippedConfigHasNoStandInDefaults": "A shipped setting falls back to a stand-in value",
    "parallelSettingsLiveInOneFile": "The build file sets JUnit's parallel execution",
    "teamChoicesAreReadable": "harness-rules.properties has a line nobody can read",
    "requestBodiesAreValidated": "A request body's constraints are never checked",
    "recordsKeepSecretsOutOfToString": "A record prints a password or token in toString",
    "beansKeepNoCountersOrFlags": "A bean keeps state that only one app instance sees",
    "transactionsNameTheirManagerWithSeveralDataSources": "A transaction doesn't say which database it guards",
    "scheduledJobsRunOnOneInstanceAtATime": "A scheduled job runs on every instance at once",
    "asyncListenersWaitForTheCommit": "An async listener runs before the transaction commits",
    "threadsComeFromTheExecutor": "Code starts its own thread",
    "parameterListsStayShort": "A method or class takes too many parameters",
    "beansDoMoreThanPassCallsOn": "A class only passes calls on to another",
    "domainDependsOnNothingOuter": "Domain code depends on outer layers",
    "innerLayersDontDependOnTheWebLayer": "Service or domain code depends on web types",
    "vendorSdksLiveInOneModule": "A vendor SDK is used in several modules",
    "productionMethodsAreNotThereOnlyForTests": "Production code that only tests call",
    "settingsAreRead": "A setting is configured and nothing reads it",
    "columnsAreFilled": "A column nothing ever fills",
    "flagsAreChecked": "A flag is stored and no code acts on it",
    "statusesAreReached": "A status nothing ever sets",
}
SPRING_TESTS = re.compile(r"^@(SpringBootTest|WebMvcTest|WebFluxTest|DataJpaTest|DataJdbcTest|JdbcTest|JsonTest|"
                          r"RestClientTest|GraphQlTest|ApplicationModuleTest)\b", re.M)
CONTEXT_SHAPERS = re.compile(r"^\s*@(SpringBootTest|WebMvcTest|WebFluxTest|DataJpaTest|DataJdbcTest|JdbcTest|JsonTest|"
                             r"RestClientTest|GraphQlTest|ApplicationModuleTest|ActiveProfiles|TestPropertySource|Import|"
                             r"ContextConfiguration|AutoConfigureMockMvc|Testcontainers)\b|"
                             r"^\s*@(MockitoBean|MockitoSpyBean)\b", re.M)
# The type of the field an annotation sits on, past the annotations and modifiers between them.
FIELD_TYPE = re.compile(r"\s*(?:@[\w.]+(?:\([^)]*\))?\s+)*(?:(?:private|protected|public|final|static)\s+)*"
                        r"([\w.]+(?:<[^;=(]*>)?)")
# Spring keys a context on the methods and fields that declare these, so no other class shares it but a subclass.
OWN_CONTEXT = re.compile(r"^\s*@(DynamicPropertySource|ServiceConnection)\b", re.M)
CONSTRAINT = re.compile(r"do not (remove|change|delete|touch)|don't (remove|change|delete|touch)|keep in sync|"
                        r"must (run|be called|happen) (before|after)", re.I)
# Not NOTE: or IMPORTANT: in a real codebase seven of nine were caveats about an SDK, not rules.
# Bare "temporary" is left out: in a real codebase it was "temporary password" twenty times and a workaround never.
# An excuse lets a shortcut through, and agents copy the shortcut. "should be" and "assume" are left out: they state
# what the code expects far more often than they apologise for it.
WORKAROUND = re.compile(r"\b(TODO|FIXME|HACK|XXX|KLUDGE)\b|work-?around|\bfor now\b|band-?aid|\btemp fix\b|"
                        r"\btemporar(y|ily) (fix|hack|workaround|solution|patch)|\bideally\b|good enough|not ideal|"
                        r"proper fix|\buntil we\b|\brevisit\b|\bhacky\b|quick fix", re.I)
# A decision record: a reason the code can't show. Kept, and counted per module as a good sign.
DECISION = re.compile(r"\bbecause\b|\bso that\b|\botherwise\b|\binstead of\b|\bdecision\b|trade-?off|\bADR\b|"
                      r"\b[A-Z][A-Z0-9]+-\d+\b|https?://", re.I)
# Names a comment points at that a reader would look up: {@link X}, X.java and X#y. Bare type-like names were tried and
# dropped: in a real codebase all three they flagged were AWS API names or an e.g. example, not code that was gone.
CODE_NAMES = re.compile(r"\{@link(?:plain)?\s+([\w.#]+)|\b(\w+)\.java\b|\b([A-Z]\w*)#\w+")
SUPPRESSION = re.compile(r"@SuppressWarnings|//\s*noinspection|NOPMD|NOSONAR")
TEST_METHOD = re.compile(r"^[ \t]*@(Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate|Property)\b", re.M)
# Java syntax, not punctuation: prose with a semicolon or a leading "for" or "@Annotation" is not code.
CODE_LIKE = re.compile(r"^[\w.<>\[\]]+(\s+\w+)?\s*(=[^=]|\()[^;]*;$|^[\w.]+\.\w+\(.*\);$|^return\b[^;]*;$|"
                       r"^(if|for|while|switch|catch)\s*\(|^import\s+[\w.*]+;$|"
                       r"^(private|public|protected|static|final)\s+[\w<>\[\],? ]+\s+\w+\s*[;=({]|"
                       r"^@\w+(\(.*\))?$|^new\s+\w+[<(]|[{}]$")


def run(command: list[str], cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)


def finding_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:10]


def base_package(project: Path) -> str:
    return find_application(project)[0] or sys.exit(no_application(project))


# The packages under the base package that are modules: named with --modules, or by an @ApplicationModule below another
# package. main fills it from the assessed commit; empty, each package directly under the base package is one.
NAMED_MODULES: list[str] = []


def module_in(packages: list[str]) -> str:
    """The module of a class from its packages under the base: the innermost named one, or else the first package."""
    if not packages:
        return "(root)"
    inside = [name for name in NAMED_MODULES if packages[:name.count(".") + 1] == name.split(".")]
    return max(inside, key=len, default=packages[0])


def module_names(project: Path, base: str, asked: bool | list[str] | None) -> list[str]:
    """The modules the caller names, or else (unless the caller asks for all) the installed boundary test, or else @ApplicationModule in a package below
    another one, which Spring Modulith finds with the explicitly-annotated strategy."""
    if isinstance(asked, list):
        return asked
    installed = [] if asked else named_modules(project / "src/test/java" / Path(*base.split(".")) / "ModuleBoundariesTests.java")[0]
    root = project / "src/main/java" / Path(*base.split("."))
    declared = [".".join(info.parent.relative_to(root).parts) for info in sorted(root.rglob("package-info.java"))
                if re.search(r"@(?:[\w.]+\.)?ApplicationModule\b", without_literals(info.read_text(encoding="utf-8", errors="replace")))]
    return installed or [name for name in declared if "." in name]


def module_of_class(name: str, base: str) -> str:
    if name != base and not name.startswith(base + "."):
        return "(outside)"
    return module_in(name[len(base) + 1:].split(".")[:-1])


def module_of_path(path: Path, root: Path, base: str) -> str | None:
    """The module of a source file in src/main/java or another folder's, such as src/test/java or
    src/integrationTest/java, or None for any other file."""
    parts = path.relative_to(root).as_posix().split("/")
    base_dirs = base.split(".")
    if parts[0] == "src" and parts[2:3] == ["java"] and parts[3:3 + len(base_dirs)] == base_dirs:
        return module_in(parts[3 + len(base_dirs):-1])
    return None


def test_sources(project: Path, *languages: str) -> list[Path]:
    """The test sources, Java's unless other languages are named, wherever the build keeps them: src/test, and each
    other folder with test in its name or a test method in it, such as src/integrationTest or src/it."""
    suffixes = {"java": ".java", "kotlin": ".kt", "groovy": ".groovy"}
    found = []
    for folder in sorted((project / "src").glob("*/")):
        sources = sorted(source for language in languages or ("java",)
                         for source in (folder / language).rglob("*" + suffixes[language]))
        if folder.name != "main" and ("test" in folder.name.lower() or any(
                TEST_METHOD.search(source.read_text(encoding="utf-8", errors="replace")) for source in sources)):
            found += sources
    return found


def class_finder(sources: Iterable[Path], project: Path) -> Callable[[Path, str | None], Path | None]:
    """find(source, name): the test class a name means in that source: its package's, else its folder's, else another
    folder's, since src/test and src/integrationTest can both have a BaseTests. None when the nearest place has two."""
    def places(source: Path) -> tuple:
        return source.parent, source.relative_to(project).parts[1], None
    classes = defaultdict(list)
    for source in sources:
        for place in places(source):
            classes[place, source.stem].append(source)

    def find(source: Path, name: str | None) -> Path | None:
        nearest = next((classes[place, name] for place in places(source) if (place, name) in classes), [])
        return nearest[0] if len(nearest) == 1 else None
    return find


def folders_not_gated(built: Path) -> list[str]:
    """The folders with tests that the rules never see: they read the classes of the build's test task, and a folder
    with a task of its own isn't among them. Empty when this build keeps its test classes where the scan can't look."""
    classes = [built / "target" / "test-classes", *(built / "build" / "classes" / kind / "test" for kind in ("java", "kotlin"))]

    def compiled(source: Path) -> bool:
        return any((folder / Path(*source.relative_to(built).parts[3:]).with_suffix(".class")).is_file() for folder in classes)

    tests = [source for source in test_sources(built, "java", "kotlin")
             if TEST_METHOD.search(source.read_text(encoding="utf-8", errors="replace"))]
    if not any(compiled(source) for source in test_sources(built)):
        return []
    return sorted({"src/" + source.relative_to(built).parts[1] for source in tests if not compiled(source)} - {"src/test"})


def read_archunit_store(store: Path) -> dict[str, list[str]]:
    """Each rule's recorded violations, keyed by the rule's description. A violation that spans lines is stored with
    each line but the last ending in a backslash."""
    index = store / "stored.rules"
    if not index.is_file():
        return {}
    rules = {}
    for line in index.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        description, file_id = line.rsplit("=", 1)
        description = re.sub(r"\\u([0-9a-fA-F]{4})", lambda code: chr(int(code.group(1), 16)), description)
        description = re.sub(r"\\(.)", r"\1", description)
        violations, current = [], []
        path = store / file_id.strip()
        for row in path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []:
            if row.endswith("\\"):
                current.append(row[:-1])
            else:
                violations.append("\n".join([*current, row]))
                current = []
        rules[description] = violations
    return rules


def name_rule(description: str, names: list[tuple[str, str, str]]) -> tuple[str, str]:
    for test_class, method, because in names:
        if because in description:
            return test_class, method
    return "ArchUnit", description.split(", because")[0][:80]


ACRONYMS = {"sdks": "SDKs", "http": "HTTP", "json": "JSON", "jackson3": "Jackson 3", "jvms": "JVMs", "JUnit5": "JUnit 5",
            "spring mvc": "Spring MVC", "spring boot": "Spring Boot", "spring": "Spring", "boot": "Boot",
            "auto configuration": "auto-configuration", "test only": "test-only", "stand in": "stand-in", "to one": "to-one",
            "many to many": "many-to-many", "catch all": "catch-all", "server side": "server-side",
            "modules services": "module's services", "apps security": "app's security"}


def sentence(method: str) -> str:
    """timeComesFromAClock -> Time comes from a clock; a word with capitals inside, like JUnit5, keeps them."""
    words = re.split(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[a-z]A)(?=[A-Z])", method)
    text = " ".join(word.lower() if word[1:].islower() or len(word) == 1 else word for word in words)
    text = re.sub(r"\b(dont|doesnt)\b", lambda word: word.group(1)[:-1] + "'t", text)
    text = re.sub(rf"\b({'|'.join(ACRONYMS)})\b", lambda word: ACRONYMS[word.group(1)], text)
    text = re.sub(r"\bto string\b", "toString", text)
    return text[:1].upper() + text[1:]


def constant(source: str, name: str) -> str:
    value = re.search(rf"static final \w+ {name} = ([^;]+);", source)
    return value.group(1).strip('"') if value else name


# The harness rules that only warn: a call they name may never happen, or be safe.
REMOTE_CALLS = "CodeRulesTests.transactionsDontReachRemoteCalls"
MESSAGES = "CodeRulesTests.messagesWaitForTheCommit"
REPORTED = (REMOTE_CALLS, MESSAGES)
# The harness rules that report a new violation and don't fail the build.
ADVISED = frozenset(re.findall(r'"([\w.]+)"', re.search(r" ADVISED = Set\.of\((.+?)\);", (
    SCRIPTS.parent / "assets" / "tests" / "RuleChoices.java").read_text(encoding="utf-8"), re.S)[1]))
# Read from the code, and wrong at runtime, so the agent must check them like the correctness rules.
# What only a reader can judge: on a real codebase 42 of 54 flagged tests were fine. The agent gets them as a list to
# read, and puts the real problems in found; none is a finding of the report.
TO_READ = {"test-without-assertion", "test-echoes-mock", "test-swallows-exception", "test-expects-any-exception",
           "test-assumes", "test-counts-the-whole-table", "async-code-without-test-reference"}
RUNTIME_SIGNALS = ("failed-events-never-retried", "background-work-before-commit",
                   "optional-client-method-throws-on-404", "retry-repeats-every-failure", *REPORTED)


def rule_catalog() -> dict[str, dict]:
    """Every rule's title, area and reason: the harness's own rules from their .because text, and the fixed ones."""
    catalog = {}
    for name in (*RULE_TEST_FILES, "ConfigurationKeysTests.java"):
        source = (SCRIPTS.parent / "assets" / "tests" / name).read_text(encoding="utf-8")
        # A constant a reason names may live in the support class beside the rules.
        support = SCRIPTS.parent / "assets" / "tests" / name.replace("Tests.java", "Support.java")
        constants = source + (support.read_text(encoding="utf-8") if support.exists() else "")
        for method in RULE_METHOD.finditer(source):
            because = re.search(r'\.because\((.*?")\s*\)', method.group(0), re.S)
            parts = re.findall(r'"((?:[^"\\]|\\.)*)"|\b([A-Z][A-Z0-9_]+)\b', because.group(1)) if because else []
            why = "".join(literal.replace('\\"', '"') or constant(constants, name_) for literal, name_ in parts) \
                or BUILD_RULE_WHY.get(method.group(1), "")
            test_class = name.removesuffix(".java")
            catalog[f"{test_class}.{method.group(1)}"] = {
                "title": sentence(method.group(1)),
                "problem": PROBLEMS.get(method.group(1), f"Breaks “{sentence(method.group(1))}”"),
                "area": rule_area(test_class, method.group(1)),
                "why": why[:1].upper() + why[1:] + ("" if why.endswith(".") or not why else ".")}
    for key, (title, why) in FIXED_RULES.items():
        area = ("null-safety" if key == "NullAway" else "modules" if key.startswith("ModuleBoundaries")
                else "correctness" if key == "ErrorProne" or key in RUNTIME_SIGNALS
                else "tests" if key.startswith("test") else "comments")
        catalog[key] = {"title": title, "area": area, "why": why}
    return catalog


def shorten(detail: str) -> str:
    """ArchUnit's text with package prefixes dropped: com.acme.shop.orders.Order -> Order."""
    return re.sub(r"\b(?:[a-z_]\w*\.)+(?=[A-Z])", "", detail)


def finding_brief(detail: str) -> str:
    """ArchUnit's sentence cut to what differs between findings: the code it names and where, e.g.
    'Method <A.b()> calls method <Instant.now()> in (A.java:3)' -> 'A.b() -> Instant.now() · A.java:3'."""
    if not re.match(r"(?:Method|Field|Class|Constructor) <", detail):
        return detail
    named = re.findall(r"<([^<>]+)>", detail)
    at = re.search(r"\(([\w$.-]+\.(?:java|kt):\d+)\)\s*$", detail)
    return " → ".join(named[:2]) + (f" · {at.group(1)}" if at else "")


def clip(text: str, limit: int) -> str:
    """Text cut to at most limit characters at a word boundary, with an ellipsis when cut."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = head.rsplit(" ", 1)[0].rstrip(" ,;:(") if " " in head else ""
    return (cut or text[:limit - 1])[:limit - 1] + "…"


def rule_key(finding: dict) -> str:
    """The catalog entry that explains a finding; Spring Modulith kinds the catalog doesn't name share one."""
    rule = finding["rule"]
    if rule.startswith("ErrorProne."):
        return "ErrorProne"
    return "ModuleBoundariesTests.other" if rule.startswith("ModuleBoundariesTests.") and rule not in FIXED_RULES         else rule


def first_class(text: str, base: str, bare: bool = False) -> str | None:
    """The first class under the base that a violation names, without its member: <a.b.Order.total()> -> a.b.Order.
    Only a name in angle brackets, as ArchUnit writes the violating code, unless bare names count too."""
    found = re.search((r"(?<![\w.])(" if bare else "<(") + re.escape(base) + r"\.[\w.$]+)", text)
    if not found:
        return None
    parts = found.group(1).split(".")
    end = next((index for index, part in enumerate(parts) if part[:1].isupper()), len(parts) - 1)
    return ".".join(parts[:end + 1]).split("$")[0]


def boundary_text(kind: str, rest: str) -> str:
    """A recorded boundary breach for a reader: its key joins its parts with |."""
    joins = {"layer-interface": " :: ", "open": " ", **dict.fromkeys(
        ("cycle", "dependency", "unused-allowance", "wide-allowance", "wildcard-allowance"), " -> ")}
    return rest.replace("|", joins.get(kind, "|"))


def modulith_module(rest: str, base: str) -> str:
    """The module a Spring Modulith violation is in, named as the rest of the report names it."""
    named = re.search(r"Module '([^']+)'", rest)
    if named:
        return module_in(named.group(1).split("."))
    subject = first_class(rest, base, bare=True)
    return module_of_class(subject, base) if subject else module_in(rest.split("|")[0].split(",")[0].split("."))


# ArchUnit ends a violation with the line, "(Owner.java:126)", which the harness's formatting commit moves.
LINE_NUMBER = re.compile(r"\((\w+\.java):\d+\)")


def gate_findings(clone: Path, base: str, baseline_output: str) -> list[dict]:
    findings = []
    seen = Counter()

    def gate_id(test_class: str, rule: str, violation: str) -> str:
        """Ids leave the line out, as ArchUnit's freeze store does, so a report made before the harness's formatting
        commit still names the same findings after it; the nth repeat in one method gets its own."""
        key = finding_id(test_class, rule, LINE_NUMBER.sub(r"(\1)", violation))
        seen[key] += 1
        return key if seen[key] == 1 else finding_id(key, str(seen[key]))

    names = rule_names([path for name in RULE_TESTS for path in (clone / "src" / "test").rglob(name + ".java")])
    for description, violations in read_archunit_store(clone / ARCHUNIT_STORE).items():
        test_class, rule = name_rule(description, names)
        area = rule_area(test_class, rule)
        for violation in violations:
            named = first_class(violation, base)
            module = module_of_class(named, base) if named else "(root)"
            findings.append({"id": gate_id(test_class, rule, violation), "kind": "gate", "area": area,
                             "module": module, "rule": f"{test_class}.{rule}", "detail": violation.splitlines()[0]})
    store = clone / MODULITH_STORE
    for key in store.read_text(encoding="utf-8").splitlines() if store.is_file() else []:
        kind, _, rest = key.partition("|")
        module = modulith_module(rest, base)
        findings.append({"id": finding_id("modulith", key), "kind": "gate", "area": "modules", "module": module,
                         "rule": f"ModuleBoundariesTests.{kind}",
                         "detail": boundary_text(kind, rest)})
    # "  CodeRulesTests.rule: violation" per violation of a rule baseline.py never records.
    unrecorded = re.search(r"Not recorded \(fix these\):[^\n]*\n((?:  .+\n?)*)", baseline_output)
    for line in (unrecorded.group(1).splitlines() if unrecorded else []):
        named = re.match(r"\s*(\w+)\.(\w+): (.+)", line)
        if named:
            test_class, rule, violation = named.groups()
            subject = first_class(violation, base)
            findings.append({"id": gate_id(test_class, rule, violation), "kind": "gate",
                             "area": rule_area(test_class, rule), "module": module_of_class(subject, base) if subject
                             else "(root)", "rule": f"{test_class}.{rule}", "detail": violation})
    # "  path (class)" or "  path: method, method" per file baseline.py marked.
    marked = re.search(r"NullAway: marked @NullUnmarked in \d+ files[^\n]*\n((?:  .+\n?)*)", baseline_output)
    # "  path:line: message" per file: what a reader opens to settle whether the null is real.
    errors = re.search(r"NullAway: first error per file\n((?:  .+\n?)*)", baseline_output)
    first = {match[1]: (match[2], match[3]) for match in
             re.finditer(r"^  (.+?\.java):(\d+): (.*)$", errors.group(1) if errors else "", re.M)}
    for line in (marked.group(1).splitlines() if marked else []):
        path = re.match(r"\s*(.+?\.java)", line)[1]
        module = module_of_path(clone / path, clone, base) or "(root)"
        number, message = first.get(path, ("", ""))
        detail = f"{path}:{number}: NullAway: {message}" if number else f"{path} is rejected by NullAway today"
        findings.append({"id": finding_id("nullaway", path), "kind": "gate", "area": "null-safety", "module": module,
                         "rule": "NullAway", "detail": detail})
    return findings


# Their record in harness_store holds only what each problem is; the failure says what to do, so the findings are read
# from a run without the record.
BUILD_TESTS = ("BuildSetupTests", "ConfigurationKeysTests")
# "[ERROR]   BuildSetupTests.rule:540 message" in Maven's summary, "BuildSetupTests > rule() FAILED" on Gradle.
BUILD_SETUP_FAILURE = re.compile(r"^\[ERROR\]\s+(BuildSetupTests|ConfigurationKeysTests)\.(\w+):\d+ ?(.*)$"
                                 r"|^(BuildSetupTests|ConfigurationKeysTests) > (\w+)\(\) FAILED\s*$", re.M)


def build_setup_findings(log: str, clone: Path, base: str) -> list[dict]:
    """One finding per problem a failed BuildSetupTests or ConfigurationKeysTests rule lists: an
    assertThat(problems).isEmpty() prints them as a list of strings, an .as(text).isTrue() prints its text in
    brackets."""
    findings, seen = [], set()
    failures = list(BUILD_SETUP_FAILURE.finditer(log))
    for index, failure in enumerate(failures):
        test_class, rule = failure[1] or failure[4], failure[2] or failure[5]
        body = (failure[3] or "") + "\n" + log[failure.end():failures[index + 1].start() if index + 1 < len(failures)
                                               else len(log)]
        listed = body.find("Expecting empty but was: [")
        if listed >= 0:
            end = body.find('"]', listed)
            problems = [text.replace('\\"', '"') for text in
                        re.findall(r'"((?:[^"\\]|\\.)*)"', body[listed:end + 2 if end >= 0 else len(body)])]
        else:
            stated = re.search(r"\[(.+?)\] ?\n\s*Expecting value to be true", body, re.S)
            problems = [stated.group(1)] if stated else []
        for problem in problems:
            item = finding_id(test_class, rule, problem)
            if item in seen:
                continue
            seen.add(item)
            path = problem.split(": ", 1)[0]
            module = module_of_path(clone / path, clone, base) if path.endswith(
                (".java", ".properties", ".yml", ".yaml")) else None
            findings.append({"id": item, "kind": "gate", "area": rule_area(test_class, rule),
                             "module": module or "(build)", "rule": f"{test_class}.{rule}", "detail": masked(problem)})
    return findings


def build_setup_note(log: str, code: int, findings: list[dict], missing: set[str], failed: set[str] = frozenset()) -> str:
    """Why the BuildSetupTests and ConfigurationKeysTests run says nothing or not everything, given their rules that
    the test reports don't name, and the ones they name as failed: their findings are then missing, not zero."""
    if code == 0:
        return (f"The build didn't run {', '.join(sorted(missing))}, so what they would find is missing: something in it "
                "skips tests, such as skipTests in the build file." if missing else "")
    failed = failed | {f"{match[1] or match[4]}.{match[2] or match[5]}" for match in BUILD_SETUP_FAILURE.finditer(log)}
    unread = sorted(failed - {finding["rule"] for finding in findings})
    if failed and not unread and not missing:
        return ""
    if unread:
        return (f"{', '.join(unread)} failed without saying what is wrong with the project, so findings may be "
                "missing:\n" + masked(log)[-2000:])
    return (f"{', '.join(sorted(missing)) or ' and '.join(BUILD_TESTS)} didn't run, so the findings are missing:\n"
            + masked(log)[-2000:])


def declared_names(project: Path) -> set[str]:
    """Every name the project's code uses, comments left out: what a comment may point at and still be right."""
    names = set()
    for source in (*(project / "src" / "main" / "java").rglob("*.java"), *test_sources(project)):
        names.add(source.stem)
        code = re.sub(r"/\*.*?\*/|//[^\n]*", " ", source.read_text(encoding="utf-8", errors="replace"), flags=re.S)
        names.update(re.findall(r"[A-Za-z_]\w*", code))
    return names


def missing_name(comment: str, names: set[str], base: str) -> str | None:
    """The first name a comment points at that the code no longer has; a qualified name outside the base isn't ours."""
    for match in CODE_NAMES.finditer(comment):
        name = next(group for group in match.groups() if group).split("#")[0]
        if "." in name:
            if not name.startswith(base + "."):
                continue
            name = name.rsplit(".", 1)[1]
        if name and name not in names:
            return name
    return None


def comment_signals(project: Path, base: str) -> tuple[list[dict], dict[str, dict]]:
    """Comment lines per module of main code, and a finding for each commented-out line, constraint, excuse, comment
    that names code that is gone, and suppression. Comments that record a decision are counted per module, as the ones
    worth keeping. A comment block at the top of a file, before the package line, is a licence header and isn't
    counted."""
    findings, density = [], defaultdict(lambda: {"lines": 0, "comments": 0, "decisions": 0})
    names = declared_names(project)
    for source in sorted((project / "src" / "main" / "java").rglob("*.java")):
        module = module_of_path(source, project, base)
        if module is None:
            continue
        relative = source.relative_to(project).as_posix()
        lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
        in_block, past_package = False, False
        for number, line in enumerate(lines, 1):
            stripped = line.strip()
            past_package = past_package or stripped.startswith("package ")
            comment = None
            if in_block:
                comment = stripped.lstrip("*").strip()
                in_block = "*/" not in stripped
            elif stripped.startswith("/*"):
                comment = stripped.lstrip("/*").removesuffix("*/").strip()
                in_block = "*/" not in stripped
            elif "//" in stripped and not re.search(r'"[^"]*//', stripped):
                comment = stripped.split("//", 1)[1].strip()
            if stripped:
                density[module]["lines"] += 1
            if SUPPRESSION.search(line):
                findings.append(signal("suppression", module, relative, number, stripped))
            if comment is None or not past_package:
                continue
            density[module]["comments"] += 1
            density[module]["decisions"] += bool(DECISION.search(comment))
            gone = missing_name(comment, names, base)
            if stripped.startswith("//") and CODE_LIKE.search(comment):
                findings.append(signal("commented-out-code", module, relative, number, comment))
            elif CONSTRAINT.search(comment):
                findings.append(signal("constraint-comment", module, relative, number, comment))
            elif WORKAROUND.search(comment):
                findings.append(signal("workaround-comment", module, relative, number, comment))
            elif gone:
                findings.append(signal("stale-comment", module, relative, number, f"{comment} ({gone} is not in the code)"))
    # The same line twice in a file, like @SuppressWarnings("unchecked"), would share an id; the line number would
    # change it whenever code above moves, so the nth repeat gets its own instead.
    seen = Counter()
    for finding in findings:
        seen[finding["id"]] += 1
        if seen[finding["id"]] > 1:
            finding["id"] = finding_id(finding["id"], str(seen[finding["id"]]))
    return findings, dict(density)


REMOTE_CALL = re.compile(r"  Method <(.+?)> calls (\S+) inside (\d+) transactions?: <(.+?)>.*"
                         r"One way there, from \((\w+\.java):(\d+)\): (.+)")


def reported_calls(target: Path, base: str) -> list[dict]:
    """What the rules that only warn found in the clone's build: one finding per method that makes such a call, in that
    method's module, with the line where the nearest transaction sets out for it. Its id and module don't depend on the
    transactions, or one that is fixed would move the finding, and --check would take that for a fix."""
    found = {}
    for report in sorted(report for rule in REPORTED for report in (build_folder(target) / "harness-warnings").rglob(f"{rule}.txt")):
        rule = report.stem
        for line in report.read_text(encoding="utf-8").splitlines():
            named = REMOTE_CALL.fullmatch(line)
            if not named:
                continue
            caller, client, count, transaction, file, number, way = named.groups()
            package = transaction.partition("(")[0].partition("$")[0].rsplit(".", 1 if "$" in transaction else 2)[0]
            others = f", and {int(count) - 1} more transactions lead to it" if int(count) > 1 else ""
            finding = signal(rule, module_of_class(caller.partition("(")[0], base),
                             f"src/main/java/{package.replace('.', '/')}/{file}", int(number), "")
            found[rule, caller] = {**finding, "id": finding_id(rule, caller), "area": "correctness",
                             "detail": f"{finding['detail']}{way} > {client}{others}"}
    return list(found.values())


def signal(rule: str, module: str, path: str, line: int, text: str) -> dict:
    return {"id": finding_id(rule, path, text), "kind": "signal", "area": "comments", "module": module,
            "rule": rule, "detail": f"{path}:{line}: {text[:160]}"}


def annotation(text: str, start: int, end: int) -> str:
    """The annotation that starts at start and whose name ends at end, with its arguments, however many lines they
    take."""
    at = end + len(text[end:]) - len(text[end:].lstrip(" \t"))
    if not text.startswith("(", at):
        return text[start:end]
    depth = 0
    for position in range(at, len(text)):
        depth += {"(": 1, ")": -1}.get(text[position], 0)
        if not depth:
            return text[start:position + 1]
    return text[start:]


CONTEXT_LOCK = re.compile(r'@(?:[\w.]+\.)?ResourceLock\(\s*(?:value\s*=\s*)?"spring-context"|@(?:[\w.]+\.)?Isolated\b')


def test_contexts(project: Path) -> dict:
    """How many distinct Spring test contexts the tests ask for. Spring caches a context per distinct configuration,
    so each new combination of test annotations and @MockitoBean types starts another one. A class's configuration
    includes what its superclass and the composed annotations declared in the test sources carry."""
    texts = {source: source.read_text(encoding="utf-8", errors="replace") for source in test_sources(project)}
    find = class_finder(texts, project)
    composed = {source for source, text in texts.items() if re.search(rf"@interface\s+{source.stem}\b", text)}

    def own(text: str) -> list[str]:
        found = []
        for match in CONTEXT_SHAPERS.finditer(text):
            note = annotation(text, match.start(), match.end())
            if match.group(1):
                # Whitespace and line breaks inside an annotation don't change the configuration; its arguments do.
                found.append(re.sub(r"\s+", "", note))
                continue
            # On a class the annotation names the types itself; on a field it is the field's type.
            field = FIELD_TYPE.match(text, match.start() + len(note))
            types = re.findall(r"(\w+)\.class\b", note) or ([" ".join(field.group(1).split())] if field else [])
            found += [f"@{match.group(2)} {mocked}" for mocked in types]
        return found

    def settings(source: Path | None, seen: frozenset = frozenset(), read=own) -> set[str]:
        # shortcut: a class is found by its file name and an annotation by a line starting with it; nested classes are
        # merged, and a name two files share is followed only from its own package. --measure-contexts gives the real count.
        if source in seen or source is None:
            return set()
        name, text, seen = source.stem, texts[source], seen | {source}
        found = set(read(text))
        declared_here = OWN_CONTEXT.search(text) if read is own else None
        if declared_here:
            found.add(f"@{declared_here.group(1)} in {name}")
        for other in {find(source, other.stem) for other in composed} - {source}:
            if other and re.search(rf"^\s*@{other.stem}\b", text, re.M):
                found |= settings(other, seen, read)
        parent = re.search(rf"\bclass\s+{name}\b[^{{]*?\bextends\s+(\w+)", text)
        return found | (settings(find(source, parent.group(1)), seen, read) if parent else set())

    def locks(text: str) -> list[str]:
        return CONTEXT_LOCK.findall(text)

    shapes, dirties, unlocked = defaultdict(list), 0, []
    for source, text in sorted(texts.items(), key=lambda item: item[0].as_posix()):
        if source in composed or re.search(rf"\babstract\s+class\s+{source.stem}\b", text):
            continue
        found = settings(source)
        if not any(SPRING_TESTS.match(setting) for setting in found):
            continue
        dirties += len(re.findall(r"@DirtiesContext\b", text))
        shapes[tuple(sorted(found))].append(source.relative_to(project).as_posix())
        if not settings(source, read=locks):
            unlocked.append(source.relative_to(project).as_posix())
    ordered = sorted(shapes.items(), key=lambda shape: (-len(shape[1]), shape[1]))
    return {"spring_test_classes": sum(len(classes) for classes in shapes.values()), "distinct_contexts": len(shapes),
            "dirties_context": dirties,
            "full_contexts": sum(any(setting.startswith("@SpringBootTest") for setting in shape) for shape in shapes),
            "shapes": [{"classes": classes, "settings": list(shape)} for shape, classes in ordered],
            # What --parallel-tests needs first: each Spring test holding the lock that makes them take turns.
            "without_context_lock": unlocked}


def churn(project: Path, base: str, days: int, rev: str = "HEAD") -> dict[str, int]:
    """Commits up to rev in the last days that touched each module's main or test code."""
    result = run(["git", "log", rev, f"--since={days} days ago", "--name-only", "--relative", "--format=@@%h"],
                 project)
    counts = Counter()
    for commit in result.stdout.split("@@")[1:]:
        modules = {module_of_path(project / name, project, base) for name in commit.split()[1:]}
        counts.update(module for module in modules if module)
    return dict(counts)


ERROR_PRONE = re.compile(r"^(?:\[ERROR\] (?P<maven>\S.*?\.java):\[(?P<line>\d+),\d+\]|"
                         r"(?P<gradle>\S.*?\.java):(?P<gline>\d+): error:) \[(?P<check>\w+)\] (?P<message>.*)$", re.M)


def error_prone_findings(target: Path, base: str, output: str) -> list[dict]:
    """The Error Prone errors other than NullAway in a build's output, each site once, with its file under the project.
    The build prints an error more than once and reruns add more, so a site is its file, line, check and message."""
    sites = defaultdict(set)
    for match in ERROR_PRONE.finditer(output):
        if match["check"] == "NullAway":
            continue
        path = (match["maven"] or match["gradle"]).replace("\\", "/")
        relative = path[path.find("src/"):] if "src/" in path else path
        sites[(match["check"], relative, match["message"].strip())].add(int(match["line"] or match["gline"]))
    found = []
    for (check, relative, message), lines in sites.items():
        # Numbered in line order, not keyed by the line, so an edit above the site keeps its id.
        for number, line in enumerate(sorted(lines)):
            identifier = finding_id("errorprone", check, relative, message, *([str(number)] if number else []))
            found.append({"id": identifier, "kind": "gate", "area": "correctness",
                          "module": module_of_path(target / relative, target, base) or "(root)",
                          "rule": f"ErrorProne.{check}", "detail": f"{relative}:{line}: {message}"})
    return found


def boot_version(project: Path) -> str:
    """The Spring Boot version the build declares, read as the installer reads it, or "" when it names none."""
    pom = project / "pom.xml"
    gradle = next((project / name for name in GRADLE_BUILD_FILES if (project / name).is_file()), None)
    if pom.is_file():
        return maven_boot_version(project)
    return boot_version_of(gradle_declared(project, gradle), True) if gradle else ""


PACKAGE_KINDS = {"controller": r"@(?:Rest)?Controller\b", "service": r"@Service\b", "repository": r"@Repository\b|\bextends \w*Repository<",
                 "entity": r"@(?:Entity|Document|Table)\b", "configuration": r"@Configuration\b"}


def package_facts(project: Path, base: str) -> list[str]:
    """One line for each package under the base, largest first: its classes, what they are, the packages inside it and
    how many of its classes import another one. Enough for an agent to tell layers from modules without the files."""
    root = project / "src" / "main" / "java" / Path(*base.split("."))
    totals, direct, kinds, inside, uses = Counter(), Counter(), defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    for source in sorted(root.rglob("*.java")):
        parts = source.relative_to(root).parts[:-1]
        name = parts[0] if parts else "(root)"
        text = without_literals(source.read_text(encoding="utf-8", errors="replace"))
        totals[name] += 1
        direct[name] += len(parts) < 2
        inside[name].update(parts[1:2])
        kinds[name].update(kind for kind, pattern in PACKAGE_KINDS.items() if re.search(pattern, text))
        imported = {found for found in re.findall(rf"^import (?:static )?{re.escape(base)}\.([a-z_]\w*)\.", text, re.M)}
        uses[name].update(imported - {name})

    def listed(counts: Counter) -> str:
        return ", ".join(f"{name} {count}" for name, count in counts.most_common(12))
    lines = [f"{name}: classes {count}" + (f", directly in it {direct[name]}" if inside[name] else "")
             + (f" ({listed(kinds[name])})" if kinds[name] else "") + (f"; inside: {listed(inside[name])}" if inside[name] else "")
             + (f"; uses {listed(uses[name])}" if uses[name] else "")
             for name, count in sorted(totals.items(), key=lambda entry: (-entry[1], entry[0]))]
    return lines[:40] + ([f"and {len(lines) - 40} smaller packages"] if len(lines) > 40 else [])


def system_wrapper(target: Path) -> tuple[str, str]:
    """Makes the missing wrapper in the clone with the mvn or gradle on PATH: the tool used, or "" when there is
    none, and what went wrong, or "" when it worked."""
    gradle = any((target / name).exists() for name in ("build.gradle", "build.gradle.kts"))
    tool = "gradle" if gradle else "mvn"
    found = shutil.which(tool)
    if not found:
        return "", ""
    made = run([found, "wrapper"] if gradle else [found, "-q", "-N", "wrapper:wrapper"], target)
    return tool, "" if made.returncode == 0 else masked(made.stdout + made.stderr)[-2000:]


def remove(folder: Path) -> None:
    """Deletes a temporary folder, with the read-only files git keeps in .git, which Windows refuses to delete."""
    def writable(delete, path, _):
        with contextlib.suppress(OSError):
            os.chmod(path, stat.S_IWRITE)
            delete(path)
    shutil.rmtree(folder, onerror=writable)


@contextlib.contextmanager
def snapshot(project: Path, rev: str):
    """The project as committed at rev, in a temporary clone: every count is read from it, so untracked and changed
    files in the working directory can't change what one commit reports. A worktree won't do: its .git is a file, and a
    build that reads the repository, such as git-commit-id-plugin's, fails there. --shared copies no history."""
    workdir = Path(tempfile.mkdtemp(prefix="sb-assess-"))
    clone = workdir / "project"
    top = Path(run(["git", "rev-parse", "--show-toplevel"], project).stdout.strip()).resolve()
    # A clone starts with the user's settings; these of the repository's own decide what its files look like. LFS files
    # come from the project's own store, since its server may need a login.
    settings = [entry.replace("\n", "=", 1) for entry in run(
        ["git", "config", "-z", "--get-regexp", r"^(core\.(autocrlf|eol|longpaths)|filter\..+|lfs\..+)$"],
        project).stdout.split("\0") if "\n" in entry]
    if any(setting.startswith("filter.lfs.") for setting in settings):
        common = (project / run(["git", "rev-parse", "--git-common-dir"], project).stdout.strip()).resolve()
        store = next((setting.partition("=")[2] for setting in reversed(settings)
                      if setting.startswith("lfs.storage=")), "lfs")
        settings.append(f"lfs.storage={(common / store).as_posix()}")
    try:
        for command, folder in (
                (["git", "clone", "--quiet", "--shared", "--no-checkout",
                  *(part for setting in settings for part in ("-c", setting)),
                  str(top), str(clone)], project),
                (["git", "checkout", "--quiet", "--detach", rev], clone)):
            made = run(command, folder)
            if made.returncode != 0:
                sys.exit("ERROR: could not clone the commit: " + made.stderr.strip())
        yield clone / project.relative_to(top)
    finally:
        remove(workdir)


def prefer_maven(clone: Path) -> bool:
    """Keep only the Maven build in a temporary checkout of a project that ships both builds."""
    if not (clone / "pom.xml").is_file() or not any((clone / name).is_file() for name in GRADLE_BUILD_FILES):
        return False
    for name in (*GRADLE_BUILD_FILES, "settings.gradle", "settings.gradle.kts", "gradlew", "gradlew.bat"):
        (clone / name).unlink(missing_ok=True)
    return True


def rules_listed(target: Path) -> set[str]:
    """The rules baseline.py says it checked; none when it stopped before the end."""
    listed = build_folder(target) / RULES_RAN
    return set(listed.read_text(encoding="utf-8").splitlines()) if listed.is_file() else set()


def gates_run(target: Path) -> list[str]:
    """The gates that ran in a harnessed checkout: each rule baseline.py found in the test reports, the module check as
    a whole, and the compiler's checks where the build has them."""
    tool, build_file = build_of(target)
    declared = gradle_declared(target, build_file) if tool == "gradle" else build_file.read_text(encoding="utf-8")
    tests = {re.sub(r"^ModuleBoundariesTests\..*", "ModuleBoundariesTests", rule) for rule in rules_listed(target)}
    return sorted(tests | ({"NullAway", "ErrorProne"} if runs_nullaway(target, declared, tool == "gradle") else set()))


# At these, a rule keeps a record of older violations.
RECORDING_LEVELS = ("new-only", "advice")


def default_level(rule: str) -> str:
    """The level of a rule the team's file doesn't name, as in RuleChoices.java."""
    if rule in REPORTED:
        return "warn"
    if rule.startswith("LogLeakCheck.") or rule.partition(".")[2] in NEVER_RECORDED:
        return "error"
    return "advice" if rule in ADVISED else "new-only"


def team_choices(project: Path) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """The level and the reason the team gave each rule, and the lines of its file that stop every rule until they are
    fixed, as RuleChoices.java reads them."""
    file = project / RULE_CHOICES
    text = file.read_text(encoding="utf-8-sig", errors="replace") if file.is_file() else ""
    chosen, mistakes = {}, []
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip() or line.startswith("#"):
            continue
        read = CHOICE.fullmatch(line)
        # Without the line itself: it can be anything, a pasted key included.
        wrong = ("write <rule>=<level> <reason>, with the level error, new-only, advice or warn" if not read else
                 f"{read[1]} keeps no record, so {read[2]} can't work"
                 if read[2] in RECORDING_LEVELS and default_level(read[1]) not in RECORDING_LEVELS else
                 f"{read[1]} is already set above" if read[1] in chosen else "")
        if wrong:
            mistakes.append(f"{Path(RULE_CHOICES).name}, line {number}: {wrong}")
        else:
            chosen[read[1]] = read[2], masked(line.partition("=")[2].partition(" ")[2].strip())
    return chosen, mistakes


def unread_choices(project: Path, chosen: Iterable[str], harnessed: bool) -> list[str]:
    """The rules the team's file names that no test of the commit reads: misspelt, not installed, or in a test from
    before levels existed. The build only warns about these. Before the harness is installed, the misspelt ones."""
    if not harnessed:
        known = {row["rule"] for row in rule_rows({}, {}, [], [])}
        return sorted(rule for rule in chosen if rule not in known)
    tests = "".join(source.read_text(encoding="utf-8", errors="replace") for source in (project / "src" / "test").rglob("*.java")
                    if source.name != "RuleChoices.java")
    return sorted(rule for rule in chosen if f'"{rule}"' not in tests)


def recorded_counts(project: Path) -> dict[str, int]:
    """How many older problems the commit's records hold per rule. A rule that is missing has no record: 0 is one whose
    record is empty."""
    names = rule_names([path for name in RULE_TESTS for path in (project / "src" / "test").rglob(name + ".java")])
    counts = {}
    for description, violations in read_archunit_store(project / ARCHUNIT_STORE).items():
        test_class, rule = name_rule(description, names)
        if test_class in RULE_TESTS:
            counts[f"{test_class}.{rule}"] = counts.get(f"{test_class}.{rule}", 0) + len(violations)
    for record in (project / HARNESS_STORE).glob("*.txt"):
        counts[record.stem] = len(record.read_text(encoding="utf-8", errors="replace").splitlines())
    boundaries = project / MODULITH_STORE
    if boundaries.is_file():
        counts[BOUNDARY_RULE] = len(boundaries.read_text(encoding="utf-8", errors="replace").splitlines())
    return counts


def own_rule_tests(project: Path) -> list[str]:
    """The team's own ArchUnit tests, which this report says nothing about."""
    ours = {source.stem for source in (SCRIPTS.parent / "assets" / "tests").glob("*.java")}
    return sorted(source.stem for source in test_sources(project, "java", "kotlin")
                  if source.stem not in ours and re.search(r"^import (?:static )?com\.tngtech\.archunit\.",
                                                           source.read_text(encoding="utf-8", errors="replace"), re.M))


def rule_rows(chosen: dict[str, tuple[str, str]], recorded: dict[str, int], ran: list[str], findings: list[dict]) -> list[dict]:
    """Each rule a team can set a level for: that level and its default, the team's reason, how many older problems the
    commit records (None without a record), and what the rule found (None when it didn't run to its end and nothing is
    known). The findings are what the rule sees with no choice and no record."""
    leaks = re.findall(r'"(LogLeakCheck\.[\w-]+)"', (SCRIPTS.parent / "assets" / "observability" / "LogLeakCheck.java")
                       .read_text(encoding="utf-8"))
    rules = {*rule_catalog(), BOUNDARY_RULE, *leaks} - {*FIXED_RULES, "BuildSetupTests.teamChoicesAreReadable"}
    found = Counter(BOUNDARY_RULE if finding["rule"].startswith("ModuleBoundariesTests.") else finding["rule"]
                    for finding in findings)
    rows = []
    for rule in sorted(rules):
        level, reason = chosen.get(rule, (default_level(rule), ""))
        checked = rule in ran or rule == BOUNDARY_RULE and "ModuleBoundariesTests" in ran
        rows.append({"rule": rule, "level": level, "default": default_level(rule), "reason": reason,
                     "recorded": recorded.get(rule), "ran": checked, "found": found[rule] if checked or found[rule] else None})
    return rows


# Off unless asked for, and no part of --areas: the installer's flag, what it is, and what it does.
EXTRAS = (("--guardrails", "Agent hooks and their CI check", "Claude Code and Codex run the fast checks before a turn "
           "ends and can't edit the rules, and CI fails a pull request that weakens one."),
          ("--formatter", "Formatter", "Adds Spotless with palantir-java-format. Its first run changes most files, so "
           "commit that on its own."),
          ("--parallel-tests", "Parallel tests", "Test classes run side by side, and Spring tests take turns. A Spring "
           "test without the lock for that fails the build until it has one. Needs the tests part."))


def extras_on(project: Path) -> list[str]:
    """The extras this commit has already, whoever added them."""
    tool, build_file = build_of(project)
    script = project / "gradle" / "harness.gradle"
    formats = (gradle_formatter(gradle_declared(project, build_file),
                                script.read_text(encoding="utf-8", errors="replace") if script.is_file() else "")
               if tool == "gradle" else formatter(build_file.read_text(encoding="utf-8", errors="replace")))
    junit = project / "src" / "test" / "resources" / "junit-platform.properties"
    return [flag for flag, on in (
        ("--guardrails", (repository_root(project) / ".claude" / "hooks" / "guard.sh").is_file()),
        ("--formatter", bool(formats[0])),
        ("--parallel-tests", junit.is_file() and re.search(r"^\s*junit\.jupiter\.execution\.parallel\.enabled\s*[=:]\s*true",
                                                           junit.read_text(encoding="utf-8", errors="replace"), re.M)))
            if on]


def rule_part(rule: str) -> str:
    """The part of the harness a rule belongs to. LogLeakCheck goes in with any of them."""
    return ("modules" if rule == BOUNDARY_RULE else "correctness" if rule.startswith("LogLeakCheck.")
            else rule_area(*rule.split(".")))


def with_questions(report: dict) -> list[dict]:
    """The rules, with the ones a first baseline.py run sets to warn, as a question to the team, at that level."""
    def asks(row: dict) -> bool:
        if report.get("harnessed") or row["level"] != row["default"] or row["reason"]:
            return False
        return row["rule"] == EMAIL_IN_LOGS or bool(row["rule"] in TRADE_OFFS and row["found"] and (
            not row["rule"].endswith(".schemaComesFromMigrations")
            or all(finding["detail"].replace("\\", "/").startswith("src/test/") for finding in report["findings"] if finding["rule"] == row["rule"])))

    return [{**row, "level": "warn", "asked": True} if asks(row) else row for row in report.get("rules", [])]


def area_label(area: str) -> str:
    return area.replace("-", " ").capitalize()


LEVEL_LABEL = {"error": "Error", "new-only": "New only", "advice": "Advice", "warn": "Warn"}


def level_table(rows: list[dict], catalog: dict, area: str) -> str:
    """One part's rules with a level to choose for each, the ones that need attention first. The page's script fills in
    what each level does."""
    def attention(row: dict) -> tuple:
        if not row["found"]:
            return 4 if row["ran"] else 1, 0, row["rule"]
        rank = {"error": 0, "new-only": 3, "advice": 3, "warn": 4 if row["reason"] else 2}[row["level"]]
        return rank, -row["found"], row["rule"]

    shown, reasons = "", any(row["reason"] for row in rows if rule_part(row["rule"]) == area)
    for row in sorted((row for row in rows if rule_part(row["rule"]) == area), key=attention):
        rule = html.escape(row["rule"])
        kind = row["rule"].partition(".")[2].replace("-", " ").replace("jwt", "JWT")
        entry = catalog.get(row["rule"], {"title": f"The logs hold no {kind}" if row["rule"].startswith("LogLeakCheck.")
                                          else "Modules respect their boundaries"})
        name = html.escape(entry["title"])
        levels = [level for level in LEVEL_LABEL if level not in RECORDING_LEVELS or row["default"] in RECORDING_LEVELS]
        choices = "".join(f'<option value="{level}"{" selected" if level == row["level"] else ""}>{LEVEL_LABEL[level]}</option>'
                          for level in levels)
        where = "part=modules" if row["rule"] == BOUNDARY_RULE else f"q={rule}"
        count = (f'<a href="#causes?{where}">{row["found"]}</a>' if row["found"] else "0" if row["ran"] else "Not run")
        shown += (f'<tr data-rule="{rule}"><td class="part"><b>{name}</b><span>{html.escape(entry.get("problem", ""))}</span></td>'
                  f'<td class="num" data-label="Found today">{count}</td>'
                  f'<td data-label="Level"><select class="level" aria-label="Level of {name}">{choices}</select>'
                  f'<span class="small whose"></span></td>'
                  f'<td class="does" data-label="When applied"></td>'
                  + (f'<td class="where" data-label="Reason">{html.escape(row["reason"])}</td>' if reasons else "") + '</tr>')
    return (f'<details class="levels" data-part="{area}"><summary><b>{area_label(area)}</b><span class="how"></span></summary>'
            '<div class="scroll"><table class="areas rules stack"><thead><tr><th scope="col">Rule</th><th scope="col" class="num">Found today'
            '</th><th scope="col">Level</th><th scope="col">When applied</th>'
            f'{"<th scope=col>Reason</th>" if reasons else ""}</tr></thead>'
            f'<tbody>{shown}</tbody></table></div></details>') if shown else ""


def not_covered(report: dict) -> str:
    own, folders = report.get("own_rule_tests", []), report.get("folders_not_gated", [])
    return "; ".join(filter(None, (
        "the project's own rule tests: " + ", ".join(own) if own else "",
        f"what the gates would say about the tests in {', '.join(folders)}, which the build's test task doesn't compile" if folders else "")))


def null_checks(target: Path) -> list[str]:
    """What turns NullAway on for the assessment: an install leaves it out unless asked, and the report shows what it
    would find. A build that runs it keeps its mode, and one whose Java is too old goes without."""
    tool, build_file = build_of(target)
    declared = gradle_declared(target, build_file) if tool == "gradle" else build_file.read_text(encoding="utf-8")
    # A build with its own Error Prone keeps it, and the installer refuses the harness's beside it.
    return [] if (nullaway_stays_out(target, last_install_options(target))
                  or runs_nullaway(target, declared, tool == "gradle")
                  or own_error_prone(target, build_file, tool == "gradle")) else ["--nullaway", "all"]


MODULES_UNCHECKED = "Module boundaries weren't checked: "
UNDECLARED = "nothing in the project declares modules"


def modules_left_out(project: Path, base: str, asked: bool | list[str] | None) -> str:
    """Why module boundaries aren't checked, or "" when they are: as asked, or else as the installer would decide it."""
    if asked is not None:
        return "" if asked else "left out with --no-modules"
    installed = last_install_options(project).get("modules")
    if installed is None:
        return "" if checks_modules(project, base) else UNDECLARED
    return "" if installed else "the installed harness leaves them out"


def assess_gates(target: Path, base: str, log: Path, modules: bool | list[str] | None = None) -> tuple[list[dict], str, str]:
    """Applies the harness and runs baseline.py on target, a checkout of the assessed commit it may change, and reads
    what they recorded: the findings, why they are missing or incomplete, and a warning that doesn't make them less
    complete. modules says whether to check module boundaries, or of which packages; None leaves it to the installer. baseline.py saves the whole output of a failed build to log."""
    wrappers = [target / wrapper for wrapper in ("mvnw", "gradlew") if (target / wrapper).exists()]
    warning = ""
    if not wrappers:
        tool, error = system_wrapper(target)
        if not tool or error:
            return [], ("no build wrapper (mvnw or gradlew) in the commit, and the harness builds through it. "
                        + (f"Making one with the system {tool} failed:\n{error}" if tool else
                           "No mvn or gradle on PATH to make one either. Add one (mvn wrapper:wrapper, or gradle "
                           "wrapper), commit it, and assess again.")), ""
        warning = (f"No build wrapper in this commit; audited with the system {tool}. Add "
                   f"{'mvnw' if tool == 'mvn' else 'gradlew'} before applying the harness.")
        wrappers = [target / wrapper for wrapper in ("mvnw", "gradlew") if (target / wrapper).exists()]
    for wrapper in wrappers:
        wrapper.chmod(0o755)
    version = boot_version(target)
    boot3 = bool(re.match(r"[0-3]\.", version))
    if boot3:
        warning = " ".join(filter(None, (warning, (
            f"Spring Boot {version}: assessed without the parts that need Boot 4 (the observability pack, and the "
            "Jackson 3 and Flyway starter rules), on Spring Modulith 1.4."
            + (" The harness installs without them too." if version.startswith("3.") else "")))))
    # A project that installed some parts is still assessed by every rule, or a bug under a rule it left out would read
    # as fixed.
    test_dir = target / "src" / "test" / "java" / Path(*base.split("."))
    every_rule = (["--areas", "design,correctness,tests,determinism,observability", "--no-observability"]
                  if installed_rule_areas(test_dir) is not None else [])
    # The installer leaves alone a rule test it can't tell is its own, edited or without the lock; here it starts over.
    # BuildSetupTests stays, so that it still sees an installed harness and keeps its other choices. The support class
    # beside each goes with it: a partial one left beside the full rule test doesn't compile.
    for name in ("CodeRulesTests.java", "DesignRulesTests.java", "UnusedCodeTests.java") if every_rule else ():
        (test_dir / name).unlink(missing_ok=True)
        (test_dir / name.replace("Tests.java", "Support.java")).unlink(missing_ok=True)
    applied = run([sys.executable, str(SCRIPTS / "apply_harness.py"), str(target), *(["--boot3"] if boot3 else []),
                   *null_checks(target), *every_rule,
                   *([] if modules is None else ["--no-modules"] if modules is False else ["--modules"] if modules is True
                     else ["--modules", ",".join(modules)])], target)
    if applied.returncode != 0:
        return [], "apply_harness.py failed:\n" + masked(applied.stdout + applied.stderr)[-2000:], warning
    env = {**os.environ, "HARNESS_BUILD_LOG": str(log)}
    # Records already in the commit tolerate their violations, and baseline.py adds only rules they don't list.
    for store in (ARCHUNIT_STORE, HARNESS_STORE):
        shutil.rmtree(target / store, ignore_errors=True)
    (target / MODULITH_STORE).unlink(missing_ok=True)
    # The report says what every rule finds, also one the team set to warn.
    (target / RULE_CHOICES).unlink(missing_ok=True)
    recording = [sys.executable, str(SCRIPTS / "baseline.py"), str(target), "--keep-partial"]
    baselined = run(recording, target, env)
    output = baselined.stdout + baselined.stderr
    bugs = error_prone_findings(target, base, output)
    if baselined.returncode != 0:
        return (gate_findings(target, base, output) + bugs + reported_calls(target, base),
                "baseline.py failed, so the gate findings are incomplete:\n" + baseline_failure(output), warning)
    # baseline.py set the trade-offs it found to warn, as for a team that adopts the harness, and the rules that only advise
    # don't fail. What these two classes find is read from their failures.
    (target / RULE_CHOICES).write_text("".join(f"{rule}=new-only\n" for rule in sorted(ADVISED)
                                               if rule.partition(".")[0] in BUILD_TESTS), encoding="utf-8")
    before = test_reports(target)
    code, build_setup = run_build_setup(target)
    ran, skipped = rules_run(target, before)
    build_rules = declared_rules(target, BUILD_TESTS)
    missing = build_rules - ran - skipped
    problems = build_setup_findings(build_setup, target, base)
    failed = build_rules & {".".join(test.rsplit(".", 2)[1:]) for test in failed_tests(target)}
    unread = failed - {finding["rule"] for finding in problems}
    # What these two classes find is read from this run, so it decides which of their rules ran. One that failed without
    # a finding didn't say what it found, which isn't nothing.
    listed = (rules_listed(target) - build_rules) | ((build_rules & ran) - unread)
    (build_folder(target) / RULES_RAN).write_text("".join(rule + "\n" for rule in sorted(listed)), encoding="utf-8")
    off = declared_rules(target, HARNESS_TESTS) - listed - missing - unread
    if off:
        warning = " ".join(filter(None, (warning, f"Not checked: {', '.join(sorted(off))}. The test run skipped it, or "
                                                  "the test class is older than this version of the harness.")))
    log.parent.mkdir(parents=True, exist_ok=True)  # baseline.py writes build.log only when the build fails
    log.with_name("build-setup.log").write_text(masked(build_setup), encoding="utf-8")
    return (gate_findings(target, base, output) + bugs + problems + reported_calls(target, base),
            build_setup_note(build_setup, code, problems, missing, failed), warning)


def run_build_setup(target: Path) -> tuple[int, str]:
    """BuildSetupTests and ConfigurationKeysTests on the baselined clone, without the record baseline.py made of what
    they find."""
    shutil.rmtree(target / HARNESS_STORE, ignore_errors=True)
    if any((target / name).exists() for name in ("build.gradle", "build.gradle.kts")):
        command = [str(target / ("gradlew.bat" if os.name == "nt" else "gradlew")), "test", "--rerun",
                   "-Pharness.record=false", *(argument for name in BUILD_TESTS for argument in ("--tests", f"*.{name}"))]
    else:
        command = [str(target / ("mvnw.cmd" if os.name == "nt" else "mvnw")), "-B", "test",
                   "-Dtest=" + ",".join(BUILD_TESTS),
                   "-Dsurefire.failIfNoSpecifiedTests=false", "-Dsurefire.skipAfterFailureCount=0",
                   "-Dspotless.check.skip=true", "-Dspring-javaformat.skip=true", "-Dformatter.skip=true"]
    # Like baseline.py, with Error Prone's other checks off: their errors would stop the compile before the tests run.
    with nullaway_only(target):
        done = run(command, target)
    return done.returncode, done.stdout + done.stderr


CONTAINER_USE = re.compile(r"^import\s+(?:static\s+)?org\.testcontainers\.|jdbc:tc:", re.M)
CACHE_STATISTICS = re.compile(r"cache statistics: \[?DefaultContextCache@([0-9a-f]+)[^\]\n]*?"
                              r"hitCount = (\d+), missCount = (\d+)")
CACHE_SIZE = re.compile(r"DefaultContextCache@[0-9a-f]+ size = (\d+), maxSize = (\d+)")
# Boot logs this once per context it starts, under the test class that asked for it.
STARTED = re.compile(r"Started (\w+) in ([\d.]+) seconds \(process running")
# Testcontainers logs this once per container it starts; Boot's line above doesn't include that time. Ryuk, its reaper,
# starts once per JVM whatever the tests do, so it isn't counted.
CONTAINER_STARTED = re.compile(r"Container (?!testcontainers/ryuk)\S+ started in PT(?:(\d+)M)?([\d.]+)S")


def context_statistics(sources: list[tuple[str, str]], finished: bool = True) -> dict | None:
    """The contexts Spring built, from its cache statistics lines. Spring logs one after every lookup, so per cache (a
    run's origin and the cache's identity hash) the line with the highest (misses, hits) holds its totals."""
    caches = {}
    for origin, text in sources:
        for match in CACHE_STATISTICS.finditer(text):
            key, counts = (origin, match.group(1)), (int(match.group(3)), int(match.group(2)))
            caches[key] = max(caches.get(key, counts), counts)
    sizes, limit = [], 0
    for _, text in sources:
        for match in CACHE_SIZE.finditer(text):
            sizes.append(int(match.group(1)))
            limit = int(match.group(2))
    starts = [int(match.group(1) or 0) * 60 + float(match.group(2))
              for _, text in sources for match in CONTAINER_STARTED.finditer(text)]
    contexts = sorted(({"test": match.group(1), "load_seconds": float(match.group(2))}
                       for _, text in sources for match in STARTED.finditer(text)),
                      key=lambda context: -context["load_seconds"])
    if not (caches or contexts or starts):
        return None
    return {"status": "complete" if finished else "partial", "contexts": contexts,
            "load_seconds": round(sum(context["load_seconds"] for context in contexts), 3),
            "containers_started": len(starts), "container_seconds": round(sum(starts), 3),
            "peak_size": max(sizes, default=0), "max_size": limit,
            "cache_misses": sum(misses for misses, _ in caches.values()) if caches else None,
            "hits": sum(hits for _, hits in caches.values()), "caches": len(caches),
            "note": "Counted per test JVM by the cache's identity hash, which another JVM can repeat: two caches with "
                    "the same hash in one run count as one." if caches else
                    "Spring's cache statistics weren't printed, so only the contexts that logged their start are counted."}


def gradle_test_output(results: Path, task: str) -> list[tuple[str, str]]:
    """The <system-out> of each Gradle test result file: the console shows only failed tests' output."""
    found = []
    for xml in sorted(results.glob("TEST-*.xml")):
        try:
            found.append((task, "\n".join(node.text or "" for node in ElementTree.parse(xml).iter("system-out"))))
        except ElementTree.ParseError:
            continue  # a result file a killed worker left half-written holds no statistics line worth trusting
    return found


def maven_test_output(target: Path, console: str) -> list[tuple[str, str]]:
    """The console, and each plugin's *-output.txt files for a build that redirects test output to files. A plugin's
    files share one origin: one JVM's cache shows up in several of them under the same identity hash."""
    found = [("console", console)]
    for plugin in ("surefire-reports", "failsafe-reports"):
        files = sorted((target / "target" / plugin).glob("*-output.txt"))
        if files:
            found.append((plugin, "\n".join(file.read_text(encoding="utf-8", errors="replace") for file in files)))
    return found


def uses_containers(target: Path) -> bool:
    return any(CONTAINER_USE.search(source.read_text(encoding="utf-8", errors="replace"))
               for source in (target / "src" / "test").rglob("*") if source.is_file()
               and source.suffix in (".java", ".kt", ".properties", ".yml", ".yaml"))


EVERY_TEST = "allprojects { tasks.withType(Test).configureEach { doFirst { failFast = false } } }\n"


def suite_command(target: Path) -> list[str]:
    """The build command that runs every test: Failsafe's run only from verify. A failed test doesn't stop it, so the
    classes and modules after it are counted too."""
    if any((target / name).exists() for name in ("build.gradle", "build.gradle.kts")):
        init = target / ".gradle" / "every-test.gradle"
        init.parent.mkdir(exist_ok=True)
        init.write_text(EVERY_TEST, encoding="utf-8")
        return [str(target / ("gradlew.bat" if os.name == "nt" else "gradlew")), "test", "--rerun", "--continue",
                "--init-script", str(init)]
    failsafe = any("<artifactId>maven-failsafe-plugin</artifactId>" in BUILD_COMMENT[".xml"].sub(
        "", pom.read_text(encoding="utf-8", errors="replace"))
        for pom in target.rglob("pom.xml") if "target" not in pom.relative_to(target).parts)
    return [str(target / ("mvnw.cmd" if os.name == "nt" else "mvnw")), "-B", "verify" if failsafe else "test",
            "-Dmaven.test.failure.ignore=true", "-Dsurefire.skipAfterFailureCount=0",
            "-Dfailsafe.skipAfterFailureCount=0", "-Djacoco.haltOnFailure=false", "-Dspotless.check.skip=true",
            "-Dspring-javaformat.skip=true", "-Dformatter.skip=true"]


def left_out(target: Path) -> list[str]:
    """The test classes the last run left no report for: a Maven profile, a Gradle task of their own or a name the
    build doesn't match kept them out."""
    ran = {xml.stem.removeprefix("TEST-").split("$")[0] for folder in report_folders(target)
           for xml in folder.glob("TEST-*.xml")}
    ran |= {case.get("classname", "").split("$")[0] for case in test_cases(target)}
    missing = []
    for source in sorted((target / "src").glob("*/java/**/*.java")):
        sources = target / "src" / source.relative_to(target / "src").parts[0] / "java"
        code = JAVA_COMMENT.sub(" ", source.read_text(encoding="utf-8", errors="replace"))
        if (sources.parent.name != "main" and ".".join(source.relative_to(sources).with_suffix("").parts) not in ran
                and TEST_METHOD.search(code) and re.search(rf"(?<!abstract )\bclass {source.stem}\b", code)
                and not re.search(r"^@(?:[\w.]+\.)?Disabled\b", code, re.M)):
            missing.append(source.relative_to(target).as_posix())
    return missing


def failed_part(target: Path, finished: bool) -> str | None:
    """What failed in the last run, named so the reader knows which numbers are short."""
    parts = [name for name, folder in (("the unit tests", "surefire-reports"), ("the integration tests", "failsafe-reports"))
             if failed_tests(target, [target / "target" / folder])]
    if not parts and failed_tests(target):
        return "the tests"  # Gradle's, whose exit code is a failed test's too
    parts += [] if finished else ["the build"]
    return " and ".join(filter(None, (", ".join(parts[:-1]), *parts[-1:]))) or None


def measure_contexts(target: Path) -> dict:
    """The whole test suite with Spring's cache statistics on, and what they say. Needs Docker for container tests."""
    if uses_containers(target) and (not shutil.which("docker") or run(["docker", "info"], target).returncode != 0):
        return {"not_run": "Docker isn't running, and the suite's container tests need it"}
    wrappers = [target / wrapper for wrapper in ("mvnw", "gradlew") if (target / wrapper).exists()]
    if not wrappers:
        tool, error = system_wrapper(target)
        if not tool or error:
            return {"not_run": "the commit has no build wrapper (mvnw or gradlew), and none could be made"}
    for wrapper in wrappers:
        wrapper.chmod(0o755)
    started = time.monotonic()
    env = {**os.environ, "LOGGING_LEVEL_ORG_SPRINGFRAMEWORK_TEST_CONTEXT_CACHE": "DEBUG"}
    done = run(suite_command(target), target, env)
    if any((target / name).exists() for name in ("build.gradle", "build.gradle.kts")):
        results = target / "build" / "test-results"
        sources = [source for task in sorted(results.iterdir()) if task.is_dir()
                   for source in gradle_test_output(task, task.name)] if results.is_dir() else []
    else:
        sources = maven_test_output(target, done.stdout + done.stderr)
    seconds = round(time.monotonic() - started, 1)
    times = test_times(target)
    if not times:
        return {"not_run": "the test run left no test reports" + ("" if done.returncode == 0 else ", and it failed")}
    failed = failed_part(target, done.returncode == 0)
    measured = context_statistics(sources, finished=not failed) or {
        "status": "partial" if failed else "complete", "contexts": [], "load_seconds": 0,
        "containers_started": 0, "container_seconds": 0, "peak_size": 0, "max_size": 0, "cache_misses": 0, "hits": 0,
        "caches": 0, "note": "No context or container start was logged."}
    return {**measured, **times, "run_seconds": seconds, "failed_part": failed, "left_out": left_out(target)}


RANDOM_ORDER = ("junit.jupiter.testclass.order.default=org.junit.jupiter.api.ClassOrderer$Random",
                "junit.jupiter.testmethod.order.default=org.junit.jupiter.api.MethodOrderer$Random")


def report_folders(target: Path) -> list[Path]:
    results = target / "build" / "test-results"
    return [target / "target" / "surefire-reports", target / "target" / "failsafe-reports",
            *([task for task in results.iterdir() if task.is_dir()] if results.is_dir() else [])]


def test_cases(target: Path, folders: list[Path] | None = None) -> list[ElementTree.Element]:
    """Every <testcase> of the last run's JUnit XML reports, Maven's or Gradle's."""
    cases = []
    for xml in (xml for folder in folders or report_folders(target) for xml in folder.glob("TEST-*.xml")):
        try:
            cases += ElementTree.parse(xml).iter("testcase")
        except ElementTree.ParseError:
            continue  # a report a killed fork left half-written holds nothing worth trusting
    return cases


def test_name(case: ElementTree.Element) -> str:
    return f"{case.get('classname')}." + re.sub(r"[\[(].*$", "", case.get("name", ""))


def failed_tests(target: Path, folders: list[Path] | None = None) -> set[str]:
    """Each test method with a failure or an error in the last run's JUnit XML reports."""
    return {test_name(case) for case in test_cases(target, folders)
            if case.find("failure") is not None or case.find("error") is not None}


def passed_tests(target: Path) -> set[str]:
    """Each test method that ran and passed, every time: one with a skipped case, or that passed only on a retry, shows
    nothing."""
    cases = test_cases(target)
    return {test_name(case) for case in cases} - {test_name(case) for case in cases for mark in case if mark.tag in (
        "failure", "error", "skipped", "flakyFailure", "flakyError")}


def test_times(target: Path) -> dict:
    """How many test methods ran, how long they took, from the JUnit XML reports, and the ten slowest classes. Surefire
    writes a thousands separator into times of 1000 s or more."""
    per_class, cases = Counter(), [case for case in test_cases(target) if case.find("skipped") is None]
    for case in cases:
        per_class[case.get("classname", "").rsplit(".", 1)[-1]] += float((case.get("time") or "0").replace(",", ""))
    return {"tests": len(cases), "test_seconds": round(sum(per_class.values()), 3),
            "harness_seconds": round(sum(per_class[name] for name in HARNESS_TESTS), 3),
            "slowest_classes": [{"class": name, "seconds": round(seconds, 3)}
                                for name, seconds in per_class.most_common(10)]} if per_class else {}


def order_randomly(target: Path, seed: int) -> None:
    """JUnit's random class and method order with this seed, in the clone's junit-platform.properties: Maven and
    Gradle both read it in the test JVM, which a -D on the Gradle command line never reaches."""
    settings = target / "src" / "test" / "resources" / "junit-platform.properties"
    settings.parent.mkdir(parents=True, exist_ok=True)
    text = settings.read_text(encoding="utf-8") if settings.is_file() else ""
    lines = [*RANDOM_ORDER, f"junit.jupiter.execution.order.random.seed={seed}"]
    settings.write_bytes((text + ("" if not text or text.endswith("\n") else "\n") + "\n".join(lines) + "\n").encode())


def order_findings(project: Path, base: str, seed: int, default: set[str], randomly: set[str]) -> list[dict]:
    """A finding for each test that fails in random order and passes in the default one: it needs what another test
    left behind, or leaves something another needs."""
    findings = []
    for test in sorted(randomly - default):
        owner, method = test.rsplit(".", 1)
        source = project / "src" / "test" / "java" / (owner.split("$")[0].replace(".", "/") + ".java")
        module = module_of_path(source, project, base) if source.is_file() else None
        if module is None:
            continue
        relative = source.relative_to(project).as_posix()
        finding = {**signal("test-depends-on-order", module, relative, 1, f"{owner.rsplit('.', 1)[1]}.{method}()"),
                   "area": "tests"}
        finding["detail"] += f" fails in random order (seed {seed}), passes in the default one"
        findings.append(finding)
    return findings


def random_order(target: Path, base: str, seed: int) -> tuple[dict, list[dict]]:
    """The whole suite twice in the clone, in the default order and in a random one, and what fails only in the
    second. Needs Docker for container tests."""
    if not shutil.which("docker") or run(["docker", "info"], target).returncode != 0:
        return {"not_run": "Docker isn't running, and the suite's container tests need it"}, []
    command = suite_command(target)
    runs = []
    for randomly in (False, True):
        for reports in (target / "target" / "surefire-reports", target / "target" / "failsafe-reports",
                        target / "build" / "test-results"):
            shutil.rmtree(reports, ignore_errors=True)
        if randomly:
            order_randomly(target, seed)
        done = run(command, target)
        # Gradle's exit code is a failed test's too; Maven ignores those here, so its own means the build broke.
        if done.returncode != 0 and "-Dmaven.test.failure.ignore=true" in command:
            return {"not_run": "the build failed before it could run every test"}, []
        runs.append((failed_tests(target), passed_tests(target)))
    (default, passed), (shuffled, passed_again) = runs
    findings = order_findings(target, base, seed, default, shuffled)

    def ids(tests: set[str]) -> list[str]:
        """The ids these tests' findings have, or would have: what tells a later --check that one ran."""
        return [finding["id"] for finding in order_findings(target, base, seed, set(), tests)]

    return {"seed": seed, "failed_in_both": len(default & shuffled), "only_in_random_order": len(findings),
            "failed": ids(default | shuffled), "passed": ids(passed & passed_again)}, findings


def baseline_failure(output: str) -> str:
    """baseline.py's whole message: its headline, the known causes, where the build output was saved and its last
    lines, which a cut from the end would lose."""
    saved = output.rfind("\nFull build output: ")
    start = output.rfind("ERROR: ", 0, saved) if saved >= 0 else -1
    return output[start:] if start >= 0 else output[-2000:]


def nullaway_preview(target: Path) -> dict | None:
    """What fix_nullaway.py would propose on the baselined clone, or None when it can't say: the page then
    leaves the preview out rather than show a partial one."""
    previewed = run([sys.executable, str(SCRIPTS / "fix_nullaway.py"), str(target), "--json"], target)
    try:
        return json.loads(previewed.stdout) if previewed.returncode == 0 else None
    except ValueError:
        return None


# The event a test publishes: OrderPlaced in publish(new Orders.OrderPlaced(
PUBLISHED = re.compile(r"\.publish\w*\s*\(\s*(?:\(\)\s*->\s*)?new\s+(?:\w+\.)*(\w+)")
# An ArchUnit rule's check(classes) throws when a class breaks it: an assertion too, as is a Modulith Scenario's wait.
ASSERTS = re.compile(r"\b(assert\w*|verify\w*|expect\w*|andExpect(?:All)?|fail|then|should\w*|StepVerifier|await)\s*\(|"
                     r"\.check\s*\(|\bassert\s+[^\s(]|\.(?:andWaitForStateChange|andVerify\w*|toArrive\w*|notToArrive\w*)\s*\(")
JAVA_COMMENT = re.compile(r'"""(?:\\[\s\S]|(?!""")[^\\])*"""|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|/\*[\s\S]*?\*/|//[^\n]*')
# Between a method's parentheses, with an annotation's own: @Header(KafkaHeaders.RECEIVED_KEY) String key.
PARAMETERS = r"[^()]*(?:\([^()]*\)[^()]*)*"
# The return type starts and ends with a character that is no space, or a long blank line takes seconds.
METHOD = re.compile(r"^[ \t]*(?:@[\w.]+(?:\([^)]*\))?\s*)*(?:(?:public|protected|private|static|final|default)\s+)*"
                    r"(?:<[^>]+>\s+)?[\w.](?:[\w.<>\[\], ?]*[\w>\]])?\s+(\w+)\s*\(" + PARAMETERS + r"\)\s*(?:throws [\w., ]+)?\s*\{", re.M)
SWALLOWED = re.compile(r"catch\s*\([^)]*\)\s*\{\s*(?://[^\n]*\s*)*\}")
ANY_EXCEPTION = re.compile(r"assertThrows\(\s*(Exception|Throwable|RuntimeException)\.class|"
                           r"isInstanceOf\(\s*(Exception|Throwable|RuntimeException)\.class")
ASSUMES = re.compile(r"\bassume(True|False|That)\s*\(")


def without_literals(code: str) -> str:
    """The code at its length, its strings and characters blank: a brace or a call in one is only text."""
    return JAVA_COMMENT.sub(lambda part: re.sub(r"[^\n]", " ", part.group(0)), code)


def body_end(plain: str, start: int) -> int:
    """Where the body that starts here ends, in code without literals."""
    depth, end = 1, start
    while depth and end < len(plain):
        depth += {"{": 1, "}": -1}.get(plain[end], 0)
        end += 1
    return end - 1


# A call on something: page.showsTotal(, new OrderPage().showsTotal(, or on what a call with arguments returned.
CALL_ON = re.compile(r"(?:\b(\w+)(?:\(\))?|\))\s*\.\s*(\w+)\s*\(")
OWN_CALL = re.compile(r"(?<![\w.])(?<!\)\.)(?:(this|super)\s*\.\s*)?(\w+)\s*\(")


def assertion_check(tests: dict[Path, str], project: Path) -> Callable[[Path, str], bool]:
    """asserts(source, body) for the test sources, without literals: whether a method body of that source asserts,
    itself or through a helper: a method of its file or a superclass, or of another test class it calls through a
    variable, such as a page object. The nearest class with a method of that name decides, and each overload there must
    assert. A class name two files share is followed only from its own package; a call on anything unknown counts as one of the file's own."""
    find = class_finder(tests, project)
    parents, held = {}, {}
    methods = defaultdict(list)
    for source, code in tests.items():
        parent = re.search(rf"\bclass\s+{source.stem}\b[^{{]*?\bextends\s+(\w+)", code)
        parents[source] = find(source, parent.group(1)) if parent else None
        held[source] = {name: kind for kind, name in
                        re.findall(r"\b([A-Z]\w*)(?:<[^;(){}]*>)?\s+(\w+)\s*[;=,)]", code)}
        for method in METHOD.finditer(code):
            methods[source, method.group(1)].append(code[method.end():body_end(code, method.end())])
    asserting = set()

    def family(source: Path | None) -> list[Path]:
        found = []
        while source and source not in found:
            found.append(source)
            source = parents[source]
        return found

    def asserts(source: Path, body: str, trusted: tuple = ()) -> bool:
        kin = family(source)

        def checked(start: list[Path], name: str) -> bool:
            helper = next(((owner, name) for owner in start if (owner, name) in methods), None)
            return helper in asserting or helper is not None and helper == trusted
        return bool(ASSERTS.search(body)) or any(
            checked(kin[on == "super":], name) for on, name in OWN_CALL.findall(body)) or any(
            checked(family(find(source, next((held[owner][on] for owner in kin if on in held[owner]), on))) or [source], name)
            for on, name in CALL_ON.findall(body) if on != "super")

    while True:  # a helper that calls an asserting helper asserts too, and so does one that calls its own overload
        more = {helper for helper, overloads in methods.items() if helper not in asserting
                and any(ASSERTS.search(body) or asserts(helper[0], body) for body in overloads)
                and all(asserts(helper[0], body, helper) for body in overloads)}
        if not more:
            return asserts
        asserting |= more


def echoes_mock(body: str) -> bool:
    """Whether every value the test asserts on is one it told a mock to return: it then checks only the mock."""
    returned = set(re.findall(r"thenReturn\(\s*([\w.\"']+)\s*\)", body))
    expected = (re.findall(r"assertEquals\(\s*([\w.\"']+)\s*,", body)
                + re.findall(r"\.is(?:EqualTo|SameAs)\(\s*([\w.\"']+)\s*\)", body))
    # Every assertion must be one of those: a test that also checks a sorted list computes something.
    return bool(returned and expected) and set(expected) <= returned and len(expected) == len(ASSERTS.findall(body))


# A repository's count() asserted to a number, or count(*) over a table with no where before the string ends.
WHOLE_TABLE_COUNT = re.compile(r"\.count\(\)\s*\)\s*\.(?:(?:isEqualTo|hasValue)\(\s*[\d_]+L?\s*\)|isOne\b|isZero\b)|"
                               r"assertEquals\(\s*\d+L?\s*,\s*\w+\.count\(\)\s*\)|"
                               r"count\(\*\)\s+from\s+[\w.]+\s*\"", re.I)
AUTOWIRED_FIELD = re.compile(r"^[ \t]*@Autowired\s+(?:@[\w.]+(?:\([^)]*\))?\s+)*"
                             r"(?:(?:private|protected|public|final)\s+)*([\w.]+)(?:<[^>]*>)?\s+\w+\s*;", re.M)
WEB_CLIENT = re.compile(r"\b(?:MockMvc|MockMvcTester|WebTestClient|RestTestClient|TestRestTemplate|LocalServerPort|"
                        r"AutoConfigureMockMvc|AutoConfigureWebTestClient|AutoConfigureRestTestClient)\b")
DATA_ACCESS = {"JdbcClient", "JdbcTemplate", "NamedParameterJdbcTemplate", "JdbcAggregateTemplate", "EntityManager",
               "TestEntityManager", "DataSource"}
REPOSITORY_TYPE = re.compile(r"^@Repository\b[^{]*?\b(?:class|interface)\s+(\w+)|"
                             r"\binterface\s+(\w+)\s+extends\s+[^{]*\bRepository\s*<", re.M)


def repository_types(project: Path) -> set[str]:
    """The production classes annotated @Repository and the interfaces extending a Spring Data repository."""
    root = project / "src" / "main" / "java"
    found = set()
    for source in root.rglob("*.java") if root.is_dir() else ():
        text = source.read_text(encoding="utf-8", errors="replace")
        found |= {match.group(1) or match.group(2) for match in REPOSITORY_TYPE.finditer(text)}
    return found


def tests_repositories_alone(source: Path | None, texts: dict[Path, str], find: Callable[[Path, str], Path | None],
                             repositories: set[str]) -> str:
    """The @Autowired fields of a test class and its superclasses when they are all repositories or plain data access,
    at least one a repository, and nothing calls the application over HTTP; otherwise nothing. Constructor injection
    isn't read: such a class is never reported."""
    chain, seen = [], set()
    while source and source not in seen:
        seen.add(source)
        chain.append(texts[source])
        parent = re.search(rf"\bclass\s+{source.stem}\b[^{{]*?\bextends\s+(\w+)", texts[source])
        source = find(source, parent.group(1)) if parent else None
    code = "\n".join(chain)
    fields = list(AUTOWIRED_FIELD.finditer(code))
    types = {field.group(1).rsplit(".", 1)[-1] for field in fields}
    is_repository = {kind for kind in types if kind in repositories or kind.endswith("Repository")}
    if WEB_CLIENT.search(code) or not is_repository or types - is_repository - DATA_ACCESS:
        return ""
    return "\n".join(" ".join(field.group(0).split()) for field in fields)


def test_signals(project: Path, base: str) -> list[dict]:
    """A finding for each test method that asserts nothing, or only what its mock returns, swallows an exception,
    accepts any exception, or skips itself on an assumption, and for each whole-application test class that exercises
    repositories alone. Signals for a reader to weigh, not gates: the evidence that such tests miss bugs is
    correlational, and a helper the scan can't follow may do the asserting."""
    findings = []
    shapes = test_contexts(project)["shapes"]
    spring_tests = {path for shape in shapes for path in shape["classes"]}
    repositories = repository_types(project)
    sources = test_sources(project)
    texts = {source: source.read_text(encoding="utf-8", errors="replace") for source in sources}
    find = class_finder(sources, project)
    # Comments go, strings stay: a "http://" in a string isn't a comment that hides the rest of its line.
    codes = {source: JAVA_COMMENT.sub(lambda part: part.group(0) if part.group(0)[0] in "\"'"
                                      else "\n" * part.group(0).count("\n"), text) for source, text in texts.items()}
    plains = {source: without_literals(code) for source, code in codes.items()}
    asserts = assertion_check(plains, project)
    # Only a context no other kind of whole-application test shares: joining a shared one with a database costs nothing,
    # and moving such a test to a slice adds a context.
    repositories_alone = {}
    for shape in shapes:
        if any(setting.startswith("@SpringBootTest") for setting in shape["settings"]):
            fields = {path: tests_repositories_alone(project / path, texts, find, repositories) for path in shape["classes"]}
            if all(fields.values()):
                repositories_alone.update(fields)
    for source in sources:
        module = module_of_path(source, project, base)
        text = texts[source]
        if module is None or not TEST_METHOD.search(text):
            continue
        relative = source.relative_to(project).as_posix()
        autowired = repositories_alone.get(relative, "")
        declared = re.search(rf"\bclass\s+{source.stem}\b", text)
        if autowired and declared:
            line = text.count("\n", 0, declared.start()) + 1
            findings.append({**signal("whole-application-repository-test", module, relative, line, source.stem),
                             "area": "tests", "excerpt": autowired})
        code, plain = codes[source], plains[source]
        for match in TEST_METHOD.finditer(plain):
            named = METHOD.search(plain, match.start())
            if not named:
                continue
            name, end = named.group(1), body_end(plain, named.end())
            line, body = code.count("\n", 0, named.start()) + 1, code[named.end():end]
            if re.search(r"@Test\s*\(\s*expected\b", code[match.start():named.end()]):
                continue
            # A property returns its verdict; a void test that merely takes a boolean argument doesn't.
            returns_verdict = re.search(rf"\bboolean\s+{name}\s*\(", named.group(0))
            checks = (("test-without-assertion", not returns_verdict and not asserts(source, plain[named.end():end])),
                      ("test-echoes-mock", echoes_mock(body)),
                      ("test-swallows-exception", bool(SWALLOWED.search(body))),
                      ("test-expects-any-exception", bool(ANY_EXCEPTION.search(body))),
                      ("test-assumes", bool(ASSUMES.search(body))),
                      ("test-counts-the-whole-table", relative in spring_tests and bool(WHOLE_TABLE_COUNT.search(body))))
            findings += [{**signal(rule, module, relative, line, f"{source.stem}.{name}()"), "area": "tests"}
                         for rule, found in checks if found]
    return findings


ASYNC_WORK = re.compile(r"^[ \t]*@(Async|EventListener|TransactionalEventListener|ApplicationModuleListener|Scheduled|"
                        r"KafkaListener|RabbitListener|JmsListener|SqsListener)\b", re.M)


def parameter_types(code: str) -> str:
    """The parameter types of the method whose parentheses the code starts with, as in (OrderPlaced, String)."""
    listed = re.sub(r"@[\w.]+(?:\s*\([^()]*\))?|\bfinal\b", " ", re.match(rf"\s*\(({PARAMETERS})\)", code).group(1))
    while listed != (listed := re.sub(r"<[^<>]*>", "", listed)):
        pass
    return "(" + ", ".join(" ".join(parameter.split()[:-1]) for parameter in listed.split(",") if parameter.strip()) + ")"


def async_signals(project: Path, base: str) -> list[dict]:
    """A finding for each method that runs later (on another thread, a schedule or a broker's delivery) in a class no
    test refers to once comments, strings and imports are left out. It starts a review: a workflow test can prove the
    outcome without naming the class, and a test that names it can prove nothing. A Scenario test of the listener's
    module that publishes its event counts: it waits for what the listener does."""
    words, published = set(), defaultdict(set)
    for source in test_sources(project, "java", "kotlin", "groovy"):
        code = JAVA_COMMENT.sub(" ", source.read_text(encoding="utf-8", errors="replace"))
        named = set(re.findall(r"\w+", re.sub(r"^\s*import\s[^;\n]*", " ", code, flags=re.M)))
        words |= named
        if "Scenario" in named:
            published[module_of_path(source, project, base)] |= set(PUBLISHED.findall(code))
    findings = []
    for source in sorted((project / "src" / "main" / "java").rglob("*.java")):
        module = module_of_path(source, project, base)
        if module is None or source.stem in words:
            continue
        code = JAVA_COMMENT.sub(lambda part: "\n" * part.group(0).count("\n"),
                                source.read_text(encoding="utf-8", errors="replace"))
        relative = source.relative_to(project).as_posix()
        runs = {}
        for match in ASYNC_WORK.finditer(code):
            method = METHOD.search(code, match.start())
            if method:
                runs.setdefault((method.start(1), method.group(1), parameter_types(code[method.end(1):])), []).append("@" + match.group(1))
        for (at, name, types), annotations in runs.items():
            if types[1:-1].rpartition(".")[2] in published[module] and any(
                    annotation.endswith(("EventListener", "ApplicationModuleListener")) for annotation in annotations):
                continue
            findings.append({**signal("async-code-without-test-reference", module, relative, code.count("\n", 0, at) + 1,
                                      f"{source.stem}.{name}{types} runs {' and '.join(annotations)}"), "area": "tests"})
    return findings


TRANSACTIONAL = re.compile(r"@Transactional\b(\s*\([^)]*\))?")
NO_TRANSACTION = re.compile(r"readOnly\s*=\s*true|\b(?:NOT_SUPPORTED|NEVER|SUPPORTS)\b")
EVENT_LISTENER = re.compile(r"@(?:[\w.]+\.)?EventListener\b(\s*\([^)]*\))?")
# The type of a method's only parameter: OrderPlaced in (final @NonNull Orders.OrderPlaced event) {
ONLY_PARAMETER = re.compile(r"\(\s*(?:final\s+|@\w+\s+)*(?:\w+\.)*(\w+)(?:<[^()]*>)?\s+\w+\s*\)[^()]*$")
TYPE = re.compile(r"((?:@[\w.]+(?:\([^)]*\))?\s*)*)(?:(?:public|final|abstract|sealed)\s+)*\bclass\s+(\w+)([^{]*)\{")


def in_transaction(annotations: str) -> bool:
    found = TRANSACTIONAL.search(annotations)
    return bool(found) and not NO_TRANSACTION.search(found.group(1) or "")


def published_events(method: str) -> list[str]:
    """X for publishEvent(new X(...)) and publishEvent(X.of(...)), and the type of a variable it passes."""
    passed = re.findall(r"\bpublishEvent\(\s*(?:new\s+)?([\w.]+)", method)
    for variable in [name for name in passed if re.fullmatch(r"[a-z]\w*", name)]:
        passed += re.findall(rf"\b([A-Z][\w.]*)(?:<[^;(){{}}]*>)?\s+{variable}\b", method)
        passed += re.findall(rf"\b{variable}\s*=\s*(?:new\s+)?([\w.]+)", method)
    return re.findall(r"\b[A-Z]\w*", " ".join(passed))


def transaction_signals(project: Path, base: str) -> list[dict]:
    """A transaction that calls an @Async method, or publishes an event to an @Async @EventListener. Both can run
    before the commit, and also run after a rollback."""
    sources = {source: JAVA_COMMENT.sub(lambda part: "\n" * part.group(0).count("\n"),
                                        source.read_text(encoding="utf-8", errors="replace"))
               for source in sorted((project / "src" / "main" / "java").rglob("*.java"))}
    findings = []

    def add(source: Path, at: int, text: str):
        module = module_of_path(source, project, base)
        if module is not None:
            line = sources[source].count("\n", 0, at) + 1
            lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
            findings.append({**signal("background-work-before-commit", module, source.relative_to(project).as_posix(),
                                      line, text),
                             "area": "correctness", "excerpt": "\n".join(lines[max(0, line - 3):line + 2])})

    background = defaultdict(set)
    listeners = []
    for source, code in sources.items():
        declared = TYPE.search(code) if "@Async" in code else None
        if declared:
            asynchronous = [method for method in METHOD.finditer(code)
                            if re.search(r"@Async\b", declared.group(1) + method.group(0))]
            methods = {method.group(1) for method in asynchronous}
            for method in asynchronous:
                listener = EVENT_LISTENER.search(method.group(0))
                if listener:
                    events = (re.findall(r"(\w+)\.class", listener.group(1) or "")
                              or ONLY_PARAMETER.findall(method.group(0)))
                    listeners.append((source, method.start(), declared.group(2), events))
            for name in [declared.group(2), *re.findall(r"\w+", declared.group(3).partition("implements")[2])]:
                background[name] |= methods
    publishers = {}
    for source, code in sources.items():
        declared = TYPE.search(code) if "@Transactional" in code else None
        if not declared:
            continue
        types = {name: kind for kind, name in re.findall(r"\b([A-Z]\w*)\s+(\w+)\s*[;,)]", code)}
        called = {}
        for method in METHOD.finditer(code):
            own = TRANSACTIONAL.search(method.group(0))
            if not in_transaction(method.group(0) if own else declared.group(1)):
                continue
            depth, end = 1, method.end()
            while depth and end < len(code):
                depth += {"{": 1, "}": -1}.get(code[end], 0)
                end += 1
            body = code[method.end():end]
            if "afterCommit" in body:
                continue
            for call in re.finditer(r"\b(\w+)\.(\w+)\(", body):
                kind = types.get(call.group(1))
                if call.group(2) in background.get(kind, ()):
                    called.setdefault(kind, method.end() + call.start())
            for event in published_events(code[method.start():end]):
                publishers.setdefault(event, declared.group(2))
        for kind, at in called.items():
            add(source, at, f"{declared.group(2)} calls @Async methods of {kind} inside its transaction")
    reported = set()
    for source, at, name, events in listeners:
        event = next((event for event in events if event in publishers), None)
        if event and source not in reported:
            reported.add(source)
            add(source, at, f"{name} handles {event} in an @Async @EventListener, before {publishers[event]} commits")
    return findings


# The files remote_call_signals needs: the rest of a large project would take seconds to clear of comments.
ABOUT_CALLS = re.compile(r"Exchange|FeignClient|Retryable|HttpService|\.NotFound\b|onStatus|StatusHandler|setErrorHandler|AdapterDecorator")
HTTP_INTERFACE = re.compile(r"@(?:[\w.]+\.)?(?:(?:Get|Post|Put|Patch|Delete|Http)Exchange|FeignClient)\b")
GET_EXCHANGE = re.compile(r"@(?:[\w.]+\.)?(?:Get|Http)Exchange\b")
RETRYABLE = re.compile(r"@(?:[\w.]+\.)?Retryable\b")
# What can turn an HTTP interface's 404 into something else, wherever it is set up.
HANDLES_404 = re.compile(r"NotFound(?:RestClient|WebClient)AdapterDecorator|[eE]xchangeAdapterDecorator\b|"
                         r"\b(?:defaultStatusHandler|onStatus|setErrorHandler)\s*\(|"
                         r"\b(?:HttpClientErrorException|WebClientResponseException)\.NotFound\b")
# The project sets its clients up itself. Otherwise a library does, and it may register the decorator.
OWN_CLIENTS = re.compile(r"\bHttpServiceProxyFactory\s*\.\s*builder|@(?:[\w.]+\.)?ImportHttpServices\b|\bAbstract\w*HttpServiceRegistrar\b")
NAMED_FACTORY = re.compile(r'@Qualifier\s*\(\s*"(\w+)"\s*\)\s*(?:final\s+)?HttpServiceProxyFactory\b')
# The exceptions a 4xx is one of, for each kind of client, and those every failure is one of.
REST_REFUSALS = {"RestClientException", "RestClientResponseException", "HttpStatusCodeException", "HttpClientErrorException"}
WEB_REFUSALS = {"WebClientException", "WebClientResponseException"}
FEIGN_REFUSALS = {"FeignException", "FeignClientException"}
REFUSALS = {"RestClient": REST_REFUSALS, "RestTemplate": REST_REFUSALS, "RestOperations": REST_REFUSALS, "WebClient": WEB_REFUSALS}
EVERY_FAILURE = {"Exception", "RuntimeException", "Throwable"}
# What narrows a retry without naming what it repeats, or leaves it a single attempt.
NARROWED_RETRY = re.compile(r"\b(?:excludes?|noRetryFor|predicate|exceptionExpression|interceptor)\s*=|"
                            r"\bmaxRetries\s*=\s*0\s*[lL]?\s*[,)]|\bmaxAttempts\s*=\s*1\s*[,)]")
# Spring Retry's list for the recovery: it doesn't choose what is repeated.
NOT_RECOVERABLE = re.compile(r"\bnotRecoverable\s*=\s*(?:\{[^}]*\}|[\w.]+)")
# The method decides itself what a 4xx becomes, so the retry may never see one.
READS_THE_STATUS = re.compile(r"\bonStatus\s*\(|\.\s*exchange\w*\s*\(\s*(?:\(|\w+\s*->)")
CAUGHT = re.compile(r"\bcatch\s*\(([^()]*)\)\s*\{")


def spares_refusals(code: str, refusals: set[str], everything: bool) -> bool:
    """Whether the code keeps a 4xx from the retry around it: it reads the status, or catches the exception and returns
    or throws another one without it as the cause, since a retry looks through the causes. A retry of everything
    repeats that other one all the same."""
    if READS_THE_STATUS.search(code):
        return True
    for caught in CAUGHT.finditer(code):
        *types, variable = caught.group(1).replace("|", " ").split() or [""]
        if not {name.rpartition(".")[2] for name in types} & (refusals | EVERY_FAILURE):
            continue
        block = code[caught.end():body_end(code, caught.end())]
        kept = re.search(rf"\bthrow\s+{variable}\s*;|\bthrow\b[^;]*[(,]\s*{variable}\s*[,)]", block)
        if not re.search(r"\bthrow\b", block) or re.search(r"\breturn\b", block) or not everything and not kept:
            return True
    return False


def declaration(plain: str, at: int) -> tuple[str, str]:
    """What an annotation that ends here sits on, past the other annotations: its header, and its body ("" without
    one)."""
    while other := re.compile(r"\s*@(?!interface\b)[\w.]+").match(plain, at):
        at = other.start() + len(annotation(plain, other.start(), other.end()))
    opens = re.compile(r"[;{]").search(plain, at)
    if not opens:
        return plain[at:], ""
    body = plain[opens.end():body_end(plain, opens.end())] if opens.group(0) == "{" else ""
    return plain[at:opens.start()], body


def remote_call_signals(project: Path, base: str) -> list[dict]:
    """Two ways a failed HTTP call surprises its caller. An HTTP interface promises an Optional for a GET, one finding
    for each interface, the project sets the client up itself, and nothing in the main code handles a 404, which throws. A @Retryable around an HTTP call, in
    its method or one of the same class that it calls, repeats every failure, so a 4xx too."""
    texts = {source: text for source in sorted((project / "src" / "main" / "java").rglob("*.java")) if source.is_file()
             for text in [source.read_text(encoding="utf-8", errors="replace")] if ABOUT_CALLS.search(text)}
    plain = {source: without_literals(text) for source, text in texts.items()}
    whole = "\n".join(plain.values())
    interfaces = {source: re.findall(r"\binterface\s+(\w+)", code) for source, code in plain.items() if HTTP_INTERFACE.search(code)}
    clients = dict(REFUSALS)
    for source, names in interfaces.items():
        # Spring's own HTTP interfaces run on a RestClient or a WebClient.
        refused = FEIGN_REFUSALS if "FeignClient" in plain[source] else REST_REFUSALS | WEB_REFUSALS
        clients.update(dict.fromkeys(names, refused))
    findings = []

    def add(rule: str, source: Path, at: int, text: str):
        module = module_of_path(source, project, base)
        if module is not None:
            line = plain[source].count("\n", 0, at) + 1
            lines = texts[source].splitlines()
            findings.append({**signal(rule, module, source.relative_to(project).as_posix(), line, text),
                             "area": "correctness", "excerpt": "\n".join(lines[max(0, line - 3):line + 2])})

    def owner(source: Path, at: int) -> str:
        code = plain[source]
        around = [declared.group(1) for declared in re.finditer(r"\b(?:class|interface|record|enum)\s+(\w+)[^;{]*\{", code[:at])
                  if body_end(code, declared.end()) >= at]
        return around[-1] if around else source.stem

    from_library = any(not re.search(rf"\bHttpServiceProxyFactory\s+{name}\s*\(", whole)
                       for text in texts.values() for name in NAMED_FACTORY.findall(text))
    for source in interfaces if OWN_CLIENTS.search(whole) and not from_library and not HANDLES_404.search(whole) else ():
        reported = set()
        for match in GET_EXCHANGE.finditer(plain[source]):
            written = annotation(plain[source], match.start(), match.end())
            end = match.start() + len(written)
            if match.group(0).endswith("HttpExchange") and not re.search(
                    r'\bmethod\s*=\s*"GET"', texts[source][match.start():end]):
                continue
            method = re.match(r"\s*(?:public\s+)?(?:java\.util\.)?Optional\s*<(?!\s*(?:[\w.]+\.)?ResponseEntity\b).*?(\w+)\s*\(",
                              declaration(plain[source], end)[0], re.S)
            name = owner(source, match.start())
            if method and name not in reported:
                reported.add(name)
                add("optional-client-method-throws-on-404", source, match.start(),
                    f"{name}.{method.group(1)} returns Optional, but a 404 throws an exception: only a 2xx without a body "
                    "gives an empty one")
    for source, code in plain.items():
        if "defaultStatusHandler" in whole:
            break
        fields = {name: clients[kind] for kind, name in re.findall(r"\b([A-Z]\w*)\s+(\w+)\s*[;,)=]", code) if kind in clients}
        for match in RETRYABLE.finditer(code):
            arguments = annotation(code, match.start(), match.end())
            if NARROWED_RETRY.search(arguments):
                continue
            named = set(re.findall(r"\b(\w+)\.class\b", NOT_RECOVERABLE.sub("", arguments)))
            header, body = declaration(code, match.start() + len(arguments))
            whole_type = re.search(r"\b(?:class|interface)\s+(\w+)", header)
            on_client = source in interfaces and ("interface" in header if whole_type else not body)
            called = {call.group(2) for call in OWN_CALL.finditer(body)}
            reached = body + "".join(code[method.end():body_end(code, method.end())] for method in METHOD.finditer(code)
                                     if method.group(1) in called)
            refusals = set().union(*(refused for field, refused in fields.items() if re.search(rf"\b{field}\s*\.", reached)),
                                   *(clients[name] for name in interfaces.get(source, ()) if on_client))
            everything = not named or bool(named & EVERY_FAILURE)
            if not refusals or not everything and not named & refusals or spares_refusals(reached, refusals, everything):
                continue
            name = re.search(r"(\w+)\s*\(", header)
            if whole_type or name:
                add("retry-repeats-every-failure", source, match.start(),
                    (whole_type.group(1) if whole_type else f"{owner(source, match.start())}.{name.group(1)}")
                    + " retries every failure of an HTTP call, also a 400, which can't pass")
    return findings


EVENT_REGISTRY = re.compile(r"spring-modulith-(?:starter|events)-(?:jdbc|jpa|mongodb|neo4j)\b")
REGISTERED_LISTENER = re.compile(r"@(?:[\w.]+\.)?(?:ApplicationModuleListener|TransactionalEventListener)\b")
RESUBMITTER = re.compile(r"\b(FailedEventPublications|IncompleteEventPublications)\b")
RESUBMITS = re.compile(r"(?:\.|::)\s*resubmit\w*")
# A crashed instance leaves events it hadn't started PUBLISHED, the ones it was running PROCESSING and the ones it was
# retrying RESUBMITTED, so each is needed. Spring Modulith 2.0 and 2.1 also read "resubmission".
STALENESS = (("published",), ("processing",), ("resubmitted", "resubmission"))
# No digit but 0, in Boot's simple form (0s) or ISO-8601 (PT0S, P0D).
ZERO_DURATION = re.compile(r"(?i)[PT0.NUSMHD]+")
# Spring Modulith 1.x reads the key without "events".
REPUBLISH_ON_RESTART = {"spring.modulith.events.republishoutstandingeventsonrestart",
                        "spring.modulith.republishoutstandingeventsonrestart"}
CONFIG_DOCUMENT = re.compile(r"^[#!]?---[ \t]*$", re.M)
DEV_PROFILE = re.compile(r"(?i)(?<![a-z0-9])(?:dev|local|test|e2e|ci(?![a-z]))")
NEGATED_PROFILE = re.compile(r"!\s*(?:\([^)]*\)|[\w.-]+)")
PLACEHOLDER_DEFAULT = re.compile(r"\$\{[^:}]*:([^}]*)\}")
BUILD_COMMENT = {".xml": re.compile(r"<!--[\s\S]*?-->"), ".toml": re.compile(r"^[ \t]*#.*$", re.M)}
# Only comments that start a line: "//" and "/*" also occur inside URLs and globs.
GRADLE_COMMENT = re.compile(r"^[ \t]*(?://.*$|/\*[\s\S]*?\*/)", re.M)


def development_only(profile: str) -> bool:
    """Whether every alternative of an on-profile expression, or the one profile named, needs a development or test
    profile."""
    return all(DEV_PROFILE.search(choice) for choice in re.split(r"[|,]", NEGATED_PROFILE.sub("", profile)))


def main_configs(project: Path) -> list[dict[str, str]]:
    """What the shipped application*.properties and .yml files set, in relaxed form (lower case, no - or _): the base
    with each profile's own on top, for every profile but the development and test ones, or the base alone when there
    is no such profile."""
    base, profiles = {}, defaultdict(dict)
    for path in sorted((project / "src" / "main" / "resources").glob("application*")):
        if path.suffix not in (".properties", ".yml", ".yaml") or not path.is_file():
            continue
        for document in CONFIG_DOCUMENT.split(path.read_text(encoding="utf-8-sig", errors="replace")):
            if path.suffix == ".properties":
                pairs = re.findall(r"^[ \t]*([\w.\-\[\]]+)[ \t]*[=:][ \t]*(.*?)[ \t]*$", document, re.M)
            else:
                pairs, nesting = [], []
                for line in YAML_KEY.finditer(YAML_COMMENT.sub("", document)):
                    while nesting and nesting[-1][0] >= len(line[1]):
                        nesting.pop()
                    nesting.append((len(line[1]), line[2]))
                    pairs.append((".".join(key for _, key in nesting), line[3] or ""))
            values = {re.sub(r"[-_]", "", key.lower()): value.strip("\"'") for key, value in pairs}
            profile = values.get("spring.config.activate.onprofile") or path.stem.removeprefix("application").strip("-")
            (profiles[profile] if profile else base).update(values)
    return [{**base, **values} for profile, values in profiles.items() if not development_only(profile)] or [base]


def missing_staleness(config: dict[str, str]) -> list[str]:
    """The staleness settings this configuration leaves unset or at zero."""
    durations = {key: PLACEHOLDER_DEFAULT.sub(r"\1", value) for key, value in config.items()}
    return [names[0] for names in STALENESS
            if not any(value and not ZERO_DURATION.fullmatch(value) for value in
                       (durations.get(f"spring.modulith.events.staleness.{name}") for name in names))]


def build_text(path: Path) -> str:
    """A build file with its comments blanked, lines kept, so a commented-out dependency isn't declared."""
    return BUILD_COMMENT.get(path.suffix, GRADLE_COMMENT).sub(lambda part: "\n" * part.group(0).count("\n"),
                                                              path.read_text(encoding="utf-8", errors="replace"))


def event_retry_signals(project: Path) -> list[dict]:
    """A finding when Spring Modulith stores event publications in a database and listeners use it, but nothing runs a
    failed one again: no resubmission call and no republish on restart, or only calls that read FAILED ones
    (FailedEventPublications, or ResubmissionOptions) while no one configuration has every staleness setting, which
    leaves some of what a crashed instance held unfinished for good."""
    builds = ("pom.xml",) if (project / "pom.xml").is_file() else (*GRADLE_BUILD_FILES, "gradle/libs.versions.toml")
    declared = next(((path, match) for path in (project / name for name in builds)
                     if path.is_file()
                     for match in [EVENT_REGISTRY.search(build_text(path))] if match),
                    None)
    if not declared:
        return []
    code = [JAVA_COMMENT.sub(" ", source.read_text(encoding="utf-8", errors="replace"))
            for source in (project / "src" / "main" / "java").rglob("*.java") if source.is_file()]
    if not any(REGISTERED_LISTENER.search(text) for text in code):
        return []
    resubmitting = [text for text in code if RESUBMITTER.search(text) and RESUBMITS.search(text)]
    configs = main_configs(project)
    if (any(config.get(key, "").lower() == "true" for config in configs for key in REPUBLISH_ON_RESTART)
            or any("resubmitIncompletePublicationsOlderThan" in text or "resubmitIncompletePublications" in text
                   and "ResubmissionOptions" not in text for text in resubmitting)):
        return []
    if resubmitting:
        unset = min(map(missing_staleness, configs), key=len)
        if not unset:
            return []
        problem = ("events a crashed instance left may never rerun: set spring.modulith.events.staleness."
                   + ", .".join(unset))
    else:
        problem = ("event publications are stored, but nothing resubmits one whose listener failed or whose instance "
                   "died")
    path, match = declared
    line = build_text(path).count("\n", 0, match.start()) + 1
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    relative = path.relative_to(project).as_posix()
    return [{**signal("failed-events-never-retried", "(build)", relative, line, f"{match.group(0)}: {problem}"),
             "area": "correctness", "excerpt": "\n".join(lines[max(0, line - 3):line + 2])}]


def test_counts(project: Path, base: str) -> dict[str, int]:
    """Test methods per module, so a fix that deletes tests to clear a finding shows up."""
    counts = Counter()
    for source in test_sources(project):
        module = module_of_path(source, project, base)
        if module:
            counts[module] += len(TEST_METHOD.findall(source.read_text(encoding="utf-8", errors="replace")))
    return dict(counts)


def action_of(finding: dict) -> str:
    return "fix" if finding["area"] != "comments" else "encode" if finding["rule"] == "constraint-comment" else "prune"


def work_items(findings: list[dict]) -> list[dict]:
    """One item per rule and module, since a rule's findings in one module share a cause and are fixed together. A
    gate finding is fixed in the code; a constraint comment is encoded as a test or type with the add-rule skill; the
    other comment signals are pruned. The signals of one module are one item per
    action, so a single comment to prune doesn't weigh as much as a rule broken in fifty classes."""
    grouped = defaultdict(list)
    for finding in findings:
        action = action_of(finding)
        grouped[(finding["rule"] if action == "fix" else action, finding["module"])].append(finding)
    items = []
    for (key, module), members in grouped.items():
        kind = members[0]["kind"]
        action = action_of(members[0])
        merged = f"comments.{action}"
        rules = sorted({finding["rule"] for finding in members})
        # The id stays put when fixes leave one kind of signal in the item, so --check still finds it.
        items.append({"id": "W-" + finding_id(key if action == "fix" else merged, module)[:8], "action": action,
                      "kind": kind, "rule": rules[0] if len(rules) == 1 else merged,
                      "module": module, "area": members[0]["area"], "count": len(members),
                      "findings": [finding["id"] for finding in members]})
    return sorted(items, key=lambda item: (item["kind"] != "gate", -item["count"], item["rule"], item["module"]))


# Rules whose findings all have one cause, wherever they are: one Clock bean, one toString policy.
ONE_CAUSE = {"CodeRulesTests.timeComesFromAClock", "CodeRulesTests.recordsKeepSecretsOutOfToString"}


def cause_of(finding: dict) -> str:
    """What one change fixes: the type others reach into for a module breach, the package for NullAway, nothing more
    for a rule with one cause, and otherwise the module, as for a work item."""
    rule, detail = finding["rule"], finding["detail"]
    if rule in ONE_CAUSE:
        return "everywhere"
    if rule == "ModuleBoundariesTests.internal":
        reached = re.search(r"non-exposed type ([\w.$]+)", detail)
        if reached:
            return "uses " + shorten(reached.group(1))
    if rule == "NullAway":
        return detail.split(" ", 1)[0].rsplit("/", 1)[0].removeprefix("src/main/java/").replace("/", ".")
    return finding["module"]


def causes(findings: list[dict]) -> list[dict]:
    """The findings grouped by rule and cause, largest first: what a reader or an agent fixes in one change."""
    grouped = defaultdict(list)
    for finding in findings:
        grouped[(finding["rule"], cause_of(finding))].append(finding)
    return sorted(({"id": "C-" + finding_id(rule, cause)[:8], "rule": rule, "cause": cause, "kind": members[0]["kind"],
                    "area": members[0]["area"], "action": action_of(members[0]), "count": len(members),
                    "modules": dict(Counter(finding["module"] for finding in members).most_common()),
                    "sample": members[0]["detail"], "findings": [finding["id"] for finding in members]}
                   for (rule, cause), members in grouped.items()),
                  key=lambda entry: (entry["kind"] != "gate", -entry["count"], entry["rule"], entry["cause"]))


def module_api_declared(source: Path) -> bool:
    """Whether any module states what it exposes: an @ApplicationModule or @NamedInterface in a package-info.java."""
    return any(re.search(r"@(?:org\.springframework\.modulith\.)?(?:ApplicationModule|NamedInterface)\b",
                         path.read_text(encoding="utf-8", errors="replace"))
               for path in (source / "src" / "main" / "java").rglob("package-info.java"))


def code_modules(report: dict) -> list[dict]:
    """The rows of modules that hold main code: not the project's root and build, nor a package only tests are in."""
    return [row for row in report["modules"] if row["module"] not in PROJECT_ROWS and not row.get("test_only")]


def count_line(report: dict) -> str:
    """The counts a reader starts from. A cause is one fix, so the causes, not the findings, say how much work there is:
    a type every module uses can be a thousand findings."""
    gates = sum(1 for finding in report["findings"] if finding["kind"] == "gate")
    gate_causes = sum(1 for entry in report.get("causes") or causes(report["findings"]) if entry["kind"] == "gate")
    read = f"{len(report['findings']) - gates} signals, {len(code_modules(report))} modules."
    if report["build_note"] and not gates:
        return f"Couldn't check the build's rules. {read}"
    return (("Couldn't check every build rule. So far: " if report["build_note"] else "")
            + f"{gate_causes} causes behind {gates} gate findings, {read}")


def settled_later(report: dict) -> Callable[[dict], bool]:
    """Whether a cause waits until the modules declare their API: until then it says who uses a type, not what's wrong."""
    noted = bool(module_api_note(report))
    return lambda entry: noted and entry["rule"].startswith("ModuleBoundariesTests.")


def module_api_note(report: dict) -> str:
    """When no module declares its API, the module-boundary findings measure that, not one mistake each: Spring
    Modulith treats every type below a module's top package as internal."""
    boundary = [entry for entry in report.get("causes") or causes(report["findings"])
                if entry["rule"].startswith("ModuleBoundariesTests.")]
    if report.get("module_api_declared", True) or not boundary:
        return ""
    largest = ", ".join(f"{entry['cause'].removeprefix('uses ')} ({entry['count']})"
                        for entry in sorted(boundary, key=lambda entry: -entry["count"])[:3])
    total = sum(entry["count"] for entry in boundary)
    return (f"No module declares its API (no @ApplicationModule or @NamedInterface in a package-info.java), so the "
            f"{total} module-boundary findings are mostly types used across modules, not {total} mistakes. Decide what "
            f"each module exposes first; the most used: {largest}.")


def to_read_count(report: dict) -> str:
    later = sum(entry["rule"] == "async-code-without-test-reference" for entry in report["to_read"])
    tests = len({entry["detail"] for entry in report["to_read"]}) - later
    return " and ".join(f"{count} {one if count == 1 else many}" for count, one, many in (
        (tests, "test", "tests"), (later, "method that runs later", "methods that run later")) if count)


def brief(report: dict, limit: int = 60) -> str:
    """The report in about 150 lines for an agent to start from: the causes that can misbehave at runtime, then the
    largest, each with its count, modules and one example, and the rest counted per rule, instead of every finding."""
    catalog = rule_catalog()
    lines = [f"{report['project']} at {report['commit']}, base package {report['base_package']}: {count_line(report)}"]
    lines += [f"WARNING: {text.partition(chr(10))[0]}" for text in (report.get("build_warning"), report["build_note"])
              if text]
    if report.get("packages"):
        lines.append("PACKAGES: are these layers or modules? For layers, leave the module check out. For modules, ask the "
                     "user, then assess again with --modules, naming the modules when the list also holds shared code or a "
                     "package that only groups them: --modules orders,modules.billing. When it is mixed or unclear, ask."
                     if without_modules(report) else
                     "PACKAGES: each was checked as a module. If some are layers or shared code, or one only groups the "
                     "modules, ask the user and assess again with --modules orders,modules.billing.")
        lines += [f"  {line}" for line in report["packages"]]
    if module_api_note(report):
        lines.append(f"NOTE: {module_api_note(report)}")
    if report.get("progress"):
        lines.append(progress_line(report["progress"]))
        lines += [f"  {what}: {name}: {detail}" for what, name, detail in progress_rows(report["progress"])]
        lines += [f"  NOTE: {note}" for note in report["progress"]["notes"]]
    for row in report.get("rules", []):
        if row["level"] != row["default"] or row["reason"]:
            lines.append(f"CHOICE: {row['rule']}={row['level']} (default {row['default']}): "
                         f"{row['reason'] or 'no reason given'}")
    if report.get("unread_choices"):
        lines.append(f"NOT READ: harness-rules.properties sets {', '.join(report['unread_choices'])}, which no test "
                     "reads, so the choice changes nothing")
    lines += [f"MISTAKE: {mistake}. Every rule stops until it is fixed" for mistake in report.get("choice_mistakes", [])]
    if not_covered(report):
        lines.append(f"NOT COVERED: {not_covered(report)}")
    lines.append("Each line: cause id, gate or signal, count, rule, cause, modules; then one example. "
                 "assess.py --show FOLDER ID prints every finding of a cause, work item or rule.")
    later = settled_later(report)
    grouped = sorted(causes(report["findings"]), key=lambda entry: (later(entry), HARM_OF[entry["area"]] != "t1"))
    for entry in grouped[:limit]:
        title = catalog.get(rule_key(entry), {}).get("title", entry["rule"])
        modules = ", ".join(f"{module} {count}" for module, count in list(entry["modules"].items())[:4])
        more = len(entry["modules"]) - 4
        lines.append(f"{entry['id']} {entry['kind']} {entry['count']:>4} {title} [{entry['rule']}]: {entry['cause']}; "
                     f"{modules}{f' and {more} more' if more > 0 else ''}")
        lines.append(f"    e.g. {clip(shorten(entry['sample']), 200)}")
    rest = defaultdict(lambda: [0, 0])
    for entry in grouped[limit:]:
        rest[entry["rule"]][0] += 1
        rest[entry["rule"]][1] += entry["count"]
    if report.get("to_read"):
        lines.append(f"TO READ: {to_read_count(report)}. A text search picked them and most are fine, so they count as no "
                     "finding: --show FOLDER to-read lists them. Put a real problem in found.")
    if rest:
        lines.append(f"Smaller causes, {len(grouped) - limit} in all; --show FOLDER RULE lists a rule's findings:")
        lines += [f"  {rule}: {count} causes, {found} findings"
                  for rule, (count, found) in sorted(rest.items(), key=lambda pair: -pair[1][1])]
    return "\n".join(lines)


def show(report: dict, identifier: str) -> str:
    """Every finding of one cause, work item or rule, or one finding, for an agent that wants more than the brief; for
    to-read, what the agent judges itself, under what the text search saw."""
    listed = [entry for entry in report.get("to_read", []) if identifier in ("to-read", entry["rule"])]
    if listed:
        by_rule = defaultdict(list)
        for entry in listed:
            by_rule[entry["rule"]].append(entry["detail"])
        return "\n".join("\n".join((f"{FIXED_RULES[rule][0]} [{rule}]", *(f"  {detail}" for detail in details)))
                         for rule, details in by_rule.items())
    groups = {entry["id"]: entry for entry in causes(report["findings"])}
    groups |= {item["id"]: item for item in report["work_items"]}
    by_id = {finding["id"]: finding for finding in report["findings"]}
    if identifier in groups:
        chosen = [by_id[name] for name in groups[identifier]["findings"]]
    else:
        chosen = [finding for finding in report["findings"]
                  if identifier in (finding["id"], finding["rule"]) or finding["rule"].startswith(identifier + ".")]
    if not chosen:
        sys.exit(f"ERROR: {identifier} is no cause, work item, rule or finding of this report.")
    return "\n".join(f"{finding['id']} {finding['module']}: {finding['detail']}" for finding in chosen)


def groups(report: dict) -> dict[str, dict]:
    """The work items and causes of a report by id: what the page's checkboxes, fix-audit and --check name."""
    return {entry["id"]: entry for entry in report["work_items"] + causes(report["findings"])}


def modules_of(item: dict) -> set[str]:
    return set(item["modules"]) if "modules" in item else {item["module"]}


def slowest_starts(measured: dict) -> str:
    """The three slowest context starts by name. Boot names a start after the class whose main method is running, which
    is the build tool's launcher when a test starts an application itself."""
    launchers = {"ForkedBooter", "GradleWorkerMain"}
    return ", ".join(
        f"{'an application a test starts itself' if context['test'] in launchers else context['test']} "
        f"{context['load_seconds']:.1f} s" for context in measured.get("contexts", [])[:3])


def slowest_tests(measured: dict) -> str:
    return ", ".join(f"{timed['class']} {timed['seconds']:.1f} s" for timed in measured.get("slowest_classes", [])[:3])


def shortfall(measured: dict) -> str:
    """The test classes a measured run left out, whose time its numbers don't hold."""
    missing = [Path(path).stem for path in measured.get("left_out", [])]
    return (f"The run left out {len(missing)} test class{'es' if len(missing) != 1 else ''} ({', '.join(missing[:3])}"
            f"{', …' if len(missing) > 3 else ''}), so {'their' if len(missing) != 1 else 'its'} contexts and time are "
            "not in these numbers." if missing else "")


def measured_text(measured: dict | None) -> str:
    """The measured count beside the estimate; a measurement that didn't run says why instead of showing 0."""
    if not measured:
        return ""
    if "not_run" in measured:
        return f" Contexts were not measured: {measured['not_run']}."
    started = f"{measured.get('load_seconds', 0):.1f} s starting them" + (
        f" (slowest: {slowest_starts(measured)})" if measured.get("contexts") else "")
    if measured.get("containers_started"):
        count = measured["containers_started"]
        started += f", and {measured['container_seconds']:.1f} s starting {count} container{'s' if count != 1 else ''}"
    clauses = [f"{measured['cache_misses']} contexts built (cache misses), {measured['hits']} reuses, {started}"
               if measured["cache_misses"] is not None else f"{len(measured['contexts'])} context starts logged, {started}"]
    if measured.get("max_size"):
        clauses.append(f"the cache held at most {measured['peak_size']} of its {measured['max_size']}, and Spring "
                       "closes the least used past that")
    if measured.get("slowest_classes"):
        clauses.append(f"{measured.get('tests', 'the')} test methods took {measured['test_seconds']:.1f} s "
                       f"(slowest classes: {slowest_tests(measured)})")
    if measured.get("harness_seconds"):
        clauses.append(f"the harness's own rule tests are {measured['harness_seconds']:.1f} s of that")
    if measured.get("run_seconds"):
        clauses.append(f"the whole run took {measured['run_seconds']:.0f} s with the compile")
    failed = (f", from a run in which {measured.get('failed_part') or 'the build'} failed, so a lower bound"
              if measured["status"] == "partial" else "")
    short = shortfall(measured)
    return (f" Measured with --measure-contexts: {'; '.join(clauses)}{failed}.{' ' + short if short else ''} "
            f"{measured['note']}")


def order_text(ordered: dict | None) -> str:
    """What the --random-order run found, beside the measured contexts; a run that didn't happen says why."""
    if not ordered:
        return ""
    if "not_run" in ordered:
        return f" The random-order run didn't happen: {ordered['not_run']}."
    only, both = ordered["only_in_random_order"], ordered["failed_in_both"]
    found = (f"{only} test{'s' if only != 1 else ''} failed only in that order" if only
             else "no test failed only in that order")
    return (f" Run in random order with --random-order (seed {ordered['seed']}): {found}"
            + (f", and {both} failed in both orders." if both else "."))


def check(report: dict, previous: dict, wanted: list[str]) -> tuple[bool, list[str]]:
    """Whether each wanted work item or cause of the previous report is fixed in this one, and nothing was moved or
    deleted to get there: a new finding under its rule or in its modules fails, as does a module with fewer test
    methods."""
    items = groups(previous)
    unknown = [item for item in wanted if item not in items]
    if unknown:
        return False, [f"unknown item {item}: not in the previous report" for item in unknown]
    before = {finding["id"] for finding in previous["findings"]}
    now = groups(report)
    tests_before = {row["module"]: row["tests"] for row in previous["modules"]}
    tests_now = {row["module"]: row["tests"] for row in report["modules"]}
    lines, passed = [], not report["build_note"]
    if report["build_note"]:
        lines.append("FAIL the build didn't finish, so the gate findings are incomplete")
    present = {finding["id"] for finding in report["findings"]}
    for item_id in wanted:
        item = items[item_id]
        if any(finding["id"] in item["findings"] and finding["rule"] in TO_READ for finding in previous["findings"]):
            passed = False
            lines.append(f"INCONCLUSIVE {item_id} {item['rule']}: the assessment lists these for a reader now and can't tell "
                         "whether one is fixed. Show a test that fails when the code it covers is broken")
            continue
        gate = item["rule"].split(".")[0]
        if ("gates_run" in report and gate in HARNESS_TESTS | {"NullAway", "ErrorProne"}
                and not {gate, item["rule"]} & set(report["gates_run"])):
            passed = False
            lines.append(f"INCONCLUSIVE {item_id} {item['rule']}: this rule didn't run, so nothing shows it is fixed")
            continue
        if of_other_modules(report, previous, item):
            passed = False
            lines.append(f"INCONCLUSIVE {item_id} {item['rule']}: this run checked other modules; check again with --modules "
                         + ",".join(previous.get("modules_named", [])))
            continue
        if cycles_differ(report, previous, item):
            passed = False
            lines.append(f"INCONCLUSIVE {item_id} {item['rule']}: one report lists whole cycles, the other each "
                         "dependency on a cycle; assess again and fix from that report")
            continue
        gone = [finding for finding in previous["findings"] if finding["id"] in set(item["findings"]) - present]
        if item["rule"] == "NullAway" and not report["build_note"] and not all(was_checked(report, finding) for finding in gone):
            passed = False
            lines.append(f"INCONCLUSIVE {item_id} NullAway: the build now checks only @NullMarked code, and this isn't")
            continue
        if item["rule"] == "test-depends-on-order" and not all(was_checked(report, finding) for finding in gone):
            seeds = {seed for finding in gone for seed in re.findall(r"\(seed (\d+)\)", finding["detail"])}
            failed = (report.get("test_contexts", {}).get("random_order") or {}).get("failed", [])
            passed = False
            lines += [f"FAIL {item_id} {item['rule']}: it fails in the default order now: {finding['detail'].split(' fails in ')[0]}"
                      for finding in gone if finding["id"] in failed]
            if any(finding["id"] not in failed and not was_checked(report, finding) for finding in gone):
                lines.append(
                    f"INCONCLUSIVE {item_id} {item['rule']}: nothing shows the tests ran and passed in that order; check again "
                    f"with --random-order {' or '.join(sorted(seeds))}")
            continue
        silenced = [finding for finding in gone if switched_off(finding, report, previous)]
        passed &= not silenced
        lines += [f"FAIL {item_id} {item['rule']}: switched off in the code, not fixed: {finding['detail']}" for finding in silenced]
        kept = [finding for finding in gone if finding["id"] in (report.get("unchanged_lines") or []) and finding not in silenced]
        hidden = [finding for finding in kept if finding["rule"] in LINE_IS_THE_MISTAKE]
        left = now.get(item_id, {}).get("count", 0)
        passed &= left == 0 and not hidden
        lines += [f"FAIL {item_id} {item['rule']}: gone, but the flagged line is unchanged: {finding['detail']}" for finding in hidden]
        modules = modules_of(item)
        where = f"in {item['module']}" if "module" in item else f"({item['cause']})"
        lines.append(f"{'ok  ' if left == 0 and not silenced and not hidden else 'FAIL'} {item_id} {item['rule']} {where}: "
                     f"{item['count']} before, {left} now"
                     + (f"; {len(kept)} with the flagged line unchanged, so say what fixed them" if kept and not hidden else ""))
        moved = [finding for finding in report["findings"] if finding["id"] not in before
                 and (finding["rule"] == item["rule"] or finding["module"] in modules)]
        passed &= not moved
        lines += [f"FAIL new {finding['rule']} in {finding['module']}: {finding['detail']}" for finding in moved]
        for module in sorted(modules):
            if tests_now.get(module, 0) < tests_before.get(module, 0):
                passed = False
                lines.append(f"FAIL {module} has {tests_now.get(module, 0)} test methods, {tests_before[module]} before")
    if "unchanged_lines" in report and report["unchanged_lines"] is None:
        lines.append("WARN " + LOST_COMMIT)
    others = [finding for finding in report["findings"] if finding["id"] not in before
              and all(finding["rule"] != items[item]["rule"] and finding["module"] not in modules_of(items[item])
                      for item in wanted)]
    lines += [f"note new elsewhere: {finding['rule']} in {finding['module']}: {finding['detail']}"
              for finding in others]
    return passed, lines + context_warning(report.get("test_contexts", {}), previous.get("test_contexts", {}))


def checks_digest() -> str:
    """Changes when the harness's own checks do: a finding can then come or go with no change in the project."""
    sources = [*SCRIPTS.glob("*.py"), *(SCRIPTS.parent / "assets" / "tests").glob("*.java")]
    return finding_id(*(path.read_text(encoding="utf-8") for path in sorted(sources)))


BUILD_FILES = ("pom.xml", "build.gradle", "build.gradle.kts")
# ArchUnit leaves out each violation that one of these patterns matches.
IGNORED_VIOLATIONS = "src/test/resources/archunit_ignore_patterns.txt"


def ignored(finding: dict, report: dict) -> bool:
    def matches(pattern: str) -> bool:
        try:
            return bool(re.fullmatch(pattern, finding["detail"]))
        except re.error:
            return False
    return finding["rule"].split(".")[0] in RULE_TESTS and any(map(matches, report.get("silenced", {}).get(IGNORED_VIOLATIONS, {})))


def silenced_checks(project: Path) -> dict[str, dict[str, int]]:
    """Per file, how many marks switch a compiler check off: @NullUnmarked for NullAway, each name in a
    @SuppressWarnings, and each check the build file turns off. Also the patterns that make ArchUnit ignore a violation."""
    found = {}
    for source in filter(Path.is_file, (project / "src").rglob("*.java")):
        text = JAVA_COMMENT.sub(lambda part: "" if part[0].startswith("/") else part[0],
                                source.read_text(encoding="utf-8", errors="replace"))
        # NullAway.Init switches off NullAway's check of uninitialized fields.
        marks = Counter(name.removesuffix(".Init") for listed in re.findall(r"@SuppressWarnings\s*\(([^)]*)\)", text)
                        for name in re.findall(r'"([^"\n]+)"', listed))
        marks["NullAway"] += len(re.findall(r"@(?:[\w.]+\.)?NullUnmarked\b", text))
        if +marks:
            found[source.relative_to(project).as_posix()] = dict(+marks)
    for build in filter(Path.is_file, (project / name for name in BUILD_FILES)):
        text = build_text(build)
        off = Counter([*re.findall(r"-Xep:(\w+):OFF\b", text), *(name for listed in re.findall(r"\bdisable\(([^)]*)\)", text)
                                                                 for name in re.findall(r"[\"'](\w+)[\"']", listed))])
        if off:
            found[build.name] = dict(off)
    ignored = project / IGNORED_VIOLATIONS
    if ignored.is_file():
        found[IGNORED_VIOLATIONS] = {line: 1 for line in ignored.read_text(encoding="utf-8", errors="replace").splitlines()
                                     if line.strip() and not line.startswith("#")}
    return found


def silenced_before(project: Path, previous: dict) -> dict[str, dict[str, int]]:
    """The marks at an earlier report's commit. A report from before it listed them has them read there, when the
    repository still has that commit."""
    rev = previous.get("revision", "")
    if "silenced" in previous or not rev or run(["git", "cat-file", "-e", rev + "^{commit}"], project).returncode != 0:
        return previous.get("silenced", {})
    with snapshot(project, rev) as then:
        return silenced_checks(then)


FLAGGED_LINE = re.compile(r"([\w$./-]*/)?([\w$-]+\.(?:java|kt)):([1-9]\d*)")


def unchanged_lines(then: Path, now: Path, findings: list[dict], renamed: dict[str, str] | None = None) -> list[str]:
    """The ids of the findings whose flagged line is as often in the files of that name, or the file it was renamed to,
    now as it was then. One that is gone all the same was hidden or fixed elsewhere: this asks no rule how, so it also
    holds for ways nobody listed."""
    renamed = renamed or {}

    def sources(root: Path) -> dict[str, list[tuple[str, list[str]]]]:
        found = defaultdict(list)
        for file in (root / "src").rglob("*"):
            path = file.relative_to(root).as_posix()
            name = came_from.get(path, file.name) if root == now else file.name
            if name in names and file.is_file():
                text = file.read_text(encoding="utf-8", errors="replace")
                found[name].append((path, [line.strip() for line in text.splitlines()]))
        return found

    flagged = [(finding, match) for finding in findings if (match := FLAGGED_LINE.search(finding["detail"]))]
    names = {match[2] for _, match in flagged}
    came_from = {new: old.rpartition("/")[2] for old, new in renamed.items()}
    before, after = sources(then), sources(now)
    kept = []
    for finding, match in flagged:
        named = re.search(r"<(?:[a-z_]\w*\.)+", finding["detail"])
        folder = match[1] or (named[0][1:].replace(".", "/") if named else "")
        files = [lines for path, lines in before[match[2]] if path.endswith("/" + folder.lstrip("/") + match[2])
                 or path == folder + match[2]]
        line = files[0][int(match[3]) - 1] if len(files) == 1 and int(match[3]) <= len(files[0]) else ""
        count = lambda texts: sum(lines.count(line) for _, lines in texts[match[2]])
        if re.search(r"\w", line) and count(after) >= count(before):
            kept.append(finding["id"])
    return kept


def lines_unchanged_since(project: Path, previous: dict, rev: str, gone: list[dict]) -> list[str] | None:
    """unchanged_lines between an earlier report's commit and this one, or None when the repository lost that commit."""
    old = previous.get("revision") or previous.get("commit", "")
    if not any(FLAGGED_LINE.search(finding["detail"]) for finding in gone):
        return []
    if not old or run(["git", "cat-file", "-e", old + "^{commit}"], project).returncode != 0:
        return None
    moves = run(["git", "diff", "--relative", "--name-status", "-z", "--diff-filter=R", "-M30%", old, rev], project).stdout.split("\0")
    with snapshot(project, old) as then, snapshot(project, rev) as now:
        return unchanged_lines(then, now, gone, dict(zip(moves[1::3], moves[2::3])))


LOST_COMMIT = ("The repository no longer has the earlier report's commit, so a finding that was hidden without changing its "
               "line can read as fixed.")


# Rules whose flagged line is the mistake itself, so it can't stay once the mistake is fixed. Any other rule can be
# fixed elsewhere, such as by @Nullable on the method or an assertion below it: that is said, but doesn't fail a check.
LINE_IS_THE_MISTAKE = {
    "CodeRulesTests.codeLogsInsteadOfPrinting", "CodeRulesTests.controllerTestsGoThroughSpringMvc",
    "CodeRulesTests.exceptionsGoToTheLogger", "CodeRulesTests.timeComesFromAClock",
    "DesignRulesTests.threadsComeFromTheExecutor", "commented-out-code",
    "constraint-comment", "suppression", "workaround-comment",
    "tautology-comment"}  # In reports up to 2.11: nothing looks for it any more, so only its line can tell.


def null_marked(project: Path) -> list[str] | None:
    """The @NullMarked files when the project's build has NullAway check only those; None when it checks everything, as
    the assessment does where the build has no NullAway."""
    tool, build_file = build_of(project)
    script = project / GRADLE_SCRIPT
    if tool == "gradle":
        declared = gradle_declared(project, build_file) + (script.read_text(encoding="utf-8") if script.is_file() else "")
        mode = "all"
    else:
        declared = re.sub(r"<!--.*?-->", "", build_file.read_text(encoding="utf-8"), flags=re.S)
        mode = nullaway_mode(build_file.read_text(encoding="utf-8"))
    # The harness's setting or the team's own: -XepOpt:NullAway:OnlyNullMarked=true, or an option("...", "true").
    if mode == "all" and not re.search(r"NullAway:OnlyNullMarked\W+true\b", declared):
        return None
    marked = sorted(
        source.relative_to(project).as_posix() for source in filter(Path.is_file, (project / "src").rglob("*.java"))
        if re.search(r"@(?:[\w.]+\.)?NullMarked\b", java_code(source.read_text(encoding="utf-8", errors="replace"))))
    return None if any(path.endswith("/module-info.java") for path in marked) else marked


def file_and_package(finding: dict) -> tuple[str, ...]:
    """The file a compiler finding is in, and the package-info.java beside it, where a mark covers it too."""
    path = re.match(r"(.+?\.java)\b", finding["detail"])
    return (path[1], path[1].rpartition("/")[0] + "/package-info.java") if path else ()


def cycles_differ(report: dict, previous: dict, finding: dict) -> bool:
    """Whether one report lists whole cycles ("a,b,c", up to 2.10) and the other the dependencies on them ("a -> b")."""
    return finding["rule"] == "ModuleBoundariesTests.cycle" and 1 < len({
        "->" in found["detail"] for found in report["findings"] + previous["findings"] if found["rule"] == finding["rule"]})


def of_other_modules(report: dict, previous: dict, finding: dict) -> bool:
    """Whether the two reports checked different modules, so that this boundary finding of one says nothing about the other."""
    return (finding["rule"].startswith("ModuleBoundariesTests.")
            and set(report.get("modules_named", [])) != set(previous.get("modules_named", [])))


def was_checked(report: dict, finding: dict) -> bool:
    """Whether this report could have held the finding. A report from before a list existed vouches only for the rules
    it has findings under."""
    rule, known = finding["rule"], {found["rule"] for found in report["findings"]}
    if finding.get("by"):  # Found by a model that versions up to 2.11 could ask.
        return False
    gate = rule.split(".")[0]
    if gate == "NullAway" and report.get("null_marked") is not None and not (
            set(file_and_package(finding)) & set(report["null_marked"])):
        return False
    if gate in HARNESS_TESTS | {"NullAway", "ErrorProne"}:
        # gates_run lists a rule only once its test finished, but the compiler's checks whenever the build has them.
        finished = gate in HARNESS_TESTS or not report.get("build_note")
        return finished and bool({gate, rule} & set(report.get("gates_run", known)))
    if rule == "test-depends-on-order":
        # Another order proves nothing about a test that failed in this one, nor does a run it failed, skipped or left out.
        seed = re.search(r"\(seed (\d+)\)", finding["detail"])
        ordered = report.get("test_contexts", {}).get("random_order") or {}
        return bool(seed) and ordered.get("seed") == int(seed[1]) and finding["id"] in ordered.get("passed", [])
    return rule in report.get("signals", known)


def without_place(finding: dict) -> tuple[str, str]:
    """What stays the same when a class moves to another package or line."""
    detail = re.sub(r"[\w./$-]*/(?=[\w$-]+\.\w+)", "", finding["detail"])
    return finding["rule"], (detail.split(".java")[0] if finding["rule"] == "NullAway"
                             else re.sub(r"(\.\w+):\d+", r"\1", shorten(detail)))


def switched_off(finding: dict, report: dict, previous: dict) -> bool:
    """Whether the code has a mark against a compiler finding's check that the earlier report didn't have, or a pattern
    that makes ArchUnit ignore it: the earlier report held it, so the pattern is new."""
    if ignored(finding, report):
        return True
    check = finding["rule"].removeprefix("ErrorProne.")
    marks, old_marks = report.get("silenced", {}), previous.get("silenced", {})
    return (finding["rule"] == "NullAway" or check != finding["rule"]) and any(
        marks.get(name, {}).get(check, 0) > old_marks.get(name, {}).get(check, 0) for name in (*file_and_package(finding), *BUILD_FILES))


NOT_IN_BUILD = "not in the build"


def progress(report: dict, previous: dict, files: Iterable[str] = ()) -> dict:
    """What changed since an earlier report. A finding that is gone counts as fixed only when its check ran again and
    the code has no new mark against that check. It moved only when its old file isn't among files, the assessed
    commit's."""
    before = {finding["id"]: finding for finding in previous["findings"]}
    now = {finding["id"]: finding for finding in report["findings"]}
    came = defaultdict(list)
    for name, finding in now.items():
        if name not in before:
            came[without_place(finding)].append(finding)
    there = {re.sub(r"^.*?src/\w+/\w+/", "", path) for path in files}

    def comparable(other: dict, finding: dict) -> bool:
        return (was_checked(other, finding) and not of_other_modules(report, previous, finding)
                and not cycles_differ(report, previous, finding))

    def still_has_its_file(finding: dict) -> bool:
        path = file_and_package(finding)
        named = re.search(r"\b(?:[a-z_]\w*\.)+[A-Z]\w*", finding["detail"])
        return (re.sub(r"^.*?src/\w+/\w+/", "", path[0]) if path and "/" in path[0]
                else named[0].replace(".", "/") + ".java" if named else "") in there

    gone, moved, kept = defaultdict(list), 0, set(report.get("unchanged_lines") or [])
    for name, finding in before.items():
        if name in now:
            continue
        if came[without_place(finding)] and not still_has_its_file(finding):
            came[without_place(finding)].pop()
            moved += 1
        else:
            gone["unchecked" if not comparable(report, finding) else "accepted" if switched_off(finding, report, previous)
                 else "unexplained" if name in kept else "fixed"].append(finding)
    fresh = [finding for left in came.values() for finding in left]

    def per_rule(findings: list[dict], how: str = "") -> list[dict]:
        grouped = defaultdict(list)
        for finding in findings:
            grouped[finding["rule"]].append(finding)
        return [{"rule": rule, "count": len(mine), "example": mine[0]["detail"], **({"how": how} if how else {})}
                for rule, mine in sorted(grouped.items(), key=lambda pair: (-len(pair[1]), pair[0]))]

    def level(of: dict, row: dict) -> str | None:
        """None when the report can't say: it is from before it listed the rules in the build."""
        if not of.get("harnessed"):
            return NOT_IN_BUILD
        if row["rule"].startswith("LogLeakCheck."):
            return row["level"]
        return None if "rules_in_build" not in of else row["level"] if row["rule"] in of["rules_in_build"] else NOT_IN_BUILD

    order = (*LEVEL_LABEL, NOT_IN_BUILD)
    old_rows = {row["rule"]: row for row in previous.get("rules", [])}
    rows = [(old_rows[row["rule"]], row) for row in report.get("rules", []) if row["rule"] in old_rows]
    # A default that a harness update changed is not the team's doing.
    levels = [(row, before, after) for old, row in rows for before, after in [(level(previous, old), level(report, row))]
              if (before, after) != (old.get("default"), row["default"])]
    recorded = [{"rule": row["rule"], "before": old["recorded"] or 0, "now": row["recorded"] or 0} for old, row in rows
                if (row["recorded"] or 0) > (old["recorded"] or 0)]
    tests = {row["module"]: row["tests"] for row in report["modules"]}
    notes = []
    if previous.get("checks") != report.get("checks"):
        notes.append("The harness's own checks changed in between, so some differences may come from them, not from the code.")
    if not old_rows or previous.get("harnessed") and "rules_in_build" not in previous:
        notes.append("The earlier report is from before these lists, so what was accepted or loosened is incomplete.")
    if "unchanged_lines" in report and report["unchanged_lines"] is None:
        notes.append(LOST_COMMIT)
    return {"commit": previous["commit"], "generated": previous.get("generated", "no date"), "unchanged": len(before.keys() & now.keys()) + moved,
            "moved": moved, "fixed": per_rule(gone["fixed"]), "unchecked": per_rule(gone["unchecked"]),
            "unexplained": per_rule(gone["unexplained"]),
            "accepted": per_rule(gone["accepted"], "its check is switched off in the code"), "recorded": recorded,
            "new": per_rule([finding for finding in fresh if comparable(previous, finding)]),
            "first_checked": per_rule([finding for finding in fresh if not comparable(previous, finding)]),
            "loosened": [{"rule": row["rule"], "before": old, "now": new, "reason": row["reason"]}
                         for row, old, new in levels if old and new and order.index(new) > order.index(old)],
            "fewer_tests": [{"module": row["module"], "before": row["tests"], "now": tests.get(row["module"], 0)}
                            for row in previous["modules"] if tests.get(row["module"], 0) < row["tests"]],
            "notes": notes}


PROGRESS_KINDS = (("new", "new"), ("fixed", "fixed or removed"), ("accepted", "accepted in the code"),
                  ("unexplained", "gone, but the flagged line is unchanged"), ("unchecked", "not checked this time"),
                  ("first_checked", "not known to be checked before"))


def progress_line(since: dict) -> str:
    """Since abc1234 (date): 6 fixed or removed, 2 not checked this time, 40 still there."""
    counts = [f"{sum(row['count'] for row in since[key])} {label}" for key, label in PROGRESS_KINDS if since.get(key)]
    counts += [f"{len(since['loosened'])} {'rule' if len(since['loosened']) == 1 else 'rules'} loosened"] if since["loosened"] else []
    saved = sum(row["now"] - row["before"] for row in since["recorded"])
    still = (f"{since['unchanged']} still there" + (f" ({since['moved']} in another place)" if since["moved"] else "")
             + (f"; {saved} more saved in the baseline" if saved else ""))
    return f"Since {since['commit']} ({since['generated']}): {', '.join([*counts, still])}"


def progress_rows(since: dict) -> list[tuple[str, str, str]]:
    """What changed, the rule or module, and the detail: one row each, for the brief and the page."""
    rows = [(f"{row['count']} {label}", row["rule"], row.get("how") or "e.g. " + clip(finding_brief(shorten(row["example"])), 160))
            for key, label in PROGRESS_KINDS for row in since.get(key, [])]
    saved = since["recorded"]
    if len(saved) > 1 and not any(row["before"] for row in saved):
        rows.append(("saved in the baseline", f"{len(saved)} rules", f"{sum(row['now'] for row in saved)} older problems, in "
                     "rules with none saved before: the build lets them through"))
    else:
        rows += [("saved in the baseline", row["rule"], f"{row['before']} before, {row['now']} now: the build lets them through")
                 for row in saved]
    rows += [("loosened", row["rule"], f"{row['before']} before, {row['now']} now"
              + ("" if row["now"] == NOT_IN_BUILD else f": {row['reason'] or 'no reason given'}")) for row in since["loosened"]]
    rows += [("fewer tests", row["module"], f"{row['before']} test methods before, {row['now']} now: a finding can be gone "
              "because its test is") for row in since["fewer_tests"]]
    return rows


def context_warning(now: dict, before: dict) -> list[str]:
    """A warning, not a failure, when the full-application configurations grew: a first integration test or a second
    shared annotation adds one legitimately, and the count is read from the sources, not measured."""
    if "full_contexts" not in before or now.get("full_contexts", 0) <= before["full_contexts"]:
        return []
    full = lambda shape: any(setting.startswith("@SpringBootTest") for setting in shape["settings"])
    existing = [set(shape["settings"]) for shape in before.get("shapes", []) if full(shape)]
    lines = [f"WARN full-application test configurations rose from {before['full_contexts']} to {now['full_contexts']}"]
    for shape in now.get("shapes", []):
        settings = set(shape["settings"])
        if not full(shape) or settings in existing:
            continue
        nearest = min(existing, key=lambda other: len(other ^ settings), default=None)
        differs = ("; ".join(f"{verb} {', '.join(sorted(part))}" for verb, part in
                             (("adds", settings - nearest), ("drops", nearest - settings)) if part)
                   if nearest is not None else ", ".join(sorted(settings)))
        lines.append(f"  {', '.join(shape['classes'])}: {differs}")
    return lines


def summarise(findings: list[dict], churned: dict[str, int], density: dict[str, dict],
              tests: dict[str, int]) -> list[dict]:
    """One row per module: findings per area, churn, test methods and comment density, the busiest and most flagged
    first."""
    modules = {finding["module"] for finding in findings} | set(churned) | set(density) | set(tests)
    rows = []
    for module in modules:
        mine = [finding for finding in findings if finding["module"] == module]
        lines = density.get(module, {}).get("lines", 0)
        rows.append({"module": module, "churn": churned.get(module, 0), "tests": tests.get(module, 0),
                     # The density counts main code, so a module it doesn't know holds none.
                     "test_only": bool(density) and module not in density and module not in PROJECT_ROWS,
                     "areas": {area: sum(1 for finding in mine if finding["area"] == area) for area in AREAS},
                     "gate_findings": sum(1 for finding in mine if finding["kind"] == "gate"),
                     "comment_density": round(density.get(module, {}).get("comments", 0) / lines, 3) if lines else None,
                     "decision_comments": density.get(module, {}).get("decisions", 0)})
    return sorted(rows, key=lambda row: (-(row["churn"] + 1) * (row["gate_findings"] + 1), row["module"]))


AGENT_PANEL = """<aside id="agent-panel" aria-label="Conversation with the agent" hidden>
<div class="ap-head"><span class="ap-live" title="connecting"></span><h2>Agent</h2>
<button type="button" id="ap-hide">Hide</button></div>
<div class="ap-log" aria-live="polite"><p class="ap-empty">Ask about a cause, a module or any text you select. The agent reads the code to answer, and changes nothing until you agree in chat.</p>
<div class="ap-starters"></div></div>
<div class="ap-compose"><div class="chips" aria-label="Added to this message"></div>
<textarea id="ap-text" aria-label="Message for the agent" placeholder="Write a message for the agent…"></textarea>
<div class="ap-send"><span class="small" id="ap-status" aria-live="polite">Ctrl+Enter sends</span>
<button class="primary" id="ap-send" type="button">Send to agent</button></div>
<details class="ap-preview"><summary class="small">What the agent gets</summary><pre></pre></details></div></aside>
<button class="primary" id="agent-toggle" type="button" hidden>Agent</button>
<button class="primary" id="annotate" type="button" hidden>Annotate</button>
<div id="ask-pop" role="dialog" aria-labelledby="ask-what" hidden><b id="ask-what"></b>
<textarea id="ask-note" aria-label="Note for the agent"></textarea>
<div class="ap-send"><span class="small" id="ask-status"></span><span><button type="button" id="ask-cancel">Cancel</button>
<button type="button" id="ask-add" title="Keep it here and add more before sending">Add to message</button>
<button class="primary" type="button" id="ask-send">Send to agent</button></span></div></div>"""

AGENT_CSS = """
.agent-acts{display:inline-flex;gap:4px;white-space:nowrap;opacity:.75;transition:opacity .12s}
.agent-acts[hidden],.ask-why[hidden]{display:none}
tr:hover .agent-acts,tr:focus-within .agent-acts,summary:hover .agent-acts,summary:focus-within .agent-acts{opacity:1}
.agent-acts button{font-size:13px;padding:3px 10px}
.strip .ask-why:not([hidden]){display:table;margin-top:8px}
.ask-why{font-size:13px;padding:3px 10px;margin-left:4px;color:var(--accent);border-color:var(--accent-line);
background:var(--accent-soft)}
.queued{box-shadow:inset 3px 0 0 var(--accent)} .small{font-size:13px;color:var(--muted)}
body.agent-on{margin-right:min(420px,38vw)}
#agent-panel{position:fixed;top:0;right:0;bottom:0;width:min(420px,38vw);z-index:20;display:flex;flex-direction:column;
background:var(--paper);border-left:1px solid var(--line)}
#agent-panel[hidden],#ask-pop[hidden],#agent-toggle[hidden],#annotate[hidden]{display:none}
#annotate{position:absolute;z-index:29}
.ap-head{display:flex;align-items:center;gap:10px;padding:14px 18px;border-bottom:1px solid var(--line)}
.ap-head h2{font-size:16px;margin:0;flex:1;padding:0;border:0}
.ap-live{width:8px;height:8px;border-radius:50%;background:#A9B1BB}.ap-live.on{background:#2E8B57}
.ap-live.off{background:var(--hot)}
.ap-log{flex:1;overflow-y:auto;padding:16px 18px;display:flex;flex-direction:column;gap:12px;background:var(--surface)}
.ap-empty{color:var(--muted);font-size:13px;margin:0;max-width:44ch}
.ap-starters{display:grid;gap:6px}.ap-starters button{text-align:left;color:var(--accent);border-color:var(--accent-line);
background:var(--paper);padding:6px 10px}.ap-starters button:hover{background:var(--accent-soft)}
.msg{max-width:92%;padding:10px 12px;border-radius:12px;font-size:14px;white-space:pre-wrap;overflow-wrap:anywhere}
.msg.owner{align-self:flex-end;background:var(--accent);color:#fff;border-bottom-right-radius:4px}
.msg.owner .meta{color:#D9DEFF}
.msg.agent{align-self:flex-start;background:var(--paper);border:1px solid var(--line);border-bottom-left-radius:4px}
.msg ul{margin:6px 0 0;padding-left:18px;white-space:normal}
.msg .md,.msg .scroll{max-width:100%}.msg .scroll{margin:8px 0;white-space:normal}.msg table{font-size:13px}
.msg th,.msg td{padding:5px 12px 5px 0;white-space:normal;overflow-wrap:normal;vertical-align:top}.msg td code{white-space:nowrap}
.msg .meta{display:block;font-size:11.5px;color:var(--muted);margin-top:6px;white-space:normal}
.msg .meta.answered{color:var(--accent);font-weight:600}
.ap-compose{border-top:1px solid var(--line);padding:14px 18px;display:grid;gap:10px}
.chips{display:flex;flex-wrap:wrap;gap:6px}.chips:empty{display:none}
.chip{display:inline-flex;align-items:center;gap:4px;max-width:100%;font-size:12.5px;padding:2px 3px 2px 10px;
border:1px solid var(--accent-line);border-radius:999px;background:var(--accent-soft);color:var(--accent)}
.chip span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.chip button{border:0;background:none;color:inherit;font-size:15px;line-height:1;padding:0 5px}
.ap-compose textarea,#ask-pop textarea{display:block;width:100%;box-sizing:border-box;height:80px;padding:9px 11px;
font:14px/1.45 var(--sans);color:var(--ink);border:1px solid var(--line-strong);border-radius:8px;resize:vertical}
.ap-compose textarea:focus,#ask-pop textarea:focus{outline:2px solid var(--accent);outline-offset:-1px}
.ap-send{display:flex;gap:8px;align-items:center;justify-content:space-between}
.ap-preview pre{max-height:30vh;overflow:auto;margin:6px 0 0;padding:10px;font:11.5px/1.5 var(--mono);
white-space:pre-wrap;background:var(--surface);border:1px solid var(--line);border-radius:8px}
#agent-toggle{position:fixed;right:20px;bottom:20px;z-index:21;padding:8px 16px;border-radius:999px;
box-shadow:0 6px 20px rgba(51,70,200,.3)}
#ask-pop{position:absolute;z-index:30;width:340px;display:grid;gap:10px;padding:14px;background:var(--paper);
border:1px solid var(--line);border-radius:12px;box-shadow:0 16px 40px rgba(24,33,43,.18)}
#ask-pop b{font-weight:600;font-size:13.5px}
button.primary{background:var(--accent);color:#fff;border-color:var(--accent)}
button.primary:hover{background:#2737A8;border-color:#2737A8}
@media(max-width:1000px){body.agent-on{margin-right:auto}#agent-panel{top:auto;width:100%;height:65vh;
border-left:0;border-top:1px solid var(--line)}}
@media print{#serve-hint,#agent-panel,#agent-toggle,#ask-pop,#annotate,.agent-acts,.ask-why{display:none}}
"""

# Served by serve.py: an Agent panel. Items are added to a message, the reader sends it, and the agent answers into the
# panel. Without serve.py only a note that it can be served shows. Ported from aws-account-review's render.py; the server is serve.py.
AGENT_JS = r"""
const agent = window.REVIEW_AGENT;
if (agent) {
  const $ = id => document.getElementById(id);
  $('serve-hint').remove();
  const panel = $('agent-panel'), toggle = $('agent-toggle'), log = panel.querySelector('.ap-log');
  const chips = panel.querySelector('.chips'), text = $('ap-text'), sendButton = $('ap-send');
  const preview = panel.querySelector('.ap-preview pre'), pop = $('ask-pop'), note = $('ask-note');
  const intents = {explain: 'Explain', fix: 'Suggest a fix', prove: 'Prove it', question: 'Ask'};
  const queue = [];
  let pending = null, shown = '', replies = 0, read = 0;
  // One read count per report, so two reports served from the same origin don't share it.
  const readKey = 'assess-agent-read:' + REPORT_PATH;
  try { read = +localStorage.getItem(readKey) || 0; } catch (e) {}
  function unread(){
    if (!panel.hidden) { read = replies; try { localStorage.setItem(readKey, read); } catch (e) {} }
    toggle.textContent = 'Agent' + (replies > read ? ' · ' + (replies - read) + ' new' : '');
  }
  function el(tag, cls, content){ const e = document.createElement(tag); if (cls) e.className = cls; if (content) e.textContent = content; return e; }
  function open(on){
    panel.hidden = !on; toggle.hidden = on; document.body.classList.toggle('agent-on', on);
    try { localStorage.setItem('assess-agent-open', on ? '1' : '0'); } catch (e) {}
    if (on) log.scrollTop = log.scrollHeight;
    unread();
  }
  function message(){ return {text: text.value.trim(), items: queue.map(q => q.item)}; }
  function draw(){
    chips.replaceChildren(...queue.map((q, i) => {
      const chip = el('span', 'chip'), remove = el('button', '', '×');
      remove.type = 'button'; remove.setAttribute('aria-label', 'Remove ' + q.label);
      remove.addEventListener('click', () => { queue.splice(i, 1); draw(); });
      chip.append(el('span', '', q.label), remove); chip.title = q.label; return chip;
    }));
    const queued = new Set(queue.filter(q => q.at).map(q => q.at));
    document.querySelectorAll('[data-about]').forEach(e => e.classList.toggle('queued', queued.has(e)));
    sendButton.textContent = 'Send to agent' + (queue.length ? ' (' + queue.length + ')' : '');
    sendButton.disabled = !queue.length && !text.value.trim();
    toggle.textContent = 'Agent' + (queue.length ? ' (' + queue.length + ' to send)' : '');
    preview.textContent = JSON.stringify(message(), null, 2);
    preview.previousElementSibling.textContent = 'What the agent gets, about '
      + Math.ceil(preview.textContent.length / 4) + ' tokens';
  }
  function add(entry){
    const same = queue.findIndex(q => q.key === entry.key);
    if (same >= 0) queue.splice(same, 1, entry); else queue.push(entry);
    draw(); open(true);
  }
  function close(){ pop.hidden = true; pending = null; }
  function show(box){
    note.value = ''; $('ask-status').textContent = '';
    pop.style.top = (box.bottom + window.scrollY + 6) + 'px';
    pop.style.left = Math.max(8, Math.min(box.left, document.documentElement.clientWidth - 356)) + window.scrollX + 'px';
    pop.hidden = false; note.focus();
  }
  function heading(node){
    for (let e = node; e && e !== document.body; e = e.parentElement)
      for (let p = e.previousElementSibling; p; p = p.previousElementSibling)
        if (/^H[1-3]$/.test(p.tagName)) return p.textContent.trim().slice(0, 100);
    return 'Report';
  }
  document.querySelectorAll('.agent-acts').forEach(e => e.hidden = false);
  document.querySelectorAll('.agent-acts button').forEach(button => button.addEventListener('click', event => {
    event.preventDefault();
    const at = button.closest('[data-about]'), intent = button.dataset.intent;
    pending = {at, intent};
    $('ask-what').textContent = intents[intent] + ': ' + at.dataset.label;
    note.placeholder = intent === 'question' ? 'Your question' : 'Anything the agent should know (optional)';
    show(button.getBoundingClientRect());
  }));
  const mark = $('annotate'), inReport = n => n && !panel.contains(n) && !pop.contains(n) && document.body.contains(n);
  function selected(){
    const sel = window.getSelection(), quote = sel.toString().replace(/\s+/g, ' ').trim();
    if (!quote || !sel.rangeCount || !inReport(sel.anchorNode) || !inReport(sel.focusNode)) return null;
    const range = sel.getRangeAt(0), element = node => node.nodeType === 1 ? node : node.parentElement;
    return {quote: quote.slice(0, 1000), range, at: element(range.commonAncestorContainer), start: element(range.startContainer)};
  }
  document.addEventListener('selectionchange', () => { if (!selected()) mark.hidden = true; });
  ['mouseup', 'keyup'].forEach(type => document.addEventListener(type, () => setTimeout(() => {
    const hit = selected();
    if (!hit) return;
    const box = hit.range.getBoundingClientRect();
    mark.style.top = (box.bottom + window.scrollY + 4) + 'px';
    mark.style.left = Math.min(box.right, document.documentElement.clientWidth - 110) + window.scrollX + 'px';
    mark.hidden = false;
  })));
  mark.addEventListener('mousedown', e => e.preventDefault());
  mark.addEventListener('click', () => {
    const hit = selected();
    mark.hidden = true;
    if (hit) annotate('Annotate', hit.quote, hit.at, hit.start, '', hit.range.getBoundingClientRect());
  });
  function annotate(verb, quote, at, start, about, box){
    const row = at.closest('[data-about]');
    pending = {at: row, annotation: {quote, where: heading(start), about: about || (row ? row.dataset.about : '')}};
    $('ask-what').textContent = verb + ': “' + (quote.length > 90 ? quote.slice(0, 90) + '…' : quote) + '”';
    note.placeholder = 'Your question (leave empty to ask why the report says this)';
    show(box);
  }
  // Ask why: beside the page's claims, where a reader wants the reasoning; the quote is the claim itself.
  document.querySelectorAll('.ask-why').forEach(button => {
    button.hidden = false;
    button.addEventListener('click', () =>
      annotate('Ask why', button.dataset.quote, button, button, button.dataset.about, button.getBoundingClientRect()));
  });
  $('ask-cancel').addEventListener('click', close);
  pop.addEventListener('keydown', e => { if (e.key === 'Escape') close(); if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) $('ask-send').click(); });
  function take(){
    const {at, intent, annotation} = pending;
    const words = note.value.trim();
    if (annotation) {
      const quote = annotation.quote;
      add({key: 'annotation ' + annotation.where + ' ' + quote, at,
           label: (words ? 'Note' : 'Why') + ': “' + (quote.length > 28 ? quote.slice(0, 28) + '…' : quote) + '”',
           item: {kind: 'annotation', ...annotation,
                  note: words || 'Why does the report say this? What is it based on, and what would change it?'}});
      close(); return true;
    }
    if (intent === 'question' && !words) { $('ask-status').textContent = 'Write a question first'; return false; }
    add({key: at.dataset.about + ' ' + intent, at, label: intents[intent] + ': ' + at.dataset.short,
         item: {kind: 'item', about: at.dataset.about, intent, note: words}});
    close(); return true;
  }
  $('ask-add').addEventListener('click', take);
  $('ask-send').addEventListener('click', () => { if (take()) sendButton.click(); });
  text.addEventListener('input', draw);
  text.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) sendButton.click(); });
  sendButton.addEventListener('click', () => {
    sendButton.disabled = true; $('ap-status').textContent = 'Sending…';
    fetch('send', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Review-Token': agent.token},
                   body: JSON.stringify(message())})
      .then(r => r.json().then(body => { if (!r.ok) throw new Error(body.error || r.status); }))
      .then(() => { queue.length = 0; text.value = ''; $('ap-status').textContent = 'Sent'; draw(); refresh(); })
      .catch(e => { $('ap-status').textContent = 'Not sent: ' + e.message; draw(); });
  });
  $('ap-hide').addEventListener('click', () => open(false));
  toggle.addEventListener('click', () => open(true));
  function markdown(source){
    const escape = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    const inline = s => escape(s).replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
    let html = '', list = '', para = [];
    const flush = () => {
      if (para.length) html += '<p>' + para.join('<br>') + '</p>';
      if (list) html += '</' + list + '>';
      para = []; list = '';
    };
    const cells = row => row.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '').split(/(?<!\\)\|/)
      .map(cell => inline(cell.trim().replace(/\\\|/g, '|')));
    const row = (tag, line) => '<tr>' + cells(line).map(cell => `<${tag}>${cell}</${tag}>`).join('') + '</tr>';
    const rule = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
    const lines = source.trim().split('\n');
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i], next = lines[i + 1] || '';
      if (line.includes('|') && next.includes('|') && rule.test(next) && cells(line).length === cells(next).length) {
        flush();
        html += '<div class="scroll"><table><thead>' + row('th', line) + '</thead><tbody>';
        for (i += 2; i < lines.length && lines[i].includes('|'); i++) html += row('td', lines[i]);
        html += '</tbody></table></div>';
        i--;
        continue;
      }
      const item = line.match(/^\s*([-*]|\d+\.) (.*)$/);
      if (!line.trim()) { flush(); continue; }
      if (item) {
        const kind = /\d/.test(item[1]) ? 'ol' : 'ul';
        if (para.length || list !== kind) { flush(); html += '<' + kind + '>'; list = kind; }
        html += '<li>' + inline(item[2]) + '</li>';
      } else {
        if (list) flush();
        para.push(inline(line));
      }
    }
    flush();
    const box = el('div', 'md');
    box.innerHTML = html;
    return box;
  }
  function bubble(entry, entries, seen){
    const div = el('div', 'msg ' + entry.from);
    if (entry.text && entry.from === 'agent') div.append(markdown(entry.text));
    else if (entry.text) div.append(entry.text);
    if (entry.items.length) {
      const list = el('ul');
      entry.items.forEach(item => list.append(el('li', '', item.kind === 'annotation'
        ? 'On “' + (item.quote.length > 120 ? item.quote.slice(0, 120) + '…' : item.quote) + '” in ' + item.where + ': ' + item.note
        : intents[item.intent] + ': ' + item.title
          + (item.note ? ' (' + (item.note.length > 140 ? item.note.slice(0, 140) + '…' : item.note) + ')' : ''))));
      div.append(list);
    }
    const time = new Date(entry.at).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    let state = '', cls = 'meta';
    if (entry.from === 'owner') {
      if (entries.some(e => e.from === 'agent' && e.to === entry.seq)) { state = 'Answered'; cls += ' answered'; }
      else state = seen >= entry.seq ? 'Seen by the agent, working on it' : 'Sent, waiting for the agent to check';
    }
    div.append(el('span', cls, (entry.from === 'owner' ? 'You' : 'Agent') + ' · ' + time + (state ? ' · ' + state : '')));
    return div;
  }
  function refresh(){
    fetch('conversation', {headers: {'X-Review-Token': agent.token}, cache: 'no-store'})
      .then(r => { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(({entries, seen}) => {
        const live = panel.querySelector('.ap-live'); live.className = 'ap-live on'; live.title = 'connected';
        replies = entries.filter(entry => entry.from === 'agent').length; unread();
        const now = JSON.stringify([entries, seen]);
        if (now === shown) return;
        const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
        shown = now;
        if (entries.length) log.replaceChildren(...entries.map(e => bubble(e, entries, seen)));
        if (atEnd || entries.length && entries[entries.length - 1].from === 'agent') log.scrollTop = log.scrollHeight;
      })
      .catch(() => { const live = panel.querySelector('.ap-live'); live.className = 'ap-live off';
                     live.title = 'the server stopped: run serve.py start again'; });
  }
  (window.STARTERS || []).forEach(question => {
    const button = el('button', '', question);
    button.type = 'button';
    button.addEventListener('click', () => { text.value = question; draw(); text.focus(); });
    panel.querySelector('.ap-starters').append(button);
  });
  let left = null;
  try { left = localStorage.getItem('assess-agent-open'); } catch (e) {}
  draw(); open(left === '1'); refresh(); setInterval(refresh, 3000);
}
"""


def agent_acts(intents: tuple[str, ...] = ("explain", "fix", "question")) -> str:
    """Buttons that add the enclosing [data-about] element to the message; serve.py's page shows them."""
    labels = {"explain": "Explain", "fix": "Suggest a fix", "prove": "Prove it", "question": "Ask…"}
    return ('<span class="agent-acts" hidden>' + " ".join(
        f'<button type="button" data-intent="{intent}">{labels[intent]}</button>' for intent in intents) + "</span>")


def ask_why(quote: str, about_id: str = "") -> str:
    """Shown only when served: asks the agent for the reasoning behind the claim it sits beside."""
    return (f' <button class="ask-why" type="button" hidden data-quote="{html.escape(" ".join(quote.split())[:1000])}" '
            f'data-about="{html.escape(about_id)}">Ask why</button>')


PREVIEW_EXAMPLES = 2


def code_block(title: str, kind: str, rows: list[str]) -> str:
    """A slice of code drawn like html-plan's doc-code: a file header, a line-number gutter, and pins under lines."""
    return (f'<div class="code"><div class="c-head"><span class="c-file">{html.escape(title)}</span>'
            f'<span class="c-lang">{kind}</span></div><div class="c-body"><table><tbody>{"".join(rows)}'
            '</tbody></table></div></div>')


def code_row(number: str, code: str, kind: str = "", escaped: bool = False) -> str:
    return (f'<tr class="{kind}"><td class="ln">{number}</td>'
            f'<td class="src">{code if escaped else html.escape(code) or " "}</td></tr>')


def pin_row(title: str, text: str) -> str:
    return f'<tr class="pin-row"><td class="ln"></td><td><div class="c-pin"><b>{title}</b> {text}</div></td></tr>'


def hunk_with(diff: list[str], component: str) -> list[str]:
    """The hunk of a file's diff that puts @Nullable on this component, header included."""
    hunks, current = [], []
    for line in diff:
        if line.startswith("@@"):
            current = [line]
            hunks.append(current)
        elif current:
            current.append(line)
    added = re.compile(rf"^\+.*@Nullable\b.*\b{re.escape(component)}\b")
    return next((hunk for hunk in hunks if any(added.match(line) for line in hunk)), [])


def diff_rows(hunk: list[str], component: str, errors: int) -> list[str]:
    numbers = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", hunk[0]) if hunk else None
    if not numbers:
        return []
    old, new = int(numbers[1]), int(numbers[2])
    added = re.compile(rf"@Nullable\b.*\b{re.escape(component)}\b")
    rows = []
    for line in hunk[1:]:
        sign, code = line[:1], line[1:]
        if sign == "+":
            rows.append(code_row(f"+{new}", code, "add"))
            if added.search(code):
                rows.append(pin_row(f"Gets null in {errors} {'call' if errors == 1 else 'calls'}",
                                    "so the type says so: every reader of this component must now handle null."))
            new += 1
        elif sign == "-":
            rows.append(code_row(f"−{old}", code, "rem"))
            old += 1
        else:
            rows.append(code_row(str(new), code))
            old, new = old + 1, new + 1
    return rows


def caller_rows(first: int, lines: list[str], argument: str) -> list[str]:
    """The call that passes null, with the argument NullAway named marked, and a pin under the first line that has it."""
    escaped = html.escape(argument)
    found = re.compile(r"\bnull\b" if argument == "null" else re.escape(escaped))
    indent = min((len(line) - len(line.lstrip()) for line in lines if line.strip()), default=0)
    rows, pinned = [], False
    for number, line in enumerate(lines, first):
        code = html.escape(line[indent:])
        marked = found.search(code) is not None
        rows.append(code_row(str(number), found.sub(lambda match: f"<mark>{match[0]}</mark>", code),
                             "hl" if marked else "", escaped=True))
        if marked and not pinned:
            rows.append(pin_row(f"Passes <code>{escaped}</code>",
                                "today, where the component says it can't be null: NullAway's error."))
            pinned = True
    if not pinned:
        rows.append(pin_row(f"Passes <code>{escaped}</code>", "in this call, where the component says it can't be "
                                                              "null: NullAway's error."))
    return rows


def nullaway_preview_html(preview: dict | None) -> str:
    """The Causes tab's preview of fix_nullaway.py, closed until the reader asks for it."""
    if not preview or not preview["components"]:
        return ""
    components = preview["components"]
    examples, shown = [], set()
    for entry in components:
        if len(examples) == PREVIEW_EXAMPLES:
            break
        # One example per record: two components of one record would show the same diff twice.
        if entry["file"] in shown:
            continue
        component = entry["name"].rsplit(".", 1)[-1]
        rows = diff_rows(hunk_with(preview["diffs"].get(entry["file"], []), component), component, entry["errors"])
        if not rows or not entry["sites"]:
            continue
        shown.add(entry["file"])
        site = entry["sites"][0]
        caller = caller_rows(site["line"], site["code"], site.get("argument", "null"))
        more = len(entry["sites"]) - 1 + max(0, entry["errors"] - len(entry["sites"]))
        examples.append(
            f'<figure class="np-ex"><figcaption><b>{html.escape(entry["name"])}</b> · {entry["errors"]} '
            f'{"call passes" if entry["errors"] == 1 else "calls pass"} null</figcaption>'
            + code_block(entry["file"], "java · diff", rows)
            + code_block(f'{site["file"]}:{site["line"]}', "java", caller)
            + (f'<p class="small">and {more} more {"call" if more == 1 else "calls"}</p>' if more else "")
            + "</figure>")
    listed = "".join(f'<tr><td><code>{html.escape(entry["name"])}</code></td><td>{entry["errors"]}</td>'
                     f'<td class="small">{html.escape(entry["file"])}</td></tr>' for entry in components)
    count = len(components)
    return (f'<div class="np" {about("rule:NullAway", "NullAway: the preview of fix_nullaway.py", "NullAway preview")}>'
            f'<div class="np-head"><div><h3>Clear the NullAway marks</h3><p class="lead">{preview["errors"]} NullAway '
            'errors today:</p><ul class="np-counts">'
            f'<li><b>{preview["settled"]}</b> are callers passing <code>null</code> to a record component: '
            f'<code>fix_nullaway.py</code> proposes {count} <code>@Nullable</code> '
            f'{"component" if count == 1 else "components"}, which would settle them.</li>'
            f'<li><b>{preview["left"]}</b> remain, which come down to {preview["decisions"]} decisions for a person.</li>'
            '</ul><p class="small">A proposal, not a fix: each <code>@Nullable</code> says null is allowed, so decide '
            'first whether it is.</p></div>'
            '<button class="primary" type="button" id="np-toggle" aria-expanded="false" aria-controls="np-body">'
            f'Preview null fixes</button>{agent_acts(("explain", "question"))}</div>'
            f'<div id="np-body" hidden>{"".join(examples)}'
            f'<details class="np-all"><summary>All {count} proposed components</summary><div class="scroll"><table>'
            f'<thead><tr><th scope="col">Component</th><th scope="col">Calls passing null</th><th scope="col">File'
            f'</th></tr></thead><tbody>{listed}</tbody></table></div></details>'
            '<p class="small">Each <code>@Nullable</code> widens a contract, so check that the record is meant to '
            'allow null; where it isn\'t, the caller is the bug. Nothing changes until you apply: after the harness '
            'is in, ask the agent to clear the marks.</p></div></div>')


def about(identifier: str, label: str, short: str) -> str:
    return (f'data-about="{html.escape(identifier)}" data-label="{html.escape(label)}" '
            f'data-short="{html.escape(short)}"')


PAGE_CSS = """
:root{--ink:#111827;--muted:#5B6472;--line:#E5E7EB;--line-strong:#D1D5DB;--surface:#F9FAFB;--paper:#FFFFFF;
--hot:#B91C1C;--hot-soft:#FEF2F2;--cool:#FFF4EC;--accent:#2563EB;--accent-soft:#EFF6FF;--accent-line:#BFDBFE;
--good:#15803D;--signal:#B45309;--warn-soft:#FFFBEB;--warn-line:#FDE68A;--page:#F3F4F6;--act:#111827;
--bug:#7a0f1c;--t1:#c21f32;--t2:#d9622b;--t3:#b7871a;--t4:#44718f;--slow:#3f8f8a;--t5:#6e8b57;--t6:#8a7aa8;--t0:#6b777d;
--head:"Inter","Segoe UI Variable Display","Segoe UI",system-ui,-apple-system,sans-serif;
--sans:"Inter","Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif;
--mono:ui-monospace,"Cascadia Code","SF Mono",Consolas,monospace}
*{box-sizing:border-box}
html{scrollbar-color:var(--line-strong) transparent;accent-color:var(--accent);caret-color:var(--accent)}
::selection{background:var(--accent-soft);color:var(--ink)}
html{background:var(--page)}
body{font:15px/1.55 var(--sans);margin:0;color:var(--ink);font-variant-numeric:tabular-nums}
.wrap{max-width:1180px;margin:0 auto;padding:0 28px}
header{background:var(--paper);border-bottom:1px solid var(--line);padding:22px 0 0}
h1{font:600 clamp(24px,2.6vw,30px)/1.15 var(--head);letter-spacing:-.005em;margin:4px 0}
.where{color:var(--muted);font-size:14px;margin:0 0 10px;max-width:62em}
.headline{font-size:16px;max-width:72ch;margin:0 0 14px}
table.summary{border:0;background:none;margin:0 0 14px;width:100%}
.summary th,.summary td{border-bottom:1px solid var(--line);padding:7px 12px 7px 0;text-align:left;vertical-align:baseline;
font:400 15px/1.45 var(--sans);color:var(--ink);white-space:normal;background:none}
.summary thead th{font-size:12px;color:var(--muted);padding-top:0}.summary .num{text-align:right;padding-right:20px}
.summary td.num{font:600 17px/1.3 var(--head);width:4em}
.summary tbody th{white-space:nowrap;width:1%}.summary tbody th button{border:0;background:none;padding:0;font:inherit;
color:var(--ink);cursor:pointer;display:flex;gap:8px;align-items:center}
.summary tbody th button:hover{text-decoration:underline}
.summary tr.t1 th,.summary tr.bug th{font-weight:600}.summary tr.t1 td.num{color:var(--t1)}
.summary tr.bug td.num{color:var(--bug)}
.lead-card{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.1fr);gap:24px;align-items:start;
border:1px solid var(--line);border-radius:10px;background:var(--paper);padding:22px;margin:0 0 20px}
.lead-card h2{margin:6px 0 4px;font-size:26px}.lead-card h2 a{color:var(--ink);text-decoration:none}
.lead-card .how{font-size:13px;color:var(--muted);margin:0 0 10px}
.kicker{font-size:12px;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--act);margin:0;
display:flex;gap:8px;align-items:center}
.actions{display:flex;gap:10px;flex-wrap:wrap;margin:14px 0 0}
a.btn{display:inline-block;padding:7px 14px;border:1px solid var(--line-strong);border-radius:6px;text-decoration:none;
color:var(--ink);font-size:14px}a.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.excerpt{margin:0;border-radius:8px;background:#13212b;color:#dfe7ee;font:13px/1.6 var(--mono);overflow-x:auto}
.excerpt .file{display:flex;justify-content:space-between;padding:8px 14px;border-bottom:1px solid #2a3a46;
font-family:var(--sans);font-size:13px;font-weight:600}
.excerpt ol{margin:0;padding:8px 0;list-style:none}.excerpt li{display:flex;white-space:pre-wrap;overflow-wrap:anywhere;
padding:0 14px}h2 code{font-size:.85em;color:inherit;background:var(--surface);padding:0 4px;border-radius:4px}
.excerpt li span{width:3em;flex:none;color:#7f909c;user-select:none}.excerpt li.at{background:#1f4d3f}
details.conclusion{padding:12px 0;border-top:1px solid var(--line)}
details.conclusion summary{cursor:pointer;font-weight:600}details.conclusion dl{margin-top:10px}
.sw{width:11px;height:11px;border-radius:2px;display:inline-block;flex:none}
nav.tabs{display:flex;flex-wrap:wrap;gap:0 4px;margin-top:18px}
nav.tabs button{font:500 15px var(--head);letter-spacing:.01em;border:0;border-radius:0;background:none;color:var(--muted);
padding:10px 14px 11px;border-bottom:3px solid transparent;cursor:pointer;white-space:nowrap}
nav.tabs button[aria-selected=true]{color:var(--ink);border-bottom-color:var(--act)}
nav.tabs .c{font-weight:400;color:var(--muted);margin-left:5px}
main{padding:26px 0 60px}.js .panel{display:none}.js .panel.on{display:block}
details.rule-group{border:1px solid var(--line);border-radius:8px;background:var(--paper);margin:0 0 8px;padding:8px 12px}
details.rule-group>summary{cursor:pointer}details.rule-group[open]>summary{margin-bottom:8px}
details.rule-group>summary .how{font-size:13px;color:var(--muted);margin-left:10px}
.tier>h3 .sw{margin-right:8px}
.c{font:400 14px var(--sans);color:var(--muted)}
.status{font-size:15px;margin:0 0 16px;max-width:68em}
h3.group{margin:22px 0 8px;font-size:16px}
details.checked-item{border:1px solid var(--line);border-radius:8px;background:var(--paper);padding:10px 14px;margin:0 0 8px}
details.checked-item>summary{cursor:pointer}
details.checked-item .how{display:block;font-size:13px;color:var(--muted);margin-top:2px}
.lead-card.solo{grid-template-columns:minmax(0,1fr)}p.checked code{overflow-wrap:anywhere}
.panel>h2:first-child,.brief h2{margin-top:0}
.lead{color:var(--muted);margin:0 0 14px;max-width:62em}
.cols{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:36px}
.brief{border:1px solid #c9b8e6;background:#faf7ff;padding:14px 18px;margin:0 0 26px}
.panel table:not(.grid):not(.areas){width:100%;background:var(--paper);border:1px solid var(--line)}
.panel table th[scope=row]{font-weight:600;white-space:normal;width:16em}
.panel td{white-space:normal} .panel th.num{text-align:right}
details.output pre{max-height:360px;overflow:auto;padding:10px 12px;font:12px/1.5 var(--mono);white-space:pre-wrap;
background:var(--paper);border:1px solid var(--line)}
h2{font:600 24px/1.2 var(--head);margin:38px 0 6px}
h3{font-size:16px;line-height:1.35;font-weight:650;margin:0 0 10px;text-wrap:balance}#tests h3{margin-top:32px}
#tests h4{font-size:14px;font-weight:650;margin:24px 0 8px}#tests details{margin:0 0 14px}#tests details>summary{cursor:pointer}
.setups td:first-child{width:38%}#tests td.num{white-space:nowrap}
p{max-width:72ch;margin:0 0 12px}
.meta{font-size:13px;color:var(--muted);margin:0}
.deck{font-size:16px;color:var(--muted);max-width:68ch}
code{font:12.5px var(--mono);color:var(--muted)}
a{color:inherit;text-decoration-color:var(--line-strong);text-underline-offset:3px}
a:hover{text-decoration-color:currentColor;color:var(--accent)}
button{font:13px/1.4 var(--sans);padding:4px 12px;border:1px solid var(--line-strong);border-radius:6px;
background:var(--paper);color:var(--ink);cursor:pointer;transition:border-color .15s,background .15s}
button:hover{border-color:var(--muted)} button:active{background:var(--surface)}
button:disabled{opacity:.55;cursor:default}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
[hidden]{display:none!important}
.warn{margin:0 0 14px;padding:8px 14px;border:1px solid var(--warn-line);border-radius:8px;background:var(--warn-soft)}
.warn p{margin:0;font-size:13.5px;max-width:none} .warn summary{margin-top:6px;font-size:13px;color:var(--muted);cursor:pointer}
.warn pre{max-height:280px;overflow:auto;margin:8px 0 0;padding:10px 12px;font:12px/1.5 var(--mono);
white-space:pre-wrap;background:var(--paper);border:1px solid var(--line);border-radius:6px}
.verdict{font-size:17px;line-height:1.5;max-width:66ch}
.conclusion{padding:18px 0;border-top:1px solid var(--line)}
.conclusion dl{display:grid;grid-template-columns:132px minmax(0,1fr);gap:8px 20px;margin:0;max-width:880px}
.conclusion dt{font-size:13px;font-weight:600;color:var(--muted);padding-top:2px}
.conclusion dd{margin:0;max-width:72ch}
.check{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.check code{color:var(--ink);background:var(--surface);padding:3px 8px;border-radius:5px;overflow-wrap:anywhere}
.evidence{font-size:13px;color:var(--muted);margin:10px 0 0}
.byline{font-size:13px;color:var(--muted);margin:4px 0 0}
.pending{color:var(--muted)} .pending p{max-width:66ch}
.read{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,1fr);gap:20px 48px;align-items:start}
.read dl{display:grid;grid-template-columns:96px minmax(0,1fr);gap:10px 16px;margin:0;font-size:14px}
.read dt{font-weight:600;color:var(--muted)} .read dd{margin:0}
.bars{display:grid;gap:14px;margin:0}
.bar{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 12px;align-items:baseline;font-size:14px}
.bar b{font-weight:650} .bar .track{grid-column:1/-1;height:8px;border-radius:4px;background:var(--hot-soft);overflow:hidden}
.bar .fill{display:block;height:100%;background:var(--good);border-radius:4px 0 0 4px}
.scroll{overflow-x:auto;margin:16px 0}
table{border-collapse:collapse;font-size:13.5px}
th,td{padding:7px 10px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}
thead th{font-size:12px;font-weight:600;color:var(--muted);border-bottom:1px solid var(--line-strong);
vertical-align:bottom}
tr:hover td{background:var(--surface)} tr:target td{background:var(--accent-soft)}
td.num{text-align:right} td.rule{white-space:normal;min-width:240px} td.rule code{font-size:11.5px}
.areas td{vertical-align:top;white-space:normal} .areas td.part{min-width:250px;max-width:330px}
.areas td.part span{display:block;font-size:12.5px;color:var(--muted);margin-top:2px}
.areas td.where{max-width:190px;color:var(--muted)} .areas td.effect{max-width:380px;font-size:13px}
.areas input,.scroll input{width:16px;height:16px}
.impact{font-weight:550;max-width:none}
details.levels{border:1px solid var(--line);border-radius:8px;background:var(--paper);margin:0 0 8px;padding:8px 12px}
details.levels>summary{cursor:pointer} details.levels .how{font-size:13px;color:var(--muted);margin-left:10px}
select.level:disabled{opacity:.5;cursor:not-allowed} .filters.still{position:static;margin:0 0 10px} .whose{display:block;color:var(--muted);margin-top:2px} .extras{list-style:none;padding:0;margin:0 0 18px;max-width:72em}
.extras li{margin:6px 0;color:var(--muted)} .extras b{color:var(--ink)} #choice-lines{white-space:pre-wrap}
.grid td{text-align:center;min-width:46px} .grid td.num{text-align:right}
.grid td.harms,.grid td.start-with{text-align:left} .grid td.start-with{white-space:normal;min-width:220px}
.grid td.muted{color:var(--muted)}
.harms .track{display:flex;width:180px;height:10px;border-radius:3px;background:var(--surface);overflow:hidden}
.harms .track span{flex:none;width:var(--w);background:var(--c)}
.legend{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:12.5px;color:var(--muted)}
.legend>span{display:inline-flex;align-items:center;gap:6px} .insight{font-weight:600}
details.quiet,details.project{margin:8px 0} details.quiet>summary,details.project>summary{cursor:pointer;color:var(--muted)}
.gate,.signal,.act,.area-tag,.module-tag{display:inline-block;font-size:11.5px;font-weight:600;line-height:1;
padding:4px 8px;border-radius:5px;white-space:nowrap}
.gate{background:var(--ink);color:#fff}
.signal{color:var(--signal);box-shadow:inset 0 0 0 1px var(--signal)}
.area-tag{color:var(--muted);box-shadow:inset 0 0 0 1px var(--line-strong);font-weight:500}
.module-tag{background:var(--surface);font-weight:500}
.act{box-shadow:inset 0 0 0 1px var(--line-strong)} .act.fix{background:var(--hot-soft);color:var(--hot);box-shadow:none}
.act.encode{background:var(--accent-soft);color:var(--accent);box-shadow:none}
.act.prune{background:var(--surface);color:var(--muted);box-shadow:none}
.verdict-tag{font-size:12px;font-weight:600;padding:1px 7px;border-radius:4px;white-space:nowrap}
.v-bug{background:var(--hot-soft);color:var(--hot)}.v-guarded,.v-false-positive{color:var(--good);box-shadow:inset 0 0 0 1px var(--good)}
.v-real{background:var(--accent-soft);color:var(--accent)}.v-unknown{background:var(--warn-soft);color:var(--signal)}.v-none{color:var(--muted);box-shadow:inset 0 0 0 1px var(--line-strong);font-weight:500}
.checked{margin:0 0 8px}
#tests code,.summary td{overflow-wrap:anywhere}
#tests pre{white-space:pre-wrap;font-size:12.5px;background:var(--surface);padding:8px 10px;border-radius:6px;margin:6px 0}
.cmd{display:flex;align-items:center;gap:10px;margin:16px 0;padding:8px 8px 8px 14px;background:var(--surface);
border:1px solid var(--line);border-radius:8px}
.cmd code{flex:1;color:var(--ink);overflow-wrap:anywhere}
details.cause,details.rule-group,.rule-body li,#cause-list{scroll-margin-top:120px}
.kicker .meta{font:400 13px var(--sans);letter-spacing:0;text-transform:none;color:var(--muted);margin-left:8px}
.kicker .cid{float:right;font-size:11.5px;letter-spacing:0;text-transform:none}
.callout{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:8px 12px;margin:10px 0}
.callout p.checked{margin:4px 0}
.act-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;margin-top:10px}.act-row .cmd{margin:0;flex:0 1 auto}
.act-row .agent-acts{opacity:1}.act-row .agent-acts button{font-size:13px;padding:5px 12px}
.v-untested{background:var(--warn-soft);color:var(--signal);box-shadow:inset 0 0 0 1px var(--warn-line)}
.summary tbody tr.active{background:var(--accent-soft)}.summary tbody tr.active th button{font-weight:700}
.pickbar{position:fixed;left:50%;bottom:16px;transform:translateX(-50%);z-index:30;display:flex;align-items:center;
gap:10px;padding:10px 14px;border-radius:10px;background:var(--ink);color:#fff;box-shadow:0 8px 28px rgba(0,0,0,.28);
max-width:calc(100vw - 32px)}.pickbar[hidden]{display:none}
.pickbar code{color:#dfe5ff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.pickbar span{white-space:nowrap;font-size:13px}
#cause-list{min-height:85vh}
.filters{position:sticky;top:0;z-index:5;display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;
margin:16px 0 0;padding:10px 0;background:var(--paper);border-bottom:1px solid var(--line-strong);font-size:13px}
.filters label{display:flex;gap:6px;align-items:center;color:var(--muted)}
.filters input{flex:1;min-width:200px}
details.cause{border-bottom:1px solid var(--line)}
details.cause>summary{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;padding:12px 0;cursor:pointer;
list-style:none} details.cause>summary::-webkit-details-marker{display:none}
details.cause>summary::before{content:'';width:7px;height:7px;border-right:2px solid var(--muted);
border-bottom:2px solid var(--muted);transform:rotate(-45deg);margin:0 4px 0 2px;transition:transform .15s}
details.cause[open]>summary::before{transform:rotate(45deg)}
details.cause>summary b{font-weight:600} details.cause>summary:hover b{color:var(--accent)}
details.cause>summary input{width:16px;height:16px;margin:0}
.cause-of{font:12.5px var(--mono);color:var(--muted);overflow-wrap:anywhere}
.tags{flex-basis:100%;display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding-left:45px}
.count{font-weight:650;color:var(--hot)}
button.link{border:0;padding:0;background:none;font:inherit;font-weight:600;color:var(--ink);text-decoration:underline;
text-decoration-color:var(--line-strong);text-underline-offset:3px} button.link:hover{color:var(--accent)}
.rule-body{padding:0 0 14px 19px} .why{background:var(--surface);border-radius:8px;padding:10px 14px;font-size:14px}
.key{font-size:12.5px;color:var(--muted)}
.rule-body ul{list-style:none;margin:0;padding:0}
.rule-body li{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap;padding:7px 0;font-size:13.5px;
border-top:1px dashed var(--line)} .rule-body li:target{background:var(--accent-soft)}
.rule-body li .detail{flex:1;min-width:280px;overflow-wrap:anywhere}
.rule-body li .f-why{flex-basis:100%;margin:2px 0 0;font-size:13px;color:var(--muted)}
.rule-body li pre.f-code{flex-basis:100%;min-width:0;max-width:100%;margin:4px 0 0;padding:6px 0;background:var(--surface);border-radius:6px;
font:12px/1.55 var(--mono);overflow-x:auto}
pre.f-code span{display:block;padding:0 10px;white-space:pre}pre.f-code span.hl{background:var(--warn-soft)}
.small{font-size:13px;color:var(--muted)}
.np{border:1px solid var(--line);border-radius:10px;background:var(--paper);padding:14px 16px;margin:16px 0}
.np-head{display:flex;gap:16px;align-items:flex-start;justify-content:space-between;flex-wrap:wrap}
.np-head h3{margin:0 0 4px} .np-head .lead{margin:0;max-width:72ch} #np-body{margin-top:14px}
.np-ex{margin:0 0 18px} .np-ex figcaption{font-size:14px;margin:0 0 6px}
.code{border:1px solid var(--line);border-radius:8px;overflow:hidden;margin:0 0 8px;background:var(--paper)}
.c-head{display:flex;gap:10px;align-items:center;padding:6px 12px;background:var(--surface);
border-bottom:1px solid var(--line);font:12px var(--mono)} .c-file{flex:1;overflow-wrap:anywhere}
.c-lang{color:var(--muted)} .c-body{overflow-x:auto} .c-body table{border-collapse:collapse;width:100%}
.c-body td{padding:0 12px;font:12.5px/1.65 var(--mono);white-space:pre;vertical-align:top;border:0}
.c-body td.ln{width:1%;text-align:right;color:var(--muted);user-select:none}
.c-body tr.add td{background:#E8F4EC} .c-body tr.add td.ln{color:var(--good)}
.c-body tr.rem td{background:var(--hot-soft)} .c-body tr.rem td.ln{color:var(--hot)}
.c-body tr.hl td{background:var(--warn-soft)} .c-body mark{background:var(--warn-line);color:inherit;border-radius:3px}
.c-pin{white-space:normal;font:13px/1.5 var(--sans);margin:4px 0 6px;padding:6px 10px;border-left:3px solid var(--accent);
background:var(--accent-soft);border-radius:0 6px 6px 0} .c-pin b{margin-right:4px}
.np-all summary{cursor:pointer;font-size:14px;margin:6px 0}
/* The look: cards, pills and quiet type; later rules win over the ones above. */
body{font-size:14.5px}
h1{font-weight:650;font-size:24px;letter-spacing:-.015em}
h2{font-weight:650;font-size:20px;letter-spacing:-.01em;margin-top:32px}
.headline{font-size:15px}
header{padding-top:20px}
nav.tabs{margin-top:10px;gap:0 2px}
nav.tabs button{font:500 14px var(--sans);letter-spacing:0;padding:10px 12px;border-bottom-width:2px}
nav.tabs button[aria-selected=true]{font-weight:600;border-bottom-color:var(--ink)}
.lead{font-size:14px}
code{color:#374151}
p code,li code,dd code,.callout code,h2 code,.lead code,.how code,summary code,.status code,.warn code{background:#F3F4F6;
border:1px solid var(--line);border-radius:4px;padding:0 4px;font-size:.88em}
.cmd code,.pickbar code{background:none;border:0;padding:0}
.lead-card,details.checked-item,details.rule-group,.np,.brief,table.summary,.filters,details.cause{
border:1px solid var(--line);border-radius:12px;background:var(--paper);box-shadow:0 1px 2px rgba(16,24,40,.04)}
.lead-card{padding:20px 22px;margin:0 0 16px}
.lead-card h2{font-size:19px;font-weight:650;margin:8px 0 6px}
.kicker{font-size:11px;font-weight:600;letter-spacing:.05em;color:var(--muted)}
.brief{padding:16px 20px}
.verdict-tag{font-size:11px;font-weight:600;letter-spacing:0;text-transform:none;padding:2px 9px;border-radius:999px}
.v-real{background:var(--accent-soft);color:#1D4ED8;box-shadow:inset 0 0 0 1px var(--accent-line)}
.v-bug{background:var(--hot-soft);color:var(--hot);box-shadow:inset 0 0 0 1px #FECACA}
.v-sure{color:var(--muted);box-shadow:inset 0 0 0 1px var(--line-strong)}
.v-untested,.v-unknown{background:var(--warn-soft);color:var(--signal);box-shadow:inset 0 0 0 1px var(--warn-line)}
.v-guarded,.v-false-positive{background:#F0FDF4;color:var(--good);box-shadow:inset 0 0 0 1px #BBF7D0}
.v-none{background:var(--paper)}
.callout,.why{background:var(--surface);border:1px solid var(--line);border-radius:8px}
.cmd{background:var(--surface);border-radius:8px;padding:5px 5px 5px 12px}
.cmd code{font-size:12.5px}
button{border-radius:6px}
button.primary{font-weight:600}
.act-row .agent-acts button{background:var(--paper)}
.warn{background:var(--warn-soft);border-color:var(--warn-line);border-radius:10px;padding:9px 14px}
.status{font-size:14px}.status a{color:var(--accent);text-decoration:none}.status a:hover{text-decoration:underline}
.module-tag,.act{border-radius:999px;padding:3px 9px;font-weight:500}
.module-tag{background:#F3F4F6;color:#374151}
/* Findings: a compact harm table whose rows filter, the filters in one card, and causes as rows of cards. */
table.summary{border-collapse:separate;border-spacing:0;overflow:hidden;width:100%}
.summary th,.summary td{padding:10px 14px;font-size:14px}
.summary thead th{background:var(--surface);font-size:11px;font-weight:600;letter-spacing:.05em;text-transform:uppercase;
padding-top:9px;padding-bottom:9px}
.summary tbody tr{cursor:pointer}.summary tbody tr:hover{background:var(--surface)}
.summary tbody tr:last-child th,.summary tbody tr:last-child td{border-bottom:0}
.summary td.num{font:600 15px/1.3 var(--sans)}
.summary td.scope{width:100%;max-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--muted);
font-size:13.5px}
.summary tbody tr.active{background:var(--accent-soft);box-shadow:inset 3px 0 0 var(--accent)}
.filters{padding:10px 14px;margin:16px 0 0;top:8px}
#cause-list{margin-top:8px}
.tier>h3{font-size:11.5px;font-weight:600;letter-spacing:.05em;text-transform:uppercase;color:var(--muted);margin:24px 0 10px}
details.cause{margin:0 0 8px;padding:0 14px}
details.cause>summary{padding:11px 0}
details.rule-group{padding:0 14px;margin:0 0 8px}
details.rule-group>summary{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;padding:12px 0;cursor:pointer;
list-style:none}details.rule-group>summary::-webkit-details-marker{display:none}
details.rule-group>summary::before{content:'';width:7px;height:7px;border-right:2px solid var(--muted);
border-bottom:2px solid var(--muted);transform:rotate(-45deg);margin:0 4px 0 2px;transition:transform .15s;align-self:center}
details.rule-group[open]>summary::before{transform:rotate(45deg)}
details.rule-group>summary .how{margin-left:auto}
details.rule-group details.cause{box-shadow:none;background:var(--surface)}
.limits h3{margin:18px 0 8px}.limits ul,.limits ol{margin:0 0 8px;padding-left:22px}.limits li{margin:0 0 6px;max-width:80ch}
/* One look for every dropdown and search box, and one arrow for everything that opens. */
select,.filters input{font:13px/1.4 var(--sans);min-height:32px;padding:5px 10px;border:1px solid var(--line-strong);border-radius:6px;
background-color:var(--paper);color:var(--ink)}
select{appearance:none;padding-right:30px;cursor:pointer;text-overflow:ellipsis;max-width:100%;
background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' fill='none' stroke='%235B6472' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m3 4.5 3 3 3-3'/%3E%3C/svg%3E");
background-repeat:no-repeat;background-position:right 10px center}
select:hover,.filters input:hover{border-color:var(--muted)}
.filters input::placeholder{color:var(--muted)}
main{padding:24px 0 60px}main code{overflow-wrap:anywhere}
.kicker{flex-wrap:wrap}.kicker .cid{white-space:nowrap}
.summary thead th,.tier>h3,.kicker{text-transform:none;letter-spacing:0;font-size:13px}
.card{border:1px solid var(--line);border-radius:12px;background:var(--paper);box-shadow:0 1px 2px rgba(16,24,40,.04)}
.panel table.areas{width:100%}.areas tr:last-child td{border-bottom:0}.areas thead th.num{text-align:right}
.areas.parts td,.areas.parts th{padding:12px 14px}.areas td.where{max-width:220px}.areas td.effect{max-width:none}
.areas.parts label{cursor:pointer}
.advice{display:block;color:var(--ink);margin:0 0 6px}#adoption li{margin:0 0 10px;max-width:80ch}
.areas.rules{table-layout:fixed}.areas.rules th:nth-child(1){width:42%}.areas.rules th:nth-child(2){width:110px}
.areas.rules th:nth-child(3){width:200px}.areas.rules td.part{max-width:none}.areas.rules .level{width:120px}
details.levels{border-radius:12px;padding:0 14px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
details.levels>summary{display:flex;align-items:center;gap:10px;padding:12px 0}
details.levels .how{margin-left:auto}details.levels .scroll{margin:0 0 8px}
details:is(.levels,.conclusion,.checked-item)>summary{list-style:none}
details:is(.levels,.conclusion,.checked-item)>summary::-webkit-details-marker{display:none}
details:is(.levels,.conclusion,.checked-item)>summary::before{content:'';display:inline-block;width:7px;height:7px;flex:none;
border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);transform:rotate(-45deg);margin:0 4px 0 2px;transition:transform .15s}
details:is(.conclusion,.checked-item)>summary{position:relative;padding-left:24px}
details:is(.conclusion,.checked-item)>summary::before{position:absolute;left:2px;top:.45em;margin:0}
details:is(.levels,.conclusion,.checked-item)[open]>summary::before{transform:rotate(45deg)}
.summary td.num .small{white-space:nowrap}
.extras label{display:grid;grid-template-columns:16px minmax(0,1fr);gap:10px;cursor:pointer}
.extras input{width:16px;height:16px;margin:3px 0 0}.extras li{margin:0 0 12px}.extras .small{display:block;max-width:80ch}
.cmd.stays{position:sticky;bottom:12px;z-index:4;background:var(--paper);border-color:var(--line-strong);border-radius:12px;
padding:10px 10px 10px 14px;box-shadow:0 6px 20px rgba(16,24,40,.12)}
.cmd.stays>div{flex:1;min-width:0}.cmd.stays p{margin:0 0 2px;color:var(--ink);font-weight:550;max-width:none}
.cmd.stays code{display:block;white-space:nowrap;overflow-x:auto;scrollbar-width:thin;color:var(--muted)}
#apply :is(input,select,summary,a){scroll-margin-bottom:110px}
@media(max-width:900px){.cols{grid-template-columns:1fr}}
@media(max-width:760px){.wrap{padding:0 16px} .read{grid-template-columns:1fr}
.lead-card{grid-template-columns:minmax(0,1fr)}.summary tbody th{white-space:normal}
table.stack thead{display:none}table.stack,table.stack tbody,table.stack tr,table.stack td,table.stack th{display:block}
table.stack tr{padding:10px 0;border-bottom:1px solid var(--line)}
table.stack td,table.stack th,.areas td.part,.areas td.where,.areas td.effect,.grid td{border:0;padding:2px 0;
text-align:left;min-width:0;max-width:none;white-space:normal;background:none}
table.stack td[data-label]::before{content:attr(data-label) ": ";color:var(--muted)}
.setups td:first-child{width:auto}table.stack td,#blind td{overflow-wrap:anywhere} .levels td:empty{display:none}
table.grid.stack tr{display:flex;flex-wrap:wrap;gap:2px 14px}table.grid.stack th{flex-basis:100%}
table.grid.stack td:empty{display:none}table.grid.stack td.harms{flex-basis:100%}
.conclusion dl{grid-template-columns:1fr;gap:2px} .conclusion dd{margin-bottom:8px}
select,.filters input{min-height:40px;font-size:16px}.filters label{flex:1 1 100%;justify-content:space-between}.filters select{width:60%}
.areas.parts tr{position:relative;padding:12px 14px 12px 44px}.areas.parts tr>td:first-child{position:absolute;left:14px;top:12px}
.areas.rules td{width:auto}.areas.rules .level{width:140px}}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
"""

PAGE_JS = r"""
document.documentElement.classList.add('js');
(() => {
  const $ = id => document.getElementById(id);
  const preview = $('np-toggle');
  if (preview) preview.addEventListener('click', () => {
    const open = $('np-body').hidden;
    $('np-body').hidden = !open;
    preview.setAttribute('aria-expanded', open);
    preview.textContent = open ? 'Hide preview' : 'Preview null fixes';
  });
  const tabs = [...document.querySelectorAll('nav.tabs button')];
  function activate(id) {
    tabs.forEach(tab => { const on = tab.dataset.panel === id; tab.setAttribute('aria-selected', on); tab.tabIndex = on ? 0 : -1; });
    document.querySelectorAll('.panel').forEach(panel => panel.classList.toggle('on', panel.id === id));
  }
  // Each tab, and Findings with its filters, is an entry in the history; typing in the search replaces the entry.
  function remember(panel, replace) {
    const chosen = new URLSearchParams();
    if (panel === 'causes') Object.entries(filters).forEach(([key, control]) =>
      control.value && control.value !== 'order' && chosen.set(key, control.value));
    if (panel === 'apply') chosen.set('parts', boxes.filter(box => box.checked).map(box => box.value).join(','));
    if (panel === 'apply' && added().length) chosen.set('extras', added().join(','));
    if (panel === 'apply' && $('level-filter') && $('level-filter').value) chosen.set('show', $('level-filter').value);
    if (panel === 'apply' && edits().length) chosen.set('levels', edits().map(([rule, level]) => rule + '=' + level).join(','));
    const hash = '#' + panel + (chosen.toString() ? '?' + chosen : '');
    if (location.hash !== hash) history[replace ? 'replaceState' : 'pushState'](null, '', hash);
  }
  tabs.forEach((tab, i) => {
    tab.addEventListener('click', () => { activate(tab.dataset.panel); remember(tab.dataset.panel); });
    tab.addEventListener('keydown', event => {
      const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
      if (step) { const next = tabs[(i + step + tabs.length) % tabs.length]; next.focus(); next.click(); }
    });
  });
  // The header is tall: a tab opened from the page would start below the fold and look like nothing happened.
  const toPanel = id => { activate(id); document.querySelector('nav.tabs').scrollIntoView({block: 'start'}); };
  document.querySelectorAll('[data-panel-link]').forEach(button =>
    button.addEventListener('click', () => toPanel(button.dataset.panelLink)));
  document.querySelectorAll('button[data-copy]').forEach(button => button.addEventListener('click', () => {
    const source = $(button.dataset.copy), label = button.textContent;
    navigator.clipboard.writeText(source.dataset.full || source.textContent).then(() => {
      button.textContent = 'Copied';
      setTimeout(() => button.textContent = label, 1500);
    }).catch(() => getSelection().selectAllChildren(source));
  }));
  const boxes = [...document.querySelectorAll('input.area')];
  // What --replace-areas does to each unticked part: the installer keeps an installed observability pack.
  function removal(left) {
    const pack = APPLY.pack && left.includes('observability');
    const rules = left.filter(area => area !== 'null-safety' && !(pack && area === 'observability'));
    return (rules.length ? ' Removed where installed: ' + rules.map(label).join(', ') + '.' : '')
      + (left.includes('null-safety') && APPLY.nullaway ? ' NullAway then checks only @NullMarked packages.' : '')
      + (pack ? ' The observability pack stays installed; remove its dependencies and files by hand.' : '');
  }
  const selects = new Map([...document.querySelectorAll('tr[data-rule] select.level')].map(select => [select.closest('tr').dataset.rule, select]));
  const edits = () => [...selects].map(([rule, select]) => [rule, select.value]).filter(([rule, level]) => level !== LEVELS[rule].level);
  // What a level makes of what a rule found, in the words of the table.
  function does(rule, level) {
    const {found, ran, recorded, reason} = LEVELS[rule];
    if (!found) return ran ? 'Passes' : rule.startsWith('LogLeakCheck.') ? 'Checked whenever your test suite runs; not measured here' : 'Unknown: it didn’t run';
    if (level === 'error') return 'Fails until ' + (found === 1 ? 'it is' : 'all ' + found + ' are') + ' fixed';
    if (level === 'warn') return reason && level === LEVELS[rule].level ? 'Accepted: one line in the build' : 'Reported, for the team to decide';
    // Counts can't tell an old violation from a new one in its place, so this promises nothing.
    return recorded === null ? 'Saves ' + found + ' in the baseline'
      : (level === 'advice' ? 'Reports' : 'Fails on') + ' any that the baseline’s ' + recorded + ' don’t cover';
  }
  const installs = rule => LEVELS[rule].always || boxes.some(box => box.checked && box.value === LEVELS[rule].part);
  const named = (select, level) => ([...select.options].find(option => option.value === level) || {text: level}).text;
  const label = area => area[0].toUpperCase() + area.slice(1).replace('-', ' ');
  function drawLevels() {
    const show = $('level-filter') ? $('level-filter').value : '';
    let hidden = 0;
    selects.forEach((select, rule) => {
      const row = select.closest('tr'), data = LEVELS[rule], edited = select.value !== data.level;
      select.disabled = !installs(rule);
      row.querySelector('.does').textContent = select.disabled ? 'Not installed' : does(rule, select.value);
      row.querySelector('.whose').textContent = edited ? 'Changed here, was ' + named(select, data.level)
        : data.asked ? 'The first run starts it here, for the team to decide' : data.level !== data.default ? 'The team’s choice; default ' + named(select, data.default) : data.reason ? 'The team’s choice' : '';
      row.hidden = show === 'found' ? !data.found : show === 'open' ? data.ran || data.found > 0
        : show === 'set' ? select.value === data.default && !data.reason : false;
      if (edited && row.hidden) hidden++;
    });
    document.querySelectorAll('details.levels').forEach(group => {
      const mine = [...group.querySelectorAll('tr[data-rule]')], shown = mine.filter(row => !row.hidden).length;
      const waiting = mine.filter(row => row.querySelector('.does').textContent.startsWith('Reported')).length;
      const off = mine.filter(row => row.querySelector('select').disabled).length, box = boxes.find(box => box.value === group.dataset.part);
      group.hidden = !shown;
      group.querySelector('.how').textContent = (shown < mine.length ? shown + ' of ' : '') + mine.length + (mine.length === 1 ? ' rule' : ' rules')
        + (waiting ? ', ' + waiting + ' to decide' : '')
        + (off && box ? ' · ' + (off < mine.length ? off + ' ' : '') + 'not being installed: tick ' + label(box.value) + ' above to include ' + (mine.length === 1 ? 'it' : 'them') : '');
    });
    const changed = edits().length;
    if ($('level-edits')) $('level-edits').textContent = changed ? changed + (changed === 1 ? ' change' : ' changes')
      + (hidden ? ', ' + hidden + ' hidden by the filter' : '') : '';
    // No test reads a line for a rule that is left out with its part.
    const lines = edits().filter(([rule]) => installs(rule)).map(([rule, level]) => rule + '=' + level);
    $('choices').hidden = !lines.length;
    $('choice-lines').textContent = lines.join('\n');
  }
  const extras = [...document.querySelectorAll('input.extra')], parallel = extras.find(box => box.value === '--parallel-tests');
  const added = () => extras.filter(box => box.checked && !box.dataset.on).map(box => box.value);
  function choose() {
    if (!boxes.length) return;
    const chosen = boxes.filter(box => box.checked).map(box => box.value);
    const left = boxes.filter(box => !box.checked).map(box => box.value);
    const kept = left.filter(area => AREA_DATA[area].kept);
    // Build and config-key findings count even when their part is unticked, since those rules are installed anyway.
    let frozen = 0, marked = 0, fix = Object.values(AREA_DATA).reduce((sum, data) => sum + data.kept, 0);
    const modules = new Set();
    chosen.forEach(area => {
      const data = AREA_DATA[area];
      if (area === 'null-safety') marked += data.findings; else frozen += data.findings - data.fix - data.kept;
      fix += data.fix;
      data.modules.forEach(module => modules.add(module));
    });
    // The counts above are for the default levels: move what another level treats differently.
    let reported = 0, raised = 0, pending = 0;
    const treats = {error: 'fix', warn: 'report', 'new-only': 'save', advice: 'save'};
    selects.forEach((select, rule) => {
      const {part, found, ran} = LEVELS[rule];
      if (!installs(rule)) return;
      if (!ran && !found) pending++;
      if (!found) return;
      const after = treats[select.value];
      let before = treats[LEVELS[rule].default];
      // A rule that goes in without its part: the counts above hold only the ones nothing can save.
      if (before === 'save' && !chosen.includes(part)) before = '';
      if (after === 'report') reported += found;
      if (before === after) return;
      if (before === 'fix') fix -= found;
      if (before === 'save') frozen -= found;
      if (after === 'fix') { fix += found; raised += found; }
      if (after === 'save') frozen += found;
    });
    if ($('choices')) drawLevels();
    // The installer refuses parallel tests without the rules that make tests take turns.
    if (parallel && !parallel.dataset.on) parallel.disabled = !chosen.includes('tests');
    $('impact').textContent = !chosen.length ? 'Pick at least one part to apply.'
      : (APPLY.built === false ? 'The build didn’t finish, so how many of today’s violations a baseline would save, and '
        + 'whether it passes is unknown.' : 'Applying ' + chosen.length + ' of ' + boxes.length + ' parts saves ' + frozen + ' of today’s violations as a baseline'
        + (chosen.includes('null-safety') ? ' and leaves the failing methods of ' + marked + ' classes out of the null check' : '')
        + ', across ' + modules.size + ' modules. '
        + (fix ? fix + (fix === 1 ? ' finding' : ' findings') + ' can’t be saved in the baseline, so the build fails until '
                 + (fix === 1 ? 'it is' : 'they are') + ' fixed: '
                 + [fix > raised ? 'listed below' : '', raised ? 'in the rules set to error' : ''].filter(Boolean).join(', or ') + '.'
               : APPLY.replace ? 'Of the violations the project’s baseline doesn’t hold, those of a rule at error or new only fail the build.'
               : 'The build still passes; only new violations of a rule at new only fail it.')
        + (reported ? ' ' + reported + (reported === 1 ? ' is' : ' are') + ' only reported.' : '')
        + (pending ? ' ' + pending + (pending === 1 ? ' check is' : ' checks are') + ' still open: ' + (pending === 1 ? 'it' : 'they') + ' didn’t run here.' : '')
        + (added().includes('--parallel-tests') ? ' Parallel tests bring checks this run didn’t make.' : ''))
        + (APPLY.replace ? removal(left) : left.length ? ' Left out: ' + left.map(label).join(', ') + '.' : '')
        + (kept.length ? ' Build-setup and configuration-key rules install whatever is ticked, so their findings '
                         + 'stay with ' + kept.map(label).join(', ') + ' left out.' : '');
    document.querySelectorAll('#fix-first li').forEach(item =>
      item.hidden = !item.hasAttribute('data-kept') && !chosen.includes(item.dataset.area)
        || selects.has(item.dataset.rule) && selects.get(item.dataset.rule).value === 'warn');
    if ($('fix-first')) $('fix-first').hidden = !chosen.length || !document.querySelector('#fix-first li:not([hidden])');
    $('apply-command').textContent = chosen.length
      ? APPLY.apply + ' --areas ' + chosen.join(',') + (APPLY.replace && left.length ? ' --replace-areas' : '')
        + (APPLY.modules && chosen.includes('modules') ? ' ' + APPLY.modules : '')
        + extras.filter(box => box.checked && !box.disabled).map(box => ' ' + box.value).join('')
        + (APPLY.replace && parallel && parallel.dataset.on && !chosen.includes('tests') ? ' --no-parallel-tests' : '')
        + ' && ' + APPLY.baseline : '';
    $('apply-copy').disabled = !chosen.length;
    const toSave = $('choices') && !$('choices').hidden;
    $('apply-now').textContent = !chosen.length ? 'No part ticked' : chosen.length + ' of ' + boxes.length + ' parts'
      + (APPLY.built === false ? '' : (APPLY.replace ? '' : ' · ' + frozen + ' saved in the baseline') + ' · ' + (fix ? fix + ' to fix first' : 'nothing to fix first'))
      + (toSave ? ' · save the lines above first' : '');
  }
  [...boxes, ...selects.values(), ...extras, ...document.querySelectorAll('#level-filter')].forEach(control =>
    control.addEventListener('change', () => { choose(); remember('apply', true); }));
  if ($('level-filter')) $('level-filter').addEventListener('change', event =>
    document.querySelectorAll('details.levels').forEach(group => { group.open = !!event.target.value
      || edits().some(([rule]) => group.contains(selects.get(rule))); }));
  choose();

  const cards = [...document.querySelectorAll('details.cause')], picks = cards.map(card => card.querySelector('summary input'));
  function pick() {
    const ticked = picks.filter(box => box.checked);
    $('command').textContent = ['/springboot-architecture:fix-audit', REPORT_PATH, ...ticked.map(box => box.value)].join(' ');
    // A ticked cause stays in the command when a filter hides it, so the count says so.
    const scope = ticked.map(box => box.closest('details.cause'));
    const total = scope.reduce((sum, card) => sum + FINDINGS[card.id].length, 0);
    const shown = scope.reduce((sum, card) => sum + (card.hidden ? 0 : rows(card).length), 0);
    const places = new Set(scope.flatMap(card => FINDINGS[card.id].map(row => row[1])));
    $('picked').hidden = !ticked.length;
    $('picked').firstChild.textContent = ticked.length + ' selected: ' + total + (total === 1 ? ' finding' : ' findings')
      + ' in ' + places.size + (places.size === 1 ? ' module' : ' modules')
      + (shown < total ? ', ' + (total - shown) + ' outside the current filters' : '') + '. The command fixes all of them.';
  }
  picks.forEach(box => box.addEventListener('change', pick));
  $('pick-clear').addEventListener('click', () => { picks.forEach(box => box.checked = false); pick(); });
  const module = $('filter-module'), harm = $('filter-harm'), action = $('filter-action'), review = $('filter-review');
  const part = $('filter-part');
  const sort = $('filter-sort'), search = $('filter-text');
  const perModule = new Map(cards.map(card => [card, Object.fromEntries(card.dataset.modules.split(' ')
    .map(pair => [pair.slice(0, pair.lastIndexOf(':')), +pair.slice(pair.lastIndexOf(':') + 1)]))]));
  const query = () => search.value.trim().toLowerCase();
  // The one answer to "what does this card show": its findings in the chosen module, and of those, when the search
  // doesn't name the cause itself, the ones whose text holds it. The count, the card's visibility and its rows all
  // come from here, so they can't disagree.
  function rows(card) {
    const inModule = FINDINGS[card.id].filter(row => !module.value || row[1] === module.value), q = query();
    return !q || card.dataset.text.includes(q) ? inModule
      : inModule.filter(row => row[2].toLowerCase().includes(q));
  }
  function fill(card, all) {
    const list = card.querySelector('ul[data-findings]'), found = rows(card), shown = all ? found : found.slice(0, 5);
    card.querySelector('.why').textContent = RULES[card.dataset.rule] || '';
    list.replaceChildren(...shown.map(([id, where, detail, short]) => {
      const li = document.createElement('li'), tag = document.createElement('span');
      const text = document.createElement('span'), code = document.createElement('code');
      li.id = 'f-' + id; tag.className = 'module-tag'; tag.textContent = where;
      text.className = 'detail'; text.textContent = short || detail; code.textContent = id;
      if (short && short !== detail) text.title = detail;
      const file = PREVIEWS[id] && PREVIEWS[id].start && detail.match(/^(.*?)([^/]+:\d+): (.*)$/);
      if (file) { text.textContent = file[2] + ': ' + file[3]; text.title = file[1] + file[2]; }
      li.append(tag, text, code);
      const extra = PREVIEWS[id];
      if (extra && extra.why) { const why = document.createElement('p'); why.className = 'f-why'; why.textContent = extra.why; li.append(why); }
      if (extra && extra.lines.length) {
        const pre = document.createElement('pre'); pre.className = 'f-code';
        extra.lines.forEach((line, i) => {
          const row = document.createElement('span'), number = extra.start ? extra.start + i : 0;
          if (number && number === extra.at) row.className = 'hl';
          row.textContent = (number ? String(number).padStart(5) + '  ' : '') + line;
          pre.append(row);
        });
        li.append(pre);
      }
      return li;
    }));
    if (shown.length < found.length) {
      const li = document.createElement('li'), more = document.createElement('button');
      more.type = 'button'; more.textContent = 'Show all ' + found.length;
      more.addEventListener('click', () => fill(card, true));
      li.append(more); list.append(li);
    }
  }
  cards.forEach(card => card.addEventListener('toggle', () => {
    if (card.open && !card.querySelector('ul[data-findings]').children.length) fill(card, false);
  }));
  function filter() {
    let shown = 0, found = 0;
    cards.forEach(card => {
      const total = +card.dataset.count, count = rows(card).length;
      const on = count > 0 && (!harm.value || card.dataset.harm === harm.value)
        && (!action.value || card.dataset.action === action.value)
        && (!review.value || card.dataset.review === review.value)
        && (!part.value || card.dataset.part === part.value);
      card.hidden = !on;
      card.querySelector('summary .count').textContent = count < total ? count + ' of ' + total : total;
      if (card.open) fill(card, false); else card.querySelector('ul[data-findings]').replaceChildren();
      if (on) { shown++; found += count; }
    });
    // A rule's group shows when one of its causes does, and opens by itself when a module or a search narrows it.
    const narrowed = module.value || query();
    document.querySelectorAll('details.rule-group').forEach(group => {
      const mine = [...group.querySelectorAll('details.cause')], visible = mine.filter(card => !card.hidden).length;
      group.hidden = !visible;
      if (narrowed) group.open = visible > 0;
      group.querySelector('.g-shown').textContent = visible < mine.length ? ' · ' + visible + ' shown' : '';
    });
    document.querySelectorAll('.tier').forEach(tier => tier.hidden = !tier.querySelector('details.cause:not([hidden])'));
    $('filter-shown').textContent = APPLY.built === false && !cards.length ? '' : shown + ' of ' + cards.length + ' causes, ' + found + ' findings';
    document.querySelectorAll('table.summary tbody tr').forEach(row => {
      const button = row.querySelector('button[data-harm]');
      row.classList.toggle('active', !!harm.value && !!button && button.dataset.harm === harm.value);
    });
    pick();
    $('no-cause').hidden = shown > 0;
  }
  function order() {
    const weight = card => sort.value === 'spread' ? Object.keys(perModule.get(card)).length
      : sort.value === 'churn' ? +card.dataset.churn : 0;
    const sorted = list => list.sort((a, b) => weight(b) - weight(a) || a.dataset.order - b.dataset.order);
    document.querySelectorAll('details.rule-group').forEach(group =>
      group.append(...sorted([...group.querySelectorAll(':scope > details.cause')])));
  }
  // Causes keeps its filters in the address, so a filtered view can be shared, refreshed and returned to with Back.
  const filters = {module, harm, part, action, review, q: search, sort};
  [module, harm, part, action, review].forEach(control => control.addEventListener('change', () => { filter(); remember('causes', true); }));
  search.addEventListener('input', () => { filter(); remember('causes', true); });
  sort.addEventListener('change', () => { order(); remember('causes', true); });
  document.querySelectorAll('table.summary tbody tr').forEach(row => row.addEventListener('click', event => {
    if (!event.target.closest('a, button')) { const button = row.querySelector('th button'); if (button) button.click(); }
  }));
  $('filter-reset').addEventListener('click', () => {
    module.value = harm.value = part.value = action.value = review.value = search.value = ''; sort.value = 'order';
    order(); filter(); remember('causes', true);
  });
  // A harm row, a module in the grid or a rule in Tests opens Causes filtered to it.
  document.querySelectorAll('button[data-module], button[data-harm]').forEach(button => button.addEventListener('click', () => {
    module.value = button.dataset.module || ''; harm.value = button.dataset.harm || '';
    part.value = action.value = review.value = ''; search.value = button.dataset.search || ''; filter(); remember('causes');
    // Land on what the filter kept, not on the top of the tab above the summary and the filters.
    activate('causes'); $('cause-list').scrollIntoView({block: 'start'});
  }));
  filter();
  // Evidence links point at a cause, or at a finding inside one: open its card, with every finding drawn.
  const home = {};
  Object.entries(FINDINGS).forEach(([key, found]) => found.forEach(row => home[row[0]] = key));
  function reveal(id) {
    if (tabs.some(tab => tab.dataset.panel === id)) return toPanel(id);
    const card = $(id.startsWith('f-') ? home[id.slice(2)] : id);
    if (card && card.matches('details.cause')) {
      if (card.hidden || rows(card).length < FINDINGS[card.id].length) {
        module.value = harm.value = part.value = action.value = review.value = search.value = ''; filter();
      }
      fill(card, true); card.open = true;
    }
    const target = $(id), panel = target && target.closest('.panel'), group = target && target.closest('details.rule-group');
    if (panel) activate(panel.id);
    if (group) group.open = true;
    // A card can hold a thousand findings: centring it would put its top far above the screen.
    if (target) target.scrollIntoView({block: id.startsWith('f-') ? 'center' : 'start'});
  }
  // Links within the page open the tab that holds their target, even when the hash is already the same, and Back
  // returns to where the link was.
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href^="#"]');
    if (!link) return;
    event.preventDefault();
    if (location.hash !== link.getAttribute('href')) history.pushState(null, '', link.getAttribute('href'));
    // #causes?review=open is a filtered view, read the way a refresh reads it.
    if (link.getAttribute('href').includes('?')) restore(); else reveal(decodeURIComponent(link.getAttribute('href').slice(1)));
  });
  // #causes?module=orders&q=clock: a tab with its filters; any other hash is a tab, a cause or a finding.
  function restore() {
    const [target, params] = location.hash.slice(1).split('?');
    if (!target) return activate(tabs[0].dataset.panel);
    if (target === 'causes') {
      const chosen = new URLSearchParams(params || '');
      Object.entries(filters).forEach(([key, control]) => control.value = chosen.get(key) || (key === 'sort' ? 'order' : ''));
      order(); filter();
    }
    const parts = new URLSearchParams(params || '').get('parts');
    if (target === 'apply' && parts !== null) {
      boxes.forEach(box => box.checked = parts.split(',').includes(box.value));
      const read = new URLSearchParams(params), offers = (select, value) => [...select.options].some(option => option.value === value);
      const kept = new Map((read.get('levels') || '').split(',').map(line => line.split('=')));
      selects.forEach((select, rule) => { select.value = offers(select, kept.get(rule)) ? kept.get(rule) : LEVELS[rule].level; });
      extras.forEach(box => { if (!box.dataset.on) box.checked = (read.get('extras') || '').split(',').includes(box.value); });
      if ($('level-filter')) $('level-filter').value = offers($('level-filter'), read.get('show')) ? read.get('show') : '';
      edits().forEach(([rule]) => { selects.get(rule).closest('details').open = true; });
      choose();
    }
    reveal(decodeURIComponent(target));
  }
  addEventListener('popstate', restore);
  restore();
})();
"""

# The rows at the top of the page, worst first: what goes wrong if a cause is left. Each part of the harness lands in one.
HARM = {"bug": ("Confirmed bugs", "Causes the agent read the code behind and found a bug in. Each card is named by "
                                     "what goes wrong; the rule that found it is inside."),
        "t1": ("Can misbehave at runtime", "Spring and JPA patterns that compile, then can fail, leak or run twice in "
                                           "production. Each is a match, not a confirmed bug: the code may guard it "
                                           "another way."),
        "t2": ("Blocks safe change", "Modules use each other's internals, so changing one breaks another."),
        "t3": ("NullAway can't prove null-safe", "NullAway can't prove these classes never dereference null: a "
                                                "missing @Nullable as often as a real null bug."),
        "t4": ("Tests may miss a bug", "Tests that never run or test something other than what production runs, and "
                                       "code that reads the wall clock or starts threads, which a test can't control."),
        "slow": ("Slow or flaky tests", "Tests that wait, depend on order or start more of Spring than they need: they "
                                        "cost time or fail at random."),
        "t5": ("Shape", "Design and observability rules: harder to change or to watch; not urgent."),
        "t6": ("Comments and suppressed warnings", "Comments to prune, rules written in prose to encode as tests, "
                                                  "and @SuppressWarnings that hide a compiler or checker warning.")}
HARM_OF = {"correctness": "t1", "modules": "t2", "null-safety": "t3", "tests": "t4", "determinism": "t4",
           "design": "t5", "observability": "t5", "comments": "t6"}
PROJECT_ROWS = ("(root)", "(build)")
TEST_GROUPS = {
    "wrong": ("Tests that may not catch a bug", "in tests that may not catch a bug",
              "Tests that never run, or that test something other than what production runs. Fix the test; deleting "
              "one loses the bug it could catch."),
    "slow": ("Slow or flaky tests", "in tests that slow CI or fail at random",
             "A test that sleeps is slow when the wait is long and flaky when it is short: wait for the condition. "
             "Each different test setup starts its own Spring context, so give tests that need the same thing the same "
             "setup, and a test of one layer that layer's annotation."),
    "control": ("Code a test can't control", "in production code a test can't control",
                "Production code that reads the wall clock or starts its own threads, so a test can't fix the time or "
                "wait for the work. Inject a Clock or an executor.")}
SLOW_TEST_RULES = {"testsWaitForWhatTheyNeed", "testsWaitWithADeadline", "whole-application-repository-test",
                   "test-depends-on-order", "springBootTestsShareOneConfiguration", "webTestsLoadOnlyTheWebLayer",
                   "springTestsTakeContainersFromTheContext", "testsLeaveTheContextClean", "springTestsHoldTheContextLock",
                   "integrationTestsCleanUpInsteadOfRollingBack", "testsThatChangeGlobalStateHoldItsLock"}


def test_group(key: str) -> str:
    """Which part of the Tests tab a test-tier rule belongs to."""
    name = key.rsplit(".", 1)[-1]
    if name in SLOW_TEST_RULES:
        return "slow"
    return "control" if "." in key and rule_area(key.split(".")[0], name) == "determinism" else "wrong"


def harm_tier(found: dict) -> str:
    """The harm a finding or a cause lands in. A slow test isn't one that misses bugs, though the same part finds both."""
    tier = HARM_OF[found["area"]]
    return "slow" if tier == "t4" and test_group(rule_key(found)) == "slow" else tier


STARTERS = ["Which of these findings point at a real bug, not style?",
            "What should we apply first, and what should wait?",
            "What can't this assessment see that I should worry about?"]
FRACTIONS = ((0.9, "almost all of them"), (0.6, "most of them"), (0.45, "about half of them"),
             (0.3, "about a third of them"), (0.2, "about a quarter of them"))


def inline(text: str) -> str:
    """Escaped text with `code` spans: all the formatting the agent's conclusions need."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(text))


def measured_html(measured: dict | None) -> str:
    """Where a measured test run spent its time, one row each; without one, how to get it."""
    if not measured:
        return f"<p>{inline('Run the assessment with `--measure-contexts` to see where the time goes.')}</p>"
    if "not_run" in measured:
        return f"<p>Contexts were not measured: {html.escape(measured['not_run'])}.</p>"
    built, containers = measured["cache_misses"], measured.get("containers_started", 0)
    slowest = slowest_starts(measured)
    starts = sorted(context["load_seconds"] for context in measured.get("contexts", []))
    # The first start loads the framework and is made whatever the tests share, so a later one's time is what sharing saves.
    typical = (f" Half of them took {starts[(len(starts) - 1) // 2]:.1f} s or less: one setup fewer saves about that or less, "
               "not the slowest start's time." if len(starts) > 2 else "")
    rows = [("The whole run", measured.get("run_seconds"), "With the compile."),
            ("Starting contexts", measured.get("load_seconds", 0),
             (f"{built} built, reused {measured['hits']:,} times." if built is not None
              else f"{len(measured['contexts'])} starts logged.") + (f" Slowest: {slowest}." if slowest else "") + typical),
            ("Starting containers", measured.get("container_seconds"), f"{containers} started."),
            ("Test methods", measured.get("test_seconds"),
             (f"{measured['tests']:,} tests. " if measured.get("tests") else "")
             + (f"Slowest classes: {slowest_tests(measured)}." if measured.get("slowest_classes") else "")),
            ("The harness's rule tests", measured.get("harness_seconds"), "Part of the test methods' time.")]
    notes = [f"At its fullest, Spring's context cache held {measured['peak_size']} of the {measured['max_size']} it has room "
             "for. Past that it closes the least used one, and builds it again if a test asks." if measured.get("max_size") else "",
             f"{measured.get('failed_part') or 'The build'} failed in this run, so these numbers are a lower bound."
             if measured["status"] == "partial" else "", shortfall(measured)]
    return ('<div class="scroll"><table class="stack"><thead><tr><th>Where the time goes</th><th class="num">Time</th><th></th>'
            "</tr></thead>" + "".join(
                f'<tr><th scope="row">{html.escape(what)}</th><td class="num" data-label="Time">{seconds:.1f} s</td>'
                f"<td>{html.escape(detail)}</td></tr>" for what, seconds, detail in rows if seconds)
            + "</table></div>" + "".join(f"<p>{html.escape(note[0].upper() + note[1:])}</p>" for note in notes if note))


def setups_html(shapes: list[dict]) -> str:
    """Each different test setup, by the classes that use it and what sets it apart. A setting most setups have is said
    once above the table, and in a row only where it is missing: repeated on each, it hides the difference."""
    counts = Counter(setting for shape in shapes for setting in set(shape["settings"]))
    # What a setup starts stays in its row: "without @SpringBootTest" says less than the slice it starts instead.
    shared = [setting for setting, count in counts.most_common()
              if len(shapes) > 2 and count >= 0.75 * len(shapes) and not SPRING_TESTS.match(setting)]

    def code(names: list[str]) -> str:
        return ", ".join(f"<code>{html.escape(name)}</code>" for name in names)

    def row(shape: dict) -> str:
        own = [setting for setting in shape["settings"] if setting not in shared]
        kinds = {label: [setting.split(" ", 1)[1] for setting in own if setting.startswith(f"@{kind} ")]
                 for kind, label in (("MockitoBean", "mocks"), ("MockitoSpyBean", "spies on"))}
        plain = [setting for setting in own if not setting.startswith(("@MockitoBean ", "@MockitoSpyBean "))]
        # What it starts comes first: the whole application, or a slice of it.
        plain.sort(key=lambda setting: not SPRING_TESTS.match(setting))
        parts = [code(plain)] if plain else []
        parts += [f"{label} {code(names)}" for label, names in kinds.items() if names]
        lacks = [setting for setting in shared if setting not in shape["settings"]]
        parts += [f"without {code(lacks)}"] if lacks else []
        names = [Path(name).stem for name in shape["classes"]]
        return (f'<tr><td>{code(names[:5])}{f" and {len(names) - 5} more" if len(names) > 5 else ""}</td>'
                f'<td>{"; ".join(parts) or "nothing more"}</td></tr>')

    def table(some: list[dict]) -> str:
        return ('<div class="scroll"><table class="stack setups"><thead><tr><th>Test classes</th><th>What sets it apart'
                f'</th></tr></thead>{"".join(map(row, some))}</table></div>')

    rest = shapes[10:]
    return ((f"<p>Unless a row says otherwise, every setup has {code(shared)}.</p>" if shared else "") + table(shapes[:10])
            + (f"<details><summary>Show {len(rest)} more setup{'s' if len(rest) != 1 else ''}</summary>{table(rest)}</details>"
               if rest else ""))


def contexts_html(contexts: dict) -> str:
    """The Spring contexts the tests start: on most Spring suites those, not the number of tests, make CI slow, and
    fewer of them loses no test."""
    classes, setups = contexts.get("spring_test_classes", 0), contexts.get("distinct_contexts", 0)
    if not classes:
        return "<p>No test file starts a Spring context.</p>"
    dirties, unlocked = contexts.get("dirties_context", 0), len(contexts.get("without_context_lock", []))
    measured = contexts.get("measured")
    ordered = order_text(contexts.get("random_order")).strip()
    return (f'<h4>Spring contexts the tests start</h4><p><b>{classes} test class{"es" if classes != 1 else ""} '
            f'start{"s" if classes == 1 else ""} Spring with {setups} different setup{"s" if setups != 1 else ""}.</b> '
            "Each different setup starts a context of its own; classes with the same setup share one."
            + (f" <code>@DirtiesContext</code> throws a context away in {dirties} place{'s' if dirties != 1 else ''}."
               if dirties else "") + "</p>"
            + measured_html(measured) + (f"<p>{html.escape(ordered)}</p>" if ordered else "")
            + "<h4>The setups, most shared first</h4>" + setups_html(contexts.get("shapes", []))
            + (f"<p>{unlocked} of the {classes} hold no " + '<code>@ResourceLock(&quot;spring-context&quot;)</code> or '
               "<code>@Isolated</code>. Add it before running tests side by side (<code>--parallel-tests</code>).</p>"
               if unlocked else "")
            + "<details><summary>How this was counted</summary><p>The setups are read from the test classes' annotations and "
              "mocked types, not measured, and Spring may share or split contexts differently. Its cache log, "
              "<code>org.springframework.test.context.cache</code> at DEBUG on a run of all tests, gives the real count."
            + (f" {html.escape(measured['note'])}" if measured and measured.get("note") else "") + "</p></details>")


def excerpt(report: dict, where: str, around: int = 3) -> str:
    """The lines around path:line in the assessed commit, that line marked; nothing when there is no line to show."""
    match = re.fullmatch(r"(.+?):(\d+)", where or "")
    if not match or not report.get("revision") or not source_file(report, match.group(1)):
        return ""
    path, line = match.group(1), int(match.group(2))
    shown = run(["git", "show", f"{report['revision']}:./{path}"], Path(report.get("project_path", ".")))
    lines = shown.stdout.splitlines()
    if shown.returncode or not 1 <= line <= len(lines):
        return ""
    numbers = range(max(line - around, 1), min(line + around, len(lines)) + 1)
    indent = min((len(lines[n - 1]) - len(lines[n - 1].lstrip()) for n in numbers if lines[n - 1].strip()), default=0)
    rows = "".join(f'<li{" class=at" if number == line else ""}><span>{number}</span>'
                   f'{html.escape(lines[number - 1][indent:])}</li>' for number in numbers)
    return (f'<figure class="excerpt"><figcaption class="file"><span>{html.escape(Path(path).name)}</span>'
            f'<span>line {line} at {html.escape(report["commit"])}</span></figcaption><ol>{rows}</ol></figure>')


def plain_limits(warning: str) -> tuple[list[str], list[str], list[str]]:
    """assess_gates's warning as what this run didn't check, what to do before applying the harness, and any other
    note, each in words a developer acts on. Its sentences are the ones assess_gates writes; one it doesn't know stays
    as it is."""
    skipped, todo, other = [], [], []
    for sentence in re.split(r"(?<=\.)\s+(?=[A-Z])", warning.strip()):
        tool = re.match(r"No build wrapper in this commit; audited with the system (\w+)\.", sentence)
        boot = re.match(r"Spring Boot ([\d.]+): assessed without the parts that need Boot 4 \((.*)\), on Spring Modulith",
                        sentence)
        boundaries = re.match(rf"{MODULES_UNCHECKED}(.+)\.", sentence)
        old_java = re.match(r"Assessed without NullAway: (.+?), and it compiles", sentence)
        if tool:
            wrapper = "mvnw" if tool.group(1) == "mvn" else "gradlew"
            todo.append(f"Commit a build wrapper ({wrapper}): the harness builds through it. This run used the "
                        f"{tool.group(1)} installed on this machine instead.")
        elif boot:
            skipped.append(f"The checks that need Spring Boot 4: {boot.group(2)}. This project is on Spring Boot "
                           f"{boot.group(1)}, so their findings are missing here, not zero.")
            todo.append("Upgrade to Spring Boot 4 (the springboot-migration skill does it), then assess again for the "
                        "skipped checks.")
        elif old_java:
            skipped.append(f"NullAway: {old_java.group(1)}, and NullAway compiles only on JDK 21.0.8 or later, so "
                           "null-safety findings are missing here, not zero. Applied, the harness leaves it out too; "
                           "once the build runs on JDK 21.0.8 or later, apply with null-safety ticked.")
        elif boundaries:
            skipped.append(f"Module boundaries: {boundaries.group(1)}, so findings about them are missing here, not zero. If "
                           "the project's packages are modules, assess again with `--modules`.")
        elif not sentence or re.match(r"(Add (mvnw|gradlew)|Migrate to Boot 4) before applying the harness\.|"
                                         r"The harness installs without them too\.", sentence):
            continue
        else:
            other.append(sentence)
    return skipped, todo, other


def flagged_for(finding: dict) -> str:
    """What in a comment made the scan list it, in a sentence a developer can check against the line."""
    said = finding["detail"].split(": ", 1)[-1]
    rule = finding["rule"]
    matched = (WORKAROUND if rule == "workaround-comment" else CONSTRAINT if rule == "constraint-comment"
               else SUPPRESSION if rule == "suppression" else None)
    hit = matched.search(said) if matched else None
    if rule == "suppression":
        hidden = re.findall(r'"([^"]+)"', said)
        return ("Listed because it hides the compiler's " + " and ".join(f"“{name}”" for name in hidden)
                + (" warning" if len(hidden) == 1 else " warnings") + " here: fix the cause, or say why it is safe."
                if hidden else "Listed because it hides a checker's warning here: fix the cause, or say why it is safe.")
    if hit:
        return f"Listed because it says “{hit.group(0)}”."
    return {"stale-comment": "Listed because it names code no source declares any more.",
            "commented-out-code": "Listed because it reads as code, not prose."}.get(rule, "")


def previews(report: dict, findings: list[dict], around: int = 2) -> dict:
    """For each comment finding, why it was listed and the lines around it in the assessed commit; a test signal's
    own lines as they were read. Each file is read once."""
    files: dict[str, list[str]] = {}
    shown = {}
    for finding in findings:
        if finding.get("excerpt"):
            shown[finding["id"]] = {"why": "", "lines": finding["excerpt"].splitlines()[:12]}
            continue
        match = re.match(r"(.+?):(\d+): ", finding["detail"]) if finding["area"] == "comments" else None
        if not match:
            continue
        name, line = match.group(1), int(match.group(2))
        if name not in files:
            read = (run(["git", "show", f"{report['revision']}:./{name}"], Path(report.get("project_path", ".")))
                    if report.get("revision") and source_file(report, name) else None)
            files[name] = read.stdout.splitlines() if read and read.returncode == 0 else []
        lines = files[name]
        start = max(1, line - around)
        shown[finding["id"]] = {"why": flagged_for(finding), "start": start, "at": line,
                                "lines": lines[start - 1:line + around]}
    return shown


def source_file(report: dict, name: str) -> bool:
    """Whether name is a file of the assessed project, relative to it: what the agent read when no finding points at a
    bug it found."""
    if not isinstance(name, str) or not name:
        return False
    root = Path(report.get("project_path", ".")).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        return False
    if report.get("revision"):
        # In the assessed commit, not on disk: a file added or deleted since is not what was assessed.
        relative = path.relative_to(root).as_posix()
        return run(["git", "cat-file", "-e", f"{report['revision']}:./{relative}"], root).returncode == 0
    return path.is_file()


VERDICTS = {"bug": "Bug", "real": "Improvement", "guarded": "Already guarded", "false-positive": "Not a problem here",
            "unknown": "Suspected"}
KIND_LABEL = {"gate": "build rule", "signal": "potential issue"}
ACTION_LABEL = {"fix": "Fix", "encode": "Enforce with a test", "prune": "Remove comments",
                "record": "Record as known"}
# What the Findings tab's review filter and the overview's counts group the verdicts into.
REVIEW = {"bug": "Confirmed bug", "real": "Improvement", "untested": "Guard not proved by a run", "ruled-out": "Ruled out",
          "open": "Awaiting review"}


def review_of(check: dict | None) -> str:
    """A guard is ruled out once a run proved it; until then it is a claim, so it stays apart."""
    check = check or {}
    verdict = check.get("verdict", "unknown")
    if verdict == "guarded":
        return "ruled-out" if check.get("proved") else "untested"
    return {"false-positive": "ruled-out", "unknown": "open"}.get(verdict, verdict)
LARGEST_TO_CHECK = 5
# What a problem the agent found by reading can be: one it ruled out is left out of the file.
FOUND_VERDICTS = ("bug", "real", "unknown")


def only_a_file(report: dict, conclusions: dict) -> list[str]:
    """The first items that name a file and nothing else: the page can't count one as a bug or give it an id."""
    ids = ({item["id"] for item in report["work_items"]} | {entry["id"] for entry in causes(report["findings"])}
           | {finding["id"] for finding in report["findings"]} | {entry["id"] for entry in conclusions.get("found", [])})
    return [entry["item"] for entry in conclusions.get("first", []) if entry["item"] not in ids]


def found_problems(report: dict, data: dict, checked: list, cause_ids: set[str]) -> tuple[set[str], list[str]]:
    """The ids of the problems the agent found by reading, which no rule points at, and what is wrong with them."""
    found = data.get("found", [])
    if not isinstance(found, list):
        return set(), ["found: a list of {id, title, verdict, why, where}"]
    verdicts = {entry.get("id"): entry.get("verdict") for entry in checked if isinstance(entry, dict)}
    ids, linked, problems = set(), set(), []
    for number, entry in enumerate(found, 1):
        if not isinstance(entry, dict):
            problems.append(f"found {number}: must be an object")
            continue
        problems += [f"found {number}: unknown field {key}" for key in
                     sorted(set(entry) - {"id", "title", "verdict", "why", "where", "proved", "verify", "cause"})]
        name = str(entry.get("id", ""))
        if not re.fullmatch(r"D-[A-Za-z0-9-]+", name):
            problems.append(f"found {number}: id is D- and a name you keep for this problem, such as D-1")
        elif name in ids:
            problems.append(f"found {number}: id {name} is used twice")
        ids.add(name)
        problems += [f"found {number}: {field} is required" for field in ("title", "why")
                     if not (isinstance(entry.get(field), str) and entry[field].strip())]
        problems += [f"found {number}: {field}, when given, is text" for field in ("proved", "verify")
                     if field in entry and not (isinstance(entry[field], str) and entry[field].strip())]
        if entry.get("verdict") not in FOUND_VERDICTS:
            problems.append(f"found {number}: verdict must be one of {', '.join(FOUND_VERDICTS)}")
        if not source_file(report, re.sub(r":\d+$", "", str(entry.get("where", "")))):
            problems.append(f"found {number}: where must be a file of the project, path:line, that shows the problem")
        if "cause" in entry:
            cause = entry["cause"]
            if cause not in cause_ids:
                problems.append(f"found {number}: cause {cause} is not a cause of this report")
            elif cause in linked:
                problems.append(f"found {number}: cause {cause} is already another entry's")
            elif verdicts.get(cause) != entry.get("verdict"):
                problems.append(f"found {number}: cause {cause} is the same problem, so its checked verdict must match")
            else:
                linked.add(cause)
    return ids, problems


def must_check(report: dict) -> list[str]:
    """The causes the agent reads the code behind before the page is drawn: every one that can misbehave at runtime,
    and the largest. A rule match is not a bug, and these are the ones a reader acts on first."""
    grouped = causes(report["findings"])
    wanted = [entry["id"] for entry in grouped if HARM_OF[entry["area"]] == "t1"]
    # By size alone: the cards put gates before signals, and a 100-finding signal cause is still among the largest.
    later = settled_later(report)
    largest = sorted((entry for entry in grouped if not later(entry)), key=lambda entry: -entry["count"])[:LARGEST_TO_CHECK]
    return wanted + [entry["id"] for entry in largest if entry["id"] not in wanted]


def read_conclusions(folder: Path, report: dict) -> tuple[dict, list[str]]:
    """The agent's conclusions.json beside the report, and what is wrong with it. Evidence must name a work item, a
    finding or a rule of this report, or a file of the project, so a claim on the page always leads back to something
    a reader can check."""
    path = folder / "conclusions.json"
    if not path.exists():
        return {}, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        return {}, [f"conclusions.json is not JSON: {error}"]
    if not isinstance(data, dict):
        return {}, ["conclusions.json must be an object"]
    items = {item["id"] for item in report["work_items"]} | {entry["id"] for entry in causes(report["findings"])}
    known = items | {f["id"] for f in report["findings"]} | {f["rule"] for f in report["findings"]}
    problems = [f"unknown field {key}" for key in sorted(set(data) - {"author", "verdict", "conclusions", "first",
                                                                       "questions", "checked", "commit", "found", "setup"})]
    checked = data.get("checked", [])
    if not isinstance(checked, list):
        problems.append("checked: a list of {id, verdict, why, where}")
        checked = []
    cause_ids = {entry["id"] for entry in causes(report["findings"])}
    for number, entry in enumerate(checked, 1):
        if not isinstance(entry, dict):
            problems.append(f"checked {number}: must be an object")
            continue
        problems += [f"checked {number}: unknown field {key}" for key in sorted(set(entry) - {"id", "verdict", "why",
                                                                                               "where", "proved",
                                                                                               "verify"})]
        if entry.get("id") not in cause_ids:
            problems.append(f"checked {number}: id {entry.get('id')} is not a cause of this report")
        if entry.get("verdict") not in VERDICTS:
            problems.append(f"checked {number}: verdict must be one of {', '.join(VERDICTS)}")
        if not str(entry.get("why", "")).strip():
            problems.append(f"checked {number}: why is required: what in the code settles it")
        where = re.sub(r":\d+$", "", str(entry.get("where", "")))
        if entry.get("verdict") != "unknown" and not source_file(report, where):
            problems.append(f"checked {number}: where must be a file of the project, path:line, that shows the verdict")
        if "proved" in entry and not (isinstance(entry["proved"], str) and entry["proved"].strip()):
            problems.append(f"checked {number}: proved is the command you ran and what it printed")
        if "verify" in entry and not (isinstance(entry["verify"], str) and entry["verify"].strip()):
            problems.append(f"checked {number}: verify is how to tell that a fix worked")
    found_ids, wrong = found_problems(report, data, checked, cause_ids)
    problems += wrong
    known |= found_ids
    done = {entry.get("id") for entry in checked if isinstance(entry, dict)}
    problems += [f"checked: no verdict for {name}; every runtime cause and the {LARGEST_TO_CHECK} largest need one "
                 "(unknown is a verdict)" for name in must_check(report) if name not in done]
    if not str(data.get("verdict", "")).strip():
        problems.append("verdict: say in one or two sentences what this codebase needs")
    conclusions = data.get("conclusions", [])
    if not isinstance(conclusions, list) or len(conclusions) > 3:
        problems.append("conclusions: a list of at most three")
        conclusions = []
    for number, entry in enumerate(conclusions, 1):
        if not isinstance(entry, dict):
            problems.append(f"conclusion {number}: must be an object")
            continue
        problems += [f"conclusion {number}: {field} is required" for field in ("title", "seen", "why", "evidence")
                     if not entry.get(field)]
        problems += [f"conclusion {number}: unknown field {key}" for key in
                     sorted(set(entry) - {"title", "seen", "why", "unknown", "check", "evidence"})]
        problems += [f"conclusion {number}: evidence {name} is neither in report.json nor a file of the project"
                     for name in entry.get("evidence", []) if name not in known and not source_file(report, name)]
    first = data.get("first", [])
    if not isinstance(first, list) or len(first) > 5:
        problems.append("first: a list of at most five")
        first = []
    findings = {f["id"] for f in report["findings"]}
    for number, entry in enumerate(first, 1):
        if not isinstance(entry, dict):
            problems.append(f"first {number}: must be an object {{item, why, title}}")
            continue
        item = entry.get("item")
        if item not in items | findings | found_ids and not source_file(report, re.sub(r":\d+$", "", str(item))):
            problems.append(f"first {number}: item {item} is not a cause, a work item, a finding id, a found id or a "
                            "file of the project")
        if not str(entry.get("why", "")).strip():
            problems.append(f"first {number}: why is required: why this goes first")
        problems += [f"first {number}: unknown field {key}" for key in sorted(set(entry) - {"item", "why", "title"})]
        if "title" in entry and not (isinstance(entry["title"], str) and entry["title"].strip()):
            problems.append(f"first {number}: title, when given, is the action in a few words")
    ranked = [entry.get("item") for entry in first if isinstance(entry, dict)]
    problems += [f"first: {entry['id']} and {entry['cause']} are the same problem; keep one"
                 for entry in ([] if wrong else data.get("found", []))
                 if entry.get("cause") in ranked and entry["id"] in ranked]
    questions = data.get("questions", [])
    if not isinstance(questions, list) or len(questions) > 3 or not all(isinstance(q, str) for q in questions):
        problems.append("questions: at most three strings")
    return data, problems + (setup_problems(report, data["setup"]) if "setup" in data else [])


SETUP_WHEN = {"now": "Install now", "later": "Later", "no": "Leave out", "ask": "Ask the team"}


def parts_not_checked(report: dict) -> set[str]:
    """The parts this run can't say anything about."""
    return (set(INSTALLABLE) if report["build_note"] else set()) | {part for part, missing in (
        ("observability", on_boot3(report)), ("null-safety", without_nullaway(report)),
        ("modules", without_modules(report))) if missing}


def on_boot3(report: dict) -> bool:
    return bool(re.match(r"[0-3]\.", report.get("boot_version", "")))


def setup_problems(report: dict, setup: object) -> list[str]:
    """What the report contradicts in the agent's recommended setup. Which parts, in what order and why is the agent's
    to judge."""
    def said(entry: object, *fields: str) -> bool:
        return isinstance(entry, dict) and all(isinstance(entry.get(field), str) and entry[field].strip() for field in fields)

    parts, steps = (setup.get("parts"), setup.get("steps")) if isinstance(setup, dict) else (None, None)
    extras = {flag.removeprefix("--") for flag, *_ in EXTRAS}
    if not (isinstance(parts, dict) and set(INSTALLABLE) <= set(parts) <= {*INSTALLABLE, *extras}
            and all(said(entry, "why", "when") and entry["when"] in SETUP_WHEN for entry in parts.values())
            and isinstance(steps, list) and 1 <= len(steps) <= 4
            and all(said(step, "title", "change", "done") and ("next" not in step or said(step, "next")) for step in steps)):
        return [f"setup: write parts, with when ({', '.join(SETUP_WHEN)}) and why for each of {', '.join(INSTALLABLE)}, "
                f"and for {', '.join(sorted(extras))} if you like; and one to four steps, each with title, change, done "
                "and, if something must be true before the next one, next"]
    if report.get("harnessed"):
        return ["setup: the harness is installed already, and this is for a first install; leave it out"]
    now = [part for part in parts if parts[part]["when"] == "now"]
    return [f"setup: {part} now: the harness needs Spring Boot 4" for part in now if on_boot3(report)] or [
        f"setup: {part} now: this run didn't check it, so nothing shows what it would find" for part in now
        if part in parts_not_checked(report)] + [
        f"setup: {part} now: it needs {'tests' if part == 'parallel-tests' else 'a part'} installed now" for part in now
        if part in extras and not ({"tests"} if part == "parallel-tests" else set(INSTALLABLE)) & set(now)]


def violations(count: int) -> str:
    return "violation is" if count == 1 else f"{count} violations are"


def fails_until_fixed(finding: dict) -> bool:
    """A finding the record can't hold, so the build fails on it after applying until it is fixed."""
    return finding["rule"].partition(".")[2] in NEVER_RECORDED or finding["rule"].startswith("ErrorProne.")


def installed_whatever_is_chosen(finding: dict) -> bool:
    """ConfigurationKeysTests, BuildSetupTests' build rules and Error Prone go in under any --areas."""
    test_class, _, rule = finding["rule"].partition(".")
    return test_class == "ErrorProne" or always_installed(test_class, rule)


def without_modules(report: dict) -> bool:
    return MODULES_UNCHECKED in report.get("build_warning", "")


def without_nullaway(report: dict) -> bool:
    """Whether the run left NullAway out, for a project on a Java older than Error Prone compiles on."""
    return "Assessed without NullAway:" in report.get("build_warning", "")


def effect(area: str, found: int, rules: int, assessed: bool = True, fix: int = 0, built: bool = True) -> str:
    """What applying one part of the harness does to the project, in the reader's words."""
    if not assessed:
        return ("Not assessed: this part needs Spring Boot 4, so nothing is recorded for it yet."
                if area == "observability" else
                "Not assessed: NullAway compiles only on JDK 21.0.8 or later, which this build doesn't run on. Left "
                "unticked; tick it only once the build runs on JDK 21.0.8 or later."
                if area == "null-safety" and built else
                "Not assessed: nothing in the project declares modules, or the check was left out. Tick it only if the "
                "project's packages are modules, not layers."
                if area == "modules" and built else "Not assessed: the build didn't run.")
    if area == "modules":
        return (f"Adds a test of the module boundaries (ModuleBoundariesTests) and Spring Modulith's test starter. "
                f"Today's {violations(found)} saved as a baseline, so only a new one fails the build (the baseline is "
                "modulith_store). Left out, tests that use @ApplicationModuleTest need the starter in the project's "
                "own build file.")
    if area == "null-safety":
        return (f"Adds NullAway to the compile, so new code is null-checked. In the {found} classes it rejects today, "
                "the failing methods are left out of the check (marked @NullUnmarked) until someone clears them, and "
                "code added inside them isn't checked either. Left out, NullAway checks only packages you mark "
                "@NullMarked.")
    if area == "comments":
        return "Nothing to install: these are heuristics. Hand them to fix-audit to prune or encode."
    recorded = found - fix
    today = (f"Today's {violations(recorded)} saved as a baseline, and new ones are reported; under some rules "
             "a new one fails the build (the baseline is archunit_store and harness_store)." if recorded
             else "Nothing breaks them today; new violations are reported, and under some rules fail the build." if not fix else "")
    must = (f" {fix} {'finding' if fix == 1 else 'findings'} can't be saved in the baseline, so the build fails "
            f"until {'it is' if fix == 1 else 'they are'} fixed." if fix else "")
    return (f"Adds {rules} rules. {today}".rstrip() + must
            +(" Also adds the observability pack: dependencies, safe defaults, a local Grafana stack."
               if area == "observability" else ""))


def headline(report: dict, catalog: dict) -> tuple[str, str]:
    """One claim for the top of the page, and the line under it with what the claim rests on."""
    gates = [finding for finding in report["findings"] if finding["kind"] == "gate"]
    if not gates:
        title = ("Couldn't check the build's rules, so this shows code signals only" if report["build_note"]
                 else "Nothing breaks the harness's rules today")
        return title, f"{len(report['findings'])} comment signals across {len(report['modules'])} modules."
    module, count = Counter(finding["module"] for finding in gates).most_common(1)[0]
    share = next((words for floor, words in FRACTIONS if count / len(gates) >= floor), f"{count} of them")
    share = "all of them" if count == len(gates) else share
    rules = Counter(rule_key(finding) for finding in gates).most_common(3)
    largest = "; ".join(f"{catalog.get(key, {}).get('title', key).rstrip('.')} ({count})" for key, count in rules)
    claim = (f"1 rule violation today, in {module}" if len(gates) == 1
             else f"{len(gates)} rule violations today, {share} in {module}")
    if report["build_note"]:
        claim = f"Couldn't check every rule: at least {claim}"
    return claim, f"Largest: {largest}."


def render(report: dict, conclusions: dict | None = None) -> str:
    """A page that needs nothing from the network, read top down: what is wrong and what to do first (the claim, the
    agent's conclusions and first steps), the causes, one card each, filtered by module, part, action or a search and
    sorted, with their findings drawn on demand, the module grid that sets the module filter, the parts of the harness
    to apply, and what the assessment read."""
    conclusions = conclusions or {}
    rows = report["modules"]
    built = not report["build_note"]
    unchecked = "Couldn't check the build's rules, so their findings are missing here, not zero."
    gates = [finding for finding in report["findings"] if finding["kind"] == "gate"]
    catalog = rule_catalog()
    rule_counts = Counter(entry["area"] for key, entry in catalog.items() if key not in FIXED_RULES)
    items = {item["id"]: item for item in report["work_items"]}
    checks = {entry["id"]: entry for entry in conclusions.get("checked", [])}
    found = {entry["id"]: entry for entry in conclusions.get("found", [])}

    def harm_of(entry: dict) -> str:
        """A cause's row: Confirmed bugs once the agent found one behind it, else its rule's area."""
        return "bug" if checks.get(entry["id"], {}).get("verdict") == "bug" else harm_tier(entry)

    # Worst harm first, and largest first within it: the order of the cards and of the first steps.
    grouped = sorted(causes(report["findings"]), key=lambda entry: list(HARM).index(harm_of(entry)))
    cause_by_id = {entry["id"]: entry for entry in grouped}
    home = {name: entry["id"] for entry in grouped for name in entry["findings"]}

    def card_of(name: str) -> str:
        """The cause card a work item, a finding or a rule is shown in: a work item's largest cause, a rule's largest."""
        if name in items:
            return Counter(home[finding] for finding in items[name]["findings"]).most_common(1)[0][0]
        return home.get(name) or next(entry["id"] for entry in grouped
                                      if name in (entry["rule"], rule_key(entry)))

    def title(finding: dict) -> str:
        """What is wrong: a signal's title already says, a gate rule's title is the rule, so it is named as broken."""
        rule = catalog.get(rule_key(finding), {})
        return rule.get("problem") or rule.get("title", finding["rule"])

    def cause_title(entry: dict) -> str:
        """A confirmed bug is named by what goes wrong, the first sentence of the agent's check; others by the rule."""
        if harm_of(entry) != "bug":
            return title(entry)
        sentence = re.split(r"(?<=[.!?])\s", checks[entry["id"]]["why"].strip(), maxsplit=1)[0]
        return clip(sentence.replace("`", "").rstrip("."), 140)

    def cause_label(entry: dict) -> str:
        """The rule and what one change fixes; a confirmed bug's sentence already says what is wrong, so it stands alone."""
        return cause_title(entry) if harm_of(entry) == "bug" else f'{title(entry)}: {entry["cause"]}'

    def spread_of(entry: dict) -> str:
        count, modules = len(entry["modules"]), list(entry["modules"])
        return (", ".join(modules) if count <= 3 else
                f'{", ".join(modules[:3])} and {count - 3} more modules')

    def verdict_key(check: dict) -> str:
        return "untested" if check["verdict"] == "guarded" and not check.get("proved") else check["verdict"]

    def verdict_tag(check: dict | None) -> str:
        if not check:
            return ""
        key = verdict_key(check)
        label = REVIEW["untested"] if key == "untested" else VERDICTS[check["verdict"]]
        sure = {True: "Proven", False: "Confirmed"}[bool(check.get("proved"))] if key == "bug" else ""
        return (f'<span class="verdict-tag v-{key}">{label}</span>'
                + (f' <span class="verdict-tag v-sure">{sure}</span>' if sure else ""))

    def short_path(where: str) -> str:
        """The last three parts of a path, the whole of it in the tooltip: the file name is what a reader looks for."""
        parts = where.split("/")
        if len(parts) <= 3:
            return f"<code>{html.escape(where)}</code>"
        return f'<code title="{html.escape(where)}">…/{html.escape("/".join(parts[-3:]))}</code>'

    def checked_notes(check: dict | None) -> str:
        """What the agent read, and what a run proved; a guard nobody ran says so."""
        if not check:
            return ""
        where = f' {short_path(check["where"])}' if check.get("where") else ""
        notes = f'<p class="checked"><b>Checked:</b> {inline(check["why"])}{where}</p>'
        if check.get("verify"):
            notes += f'<p class="checked"><b>To verify a fix:</b> {inline(check["verify"])}</p>'
        if check.get("proved"):
            return notes + f'<p class="checked"><b>Proved:</b> {inline(check["proved"])}</p>'
        if check["verdict"] == "guarded":
            return notes + '<p class="checked">No test run shows this guard holds yet.</p>'
        return notes

    def start_with(module: str) -> dict | None:
        """The cause to fix first in a module: a confirmed bug, else an improvement, else its largest unchecked cause;
        never one the agent dismissed."""
        tier = {"bug": 0, "real": 1}
        candidates = [entry for entry in grouped if entry["modules"].get(module)
                      and checks.get(entry["id"], {}).get("verdict") not in ("false-positive", "guarded")]
        return min(candidates, default=None,
                   key=lambda entry: (tier.get(checks.get(entry["id"], {}).get("verdict"), 2), -entry["modules"][module]))

    def evidence_link(name: str) -> str:
        if name in found:
            return f'<a href="#{name}">{inline(found[name]["title"])}</a>'
        if name in cause_by_id:
            entry = cause_by_id[name]
            return f'<a href="#{name}">{html.escape(cause_label(entry))} ({entry["count"]})</a>'
        if name in items:
            return (f'<a href="#{card_of(name)}">{html.escape(title(items[name]))} in '
                    f'{html.escape(items[name]["module"])}</a>')
        finding = next((f for f in report["findings"] if f["id"] == name), None)
        if finding:
            return f'<a href="#f-{name}">{html.escape(clip(shorten(finding["detail"]), 80))}</a>'
        sample = next((f for f in report["findings"] if f["rule"] == name), None)
        if sample:
            return f'<a href="#{card_of(name)}">{html.escape(title(sample))}</a>'
        return f"<code>{html.escape(name)}</code>"

    claim, deck = headline(report, catalog)
    title_html, verdict = html.escape(claim), conclusions.get("verdict", "")
    if verdict:
        # The agent's verdict leads; the counted claim, which can't weigh one finding against another, moves under it.
        lead = re.match(r"(.+?[.!?])(?:\s+(.*))?$", verdict.strip(), re.S)
        title_html, verdict = (inline(lead.group(1)), lead.group(2) or "") if lead else (inline(verdict), "")
        # The status line carries the counts the claim gave, so the header keeps only the agent's words.
        deck = ""
    def rests_on(entry: dict) -> set[str]:
        """The causes and found problems a conclusion's evidence names; a file supports a claim without being one."""
        named = set()
        for name in entry["evidence"]:
            if name in found:
                named.add(found[name].get("cause", name))
            elif name in cause_by_id:
                named.add(name)
            elif name in items:
                named.update(home[finding] for finding in items[name]["findings"])
            elif name in home:
                named.add(home[name])
            else:
                named.update(cause["id"] for cause in grouped if cause["rule"] == name)
        return named

    # A conclusion about one problem is drawn in that problem's Fix first card, so the tab says it once.
    inside: dict[str, list[str]] = defaultdict(list)
    ranked = {found[name].get("cause", name) if name in found else name if name in cause_by_id else
              card_of(name) if name in items or name in home else None
              for name in (entry["item"] for entry in conclusions.get("first", []))}
    ranked = {name for name in ranked if name and review_of(checks.get(name)) != "ruled-out"}
    if conclusions:
        blocks, drawn = [], 0
        for entry in conclusions.get("conclusions", []):
            # Collapsed: the titles read as a list, and each opens on what was seen and why it matters.
            fields = [("Seen", inline(entry["seen"])), ("Why it matters", inline(entry["why"]))]
            if entry.get("unknown"):
                fields.append(("Not known", inline(entry["unknown"])))
            if entry.get("check"):
                check_id = f"check-{drawn}"
                fields.append(("To check", f'<span class="check"><code id="{check_id}">{html.escape(entry["check"])}'
                                           f'</code><button type="button" data-copy="{check_id}">Copy</button></span>'))
            drawn += 1
            about_one = rests_on(entry)
            (inside[min(about_one)] if len(about_one) == 1 and about_one <= ranked else blocks).append(
                f'<details class="conclusion"><summary>{inline(entry["title"])}</summary><dl>'
                + "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in fields)
                + '</dl><p class="evidence">Evidence: ' + ", ".join(evidence_link(name) for name in entry["evidence"])
                + "</p></details>")
        concluded = ((f'<p class="verdict">{inline(verdict)}</p>' if verdict else "") + "".join(blocks)
                     + f'<p class="byline">Written by {html.escape(conclusions.get("author", "the agent"))} after '
                       'reading this report and the code. Each conclusion links the findings or files it rests on.</p>')
    else:
        blocks, concluded = [], ""

    by_id = {f["id"]: f for f in report["findings"]}

    def step(name: str, named: str = "") -> tuple[str, str, str | None, str]:
        """A first step's link, what it is, the cause card it opens, and where it lives."""
        if name in cause_by_id:
            entry = cause_by_id[name]
            where = (html.escape(spread_of(entry)) if harm_of(entry) == "bug" else
                     f'{len(entry["modules"])} {"module" if len(entry["modules"]) == 1 else "modules"}')
            return (f'<a class="what" href="#{name}">{inline(named) if named else html.escape(cause_label(entry))}</a>',
                    f'{entry["count"]} {"finding" if entry["count"] == 1 else "findings"} in {where}', name,
                    checks.get(name, {}).get("where", ""))
        if name in items:
            item, card_id = items[name], card_of(name)
            return (f'<a class="what" href="#{card_id}">{inline(named) if named else html.escape(title(item))}</a>',
                    f'{item["action"]} in {html.escape(item["module"])}, {item["count"]} '
                    f'{"finding" if item["count"] == 1 else "findings"}', card_id,
                    checks.get(card_id, {}).get("where", ""))
        if name in by_id:
            finding = by_id[name]
            return (f'<a class="what" href="#f-{name}">'
                    f'{inline(named) if named else html.escape(clip(shorten(finding["detail"]), 100))}</a>',
                    f'{html.escape(title(finding))} in {html.escape(finding["module"])}', home[name],
                    checks.get(home[name], {}).get("where", ""))
        if name in found:
            cause = found[name].get("cause")
            return (inline(named or found[name]["title"]),
                    "Found during code review" + (f', and by the rule behind <a href="#{cause}">{cause}</a>' if cause
                                                  else ""), name, found[name]["where"])
        return (inline(named) if named else f'<code class="what">{html.escape(name)}</code>',
                "Found during code review", None, name)

    report_path = report.get("report_path", "report.json")

    def fix_command(card_id: str, slot: str) -> str:
        """The command that hands one cause to an agent, shown and copied where it is read."""
        parts = re.split(r"[\\/]", report_path)
        shown = "…/" + "/".join(parts[-2:]) if len(parts) > 2 else report_path
        return (f'<div class="cmd"><code id="fix-{slot}" data-full="{html.escape(f"{FIX_AUDIT} {report_path} {card_id}")}">'
                f'{FIX_AUDIT} {html.escape(shown)} {card_id}</code>'
                f'<button class="primary" type="button" data-copy="fix-{slot}">Copy</button></div>')

    def prompt_command(entry: dict, slot: str) -> str:
        """What hands a found problem to an agent: /fix-audit takes only the report's ids, so this says it in words."""
        suspected = entry["verdict"] == "unknown"
        lines = [("Investigate this suspected problem; change no code." if suspected else "Fix this problem."), "",
                 f"Problem: {entry['title']}", f"Where: {entry['where']} (at commit {report['commit']})",
                 f"What the review found: {entry['why']}"]
        if entry.get("proved"):
            lines.append(f"Already shown by a run: {entry['proved']}")
        if entry.get("verify"):
            lines.append(f"How to verify: {entry['verify']}")
        lines += ["", ("Look for a safeguard that already prevents it and cite its file and line. If there is none, "
                       "reproduce the failure with a test. Report the command, what it printed and what you could not "
                       "check." if suspected else
                       "Check that the code still matches this. Write a test that fails because of the problem, make "
                       "the smallest change that fixes it, and run the test and the build. Report the commands and "
                       "what they printed.")]
        kind = "investigation" if suspected else "fix"
        return (f'<div class="cmd"><code id="fix-{slot}" data-full="{html.escape(chr(10).join(lines))}">'
                f'{"Investigate" if suspected else "Fix"} {entry["id"]}: {html.escape(clip(entry["title"], 70))}</code>'
                f'<button class="primary" type="button" data-copy="fix-{slot}">Copy {kind} prompt</button></div>')

    def fix_card(number: int, name: str, why: str, named: str) -> str:
        """One thing to fix: what, why, what the agent checked or proved, the command, and the code it points at."""
        what, how, card_id, where = step(name, named)
        check = found.get(name) or checks.get(card_id or "")
        command = prompt_command(check, str(number)) if name in found else fix_command(card_id or "", str(number))
        concluded_here = "".join(inside.pop(found.get(name, {}).get("cause", card_id), []))
        anchor = f' id="{name}"' if name in found else ""
        tag = verdict_tag(check)
        heading = re.sub(r'^<(a|code) class="what"', r'<\1', what)
        asked = about(card_id, f"Fix {number}: {named or card_id}", named or card_id) if card_id else ""
        notes = checked_notes(check)
        code = excerpt(report, where)
        return (f'<div class="lead-card{"" if code else " solo"}"{anchor} {asked}><div class="lead-text" id="fix-card-{number}"><p class="kicker">Fix {number}'
                f'{" " + tag if tag else ""}<span class="meta">{how}</span>'
                + (f'<code class="cid">{card_id}</code>' if card_id else "") + f'</p><h2>{heading}</h2>'
                + (f'<p>{inline(why)}</p>' if why else "") + (f'<div class="callout">{notes}</div>' if notes else "")
                + concluded_here + (f'<div class="act-row">{command}{agent_acts(("explain", "prove"))}</div>'
                   if card_id else "") + f'</div>{code}</div>')

    chosen = [(entry["item"], entry["why"], entry.get("title", "")) for entry in conclusions.get("first", [])]
    picked_by = ("Picked by the agent, most important first." if "first" in conclusions
                 else "Worst harm first, until the agent ranks them.")
    paste = (' Copy a command or prompt and paste it into Claude Code, or Codex with <code>$fix-audit</code>; the '
             '<code>fix-audit</code> skill comes with this plugin.')
    def ruled_out(card_id: str | None) -> bool:
        """A proven guard or a false positive: nothing to fix, so it is never offered as a fix."""
        return review_of(checks.get(card_id or "")) == "ruled-out"

    if "first" not in conclusions:
        linked = {entry.get("cause") for entry in found.values()}
        chosen = ([(name, "", "") for name in sorted(found, key=lambda name: FOUND_VERDICTS.index(found[name]["verdict"]))]
                  + [(entry["id"], "", "") for entry in grouped
                     if not ruled_out(entry["id"]) and entry["id"] not in linked])[:3]
    chosen = [pick for pick in chosen if not ruled_out(step(pick[0], pick[2])[2])]
    checked_count = sum(1 for entry in grouped if entry["id"] in checks)
    still_open = len(grouped) - checked_count
    ruled = sum(1 for entry in grouped if ruled_out(entry["id"]))
    # A found problem and the cause it names are one.
    confirmed = len({entry.get("cause", name) for name, entry in [*checks.items(), *found.items()]
                     if entry["verdict"] in ("bug", "real")})
    settled = [f"{count} {what}" for count, what in ((confirmed, "confirmed below"), (ruled, "ruled out")) if count]
    if still_open:
        settled.append(f'<a href="#causes?review=open">{still_open} not checked yet</a>')
    fixes = ("".join(fix_card(number, *pick) for number, pick in enumerate(chosen, 1))
             or (f'<p class="lead">{"No findings." if built else unchecked}</p>' if not settled else
                 f'<p class="lead">No fixes recommended: {", ".join(settled)}.'
                 + (' <a href="#causes?review=ruled-out">See the evidence</a>.' if ruled else "") + '</p>'))

    def checked_item(entry: dict) -> str:
        """A checked cause in the agent's words; the rule that found it is the small print."""
        check, name = checks[entry["id"]], entry["id"]
        said = re.split(r"(?<=[.!?])\s", check["why"].strip(), maxsplit=1)[0]
        found = f'{entry["count"]} {"finding" if entry["count"] == 1 else "findings"}'
        return (f'<details class="checked-item" id="chk-{name}" {about(name, cause_label(entry), cause_title(entry))}>'
                f'<summary><b>{inline(said)}</b><span class="how">{html.escape(title(entry))} · {found} in '
                f'{html.escape(spread_of(entry))}</span></summary><div class="callout">{checked_notes(check)}</div>'
                f'<div class="act-row">'
                + (fix_command(name, "c-" + name) if check["verdict"] in ("bug", "real", "unknown") else "")
                + f'<a href="#{name}">See the {found}</a>{agent_acts(("explain", "prove"))}</div></details>')

    def found_item(entry: dict) -> str:
        """A problem the agent found by reading that isn't among the first to fix."""
        name = entry["id"]
        return (f'<details class="checked-item" id="{name}" {about(name, entry["title"], entry["title"])}>'
                f'<summary><b>{inline(entry["title"])}</b><span class="how">{step(name)[1]}</span></summary>'
                f'<div class="callout">{checked_notes(entry)}</div><div class="act-row">{prompt_command(entry, name)}'
                f'{agent_acts(("explain", "prove"))}</div></details>')

    verdict_groups = [(key, label) for key, label in (
        ("bug", "Bugs"), ("real", "Worth fixing"), ("untested", "Guards awaiting proof"),
        ("guarded", "Proven guards"), ("false-positive", "Not a problem here"), ("unknown", "Needs a closer look"))]
    checked_by = {key: [entry for entry in grouped if entry["id"] in checks and verdict_key(checks[entry["id"]]) == key]
                  for key, _ in verdict_groups}
    # A found problem and the cause it names are one, drawn as the found one; what Fix first shows is only pointed at.
    fix_of = {}
    for number, (name, _, _) in enumerate(chosen, 1):
        shown = found[name].get("cause", name) if name in found else step(name)[2]
        fix_of.setdefault(shown, number)
    same = {entry["cause"] for entry in found.values() if entry.get("cause")}

    def group_html(key: str, label: str) -> str:
        members = ([(entry.get("cause", entry["id"]), found_item(entry)) for entry in found.values()
                    if entry["verdict"] == key]
                   + [(entry["id"], checked_item(entry)) for entry in checked_by[key] if entry["id"] not in same])
        if not members:
            return ""
        above = ", ".join(f'<a href="#fix-card-{number}">Fix {number}</a>'
                          for number in sorted(fix_of[name] for name, _ in members if name in fix_of))
        return (f'<h3 class="group" id="checked-{key}">{label} <span class="c">{len(members)}</span></h3>'
                + (f'<p class="small">Shown above: {above}.</p>' if above else "")
                + "".join(body for name, body in members if name not in fix_of))

    checked_html = "".join(group_html(key, label) for key, label in verdict_groups)

    classes = report.get("main_classes", 0)
    rejected = sum(1 for finding in gates if finding["area"] == "null-safety")
    code_rows = code_modules(report)
    clean_modules = sum(1 for row in code_rows if not row["gate_findings"])
    archunit = [key for key in catalog if key not in FIXED_RULES]
    broken = {rule_key(finding) for finding in gates} & set(archunit)
    bars = [("Modules with no rule violations", clean_modules, len(code_rows)),
            ("ArchUnit rules nothing breaks", len(archunit) - len(broken), len(archunit))]
    if classes and not without_nullaway(report):
        bars.append(("Classes NullAway accepts", classes - rejected, classes))
    # A build that didn't run found nothing; "7 of 7" there would read as a clean pass.
    bar_html = "".join(
        f'<div class="bar"><span>{label}</span><b>{good} of {total}</b>'
        f'<span class="track"><span class="fill" style="width:{100 * good / max(total, 1):.1f}%"></span></span></div>'
        if built else f'<div class="bar"><span>{label}</span><b>not run</b><span class="track"></span></div>'
        for label, good, total in bars)
    read = (f'<dl><dt>Code</dt><dd>Commit <code>{html.escape(report["commit"])}</code> under '
            f'<code>{html.escape(report["base_package"])}</code>: {classes} main classes in {len(code_rows)} modules. '
            'Uncommitted changes are not included.</dd>'
            '<dt>Gates</dt><dd>'
            + ("The harness applied in a temporary clone, and <code>baseline.py</code> recorded what fails: "
               f"{len(archunit)} ArchUnit rules, Spring Modulith's boundary checks and NullAway."
               if built else html.escape(report["build_note"].partition("\n")[0]))
            + '</dd><dt>Signals</dt><dd>Comments, suppressions and Spring test contexts, '
              f'read from the files; commits from the last {report["days"]} days.</dd>'
            + '</dl>')

    skipped = parts_not_checked(report)
    setup = conclusions.get("setup", {"parts": {}, "steps": []})

    def setup_advice(part: str) -> str:
        chosen = setup["parts"].get(part)
        return (f'<span class="advice"><b class="when {chosen["when"]}">{SETUP_WHEN[chosen["when"]]}</b> '
                f'{inline(chosen["why"])}</span>' if chosen else "")
    dual_build = report.get("dual_build", False)
    area_data, area_rows, unassessed = {}, [], []
    def shown_under(area: str) -> str:
        """The harm groups this part's causes are drawn in, with their findings when there is more than one."""
        under = Counter()
        for entry in grouped:
            if entry["area"] == area and (entry["kind"] == "gate" or area == "comments"):
                under[harm_of(entry)] += entry["count"]
        if len(under) < 2:
            return HARM[next(iter(under), HARM_OF[area])][0]
        return ", ".join(f"{HARM[harm][0]} ({count})" for harm, count in sorted(
            under.items(), key=lambda item: list(HARM).index(item[0])))

    for area in AREAS:
        # Only what applying records: a signal, such as a test that asserts nothing, isn't frozen by the gate.
        mine = [finding for finding in report["findings"] if finding["area"] == area
                and (finding["kind"] == "gate" or area == "comments")]
        assessed = area not in skipped
        modules = sorted({finding["module"] for finding in mine})
        fix = [finding for finding in mine if fails_until_fixed(finding)]
        kept = sum(map(installed_whatever_is_chosen, fix))
        area_data[area] = {"findings": len(mine), "fix": len(fix) - kept, "kept": kept, "modules": modules}
        if not assessed:
            unassessed.append((area, effect(area, 0, 0, False, built=built)))
        # The observability pack changes what the app does at runtime, so the team opts into it. NullAway is ticked
        # only where it ran: asked for, the installer adds it even where the JDK can't compile with it.
        unticked = (setup["parts"][area]["when"] != "now" if area in setup["parts"] else
                    area == "observability" and not report.get("observability_installed")
                    or area == "null-safety" and without_nullaway(report) or area == "modules" and without_modules(report))
        box = ("" if dual_build or area == "comments" else
               f'<input type="checkbox" class="area" value="{area}"'
               f'{"" if unticked else " checked"}'
               f' id="part-{area}">')
        count = (f'<a href="#causes?part={area}">{len(mine)}</a>' if mine else "0") if assessed else "Not run"
        where = (", ".join(modules[:4]) + (f" and {len(modules) - 4} more" if len(modules) > 4 else "")) or "None"
        named = f'<label for="part-{area}">{area_label(area)}</label>' if 'type="checkbox"' in box else area_label(area)
        area_rows.append(
            f'<tr><td>{box}</td><td class="part"><b>{named}</b><span>{html.escape(AREA_ABOUT[area])}</span>'
            f'<span class="small">In Findings under {html.escape(shown_under(area))}</span></td>'
            f'<td class="num" data-label="Findings today">'
            f'{count}</td>'
            f'<td class="where" data-label="Modules">{html.escape(where)}</td>'
            f'<td class="effect">{setup_advice(area)}{html.escape(effect(area, len(mine), rule_counts[area], assessed, len(fix), built))}</td></tr>')
    scripts = Path(report.get("assess_script", SCRIPTS / "assess.py")).parent
    project_path = report.get("project_path", ".")
    apply_commands = {"modules": report.get("modules_flag", ""), "apply": f'python3 "{scripts / "apply_harness.py"}" "{project_path}"',
                      "baseline": f'python3 "{scripts / "baseline.py"}" "{project_path}"',
                      # On a harnessed project --areas adds to what is installed, so the ticks name the whole set.
                      "replace": bool(report.get("harnessed")), "built": built,
                      "pack": bool(report.get("observability_installed")), "nullaway": not without_nullaway(report)}

    churned = {row["module"]: row["churn"] for row in rows}
    ranked_rows = [row for row in code_rows if any(row["areas"].values())]
    quiet = [row for row in code_rows if not any(row["areas"].values())]
    project = [row for row in rows if row not in code_rows]
    # One scale for every bar, so a module's length says how much it holds next to the others.
    largest_total = max([sum(row["areas"].values()) for row in rows] + [1])

    harms_in = defaultdict(Counter)
    for finding in report["findings"]:
        harms_in[finding["module"]][harm_tier(finding)] += 1

    def module_row(row: dict, rank: int | None = None) -> str:
        module, total = row["module"], sum(row["areas"].values())
        gate_count = row.get("gate_findings", 0)
        density = "–" if row.get("comment_density") is None else format(row["comment_density"], ".0%")
        harms = harms_in[module]
        segments = "".join(f'<span style="--w:{100 * harms[key] / largest_total:.3g}%;--c:var(--{key})" '
                           f'title="{html.escape(HARM[key][0])}: {harms[key]}"></span>' for key in HARM if harms[key])
        rank_cell = (f'<td class="num" title="Ranked by (changes + 1) × (build-rule findings + 1), then by name" '
                     f'data-label="rank">{rank}</td>' if rank else '<td class="num" data-label="rank"></td>')
        pick = start_with(module)
        start = (f'<td class="start-with" data-label="start with"><a href="#causes?module={html.escape(module)}" '
                 f'title="{html.escape(pick["rule"])}">{html.escape(cause_title(pick))} ({pick["modules"][module]})</a></td>'
                 if pick else '<td class="start-with muted" data-label="start with">–</td>')
        return (f'<tr {about("module:" + module, "module " + module, module)}>'
                f'<th scope="row"><button type="button" class="link" data-module="{html.escape(module)}" '
                f'title="Show the causes in {html.escape(module)} · comment lines {density} · '
                f'{row.get("decision_comments", 0)} why comments">{html.escape(module)}</button></th>{rank_cell}'
                f'<td class="num" data-label="recent changes">{row["churn"]}</td>'
                f'<td class="num" data-label="test methods">{row["tests"]}</td>'
                f'<td class="num" data-label="build-rule findings"><b>{gate_count if built or gate_count else "not run"}</b></td>'
                f'<td class="num" data-label="read from the code">{total - gate_count}</td>'
                f'<td class="harms" data-label="areas"><span class="track">{segments}</span></td>{start}'
                f'<td>{agent_acts(("explain", "question"))}</td></tr>')

    def module_table(body: str) -> str:
        return ('<div class="scroll"><table class="grid stack"><thead><tr><th scope="col">Module</th>'
                '<th scope="col">#</th><th scope="col">Recent changes</th><th scope="col">Test methods</th>'
                '<th scope="col">Build-rule findings</th><th scope="col">Read from the code</th>'
                '<th scope="col">By harm</th><th scope="col">Start with</th><th scope="col"></th></tr></thead>'
                f'{body}</table></div>')

    present = {key for row in rows for key in harms_in[row["module"]]}
    legend = ('<p class="legend">' + "".join(f'<span><span class="sw" style="background:var(--{key})"></span>'
                                             f'{html.escape(HARM[key][0])}</span>' for key in HARM if key in present)
              + "</p>" if present else "")
    grid = (module_table("".join(module_row(row, rank) for rank, row in enumerate(ranked_rows, 1))) if ranked_rows
            else f'<p class="meta">{"No module has findings." if built else unchecked}</p>')
    if quiet:
        grid += (f'<details class="quiet"><summary>{len(quiet)} {"module" if len(quiet) == 1 else "modules"} '
                 f'{"without findings" if built else "whose build rules did not run"}</summary>{module_table("".join(module_row(row) for row in quiet))}</details>')
    if project:
        held = sum(sum(row["areas"].values()) for row in project)
        counted = f' · {held} {"finding" if held == 1 else "findings"}' if built or held else ""
        held_apart = ("Project root, build and test-only packages" if any(row.get("test_only") for row in project)
                      else "Project root and build")
        grid += (f'<details class="project"><summary>{held_apart}{counted}</summary>'
                 f'{module_table("".join(module_row(row) for row in project))}</details>')
    totals = sorted((sum(row["areas"].values()) for row in ranked_rows), reverse=True)
    insight = ""
    if len(totals) >= 5:
        whole, held, top = sum(totals), 0, 0
        while held * 100 < 60 * whole:
            held, top = held + totals[top], top + 1
        if top <= max(1, len(totals) // 3):
            insight = (f'<p class="insight">{top} of the {len(totals)} modules with findings hold '
                       f'{held * 100 // whole}% of them.</p>')

    def part_of(entry: dict) -> str:
        """The Set up part whose count holds this cause: its build rules, and the comment heuristics."""
        return entry["area"] if entry["kind"] == "gate" or entry["area"] == "comments" else ""

    def action_of(entry: dict) -> str:
        """What to do with a cause: a ruled-out one is recorded as known, not fixed."""
        return "record" if review_of(checks.get(entry["id"])) == "ruled-out" else entry["action"]

    def card(order: int, entry: dict) -> str:
        """One cause: what one change fixes. Its rule's reason and its findings are drawn from RULES and FINDINGS when
        it opens; data-* carries what the filters, the sort and the search read."""
        name, key, modules = entry["id"], rule_key(entry), entry["modules"]
        named, kind, action, harm = cause_title(entry), entry["kind"], action_of(entry), harm_of(entry)
        tags = "".join(f'<span class="module-tag">{html.escape(module)} {count}</span>'
                       for module, count in list(modules.items())[:3])
        if len(modules) > 3:
            tags += f'<span class="small">and {len(modules) - 3} more modules</span>'
        searched = " ".join((named, entry["cause"], entry["rule"], name)).lower()
        # A cause that is its one module would repeat the module's tag.
        cause = ("" if list(modules) == [entry["cause"]] or harm == "bug"
                 else f'<span class="cause-of">{html.escape(entry["cause"])}</span>')
        check = checks.get(name)
        tag = verdict_tag(check) or ('<span class="verdict-tag v-none">Not checked</span>' if checks else "")
        checked_note = checked_notes(check)
        return (f'<details class="cause" id="{name}" data-order="{order}" data-harm="{harm}" '
                f'data-action="{action}" data-review="{review_of(check)}" data-rule="{html.escape(key)}" '
                f'data-part="{part_of(entry)}" '
                f'data-count="{entry["count"]}" '
                f'data-churn="{sum(churned.get(module, 0) for module in modules)}" '
                f'data-modules="{html.escape(" ".join(f"{module}:{count}" for module, count in modules.items()))}" '
                f'data-text="{html.escape(searched)}" '
                f'{about(name, "{}: {} ({} findings)".format(named, entry["cause"], entry["count"]), named)}>'
                f'<summary><input type="checkbox" value="{name}" '
                + ('disabled title="Ruled out: nothing to fix" ' if action == "record" else "")
                + f'aria-label="Hand {name} to an agent">'
                f'<span class="sw" style="background:var(--{harm})" title="{HARM[harm][0]}"></span>'
                f'<b>{html.escape(named)}</b>'
                f'{cause}<span class="count">{entry["count"]}</span>{tag}'
                f'<span class="act {action}">{ACTION_LABEL.get(action, action)}</span>'
                f'{agent_acts(("explain", "prove"))}<span class="tags">{tags}</span></summary>'
                f'<div class="rule-body">{checked_note}<p class="why"></p><p class="key">'
                + (f'{html.escape(title(entry))} · ' if named != title(entry) else "")
                + f'Rule <code>{html.escape(entry["rule"])}</code>'
                f' · cause <code>{name}</code> · {KIND_LABEL.get(kind, kind)} · {entry["area"]}</p>'
                f'<ul data-findings="{name}"></ul></div></details>')

    def rule_group(entries: list[tuple[int, dict]]) -> str:
        """The causes of one rule, closed to one line: hundreds of cards read as a few dozen rules."""
        if len(entries) == 1:
            return card(*entries[0])
        first = entries[0][1]
        found_here = sum(entry["count"] for _, entry in entries)
        said = Counter(verdict_key(checks[entry["id"]]) for _, entry in entries if entry["id"] in checks)
        words = {"bug": ("bug", "bugs"), "real": ("worth fixing", "worth fixing"),
                 "untested": ("guard not proved", "guards not proved"), "guarded": ("guarded", "guarded"),
                 "false-positive": ("not a problem", "not a problem"), "unknown": ("needs a look", "need a look")}
        verdicts = " · ".join(f'{count} {words[key][count != 1]}' for key, count in said.items())
        return (f'<details class="rule-group" data-rule="{html.escape(rule_key(first))}"><summary>'
                f'<b>{html.escape(title(first))}</b><span class="how">{len(entries)} causes · {found_here} findings'
                + (f' · {verdicts}' if verdicts else "")
                + '<span class="g-shown"></span></span></summary>'
                + "".join(card(order, entry) for order, entry in entries) + "</details>")

    tier_blocks = []
    for key in HARM:
        by_rule: dict[str, list[tuple[int, dict]]] = defaultdict(list)
        for order, entry in enumerate(grouped):
            if harm_of(entry) == key:
                by_rule[rule_key(entry)].append((order, entry))
        if by_rule:
            ranked = sorted(by_rule.values(), key=lambda entries: -sum(entry["count"] for _, entry in entries))
            tier_blocks.append(f'<div class="tier" data-harm="{key}"><h3 class="group"><span class="sw" '
                               f'style="background:var(--{key})"></span>{HARM[key][0]}</h3>'
                               + "".join(rule_group(entries) for entries in ranked) + "</div>")
    cards = "".join(tier_blocks)
    # The finding lines and the rules' reasons are drawn when a cause opens: thousands of rows made the page several MB.
    listed = {entry["id"]: [[name, by_id[name]["module"], shorten(by_id[name]["detail"]),
                             finding_brief(shorten(by_id[name]["detail"]))] for name in entry["findings"]]
              for entry in grouped}
    reasons = {rule_key(entry): catalog.get(rule_key(entry), {}).get("why", "") for entry in grouped}

    def options(values: list[tuple[str, str]], everything: str) -> str:
        return f'<option value="">{everything}</option>' + "".join(
            f'<option value="{html.escape(value)}">{html.escape(label)}</option>' for value, label in values)

    in_module = Counter(by_id[name]["module"] for entry in grouped for name in entry["findings"])
    filters = (
        '<div class="filters" role="search" aria-label="Filter the causes">'
        '<label>Module <select id="filter-module">'
        + options([(row["module"], f'{row["module"]} ({in_module[row["module"]]})')
                   for row in sorted(rows, key=lambda row: row["module"])], "All modules") + '</select></label>'
        '<label>Harm <select id="filter-harm">'
        + options([(key, label) for key, (label, _) in HARM.items()
                   if any(harm_of(entry) == key for entry in grouped)], "Any harm")
        + '</select></label><label>Part <select id="filter-part">'
        + options([(area, area_label(area)) for area in AREAS if any(part_of(entry) == area for entry in grouped)], "Any part")
        + '</select></label><label>Action <select id="filter-action">'
        + options([(action, ACTION_LABEL[action]) for action in ("fix", "encode", "prune", "record")
                   if any(action_of(entry) == action for entry in grouped)], "All actions")
        + '</select></label><label>Review <select id="filter-review">'
        + options([(key, label) for key, label in REVIEW.items()
                   if any(review_of(checks.get(entry["id"])) == key for entry in grouped)], "Any review")
        + '</select></label><label>Sort within each rule <select id="filter-sort"><option value="order">Worst harm first'
        '</option><option value="spread">Most modules</option><option value="churn">Busiest modules</option>'
        '</select></label><input type="search" id="filter-text" placeholder="Search causes and class names" '
        'aria-label="Search causes and class names"><button type="button" id="filter-reset">Reset filters</button>'
        '<span class="small" id="filter-shown" aria-live="polite"></span>'
        '</div>')
    first_line, _, rest = report["build_note"].partition("\n")
    def banner(said: str) -> str:
        """The first sentence of a note on how the build ran; the rest is under Limits."""
        sentences = re.split(r"(?<=\.)\s+", said.strip())
        rest = len(sentences) - 1
        return (f'<div class="warn" role="note"><p><b>Assessed with limits.</b> {html.escape(sentences[0])} '
                f'<a href="#blind">{f"{rest} more in Limits" if rest else "See Limits"}</a></p></div>')

    skipped, todo, other = plain_limits(report.get("build_warning", ""))
    todo += [f"Fix {mistake}. Until then every rule stops." for mistake in report.get("choice_mistakes", [])]
    if module_api_note(report):
        todo.append(module_api_note(report))
    unchecked_modules = "Module boundaries were not checked. " if without_modules(report) else ""
    others = len(skipped) > bool(unchecked_modules)
    say = unchecked_modules + (f"Some checks didn't run, and the harness needs {len(todo)} setup "
           f"{'step' if len(todo) == 1 else 'steps'} before you apply it." if others and todo else
           f"The harness needs {len(todo)} setup {'step' if len(todo) == 1 else 'steps'} before you apply it."
           if todo else "Some checks didn't run." if others else "")
    note = banner(first_line) if report["build_note"] else ""
    if say:
        note = (f'<div class="warn" role="note"><p><b>Before you rely on this or apply the harness:</b> {say} '
                '<a href="#blind">See what and why</a></p></div>') + note
    elif other:
        note = banner(" ".join(other)) + note
    busiest = ranked_rows[0]["module"] if ranked_rows else ""
    start_here = (f"Start with module {busiest}: it changes most and breaks most rules" if busiest
                  else "Nothing to start with")

    tiers = {key: [entry for entry in grouped if harm_of(entry) == key] for key in HARM}
    counts = {key: sum(entry["count"] for entry in mine) for key, mine in tiers.items()}

    def tier_row(key: str) -> str:
        label, meaning = HARM[key]
        largest = tiers[key][0]
        spread = len({module for entry in tiers[key] for module in entry["modules"]})
        ruled_out = sum(entry["count"] for entry in tiers[key] if review_of(checks.get(entry["id"])) == "ruled-out")
        ruled = f'<br><span class="small">{ruled_out} ruled out</span>' if ruled_out else ""
        return (f'<tr class="{key}"><th><button type="button" data-harm="{key}"><span class="sw" '
                f'style="background:var(--{key})"></span>{label}</button></th><td class="num">{counts[key]}{ruled}</td>'
                f'<td class="scope" title="{html.escape(meaning)}">{len(tiers[key])} '
                f'{"cause" if len(tiers[key]) == 1 else "causes"} in '
                f'{spread} {"module" if spread == 1 else "modules"}; largest: <a href="#{largest["id"]}">'
                f'{html.escape(cause_label(largest))}</a> ({largest["count"]}).</td></tr>')

    summary_rows = "".join(tier_row(key) for key in HARM if counts[key])
    if unassessed:
        summary_rows += (f'<tr class="t0"><th><button type="button" data-panel-link="blind"><span class="sw" '
                         f'style="background:var(--t0)"></span>Not assessed</button></th><td class="num">'
                         f'{len(unassessed)}</td><td>{"Parts" if len(unassessed) > 1 else "A part"} that didn\'t run '
                         f'here: {", ".join(area for area, _ in unassessed)}. They are not passes.</td></tr>')
    summary = ('<table class="summary"><thead><tr><th>Harm (click a row to filter)</th><th class="num">Findings</th>'
               '<th>Causes and the largest</th>'
               f'</tr></thead><tbody>{summary_rows}</tbody></table>' if summary_rows
               else '<p class="lead">No findings.</p>')
    def status_part(key: str, label: str) -> str:
        mine = checked_by[key]
        if key == "bug":
            return f'{len(mine)} {"bug" if len(mine) == 1 else "bugs"}'
        if key in ("untested", "guarded"):
            guards = "guard" if len(mine) == 1 else "guards"
            return f"{len(mine)} {guards} not proved by a run" if key == "untested" else f"{len(mine)} proven {guards}"
        return f"{len(mine)} {label.lower()}"

    signals = len(report["findings"]) - len(gates)
    found_line = (f'{len(report["findings"])} findings in {len(grouped)} {"cause" if len(grouped) == 1 else "causes"}: '
                  f'{len(gates)} from the build\'s rules, {signals} read from the code.' if built or gates else
                  f'{unchecked} {signals} read from the code.')
    bugs = len(checked_by["bug"]) + sum(1 for entry in found.values()
                                        if entry["verdict"] == "bug" and not entry.get("cause"))
    read_bugs = sum(1 for entry in found.values() if entry["verdict"] == "bug")
    others = len(found) - read_bugs
    found_status = "" if not found else '<p class="status">' + " ".join(filter(None, (
        f'<a href="#checked-bug"><b>{bugs} confirmed {"bug" if bugs == 1 else "bugs"}</b></a>'
        + ((f", {read_bugs} of them" if read_bugs < bugs else ",") + " found during code review." if read_bugs else ".") if bugs else "",
        f'{others} other {"problem" if others == 1 else "problems"} <a href="#checked">found during code review</a>.'
        if others else ""))) + "</p>"
    verdicts = " · ".join(f'<a href="#checked-{key}">{status_part(key, label)}</a>'
                          for key, label in verdict_groups if checked_by[key])
    status = (f'<p class="status">Agent review: '
              + (f"{checked_count} of {len(grouped)} causes checked" if checked_count else "no cause checked")
              + (f": {verdicts}" if verdicts else "")
              + (f'. <a href="#causes?review=open">{still_open} not checked yet</a>.' if still_open else ".")
              + f' <span class="small">{html.escape(found_line)}</span></p>')
    status = found_status + status
    since, progress_body = report.get("progress"), ""
    if since:
        status += (f'<p class="status">{html.escape(progress_line(since))}. <a href="#progress">What changed</a>.</p>')
        progress_body = (
            f'<h2 id="progress">Since {html.escape(since["commit"])}</h2><p class="lead">A finding counts as fixed only when its '
            "check ran again and the line it named was changed or deleted. One that is gone while that line is unchanged was "
            "fixed somewhere else or hidden: look. A class renamed in place shows as fixed and new."
            f'{"".join(" " + html.escape(note) for note in since["notes"])}</p>'
            '<div class="scroll"><table class="stack"><thead><tr><th>What changed</th><th>Rule or module</th><th>Detail</th></tr>'
            "</thead>" + "".join(
                f'<tr><td>{html.escape(what)}</td><td>{html.escape(catalog.get(name, {}).get("title", name))}<br><code>'
                f'{html.escape(name)}</code></td><td>{html.escape(detail)}</td></tr>' for what, name, detail in progress_rows(since))
            + "</table></div>")

    test_rules = {group: defaultdict(list) for group in TEST_GROUPS}
    for entry in (entry for entry in grouped if HARM_OF[entry["area"]] == "t4"):
        test_rules[test_group(rule_key(entry))][rule_key(entry)].append(entry)
    in_group = {group: sum(entry["count"] for mine in rules.values() for entry in mine)
                for group, rules in test_rules.items()}

    details = {finding["id"]: finding["detail"] for finding in report["findings"]}

    def classes_in(mine: list[dict]) -> int:
        """How many classes the findings are in: a rule can report one class once per annotation it should drop."""
        named = (first_class(details[name], report["base_package"]) or details[name].split(".java:")[0]
                 for entry in mine for name in entry["findings"])
        return len(set(named))

    def test_table(rules: dict) -> str:
        rows = "".join(
            f'<tr><td>{html.escape(catalog.get(key, {}).get("title", key))}<br><code>{html.escape(key)}</code></td>'
            f'<td class="num" data-label="Classes">{classes_in(mine)}</td>'
            f'<td class="num" data-label="Findings">{sum(entry["count"] for entry in mine)}</td>'
            f'<td class="num" data-label="Causes">{len(mine)}</td>'
            f'<td><button type="button" class="btn" data-harm="" data-search="{html.escape(key.lower())}">'
            'Show causes</button></td></tr>'
            for key, mine in sorted(rules.items(), key=lambda pair: -sum(entry["count"] for entry in pair[1])))
        return ('<div class="scroll"><table class="stack"><thead><tr><th>Rule</th><th class="num">Classes</th>'
                f'<th class="num">Findings</th><th class="num">Causes</th><th></th></tr></thead>{rows}</table></div>' if rows else "")

    tests_lead = ", ".join(f'<a href="#tests-{group}">{in_group[group]} {html.escape(TEST_GROUPS[group][1])}</a>'
                           for group in TEST_GROUPS if in_group[group])
    tests_panel = (f'<p class="lead">{tests_lead}.</p>' if tests_lead else
                   '<p class="lead">No test findings.</p>' if built else "")
    if not built:
        tests_panel += f'<p class="lead">{unchecked}</p>'
    for group, (heading, _, advice) in TEST_GROUPS.items():
        extra = contexts_html(report.get("test_contexts", {})) if group == "slow" else ""
        if in_group[group] or extra:
            tests_panel += (f'<h3 id="tests-{group}">{heading}</h3><p class="lead">{html.escape(advice)}</p>'
                            f'{test_table(test_rules[group])}{extra}')

    blind = [(f"Part not assessed: {area}", reason) for area, reason in unassessed]
    if report["build_note"]:
        blind.insert(0, ("The build", first_line))
    blind[:0] = [("Note", sentence) for sentence in other]
    if report.get("rules"):
        blind.append(("Log leaks", "Whether passwords, tokens or email addresses reach the logs. Only the whole test suite "
                                   "with the harness's log check in it shows that."))
    if report.get("unread_choices"):
        blind.append(("Choices nothing reads", f"harness-rules.properties sets {', '.join(report['unread_choices'])}, but no "
                      "test reads that: the name is wrong, or the test is missing or older than levels."))
    if not_covered(report):
        blind.append(("Not covered", f"This report leaves out {not_covered(report)}."))
    if report.get("to_read"):
        blind.append(("Left to the agent", f"{to_read_count(report)} looked worth reading. A text search can't tell a weak "
                      "test from a sound one, so they are the agent's to judge: only a problem it reports counts here."))
    blind.append(("Behaviour", "How the code behaves when it runs, its configuration per environment, and whether the "
                               "tests would catch a bug. Mutation testing answers the last one; this assessment ran no "
                               "tests for it."))
    blind_rows = "".join(f'<tr><th scope="row">{html.escape(what)}</th><td>{html.escape(why)}</td></tr>'
                         for what, why in blind)
    build_output = (f'<details class="output"><summary>Build output</summary><pre>{html.escape(rest)}</pre></details>'
                    if rest else "")

    def panel(key: str, heading: str, lead: str, body: str) -> str:
        return (f'<section class="panel" id="{key}" role="tabpanel" aria-labelledby="tab-{key}"><h2>{heading}</h2>'
                f'<p class="lead">{lead}</p>{body}</section>')

    total = sum(entry["count"] for entry in grouped)
    causes_body = (f'<div class="scroll">{summary}</div><p class="lead">Grouped by harm, then by rule; each card is one '
                   'change that clears a group of findings. Tick cards to hand several to an agent in one command.</p>'
                   '<div class="pickbar" id="picked" aria-live="polite" hidden><span></span><code id="command">/springboot-architecture:fix-audit'
                   '</code><button class="primary" type="button" data-copy="command">Copy command</button>'
                   '<button type="button" id="pick-clear">Clear</button></div>'
                   f'{nullaway_preview_html(report.get("nullaway_preview"))}{filters}<div id="cause-list">{cards}</div>'
                   '<p class="meta" id="no-cause" hidden>No cause matches these filters.</p>')
    modules_body = (f'<p class="lead">The rank weighs recent changes (commits in the last {report["days"]} days) by '
                    f'build-rule findings: a fix pays most where a module changes often and breaks many rules.'
                    f'{ask_why(start_here)}</p>{insight}{legend}{grid}')
    # Each finding the record can't hold, with where it is, so the reader knows what to fix before the build passes.
    must = [finding for finding in report["findings"] if finding["kind"] == "gate" and fails_until_fixed(finding)]
    card_of_finding = {name: entry["id"] for entry in grouped for name in entry["findings"]}

    def blocker(finding: dict) -> str:
        problem, card = catalog.get(finding["rule"], {}).get("problem", finding["rule"]), card_of_finding[finding["id"]]
        return (f'<li data-area="{finding["area"]}"{" data-kept" if installed_whatever_is_chosen(finding) else ""} '
                f'{about(card, problem + ": " + finding["detail"], problem)} data-rule="{html.escape(finding["rule"])}">'
                f'{html.escape(problem)}: '
                f'<code title="{html.escape(finding["detail"])}">{html.escape(finding_brief(shorten(finding["detail"])))}</code>'
                f'{" (always installed)" if installed_whatever_is_chosen(finding) else ""} '
                f'<a href="#{card}">Open in Findings</a>{agent_acts()}</li>')
    fix_first = (f'<div class="limits" id="fix-first" hidden><h3>Fix these before the build passes</h3><ul>'
                 + "".join(map(blocker, must)) + '</ul></div>' if must else "")
    apply_body = ('<div class="scroll card"><table class="areas parts stack"><thead><tr><th scope="col"></th><th scope="col">Part'
                  '</th><th scope="col" class="num">Findings today</th><th scope="col">Modules</th><th scope="col">When applied, at the default levels</th>'
                  f'</tr></thead>{"".join(area_rows)}</table></div>')
    rule_levels = with_questions(report)
    levels_body = "".join(level_table(rule_levels, catalog, area) for area in AREAS)
    if levels_body:
        levels_body = ('<h3 class="group">How strict each rule is</h3><p class="lead"><b>Error</b> fails on everything it '
                       'finds. <b>New only</b> saves today\'s violations and fails on new ones. <b>Advice</b> saves them too, and only reports new ones. <b>Warn</b> only reports. '
                       'A rule without <b>New only</b> can\'t save what it finds.</p>'
                       '<div class="filters still"><label>Show <select id="level-filter"><option value="">All rules</option>'
                       '<option value="found">Rules that found something</option><option value="set">Rules not at their '
                       'default</option><option value="open">Rules that didn\'t run</option></select></label>'
                       f'<span id="level-edits" aria-live="polite"></span></div>{levels_body}')
    on = report.get("extras_on", [])
    extras_body = ('<h3 class="group">Extras</h3><ul class="extras">' + "".join(
        f'<li><label><input type="checkbox" class="extra" value="{flag}"{" checked disabled data-on=1" if flag in on else " checked" if setup["parts"].get(flag[2:], {}).get("when") == "now" else ""}>'
        f'<span><b>{name}</b>{" (already on)" if flag in on else ""}<span class="small">{html.escape(does)}</span>{setup_advice(flag[2:])}</span></label></li>'
        for flag, name, does in EXTRAS) + '</ul>')
    part_names = {part: area_label(part) for part in INSTALLABLE} | {flag[2:]: name for flag, name, _ in EXTRAS}
    first_parts = [part_names[part] for part, chosen in setup["parts"].items() if chosen["when"] == "now"]
    step_count = len(setup["steps"])
    recommended = (f'The agent recommends installing {" and ".join(filter(None, (", ".join(first_parts[:-1]), first_parts[-1]))) if first_parts else "nothing yet"}'
                   f'{" now, in" if first_parts else ", and"} {step_count} step{"" if step_count == 1 else "s"}.' if step_count else "")
    adoption = ('<div class="brief" id="adoption"><h3>Steps the agent recommends</h3><p>Each is one pull request, useful if the '
                'team stops there.</p><ol>' + "".join(
                    f'<li><b>{inline(step["title"])}</b><br>{inline(step["change"])}<br>Done when: {inline(step["done"])}'
                    + (f'<br>Before the next: {inline(step["next"])}' if step.get("next") else "") + "</li>"
                    for step in setup["steps"]) + "</ol></div>" if step_count else "")
    if dual_build:
        apply_lead = "Installation stops on projects with both Maven and Gradle. " + DUAL_BUILD_LIMIT
        apply_commands = {}
    else:
        apply_lead = (recommended + " Change any tick you disagree with." if step_count else "Choose which checks the build enforces "
                      "from now on." + ("" if report.get("harnessed") else " Ticked is what this run could check, not advice."))
        apply_body = ('<p class="lead">Each part installs on its own; untick a part to leave it out of the command. '
                      'Today\'s violations are saved as a baseline and new ones are reported; at the levels Error and New only '
                      'they fail the build. The ones listed under the table must be fixed first.</p>'
                      f'{apply_body}{levels_body}{extras_body}<p class="impact" id="impact" aria-live="polite"></p>'
                      f'{fix_first}<div id="choices" hidden><p class="lead">Save these lines before you run the command, in '
                      f'<code>{RULE_CHOICES}</code>, in place of the lines there for the same rules. After '
                      '<code>warn</code>, add your reason: without one it stays an open question.</p>'
                      '<div class="cmd"><code id="choice-lines"></code><button class="primary" type="button" '
                      'data-copy="choice-lines">Copy choices</button></div></div>'
                      '<div class="cmd stays"><div><p class="small" id="apply-now"></p><code id="apply-command" tabindex="0"></code></div>'
                      '<button class="primary" type="button" data-copy="apply-command" id="apply-copy">Copy command</button></div>')
    apply_body = adoption + apply_body
    limits = ((f'<div class="limits"><h3>Not checked in this run</h3><ul>'
               + "".join(f"<li>{inline(line)}</li>" for line in skipped) + "</ul></div>" if skipped else "")
              + (f'<div class="limits"><h3>Before you apply the harness</h3><ol>'
                 + "".join(f"<li>{inline(line)}</li>" for line in todo) + "</ol></div>" if todo else ""))
    blind_body = (f'{limits}<div class="read">{read}<div class="bars">{bar_html}</div></div>'
                  f'<table><tbody>{blind_rows}</tbody></table>{build_output}')
    heading = "<h2>What the agent concluded</h2>" if verdict or blocks else ""
    start_body = (f'{fixes}{progress_body}'
                  + (f'<div class="brief">{heading}{concluded}</div>' if conclusions else "")
                  + (f'<p class="lead">{recommended} <a href="#apply">See the steps</a></p>' if step_count else "")
                  + ('<h2 id="checked">What the agent checked</h2><p class="lead">Each cause the agent read the code '
                     'behind, in its words. Open one for what it read, what a run proved, and the command that hands it to '
                     f'an agent.</p>{checked_html}' if checked_html else ""))
    beside = sum(1 for entry in found.values() if not entry.get("cause"))
    serve_hint = ('<p class="small" id="serve-hint">Questions about a finding? Ask the agent that made this report to serve it. '
                  'You can then click <b>Explain</b> or <b>Prove it</b> on a card, and it answers on this page.</p>')
    panels = (panel("start", "Fix first", picked_by + paste, serve_hint + start_body)
              + panel("causes", "Findings", ("" if built else unchecked + " ")
                      + (f"{total} findings in {len(grouped)} causes, worst harm first. " if built or grouped else "")
                      + "Filter, search, "
                      "or hand several to an agent."
                      + (f' {beside} more found during code review {"is" if beside == 1 else "are"} under '
                         '<a href="#start">Fix first</a>.' if beside else ""), causes_body)
              + panel("tests", "Tests", "Tests that may not catch a bug, and what makes the suite slow.", tests_panel)
              + panel("modules", "Modules", "Which module to start with, and the cause to fix there first. Click a "
                      "module to see its causes.", modules_body)
              + panel("apply", "Set up the harness", apply_lead, apply_body)
              + panel("blind", "Limits", "What this assessment read, and what it could not. Nothing here is a pass.",
                      blind_body))
    # Each badge counts one thing, named in its tooltip; Tests' observations aren't causes, so it has none.
    tabs = [("start", "Fix first", len(chosen), "things to fix first"), ("causes", "Findings", len(grouped) if built or grouped else "", "causes"),
            ("tests", "Tests", "", ""), ("modules", "Modules", len(ranked_rows) + len(quiet), "modules"),
            ("apply", "Set up", "", ""), ("blind", "Limits", len(blind) + len(skipped) + len(todo), "limits")]
    nav = "".join(f'<button type="button" role="tab" id="tab-{key}" data-panel="{key}" aria-controls="{key}">{label}'
                  + (f'<span class=c title="{count} {unit}">{count}</span>' if count != "" else "") + '</button>'
                  for key, label, count, unit in tabs)
    levels = {row["rule"]: {**{key: row[key] for key in ("level", "default", "reason", "ran", "found", "recorded")},
                            "asked": row.get("asked", False), "part": rule_part(row["rule"]), "always": row["rule"].startswith("LogLeakCheck.")
                            or installed_whatever_is_chosen(row)} for row in rule_levels}
    data = json.dumps({"AREA_DATA": area_data, "LEVELS": levels, "APPLY": apply_commands, "FINDINGS": listed, "RULES": reasons,
                       "PREVIEWS": previews(report, [by_id[name] for entry in grouped for name in entry["findings"]
                                                     if by_id[name]["kind"] == "signal"]),
                       "REPORT_PATH": report.get("report_path", "report.json"),
                       "STARTERS": conclusions.get("questions") or STARTERS}).replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Assessment: {html.escape(report["project"])}</title>
<style>{PAGE_CSS}{AGENT_CSS}</style></head><body>
<header><div class="wrap">
<h1>Spring Boot assessment</h1>
<p class="where">{html.escape(report["project"])} · commit <code>{html.escape(report["commit"])}</code> · {classes} main
classes in {len(code_rows)} modules · assessed {html.escape(report["generated"])}</p>
{status}
<p class="headline"><b>{title_html}{"" if title_html.endswith((".", "?", "!")) or not deck else "."}</b> {html.escape(deck)}{ask_why(conclusions.get("verdict") or claim + ". " + deck)}</p>
{note}
<nav class="tabs" role="tablist" aria-label="Report sections">{nav}</nav></div></header>
<main><div class="wrap">
{panels}
</div></main>
<script>const {{AREA_DATA, LEVELS, APPLY, FINDINGS, PREVIEWS, RULES, REPORT_PATH, STARTERS}} = {data}; window.STARTERS = STARTERS;{PAGE_JS}</script>
{AGENT_PANEL}
<script>{AGENT_JS}</script>
</body></html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("project", nargs="?")
    parser.add_argument("--out", help="Folder for report.json, and report.html once rendered; default: a new temp "
                                      "folder")
    parser.add_argument("--render", metavar="FOLDER",
                        help="Write FOLDER/report.html from its report.json and the agent's conclusions.json, which "
                             "must hold a verdict for each cause it has to check")
    parser.add_argument("--days", type=int, default=90, help="How far back churn counts commits (default 90)")
    parser.add_argument("--no-build", action="store_true", help="Skip the build in the clone; report the signals only")
    parser.add_argument("--measure-contexts", action="store_true",
                        help="Also run the project's own test suite, before the harness is added, with Spring's cache "
                             "statistics on, and record how long it took and how many contexts it built. With "
                             "--no-build it runs nothing else; needs Docker for container tests")
    parser.add_argument("--random-order", nargs="?", const=-1, type=int, metavar="SEED",
                        help="Also run the whole test suite twice, in the default order and in JUnit's random order "
                             "(this seed, or a new one), and report each test that fails only in the second; needs "
                             "Docker for container tests")
    parser.add_argument("--modules", nargs="?", const=True, type=module_list, metavar="NAMES",
                        help="Check the boundaries of the packages under the base package as modules, or only of NAMES, such "
                             "as orders,modules.billing; default: as the installer would, which checks them where the "
                             "project declares modules")
    parser.add_argument("--no-modules", dest="modules", action="store_false", default=None, help="Leave them out")
    parser.add_argument("--packages", action="store_true",
                        help="Only print one line for each package under the base package, to tell layers from modules")
    parser.add_argument("--check", metavar="ITEMS",
                        help="Comma-separated cause or work item ids from --against: exit 1 unless each is fixed, with "
                             "no new finding under its rule or in its modules and no test method lost there")
    parser.add_argument("--against", metavar="REPORT",
                        help="An earlier report.json: also say what was fixed, accepted, loosened, new or not checked "
                             "since. The --check items come from it")
    parser.add_argument("--brief", metavar="FOLDER",
                        help="Print FOLDER/report.json as causes, one line and one example each: where an agent starts")
    parser.add_argument("--show", nargs=2, metavar=("FOLDER", "ID"),
                        help="Print every finding of one cause, work item or rule of FOLDER/report.json")
    args = parser.parse_args()
    if args.brief or args.show:
        sys.stdout.reconfigure(encoding="utf-8")
        folder = Path(args.brief or args.show[0])
        report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        print(brief(report) if args.brief else show(report, args.show[1]))
        return
    if args.render:
        folder = Path(args.render)
        report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        conclusions, problems = read_conclusions(folder, report)
        if not (folder / "conclusions.json").exists():
            problems = [f"no conclusions.json: read the code behind {', '.join(must_check(report)) or 'the causes'} "
                        "and write it first; the page shows what the agent checked, not rule matches alone"]
        elif conclusions.get("commit") != report["commit"]:
            problems.append(f"commit: {conclusions.get('commit')} is not the assessed commit {report['commit']}; "
                            "check the code again for this one")
        if problems:
            sys.exit("ERROR: conclusions.json was not used:\n  " + "\n  ".join(problems))
        (folder / "report.html").write_text(render(report, conclusions), encoding="utf-8")
        page = (folder / "report.html").resolve()
        print(f"Report: {page}\nOffer the user to serve it: they can then ask about any finding from the page, and you answer "
              f'there.\n  python3 "{SCRIPTS / "serve.py"}" start "{page}"')
        for item in only_a_file(report, conclusions):
            print(f"WARN: first item {item} is only a file, so the page can't count it as a bug. Add it to found, with a "
                  "verdict, and name its id in first.", file=sys.stderr)
        return
    if not args.project:
        parser.error("the project is required, unless --render")
    if args.check and not args.against:
        parser.error("--check needs --against, the report its items come from")
    if args.check and args.no_build:
        parser.error("--check needs the build: a gate item can't be confirmed fixed without it")
    # Read before the build: --out can be the same folder, and a wrong file should not cost a whole run.
    try:
        previous = json.loads(Path(args.against).read_text(encoding="utf-8")) if args.against else None
    except (OSError, ValueError) as error:
        parser.error(f"--against {args.against} can't be read: {error}")
    if previous is not None and not (isinstance(previous, dict) and {"findings", "modules", "commit"} <= previous.keys()):
        parser.error(f"--against {args.against} is not a report.json of an assessment")
    sys.stdout.reconfigure(encoding="utf-8")
    project = Path(args.project).resolve()
    if args.packages:
        print("\n".join(package_facts(project, base_package(project))))
        return
    modules = args.modules
    rev = run(["git", "rev-parse", "HEAD"], project)
    if rev.returncode != 0:
        sys.exit("ERROR: the project must be in a git repository with at least one commit.")
    rev = rev.stdout.strip()
    out = Path(args.out).resolve() if args.out else Path(tempfile.mkdtemp(prefix="springboot-assess-"))
    with snapshot(project, rev) as source:
        dual_build = prefer_maven(source)
        base = base_package(source)
        comments, density = comment_signals(source, base)
        read = test_signals(source, base) + async_signals(source, base)
        to_read = [entry for entry in read if entry["rule"] in TO_READ]
        signals = (comments + [entry for entry in read if entry["rule"] not in TO_READ]
                   + transaction_signals(source, base) + event_retry_signals(source)
                   + remote_call_signals(source, base))
        facts = {"boot_version": boot_version(source), "test_contexts": test_contexts(source),
                 "main_classes": sum(1 for _ in (source / "src" / "main" / "java" / Path(*base.split("."))).rglob(
                     "*.java")), "tests": test_counts(source, base),
                 "module_api_declared": module_api_declared(source),
                 "harnessed": installed_rule_areas(source / "src" / "test" / "java" / Path(*base.split("."))) is not None,
                 "observability_installed": (source / "docs" / "observability.md").exists(),
                 "own_rule_tests": own_rule_tests(source), "silenced": silenced_checks(source),
                 "null_marked": null_marked(source) if any((source / name).exists() for name in ("pom.xml", *GRADLE_BUILD_FILES)) else None,
                 "rules_in_build": sorted(declared_rules(source, HARNESS_TESTS)),
                 "extras_on": extras_on(source) if any((source / name).exists() for name in ("pom.xml", *GRADLE_BUILD_FILES)) else []}
        chosen, mistakes = team_choices(source)
        unread = unread_choices(source, chosen, facts["harnessed"])
        recorded = recorded_counts(source)
        # Read before the gates change the checkout: the build, its lock and this machine's JDK decide it, with or
        # without --no-build, as they do for the installer.
        left_out = (nullaway_stays_out(source, last_install_options(source))
                    if any((source / name).exists() for name in ("pom.xml", *GRADLE_BUILD_FILES)) else "")
        # A module finding of the earlier report can only be confirmed fixed by checking the same modules again.
        if modules is None and "ModuleBoundariesTests" in (previous or {}).get("gates_run", []):
            before = previous.get("modules_named", [])
            if modules_left_out(source, base, None) or module_names(source, base, None) != before:
                modules = before or True
        without = (modules_left_out(source, base, modules)
                   if any((source / name).exists() for name in ("pom.xml", *GRADLE_BUILD_FILES)) else "")
        NAMED_MODULES[:] = module_names(source, base, modules)
        packages = package_facts(source, base) if without == UNDECLARED or not without and not NAMED_MODULES else []
        # The gates change the checkout, so they run after everything else has read it.
        findings, note, warning = (
            ([], "The build was skipped (--no-build), so there are no gate findings.", "") if args.no_build
            else assess_gates(source, base, out / "build.log", modules))
        note = masked(note)
        if dual_build:
            scope = ("Selected Maven" if args.no_build else "Assessed the Maven build") + ". Gradle was not assessed."
            warning = " ".join(filter(None, (scope, warning)))
        if without:
            warning = " ".join(filter(None, (warning, f"{MODULES_UNCHECKED}{without}.")))
        if left_out:
            warning = " ".join(filter(None, (warning, (
                f"Assessed without NullAway: {left_out}, and it compiles only on JDK 21.0.8 or later."))))
        if args.random_order is not None and not args.no_build:
            seed = args.random_order if args.random_order >= 0 else random.randrange(1, 2 ** 31)
            ordered, shuffled = ({"not_run": "the gate build didn't finish"}, []) if note else random_order(
                source, base, seed)
            facts["test_contexts"]["random_order"] = ordered
            signals += shuffled
        # Without modules this rule asks nothing, so its silence says nothing.
        ran = [] if args.no_build else [rule for rule in gates_run(source) if not (
            without == UNDECLARED and rule == "CodeRulesTests.unitTestsRunTheirOwnModulesServices")]
        not_gated = folders_not_gated(source) if ran else []
        # One more compile in the baselined clone, for the page's preview; --check only compares findings.
        preview = (nullaway_preview(source) if not (args.no_build or note or args.check)
                   and any(finding["rule"] == "NullAway" for finding in findings) else None)
    if args.measure_contexts:
        # A checkout of its own: the harness adds tests and settings to the one above, and this times the team's suite.
        with snapshot(project, rev) as untouched:
            prefer_maven(untouched)
            facts["test_contexts"]["measured"] = measure_contexts(untouched)
    findings += signals
    churned = churn(project, base, args.days, rev)
    report = {"gates_run": ran, "project": project.name, "project_path": str(project), "assess_script": str(Path(__file__).resolve()),
              "report_path": str(out / "report.json"), "commit": rev[:7], "revision": rev,
              "base_package": base, "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
              "days": args.days, "build_note": note, "build_warning": warning,
              "boot_version": facts["boot_version"], "dual_build": dual_build, "test_contexts": facts["test_contexts"],
              "main_classes": facts["main_classes"], "module_api_declared": facts["module_api_declared"],
              "harnessed": facts["harnessed"], "observability_installed": facts["observability_installed"],
              "modules": summarise(findings, churned, density, facts["tests"]), "findings": findings, "to_read": to_read,
              "packages": packages, "modules_named": NAMED_MODULES[:],
              "modules_flag": "" if modules is None or modules is False else " ".join(["--modules", *([",".join(modules)] if modules is not True else [])]),
              "work_items": work_items(findings), "causes": causes(findings), "nullaway_preview": preview,
              "rules": rule_rows({rule: chosen[rule] for rule in chosen if rule not in unread}, recorded, ran, findings),
              "choice_mistakes": mistakes, "unread_choices": unread,
              "own_rule_tests": facts["own_rule_tests"], "folders_not_gated": not_gated, "extras_on": facts["extras_on"],
              "silenced": facts["silenced"], "rules_in_build": facts["rules_in_build"], "null_marked": facts["null_marked"], "checks": checks_digest(),
              "signals": sorted(rule for rule in FIXED_RULES if rule not in {"NullAway", "ErrorProne", *REPORTED, *TO_READ}
                                and not rule.startswith("ModuleBoundariesTests."))}
    if previous:
        previous["silenced"] = silenced_before(project, previous)
        present = {finding["id"] for finding in findings}
        report["unchanged_lines"] = lines_unchanged_since(
            project, previous, rev, [finding for finding in previous["findings"] if finding["id"] not in present])
        report["progress"] = progress(report, previous, run(["git", "ls-tree", "-r", "--name-only", rev], project).stdout.splitlines())

    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    # No page until the agent has checked the code: unchecked rule matches read as harm the code may already guard.
    (out / "report.html").unlink(missing_ok=True)
    print(count_line(report))
    if previous:
        print(progress_line(report["progress"]) + ". --brief lists them.")
    for line in (warning, note, module_api_note(report), measured_text(facts["test_contexts"].get("measured")).strip()):
        if line:
            print(line)
    print(f"Data: {out / 'report.json'}")
    print(f"Next: run assess.py --brief {out}, read the code behind each cause it must check ("
          f"{', '.join(must_check(report)) or 'none'}), write {out / 'conclusions.json'} with a verdict for each, "
          f"then run assess.py --render {out} for the page.")
    failed = bool(note) and not args.no_build
    if failed:
        print("ERROR: the build failed, so this assessment is incomplete. Fix what it says above, or in "
              f"{out / 'build.log'}, and assess again.", file=sys.stderr)
    if args.check:
        passed, lines = check(report, previous, [item.strip() for item in args.check.split(",") if item.strip()])
        print("\n".join(lines))
        sys.exit(0 if passed else 1)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
