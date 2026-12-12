"""Small editable vocabulary hints file maintained by the voice line itself.

One plain-text file (default: vocab.txt beside voice-line.toml, i.e. ~/.config/voice-line/vocab.txt),
hot-reloaded automatically on mtime change with zero restart:

    # Comments start with #
    Sout Al Umma
    OpenClaw
    rizz
    speech detects, speech the text => speech-to-text
    open claw => OpenClaw

Three lean uses (zero extra models):
  1. Deterministic transcript cleanup (apply): rewrites explicit `heard => canonical` aliases and exact
     multi-word / hyphenated term casing/spacing right on the primary recogniser's output.
  2. Talker seed context (seed_text): shares the caller's custom terms with the talker so phonetic near-misses
     from speech recognition are understood immediately in context.
  3. Prompt biasing (prompt_text): supplies an `initial_prompt` string for prompt-capable recognisers (Whisper).
"""
from __future__ import annotations

import os
import pathlib
import re
import threading
import uuid

from . import config

HEADER = """# Voice-line vocabulary hints (hot-reloaded silently in the background; no restart needed).
# Add one term per line (English, jargon, Arabic names/terms, or Romanized Arabic), or explicit spoken-alias corrections with `=>`:
#   Sout Al Umma
#   Omdurman
#   Khartoum
#   صوت الأمة
#   Sota Lumba, Soto Luma => Sout Al Umma
#   Khatoum => Khartoum
#   Omdurma, Omberman => Omdurman
#   speech detects, speech the text => speech-to-text
"""

_ARABIC_DIACRITICS = re.compile(r"[\u0610-\u061a\u0640\u064b-\u065f\u0670\u06d6-\u06ed]")
_ARABIC_RANGE = re.compile(r"[\u0600-\u06ff]")


def _strip_arabic_marks(s: str) -> str:
    return _ARABIC_DIACRITICS.sub("", s)


def _alias_pattern(heard: str) -> re.Pattern:
    """Build a word-boundary regex for an alias, allowing optional Arabic diacritics/tatweel when matching Arabic text."""
    if _ARABIC_RANGE.search(heard):
        clean = _strip_arabic_marks(heard)
        # Allow optional tashkeel/tatweel between Arabic characters and normalize alef forms
        parts = []
        for ch in clean:
            if ch in "اأإآ":
                parts.append("[اأإآ][\u0640\u064b-\u065f\u0670]*")
            elif ch in "ةه":
                parts.append("[ةه][\u0640\u064b-\u065f\u0670]*")
            elif ch in "يى":
                parts.append("[يى][\u0640\u064b-\u065f\u0670]*")
            elif _ARABIC_RANGE.match(ch):
                parts.append(re.escape(ch) + "[\u0640\u064b-\u065f\u0670]*")
            elif ch.isspace():
                parts.append(r"\s+")
            else:
                parts.append(re.escape(ch))
        return re.compile(r"(?<!\w)" + "".join(parts) + r"(?!\w)", re.I)
    return re.compile(rf"(?<!\w){re.escape(heard)}(?!\w)", re.I)

_LOCK = threading.Lock()
_CACHE: dict[str, tuple[tuple[int, int] | None, "Vocab"]] = {}


def default_path(cfg=None) -> pathlib.Path:
    """Resolve the active vocab.txt path from configuration (empty -> vocab.txt beside the config file)."""
    cfg = cfg if cfg is not None else config.settings()
    raw = str(getattr(getattr(cfg, "hearing", None), "vocab_file", "") or "").strip()
    if raw:
        return pathlib.Path(raw).expanduser()
    src = getattr(cfg, "source", None)
    if src:
        return pathlib.Path(src).resolve().parent / "vocab.txt"
    return config.user_file().parent / "vocab.txt"


def _clean_phrase(s: str) -> str:
    return " ".join(str(s or "").strip().split())


def _parse_lines(text: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Parse vocab.txt -> (unique canonical terms in order, [(alias, canonical), ...])."""
    terms: list[str] = []
    seen_terms: set[str] = set()
    aliases: list[tuple[str, str]] = []
    seen_aliases: set[str] = set()

    def add_term(term: str):
        t = _clean_phrase(term)
        if not t:
            return
        if t.casefold() not in seen_terms:
            seen_terms.add(t.casefold())
            terms.append(t)
        # For hyphenated terms like "speech-to-text", also normalize exact spaced form ("speech to text")
        if "-" in t:
            spaced = _clean_phrase(t.replace("-", " "))
            if spaced and spaced.casefold() != t.casefold():
                add_alias(spaced, t)
        # For multi-word proper nouns like "Sout Al Umma", normalize exact casing on match;
        # for Arabic terms, normalize alef/taa-marbuta/diacritic variants to the canonical spelling.
        if (" " in t and any(ch.isupper() for ch in t)) or _ARABIC_RANGE.search(t):
            key = _strip_arabic_marks(t).casefold()
            if key not in seen_aliases:
                seen_aliases.add(key)
                aliases.append((t, t))

    def add_alias(heard: str, canonical: str):
        h, c = _clean_phrase(heard), _clean_phrase(canonical)
        if not h or not c or h.casefold() == c.casefold():
            return
        key = h.casefold()
        if key not in seen_aliases:
            seen_aliases.add(key)
            aliases.append((h, c))

    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if "=>" in line:
            lhs, rhs = line.split("=>", 1)
            canonical = _clean_phrase(rhs)
            if not canonical:
                continue
            add_term(canonical)
            for part in lhs.split(","):
                add_alias(part, canonical)
        else:
            add_term(line)
    # Longest alias first so multi-word phrases win before shorter sub-phrases
    aliases.sort(key=lambda pair: len(pair[0]), reverse=True)
    return terms, aliases


class Vocab:
    """Loaded snapshot of a vocab.txt file."""

    def __init__(self, path: pathlib.Path, terms: list[str], aliases: list[tuple[str, str]]):
        self.path = pathlib.Path(path)
        self.terms = list(terms)
        self.aliases = list(aliases)
        self._rules = [
            (_alias_pattern(heard), canonical)
            for heard, canonical in self.aliases
        ]

    @classmethod
    def from_text(cls, text: str, path: pathlib.Path | str = "vocab.txt") -> "Vocab":
        terms, aliases = _parse_lines(text)
        return cls(pathlib.Path(path), terms, aliases)

    def apply(self, text: str) -> str:
        """Apply explicit spoken-alias and multi-word casing/hyphenation fixes cleanly to a transcript."""
        if not text or not self._rules:
            return text
        out = text
        for pat, repl in self._rules:
            out = pat.sub(lambda _m, r=repl: r, out)
        return out

    def prompt_text(self, max_terms: int = 80) -> str:
        """Compact vocabulary hint string suitable for Whisper initial_prompt."""
        if not self.terms:
            return ""
        return "Vocabulary: " + ", ".join(self.terms[:max_terms]) + "."

    def seed_text(self, max_terms: int = 80) -> str:
        """Compact vocabulary section for the talker's system seed (empty when no terms)."""
        if not self.terms:
            return ""
        return (
            "## Caller vocabulary\n"
            "Custom names, projects, jargon, and Arabic terms/names the caller uses that speech recognition may mishear phonetically "
            "(use silently for comprehension; never read out, mention, or bring up this list or updates to it):\n"
            + ", ".join(self.terms[:max_terms])
        )


def load(path: pathlib.Path | str | None = None) -> Vocab:
    """Load vocab.txt with automatic mtime hot-reload (empty Vocab when file does not exist)."""
    p = pathlib.Path(path).expanduser() if path is not None else default_path()
    key = str(p)
    try:
        st = p.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None and cached[0] == sig:
            return cached[1]
    if sig is None:
        v = Vocab(p, [], [])
    else:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        v = Vocab.from_text(text, p)
    with _LOCK:
        _CACHE[key] = (sig, v)
    return v


def _write_atomic(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    with _LOCK:
        _CACHE.pop(str(path), None)


def ensure(path: pathlib.Path | str | None = None) -> pathlib.Path:
    """Create a starter vocab.txt with comments if it does not exist yet (never overwrites)."""
    p = pathlib.Path(path).expanduser() if path is not None else default_path()
    if not p.exists():
        _write_atomic(p, HEADER)
    return p


def add(term: str, aliases: list[str] | tuple[str, ...] = (), path: pathlib.Path | str | None = None) -> tuple[bool, str]:
    """Add a term (and optional spoken aliases) to vocab.txt. Returns (changed, summary)."""
    p = ensure(path)
    t = _clean_phrase(term)
    if not t:
        return False, "term cannot be empty"
    alias_list = [_clean_phrase(a) for a in (aliases or ()) if _clean_phrase(a) and _clean_phrase(a).casefold() != t.casefold()]
    existing = p.read_text(encoding="utf-8", errors="replace") if p.exists() else HEADER
    lines = existing.splitlines()
    # Check if an entry for this canonical term already exists
    target_idx = None
    existing_aliases: list[str] = []
    for i, raw in enumerate(lines):
        body = raw.split("#", 1)[0].strip()
        if not body:
            continue
        if "=>" in body:
            lhs, rhs = body.split("=>", 1)
            if _clean_phrase(rhs).casefold() == t.casefold():
                target_idx = i
                existing_aliases = [_clean_phrase(x) for x in lhs.split(",") if _clean_phrase(x)]
                break
        elif _clean_phrase(body).casefold() == t.casefold():
            target_idx = i
            break
    if target_idx is not None:
        merged = list(existing_aliases)
        seen = {a.casefold() for a in merged}
        added_new = False
        for a in alias_list:
            if a.casefold() not in seen:
                seen.add(a.casefold())
                merged.append(a)
                added_new = True
        if not added_new:
            return False, f"{t} is already in {p}"
        lines[target_idx] = (f"{', '.join(merged)} => {t}") if merged else t
    else:
        entry = (f"{', '.join(alias_list)} => {t}") if alias_list else t
        lines.append(entry)
    _write_atomic(p, "\n".join(lines).rstrip("\n") + "\n")
    desc = f"{t} (aliases: {', '.join(alias_list)})" if alias_list else t
    return True, f"added {desc} to {p}"


def remove(term: str, path: pathlib.Path | str | None = None) -> tuple[bool, str]:
    """Remove a term (or matching alias rule) from vocab.txt. Returns (changed, summary)."""
    p = pathlib.Path(path).expanduser() if path is not None else default_path()
    t = _clean_phrase(term)
    if not t:
        return False, "term cannot be empty"
    if not p.exists():
        return False, f"{p} does not exist"
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    kept, removed = [], False
    for raw in lines:
        body = raw.split("#", 1)[0].strip()
        if not body:
            kept.append(raw)
            continue
        if "=>" in body:
            lhs, rhs = body.split("=>", 1)
            if _clean_phrase(rhs).casefold() == t.casefold():
                removed = True
                continue
            parts = [_clean_phrase(x) for x in lhs.split(",") if _clean_phrase(x)]
            rem = [x for x in parts if x.casefold() != t.casefold()]
            if len(rem) != len(parts):
                removed = True
                if rem:
                    kept.append(f"{', '.join(rem)} => {_clean_phrase(rhs)}")
                else:
                    kept.append(_clean_phrase(rhs))
                continue
        elif _clean_phrase(body).casefold() == t.casefold():
            removed = True
            continue
        kept.append(raw)
    if not removed:
        return False, f"{t} was not found in {p}"
    _write_atomic(p, "\n".join(kept).rstrip("\n") + "\n")
    return True, f"removed {t} from {p}"


def apply_default(text: str) -> str:
    return load().apply(text)


def prompt_default() -> str:
    return load().prompt_text()


def seed_default() -> str:
    return load().seed_text()


def cli_main(cfg, action: str, term: str | None = None, aliases: list[str] | None = None, out=print) -> int:
    p = default_path(cfg)
    if action == "path":
        out(str(p))
        return 0
    if action == "list":
        v = load(p)
        if not v.terms:
            out(f"{p} (no terms yet — add with `voice-line vocab add \"Term\"` or edit the file)")
            return 0
        out(f"# {p} ({len(v.terms)} term{'s' if len(v.terms) != 1 else ''})")
        by_canon: dict[str, list[str]] = {}
        for h, c in v.aliases:
            if h.casefold() != c.casefold():
                by_canon.setdefault(c, []).append(h)
        for t in v.terms:
            al = by_canon.get(t)
            out(f"{', '.join(al)} => {t}" if al else t)
        return 0
    if action == "add":
        if not term:
            out("usage: voice-line vocab add TERM [--alias HEARD ...]")
            return 2
        _, msg = add(term, aliases or (), path=p)
        out(msg)
        return 0
    if action == "remove":
        if not term:
            out("usage: voice-line vocab remove TERM")
            return 2
        ok, msg = remove(term, path=p)
        out(msg)
        return 0 if ok else 1
    return 2
