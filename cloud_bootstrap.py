"""Interactive bootstrap; invoke only in a private local terminal."""
import getpass
import os
import sys
from cloud_auth import private_store

def bootstrap(factory, path, *, terminal, read_email, read_secret):
    if not terminal:
        raise RuntimeError("local interactive terminal required")
    root = private_store(path, existing=False)
    if (root / "garmin_tokens.json").exists():
        raise RuntimeError("existing tokens: use a new private directory")
    old = os.umask(0o077)
    try:
        client = factory(email=read_email("Garmin email: ").strip(),
                         password=read_secret("Garmin password: "),
                         prompt_mfa=lambda: read_secret("Garmin MFA code: ").strip())
        client.login(str(root))
        private_store(root)
    finally:
        os.umask(old)

def main():
    if len(sys.argv) != 2 or not sys.stdin.isatty() or not sys.stderr.isatty():
        return 2
    try:
        from importlib import import_module, metadata
        if metadata.version("garminconnect") != "0.3.22":
            raise RuntimeError("unqualified client version")
        factory = import_module("garminconnect").Garmin
        bootstrap(factory, sys.argv[1], terminal=True, read_email=input, read_secret=getpass.getpass)
    except Exception:
        print("Bootstrap failed; inspect private local setup.", file=sys.stderr)
        return 1
    print("Private token store created.")
    return 0

if __name__ == "__main__":
    sys.exit(main())
