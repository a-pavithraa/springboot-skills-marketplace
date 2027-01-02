# Architecture Patterns: Review Rules

Use this file to identify the architecture in use and check the code against it. For package layouts, naming, the decision matrix, and upgrade steps, read `../../creating-springboot-projects/references/architecture-guide.md`. For code examples, read [domain-modeling.md](domain-modeling.md) and [value-objects-patterns.md](value-objects-patterns.md).

Review against the architecture the team chose. Do not push a more complex pattern unless the "signs to evolve" below are present.

## Contents

1. [Identify the pattern](#identify-the-pattern)
2. [Per-pattern checks](#per-pattern-checks)
3. [Aggregates](#aggregates)
4. [Events and Spring Modulith](#events-and-spring-modulith)
5. [CQRS](#cqrs)
6. [Signs to evolve](#signs-to-evolve)

---

## Identify the pattern

| Pattern | Markers in the code | Domain model | Boundary enforcement |
|---------|---------------------|--------------|----------------------|
| Layered | Top-level `controller/`, `service/`, `repository/`, `domain/` | Anemic JPA entities, logic in services | None |
| Package-by-module | Top-level feature packages (`orders/`, `catalog/`), layers inside | Anemic | None |
| Modular monolith | Feature packages + Spring Modulith, `ModularityTests`, `internal/` packages, `*API` types | Anemic | `ApplicationModules.verify()` |
| Tomato | Modular monolith + value objects (`@Embeddable` records), rich entities, `StringTo*Converter` | Rich; VOs embedded in JPA entities | Modulith |
| DDD + Hexagonal | Per module `application/`, `domain/`, `infra/` (or `adapter/`), `interfaces/`; ports as interfaces; `*Handler`, `*QueryService` | Rich; domain separate from persistence | ArchUnit |

Hexagonal code appears in two common layouts: per module (`application/domain/infra/interfaces`, as in the architecture guide) or ports-and-adapters (`domain/port/in`, `domain/port/out`, `adapter/in`, `adapter/out`). Accept both. Check the dependency direction, not the folder names.

---

## Per-pattern checks

### Layered

- [ ] Controllers call services only. Flag controller-to-repository calls.
- [ ] Business rules are in services, not controllers.
- [ ] Entities are not returned from controllers. Use DTOs or records.

### Package-by-module

- [ ] Code is grouped by feature, not by technical layer.
- [ ] `shared/` is small and generic (IDs, time, errors). Flag business logic in it.
- [ ] Cross-module calls go through a service or an event, not another module's repository.

### Modular monolith

- [ ] A test calls `ApplicationModules.of(App.class).verify()` and passes.
- [ ] Other modules use only the module's public API (base package or `*API` type). Flag imports of another module's `internal` package.
- [ ] Cross-module side effects use events (`@ApplicationModuleListener`), not direct calls into other modules' services.
- [ ] If events must survive a crash: an event registry starter and the `event_publication` table exist (see below).

Note: package-private is per Java package, not per Modulith module. A package-private class in `order.internal` is not visible from `order` either. `verify()` enforces the module-level rules at test time.

### Tomato

- [ ] Core concepts use value objects (`OrderNumber`, `Money`, `Quantity`), not `String`/`BigDecimal`.
- [ ] Validation is in VO constructors (fail fast). Flag the same checks repeated in services.
- [ ] VOs used as JPA fields are `@Embeddable`, including records.
- [ ] Spring converters bind request values to VOs.
- [ ] Entities have behavior methods and no public setters. Services orchestrate only.

### DDD + Hexagonal

- [ ] The domain model has no Spring or JPA annotations. Application services and handlers may use `@Service` and `@Transactional`.
- [ ] Ports are interfaces owned by the domain or application layer. Adapters implement them.
- [ ] Dependencies point inward: `interfaces` and `infra` depend on `application`/`domain`, never the reverse.
- [ ] Persistence entities are mapped to domain objects in the adapter. Domain objects do not leak JPA types.
- [ ] Commands and queries are separate (`*Handler` vs `*QueryService`).
- [ ] ArchUnit tests enforce the layer rules.
- [ ] The domain logic can be tested without a Spring context.

---

## Aggregates

- External code references only the aggregate root.
- Changes to child entities go through the root, so invariants (for example, order totals) stay correct.
- Repositories exist only for aggregate roots.

Flag this:

```java
// Bypasses the Order root; the order total is not recalculated
OrderItem item = orderItemRepository.findById(itemId).orElseThrow();
item.setQuantity(quantity);
```

Fix: `order.updateItemQuantity(itemId, quantity)` on the loaded `Order`.

---

## Events and Spring Modulith

| Mechanism | Runs when | Transaction | Survives a crash |
|-----------|-----------|-------------|------------------|
| `@EventListener` | Immediately, inside the publisher's transaction, unless the app has an `applicationEventMulticaster` bean with an executor other than `SyncTaskExecutor`: then on another thread, before or after the commit | Publisher's; none with that bean | No |
| `@TransactionalEventListener(phase = AFTER_COMMIT)` | After the publisher commits | Writes need `@Transactional(propagation = REQUIRES_NEW)` | No |
| `@ApplicationModuleListener` | Asynchronously, after the publisher commits | New (`REQUIRES_NEW`), open until the listener returns | Only with an event publication registry |
| `@Async` + `@TransactionalEventListener`, for a remote call | Asynchronously, after the publisher commits | None: save the result through a `@Transactional` method of another bean | Only with an event publication registry |

Spring publishes what an `@EventListener` returns as a new event, so it returns `void` unless the code means to publish. An `@Async` listener, `@ApplicationModuleListener` included, always returns `void` and publishes through `ApplicationEventPublisher`.

`@ApplicationModuleListener` is always `@Async` + `@Transactional(propagation = REQUIRES_NEW)` + `@TransactionalEventListener`. The Event Publication Registry adds persistence and replay. It needs one of `spring-modulith-starter-jdbc`, `-jpa`, `-mongodb`, or `-neo4j`, plus the backing storage (for JDBC/JPA, the `event_publication` table, created by Flyway or Liquibase). Without it, an event is lost if the app stops between the commit and the end of the listener. Source: [Spring Modulith events](https://docs.spring.io/spring-modulith/reference/events.html).

Check:

- [ ] Events are published inside the transaction that changes the state.
- [ ] Listeners that write data are idempotent. With the registry, events can be delivered again.
- [ ] Events are records with IDs and facts, not JPA entities.
- [ ] Event types have a versioning plan if they are stored or sent outside the app.

### Event publication in production

The registry only records a failed listener; nothing runs it again by default. Check:

- [ ] On Spring Modulith 2, a `@Scheduled` job that runs on one instance at a time (ShedLock, or one designated instance) calls `FailedEventPublications.resubmit(...)`, and `spring.modulith.events.staleness.published`, `.processing` and `.resubmitted` are set, longer than a listener normally takes, so what a crashed instance left is marked failed. `IncompleteEventPublications.resubmitIncompletePublicationsOlderThan(...)` also runs events another instance is still processing, so keep it to one instance, or to Spring Modulith 1.x behind a lock. Don't set `republish-outstanding-events-on-restart=true` with several instances: each one republishes the same events at startup, while another may still be processing them.
- [ ] Listeners are idempotent on a key the event carries: a unique constraint (for example on event id plus subscriber) with `on conflict do nothing`, so a resubmitted event adds no second row. A check for the row alone doesn't do it: two deliveries running at once both pass the check.
- [ ] A listener that calls another system with an effect (a charge, an email, a shipment request) sends a key derived from the event, such as the order id, as that system's idempotency key, the same on every retry. That is what stops a second charge. On Spring Modulith 2.2 a transactional listener's work and its completion commit together, so the redelivery that happens follows a failure before that commit, which left no row to find, and two deliveries running at once both make the call. Looking up what the listener's work left before calling still helps, for a second event about the same order, for a resubmission that starts after an earlier delivery committed, and for a listener with no transaction of its own or `completion=in-interceptor`, whose publication completes after its work commits. Where the system takes no key, record the attempt in its own committed transaction before the call, and have a retry that finds an unfinished attempt ask that system what happened instead of calling again.
- [ ] Completed publications are removed: `spring.modulith.events.completion-mode=delete`, or a job calling `CompletedEventPublications.deletePublicationsOlderThan(...)`. The default keeps every row. The harness's `BuildSetupTests.completedEventPublicationsAreRemoved` checks this.
- [ ] The `event_publication` table comes from a Flyway migration, not `spring.modulith.events.jdbc.schema-initialization.enabled`.

### Outbound webhooks and outbox delivery

A table of pending deliveries, claimed by a scheduled job and sent over HTTP. Check:

- [ ] A delivery whose send throws (bad URL, DNS failure, a bug in the payload) is counted as an attempt and ends as failed after the last one; otherwise it is claimed again forever.
- [ ] Only a 2xx answer counts as delivered. The client doesn't follow redirects, so a 301 or 302 is a failure, not a success at the redirect target.
- [ ] The client has connect and read timeouts, and the claim lease is longer than the read timeout times the batch size, or each delivery is claimed separately.
- [ ] The lease is tested with two claims in a row (the second returns nothing until the lease ends), not only with two claims racing.
- [ ] A resubmitted or redelivered event creates no second delivery (the unique key on event id plus subscriber above).
- [ ] Subscriber URLs are checked against SSRF on registration and again before each send (DNS can change): `https` only in production, and no loopback, link-local (`169.254.0.0/16`, cloud metadata), private or unique-local addresses after resolution.
- [ ] Unsubscribing keeps the delivery log (deactivate, don't cascade delete), and the signing secret is never returned after creation or written to logs.

---

## CQRS

Recommend CQRS only when read and write needs differ (reporting, denormalized views, very different load). For simple CRUD it adds cost with no benefit.

- [ ] Command side loads aggregates and enforces invariants.
- [ ] Query side returns DTO projections and uses `@Transactional(readOnly = true)`. It does not load aggregates to build views.
- [ ] If the read model is a separate store, event handlers keep it in sync and the team accepts eventual consistency.


---

## Signs to evolve

| Current | Sign | Next |
|---------|------|------|
| Layered | Related code is hard to find; teams change the same files | Package-by-module |
| Package-by-module | Accidental cross-module dependencies; lost events | Modular monolith |
| Modular monolith | Validation repeated everywhere; bugs from mixed-up primitives | Tomato |
| Tomato | Need to swap infrastructure, CQRS, or separate read/write models | DDD + Hexagonal |

## Official documentation

- [Structuring Your Code - Spring Boot](https://docs.spring.io/spring-boot/reference/using/structuring-your-code.html)
- [Spring Modulith Reference](https://docs.spring.io/spring-modulith/reference/)
- [Hexagonal Architecture - Alistair Cockburn](https://alistair.cockburn.us/hexagonal-architecture/)
- [CQRS - Martin Fowler](https://martinfowler.com/bliki/CQRS.html), [Anemic Domain Model - Martin Fowler](https://martinfowler.com/bliki/AnemicDomainModel.html)
