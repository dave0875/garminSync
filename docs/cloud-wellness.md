# Cloud wellness endpoint contract (#61)

The read-only method signatures below were checked against the optional
client release tag 0.3.22, source commit
`453af06231796c7b8c170a34d85a36e5d77f6b14` (not against live account data).
The adapter imports no network dependency.

- [Health mixin at pinned source](https://github.com/cyberjunky/python-garminconnect/blob/453af06231796c7b8c170a34d85a36e5d77f6b14/garminconnect/api/health.py)
- [Metrics mixin at pinned source](https://github.com/cyberjunky/python-garminconnect/blob/453af06231796c7b8c170a34d85a36e5d77f6b14/garminconnect/api/metrics.py)

| Artifact metric key | Read method and arguments |
| --- | --- |
| sleep | get_sleep_data(day) |
| hrv | get_hrv_data(day) |
| resting_hr | get_rhr_day(day) |
| stress | get_stress_data(day) |
| body_battery | get_body_battery(day, day) |
| training | get_training_status(day) |
| training_readiness | get_training_readiness(day) |
| training_load | get_daily_training_status(day) |
| vo2max | get_max_metrics(day) |

Each date is an explicit ISO calendar date selected by the account-bound
caller. The calendar-date query is not a claim that all timestamps in a
payload are from that date. In particular, sleep timing may cross midnight,
and max metrics may be absent on days with no newly calculated VO2 max.
Retain raw source timestamps and fields; do not manufacture physiological
zeroes or collapse the multiple readiness snapshots possible within a day.

`wellness_fetchers(client)` creates a mapping without making any requests.
Invoke `acquire_wellness(fetchers, staging, start, end)` independently from
activity acquisition. Production caller must classify fatal provider errors
(authentication, consent, throttling and transport) using the optional
`fatal_errors` tuple, classify endpoint absence with
`unavailable_errors`, stop on failure, and back off. A sanitized
`WellnessAcquisitionStopped` indicates the remaining requests were not
attempted. Aggregate all per-metric statuses; partial data is not an
unqualified success. Use short overlapping polling windows and bounded
backfill; the local staging API caps one range to 31 dates.

Only a private local directory is accepted. Each successful nonempty response
is retained as a canonical, content-addressed JSON artifact, preserving
revisions; raw returned Python JSON values are preserved, not the original
network serialization. No real account identifiers or wellness results are
used in tests. The offline test suite validates method dispatch, independent
metric progress, missing versus zero, abort behavior, and immutable staging.

Wellness acquisition also holds an exclusive local directory lock across
the scan. After interruption, it recovers only recognized owner-private
pending names; a crash between hardlink and unlink leaves the immutable
canonical artifact intact. Unexpected links or permissions stop acquisition
before requests, rather than deleting questionable files. Directory fsync
follows cleanup. See [crash recovery](cloud-crash-recovery.md) for limitations.

Live response schemas, server quotas, token handling, actual endpoint
coverage, complete USB parity, and verified Drive publication require the
separate integration/qualification gates. Do not infer device capability or
medical meaning from a successfully written JSON artifact.
