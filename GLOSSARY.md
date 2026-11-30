# Spring Boot team harness

The build rules, hooks and observability pack that the harness installs into a Spring Boot project so that agents and people work to the same rules.

## Language

### Metrics

**Meter**:
A number the application records in memory through Micrometer: a counter, timer or gauge. Recording one is free and proves nothing about whether anyone will see it.
_Avoid_: metric (ambiguous), instrument

**Exported series**:
One meter name with one combination of tag values, as it leaves the process to a backend. The unit the backend stores and, on classic CloudWatch, bills.
_Avoid_: metric, time series, dimension set

**Signal**:
An exported series that has a reader. Only signals are worth exporting.
_Avoid_: KPI, business metric

**Reader**:
The alarm or dashboard panel that acts on a signal. A signal with no reader is removed.
_Avoid_: consumer, subscriber

**Heartbeat**:
The signal that shows a scheduled job ran, and with what result. Its reader alarms on absence, so every job has one from the start.
_Avoid_: liveness metric, job counter

**Allow-list**:
The meters the harness lets leave the process. Everything not on it is recorded and dropped.
_Avoid_: whitelist, published meters
