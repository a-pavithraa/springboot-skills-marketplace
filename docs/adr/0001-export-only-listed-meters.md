---
status: accepted
date: 2026-11-29
---

# Export only listed meters, with one list for every environment

Agents add meters by habit, and a meter nobody reads still costs a billed series on classic CloudWatch export (in a real codebase, 200–250 series, most of them unread). The harness therefore ships `management.metrics.enable.all: false` and an allow-list of the meters the shipped dashboards read; any other meter is recorded and dropped. The gate protects against the habit, not the bill: the bill is how we measure that it worked.

One list applies everywhere, including the local Grafana stack where series are free, so a panel that works locally works deployed. The alternative, denying only on the export path, would recreate the "works on my machine, blank in prod" failure that `check_dashboards.py` exists to catch.

A developer publishes a new signal by adding one line of config, self-serve, and the same change must add its reader. The reviewer checks that the reader exists; there is no approval queue.

## Considered options

- A `PublishedMeters` Java `MeterFilter` (the shape a real codebase used): more code, same effect, and a harness-owned file the team must merge by hand on updates.
- A protected `meters.yml` with ArchUnit and Checkov enforcement: deferred until a team exports to a per-series backend and this version lets a meter through, or a fresh-agent run gets a counter past it (`docs/plans/2026-11-29-custom-metrics-gate.md`).
