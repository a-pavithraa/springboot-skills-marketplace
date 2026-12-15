# Test design: which test, at what scope, and what proves it

## The workflow

1. **Name the contract.** From the code, its callers and the tests next to it, write down what a caller observes (a return value, a stored row, a sent message, a status code, a refusal) and which defect would break it. Invent no business rule: when the code and its callers don't say, ask.
2. **Find the scenarios the code supports.** Boundaries (the smallest and largest valid values and the ones just outside), rejection, rollback, side effects, recovery after a failure. Each is a case only if the code has a path for it.
3. **Pick the smallest scope that still exposes the defect** (table below). A larger scope costs a context and runs slower; a smaller one can't see the defect.
4. **Reuse what the project has:** its shared test annotations, fixtures, `TestcontainersConfiguration` and WireMock declarations. A test that brings its own builds its own context.
5. **Run the focused test**, and for a consequential change show that a representative defect fails it (Selective proof, below).

## Scope

| What can break | Test |
|---|---|
| A calculation or rule inside the domain | Plain JUnit, with properties over generated inputs (`assets/property-test.java`) |
| Orchestration: which collaborator is called, in what order, with what | JUnit with Mockito for the collaborators that leave the process; real objects for the rest |
| HTTP validation, serialisation, status codes, who may call a route | Web slice (`@WebMvcTest`) with the app's security configuration imported |
| A query, a constraint, a mapping | Persistence slice (`@PersistenceTest`) on the production engine in a container |
| A rollback, or a workflow across layers | `@IntegrationTest` |
| What one module asks of another | Module test (`@ApplicationModuleTest`) |
| A call to another service | The client against WireMock (`assets/http-client-wiremock-test.java`) |

## Work that finishes later

Trace the path before writing the test: entry point → transaction → publisher → listener or executor → effect. A test that calls the handler directly and one that goes through the publisher prove different things: the first that the handler is right, the second that it is registered, runs after commit and on its own thread. A workflow test that already waits for the effect is coverage, even if it never names the listener. A listener named only in an import or a mock is not.

Wait for the effect, with a limit: `assets/async-work-test.java`.

## Selective proof

For a regression or a risky change, plant the defect and watch the test fail, then put the code back. Not for every test: pick the one change that would most plausibly break the contract.

| Change | Plant | The test must |
|---|---|---|
| A boundary | Flip `<` to `<=` | Fail on the boundary value |
| An access rule | Allow the role the rule refuses | Fail with the refused persona |
| A query | Drop one predicate | Fail on the row the predicate excludes |
| A side effect (event, message, audit row) | Don't send it | Fail on its absence |
| Context reuse | Add a `@MockitoBean` to one class | Show one more cache miss (`LOGGING_LEVEL_ORG_SPRINGFRAMEWORK_TEST_CONTEXT_CACHE=DEBUG`) |
| A flaky test | Run it 20 times, and in a different order | Pass every time |
