"""Private token-store admission for the optional cloud client."""
import os
import stat
from pathlib import Path

def private_store(path, *, existing=True):
    root = Path(path).expanduser()
    if not root.is_absolute():
        raise ValueError("absolute token directory required")
    if not existing:
        root.mkdir(mode=0o700, exist_ok=True)
    for p, directory in [(root, True), (root / "garmin_tokens.json", False)]:
        if not directory and not existing and not p.exists() and not p.is_symlink():
            continue
        s = p.lstat()
        if s.st_uid != os.getuid() or s.st_mode & 0o077:
            raise PermissionError("token store must be owner-only")
        if not (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)):
            raise PermissionError("invalid token store type")
        if not directory and s.st_nlink != 1:
            raise PermissionError("linked token file")
    return root

def resume(factory, path):
    """No password or interactive fallback in unattended operation."""
    root = private_store(path)
    client = factory()
    client.login(str(root))
    private_store(root)
    return client
