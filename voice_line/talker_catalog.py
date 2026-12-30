"""Live catalog of talker providers (Claude Code, Codex, Antigravity) and their selectable models.

Used by the call-page dropdown (`GET /api/talker`, `hello.talker`) so the caller can switch between
Claude Code, Codex, and Antigravity and pick any model offered by each CLI.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import re
import shutil
import subprocess
import threading
import time

from . import system

PROVIDER_ORDER = ("claude", "codex", "agy")
PROVIDER_LABELS = {
    "claude": "Claude Code",
    "codex": "Codex",
    "agy": "Antigravity",
}
WORKER_ORDER = ("claude", "codex", "agy", "opencode", "gemini")
WORKER_LABELS = {
    "claude": "Claude Code",
    "codex": "Codex",
    "agy": "Antigravity",
    "opencode": "OpenCode",
    "gemini": "Gemini CLI",
}
WORKER_EFFORTS = {
    "claude": ("low", "medium", "high", "xhigh", "max"),
    "codex": ("minimal", "low", "medium", "high", "xhigh"),
    "agy": ("low", "medium", "high", "xhigh", "max"),
    "opencode": ("minimal", "low", "medium", "high", "max"),
    "gemini": (),
}

DEFAULT_MODELS = {
    "claude": [
        {"id": "sonnet", "label": "Sonnet"},
        {"id": "opus", "label": "Opus"},
        {"id": "haiku", "label": "Haiku"},
        {"id": "fable", "label": "Fable"},
    ],
    "codex": [
        {"id": "gpt-6.2-sol", "label": "GPT-6.2-Sol"},
        {"id": "gpt-6.3-astra", "label": "GPT-6.3-Astra"},
        {"id": "gpt-6.2-astra", "label": "GPT-6.2-Astra"},
        {"id": "gpt-6.1-sol", "label": "GPT-6.1-Sol"},
        {"id": "gpt-6-sol", "label": "GPT-6-Sol"},
    ],
    "agy": [
        {"id": "gemini-4-neon-medium", "label": "Gemini Neon (Medium)"},
        {"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"},
        {"id": "gemini-4-neon-xhigh", "label": "Gemini Neon (XHigh)"},
        {"id": "gemini-4-neon-low", "label": "Gemini Neon (Low)"},
        {"id": "gemini-4-carbon-medium", "label": "Gemini Carbon (Medium)"},
        {"id": "gemini-4-carbon-high", "label": "Gemini Carbon (High)"},
        {"id": "gemini-4-hydrogen-medium", "label": "Gemini Hydrogen (Medium)"},
        {"id": "gemini-4-hydrogen-low", "label": "Gemini Hydrogen (Low)"},
        {"id": "gemini-helium-medium", "label": "Gemini Helium (Medium)"},
    ],
    "opencode": [],
    "gemini": [],
}

PREFERRED_DEFAULT = {
    "claude": ("sonnet", "haiku", "opus", "fable"),
    "codex": ("gpt-6.2-sol", "gpt-6.1-sol", "gpt-6-sol", "gpt-6.3-astra", "gpt-5.4-mini"),
    "agy": ("gemini-4-neon-medium", "gemini-4-carbon-medium", "gemini-4-hydrogen-medium",
            "gemini-helium-medium", "gemini-4-neon-low", "gemini-4-neon-high"),
}

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_AGY_MODEL = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._:/-]{1,80})(?:\t+|\s{2,})(.+?)\s*$")
TTL_S = 300.0


def parse_agy_models(text):
    """Parse `agy models` stdout into `[{'id': slug, 'label': display_name}, ...]`."""
    out, seen = [], set()
    for raw in str(text or "").splitlines():
        clean = _ANSI.sub("", raw).rsplit("\r", 1)[-1].strip()
        if not clean:
            continue
        m = _AGY_MODEL.match(clean)
        if not m:
            continue
        slug, label = m.group(1).strip(), m.group(2).strip()
        if not slug or slug in seen or slug.lower() in ("id", "model", "slug"):
            continue
        seen.add(slug)
        out.append({"id": slug, "label": label or slug})
    return out


def parse_codex_models(text):
    """Parse `codex debug models` JSON stdout into `[{'id': slug, 'label': display_name}, ...]`."""
    raw = str(text or "").strip()
    if not raw:
        return []
    start = raw.find("{")
    if start < 0:
        return []
    try:
        data = json.loads(raw[start:])
    except ValueError:
        return []
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return []
    out, seen = [], set()
    for item in models:
        if not isinstance(item, dict):
            continue
        if item.get("visibility") == "hide":
            continue
        slug = str(item.get("slug") or "").strip()
        if not slug or slug in seen:
            continue
        seen.add(slug)
        label = str(item.get("display_name") or slug).strip()
        out.append({"id": slug, "label": label})
    return out


def parse_line_models(text):
    """Parse line-oriented CLI model output (e.g. `opencode models`, `gemini --list-models`) into model entries."""
    out, seen = [], set()
    for raw in str(text or "").splitlines():
        clean = _ANSI.sub("", raw).rsplit("\r", 1)[-1].strip()
        if not clean or clean.startswith(("#", "-", "=")) or " " in clean:
            continue
        if clean.lower() in ("id", "model", "models", "slug"):
            continue
        if clean not in seen:
            seen.add(clean)
            out.append({"id": clean, "label": clean})
    return out


def _run_probe(argv, timeout=12.0):
    try:
        r = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _pick_default(provider, models):
    ids = {m["id"] for m in models}
    for cand in PREFERRED_DEFAULT.get(provider, ()):
        if cand in ids:
            return cand
    return models[0]["id"] if models else ""


def _ensure_model(models, model_id):
    if not model_id:
        return models
    if any(m["id"] == model_id for m in models):
        return models
    return [{"id": model_id, "label": model_id}] + list(models)


class TalkerCatalog:
    """Cached live model catalog for the talker dropdown (non-blocking reads, background refresh)."""

    def __init__(self, *, which=None, run=_run_probe, ttl_s=TTL_S):
        self._which = which or (lambda name: shutil.which(system.HERE.which(name)))
        self._run = run
        self._ttl_s = ttl_s
        self._lock = threading.Lock()
        self._at = 0.0
        self._models = {c: list(DEFAULT_MODELS.get(c, ())) for c in WORKER_ORDER}
        self._installed = {p: bool(self._which(p)) for p in PROVIDER_ORDER}
        self._worker_installed = {c: bool(self._which(c)) for c in WORKER_ORDER}

    def installed(self, provider):
        with self._lock:
            if provider in self._installed:
                return self._installed[provider]
        return bool(self._which(provider))

    def worker_installed(self, cli):
        with self._lock:
            if cli in self._worker_installed:
                return self._worker_installed[cli]
        return bool(self._which(cli))

    def default_worker_cli(self, allowed=WORKER_ORDER):
        allowed_set = tuple(allowed or WORKER_ORDER)
        order = [c for c in WORKER_ORDER if c in allowed_set] + [c for c in allowed_set if c not in WORKER_ORDER]
        with self._lock:
            inst = dict(self._worker_installed)
        for c in order:
            if inst.get(c, bool(self._which(c))):
                return c
        return order[0] if order else ""

    def refresh(self, force=False):
        """Probe installed CLIs for their live model lists (runs codex + agy probes in parallel)."""
        now = time.monotonic()
        with self._lock:
            if not force and self._at and now - self._at < self._ttl_s:
                return False
        inst = {p: self._which(p) for p in PROVIDER_ORDER}
        worker_inst = {c: (inst[c] if c in inst else self._which(c)) for c in WORKER_ORDER}
        found = {c: list(DEFAULT_MODELS.get(c, ())) for c in WORKER_ORDER}

        def probe(prov):
            exe = worker_inst.get(prov)
            if not exe:
                return prov, None
            if prov == "agy":
                got = parse_agy_models(self._run([exe, "models"]))
                return prov, got or None
            if prov == "codex":
                got = parse_codex_models(self._run([exe, "debug", "models"]))
                return prov, got or None
            if prov == "opencode":
                got = parse_line_models(self._run([exe, "models"]))
                return prov, got or None
            if prov == "gemini":
                got = parse_line_models(self._run([exe, "--list-models"]))
                return prov, got or None
            return prov, None

        with ThreadPoolExecutor(max_workers=4) as ex:
            for prov, got in ex.map(probe, ("codex", "agy", "opencode", "gemini")):
                if got:
                    found[prov] = got

        changed = False
        with self._lock:
            inst_bool = {p: bool(inst[p]) for p in PROVIDER_ORDER}
            worker_bool = {c: bool(worker_inst[c]) for c in WORKER_ORDER}
            if found != self._models or inst_bool != self._installed or worker_bool != self._worker_installed:
                changed = True
            self._models = found
            self._installed = inst_bool
            self._worker_installed = worker_bool
            self._at = time.monotonic()
        return changed

    def worker_snapshot(self, active_cli="", allowed=WORKER_ORDER, *, active_model="", active_effort="", selectable=True):
        """Return JSON-serializable catalog payload for the default task/worker CLI, model, and effort picker."""
        allowed_set = tuple(allowed or WORKER_ORDER)
        order = [c for c in WORKER_ORDER if c in allowed_set] + [c for c in allowed_set if c not in WORKER_ORDER]
        with self._lock:
            models_map = {c: list(v) for c, v in self._models.items()}
            inst_map = dict(self._worker_installed)
        active_model = str(active_model or "").strip()
        active_effort = str(active_effort or "").strip().lower()
        clis = []
        for c in order:
            inst = inst_map.get(c)
            if inst is None:
                inst = bool(self._which(c))
            mlist = list(models_map.get(c, DEFAULT_MODELS.get(c, ())))
            if c == active_cli and active_model:
                mlist = _ensure_model(mlist, active_model)
            clis.append({
                "id": c,
                "label": WORKER_LABELS.get(c, c),
                "installed": bool(inst),
                "efforts": list(WORKER_EFFORTS.get(c, ())),
                "models": mlist,
            })
        model_label = active_model
        if active_model:
            for c in clis:
                if c["id"] == active_cli:
                    for m in c["models"]:
                        if m["id"] == active_model:
                            model_label = m["label"]
                            break
        return {
            "cli": active_cli,
            "cli_label": WORKER_LABELS.get(active_cli, active_cli),
            "model": active_model,
            "model_label": model_label,
            "effort": active_effort,
            "selectable": bool(selectable),
            "clis": clis,
        }

    def snapshot(self, active_provider="", active_model="", *, selectable=True):
        """Return JSON-serializable catalog payload for `hello.talker` / `GET /api/talker`."""
        with self._lock:
            models_map = {p: list(v) for p, v in self._models.items()}
            inst_map = dict(self._installed)
        providers = []
        for p in PROVIDER_ORDER:
            mlist = models_map.get(p, list(DEFAULT_MODELS[p]))
            if p == active_provider and active_model:
                mlist = _ensure_model(mlist, active_model)
            providers.append({
                "id": p,
                "label": PROVIDER_LABELS[p],
                "installed": bool(inst_map.get(p)),
                "default_model": _pick_default(p, mlist),
                "models": mlist,
            })
        active_label = active_model
        for p in providers:
            if p["id"] == active_provider:
                for m in p["models"]:
                    if m["id"] == active_model:
                        active_label = m["label"]
                        break
        return {
            "provider": active_provider,
            "provider_label": PROVIDER_LABELS.get(active_provider, active_provider),
            "model": active_model,
            "model_label": active_label,
            "selectable": bool(selectable),
            "providers": providers,
        }

    def default_model(self, provider):
        with self._lock:
            mlist = list(self._models.get(provider, DEFAULT_MODELS.get(provider, ())))
        return _pick_default(provider, mlist)
