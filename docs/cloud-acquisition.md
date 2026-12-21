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

Use a private terminal under the GORF pilot account, after confirming the CI runner cannot read pilot or native private data (see qualification gate). Choose a reviewed exact commit from the
draft PR; `git checkout --detach SHA` in a **separate** checkout.
The existing GitHub Actions native deployer does not install these files.
Do not run live commands in a CI workspace or through Actions.

In the separate checkout:

```bash
python3.12 -m venv venv
venv/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-cloud.txt
venv/bin/python -m pip check
venv/bin/python -m unittest discover -s tests -p 'test_cloud*.py' -v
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
Generic failures are sanitized; consult local operator diagnosis instead
of enabling verbose provider logs.

Status counts are acquisition/publishing outcomes, not physiological
coverage or a claim that current Garmin data exists. Success means the
intended bounded operation completed; unsupported/unavailable and
page limits remain visible. Regular activity polling scans the most
recent 20 items, skips verified known IDs, and daily reconciliation
rescans up to 100 items for original-byte revisions. Older history needs
separate qualification and explicit catch-up; no full-history guarantee.
Wellness has independent one-hour cadence, using a two-day overlap by
default. Date ranges use host timezone unless `--timezone` is specified.
Provider/storage failure imposes a conservative global cooldown with
bounded exponential delay. No tight retries. Local status is private.
Data is only published when explicitly configured (see cloud publication
documentation); the USB remote must never be reused.

## Optional scheduling—staging-only pilot

After successful one-shot staging and review, copy the exact candidate
and its isolated venv into the operator-managed
`~/.local/lib/garmin-wireless` checkout. The provided
`cloud/systemd/garmin-wireless.{service,timer}` units are **not** installed
or enabled by the native deployer. Inspect and locally install them under
`~/.config/systemd/user/`, then:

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
