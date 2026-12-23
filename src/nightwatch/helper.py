# -*- coding: utf-8 -*-
"""Bridge to nw_helper.exe (the C# WMI / EnergyDrv helper compiled from src/nw_helper.cs)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
HELPER_EXE = APP_ROOT / "bin" / "nw_helper.exe"

_CREATE_NO_WINDOW = 0x08000000


class HelperError(RuntimeError):
    pass


def _run(*args, timeout: float = 20.0) -> dict:
    if not HELPER_EXE.exists():
        raise HelperError(f"helper missing: {HELPER_EXE}")
    try:
        r = subprocess.run(
            [str(HELPER_EXE), *[str(a) for a in args]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as e:
        raise HelperError(f"helper timeout: {args[0]}") from e
    lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
    if not lines:
        raise HelperError(f"helper no output: {args[0]} rc={r.returncode} err={r.stderr!r}")
    out = json.loads(lines[-1])
    if not out.get("ok"):
        raise HelperError(f"helper error ({args[0]}): {out.get('error') or out}")
    return out


def snapshot(timeout: float = 20.0) -> dict:
    """Read temps, fan RPM, power limits, thermal mode, battery charge mode (heavy: ~20 WMI calls)."""
    return _run("snapshot", timeout=timeout)


def thermals(timeout: float = 10.0) -> dict:
    """Lightweight live read: only cpuTemp / gpuTemp / cpuFan / gpuFan (4 WMI calls).
    Used by the governor loop and live UI refresh so a busy CPU doesn't make the full snapshot time out."""
    return _run("thermals", timeout=timeout)


def smartfan_read() -> int:
    """Single Gz call: current Lenovo thermal mode (1 安静 / 2 平衡 / 3 性能)."""
    return int(_run("gz", "GetSmartFanMode")["data"])


def get_feature(hex_id: str) -> int:
    return int(_run("get", hex_id)["value"])


def set_feature(hex_id: str, value: int) -> int:
    return int(_run("set", hex_id, int(value))["value"])


def smartfan(mode: int) -> int:
    return int(_run("smartfan", int(mode))["smartFanMode"])


def gz(method: str) -> int:
    return int(_run("gz", method)["data"])


def fan_table() -> list[dict]:
    """Read-only: list firmware fan tables (diagnostics only — writing fan curves was abandoned)."""
    return list(_run("fantable")["tables"])


def batt_read() -> dict:
    """{'state': 'normal'|'rapid'|'conservation'|'unknown', 'raw': '0x...', 'code': int}"""
    return _run("battread")


def batt_mode(mode: str) -> dict:
    """Set battery charge mode: normal | conservation | rapid."""
    return _run("battmode", mode)


def caps() -> dict:
    return _run("caps")


def is_admin() -> bool:
    try:
        return bool(_run("diag").get("isAdmin"))
    except Exception:
        return False