"""Upfront macOS permission checks and prompts for `voice-line enable`, `voice-line doctor`, and `voice-line setup`.

Triggers and verifies the TCC permissions voice-line actually uses on macOS so they are granted once up front
instead of popping dialogs or failing silently mid-call from a background launchd daemon:
  1. Automation -> Terminal.app (and iTerm2 when running): opening/focusing windows and sending Enter.
  2. Protected folders / watched folders / CLI stores (Desktop, Documents, watch_folders, ~/.claude, etc.).
  3. Accessibility (AXIsProcessTrusted): optional UI scripting readiness.
  4. tmux availability when orchestra.windows = "real".

Non-macOS platforms return [] cleanly (no-op).
"""
from __future__ import annotations

import ctypes
import dataclasses as dc
import os
import pathlib


@dc.dataclass
class PermCheck:
    status: str         # ok | warn | fail
    text: str


def ax_is_trusted(*, prompt: bool = False) -> bool | None:
    """Query macOS Accessibility trust via ApplicationServices (optionally triggering the native prompt).
    Returns True/False on macOS, or None if CoreServices/ApplicationServices cannot be probed."""
    try:
        app_svc = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        if not prompt:
            fn = app_svc.AXIsProcessTrusted
            fn.restype = ctypes.c_bool
            return bool(fn())
        cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFDictionaryCreate.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
        ]
        cf.CFDictionaryCreate.restype = ctypes.c_void_p
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        k_true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
        key_cb = ctypes.c_void_p.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")
        val_cb = ctypes.c_void_p.in_dll(cf, "kCFTypeDictionaryValueCallBacks")
        key = cf.CFStringCreateWithCString(None, b"AXTrustedCheckOptionPrompt", 0x08000100)  # UTF-8
        keys = (ctypes.c_void_p * 1)(key)
        vals = (ctypes.c_void_p * 1)(k_true)
        opts = cf.CFDictionaryCreate(None, keys, vals, 1, ctypes.byref(key_cb), ctypes.byref(val_cb))
        try:
            fn = app_svc.AXIsProcessTrustedWithOptions
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = ctypes.c_bool
            return bool(fn(opts))
        finally:
            if opts:
                cf.CFRelease(opts)
            if key:
                cf.CFRelease(key)
    except Exception:  # noqa: BLE001
        return None


def _probe_automation(machine, app: str) -> PermCheck:
    """Harmless read-only AppleScript probe: returns ok if granted, triggers macOS Automation consent once if unasked."""
    rc, out = machine.run(["osascript", "-e", f'tell application "{app}" to count of windows'], timeout=20)
    low = (out or "").lower()
    if rc == 0:
        return PermCheck("ok", f"macOS Automation ({app}) is allowed")
    if "-1743" in out or "not authorized" in low or "not allowed" in low:
        return PermCheck(
            "warn",
            f"macOS Automation ({app}) is denied: enable it in System Settings -> Privacy & Security -> Automation "
            f'(or run: open "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation")',
        )
    if "-1712" in out or "timeoutexpired" in low:
        return PermCheck(
            "warn",
            f"macOS Automation ({app}) timed out waiting for approval: click Allow on your Mac screen "
            f"(System Settings -> Privacy & Security -> Automation)",
        )
    detail = (out.strip().splitlines() or [f"exit {rc}"])[-1][:120]
    return PermCheck("warn", f"macOS Automation ({app}) check failed ({detail})")


def _probe_paths(cfg, machine) -> list[PermCheck]:
    """Read-check watched folders, protected parent folders (Desktop/Documents), and configured DBs."""
    home = pathlib.Path(machine.home)
    targets: list[tuple[str, pathlib.Path]] = []
    orch = getattr(cfg, "orchestra", None)
    if orch is not None and getattr(orch, "on", False):
        for raw in getattr(orch, "watch_folders", ()) or ():
            p = pathlib.Path(os.path.expanduser(str(raw)))
            targets.append((f"watched folder {raw}", p))
            # If the watched folder sits inside Desktop or Documents, probe the TCC root too
            for root_name in ("Desktop", "Documents", "Downloads"):
                root = home / root_name
                if str(p).startswith(str(root)) and root.exists():
                    targets.append((f"macOS {root_name} folder", root))
        db = getattr(orch, "openclaw_db", "") or ""
        if db:
            targets.append(("OpenClaw DB", pathlib.Path(os.path.expanduser(str(db)))))
        clis = set(getattr(orch, "clis", ()) or ())
        if "claude" in clis:
            targets.append(("Claude sessions folder", home / ".claude" / "projects"))
        if "codex" in clis:
            targets.append(("Codex sessions folder", home / ".codex" / "sessions"))

    seen: set[str] = set()
    checks: list[PermCheck] = []
    denied: list[str] = []
    checked_n = 0
    for label, p in targets:
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        try:
            if not p.exists():
                continue
            checked_n += 1
            if p.is_dir():
                os.listdir(p)
            else:
                with p.open("rb") as f:
                    f.read(1)
        except PermissionError:
            denied.append(f"{label} ({p})")
        except OSError:
            continue
    if denied:
        checks.append(PermCheck(
            "warn",
            "macOS folder access denied for " + ", ".join(denied)
            + ': allow in System Settings -> Privacy & Security -> Files and Folders (or Full Disk Access: '
              'open "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles")',
        ))
    elif checked_n > 0:
        checks.append(PermCheck("ok", f"macOS folder access verified ({checked_n} path{'s' if checked_n != 1 else ''})"))
    return checks


def check_macos(cfg, machine=None, *, prompt: bool = False) -> list[PermCheck]:
    """Check (and when prompt=True, trigger native consent dialogs for) macOS permissions needed by voice-line."""
    from .machine import Machine
    machine = machine or Machine()
    if getattr(getattr(machine, "platform", None), "service", None) is None or machine.platform.service.kind != "launchd":
        return []

    out: list[PermCheck] = []
    orch = getattr(cfg, "orchestra", None)
    wants_windows = bool(orch and getattr(orch, "on", False) and getattr(orch, "show_sessions", True))

    # 1. Automation -> Terminal.app (and iTerm2 only if already running)
    if wants_windows or prompt:
        out.append(_probe_automation(machine, "Terminal"))
        rc_iterm, _ = machine.run(["pgrep", "-x", "iTerm2"], timeout=5)
        if rc_iterm == 0:
            out.append(_probe_automation(machine, "iTerm2"))

    # 2. Protected folders / watched folders / CLI stores
    out.extend(_probe_paths(cfg, machine))

    # 3. Accessibility (read-only check; triggers native dialog only when prompt=True)
    ax = machine.accessibility_trusted(prompt=prompt)
    if ax is True:
        out.append(PermCheck("ok", "macOS Accessibility is allowed"))
    elif ax is False:
        out.append(PermCheck(
            "warn",
            "macOS Accessibility is not granted (needed only if UI keystrokes are used outside tmux/Terminal): "
            'System Settings -> Privacy & Security -> Accessibility '
            '(or run: open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")',
        ))

    # 4. tmux check when real interactive session windows are enabled
    if wants_windows and getattr(orch, "windows", "") == "real" and not machine.which("tmux"):
        out.append(PermCheck("warn", "tmux is not installed (orchestra.windows = real needs it): `brew install tmux`"))

    return out
