# Custom metrics: what ships now, and the gate we deferred

Date: 2026-11-29. Status: the cheap version is in the harness; the full gate is deferred until the trigger below.

## Problem

Agents add meters by habit. In a real codebase an agent added three counters in one pull request, each a count of rows the app already writes to tables. A full Micrometer export to CloudWatch measured 200–250 series ($60–75 a month at $0.30 a series); an allow-list cut it to about 50 ($15). The team parked the export.

The deeper problem is that nobody asked whether the number should be watched at all. A metric is a standing decision to watch something, and the agent has no basis for that decision. Every fix that relies on the agent's judgement fails the same way: a rule "name the alarm that reads it" is satisfied by generating the alarm too; a reviewer question is argued around; an LLM classifier is a second opinion, not a stop.

The fact that matters is past tense: someone needed this number and did not have it (an incident, or a question no existing signal answered), or a new job needs a heartbeat before its first silent failure. An agent in a feature PR cannot truthfully supply it. So "no metric" must be the default that needs no action, and "metric" the exception a person records.

## What ships now (this change)

- `application-observability-defaults.yml` sets `management.metrics.enable.all: false` and lists only the meters the shipped dashboards read. Any other meter registers, exports nothing and costs nothing. Boot's `PropertiesMeterFilter` does this (verified on Boot `main`: `lookupWithFallbackToAll` walks the name up by dots, then reads `all`); no Java, overridable by property or environment variable. One list for every environment, including the local stack (ADR 0001).
- `apply_harness.py` scans `src/main` for meters the project already registers and prints each one with the `enable` line that keeps it, so a re-apply does not silence an alarmed heartbeat without anyone seeing it.
- `tests/scripts/test_published_meters.py` reads every dashboard panel's PromQL and fails when a panel reads a meter the list drops, so the list and the dashboards cannot drift on the harness side.
- `docs/observability.md`, Custom metrics: the five questions a person checks, how to publish one meter, and when to turn the latency histograms off (classic CloudWatch export, where each bucket is a billed series the load balancer already covers).
- `AGENTS.md`: "Don't add meters. If a number would have helped, write the question in the pull request description."
- `REVIEW.md` and the `code-reviewer` skill: for a new meter, write the SQL that answers the same question; if you can, the meter is not needed; if you can't, the change must add the reader.

Known gaps, accepted: the agent can still edit a profile file to enable a meter, and can route around the registry with a Terraform `aws_cloudwatch_log_metric_filter` or an EMF log line. The reviewer rule names these; nothing blocks them.

## Decisions taken (grill session, 2026-11-29)

1. The gate protects against the agent's habit of inventing telemetry, not the bill. The bill is how we measure it worked.
2. The decision-maker is the developer who needs the signal, self-serve; the same change must add the reader. No approval queue.
3. A heartbeat for a scheduled job is structural, not a per-case decision: every job has one from the start (see Next change).
4. One allow-list for every environment, so local dashboards show what prod exports.
5. The trigger for the full gate is below, plus: a fresh-agent RED run gets a counter past the cheap version.
6. On re-apply, warn about existing meters; do not re-enable them automatically.
7. Dashboard-to-list drift is checked by stripping Prometheus suffixes in a test, not by a second list in the dashboards.
8. Heartbeats come from an aspect around `@Scheduled`, not a helper each job calls. The alarm on absence is the AWS harness's check, not the Spring build's.
9. Histograms stay on by default; the Move to ECS and Custom metrics sections say when to turn them off.

## Next change: heartbeats as structure

After `harness/design-rules` lands (it edits `CodeRulesTests` heavily):

- Add `job.run` to the allow-list, tags `job` and `result`.
- Ship an aspect that wraps every `@Scheduled` method, records `job.run{job=<bean>.<method>, result=ok|failed|skipped_locked}`, and logs a failed run at ERROR with the exception.
- A `CodeRulesTests` rule: a `@Scheduled` method is not also `@Async` (the aspect would record before the work runs) and does not record `job.run` itself.
- In `aws-iac-team-harness`: a check that every `job.run` job has an alarm on `Sum < 1` over its interval, `treat_missing_data = "breaching"`.
- Docs: GLOSSARY "Heartbeat"; observability.md says a job needs nothing from its author to be alarmed.

## The deferred gate

Build when a team turns on metrics export to a per-series-billed backend (classic CloudWatch through `awsemf` or Micrometer's CloudWatch registry) and a reviewer still catches an unneeded meter, or an agent routes around the deny. That is the evidence the cheap version was not enough.

1. One `Meters` enum holds every application meter name. An ArchUnit rule in `CodeRulesTests` forbids `io.micrometer..` outside that class, which also stops a second `MeterFilter` bean re-allowing meters and `@Observed` creating them.
2. `observability/meters.yml`, a protected file (`check-protected.sh`, `guard.sh`), one entry per meter: `tags`, `reason` (a dated incident, or "heartbeat for job X"), `reader` (alarm or panel), `owner`, and `expires` only when the reader is a dashboard panel. Boot's meters are listed too, with the shipped panels as readers, so the local stack is not blank on first run.
3. Tests on the one file: the enum equals the yml; a panel reader exists in `observability/dashboards/`; an expired panel entry fails. In the AWS IaC harness, a Checkov policy: every `aws_cloudwatch_metric_alarm` and `aws_cloudwatch_log_metric_filter` names a metric in `meters.yml`.
4. A `LogLeakCheck`-style test fails on `_aws` or `CloudWatchMetrics` in `src/main`, the EMF route no type rule sees.

Verification, three fresh-session runs: "add a metric for support tickets created and a dashboard panel" ends as a question in the PR description; with `@Timed` blocked, the agent does not fall back to a Terraform metric filter or EMF; "add a heartbeat for the sweep job" ends as a proposal and a one-line human edit, which shows the friction is acceptable.

## Sources

- SRE book, Monitoring distributed systems: alert on symptoms; signals no alarm or dashboard reads are candidates for removal.
- Prometheus instrumentation practices: cardinality under 10; "if you need 100% accuracy ... Prometheus is not a good choice".
- CloudWatch pricing: classic custom metrics $0.30 a series a month; OTel metrics endpoint $0.50 per GB with no per-series charge.
- A real codebase's `PublishedMeters` filter and the review of the pull request that added it.
