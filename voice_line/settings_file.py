"""The user's configuration file, edited in place (`voice-line setup`, `voice-line doctor --fix`): one setting at a time,
every comment and other line kept, the file backed up before the first change and kept private (0600).

    set_value(text, section, key, value) -> text        the TOML text with that one setting set
    SettingsFile(path).set(section, key, value)          -> True when it changed; .save() writes (after one backup)
    missing(values)  -> [(section, key)]                 settings that decide how the line works, not in the file
    unknown(values)  -> ["section.key" | "[section]"]    what the line does not know (config.load refuses those)
    add_missing(path) -> [(section, key)]                the missing ones written with their defaults (a backup first)

An older file lacks the settings added since it was written; those whose default is a choice the user should see (orchestra
on or off, the talker, the caller's name) are reported by `voice-line doctor` and added by setup or `doctor --fix`."""
from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import tomllib

from . import config

# Settings whose default decides how the line works: a file without them is told so (a line started on new code with an
# old file once ran with orchestra mode silently off).
DECISIVE = config.DECISIVE
_SECTION = re.compile(r"^\s*\[([A-Za-z0-9_.-]+)\]\s*(#.*)?$")


def toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k} = {toml_value(x)}" for k, x in v.items()) + "}"
    raise TypeError(f"no TOML form for {type(v).__name__}")


def _balanced(s):
    """The brackets of a value closed (strings and line comments skipped): a multi-line array ends on the line that
    balances them."""
    depth, quote, esc, in_comment = 0, None, False, False
    for c in s:
        if in_comment:
            if c == "\n":
                in_comment = False
            continue
        if quote:
            if esc:
                esc = False
            elif c == "\\" and quote == '"':
                esc = True
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "#":
            in_comment = True
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
    return depth <= 0


def set_value(text, section, key, value):
    lines = text.splitlines()
    line = f"{key} = {toml_value(value)}"
    current, start, end, found = None, None, None, None
    key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
    i = 0
    while i < len(lines):
        m = _SECTION.match(lines[i])
        if m:
            if current == section and end is None:
                end = i
            current = m.group(1)
            if current == section and start is None:
                start = i
        elif current == section and key_re.match(lines[i]) and found is None:
            j = i
            while not _balanced("\n".join([lines[i].split("=", 1)[1], *lines[i + 1:j + 1]])) and j + 1 < len(lines):
                j += 1
            found = (i, j)
            i = j
        i += 1
    if start is not None and end is None:
        end = len(lines)
    if found:
        lines[found[0]:found[1] + 1] = [line]
    elif start is not None:
        at = end
        while at > start + 1 and not lines[at - 1].strip():
            at -= 1
        lines.insert(at, line)
    else:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ([""] if lines else []) + [f"[{section}]", line]
    out = "\n".join(lines) + "\n"
    tomllib.loads(out)                  # (never write a file the line cannot read)
    return out


def _stamp():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def backup(path):
    """A copy beside the file (<name>.bak-<time>), private like it. -> its path."""
    path = pathlib.Path(path)
    dst = path.with_name(f"{path.name}.bak-{_stamp()}")
    n = 1
    while dst.exists():
        n += 1
        dst = path.with_name(f"{path.name}.bak-{_stamp()}-{n}")
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(path.read_bytes())
    return dst


def write_private(path, text):
    path = pathlib.Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


class SettingsFile:
    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.existed = self.path.exists()
        self.was_there = self.existed       # (a file this run created is never "backed up")
        self.text = self.path.read_text() if self.existed else config.example()
        self.changed = not self.existed
        self.backed_up = None

    def values(self):
        return tomllib.loads(self.text)

    def get(self, section, key, default=None):
        return self.values().get(section, {}).get(key, default)

    def has(self, section, key):
        return key in self.values().get(section, {})

    def set(self, section, key, value):
        if self.has(section, key) and self.get(section, key) == value:
            return False
        self.text = set_value(self.text, section, key, value)
        self.changed = True
        return True

    def save(self):
        """-> the backup made (None: no change, or a new file)."""
        if not self.changed:
            return None
        if self.was_there and self.backed_up is None:
            self.backed_up = backup(self.path)
        write_private(self.path, self.text)
        self.existed, self.changed = True, False
        return self.backed_up


def missing(values):
    return [(s, k) for s, k in DECISIVE if k not in (values.get(s) or {})]


def unknown(values):
    out = []
    old = {(s, k) for s, k in config.ALIASES}
    for s, keys in (values or {}).items():
        if s not in config.SECTIONS:
            out.append(f"[{s}]")
            continue
        for k in keys if isinstance(keys, dict) else ():
            if k not in config.SECTIONS[s] and (s, k) not in old:
                out.append(f"{s}.{k}")
    return out


def add_missing(path):
    f = SettingsFile(path)
    added = []
    for s, k in missing(f.values()):
        f.set(s, k, config.SECTIONS[s][k].default)
        added.append((s, k))
    f.save()
    return added
