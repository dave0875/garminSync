# GORF private wireless pilot installer (#65–66)

**Do not enroll or schedule this pilot until the exact draft PR revision has passed
GORF CI and the independent account-isolation gate has passed.** This installer
is separate from `scripts/deploy-gorf.sh`. It never starts or enables a service,
accesses existing USB/Drive backup, requests credentials, or uploads data. It does
not change runner configuration, account permissions, sudoers or linger.

## Blocking host isolation check

The existing GORF native deploy path requires `dbarker@GORF`. Evidence of the
runner installation under `/home/dbarker/actions-runner-garmin-sync` suggests
that CI and native operations may presently share the same UID; check the actual
runner service locally. A private HOME alone does not isolate native backup data
from a same-UID CI process. Three distinct non-root accounts are required:

- Existing `garmin-sync-gorf` runner under a dedicated unprivileged UID.
- Native USB backup operator UID (currently expected to be `dbarker`).
- New dedicated pilot UID, with owner-only home on a trusted local filesystem.

From a trusted GORF admin terminal, inspect the actual existing runner service
name (do not register another runner):

```bash
systemctl list-units --all 'actions.runner.*' --no-pager
systemctl show ACTUAL_RUNNER_SERVICE --property=User,Group,SupplementaryGroups,NoNewPrivileges,MainPID,ActiveState
```

Evaluate its actual UID/group membership, sudoers privileges, capabilities,
ACLs, user-session access, mounted filesystems, native backup/credential
permissions and any runner-specific group assignments. Ensure CI cannot read
native or pilot data, token stores or rclone config, and cannot execute through
an alternate privileged account. Do not send the service environment, private
paths, credentials or underlying datasets to GitHub. Record only sanitized
PASS/refusal and exact qualified SHA. The installer verifies host, local TTY,
active system-level declared runner user/process, NoNewPrivileges, distinct
UIDs, obvious privileged groups and safe pilot-home ownership/mode. It cannot
prove every ACL or privilege boundary and requires an explicit operator
attestation of the independent audit.

If the runner UID and native UID coincide, **stop**. Changing the runner to a
separate UID without engineering a least-privilege native release path would
break the current native deployer's `dbarker` requirement. That is a separate
reviewed architecture task, not authorization to alter the existing registration
or USB backup. There is no same-account exception or temporary bypass. Do not
create live pilot tokens before this gate passes.

## Installation after all preconditions pass

Use a genuine private login terminal as the dedicated pilot account (not the
runner, root, or `sudo` shell), with Python 3.12, Git, a running user systemd
manager and a 0700 owner-only home. Use a separate checkout owned by the pilot
account. Confirm the exact commit against PR review and GORF CI independently
before executing code from that checkout. Commands below contain placeholders;
substitute them locally, and never put credentials or actual health data here.

```bash
umask 077
revision=EXACT_QUALIFIED_40_CHAR_SHA
repo="$HOME/garmin-wireless-checkout"
runner_unit=ACTUAL_RUNNER_SERVICE.service
native_user=dbarker
git clone https://github.com/dave0875/garminSync.git "$repo"
git -C "$repo" checkout --detach "$revision"
python3.12 "$repo/cloud_pilot_install.py" install \
  --repo "$repo" --revision "$revision" --runner-unit "$runner_unit" \
  --native-user "$native_user" \
  --confirm-isolation GORF_PRIVATE_PILOT_ISOLATION_VERIFIED
```

The installer uses a fixed allowlist read from exact Git commit blobs, not
working-tree files, and builds `~/.local/lib/garmin-wireless/venv` in place
using the hash-pinned lock. It verifies the lock's installed package versions
and `pip check`, installs the two staging-only user units, verifies them with
`systemd-analyze`, reloads the user manager and requires them to remain inactive
and disabled/static before recording the commit. It neither copies nor even
looks for any real Garmin or Google credentials or health artifacts. Run the
same command again only for the same candidate: it verifies exact installed
bytes and dependency versions, with no automatic replacement. Existing partial
installations, unsafe paths, enabled units or conflicting overrides are refused.
Any interrupted installation is left intact for local review; never blindly
remove a directory that might contain private data. No in-place upgrade is
implemented. Before changing revisions, stop and disable the pilot, retain its
private state, review the candidate, and plan an explicit migration separately.

Replace `install` in the command with `check` to confirm the exact committed
sources, lock versions, unit identity and aggregate active/enable states. This
check does not report health values or authenticate. `check` refuses unreviewed
unit overrides; Drive publication overrides require separate acceptance.

## Next actions only after successful installation

Follow `docs/cloud-acquisition.md` for private local enrollment and staging,
using `~/.local/lib/garmin-wireless/venv/bin/python` with its installed
`cloud_runner.py`. No health data belongs in the checkout. Do not enable the
staging timer before successful supervised one-shot qualification. The installer
only leaves it disabled; an independent operator explicitly controls activation.
Complete private Drive proof/readback and full seven-day qualification before
production acceptance. Native USB backup is retained throughout.

## Stop / rollback

Replace `install` with `rollback` using the same exact reviewed checkout and
host-isolation parameters. It checks unit identity, stops the timer and service,
disables persistent/runtime timer enablement and verifies they're inactive. It
leaves code, venv, credentials, staged health files, uploaded objects and native
backup untouched. If isolation was lost, the reviewed checkout is unavailable,
or unit verification reports an unexpected fragment, do **not** run the installer
again just to stop the pilot. Under the correct pilot account, inspect the
actual optional unit identities locally, then perform emergency stop/disable:

```bash
systemctl --user stop garmin-wireless.timer garmin-wireless.service
systemctl --user disable garmin-wireless.timer
systemctl --user disable --runtime garmin-wireless.timer
systemctl --user is-active garmin-wireless.timer garmin-wireless.service
systemctl --user is-enabled garmin-wireless.timer
```

Expected final state: inactive timer and service, disabled timer. Confirm no
in-flight optional writers and separately verify the unchanged native pipeline.
Do not disable native units. If isolation was compromised, consider token
revocation only through the approved private account process.

## Qualification

`tests/test_cloud_pilot_install.py` uses synthetic temporary-directory fixtures
and mocked commands only. Run on the existing GORF runner via CI. No pilot
installation, enrollment, unit verification against a real user manager,
activation, or live acceptance has been performed by these tests. Record those
steps separately on the exact approved candidate and under the correct OS
account; no credentials or health data in CI.
