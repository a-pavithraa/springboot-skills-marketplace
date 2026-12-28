---
name: test-conventions
description: How this project's tests are set up, which shared annotations to use, and what makes a test slow or unreliable here. Use before writing or changing any test in this project, and when a test rule fails.
---

# Tests in this project

Write tests with the `writing-springboot-tests` skill if installed, also when working test-first with `tdd`: it has the Boot 4 wiring and the WireMock and Testcontainers templates. These are the project's own conventions on top of it. Agree the rules of a new `*PropertyTests` with the user before you write the file.

<!-- shared-tests:begin -->
- Tests that start Spring: a controller test is `@WebMvcTest(TheController.class)`, a repository test `@PersistenceTest`, a test of the whole app `@IntegrationTest`. A `@WebMvcTest` takes the layer below as `@MockitoBean` and imports the app's security configuration. Don't add `@MockitoBean`, `@TestPropertySource`, `@ActiveProfiles`, `@Import` or `@DynamicPropertySource` to a test of the whole app or a repository, nor `@DirtiesContext` to any: each makes it start its own copy of the app. Change the shared annotation with the user instead. A test of the whole app starts from the reset `@IntegrationTest` runs: don't add `@Transactional` to it, load its rows with `@Sql` on the class, and assert on the rows it created, by id, not on a table's count.
- Code that runs later (`@Async`, event listeners, `@Scheduled` jobs, message listeners) is tested by waiting for what it does: Awaitility's `await().atMost(...)` or Spring Modulith's `Scenario`, never a sleep, and every wait has a limit.
- Write unit tests that can run side by side with any other test, even while the build runs them one at a time: no `static` state a test changes, the time from an injected `Clock`, no `System.setProperty`, `Locale.setDefault` or `TimeZone.setDefault`, and `Mockito.mockStatic` only in a try-with-resources.
<!-- shared-tests:end -->
<!-- parallel-tests:begin -->
- Test classes run side by side here (`src/test/resources/junit-platform.properties`), and Spring tests one at a time: every Spring test holds `@ResourceLock("spring-context")`, through the shared test annotation, or `@Isolated` (`springTestsHoldTheContextLock`). A test that calls `System.setProperty`, `Locale.setDefault` or `TimeZone.setDefault` holds `@ResourceLock(Resources.SYSTEM_PROPERTIES)`, `LOCALE` or `TIME_ZONE`, a unit test that reads one of them (the default locale or time zone, a system property) holds the same lock with `mode = READ`, as the shared Spring test annotations do, and one that captures output is `@Isolated` (`testsThatChangeGlobalStateHoldItsLock`). These two rules record nothing: fix every violation. Set parallel options only in that properties file, never in the build file.
<!-- parallel-tests:end -->
- In a project with Spring Security, keep the route access test from `writing-springboot-tests` (`route-access-test.java`). When you add a route, add it to that test's list with who may call it.
