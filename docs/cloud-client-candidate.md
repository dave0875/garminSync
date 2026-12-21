# Optional cloud client candidate

Candidate: garminconnect==0.3.22 (PyPI release 2026-12-06, Python >=3.12).
https://pypi.org/project/garminconnect/0.3.22/

Not installed or qualified yet. Keep native requirements and CI guard unchanged.
The 0.3 series uses garmin_tokens.json, not legacy garth tokens. Qualify exact wheel and transitive dependency hashes in a separate virtual environment before enabling the adapter. Local interactive bootstrap must never transmit credentials to CI or log exceptions. The token admission helper is only a preliminary local filesystem check; trusted parent directories, exclusive process locking, account binding, bootstrap and rate-limit behavior remain to be qualified. No production execution.
