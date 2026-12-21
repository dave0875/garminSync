# Optional Connect client authentication qualification

The optional client is `garminconnect==0.3.22`, released 2026-12-06,
requiring Python 3.12+. It is unofficial, separate from the native USB
runtime, and may fail because Garmin changes its endpoints or rate limits.
Do not alter or replace the existing USB installation or native requirements.

## Local dependency evidence (2026-12-21)

- Downloaded the exact wheel from PyPI; inspected its source and METADATA:
  https://pypi.org/project/garminconnect/0.3.22/
- SHA-256 for the wheel: `27139088246cf332cd231ebc59325c494ae013feb4af50954140a0491e76c956`.
- Resolved and downloaded all ten wheels for Linux x86_64 CPython 3.12; the
  optional `requirements-cloud.txt` pins versions and exact wheel hashes.
  Installed offline into a clean local venv using the wheel cache with
  `pip --require-hashes --only-binary=:all:`; `pip check` passed.
- Imported and constructed the exact installed class with no credentials,
  zero configured API retries, and verification enabled. Confirmed
  `get_activities(start=0, limit=20, activitytype=None, activitysubtype=None)`
  and `download_activity(str(aid), dl_fmt=client.ActivityDownloadFormat.ORIGINAL)`
  (ZIP bytes). No actual login or endpoint request was performed.
- Exact source `garminconnect/api/base.py`: `login(path)` returns
  `(None, None)` on completed login and populates positive numeric
  `profile_id` from authenticated `/userprofile-service/socialProfile`.
  Fresh authentication accepts `prompt_mfa`; token-only authentication with
  no email/password has no credential fallback.
- The wheel's `garminconnect/client/tokens.py` persists a single
  `garmin_tokens.json` with DI access/refresh token and client ID.
- Advisory GHSA-wjhr-76vg-2hvc concerning token permissions affected
  versions before 0.3.5; 0.3.22 is later. This is not a comprehensive
  vulnerability scan.

## Runtime contract

Use the dedicated cloud venv (not the native USB venv) and local private
state on a trusted local filesystem. This implementation uses Linux/POSIX
filesystem permissions and flock. A path through a symbolic link or an
untrusted writable ancestor is refused. Never point it at a Drive mount,
native backup, Git working tree, CI workspace, or shared folder.

Explicit enrollment uses `cloud_auth.enroll_interactive(token_dir)`, via
the separately integrated CLI. It requires a private local TTY on GORF.
Email, password and MFA input remain local; secret prompts suppress echo;
enter YES to confirm binding the authenticated account. No credentials
should be passed as arguments, environment variables, or sent in chat.
Enrollment creates a private token cache plus a pseudonymous SHA-256
binding to the authenticated numeric profile ID. Unattended runs use
`with cloud_auth.authenticated_client(token_dir) as client:`, with a
process lock held across all requests and token refreshes, and no
password or MFA fallback. Resumed tokens operate in a temporary private
candidate directory and may replace the permanent cache only after
account identity matches. Auth failure, rate limiting and transport
failure have separately classified sanitized errors. Upstream library
logging is suppressed while the session is open.

If token refresh fails, reauth must be explicit via
`enroll_interactive(token_dir, reauthenticate=True)`; it refuses a
different account and preserves the existing binding. Incomplete first
enrollment (binding created but token commit interrupted) requires manual
local recovery of that dedicated private store before retry. No automatic
rebind. A killed process may leave a private candidate directory; a local
operator must remove stale candidate directories only while the service
is stopped and no enrollment/run is active.

## Remaining release blockers

- Actual live account authentication/MFA and authenticated profile ID
  shape, noninteractive token restore, refresh persistence/revocation,
  rate-limit behavior, and endpoint-specific data coverage all need
  private GORF UAT. Do not treat import/constructor or mocked tests as
  evidence of account access.
- The wheel lock is target-specific; another Python/architecture needs a
  separately reviewed lock. No transitive-vulnerability audit or platform
  deployment has been performed here.
- CI must explicitly keep the native production path free of the
  optional client; no real data or tokens in CI.
