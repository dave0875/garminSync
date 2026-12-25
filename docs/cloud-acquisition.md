# Optional wireless acquisition (#59–#66)

## Status and source boundary

This is an **opt-in candidate**, separate from native USB acquisition. The
native daemon, its Drive backup and verification rules remain unchanged.
Cloud records are immutable, content-addressed local files, **not** a
complete native filesystem or a replacement for raw monitoring FIT.
Do not move them into the native backup directory. For data consumers,
count exact duplicates only once; distinct or ambiguous revisions are
preserved for review. See cloud-parity.md.

The optional client is unofficial and can break or be rate-limited. The
pinned Python 3.12 Linux x86_64 environment includes the FIT SDK and all
resolved wheels with hashes. See cloud-client-candidate.md.
No credentials or health artifacts belong in the repo or CI.

## Candidate pilot (local operator only, after exact-head CI passes)

Use a private terminal under the dedicated GORF pilot account. Follow
[the exact-revision private pilot installer](cloud-pilot-install.md), including
its refusal gate for overlapping runner/native/pilot accounts. The existing
GitHub Actions native deployer does not install these files. Do not run live
commands in a CI workspace or through Actions.

After the installer succeeds and its unit check confirms both optional
units disabled/inactive, use the installed candidate:

```bash
cd "$HOME/.local/lib/garmin-wireless"
venv/bin/python cloud_runner.py enroll
venv/bin/python cloud_runner.py cycle --only activities
venv/bin/python cloud_runner.py cycle --only wellness --days 2 --timezone America/New_York
venv/bin/python cloud_runner.py status
```

Enrollment is local-only, can require your MFA, and cannot silently bind
another account. Default private state is `~/.local/state/garmin-wireless`;
enrollment creates the token store. Never paste credentials into chat or
logs. If explicit same-account reauthentication is needed, stop timers
first and run `venv/bin/python cloud_runner.py enroll --reauthenticate`.
Every live enrollment, acquisition and publication command rechecks the
installed exact-revision root-owned one-VM isolation receipt, effective pilot
UID, controller and unit identity. A checkout or stale receipt cannot enroll.
The controller/units and legacy-runner retirement must continue to be maintained
by the root operator; revoke the receipt after changes until re-audited.

The acquisition stage is marked `pending` durably before provider operations.
Only a successful final bound-account check and token persistence can commit
the actual content-addressed inventory for publication. Failed or interrupted
finalization leaves the stage ineligible for both further acquisition and
publication, even after a new login. In a private terminal, after investigating
and stopping the timer, recover by preserving all staged data and checkpoint
history rather than deleting or blessing it:

```bash
venv/bin/python cloud_runner.py quarantine-stage --confirm PRESERVE_UNVERIFIED_STAGE
venv/bin/python cloud_runner.py cycle --only activities
```

Quarantine is local, immutable-to-the-workflow storage, never a source for
automatic upload. A subsequent new acquisition must finalize its own account
session. Activity FIT validation requires actual session and activity records,
not merely a matching file identifier or CRC.
Generic failures are sanitized; consult local operator diagnosis instead
of enabling verbose provider logs.

Status counts are acquisition/publishing outcomes, not physiological
coverage or a claim that current Garmin data exists. Success means the
intended bounded operation completed; unsupported/unavailable and
page limits remain visible. Regular activity polling scans the most
recent 20 items and skips verified known IDs. Daily reconciliation freezes
up to 100 observed IDs in a private checkpoint, refreshing at most five per
activation and checking a soft 120-second budget between operations. It
advances the checkpoint only after a verified immutable artifact is committed.
Pending work resumes on the next due cycle without claiming reconciliation
freshness; authenticated staged chunks may still publish independently. A list
can shift during initial discovery, and one I/O operation may exceed the soft
budget; this is neither a remote snapshot transaction nor a full-history
guarantee. Older catch-up needs separate qualification.
Wellness has independent one-hour cadence, using a two-day overlap by
default. Date ranges use host timezone unless `--timezone` is specified.
Provider/storage failure imposes a conservative global cooldown with
bounded exponential delay. No tight retries. Local status is private.
Data is only published when explicitly configured (see cloud publication
documentation); the USB remote must never be reused.

## Optional scheduling—staging-only pilot

After the dedicated installer has installed the exact candidate and verified
its staging-only units, and successful private one-shot staging and review,
the operator may start the temporary pilot timer:

```bash
systemctl --user daemon-reload
systemctl --user enable --now garmin-wireless.timer
systemctl --user status garmin-wireless.timer
```

The timer calls the staging-only cycle every ten minutes after the previous
run finishes; due stages are controlled by private runner state and a
process lock. A policy-reviewed local service override for publication
must identify a separately approved Drive config. Do not activate the
publication override until one-shot Drive verification and rate-limit
tests are successful. Persistent operation requires an active user
systemd manager; do not change linger settings automatically.

Rollback: `systemctl --user disable --now garmin-wireless.timer`, then
`systemctl --user stop garmin-wireless.service`. Leave the native watch
service and files intact; leave private tokens and data in place until
the operator decides recovery/revocation. Do not declare wireless
production-ready until the seven-day gate in cloud-qualification.md passes.

Use `cloud_semantic_parity.py` for conservative selected-field FIT parity and
`cloud_seven_day.py` for the private seven-day evidence ledger; neither is
a production authorization mechanism. See the qualification guide.
