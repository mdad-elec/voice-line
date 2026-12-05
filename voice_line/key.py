"""The page key: made URL-safe, and accepted as the page sends it.

A key is 32 random bytes in URL-safe base64 (letters, digits, - and _), so it goes into an address as it is. Keys
made earlier with plain base64 may hold +, / or =: pasted raw into an address, a + reads as a space; pasted
URL-encoded and then encoded again by the page, it arrives still encoded. `matches` accepts the key in each of
those forms, compared in constant time."""
from __future__ import annotations

import hmac
import os
import pathlib
import secrets
import sys
from urllib.parse import unquote


def new():
    return secrets.token_urlsafe(32)


def matches(given, key):
    """True when `given` (the k= value as the server decoded it) is the key, raw or URL-encoded."""
    if not key or not given:
        return False
    forms = {given, unquote(given), given.replace(" ", "+"), unquote(given).replace(" ", "+")}
    ok = False
    for f in forms:
        ok |= hmac.compare_digest(f.encode(), key.encode())
    return ok


def make(path, force=False):
    """Write a new key to `path` (mode 0600, its folder 0700). Refuses to replace a key unless `force`. -> exit status."""
    path = pathlib.Path(path)
    if path.exists() and not force:
        print(f"{path} exists; keep it, or replace it with --force (every open page then needs the new key)", file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(new() + "\n")
    os.replace(tmp, path)
    print(f"a new page key is in {path}")
    return 0
