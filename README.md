# Garmin Fenix 8 native sync

Native, read-only preservation of a physically connected Garmin Fenix 8 to `gdrive:Garmin/Fenix8_Backup`.

```text
Linux: Fenix 8 native filesystem -> GVFS/GIO ----------\
                                                      +-> rclone copy/check -> Google Drive
macOS: Fenix 8 MTP -> libmtp read-only staging --------/
                                                      \
                                                       -> optional official garmin-fit-sdk diagnostics
```

On macOS the watch is not required to mount beneath `/Volumes`. The libmtp transport
first materializes a temporary, verified snapshot of the selected `GARMIN` tree. No
Google Drive mutation begins until staging completes and the enrolled Fenix identity
has been confirmed.

The device filesystem is authoritative. `rclone copy` is non-destructive: destination-only objects remain, changed destination objects are placed beneath `gdrive:Garmin/Fenix8_Archive`, and the watch is never written to. FIT decoding is post-copy diagnostics; it cannot reject a legitimate native artifact. On Linux, automatic runs select files modified since the previous verified sync and check those files; they do not recheck all historical files on each connection.

The daemon records the start time of a successful run as the next selection watermark, so changes during that run are included next time. For the first run after upgrading an existing installation, it uses a one-hour overlap before the last success. Files with missing or invalid timestamps are included. If there is no valid prior success, the daemon performs a full baseline copy. An incremental run cannot detect an old file whose timestamp is preserved or moved backward, or independent corruption of an older Drive object. Run `garmin-syncctl audit` when a full source-to-Drive checksum check is needed; it is read-only and does not repair mismatches.

The backup is bound to an explicitly enrolled Fenix identity. The raw Garmin device ID is never stored; its SHA-256 identity is written to `~/.config/garmin-sync/device.json` with private permissions. An unenrolled, different, or ambiguous Fenix cannot write into the authoritative backup.

## Deliberate exclusions

Maps, unlock/firmware assets, music, video, and image media are excluded. All other native files are considered, including `Debug/MetricsBackup`, `Activity`, `Monitor`, `Metrics`, `HRVStatus`, and `Sleep` whenever present. No Garth, Garmin Connect API, browser authentication, token, cookie, or cloud JSON source is used or included in this project.

## Layout

- `garmin_sync.py` — discovery, locking, raw transport, verification, state.
- `garmin_fit_inspect.py` — read-only official FIT SDK diagnostics.
- `systemd/` and `bin/` — Linux user-service and portable operator entry points.
- `tests/` — controller and local-rclone regression fixtures.
- `scripts/deploy-gorf.sh` — guarded, atomic per-user deployment for GORF.

Local device data, runtime state, forensic evidence, credentials, and the pre-cutover rollback archive are intentionally excluded from Git.

## Local development and CI

Use Python 3.12+ and rclone:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
PYTHONPATH=. python3 -m unittest discover -s tests -v
```

CI installs and verifies the tooling used by its static guards, proves the production source contains no cloud-client references, smoke-tests GIO, exercises the checkout's official FIT SDK inspector with valid and corrupt FIT inputs, and runs the local-rclone regression suite. It does not access a watch, Drive, or credentials.

## macOS sync

macOS uses the same archive, checksum verification, identity pinning, exclusions, and
FIT diagnostics as Linux, but reads the watch through libmtp instead of GVFS. It can
run manually or under a per-user LaunchAgent that syncs once when the enrolled Fenix 8
appears on USB, then waits for a physical disconnect before another successful sync can
be triggered. Failed runs are retried with bounded backoff while the watch remains
connected.

Prerequisites on a MacPorts system:

```bash
sudo port install python312 rclone libmtp
sudo port select --set python3 python312
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Configure the same Google Drive remote used by production:

```bash
rclone config
rclone listremotes
rclone lsf gdrive:Garmin --max-depth 1
```

With exactly one Fenix 8 connected over USB/MTP, enroll it once and run a dry-run before
the first copy:

```bash
.venv/bin/python garmin_sync.py enroll
.venv/bin/python garmin_sync.py once --dry-run
.venv/bin/python garmin_sync.py once
.venv/bin/python garmin_sync.py verify
```

After enrollment, the shorter manual aliases are also available:

```bash
.venv/bin/python garmin_sync.py dry-run
.venv/bin/python garmin_sync.py force
.venv/bin/python garmin_sync.py status
```

### Automatic reconnect sync with launchd

Install the user LaunchAgent from the checked-out repository:

```bash
bash scripts/install-macos-launchagent.sh install
```

The LaunchAgent starts the repository's `.venv/bin/python garmin_sync.py watch` process
at login and keeps it running. The watcher checks the macOS USB registry without opening
MTP. When a Fenix 8 USB connection appears, it acquires the normal process lock and runs
one guarded copy. The existing enrollment check still verifies the actual watch identity
before any Drive mutation.

Useful operations:

```bash
bash scripts/install-macos-launchagent.sh status
tail -f ~/Library/Logs/garmin-sync/watch.log
bash scripts/install-macos-launchagent.sh uninstall
```

After updating the repository or virtualenv, reinstalling the LaunchAgent is safe and
restarts it against the current checkout:

```bash
git pull origin main
bash scripts/install-macos-launchagent.sh install
```

The macOS transport invokes only the read side of libmtp. It inventories the device
with `mtp-filetree` and `mtp-files`, then downloads selected objects with repeated
`mtp-connect --getfile` operations packed into as few safe command sessions as the
macOS argv budget allows. This matters because each `mtp-connect` process establishes a
new libmtp session and device listing. Every staged object still receives an exact-size
check, and the watch is re-inventoried after staging before Drive is touched.

Because the staged snapshot is immutable for the lifetime of the run, the macOS copy
path skips the additional pre-copy Drive dry-run used for Linux's live mounted source.
Snapshot copy/check operations use rclone's bulk destination listing path rather than
`--no-traverse`, reducing Google Drive API chatter when hundreds of files are unchanged.
Archive-before-overwrite, checksum comparison, the final `rclone check`, identity
pinning, post-stage MTP consistency verification, and FIT diagnostics remain in place.
Explicit `once --dry-run` still performs a single read-only Drive comparison. Maps,
firmware/unlock assets, music, video, and images remain excluded exactly as on Linux.

## GORF deployment

Deployments occur only from the current `main` revision, after CI, on a runner labeled `self-hosted`, `Linux`, `X64`, `gorf`, and `garmin-sync`. The deploy script is guarded to run only as `dbarker` on host `GORF`, verifies that the checkout SHA is still the current GitHub `main` SHA, and refuses stale workflow runs.

The deployer compares the candidate runtime with the installed runtime. Documentation-only and runner-only changes do not restart `garmin-sync.service`. A real runtime/dependency change is snapshotted beneath `~/.local/bin/garmin-retired/deploy-<UTC>/`, installed atomically, stamped in `~/.local/bin/garmin-sync/build.json`, and accepted only after application-level PID/build readiness matches the deployed commit. The one-time migration also archives and removes the retired `~/.config/autostart/garmin-sync.desktop` launcher so systemd is the sole automatic owner. Deployment never invokes rclone against the watch.

The existing GORF runners are registered to other repositories and cannot serve this repository simultaneously. Register a separate runner rather than reconfiguring one of them:

```bash
mkdir -p ~/actions-runner-garmin-sync && cd ~/actions-runner-garmin-sync
# Download the matching runner release, then obtain a one-time registration token
# from github.com/dave0875/garminSync/settings/actions/runners/new.
./config.sh --url https://github.com/dave0875/garminSync --token TOKEN \
  --name garmin-sync-gorf --labels gorf,garmin-sync --unattended
install -Dm644 /path/to/garminSync/systemd/actions-runner-garmin-sync.service \
  ~/.config/systemd/user/actions-runner-garmin-sync.service
systemctl --user daemon-reload
systemctl --user enable --now actions-runner-garmin-sync.service
```

## First enrollment and replacement

After the hardening release is installed, the service intentionally remains in `unenrolled` state until the attached Fenix is explicitly pinned:

```bash
garmin-syncctl enroll
garmin-syncctl status
```

Enrollment requires exactly one qualifying Fenix 8. Replacing the enrolled watch is an explicit maintenance action:

```bash
systemctl --user stop garmin-sync.service
garmin-syncctl enroll --replace
systemctl --user start garmin-sync.service
```

## Archive policy

`gdrive:Garmin/Fenix8_Archive` is preservation storage for overwritten destination objects. The default policy is **preserve indefinitely; no automatic deletion**. `garmin-syncctl doctor` reports the number of top-level archive run directories so growth is visible and can be reviewed manually before any future retention policy is introduced.

## Backup health versus process readiness

`garmin-syncctl status` now includes a `sync_health` object in addition to the
existing service `healthy` field. A running service and a previous successful
run are **not** evidence that a newly connected watch or activity is backed up.

For a short live view, run `garmin-syncctl progress --watch` before or after
connecting the watch. It prints each phase and rclone's current check, transfer,
and byte counts as they arrive. It follows automatic retries while the watch
remains connected and exits after a verified result or disconnection.
`garmin-syncctl progress` prints one snapshot. The same structured
`sync_progress` record is available in `garmin-syncctl status`; its step number
shows phase order, not a time or byte percentage for the whole run. A completed
preview is labeled separately from a verified backup.

- `waiting_for_device`: no mounted enrolled watch; last success is historical.
- `connected_unverified`: the watch is visible, but this mount session has no verified copy yet.
- `syncing`: a copy/verification is active; the backup is not yet proven.
- `synced`: the currently mounted watch completed a verified copy in this daemon session; check `verification_scope` for incremental versus full coverage.
- `degraded`: device unenrolled, run failed/blocked/retrying, or daemon not ready.

`readiness` remains the process/build deployment gate and does not require a
plugged-in device. The `healthy` field preserves backward-compatible service
semantics; use `sync_health.state` when deciding whether an activity is backed up.

## Linux USB/MTP troubleshooting

On GORF, the daemon now reconciles **read-only** Linux sysfs descriptors at
`/sys/bus/usb/devices` alongside the existing Gio/MTP mount events and 60-second
mount scan. If exactly one unmounted Fenix 8 MTP volume is available, it also
requests a Gio mount and retries at most once per minute. The enrolled watch
identity is still checked before any backup begins. `usb_state_changed` appears
only on state transitions. The structured
`status` state includes `usb_state`, `mtp_mounted`, and `mtp_mount_delayed`:

- `absent`: no visible Garmin USB device; check data cable, connector, and port.
- `garmin_transient`: the `091e:0003` interface is visible, but not the expected MTP interface.
- `fenix_mtp_interface`: Linux can see `091e:51b5`; MTP mount can still lag.
- `unavailable`: sysfs probe unavailable, not evidence of disconnection.

A stable Fenix USB interface without its mounted Garmin source for at least
120 seconds emits one `mtp_mount_delayed` event until the state changes.
Kernel-level enumeration failures that never produce a sysfs entry **cannot**
be diagnosed by this observer. For physical enumeration failures use
`sudo journalctl -k -f`, `lsusb -d 091e:`, and check your cable/port.
The daemon never resets USB devices, reads privileged kernel logs, or
changes the existing enrolled-device verification.

The Linux live MTP copy, preview, and verification use one rclone checker and
one transfer, instead of rclone's default eight checkers and four transfers.
This limits simultaneous reads from the watch while retaining checksum
comparison and the final one-way verification. If completed-file counters stop
advancing for three minutes, the daemon records a `sync_stalled` event and
raises an alert. After eight minutes without progress it terminates that rclone
phase and retries the whole run with the existing bounded backoff. No partial
run is marked verified.

`garmin-syncctl status` exposes a persistent `sync_health.active_alert`. The
daemon raises deduplicated alerts for an unverified disconnect, a
long-lived transient USB mode (90 seconds), a delayed MTP mount (120 seconds),
a stalled read, or a failed run. It clears the alert only after a verified copy.
On a desktop it also sends a best-effort notification using `notify-send` on
Linux or Notification Center on macOS. Journal events and the status alert remain
available when desktop notifications cannot be delivered. A running service or
a completed preview is not proof of a backup; look for `sync_health.state` =
`synced` and `verified_current_connection` = `true`.

The [Garmin fēnix 8 forum](https://forums.garmin.com/outdoor-recreation/outdoor-recreation/f/fenix-8-series/385718/fenix-8-losing-connection-to-garmin-express)
contains reports of repeated USB disconnects across cables and computers. A
[Garmin representative explains the watch's USB mode setting](https://forums.garmin.com/outdoor-recreation/outdoor-recreation/f/fenix-8-series/401830/why-i-can-t-use-the-ui-while-charging-f8/1893411).
The application can detect and report these failures, but a failing physical
USB link or watch-side MTP mode still needs attention at the watch, cable, or port.

## Proven activity backup reporting

After a successful `rclone check --one-way` and a final source inventory and
watch identity check, the sync records one `activity_verified` journal event
for the newest selected native Activity FIT. `garmin-syncctl status` exposes
`last_verified_activity` (also retained in `state.last_verified_activity`),
including the relative filename, the exact Google Drive destination path,
run ID, timestamp, verification method, source mode, and selection basis.

An Activity filename such as `Activity/2026-10-11-08-17-40.fit` uses the embedded
timestamp. Unusual/legacy names use file modified time or deterministic name
ordering as a **best-effort latest candidate**, with explicit
`selection_basis` provenance. The reported file *is* verified when the
verification event appears, but a fallback is not proof it is chronologically
the most recently recorded activity.

A `preview_completed`, `copy_completed`, or `inventory` log alone is never
proof that a workout reached Drive. Dry-runs cannot promote an activity;
verify-only reports `verified_activity` for that run but does not overwrite
the previously established successful-copy `last_verified_activity`.
Failed or interrupted runs also preserve the historical good record. If no
Activity FIT is selected, the new run reports none and retains its previous
historical record without claiming it is current.

For the Oct 11 half marathon, look for the precise FIT in the successful
`activity_verified` journal event (and match its `run_id` to `verified`),
then inspect `garmin-syncctl status`. The actual Drive backup remains
unconfirmed until such evidence exists.


## GORF graphical connection companion (issue #50)

The headless `garmin-sync.service` remains the sole owner of USB file ingestion,
rclone transfers and verification. A **separate** read-only GTK 3 observer
(`garmin_sync_ui.py`) starts for `dbarker` at graphical login via
`~/.config/autostart/garmin-sync-ui.desktop`. It does not require the watch
to mount before showing the window: Linux USB `091e:0003` triggers an
immediate **Select MTP** prompt; `091e:51b5` with no mounted filesystem
shows reconnect and cable guidance. It refreshes daemon transfer/check counts
once a second and announces **Done** only when the current mounted connection
completed a verified *copy*, not a dry-run, historical result or partial check.

Required graphical dependencies are system `python3-gi` and
`gir1.2-gtk-3.0`. GORF deployment checks GTK before installing the UI.
GUI-only updates install only `garmin_sync_ui.py` and its autostart entry,
without stopping/restarting the backup service or touching watch/Drive files.
The deployer attempts an immediate desktop startup when the user-systemd
manager exposes `DISPLAY` or `WAYLAND_DISPLAY`; otherwise it starts on
the next graphical login. A hidden companion keeps watching for new USB events
and reappears on a physical reconnect or verified completion.

Operator checks on GORF:

```bash
systemctl --user status garmin-sync.service
test -f ~/.config/autostart/garmin-sync-ui.desktop
/usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk'
pgrep -af garmin_sync_ui.py
garmin-syncctl status
```

If the graphical session is active but the companion has not started,
run `/usr/bin/python3 ~/.local/bin/garmin-sync/garmin_sync_ui.py`
from a terminal **inside that graphical desktop**. It uses a process lock,
so an existing copy remains the only instance. The **Retry sync** button sends
SIGUSR1 to the existing daemon only when MTP is mounted; it never starts a
parallel transfer. Closing the window hides it until the next USB connection
or actionable/verified state transition.

The desktop component intentionally does **not** display local Garmin file
paths, device identity hashes, rclone credentials, FIT contents, or Drive tokens.
The companion continues to work when its window is hidden; the existing
headless service is unaffected if GTK or the desktop session is unavailable.

## GORF performance qualification (issue #53)

The Linux snapshot candidate is deliberately **off by default** until measured
on the enrolled GORF watch. Existing direct checksum-copy/check behavior remains
the default. The new candidate captures selected files into a private
temporary directory under `~/.local/state/garmin-sync/staging`, with a
2 GiB capture cap and free-space reserve. It checks live inventory and
identity before and after staging and again before publishing verified
success. It skips the redundant preview of a staged source and compares
fresh local MD5/size inventory with a bulk-listed destination inventory.
A missing/invalid hash, duplicate expected path, or mismatch is an error;
destination-only objects are retained, changed destination objects archived.
FIT diagnostics run against the local snapshot. Normal failure paths clean up
the capture; an abrupt power loss or SIGKILL can leave private temporary data,
which must not be uploaded or reused. No metadata-based persistent hash cache
is used. Metadata checks cannot detect all concurrent same-size/same-mtime
changes; the verified result represents captured bytes.

The daemon publishes monotonic `phase_duration` events and per-run
`sync_progress.phase_durations`. First collect a matched small-delta/no-op
baseline using the unchanged default. Then, **with the watch disconnected
and no active backup**, enable the candidate for a controlled hardware test:

```bash
systemctl --user set-environment GARMIN_SYNC_LINUX_SNAPSHOT=1
systemctl --user restart garmin-sync.service
```

Connect the enrolled watch, observe the UI and wait for current-session
verified Done. Compare the elapsed timer, `considered` / `copied` /
`verified`, and journal phase timings with a comparable baseline:

```bash
journalctl --user -u garmin-sync.service -o cat --since today |
  grep -E '"event": "(phase_duration|linux_snapshot_ready|verified|run_failed)"'
garmin-syncctl status
```

Restore the default with the watch disconnected:

```bash
systemctl --user unset-environment GARMIN_SYNC_LINUX_SNAPSHOT
systemctl --user restart garmin-sync.service
```

The candidate is a qualification path, not yet a measured production
acceleration. Do not enable it permanently until the actual GORF timing,
Google Drive archive/checksum behavior, and disconnect/retry tests pass.

## Premium GORF graphical companion (issue #52)

The desktop window uses a dark GTK theme, locally generated animated SVG
watch-to-cloud artwork, a stage timeline, live metrics and an elapsed timer.
Elapsed time starts at observed USB connection, includes waiting/retries
during that connection, freezes at verified completion and resets on a new
physical connection. On a companion restart during a mounted connection,
the recovered duration is explicitly labeled as elapsed since mount.
Preview counts describe proposed changes, and dynamically discovered
copy totals do not masquerade as fixed whole-stage percentages.
The graphical smoke test is independent of production state:

```bash
xvfb-run -a /usr/bin/python3 garmin_sync_ui.py --smoke-test
```

The companion and the backup daemon remain separate processes. If an
unmanaged autostart instance is still holding the single-instance lock
after an upgrade, exit/re-enter the graphical session to load the new UI.

## Operator commands

The commands below are Linux/GORF service operations unless noted. On macOS use
`once`, `dry-run`, `force`, and `verify` as described above.


```bash
garmin-syncctl status
garmin-syncctl doctor
journalctl --user -u garmin-sync.service -n 50 --no-pager
garmin-syncctl force
garmin-syncctl dry-run
garmin-syncctl audit  # queue a full read-only checksum audit in the daemon
garmin_fit_inspect.py /path/to/native.fit

# A full direct verification owns the same process lock as the daemon.
systemctl --user stop garmin-sync.service
garmin-syncctl verify
systemctl --user start garmin-sync.service
```

`status` reports the live systemd PID, daemon PID, enrolled-device state, and deployed build metadata; it exits non-zero when the application is not healthy. `readiness` is an internal deployment probe that verifies process/build initialization even when a newly installed service is intentionally waiting for its first enrollment.
