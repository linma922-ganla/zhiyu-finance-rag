# -*- coding: utf-8 -*-
"""Where the Jin10 MCP token lives, and how to get it in and out safely.

Three sources are supported, in this order:

1. ``JIN10_MCP_TOKEN`` in the environment (highest priority: easy to override
   for one run, and what CI or a shell session would use).
2. ``%LOCALAPPDATA%\\ZhiyuRag\\Jin10\\token.bin`` — written by :func:`save_token`,
   encrypted with Windows DPAPI for the current user. Only this Windows account
   on this machine can decrypt it.
3. ``%LOCALAPPDATA%\\ZhiyuRag\\Jin10\\token.clixml`` — left behind by
   ``setup_jin10.ps1``. It is read once, then copied into ``token.bin`` so the
   PowerShell helper no longer has to run.

Nothing here logs, prints or returns a token except :func:`load_token` and
:func:`status`; the GUI shows :func:`mask` output only.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

STATE_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ZhiyuRag" / "Jin10"
TOKEN_BIN = STATE_DIR / "token.bin"
TOKEN_CLIXML = STATE_DIR / "token.clixml"

#: Length below which a pasted value is treated as a typo rather than a token.
MIN_TOKEN_LEN = 20


# ----------------------------------------------------------------------
# Windows DPAPI
# ----------------------------------------------------------------------
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


_CRYPTPROTECT_UI_FORBIDDEN = 0x1


def _load_api():
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    blob = ctypes.POINTER(_Blob)
    for fn in (crypt32.CryptProtectData, crypt32.CryptUnprotectData):
        fn.argtypes = [blob, ctypes.c_wchar_p, blob, ctypes.c_void_p,
                       ctypes.c_void_p, wintypes.DWORD, blob]
        fn.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return crypt32, kernel32


def _dpapi(data: bytes, *, encrypt: bool) -> bytes:
    if os.name != "nt":
        raise OSError("DPAPI 只在 Windows 上可用。")
    crypt32, kernel32 = _load_api()
    buffer = ctypes.create_string_buffer(data, max(1, len(data)))
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    target = _Blob()
    call = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    ok = call(ctypes.byref(source), None, None, None, None,
              _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(target))
    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI 调用失败。")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


# ----------------------------------------------------------------------
# Public helpers
# ----------------------------------------------------------------------
def mask(token: str) -> str:
    """``sk-ySk…8Yk`` — enough to tell two tokens apart, not enough to use one."""
    token = (token or "").strip()
    if not token:
        return "未配置"
    if len(token) <= 12:
        return token[:2] + "…" + token[-2:]
    return f"{token[:6]}…{token[-4:]}"


def looks_valid(token: str) -> bool:
    """Reject empty strings and pasted prose before spending a request on them."""
    token = (token or "").strip()
    return (len(token) >= MIN_TOKEN_LEN
            and not any(ch.isspace() for ch in token)
            and token.isascii())


def save_token(token: str) -> Path:
    """Store the token for the current Windows user and return the file path."""
    token = (token or "").strip()
    if not token:
        raise ValueError("Token 不能为空。")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    payload = token.encode("utf-8")
    blob = _dpapi(payload, encrypt=True) if os.name == "nt" else payload
    temporary = TOKEN_BIN.with_name(TOKEN_BIN.name + ".tmp")
    temporary.write_bytes(blob)
    os.replace(temporary, TOKEN_BIN)
    if os.name != "nt":
        try:
            TOKEN_BIN.chmod(0o600)
        except OSError:
            pass
    return TOKEN_BIN


def clear_token() -> bool:
    """Forget the stored token. Returns True when a file was removed."""
    removed = False
    for path in (TOKEN_BIN,):
        try:
            path.unlink()
            removed = True
        except FileNotFoundError:
            pass
    return removed


def _read_bin() -> str:
    if not TOKEN_BIN.is_file():
        return ""
    blob = TOKEN_BIN.read_bytes()
    if not blob:
        return ""
    try:
        raw = _dpapi(blob, encrypt=False) if os.name == "nt" else blob
    except OSError:
        return ""
    return raw.decode("utf-8", "replace").strip()


def _read_clixml() -> str:
    """Ask PowerShell to unwrap the SecureString that setup_jin10.ps1 saved."""
    if not TOKEN_CLIXML.is_file() or os.name != "nt":
        return ""
    script = (
        "$s = Import-Clixml -LiteralPath $env:ZHIYU_CLIXML;"
        "$p = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s);"
        "try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($p) }"
        "finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($p) }"
    )
    environment = dict(os.environ, ZHIYU_CLIXML=str(TOKEN_CLIXML))
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=30, env=environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if done.returncode != 0:
        return ""
    return done.stdout.replace("\ufeff", "").strip()


def load_token() -> str:
    """Return the token from the first source that has one; empty string if none."""
    from_env = (os.environ.get("JIN10_MCP_TOKEN") or "").strip()
    if from_env:
        return from_env

    token = _read_bin()
    if token:
        return token

    # Migrate the PowerShell copy once so later reads never shell out.
    token = _read_clixml()
    if token:
        try:
            save_token(token)
        except (OSError, ValueError):
            pass
    return token


def has_token() -> bool:
    return bool(load_token())


def status() -> dict:
    """Everything the GUI needs to render the credential row, minus the secret."""
    from_env = (os.environ.get("JIN10_MCP_TOKEN") or "").strip()
    token = load_token()
    if from_env:
        source = "环境变量 JIN10_MCP_TOKEN"
    elif TOKEN_BIN.is_file() and _read_bin():
        source = str(TOKEN_BIN)
    elif token:
        source = str(TOKEN_CLIXML)
    else:
        source = "未配置"
    return {
        "configured": bool(token),
        "source": source,
        "masked": mask(token),
        "valid": looks_valid(token),
        "path": TOKEN_BIN,
    }


if __name__ == "__main__":  # pragma: no cover - manual check
    info = status()
    print(f"configured: {info['configured']}")
    print(f"source    : {info['source']}")
    print(f"token     : {info['masked']}")
    print(f"valid     : {info['valid']}")
    print(f"python    : {sys.version.split()[0]}")
