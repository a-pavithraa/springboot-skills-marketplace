# Errors between services: what Spring does, and whether three signals hold up

**Status:** Research finished 2027-01-02. Both pull requests of [Decision and next steps](#decision-and-next-steps) are built. Codex checked the 36 claims against source; its corrections are in the text and listed under [Codex review](#codex-review). The rules were then tried on [172 public repositories](#trial-on-172-public-repositories).

**Goal:** Say how a Spring Boot 4 service should receive, translate and return errors from other services. Then decide whether three proposed `assess.py` signals are sound, or whether the sources show a more serious one.

**Sources:** Primary only. Source was read at the tags of the Boot 4.2.1 generation: [Boot v4.2.1](https://github.com/spring-projects/spring-boot/tree/v4.2.1), [Framework v7.1.1](https://github.com/spring-projects/spring-framework/tree/v7.1.1) and [Security 7.2.1](https://github.com/spring-projects/spring-security/tree/7.2.1), which Boot 4.2.1 [manages](https://github.com/spring-projects/spring-boot/blob/v4.2.1/platform/spring-boot-dependencies/build.gradle#L2962). Framework and Security reference pages were read as the `.adoc` files at those tags. HTTP rules come from [RFC 9110](https://www.rfc-editor.org/rfc/rfc9110), [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457), [RFC 6585](https://www.rfc-editor.org/rfc/rfc6585) and [RFC 8470](https://www.rfc-editor.org/rfc/rfc8470). OpenFeign, Spring Cloud OpenFeign and Resilience4j were read on their default branches on 2027-01-02, not at a release tag.

**Labels:** RAN means the behaviour was observed on Boot 4.2.1 (see [How it was run](#how-it-was-run)). UNVERIFIED means no owner states it and nothing was run. JUDGEMENT means a recommendation, not a fact.

---

## Summary

1. **The most serious finding is not one of the three signals.** A catch-all `@ExceptionHandler(Exception.class)` turns Spring Security's method-security denial into a 500. An authenticated user gets 500 instead of 403, and an anonymous one gets 500 instead of 401. RAN. Our own template, `creating-springboot-projects/assets/exception-handler.java`, does this. Extending `ResponseEntityExceptionHandler` does not prevent it.
2. **An `Optional` return on an HTTP interface does not handle 404.** The call throws `HttpClientErrorException.NotFound`. RAN. `Optional.empty()` needs `NotFoundRestClientAdapterDecorator`, or a 2xx with no body. Our `http-service-client.java` and `resilience-service.java` both declare such a method and never register the decorator.
3. **Bare `@Retryable` and `includes = RuntimeException.class` behaved the same for HTTP errors.** Both retried a 404 three times. RAN. A signal that looks only at `RuntimeException` misses the default. Our `resilience-service.java` and `spring-boot-4-features.md` teach the broad form.
4. **The ProblemDetail-plus-Security signal flags a style difference, not a defect.** No source requires 401 and 403 to carry a problem body. A careless fix is worse than the finding: it drops `WWW-Authenticate`, which RFC 9110 requires on a 401.

| Signal | Verdict |
| --- | --- |
| 1. `Optional` on `@HttpExchange`, nothing handles 404 | **Add**, with the tightened rule |
| 2. `@Retryable` covering everything around an HTTP call | **Add**, including the bare form, with the tightened rule. Retried writes go to the reviewer |
| 3. ProblemDetail advice, Security, no entry point | **Drop** |
| 4. New: catch-all handler hides denied access | **Not yet**: fix our template and cover it in the reviewer's general check. Add the signal once it turns up in a real codebase |

---

## Decision and next steps

The template fix comes first: it is small, and every project that copies the template and uses method security gets the bug.

**Pull request 1: templates for new projects**

- [x] Tests first, failing without the fix: `tests/harness-sample/check-error-templates.sh`. A script test can't see a status, so the check runs the templates. See [the run without the fix](#pull-request-1-without-the-fix).
- [x] `exception-handler.java`: rethrow `AccessDeniedException` and `AuthenticationException` ([the fix](#the-fix)). The method is there by default, and a project without Spring Security deletes it: forgetting that fails the compile, while forgetting to enable a commented-out method ships the bug. It says to leave `renderUnhandledExceptions` off.
- [x] `exception-handler.java`: give each validation error its field, code (the constraint) and message. Override `handleHandlerMethodValidationException` too. No title without a `type`.
- [x] `exception-handler.java`: `DependencyUnavailableException` to 503 and `DependencyFailedException` to 502.
- [x] `http-service-client.java`: translate failures in the one class that calls the client.
- [x] `resilience-service.java` and `spring-boot-4-features.md`: retry only `DependencyUnavailableException`, and a write only when repeating it is safe.
- [x] `architecture-guide.md`: each service owns its handler and exceptions; share the error format and codes, not the handler; never forward another service's message.

Changed from the first version of this plan, after reading it against the templates:

- **No 404 decorator.** It works per group, and the template's interface also has `List` methods, which it turns into `null` ([section A](#default)). The caller catches `NotFound` instead, and the interface no longer returns `Optional`.
- **"Unavailable" is now defined:** no answer, a broken-off one, 502, 503 or 504. Sections C and D disagreed: C retries those three statuses, D answers every 5xx with a 502, which isn't retried. A timeout is a 503 here, not D's 504, so that one exception means "a retry can help".
- **The rejected value also hides in Spring's own message** when a form field has the wrong type, so the handler replaces that message. RAN.
- **`handleHandlerMethodValidationException` also gets return values**, which are our fault: still a 500. RAN.
- **The client and retry templates didn't compile.** They used types nothing declared, and no check compiled the client. They now do, in `check.sh` too, and CI runs when a template changes.

<a id="pull-request-1-without-the-fix"></a>
**Pull request 1 without the fix.** RAN 2027-01-02: the final tests of `check-error-templates.sh` against the templates of `a526697`.

- Error handler, unchanged: 15 of 18 fail. A refused user and a caller who isn't logged in both get 500, and no validation error names its field.
- Client and retry: they don't compile as they were. With only the missing types and plain methods that pass each call on, 23 of 27 fail, with the JDK client and with Reactor Netty alike. Every outage is a 500, and a 404, a 400 and a 500 are each retried for 7 seconds.
- With the fix, all pass.

Codex then reviewed the change twice. These findings were real and are fixed, each with a test that failed first:

- **Reactor Netty's timeout while the body is read** wasn't an outage. Spring Boot picks Netty by itself once WebClient brings it in, so the tests now run with both clients.
- **A constrained parameter** was named as in Java, not as in the request (`limit` for `@RequestParam("page-size")`).
- **The client's search methods** had no translating method in the class that callers must use.
- **An empty answer** came through as a success holding `null`, or as "not found". It is a 502 now.
- **A content type that can't be read** throws `InvalidMediaTypeException`, not a `RestClientException`. It was a 500 and is a 502 now.
- **A constraint on the parameters together** was left out when one of them was wrong by itself too.
- **The check said ok when Maven skipped the tests**, such as with `MAVEN_ARGS=-DskipTests`.

Rejected:

- A 502 for every 4xx of the other service. It refused our request, so the fault is ours: a 500, as in [section D](#d-500-502-503-or-504).
- Removing a map's key from a field's path, since `prices[EUR]` needs it, and filtering messages that quote the value, which is the constraint's own choice. Hibernate Validator's `LuhnCheck`, `Mod10Check` and `Mod11Check` do quote it. The template says so.

Out of a handler's reach: Spring 7.1.1 lets a request through that breaks only a constraint on the parameters together, since `MethodValidationResult.hasErrors()` looks at single parameters alone. RAN: 200.

**Pull request 2: existing projects**

- [x] `code-reviewer/references/spring-boot-4-patterns.md`, one general check: does each kind of failure reach the client with the right status? Look for a catch-all that turns access refused, not logged in, bad input, not found, conflict or another service's outage into 500. `@PreAuthorize` is one example, not the check.
- [x] Same file: a fallback that shows an outage as "not found", a retried write that isn't safe to repeat, and another service's message passed on.
- [x] `assess.py`: signals 1 and 2 with the [tightened rules](#trial-on-172-public-repositories). Describe them in `assess-details.md` and test them.
- [x] `references/gates.md`: the catch-all rule's base class doesn't cover Spring Security's exceptions.

Changed while building it:

- **The reviewer now opens that file for error handling.** `SKILL.md` named it only for migration patterns, so a review of an error handler would not have read the check.
- **Signal 1 reports only when the project sets its HTTP interfaces up itself.** The rule from the trial stayed silent on `folio-org/mod-tlr` by luck: its pattern for `onStatus(` also matched `getTransactionStatus(`. That module takes a library's proxy factory by its bean's name, which the signal now looks for.
- **Signal 2 no longer trusts every `catch`.** A `catch` that throws the same exception again changes nothing, and a retry of everything repeats the project's own translated exception too. So does a retry that names Spring's exception, when the translated one keeps it as its cause: Framework's `DefaultRetryPolicy` and Spring Retry's `SimpleRetryPolicy` both look through the causes. This added four true hits in three repositories.
- **A retried write is named in the signal's advice, not reported by itself**, as decided.

Trial of the final code, run on each module of the same 172 repositories: 3 hits for signal 1 and 32 for signal 2. All but one of the trial's hits are there; that one is in a module without an application class, which `assess.py` doesn't assess alone. The code behind each distinct signal 2 hit was read, leaving out copies: each repeats a 4xx. Several send a write, among them two card charges, an ERP booking and a client registration. The rules were tuned on these repositories, so this says little about others.

Codex reviewed it and found eight things, all real and fixed: a translated exception that keeps its cause; the reviewer's and the gate's advice without `renderUnhandledExceptions`; a 500 for every refusal, though the client's own token or input can be what failed (corrected in `architecture-guide.md` too); and in the scan a retry with a single attempt, `notRecoverable` read as a retry list, a `catch` that never sees a 4xx, another client's exceptions, and a nested type named as the owner. Two regular expressions that took seconds on a long run of spaces or letters were found beside it.

**Decided against**

- A signal for 401 and 403 in another format: nothing requires it, and a careless fix loses `WWW-Authenticate`.
- A signal for every retried POST: a scan can't tell a read from a write.
- A harness gate for any of this: no finding from a real codebase yet.
- The 403 signal for now: it fired 3 times in 172 repositories, and 22 of 24 guarded modules already handle the denial.

---

## A. HTTP service clients and 404

### Default

- "By default, clients raise an exception for 4xx and 5xx HTTP status codes." Source: [REST clients, Error Handling](https://docs.spring.io/spring-framework/reference/integration/rest-clients.html#rest-http-service-client-exceptions).
- The return type does not change that. `HttpServiceMethod` wraps the result with `Optional.ofNullable(response)` only after the adapter returns ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/service/invoker/HttpServiceMethod.java#L443)). `RestClientAdapter` calls `retrieve()`, so the exception comes first ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/client/support/RestClientAdapter.java)).

RAN, `RestClient`, a 404 with a problem body:

| Return type | Default | With the decorator |
| --- | --- | --- |
| `Optional<T>` | throws `NotFound` | `Optional.empty()` |
| `ResponseEntity<T>` | throws `NotFound` | a 404 entity with no body |
| nullable `T` | throws `NotFound` | `null` |
| `Optional<ResponseEntity<T>>` | throws `NotFound` | a **present** Optional holding a 404 entity |
| `List<T>` | throws `NotFound` | **`null`, not an empty list** |
| `void` | throws `NotFound` | still throws `NotFound` |

The last three rows are easy to miss. The decorator overrides only `exchangeForBody`, `exchangeForBodilessEntity` and `exchangeForEntity`, and returns `null` for a body ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/client/support/NotFoundRestClientAdapterDecorator.java)). `WebClient` behaves the same for `Optional`, with and without `NotFoundWebClientAdapterDecorator`. RAN.

### Registering the decorator

The reference shows `HttpServiceProxyFactory.builderFor(adapter).exchangeAdapterDecorator(NotFoundRestClientAdapterDecorator::new)` ([Decorating the Adapter](https://docs.spring.io/spring-framework/reference/integration/rest-clients.html#rest-http-service-client-adapter-decorator)). For `@ImportHttpServices` groups, `Groups.forEachProxyFactory` gives access to the same builder ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/service/registry/HttpServiceGroupConfigurer.java)). This worked. RAN:

```java
@Bean
RestClientHttpServiceGroupConfigurer notFoundIsEmpty() {
    return groups -> groups.filterByName("stock").forEachProxyFactory((group, factory) ->
            factory.exchangeAdapterDecorator(NotFoundRestClientAdapterDecorator::new));
}
```

Boot 4.2.1 has no property and no auto-configuration for it. Neither decorator's name nor `exchangeAdapterDecorator` occurs anywhere in the Boot repository at that tag. The client properties are base URL, default headers, API version, redirects, timeouts, cookies and SSL ([`HttpClientProperties`](https://github.com/spring-projects/spring-boot/blob/v4.2.1/module/spring-boot-http-client/src/main/java/org/springframework/boot/http/client/autoconfigure/HttpClientProperties.java), [`HttpClientSettingsProperties`](https://github.com/spring-projects/spring-boot/blob/v4.2.1/module/spring-boot-http-client/src/main/java/org/springframework/boot/http/client/autoconfigure/HttpClientSettingsProperties.java)).

### Status handlers and the decorator

- A `defaultStatusHandler` that throws its own exception for 404 preempts the decorator, because the decorator catches only `HttpClientErrorException.NotFound`. RAN: the custom exception came out.
- A handler limited to 5xx leaves the decorator working. RAN.
- The first matching handler wins, and the built-in one is last ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/client/DefaultRestClient.java#L887)).

### Every way to get an empty Optional

| Way | Result on 404 | Evidence |
| --- | --- | --- |
| The decorator | empty | RAN |
| A status handler that returns without throwing, 404 has no body | empty | RAN |
| The same handler, 404 has a JSON body | **a present Optional holding an object whose fields are all null** | RAN |
| The API answers 204, or 200 with no body | empty, no decorator needed | RAN |
| A custom `HttpExchangeAdapter` or `HttpExchangeAdapterDecorator` | whatever it returns | [contract](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/service/invoker/HttpExchangeAdapterDecorator.java) |
| `RestTemplateAdapter` with an error handler that ignores 404 | expected to match the status-handler rows | UNVERIFIED |
| An interceptor that rewrites the 404 | depends on the interceptor | UNVERIFIED |

Two more designs handle 404 without an empty Optional. A caller can catch `HttpClientErrorException.NotFound`. An advice can map that exception to a response. Both are legitimate, and both make the `Optional` misleading: it is never empty because of a 404.

The third row matters most. A handler that does nothing is not a safe way to ignore 404. The response body is still read, so the error document becomes a DTO. The reference names "suppressing error status codes" as an option but does not warn about this.

### OpenFeign

- Feign throws on 404 unless `dismiss404` is set ([`InvocationContext`](https://github.com/OpenFeign/feign/blob/110867f1b61f53c59f982300c83b184e512ac720/core/src/main/java/feign/InvocationContext.java#L119)).
- `@FeignClient(dismiss404 = false)` is the default: "whether 404s should be decoded instead of throwing FeignExceptions" ([source](https://github.com/spring-cloud/spring-cloud-openfeign/blob/151c251b387765e3a5bad89a01ac1800e0176e52/spring-cloud-openfeign-core/src/main/java/org/springframework/cloud/openfeign/FeignClient.java#L80)).
- `OptionalDecoder` returns empty for 404 and 204 ([source](https://github.com/OpenFeign/feign/blob/110867f1b61f53c59f982300c83b184e512ac720/core/src/main/java/feign/optionals/OptionalDecoder.java#L41)). Plain Feign doesn't need it: at the same revision `DefaultDecoder` answers a 404 or 204 with `Util.emptyValueOf`, which maps `Optional` to an empty one.
- So `dismiss404` is what matters: without it the response never reaches a decoder. This is from source, not run: UNVERIFIED at runtime. Spring Cloud also has a `dismiss404` client property.

---

## B. What the clients throw

RAN with the JDK client, and again with Reactor Netty:

| Failure | `RestClient` | `WebClient` |
| --- | --- | --- |
| 4xx | `HttpClientErrorException` subclass | `WebClientResponseException` subclass |
| 5xx | `HttpServerErrorException` subclass | `WebClientResponseException` subclass (from source, not run) |
| Refused connection | `ResourceAccessException` | `WebClientRequestException` |
| Timeout before the headers | `ResourceAccessException` | `WebClientRequestException` |
| Body stalls after the headers | **JDK: plain `RestClientException`. Reactor Netty: Netty's raw `ReadTimeoutException` if none of the body came, a `RestClientException` around it if some did** | not run |
| Body is not valid JSON | `RestClientException`, caused by `HttpMessageNotReadableException` | `DecodingException` |
| No converter for the content type | `UnknownContentTypeException` | `WebClientResponseException` |

Consequences:

- Catching only `ResourceAccessException` misses a timeout while the body is read. Catching `RestClientException` misses Reactor Netty's case, whose exception is not one. Looking for an `IOException` among the causes misses both of Netty's, since `ReadTimeoutException` is none. Other request factories are UNVERIFIED.
- `WebClient`'s `DecodingException` is neither of the two `WebClient*Exception` types.
- **Status handlers never see I/O failures.** They run after a response arrives. RAN: the predicate was called 0 times across a timeout and a refused connection. Translate I/O failures where the client is called.
- A `RuntimeException` thrown in a status handler comes out unchanged. RAN.
- An `IOException` or `UncheckedIOException` thrown there is wrapped. `body()` gives `RestClientException`, and `toBodilessEntity()` gives `ResourceAccessException` for an `IOException`. RAN. The code is [here](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/client/DefaultRestClient.java#L205).
- With `exchange()`, status handlers do not apply at all ([reference](https://docs.spring.io/spring-framework/reference/integration/rest-clients.html)).
- By default, the message of a `RestClientResponseException` contains the other service's response body ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/client/StatusHandler.java#L99), `getErrorMessage`). Returning `e.getMessage()` forwards that body.
- An uncaught downstream 404 becomes our 500, with or without the catch-all. RAN. That default is sound: the other service's 404 is not automatically ours.

---

## C. Retries

### `@Retryable` in Framework 7

Source: [`Retryable`](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-context/src/main/java/org/springframework/resilience/annotation/Retryable.java) and [Resilience Features](https://docs.spring.io/spring-framework/reference/core/resilience.html).

| Attribute | Default | Meaning |
| --- | --- | --- |
| `includes` (alias `value`) | empty | "leading to a retry attempt for any exception" |
| `excludes` | empty | types never retried |
| `predicate` | retries any | a `MethodRetryPredicate` class, applied after the two above |
| `maxRetries` | 3 | retries after the first call, so 4 calls in total |
| `delay` | 1000 ms | wait between attempts |

- Types match the thrown exception **and its nested causes**. RAN: `includes = IOException.class` retried a refused connection, because `ResourceAccessException` has an `IOException` cause. It did not retry a 404 or a 500.
- After the last attempt a synchronous method throws the original exception, not a `RetryException` ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-context/src/main/java/org/springframework/resilience/retry/AbstractRetryInterceptor.java#L139)). RAN. A reactive method goes through Reactor's `Retry.backoff`, whose default wraps the last failure when retries run out (from source, not run).

RAN, number of calls:

| Declaration | 404 | 500 | Refused |
| --- | --- | --- | --- |
| bare `@Retryable` | **4** | 4 | 4 |
| `includes = RuntimeException.class` | **4** | 4 | 4 |
| `includes = IOException.class` | 1 | 1 | 4 |
| `excludes = HttpClientErrorException.class` | 1 | 4 | 4 |
| `includes = {HttpServerErrorException.class, ResourceAccessException.class}` | 1 | 4 | 4 |

So the bare form has the same problem as `RuntimeException.class`, slightly wider. At the default delay, each 404 waits about 3 seconds before it fails.

Resilience4j has the same default: with no configured exceptions its predicate is `throwable -> true` ([source](https://github.com/resilience4j/resilience4j/blob/2671d78c7b9852f9947199a932b26e050c0c6d65/resilience4j-retry/src/main/java/io/github/resilience4j/retry/RetryConfig.java#L43)). Spring Cloud OpenFeign's default is `Retryer.NEVER_RETRY` ([source](https://github.com/spring-cloud/spring-cloud-openfeign/blob/151c251b387765e3a5bad89a01ac1800e0176e52/spring-cloud-openfeign-core/src/main/java/org/springframework/cloud/openfeign/FeignClientsConfiguration.java#L151)).

### What HTTP allows

The method matters before the status does.

- PUT, DELETE and the safe methods are idempotent. They can be repeated after a communication failure. Source: [RFC 9110, 9.2.2](https://www.rfc-editor.org/rfc/rfc9110#section-9.2.2).
- A client "SHOULD NOT automatically retry a request with a non-idempotent method" unless it knows the request is actually idempotent, or that the first one was never applied. Same section. An idempotency key the other service honours is one such means (JUDGEMENT; the RFC does not name it).
- "A client SHOULD NOT automatically retry a failed automatic retry." Same section. Read literally, this argues against `maxRetries = 3`. Spring's default goes beyond it.

| Status | What the specification says |
| --- | --- |
| 408 | The client MAY repeat the request ([15.5.9](https://www.rfc-editor.org/rfc/rfc9110#section-15.5.9)) |
| 425 | Applies to TLS early data. A user agent SHOULD retry automatically, not in early data ([RFC 8470, 5.2](https://www.rfc-editor.org/rfc/rfc8470#section-5.2)) |
| 429 | MAY carry `Retry-After`. No rule on automatic retry ([RFC 6585, 4](https://www.rfc-editor.org/rfc/rfc6585#section-4)) |
| 503 | Temporary. MAY carry `Retry-After` ([15.6.4](https://www.rfc-editor.org/rfc/rfc9110#section-15.6.4)) |
| 403 | The client SHOULD NOT automatically repeat with the same credentials ([15.5.4](https://www.rfc-editor.org/rfc/rfc9110#section-15.5.4)) |
| 500, 502, 504 | No statement on retry. 9.2.2 governs |

`Retry-After` is a date or a number of seconds ([10.2.3](https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3)). `@Retryable` has no attribute that reads it. Honouring it needs code.

JUDGEMENT: on GET, PUT and DELETE, retry I/O failures, 502, 503 and 504, plus 429 if the wait is honoured. Never retry other 4xx. On POST and PATCH, retry only with an idempotency key.

---

## D. 500, 502, 503 or 504

What RFC 9110 says:

- **502**: the server, "while acting as a gateway or proxy, received an invalid response from an inbound server" ([15.6.3](https://www.rfc-editor.org/rfc/rfc9110#section-15.6.3)).
- **504**: the same role, but "did not receive a timely response from an upstream server" ([15.6.5](https://www.rfc-editor.org/rfc/rfc9110#section-15.6.5)).
- **503**: "currently unable to handle the request due to a temporary overload or scheduled maintenance" ([15.6.4](https://www.rfc-editor.org/rfc/rfc9110#section-15.6.4)).
- **500**: "an unexpected condition" ([15.6.1](https://www.rfc-editor.org/rfc/rfc9110#section-15.6.1)).
- A gateway "translates received requests and forwards them inbound". One intermediary may act as origin server or gateway "based on the nature of each request" ([3.7](https://www.rfc-editor.org/rfc/rfc9110#section-3.7)).

Where it is silent: an ordinary service that calls another one to build its own answer. It is an origin server. The RFC neither permits nor forbids 502 and 504 there. It also does not say that 503 covers a dependency's outage.

JUDGEMENT, not specification. No Spring source prescribes this table:

| What happened | Answer |
| --- | --- |
| The dependency timed out | 504 |
| It answered 5xx, or something unreadable | 502 |
| It refused the connection, or our circuit breaker is open | 503, with `Retry-After` only if the time is known |
| It rejected **our** request (400, 401, 403) | 500: our bug or our credentials, not the caller's |
| It answered 404 | our own domain's answer: a 404 if the caller named that resource, otherwise not |

A team that returns 503 for every dependency failure is not wrong. Consistency matters more than the choice. No signal should judge it.

---

## E. ProblemDetail

### `type` or an extension

- "Consumers MUST use the 'type' URI ... as the problem type's primary identifier" ([RFC 9457, 3.1.1](https://www.rfc-editor.org/rfc/rfc9457#section-3.1.1)).
- With no `type` it is `about:blank`: "no additional semantics beyond that of the HTTP status code" ([4.2.1](https://www.rfc-editor.org/rfc/rfc9457#section-4.2.1)).
- Extensions belong to a problem type, and clients MUST ignore ones they don't recognise ([3.2](https://www.rfc-editor.org/rfc/rfc9457#section-3.2)).

So a `code` extension with no `type` works, but the error's identity sits outside the standard field. Our template does this. The stricter form is an absolute `type` URI. A `code` may stay beside it for existing clients (JUDGEMENT).

### Title

- With `about:blank`, the title SHOULD be the HTTP status phrase ([4.2.1](https://www.rfc-editor.org/rfc/rfc9457#section-4.2.1)).
- Our template sets "Validation Error" and "Resource Not Found" with no `type`. That goes against this SHOULD. Set a `type`, or leave the title alone: `ProblemDetail.getTitle()` falls back to the reason phrase ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/http/ProblemDetail.java)).

### Field errors

- Neither Framework nor Boot adds a list of field errors. `MethodArgumentNotValidException` has the fixed detail "Invalid request content." ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/bind/MethodArgumentNotValidException.java#L46)). `HandlerMethodValidationException` says "Validation failure" ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/method/annotation/HandlerMethodValidationException.java#L64)). RAN: neither response had an `errors` member.
- The errors are available as message arguments, so a `MessageSource` can put them in `detail` ([reference](https://docs.spring.io/spring-framework/reference/web/webmvc/mvc-ann-rest-exceptions.html#mvc-ann-rest-exceptions-i18n)). RFC 9457 tells clients not to parse `detail`.
- RFC 9457's example has `errors`, an array of `detail` and `pointer` (a JSON Pointer such as `#/age`) ([section 3](https://www.rfc-editor.org/rfc/rfc9457#section-3)). It calls that type fictional. It is a pattern, not a standard member.
- A handler extending `ResponseEntityExceptionHandler` must override **both** `handleMethodArgumentNotValid` (a validated body) and `handleHandlerMethodValidationException` (constraints on parameters). Our template overrides only the first. RAN: a bad `@Min` request parameter gave no errors, and a bad body gave them.
- Our template's `errors` are bare messages such as "must not be blank", with no field name. RAN. A client can't tell which field failed.

### Leaks and forwarding

- Problem details "are not a debugging tool" ([RFC 9457, 4](https://www.rfc-editor.org/rfc/rfc9457#section-4)). Implementation details such as a stack dump should stay out ([5](https://www.rfc-editor.org/rfc/rfc9457#section-5)). Spring also advises customising its own exceptions' details "to avoid revealing implementation details" ([reference](https://docs.spring.io/spring-framework/reference/web/webmvc/mvc-ann-rest-exceptions.html#mvc-ann-rest-exceptions-i18n)).
- A caller reads the body with `getResponseBodyAs(ProblemDetail.class)` ([reference](https://docs.spring.io/spring-framework/reference/web/webmvc/mvc-ann-rest-exceptions.html#mvc-ann-rest-exceptions-client)).
- The RFC does not say whether to forward another service's problem. JUDGEMENT: don't. Its `type`, `detail` and extensions are that API's contract. Map the types you know to your own, and log the rest.

### New in 7.1

- `instance` is no longer filled with the request path ([reference](https://docs.spring.io/spring-framework/reference/web/webmvc/mvc-ann-rest-exceptions.html#mvc-ann-rest-exceptions-render)).
- `WebMvcConfigurer.configureProblemDetails(c -> c.renderUnhandledExceptions(true))` renders every unhandled exception as a problem, with a 500 that never carries the message ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-web/src/main/java/org/springframework/web/method/annotation/ProblemDetailExceptionHandler.java)). It is off by default, and nothing in Boot 4.2.1 turns it on. It could replace a handwritten catch-all, but it has the same security problem as one. See F.

---

## F. Spring Security: 401 and 403

### Two paths

`ExceptionTranslationFilter` wraps the rest of the chain. It catches `AuthenticationException` and `AccessDeniedException` and calls the entry point or the access-denied handler ([reference](https://docs.spring.io/spring-security/reference/servlet/architecture.html#servlet-exceptiontranslationfilter), [source](https://github.com/spring-projects/spring-security/blob/7.2.1/web/src/main/java/org/springframework/security/web/access/ExceptionTranslationFilter.java#L123)).

1. **URL rules** are checked in a filter, before `DispatcherServlet`. No `@RestControllerAdvice` can see that denial.
2. **Method security** throws inside the controller or service. Spring MVC's exception resolvers see it **first**. It reaches the filter only if no handler takes it.

### The catch-all turns 403 into 500

`AccessDeniedException` [extends `RuntimeException`](https://github.com/spring-projects/spring-security/blob/7.2.1/core/src/main/java/org/springframework/security/access/AccessDeniedException.java#L27). A handler for `Exception`, `RuntimeException` or `Throwable` therefore takes it. RAN with our template unchanged:

| Request | No advice | Our template | Template plus the fix |
| --- | --- | --- | --- |
| Service method denied, logged in | 403 | **500** | 403 |
| Service method denied, anonymous | 401 with `WWW-Authenticate` | **500, header gone** | 401 with `WWW-Authenticate` |
| Controller method denied, logged in | 403 | **500** | 403 |
| URL rule denied, logged in | 403 | 403 | 403 |

Each denial is also logged as "Unexpected exception" at ERROR, so it can trigger alerts.

Evidence against was looked for, and it does not save us:

- `@EnableMethodSecurity` does register a resolver that rethrows `AccessDeniedException`. It inserts it just before `DefaultHandlerExceptionResolver`, which is after the one that runs `@ExceptionHandler` methods ([source](https://github.com/spring-projects/spring-security/blob/7.2.1/config/src/main/java/org/springframework/security/config/annotation/method/configuration/AuthorizationProxyWebConfiguration.java#L51)). The catch-all wins.
- The Security reference says method-security denials are caught by `ExceptionTranslationFilter` and give a 403 ([method security](https://docs.spring.io/spring-security/reference/servlet/authorization/method-security.html)). No warning about a catch-all was found in its servlet pages.
- `ResponseEntityExceptionHandler` does not list `AccessDeniedException`. Our existing rule `catchAllHandlersLeaveSpringErrorsTheirStatus` asks for that base class, so a project can pass the rule and still have this bug.
- Framework's own `renderUnhandledExceptions(true)` also gives 500 here. RAN.

### The fix

```java
/** Spring Security answers these: 401 or 403, with its own headers. */
@ExceptionHandler({AccessDeniedException.class, AuthenticationException.class})
void leaveToSpringSecurity(RuntimeException e) {
    throw e;
}
```

**The rethrow works only while Framework's fallback is off, which is the default.** RAN, with the template as the base:

| Request | Template | With the rethrow | Rethrow and `renderUnhandledExceptions(true)` |
| --- | --- | --- | --- |
| Denied, logged in | 500 | 403 | **500** |
| Denied, anonymous | 500 | 401 with `WWW-Authenticate` | **500** |
| `AuthenticationException` from a controller | 500 | 401 with `WWW-Authenticate` | **500** |
| Denial wrapped in another exception | 500 | **500** | **500** |

When a handler method throws, `ExceptionHandlerExceptionResolver` calls the fallback before it continues the chain ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-webmvc/src/main/java/org/springframework/web/servlet/mvc/method/annotation/ExceptionHandlerExceptionResolver.java#L571)). A project that turns the fallback on needs a `HandlerExceptionResolver` ordered before that one, which lets security exceptions pass (Codex's suggestion, not run). The template already has its own catch-all, so it has no use for the fallback: say so beside the handler.

Rethrowing is documented: the exception "is propagated through the remaining resolution chain, as though the given `@ExceptionHandler` method would not have matched" ([reference](https://docs.spring.io/spring-framework/reference/web/webmvc/mvc-controller/ann-exceptionhandler.html)). RAN.

Do not map `AccessDeniedException` to 403 in the advice without thought. An anonymous caller should get 401, and `ExceptionTranslationFilter` is what makes that choice.

The template can't import these types in a project without Spring Security. It needs a conditional block or an instruction.

WebFlux was not run: UNVERIFIED there.

### ProblemDetail in Security

Spring Security 7.2.1 has none: neither `ProblemDetail` nor `problem+json` occurs in its Java, Kotlin or docs. Boot's `spring.mvc.problemdetails.enabled` only adds a `ResponseEntityExceptionHandler` advice ([source](https://github.com/spring-projects/spring-boot/blob/v4.2.1/module/spring-boot-webmvc/src/main/java/org/springframework/boot/webmvc/autoconfigure/WebMvcAutoConfiguration.java#L682)). Basic gives Boot's `/error` JSON, and Bearer gives an empty body. RAN.

### Keeping `WWW-Authenticate`

- A server sending 401 MUST send `WWW-Authenticate` with at least one challenge ([RFC 9110, 15.5.2](https://www.rfc-editor.org/rfc/rfc9110#section-15.5.2)).
- **Bearer:** call `BearerTokenAuthenticationEntryPoint` first, then write the body. It adds the header and calls `setStatus` ([source](https://github.com/spring-projects/spring-security/blob/7.2.1/oauth2/oauth2-resource-server/src/main/java/org/springframework/security/oauth2/server/resource/web/BearerTokenAuthenticationEntryPoint.java#L93)). RAN: header and body both arrived. Its access-denied counterpart also adds the header, with `insufficient_scope`.
- **Basic:** the same trick fails. `BasicAuthenticationEntryPoint` calls `sendError` ([source](https://github.com/spring-projects/spring-security/blob/7.2.1/web/src/main/java/org/springframework/security/web/authentication/www/BasicAuthenticationEntryPoint.java#L66)), so Boot's error page replaced the body. RAN. Set the header by hand.
- **One entry point is not enough.** `exceptionHandling(...)` covers a missing login. A bad password or token is answered by the entry point of `httpBasic(...)` or `oauth2ResourceServer(...)`. RAN: with only the first one set, a bad token still had an empty body and a bad password still had Boot's JSON.

---

## G. A shared handler

- Advices are tried in order, and the first one with **any** match wins ([source](https://github.com/spring-projects/spring-framework/blob/v7.1.1/spring-webmvc/src/main/java/org/springframework/web/servlet/mvc/method/annotation/ExceptionHandlerExceptionResolver.java#L669)). A closer match in a later advice is never considered. A match on a nested cause counts too.
- Spring recommends "declaring your primary root exception mappings on a `@ControllerAdvice` prioritized with a corresponding order" ([reference](https://docs.spring.io/spring-framework/reference/web/webmvc/mvc-controller/ann-exceptionhandler.html)).
- Handlers in a controller run before those in an advice ([reference](https://docs.spring.io/spring-framework/reference/web/webmvc/mvc-controller/ann-advice.html)).
- Boot's own problem-details advice has order 0, and it backs off when the application has a `ResponseEntityExceptionHandler` bean ([source](https://github.com/spring-projects/spring-boot/blob/v4.2.1/module/spring-boot-webmvc/src/main/java/org/springframework/boot/webmvc/autoconfigure/WebMvcAutoConfiguration.java#L682)).

JUDGEMENT: put a catch-all in exactly one advice, with the lowest precedence. Specific advices need an explicit `@Order`. A shared library's catch-all without an order is a risk, since it can hide the application's own handlers.

---

## The signals

`assess.py` signals are text scans of `src/main/java` with comments blanked. They report what a reader should check, and do not fail the build. The repository's rule is that a new check enters as a signal.

A rough prototype first ran over 21 public repositories. The larger trial below replaces its counts.

### Signal 1: `Optional` on an HTTP interface, and nothing handles 404

**Verdict: add, narrowed.** The trial added one more condition: stay silent when the code is handed an `HttpServiceProxyFactory` it never builds.

Rule: report a method when all of these hold.

1. It has `@GetExchange`, or `@HttpExchange(method = "GET")`, and returns `Optional<...>` but not `Optional<ResponseEntity<...>>`.
2. Nowhere in main code is there `NotFoundRestClientAdapterDecorator`, `NotFoundWebClientAdapterDecorator`, `exchangeAdapterDecorator(`, `HttpExchangeAdapterDecorator`, `defaultStatusHandler(`, `onStatus(`, `setErrorHandler(`, `HttpClientErrorException.NotFound` or `WebClientResponseException.NotFound`.

Don't exempt a project for containing `NOT_FOUND` or `404`. Most exception handlers do.

Report once per interface. Text: "returns Optional, but a 404 throws `HttpClientErrorException.NotFound`; only a 2xx with no body gives an empty one."

- **False positives:** the API answers 204 or an empty 200 when nothing is there. The decorator is registered in a shared library: `folio-org/folio-spring-support` ships exactly that. A caller catches the parent `HttpClientErrorException` and checks the status.
- **False negatives:** one decorated group hides an undecorated one. A throwing `defaultStatusHandler` silences the signal although the `Optional` still never turns empty. Nullable and `ResponseEntity` returns with a dead 404 branch. Feign's `Optional` without `dismiss404`. Kotlin.

### Signal 2: `@Retryable` around an HTTP call

**Verdict: change.** As proposed it misses the bare form, which is the default and the one the reference shows first.

Rule: report a `@Retryable` (Framework or Spring Retry) when both hold.

1. It has no `excludes`, `predicate`, `noRetryFor` or `exceptionExpression`. And it either names no exception type, or names `Exception`, `RuntimeException`, `Throwable`, `RestClientException`, `RestClientResponseException` or `WebClientResponseException`.
2. Its method, or one it calls in the same class, calls a field whose type is an `@HttpExchange` or `@FeignClient` interface, `RestClient`, `RestTemplate` or `WebClient`. Or the annotation sits on such an interface.

Say which case it is:

- The call is a POST or PATCH: "may repeat a write the other service already applied". This is the serious one. Narrow `includes` do **not** fix it, so consider reporting it for any `@Retryable` on a POST or PATCH with no idempotency header in the class.
- Otherwise: "also retries 4xx, which fails the same way each time".

Read the arguments with balanced parentheses, as `annotation()` in `assess.py` does. The first prototype used a regular expression, lost the arguments after a nested `toMillis()`, and reported two narrow declarations as bare.

- **False positives:** the client already turns 4xx into a checked result. The 404 is expected to clear up, such as reading just after creating. The POST is idempotent by contract.
- **False negatives:** calls through another bean. `RetryTemplate`. Resilience4j's `@Retry`, whose settings are in YAML. Custom annotations carrying `@Retryable`.

### Signal 3: ProblemDetail advice, Security, and no entry point

**Verdict: drop.**

- Nothing requires it. RFC 9457 does not ask an API to use problem details for every error. No Spring page read here asks for it. Bearer clients can read the reason from the `WWW-Authenticate` header.
- It fires on correct applications: those with form login, and API services content with a status and a header.
- It goes silent on incorrect ones. One entry point satisfies the scan. RAN: that setup lost `WWW-Authenticate` on a missing login and still gave the default body for a bad token.
- Its obvious fix can break a MUST.

Put it in guidance instead: if clients need one error format, set the entry point on each login mechanism, set the access-denied handler, and keep the header.

A variant was considered: a custom entry point that sets 401 without `WWW-Authenticate`. It breaks the RFC, but Security ships one itself, [`HttpStatusEntryPoint`](https://github.com/spring-projects/spring-security/blob/7.2.1/web/src/main/java/org/springframework/security/web/authentication/HttpStatusEntryPoint.java#L51), and browser applications omit the header on purpose to avoid the login popup (JUDGEMENT). It suits a review line, not a signal.

### Signal 4 (new): a catch-all handler hides denied access

**Verdict: a sound rule, not added yet.** It is a wrong status on a security decision, it is silent in tests that assert only URL rules, and our own template produces it. But the trial found few cases, so fix the template and use the reviewer's general check first.

Rule: report the handler when all of these hold within one build module or its dependents.

1. A class with `@ControllerAdvice` or `@RestControllerAdvice` has an `@ExceptionHandler` for `Exception`, `RuntimeException` or `Throwable`. Read the annotation, and the parameter when the annotation names no type, as `catchesAll` in `CodeRulesSupport` does.
2. Main code has `@EnableMethodSecurity`, `@EnableGlobalMethodSecurity` or `@EnableReactiveMethodSecurity`, and at least one `@PreAuthorize`, `@PostAuthorize`, `@Secured` or `@RolesAllowed`. Or it throws Spring Security's `AccessDeniedException` itself.
3. No advice class mentions `AccessDeniedException` or `AuthorizationDeniedException`. Ignore `java.nio.file.AccessDeniedException`. Check the whole class, not only the annotation: JHipster's `ExceptionTranslator` handles it in a helper method, and the first prototype reported it wrongly.

Text: "method security's denial reaches this handler before Spring Security, so the caller gets this handler's status instead of 401 or 403."

- **False positives:** an advice limited to packages with no guarded calls. A custom `HandlerExceptionResolver` ordered first. A module that is never deployed with the guarded one. Guards used only outside HTTP requests.
- **False negatives:** the denied-access handler is in a later-ordered advice, so it never runs. Denial mapped to 403 for anonymous callers too. `AuthenticationException` from a login controller, which also becomes a 500 (RAN). Handlers in a shared library. `renderUnhandledExceptions(true)`: add it as an alternative to condition 1.

A test proves it for one project: call a guarded endpoint as a user without the role, and expect 403.

---

## Trial on 172 public repositories

Shallow clones of 2027-01-02, found by searching GitHub for the code the signals look for. So the trial shows whether a signal is right when it fires, not how common a problem is. Nothing was built or run: every reading is from the code. Many are samples or learning projects. The rules were tightened on the same repositories, so the second count flatters them.

| Signal | First rule | Tightened | Reading |
| --- | --- | --- | --- |
| 4. Catch-all hides denied access | 3 | 3 | All three look real; one is on a path a request rarely takes. |
| 1. `Optional`, 404 not handled | 25 | 3 | The 22 dropped were false: three FOLIO modules get a proxy factory from a shared library that registers the decorator. The three left look real. |
| 2. Retry covers every error | 26 | 22 in 9 repositories | At least two of those dropped were false: the method turned 4xx into its own exception first. Not all 22 were read. |
| 2. Retried POST | 62 | 7 | Most of the 62 were reads sent as POST (GraphQL, tokens, lookups) or retried only the team's own exception. Of the 7, five write and two read. |

What tightened them:

- **Signal 1:** stay silent when the code is handed an `HttpServiceProxyFactory` that it never builds.
- **Signal 2:** stay silent when the method has `onStatus`, `exchange` with a function or a catch of the client's exceptions, or the project has a `defaultStatusHandler`.
- **Retried POST:** report only when the retry is also broad. Even then a scan can't tell a read from a write, so leave it to the reviewer.

Of 24 modules with a catch-all and method security switched on, 13 map the denial to 403, 2 rethrow it, 7 handle it in another way, and 2 do nothing.

Several services of NAV, the Norwegian welfare agency, translate at the client: a 4xx becomes a "functional" exception that isn't retried, and other failures a "technical" one that is. This is the pattern recommended here, in production code. Our `resilience-service.java` links to the SivaLabs sample `spring-boot-4-features`, which has the same `RuntimeException` retry and the same undecorated `Optional`.

---

## Codex review

Codex first answered the questions without seeing this note, then checked C1 to C36 against the jars, tagged source and RFCs: 27 confirmed, 7 overstated, 2 wrong. It ran nothing. The claims below carry the corrected wording.

- **Wrong:** C10 (Feign's own decoder handles `Optional`) and C18 (reactive methods wrap the last failure). Both corrections were checked in the source.
- **Overstated:** C8, C13, C14, C15, C21, C26, C29. For C29, its reading that the fallback defeats the rethrow was then run, and it is right.
- **On the signals it agreed:** keep 1, widen 2 to the bare form, drop 3, add 4. For signal 4 it asks for advice scope (`basePackages`) and order to be considered.

---

## How it was run

- Application: a throwaway Boot 4.2.1 sample on Java 25, port 18500. It calls itself as the other service. It is kept outside this repository, with the scanner and the list of repositories and commits.
- Commands: `mvn -q -o package`, then `./check.sh`. The last full run took 43 seconds. Its output is `out.txt`.
- The script starts one application per profile: `jdk` (client results with the JDK client), `none` (no advice), `template` (our handler, unchanged), `fixed` (with the rethrow), `last-resort` (`renderUnhandledExceptions`), `half` (only `exceptionHandling`'s entry point) and `full` (each entry point). It stops only those.
- A second copy added the login, wrapped and fallback cases in [The fix](#the-fix).

Excerpt, shortened:

```text
RUN A plain Optional !! NotFound
RUN A decorated Optional -> Optional.empty
RUN A decorated List -> null
RUN A noop-handler Optional -> Optional[Item[id=null, name=null]]
RUN A throwing-handler+decorator Optional !! IllegalStateException
RUN B status predicates seen on timeout+refused: 0
RUN C bare /open/missing calls=4 thrown=NotFound
RUN C includes=RuntimeException /open/missing calls=4 thrown=NotFound
RUN C narrow /open/missing calls=1 thrown=NotFound
== profile none
method security, user              403 application/json
== profile template
method security, user              500 application/problem+json {"detail":"An unexpected error occurred","status":500,...}
method security, anonymous         500 application/problem+json
url rule, user                     403 application/json
== profile fixed
method security, user              403 application/json
method security, anonymous         401 application/json | WWW-Authenticate: Basic realm="Realm", charset="UTF-8"
== profile last-resort
method security, user              500 application/problem+json {"status":500,"title":"Internal Server Error"}
```

## Still UNVERIFIED

- The 403-to-500 problem on WebFlux, and in `spring-petclinic-rest` itself.
- Feign's 404 behaviour at runtime, and on the release that matches Boot 4.2.
- `RestTemplateAdapter` with an error handler that ignores 404.
- A stalled body on Apache HttpClient, Jetty and `WebClient`.
- How often any of these signals would be right on a real codebase. The 172 repositories were chosen because they contain this code.

---

## Claims to check

Source paths are at Framework `v7.1.1`, Security `7.2.1` and Boot `v4.2.1` unless a claim says otherwise. "RAN" points to `errcheck/out.txt`.

- **C1.** An `@HttpExchange` method returning `Optional<T>` throws `HttpClientErrorException.NotFound` on a 404 by default. RAN; `HttpServiceMethod.java:443`; `RestClientAdapter.java`.
- **C2.** So do `ResponseEntity<T>`, nullable, `List<T>` and `void` returns. RAN.
- **C3.** `NotFoundRestClientAdapterDecorator` turns that into an empty Optional, a `null` body or a 404 entity. RAN; its source.
- **C4.** With the decorator, a `List` return is `null` and a `void` method still throws. RAN; the decorator overrides three methods.
- **C5.** `forEachProxyFactory` on a `RestClientHttpServiceGroupConfigurer` registers the decorator for an `@ImportHttpServices` group. RAN; `HttpServiceGroupConfigurer.java`.
- **C6.** Boot 4.2.1 has no property or auto-configuration for the decorator. Text search of the Boot repository at `v4.2.1`.
- **C7.** A `defaultStatusHandler` that throws its own exception for 404 preempts the decorator. RAN.
- **C8.** A status handler that does nothing on a 404 leaves the body to be decoded: with the JSON body and DTO run here, that gave a present Optional holding an object with null fields. RAN; `DefaultRestClient.java:205` and `:887`.
- **C9.** A 204 or an empty 200 gives an empty Optional without the decorator. RAN.
- **C10.** Feign returns an empty Optional on 404 only with `dismiss404`; its `DefaultDecoder` and `OptionalDecoder` both do so then. `InvocationContext.java:119`, `DefaultDecoder.java:40`, `Util.java:248` (Feign `110867f`); not run.
- **C11.** A refused connection, and a timeout before the headers, give `ResourceAccessException` from `RestClient` and `WebClientRequestException` from `WebClient`. RAN.
- **C12.** A body that stalls after the headers gives `RestClientException` with the JDK client and Netty's `ReadTimeoutException` with Reactor Netty, raw or, once part of the body came, inside a `RestClientException`. RAN.
- **C13.** Status handlers are not called for a refused connection or a timeout before the headers; they may already have run when a later body read fails. RAN for the first two, 0 calls.
- **C14.** An ordinary `RuntimeException` from a status handler is not wrapped; an `IOException` or `UncheckedIOException` is. RAN; `DefaultRestClient.java:205`.
- **C15.** `@Retryable` with empty `includes` and `excludes` and no `predicate` retries any exception. `Retryable.java:75`; Framework reference, "Resilience Features".
- **C16.** Bare `@Retryable` and `includes = RuntimeException.class` both call a 404 endpoint four times. RAN.
- **C17.** `includes` and `excludes` also match nested causes. `Retryable.java`; RAN with `IOException`.
- **C18.** After the last attempt, a synchronous `@Retryable` method throws the original exception; a reactive one goes through Reactor's `Retry.backoff`, which wraps it. `AbstractRetryInterceptor.java:139` and `:168`; RAN for the synchronous case.
- **C19.** A client SHOULD NOT automatically retry a non-idempotent request unless it knows that is safe. RFC 9110, 9.2.2.
- **C20.** A client SHOULD NOT automatically retry a failed automatic retry. RFC 9110, 9.2.2.
- **C21.** 502 and 504 are defined for a server "acting as a gateway or proxy", a role that depends on the request; RFC 9110 doesn't say whether a service that composes its answer from others has it. RFC 9110, 15.6.3, 15.6.5 and 3.7.
- **C22.** `type` is the primary identifier that consumers MUST use. RFC 9457, 3.1.1.
- **C23.** With `about:blank`, the title SHOULD be the HTTP status phrase. RFC 9457, 4.2.1.
- **C24.** Neither Framework nor Boot adds a field-error list to validation problems. RAN; `MethodArgumentNotValidException.java:46`, `HandlerMethodValidationException.java:64`.
- **C25.** Body validation and parameter validation go to two different methods of `ResponseEntityExceptionHandler`. `ResponseEntityExceptionHandler.java:151` and `:154`; RAN.
- **C26.** By default, a `RestClientResponseException` message contains the response body when it is readable. `StatusHandler.java`, `getErrorMessage`.
- **C27.** A catch-all `@ExceptionHandler` turns a method-security denial into a 500, for logged-in and anonymous callers. RAN with our template.
- **C28.** The resolver that `@EnableMethodSecurity` adds runs after `@ExceptionHandler` methods, so it doesn't prevent C27. `AuthorizationProxyWebConfiguration.java:51`; RAN.
- **C29.** A handler that rethrows `AccessDeniedException` and `AuthenticationException` restores 403 and 401 while `renderUnhandledExceptions` is off; with it on, the answer is 500. RAN; `ExceptionHandlerExceptionResolver.java:571`.
- **C30.** `renderUnhandledExceptions(true)`, new in 7.1, also answers a method-security denial with 500. RAN; `ProblemDetailExceptionHandler.java:152`.
- **C31.** A denial from a URL rule never reaches an advice. RAN; `ExceptionTranslationFilter.java:123`; Security reference, "Architecture".
- **C32.** Spring Security 7.2.1 has no ProblemDetail support. Text search of its Java, Kotlin and docs at `7.2.1`.
- **C33.** A 401 MUST carry `WWW-Authenticate`. RFC 9110, 15.5.2.
- **C34.** Delegating to the Bearer entry point and then writing a body keeps both, and doing so with the Basic one loses the body. RAN; `BasicAuthenticationEntryPoint.java:66`.
- **C35.** An entry point set only through `exceptionHandling` does not answer bad credentials for Basic or Bearer. RAN, profile `half`.
- **C36.** The first advice with any matching handler wins, even if a later one matches more closely. `ExceptionHandlerExceptionResolver.java:669`; Framework reference, "Exceptions".
