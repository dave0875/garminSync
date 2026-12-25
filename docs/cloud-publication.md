# Optional verified wireless publication (#64–65)

Do not enable a timer until the integration CLI, secure client, offline tests,
account binding, Drive UAT and operator acceptance are complete. Native
`gdrive:Garmin/Fenix8_Backup` and `gdrive:Garmin/Fenix8_Archive` are unchanged.
The existing native deploy script neither installs nor enables this adapter.
CI uses synthetic fixtures only; it must never see a real rclone config,
Garmin token, marker, FIT, wellness payload, or private receipt.

## One-time operator-local configuration

1. While signed into the intended Google Drive account, create a **new empty
   private folder** as a separate sibling of the native backup/archive (or
   elsewhere in the intended Drive). Do not select either native folder or
   a parent that contains them. Confirm there are no shared users, shortcuts,
   unrelated files, or nested folders. Record its explicit immutable folder ID
   from the URL in the private wireless settings on GORF, not in source or
   CI. Root ID is not inferred from a Drive display name.
2. Generate a new exactly 32-byte random proof file locally and upload it to
   that approved folder through Drive's authenticated UI, under the exact
   filename `_garmin_wireless_target_v1`. Do not place the proof in any other
   folder. For example (private operator terminal only):

   ```bash
   umask 077
   install -d -m 700 "$HOME/.config/garmin-wireless"
   PROOF="$HOME/.config/garmin-wireless/_garmin_wireless_target_v1"
   python3 - "$PROOF" <<'PY'
   import os, sys
   with open(sys.argv[1], "xb") as f:
       f.write(os.urandom(32))
   PY
   sha256sum "$PROOF"
   ```

   Store the digest locally in the operator's wireless settings; do not post it
   in GitHub. If the proof already exists, investigate rather than silently
   replacing it. The local proof is never part of any staged source directory.
3. Configure a **dedicated** private rclone file via local interactive
   authentication only, e.g.
   `rclone --config "$HOME/.config/garmin-wireless/rclone.conf" config`.
   Create exactly one remote named `garmin-wireless`, backend `drive`, with
   an approved own OAuth client ID and explicit `root_folder_id` equal to the
   new folder ID. Do not reuse the native remote alias/config file, and do not
   configure impersonation, service accounts, shared-drive overrides, other
   backends, alternate endpoints, or implicit remote fallback. File must be
   owner-only (0600); containing directory owner-only (0700). No symbolic or
   hard-linked config, and no untrusted directory ancestors. Use the existing
   approved Google OAuth policies. A `drive.file` authorization may not have
   access to a marker created outside that application's authorization; verify
   local read-only access and stop if denied. Do not silently expand the scope
   or use a second account to work around denial. Any broader approved scope
   is an explicit separate operator decision. Google's shared rclone OAuth
   client retirement is documented by rclone; do not use it by default.

## One-shot verification then explicit scheduled publication

After the isolated pilot installer, successful local enrollment, one-shot
activity/wellness staging and identity checks, create a private (0600)
`$HOME/.config/garmin-wireless/publication.json`. Use the actual absolute
configuration path, enrolled folder ID and proof digest locally. The schema is:

```json
{"config_path":"/absolute/private/path/rclone.conf","folder_id":"APPROVED_FOLDER_ID","marker_sha256":"APPROVED_MARKER_SHA256","account_sha256":"ENROLLED_GARMIN_PROFILE_SHA256","state_root":"/home/garmin-wireless/.local/state/garmin-wireless"}
```

These are placeholders, not working credentials. Read the locally enrolled
`profile_sha256` from the private `tokens/account-binding.json` into the
private publication configuration without logging it. Use the actual installed
pilot state root. The CLI requires a verified stage inventory from a successfully
finalized session for that exact enrolled account; a config alone is not
publication authorization. Run as the pilot account:

```bash
cd "$HOME/.local/lib/garmin-wireless"
venv/bin/python cloud_runner.py cycle --only publish --publish-config "$HOME/.config/garmin-wireless/publication.json"
venv/bin/python cloud_runner.py status
```

Repeat only when the runner says the publication stage is due, until pending
is zero. If any identity, upload or downloaded-content verification fails,
stop; do not point the adapter at a native folder or turn off checks. After
private review of the successful one-shot and explicit publication approval,
a local operator can add a user-service override (preview first with the unit
stopped). Substitute the chosen IANA calendar timezone if different:

```ini
[Service]
ExecStart=
ExecStart=%h/.local/lib/garmin-wireless/venv/bin/python %h/.local/lib/garmin-wireless/cloud_runner.py cycle --timezone America/New_York --publish-config %h/.config/garmin-wireless/publication.json
```

Verify the actual installed unit and override locally with `systemd-analyze
--user verify` and reload the user manager. Enable the temporary pilot timer
only after these checks and the supervised one-shot pass. This is a pilot,
not production acceptance. Keep detailed operator outputs private.

## Python interface and guarantees

```python
from pathlib import Path
from cloud_publish import PublishConfig, publish

config = PublishConfig(Path(private_rclone_config), approved_folder_id,
                       private_marker_sha256)
result = publish(config, activity_stage_dir, wellness_stage_dir,
                 max_uploads=10, validate_fit=fit_semantic_validator)
```

Source directories must be absolute, dedicated, private local staging
locations. Files must be owner-only, regular, single-linked, and named by
activity ID/date/metric plus exact SHA-256 as defined by acquisition.
Hidden state files are never transferred; unexpected other filenames are
rejected. Each FIT candidate must pass the integration CLI's semantic
validator prior to any write. The publication component checks content
addresses, not FIT semantics by itself. A per-config local lock prevents
overlapping invocations.

The remote is a flat separate folder; object names are prefixed by
`activity-` or `wellness-`. Parent account identity is not inferred from
rclone's remote alias. Destination identity is the pinned folder ID plus its
out-of-band proof; this does **not** establish an account email or guarantee a
folder is inaccessible to other accounts. The operator must verify account
ownership and sharing in Drive. Rclone's environment is stripped of injected
overrides; only the explicit dedicated config is used. Shortcuts are skipped
to prevent writes through them, so the operator must confirm independently
that none exist in the dedicated folder.

Before writing, we check local artifacts, the remote inventory, duplicates,
name collisions and actual SHA-256 readback of the folder proof. Recheck the
proof before every write. Each new object is copied with `--immutable` and
`--checksum`, then read back and SHA-256 hashed by rclone; the final read-only
listing checks receipt-matched and new objects. No sync, deletion, dedupe,
overwrite, folder creation or archive mutation. Revisions are separate
immutable names. Partial successful uploads are preserved and rechecked on
retry; no promise of remote batch atomicity.

Return keys are aggregate counts only:
- `verified`: actual successful downloaded-content SHA-256 checks this run.
- `uploaded`: new copies with actual successful readback this run.
- `matched`: earlier successful readbacks recorded in a **private** local
  receipt, with current matching Drive hash metadata and size. This is
  historical verified evidence, **not** a current byte download.
- `pending`: staged objects without positive verification. A positive count
  means incomplete publication; do not promote freshness.

At most 10 new/unknown object readbacks by default per invocation; prior
readbacks are reused only via the private local receipt and size+hash
metadata. Missing metadata forces actual readback. Do not delete receipt to
force a large re-download within a routine timer. A full parity/readback
audit is a separate bounded UAT step. Drive permits duplicate names: detect
visible duplicates, stop on conflict. The lock serializes this writer, not
unrelated manual Drive modifications.

## Scheduling and release gates

Use a separate opt-in oneshot user service/timer with 0077 umask, bounded
runtime, no overlap, sanitized aggregate logs, and conservative activity and
wellness polling. Keep existing native daemon, unit, runtime, remote and
deployer unchanged. Timer activation and rollback are local operator actions
only after exact-commit CI qualification and manual staging/Drive UAT; stop
and disable the new timer alone on failure, preserve all uploaded objects.
No credentials or private data belong in GitHub Actions. No live testing or
deployment occurred in this adapter's development.

Synthetic tests include fake Drive command responses and a real local
rclone transport fixture that substitutes only a temporary local directory,
with explicit empty config. Verify actual GORF rclone version, dedicated
Google authentication, permission errors, interrupted transfer, marker
mismatch/duplicate-name failure, repeated idempotent publication, actual cloud
readback and seven-day FIT/health parity separately before production cutoff.

References (rclone): https://rclone.org/drive/ ,
https://rclone.org/commands/rclone_hashsum/ ,
https://rclone.org/docs/#immutable
