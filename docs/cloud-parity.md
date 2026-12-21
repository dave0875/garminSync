# USB/cloud activity parity and deduplication (#62–#63)

Use this offline diagnostic on GORF **after** the cloud acquisition pilot exists. It is not a migration or deletion tool. Native backups remain authoritative and unchanged. It never calls Garmin, publishes to Drive, or emits IDs, hashes, filenames, paths, timestamps, decoded values, or original bytes. Counts-only on stdout; keep even aggregate operational output private by default.

Choose two **distinct, non-overlapping, quiescent local copies of comparable activity FIT scope**. The native input should contain only Activity FIT files selected from the enrolled device's verified backup. The cloud input must contain the corresponding immutable revision files named `<activity-id>-<sha256>.fit`. Do not point either path at credentials, a live changing mount, or a mixed wellness/native filesystem root.

```bash
python3 cloud_parity.py --native /private/staged/native-activities --cloud /private/staged/cloud-activities
```

- Exit 0: all observed distinct bytes matched. This is **not** end-to-end acceptance or proof both snapshots are complete.
- Exit 1: observed differences, including duplicate content referenced by different cloud IDs. Investigate without deleting or overwriting anything.
- Exit 2: incomplete/unavailable/empty inventory, unsafe or overlapping input, invalid cloud artifact, or scan limit. No parity assertion.
- Equal SHA-256 hashes are exact content equivalence; names and IDs alone never establish native/cloud equivalence. Counts distinguish unique matching bytes, unmatched bytes by source, duplicate files, multiple revisions per activity ID, and identical contents shared across cloud IDs. No winner is selected among revisions and no fuzzy semantic deduplication is applied.
- The digest in each cloud revision filename must match actual file contents; corrupted or missing artifacts cannot be counted as matches. Symlinks are refused, non-regular FIT entries are refused, and a changing read fails the scan. An immutable/operator-controlled local snapshot is necessary; this is not an atomic filesystem snapshot. FIT format and decoding integrity are still separate acquisition/SDK gates, not established by matching bytes.

## Seven-day live qualification

Before claiming wireless equivalence, on GORF only:

1. Establish local, private evidence of the enrolled watch and authenticated account, one calendar timezone, and a fixed seven-day interval; include rest days, at least one GPS run with paired HRM-600 and one with Stryd. Preserve both sources and record the exact candidate commit. Keep credentials, native/cloud FIT, wellness JSON and detailed diagnostics off GitHub and any runner artifacts.
2. Independently inventory the interval from both sources with the official FIT SDK to confirm start times, file/message types, integrity and decode results. Prepare the comparable activity snapshots privately; do not infer day coverage from filesystem modification time or cloud object names.
3. Run the byte-parity tool and inspect any unmatched, duplicate, or revision cases locally. Exact byte matches preserve all fields of the matched files. Different bytes do not imply the workouts differ: inspect session start/duration and activity identity, file IDs, GPS, power, HRM-600 and Stryd developer fields, message counts, units, missing fields, and revisions with FIT SDK locally. Do not merge distinct activities based on timestamps alone. Record unresolved discrepancies as blockers or explicitly accepted limitations.
4. Evaluate raw monitoring/sleep/HRV and other recovery data separately. Activity hashes cannot prove raw monitoring coverage or aggregation-level equivalence; compare endpoint coverage, source timestamps, missingness, resolution and daily observations locally. Rest-day wellness refresh must work with no new activity.
5. Verify independently the intended Drive account/destination, exact newly published bytes and freshness, repeated unattended runs (including network outage, token reuse, and recovery), no changes to the native backup, and rollback. Record only non-sensitive pass/fail conclusions and unresolved limitations in issue #62/#63.

The tool intentionally returns `not_verified` for identity, calendar coverage, semantic field parity, Drive publication, and seven-day acceptance; wellness parity is `not_evaluated`. It cannot close the live acceptance gate by itself.

Offline tests:
```bash
python3 -m unittest discover -s tests -p test_cloud_parity.py -v
```
