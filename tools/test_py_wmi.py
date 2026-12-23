# -*- coding: utf-8 -*-
"""Elevated feasibility test: pywin32 WMI feature reads + EnergyDrv battery charge-mode read (read-only)."""
import ctypes
import sys
from ctypes import wintypes

out = []

def log(*a):
    s = " ".join(str(x) for x in a)
    out.append(s)
    print(s, flush=True)

# ---------- 1) WMI via pywin32 ----------
try:
    import win32com.client
    wmi = win32com.client.GetObject(r"winmgmts:\\.\root\WMI")
    log("wmi object ok")

    class Other:
        pass

    def get_feature(ids):
        for inst in wmi.ExecQuery("SELECT * FROM LENOVO_OTHER_METHOD"):
            res = inst.GetFeatureValue(ids)
            try:
                return res.Value
            except Exception:
                return res
    for name, i in [("SupportedPowerModes", 0x00070000), ("CPULongTerm", 0x01020000), ("CPUTempLimit", 0x01040000),
                    ("GPUConfigurableTGP", 0x02020000), ("CpuFan", 0x04030001), ("GpuFan", 0x04030002),
                    ("CpuTemp", 0x05040000), ("GpuTemp", 0x05050000)]:
        try:
            log("feature", name, "=", get_feature(i))
        except Exception as e:
            log("feature", name, "ERR", repr(e))

    for m in ("GetThermalMode", "GetPowerChargeMode", "GetSmartFanMode"):
        try:
            for inst in wmi.ExecQuery("SELECT * FROM LENOVO_GAMEZONE_DATA"):
                r = getattr(inst, m)()
                log("gz", m, "=", r, "Data=", getattr(r, "Data", None))
                break
        except Exception as e:
            log("gz", m, "ERR", repr(e))
except Exception as e:
    log("pywin32 WMI err:", repr(e))

# ---------- 2) EnergyDrv IOCTL read ----------
try:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k32.DeviceIoControl.restype = wintypes.BOOL
    h = k32.CreateFileW(r"\\.\EnergyDrv", 0xC0000000, 3, None, 3, 0x80, None)
    if h == wintypes.HANDLE(-1).value:
        log("EnergyDrv open failed err=", ctypes.get_last_error())
    else:
        log("EnergyDrv opened")
        inbuf = wintypes.DWORD(0xFF)
        outbuf = wintypes.DWORD(0)
        ret = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(h, 0x831020F8, ctypes.byref(inbuf), 4, ctypes.byref(outbuf), 4, ctypes.byref(ret), None)
        log("IOCTL 0x831020F8 ok=", bool(ok), "err=", ctypes.get_last_error(), "out=", hex(outbuf.value), "bytes=", ret.value)
        k32.CloseHandle(h)
except Exception as e:
    log("EnergyDrv err:", repr(e))