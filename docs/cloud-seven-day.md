# Private GORF seven-day qualification ledger (#66)

**This is a local evidence-structure gate, not production authorization.**
Neither green CI nor a structurally complete ledger proves identity,
authenticity, actual provider/Drive access, or equivalence to USB. Keep the
native backup active. Use this tool only after exact-head engineering review
and isolated local pilot setup.

On GORF, as the pilot operator, create a dedicated private local directory
(mode 0700) and an evidence JSON file (0600). Do not put the ledger in a Git
checkout, Drive folder, CI workspace, or ChatGPT; do not enter health values,
credentials, paths, names, IDs, or free-form notes into it. Keep supporting
diagnostics separately in the private local pilot environment. The ledger
must contain exactly the schema below; no production data is provided in this
repository.

    python3 cloud_seven_day.py --ledger /private/qualification/evidence.json --expect-sha REVIEWED_FULL_SHA

Use the reviewed full 40-character candidate SHA, not a branch/tag or short
hash. The tool reads the specified file only. Exit 0 means
`local_evidence_complete` (all structural checks satisfied); exit 2 means
incomplete. Output has fixed reason codes, aggregate accepted-day count, and
`release_authorized: false` in every case. No dates, health values or paths
appear in its output. Do not treat a local operator's JSON claims as
cryptographically authenticated or independent machine verification.

## Schema and collection

All timestamps are integer UNIX epoch seconds. All untimestamped counts are
non-negative integers (not JSON booleans). Booleans must be JSON true/false.
The ledger top level consists of:

| Key | Meaning |
|---|---|
| `version` | Integer 1 |
| `candidate_sha` | Exact reviewed and installed commit SHA |
| `timezone` | Approved IANA calendar timezone, e.g. America/New_York |
| `start_date` | YYYY-MM-DD first full local calendar day |
| `pilot_started_at` | Time after first successful pilot acquisition/publication and before or at the first day boundary |
| `prerequisites` | All named attestations below, each literally true only after independent operator review |
| `days` | Exactly one record for each of the seven consecutive completed local calendar days |

It does not count the installation day if the pilot starts after local
midnight, does not accept the current unfinished day, and uses local
calendar boundaries (including DST) rather than seven fixed 24-hour
intervals. Changes to the candidate SHA require a new ledger; never copy
a previous candidate's observations to the new SHA.

Required global operator attestations under `prerequisites`:

- `exact_build_checked`, `exact_head_ci_passed`: verify installed build and
  CI results for the actual revision on garmin-sync-gorf.
- `runner_isolation_verified`: independently confirm the CI runner cannot
  read the pilot or existing native private files; no live enrollment until
  verified. Separate HOME alone does not isolate a Unix UID.
- `garmin_identity_verified`, `drive_identity_verified`,
  `native_backup_preserved`: private account binding, destination proof,
  separately verified native readiness and no native mutation.
- `private_mfa_and_token_restore_verified`, `unattended_success_verified`,
  `failure_and_recovery_verified`: privately observe successful enrollment
  and restore, unattended scheduling, outage/interruption and safe retry,
  including revoked credentials requiring explicit local reauthentication.
- `rollback_verified`: locally rehearse disabling/stopping the optional
  timer, preserving staged files/tokens and confirming native service and
  verified backup remain healthy, then restore staging only when approved.
- `coverage_limitations_accepted`: explicitly accept reviewed coverage
  limitations for intended use; do not assert raw monitoring FIT equivalence.

### Daily record

Capture `cloud_runner.py status` privately, after a successful due acquisition,
wellness, authenticated finalization, and publication on that local day. Use
the latest coherent snapshot after publication; if a later failure occurs
during the day, resolve it and capture a new successful snapshot or count the
day incomplete. Both the snapshot and the later scoped audit are required.
The snapshot cannot establish complete day coverage on its own. The runner
records `last_success` using the cycle-associated start timestamp only after
completion/finalization; it is not a precise completion instant. Capture the
actual observation and readback time independently. For a cycle crossing
midnight, do not misattribute the result to a completed day.

| Key | Required meaning |
|---|---|
| `date`, `candidate_sha` | Day and exact installed SHA |
| `observed_kind` | `activity` or `rest`, never guess rest from unavailable data |
| `runner_snapshot` | Four keys only: activities, wellness, auth_session, publish. Copy those four entries exactly from the private status JSON (including last_attempt, last_success, status, counts, failures, next_due); strip all unrelated state. Each must report a successful attempt dated that day, with publication no earlier than acquisition/auth success. No pending, failed, or error state. |
| `snapshot_at` | Local time of successful snapshot capture, within the day |
| `audited_at` | Time of completed comparison, after the day closes |
| `native_success_at`, `native_backup_verified` | Independently observed native verified backup during the day |
| `native_inventory_complete`, `cloud_inventory_complete` | Independent complete day inventory from both sources, using calendar date, not file mtime. Review bounded cloud windows to prove the intended day was covered. Both true required. |
| `native_activities`, `cloud_activities`, `paired_activities` | Reviewed counts of unique logical activities, not raw files/revisions. Rest is zero in both inventories; activity needs at least one paired item. |
| `accepted_native_only`, `accepted_cloud_only`, `scope_exceptions_reviewed` | Counters of unmatched logical activities explicitly accepted as scoped limitations, and affirmative review if any. All unpaired activities must be accounted for. |
| `semantic_mismatches`, `accepted_semantic_mismatches`, `semantic_reviewed` | Number of paired activities with field-level mismatch and how many reviewed/accepted; all must be resolved. Compare time/distance/sport, GPS, HR/HRM-600, running dynamics/Stryd and developer field coverage. |
| `unresolved_ambiguities`, `unexplained_duplicates` | Must be zero. Never force pairing to make counts match. |
| `wellness` | Exact per-metric statuses for sleep, hrv, resting_hr, stress, body_battery, training, training_readiness, training_load, vo2max, using only available/unavailable/unsupported. A real positive observed payload is required for at least one metric each day. Provider/storage error is not unavailable. |
| `wellness_missingness_accepted` | Explicit review/acceptance required if any unavailable or unsupported metric; compare to native where possible. |
| `readback_at`, `expected_objects`, `readback_verified_objects` | After local day closes and no later than audit, independently read back and hash every expected day-scoped cloud activity and wellness artifact from the pinned Drive folder, including all intended immutable revisions. Count expected and currently verified files; equality and positive count required. Scope cannot omit expected activity or available wellness records. Prior cached receipts or metadata matches alone are not current readback. |

The daily ledger is intentionally an **operator-curated** record of separate
machine status observations and local audits, not automatic parsing of live
health artifacts or a replacement for the actual comparison. The runner
currently retains latest status rather than a signed per-day history; retain
the private daily snapshots yourself. All day-specific inventories, actual
readback, semantic comparisons, native activity records and prerequisites
remain operator attestations; this evaluator validates only their internal
consistency and chronology and cannot verify their origin. An incomplete or
conflicting day resets the proposed consecutive seven-day window; do not
fabricate observations or silently omit a missing date.

After structural completion, provide only the reviewed candidate SHA and
sanitized aggregate gate status for release review. Require separate human
acceptance and exact-head CI on the approved main path; deployment and
post-activation verification are distinct. Do not enable production through
this command.
