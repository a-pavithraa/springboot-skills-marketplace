# Modulith failed and incomplete event publications across several instances

**Date:** 2026-12-18
**Goal:** How a Spring Boot 4 / Spring Modulith 2.x application should handle failed or incomplete event publications when several pods run, and what a static build-time harness can detect about it.

**Sources:** Modulith `main` at commit `9115f1d89ff292f97c2d5db7f771d3611af9834b` (pom version 2.3.0-SNAPSHOT). Release branches read with `git show`: 1.4.x `dd9ba975`, 2.0.x `01459171`, 2.1.x `0c0a491`, 2.2.x `0ce78bf8`. Docs are `src/docs/antora/modules/ROOT/pages/events.adoc` and `appendix.adoc` at `main`. Issues were read with `gh`. Namastack source is at commit `76570954` (the pom pins namastack-outbox 1.10.1). The Namastack and ShedLock pages were read through WebFetch, which returns a model summary, so their statements below are summaries, not quotes. Paths are relative to `spring-modulith-events/spring-modulith-events-*/src/main/java/org/springframework/modulith/events/` unless shown otherwise. "Inferred" means the claim follows from the source but no doc states it.

## Summary

- Confirmed: `markResubmitted` is the only claim. It is a single-statement conditional update in JDBC V2, JPA, MongoDB and Neo4j. The interface default returns true, and JDBC V1 does not override it, so V1 has no claim.
- Correction to the established notes: `resubmitIncompletePublications(ResubmissionOptions)` delegates to `resubmit(options)`, which reads FAILED only. Only the predicate and duration overloads, and `republish-outstanding-events-on-restart`, read every incomplete publication.
- Confirmed: once a resubmitted listener calls `markProcessing`, the row is PROCESSING and the RESUBMITTED guard no longer protects it. Issue #1971 (open, 2.1.1) reproduces a second claim in that state.
- `ResubmissionOptions.maxInFlight` is checked per instance against a read count. It is not a cluster-wide limit.
- Nothing in Modulith schedules resubmission. The only `@Scheduled` task is the staleness monitor, which runs on every instance. Automatic retry is an open request (#1439).
- The appendix says republish-on-restart is "usually not recommended in multi-instance deployments". #1916 (open) proposes deprecating it.
- Spring Modulith 1.4 has no claim at all. A lock or a single designated instance is needed there.
- Namastack is a separate outbox for externalization, with partition ownership, per-key ordering and at-least-once delivery. It does not replace the registry's listener-side guarantees.

## 1. Q1: Are the repository claims atomic?

| Repository | `markResubmitted` | Atomic? |
|---|---|---|
| JDBC V2 (`jdbc/JdbcEventPublicationRepositoryV2.java`) | `UPDATE … SET STATUS='RESUBMITTED', COMPLETION_ATTEMPTS=+1, LAST_RESUBMISSION_DATE=? WHERE ID=? AND COMPLETION_DATE IS NULL AND (STATUS IS NULL OR STATUS != 'RESUBMITTED')`; returns `rowsAffected == 1` | Yes. One conditional UPDATE. |
| JDBC V1 (`jdbc/JdbcEventPublicationRepository.java`) | No override; interface default `return true` (`core/EventPublicationRepository.java`, `markResubmitted`) | No claim |
| JPA (`jpa/JpaEventPublicationRepository.java`) | Bulk JPQL update with the same condition; returns `result == 1` | Yes. One statement. |
| MongoDB (`mongodb/MongoDbEventPublicationRepository.java`) | `updateFirst` on ID, `STATUS ne RESUBMITTED`, `COMPLETION_DATE null`; returns `modifiedCount == 1` | Yes. Atomic per document. |
| Neo4j (`neo4j/Neo4jEventPublicationRepository.java`) | One Cypher `MATCH … WHERE … SET`; returns `propertiesSet() > 1` | Yes. One statement. |

None of them uses `SKIP LOCKED`, a lease or a lock. The only guard is "not RESUBMITTED", so it blocks a second claim only while the row stays RESUBMITTED.

- The PROCESSING gap is real. JDBC `markProcessing` (`getUpdateSql`, JDBC V2) sets `STATUS='PROCESSING'` only if the row is not already PROCESSING. A PROCESSING row does not match the RESUBMITTED guard, so `markResubmitted` can claim it.
- MongoDB does not override `markProcessing` (#1971 says so, and the file has no such method). Its rows stay RESUBMITTED while the listener runs, so the guard holds for the run. A crashed claimant leaves the row RESUBMITTED until staleness marks it FAILED.

## 2. Which API reads what

| Entry point | Reads | Claims with `markResubmitted`? |
|---|---|---|
| `FailedEventPublications.resubmit(options)` → `processFailedPublications` (`core/DefaultEventPublicationRegistry.java`, lines 265–285) | `findFailedPublications`: FAILED. JDBC also matches `STATUS IS NULL AND COMPLETION_DATE IS NULL`. | Yes, and the PROCESSING gap applies: a row this pod read as FAILED may since have been claimed by another pod and moved to PROCESSING, which the guard lets it claim again |
| `IncompleteEventPublications.resubmitIncompletePublications(Predicate)` and `…OlderThan(Duration)` → `processIncompletePublications` | All incomplete: PUBLISHED, PROCESSING, RESUBMITTED, FAILED | Yes, and the PROCESSING gap applies |
| `IncompleteEventPublications.resubmitIncompletePublications(ResubmissionOptions)` → `DefaultFailedEventPublications` calls `resubmit(options)` | FAILED only | Yes, and the PROCESSING gap applies, as for `resubmit(options)` |
| `spring.modulith.events.republish-outstanding-events-on-restart=true` → `afterSingletonsInstantiated` → `resubmitIncompletePublications(__ -> true)` | All incomplete, on every pod at every start | Yes, and the PROCESSING gap applies |

Source: `core/DefaultFailedEventPublications.java` at `main`, and the same file at `2.0.x`.

The established note said all `resubmitIncompletePublications*` methods read every incomplete publication. That holds for the predicate and duration overloads only. The docs (`events.adoc`, "Managing Event Publications") list the `ResubmissionOptions` overload under the incomplete API, which is the source of the confusion.

1.4 (`dd9ba975`): no `markResubmitted`, no `FailedEventPublications`, no staleness monitor (`git ls-tree` and grep found none). Republish-on-restart is in `support/PersistentApplicationEventMulticaster.java` as `resubmitIncompletePublications(__ -> true)`. Its property is `spring.modulith.republish-outstanding-events-on-restart`, with a legacy name in `META-INF/spring-configuration-metadata.json`.

## 3. Q2: Modulith 1.4 and locking

1.4 has no claim. Every pod that runs a resubmission reads incomplete publications and invokes listeners. Two pods therefore both invoke. A lock or one designated instance is needed, and the lock has to cover the whole run.

ShedLock (README, fetched summary) gives "at most once at the same time" per lock, and skips rather than waits when another node holds it. It also says `lockAtMostFor` is the expiry safety net, that overrunning it "may be unpredictable", and that clock differences can cause duplicates. A ShedLock guard narrows the window. It does not give exactly-once.

Issue #1971 makes the same point about a distributed lock around `resubmit`: it "narrows the window but doesn't close it". On 2.x the row claim alone doesn't stop duplicates because of the PROCESSING gap. Running `FailedEventPublications.resubmit` under a lock keeps two pods from acting on the same stale read, as long as the lock outlasts the run. Listeners still have to be idempotent.

## 4. Q3: Is `maxInFlight` cluster-wide?

No. `processFailedPublications` reads `countByStatus(RESUBMITTED)` (line 269), returns if the count reaches `maxInFlight`, and otherwise reads `min(batchSize, maxInFlight − count)` rows (lines 276–277). Two pods can read the same count and both proceed. The count includes only RESUBMITTED rows, not PROCESSING rows. Across N pods, one cycle can claim up to N times the headroom.

The batch size limits only the read. Each row still goes through `markResubmitted`. `processIncompletePublications` has no count check at all, so `maxInFlight` does not apply to the predicate and duration paths.

Issue #1906 (open) adds a read-window problem: the query always returns the oldest FAILED rows, so a publication that keeps failing blocks the window. The reporter proposes ordering by `LAST_RESUBMISSION_DATE`.

## 5. Q4: Abandon policy across instances

- Nothing in Modulith calls `applyAbandonPolicy` on a schedule. Only user code calls `FailedEventPublications.applyAbandonPolicy()`. The only `@Scheduled` code is `config/StalenessMonitorConfiguration.java`.
- `applyAbandonPolicy` reads FAILED rows, then calls `markAbandoned(id, now, Status.FAILED)`. The JDBC version adds `AND STATUS = 'FAILED'`, so a row another pod has just claimed fails the guard and returns false. `applyAbandonPolicy`'s guard therefore holds across instances. The JPA path passes the same expected status.
- `abandon-after-attempts` compares `COMPLETION_ATTEMPTS`. Only `markResubmitted` increments that column in SQL (JDBC V2, JPA, Mongo `inc`, Neo4j). The increment is atomic, but the count is resubmissions, not first runs.
- Doc mismatch: `events.adoc` says attempts are "incremented when moving to PROCESSING". The code does not do that. Fix the doc or the code, and note the difference for any counter logic.
- The in-flight failure path (`markFailedOrAbandoned`) calls `markAbandoned(id, now, null)` with no guard. It runs on the pod holding the publication, so it is not a cross-pod race.

## 6. Q5: Listener failure and at-least-once

- Who marks FAILED: `support/CompletionRegisteringAdvisor.java`, `handleFailure`, runs on any exception or failed future from the listener. It calls `registry.markFailed`, which writes FAILED with a guard that excludes rows already FAILED and rows already completed (JDBC: `markFailed(UUID)`).
- Whether that write sits inside the listener's transaction is not verified here. It depends on advisor ordering (`HIGHEST_PRECEDENCE + 10`) relative to the transactional proxy. Open.
- Default completion mode: `spring.modulith.events.completion` defaults to `in-listener` (appendix). `support/InTransactionCompletionRegisteringAdvisor.java` registers a `beforeCommit` synchronization that calls `markCompleted` in the listener's own transaction. Completion and the listener's writes commit together. A pod that dies before commit leaves the row PUBLISHED or PROCESSING and rolls back the work. A pod that dies after commit leaves the row completed. No window.
- `in-interceptor` mode: `CompletionRegisteringAdvisor.completeInNewTransaction` runs after the listener returns, in a separate transaction. A pod that dies between the listener's commit and that completion leaves the row PROCESSING while the effect is committed. A later resubmission runs the listener again. This is at-least-once.
- Open issue #2049: under `in-listener`, a commit failure leaves the row PROCESSING instead of FAILED, because the listener is no longer running and nothing marks it.
- Idempotency: `grep -i idempot` over `src/docs` at `9115f1d` returns nothing. The docs say only that "retry mechanisms can be deployed depending on the application's needs". They do not address duplicates.

## 7. Q6: Recommendations and open issues

| Source | Status | What it says |
|---|---|---|
| `appendix.adoc`, `republish-outstanding-events-on-restart` | Docs | "Usually not recommended in multi-instance deployments as other instances might still be processing events." |
| #1916 | Open | Deprecate republish-on-restart in favour of a `CommandLineRunner` that calls `resubmit`. |
| #1971 | Open, 2.1.1 | A concurrent resubmission claims a PROCESSING publication. Includes an H2 reproducer against `main`. |
| #926 | Open | A scheduled `resubmitIncompletePublicationsOlderThan` plus republish-on-restart produces duplicates. Seen with Kafka. |
| #1439 | Open | Requests automatic retry of FAILED rows. None exists. |
| #1906 | Open | Oldest-first read window starves other failed rows. |
| #2049 | Open | Commit failure under `in-listener` leaves PROCESSING. |
| #321 | Closed | Duplicates when `resubmitIncompletePublications` runs during publication (1.1.0-M1). Closing reason not checked. |
| #1925 | Closed | Completed publications were claimable and could be marked failed again. Fix not checked. |

No issue or doc describes a built-in scheduled resubmission. The docs do not give a cluster recipe. The appendix warning is the only multi-instance guidance found.

## 8. Q7: Externalized events

- Externalization is a transactional listener on the registry (`events.adoc`, "Fundamentals of Event Externalization"). A resubmitted publication for an externalized event is sent to the broker again.
- `serialize-externalization` (appendix, default `false`) is a JVM-local `Semaphore(1)` in `support/EventExternalizerSupport.java` (lines 46 and 115). It orders sends within one instance only. Across pods, two resubmitting instances can send the same event concurrently, with no order between them. `events.adoc` ("Serializing Event Externalization") describes only one-at-a-time sends, not cross-instance ordering.
- Consequence (inferred): every resubmission can send a duplicate. The consumer must deduplicate. #926 shows the duplicates in practice.

## 9. Q8: Namastack Outbox

- Module: `spring-modulith-events-namastack`. It is active only when `spring.modulith.events.externalization.mode=outbox` (`NamastackOutboxModeValidationConfiguration`, `NamastackOutboxEventRecorderAutoConfiguration`). The recorder listens for `PayloadApplicationEvent` and calls `outbox.schedule(payload, key)` (`NamastackOutboxEventRecorder`). The post-processor sets `namastack.outbox.multicaster.enabled=false` (`NamastackOutboxMulticasterDisabler`). So events go to Namastack's own table instead of Modulith's externalization listener. The docs say it is relational-only (`events.adoc`, "Namastack Outbox Support").
- Inferred: because the recorder schedules in the publishing transaction, the outbox row and business data commit together. The docs page says the same: "Business data and the Outbox record share one local transaction" (WebFetch summary of `https://www.namastack.io/outbox/`).
- Claiming: Namastack claims by partition ownership, not by row. `namastack-outbox-core/.../partition/PartitionCoordinator.kt` registers instances, reclaims stale partitions and releases surplus on rebalance. Dispatchers select record keys only from the partitions the instance owns (`BatchKeyDispatcher`, `ContinuousKeyDispatcher`). Lease durations were not checked.
- Ordering: per key, with `processing.stopOnFirstFailure` controlling whether later records for a key wait behind a failure (`dispatch/OutboxRecordKeyProcessor.kt`; `docs/adr/0006-continuous-dispatch.md`).
- Delivery: at-least-once, with no inbox or deduplication (`docs/adr/0004-processing-groups-without-schema-migration.md`, line 111: "Delivery remains at least once. Processing Groups provide no inbox, deduplication or…"). The docs page summary says the same.
- Comparison: the Modulith registry claims per row through the conditional update and relies on listener idempotency. Namastack claims per partition and guarantees per-key order. Namastack is a different delivery path and does not fix duplicate listener runs on the Modulith side.
- Not verified: whether `event_publication` rows are still written in outbox mode. The Namastack persistence and processing pages returned 404 on the URLs tried.

## Harness implications

This repository's rule (`AGENTS.md`): a new harness check enters as an `assess.py` signal, not a gate, unless it closes a finding from a real codebase or a mistake an agent made in an eval. This research does not supply such a finding, so every check below is a signal.

| Candidate check | What it detects from source or config | False-positive risk | Evidence |
|---|---|---|---|
| Event registry on (JDBC/JPA/Mongo/Neo4j), event listeners present, and not all of `spring.modulith.events.staleness.published`, `.processing` and `.resubmitted` above zero | PUBLISHED, PROCESSING or RESUBMITTED rows from a crashed pod never reach FAILED. | Medium. Single-instance apps are not at risk. Staleness can be set through env or profile files, which the check must read. | `StalenessMonitorConfiguration`; `events.adoc` staleness section |
| A call to `resubmitIncompletePublications(Predicate)`, `…OlderThan`, or `republish-outstanding-events-on-restart=true`, with replicas > 1 in deployment config | Reads PUBLISHED and PROCESSING rows another pod may be running. | Low for the predicate and duration calls. Higher if a lock wraps the call or the app runs one replica. | #1971, #926, appendix |
| `FailedEventPublications.resubmit` or `resubmitIncompletePublications(ResubmissionOptions)` called from a scheduled method, with no lock | Cross-pod duplicates are possible through the PROCESSING gap. The FAILED path has it too: the read is a snapshot, and a row read as FAILED can be claimed again once another pod's listener has moved it to PROCESSING (not on MongoDB, which never sets PROCESSING). Run resubmission on one instance at a time. | Medium. Relevant only when the method is `@Scheduled` and replicas > 1. | `DefaultFailedEventPublications`; #1971 |
| Spring Modulith 1.x in the build (below 2.0), with a resubmission call and no ShedLock or `@SchedulerLock` | No claim in the repository. Two pods invoke every listener. | Low. Single-instance or manual-only resubmission is the exception. | 1.4 tree `dd9ba975`; ShedLock README |
| `spring.modulith.events.jdbc.use-legacy-structure=true` | Uses V1 JDBC with no claim. | Low. V1 may be a deliberate migration state. | appendix; `JdbcEventPublicationRepository` has no override |
| Externalized events (`@Externalized`, or externalization configured) with replicas > 1 and `serialize-externalization` unset | Cross-pod duplicates and reordering on the broker. | High. Many consumers are idempotent. Assess only. | `EventExternalizerSupport`; #926 |
| `spring.modulith.events.completion=in-interceptor` with replicas > 1 | A window between listener commit and completion, so at-least-once. | High. Assess only. | `CompletionRegisteringAdvisor`; #2049 |
| `ResubmissionOptions.withMaxInFlight` described as a cluster-wide limit | Misreads per-instance semantics. | High. Assess only. | `processFailedPublications` lines 265–285 |
| No `abandon-after-attempts`, no `AbandonPolicy` bean, and a resubmission schedule | Failing publications retry forever. | Medium. Assess only. | appendix; `events.adoc` abandoning section |

Two notes for the implementation. The signal reads `application*` files, each profile with the base settings, but not environment variables, so a setting kept in the deployment shows as a finding to rule out. Relaxed binding means `SPRING_MODULITH_EVENTS_STALENESS_PUBLISHED` also counts.

## Open items

- Whether the advisor's `markFailed` write runs inside the rolled-back listener transaction. Needs the advisor-ordering check.
- Namastack lease durations and the persistence and processing reference pages. Not reached.
- Whether outbox mode still writes `event_publication` rows.
- Modulith 2.0, 2.1 and 2.2 release notes were not fetched. The `since` tags in `events.adoc` were used instead.
- The ShedLock and Namastack statements are WebFetch summaries, not verbatim quotes.
