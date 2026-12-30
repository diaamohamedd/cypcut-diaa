"""Talk to a running CypCut: send its documented "open file" message and read its message log.

"Open file" is the only command this module can send. It has no clicks, keys or machine commands.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import time
from pathlib import Path

MAILSLOT = r"\\.\mailslot\Friendess\CypCut"


def message(path: Path) -> bytes:
    # CypCut 6.3 keeps JSON escapes as they are, so names must be sent as real UTF-8, not \\uXXXX.
    return json.dumps({"OpenFile": {"FileName": str(path)}}, ensure_ascii=False).encode("utf-8")


def opens(log: str, path: Path) -> int:
    """Count "Open Files:" log lines for this path; CypCut logs mailslot paths with double backslashes."""
    want = ("Open Files:" + str(path)).lower()
    return sum(line.replace("\\\\", "\\").lower().rstrip().endswith(want) for line in log.splitlines())


def _slot():
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = w.HANDLE
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    k.WriteFile.argtypes = [w.HANDLE, w.LPCVOID, w.DWORD, ctypes.POINTER(w.DWORD), w.LPVOID]
    k.CloseHandle.argtypes = [w.HANDLE]
    h = k.CreateFileW(MAILSLOT, 0x40000000, 1, None, 3, 0x80, None)   # write, share read, open existing
    if h == ctypes.c_void_p(-1).value:
        err = ctypes.get_last_error()
        if err in (2, 3):
            return k, None
        if err == 5:
            raise ValueError("Windows refused access: CypCut is probably running as administrator "
                             "while Claude is not. Start CypCut normally.")
        raise ctypes.WinError(err)
    return k, h


def is_running() -> bool:
    if os.name != "nt":
        return False
    k, h = _slot()
    if h:
        k.CloseHandle(h)
    return bool(h)


def _send(path: Path) -> bool:
    from ctypes import wintypes as w
    k, h = _slot()
    if not h:
        return False
    try:
        data, done = message(path), w.DWORD()
        if not k.WriteFile(h, data, len(data), ctypes.byref(done), None) or done.value != len(data):
            raise ctypes.WinError(ctypes.get_last_error())
        return True
    finally:
        k.CloseHandle(h)


def windows() -> tuple[str, str]:
    """Return (main window title, message log text); empty strings when not found."""
    if os.name != "nt":
        return "", ""
    from ctypes import wintypes as w
    u = ctypes.WinDLL("user32", use_last_error=True)
    proc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    u.EnumWindows.argtypes = [proc, w.LPARAM]
    u.EnumChildWindows.argtypes = [w.HWND, proc, w.LPARAM]
    u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    u.SendMessageTimeoutW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPVOID, w.UINT, w.UINT,
                                      ctypes.POINTER(ctypes.c_size_t)]

    def text(h):
        n = ctypes.c_size_t()
        if not u.SendMessageTimeoutW(h, 0x0E, 0, None, 2, 500, ctypes.byref(n)) or not n.value:
            return ""
        size = min(n.value, 1_000_000) + 1
        buf = ctypes.create_unicode_buffer(size)
        u.SendMessageTimeoutW(h, 0x0D, size, buf, 2, 1000, ctypes.byref(n))
        return buf.value

    def cls(h):
        buf = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(h, buf, 128)
        return buf.value

    result = ["", ""]

    @proc
    def child(h, _):
        if cls(h) == "TRichEdit":
            t = text(h)
            if re.search(r"^\(\d+/\d+ \d+:\d+:\d+\)", t, re.M):
                result[1] = t
                return False
        return True

    @proc
    def top(h, _):
        if not u.IsWindowVisible(h):
            return True
        t = text(h)
        if "CypCut Laser" in t or re.search(r"CypCut.*\d+\.\d+\.\d+", t):
            result[0] = result[0] or t
            u.EnumChildWindows(h, child, 0)
            return not result[1]
        return True

    u.IsWindowVisible.argtypes = [w.HWND]
    u.EnumWindows(top, 0)
    return result[0], result[1]


def last_opened(title: str, log: str) -> str:
    """Path of the drawing open in CypCut, from its log; empty when that is not certain."""
    lines = [line.split("Open Files:", 1)[1].strip() for line in log.splitlines() if "Open Files:" in line]
    if not lines:
        return ""
    path = lines[-1].replace("\\\\", "\\")
    shown = re.match(r"(.+\.(?:dxf|lxd|dwg|plt|ai|nc|g))\b.* - CypCut", title, re.I)
    if shown and shown[1].lower() != re.split(r"[\\/]", path)[-1].lower():
        return ""       # saved under another name, or another drawing was started since
    return path


def current_file() -> str:
    return last_opened(*windows())


def open_file(path: Path, exe: str, wait: float = 6.0) -> dict:
    if os.name != "nt":
        raise ValueError("CypCut can only be opened on Windows.")
    before = opens(windows()[1], path)
    if _send(path):
        how = "sent to the running CypCut"
    else:
        p = Path(exe)
        if not (p.is_absolute() and p.suffix.lower() == ".exe" and p.is_file()):
            raise ValueError("Set cypcut_exe_path in config.json to the full path of CypCut.exe.")
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([str(p), str(path)], cwd=str(p.parent), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        how, wait = "CypCut was started with the file", max(wait, 20.0)
    end, log = time.monotonic() + wait, ""
    while time.monotonic() < end:
        time.sleep(0.2)
        log = windows()[1]
        if opens(log, path) > before:
            time.sleep(0.4)
            return {"opened": True, "how": how, "cypcut_log": windows()[1].splitlines()[-12:]}
    return {"opened": "not confirmed", "how": how, "cypcut_log": log.splitlines()[-8:],
            "note": "CypCut may be showing a question (for example: save the current drawing?). "
                    "Ask the user to look at CypCut."}
