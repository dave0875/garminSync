# GORF private wireless pilot installer (#65–66)

**Do not enroll or schedule this pilot until the exact draft PR revision has passed
GORF CI and the independent account-isolation gate has passed.** This installer
is separate from `scripts/deploy-gorf.sh`. It never starts or enables a service,
accesses existing USB/Drive backup, requests credentials, or uploads data. It does
not change runner configuration, account permissions, sudoers or linger.

## Blocking host isolation check (shared homeController)

The shared controller runs CI inside one disposable KVM guest with a repository-scoped JIT registration. Garmin's former persistent host runner may share the native USB operator's UID. Do not create or load real Garmin or Drive tokens until the persistent host runner is stopped, disabled and no longer eligible in GitHub, the new `garmin-sync-ci-onevm` profile has actually passed native qualification and teardown, and the dedicated private pilot UID and operator UID are distinct non-root accounts. A runner label, offline test or existing active controller alone is not qualification.

The root operator must independently audit account privileges, ACLs, sudoers, service-supplied groups, native/private data paths, the old user/system runner service and GitHub registration, the root-owned controller/units, the exact native PR run and job, admitted manifest-keyed image and verified guest teardown. The pilot account must have owner-only home and no privileged groups. Preserve the USB daemon and native archive. Do not copy credentials or health data into CI, GitHub or the receipt.

After the exact candidate passes and the audit is complete, root installs `/etc/garmin-wireless-onevm.json` as a regular, root-owned, non-writable-by-others file (0644 is appropriate). Record only the following sanitized evidence; all values below are placeholders, not approval:

```json
{
  "schema": "GORF_GARMIN_ONEVM_ISOLATION_V1",
  "repository": "dave0875/garminSync",
  "revision": "<exact-reviewed-40-hex-head>",
  "pilot_uid": 1234,
  "native_uid": 1235,
  "run_id": 123456,
  "job_id": 123457,
  "checkout_sha": "<exact-qualified-40-hex-checkout>",
  "controller_path": "/usr/local/sbin/<actual-controller-executable>",
  "controller_sha256": "<sha256-installed-controller>",
  "service_sha256": "<sha256-loaded-home-controller-drain.service-fragment>",
  "timer_sha256": "<sha256-loaded-home-controller-drain.timer-fragment>",
  "legacy_runner_disabled": true,
  "isolation_audited": true
}
```

The installer verifies root ownership/no writable ancestors, strict receipt identity, actual loaded fragment bytes and controller bytes, an enabled active timer, no unit drop-ins and root service routing. The receipt is a root operator's attestation of actual CI/host evidence, not a claim that the pilot can independently authenticate historical Actions logs or prove all isolation from its unprivileged account. Refuse a stale receipt after any controller, unit, candidate revision or account change; independently re-audit before replacing it. The previous `--runner-unit` installer mode remains available for offline staging only, with separately established distinct, nonprivileged persistent-runner isolation. Live entrypoints require the current shared-onevm receipt on every operation. Revoke the receipt and stop the pilot if any legacy runner is enabled again.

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
native_user=dbarker
git clone https://github.com/dave0875/garminSync.git "$repo"
git -C "$repo" checkout --detach "$revision"
python3.12 "$repo/cloud_pilot_install.py" install \
  --repo "$repo" --revision "$revision" --shared-onevm \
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
shared-onevm isolation parameters. It checks unit identity, stops the timer and service,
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
