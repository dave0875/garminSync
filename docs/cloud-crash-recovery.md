# Wireless acquisition crash safety

This applies to the optional Linux local pilot only. The native daemon,
native Drive backup and installer remain unchanged.

## Stage completion

The runner persists an `in_progress` marker before starting a stage. A
successfully staged provider result is `awaiting_finalization` before
the account-bound provider session is closed and token persistence
finishes. Until then, `last_success` retains its previous value (or null).
At successful finalization the provider and auth-session success states
are committed together, with one atomic JSON replacement and directory
fsync. If finalization fails, pending stages become incomplete without
advancing freshness; publication is not attempted.

Process interruption leaves one or more unfinished markers. The next
cycle, under the runner lock, converts them to incomplete with the
previous success and attempt timestamps intact and sets ordinary failure
backoff. Already staged immutable content remains; subsequent acquisition
can safely verify or add revisions. A killed publication can likewise be
retried using its separately persisted remote-readback receipt.

Nothing in this mechanism proves that a successful stage saw every
physiological record. Stage timestamps are runner cycle-start timestamps,
not event timestamps or comprehensive calendar coverage. An incomplete
auth state requires a subsequent successful provider cycle before
publication. The mechanism will not recover a revoked server refresh
token; local explicit reauthentication may still be required. A crash
after token commit and before state commit is conservatively treated as
incomplete and retried.

## Wellness files

Writers serialize on an exclusive flock of the private local staging
directory. A new private pending file is synced and linked into its
immutable content-addressed canonical name. The reserved pending name is
removed and directory metadata synced. If the process stops after the
link, a later wellness writer recovers the owner-private reserved name
under the same lock, while preserving the canonical name. The previous
candidate's eight-character pending names are recognized as well.

Recovery refuses unexpected permissions, symlinks and hardlinks with no
matching canonical artifact in this directory. Other pathnames are not
deleted. It does not claim to repair corrupted payload bytes: idempotent
acquisition and publication still independently verify canonical content.
Do not manipulate the staging directory manually or use standalone
publication concurrently with standalone acquisition; the integrated
runner serializes both under its separate root lock.

## Remaining review and qualification

Synthetic tests are authoritative only after the exact candidate runs
on the designated self-hosted GORF runner. Live interruption, systemd
timeouts, revoked-token handling, remote readback, and seven-day
calendar parity are separate private local pilot requirements. Recovery
assumes a trusted local POSIX filesystem. It is not an OS-account
isolation boundary, nor protection from a privileged process, same-UID
hostile writes, storage failure, or server-side changes.
