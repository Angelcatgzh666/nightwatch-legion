# -*- coding: utf-8 -*-
"""CPU / GPU 实时功率读取。

CPU：Windows PDH 的 RAPL Energy Meter 计数器 \\Energy Meter(rapl_package0_pkg)\\Power（mW）；
GPU：NVIDIA NVML 的 nvmlDeviceGetPowerUsage（mW）。
每次调用都是进程内查询（约 0.3–1 ms），适合 UI 每秒刷新；
读不到（非 Windows / 无对应设备或计数器）时返回 None，不抛异常。
"""
from __future__ import annotations

import ctypes
import math
import os
import sys
import time
from ctypes import wintypes

PDH_FMT_DOUBLE = 0x00000200
PDH_CSTATUS_VALID_DATA = 0x00000000
PDH_CSTATUS_NEW_DATA = 0x00000001


class PDH_FMT_COUNTERVALUE(ctypes.Structure):
    _fields_ = [
        ("CStatus", wintypes.DWORD),
        ("doubleValue", ctypes.c_double),
    ]


def _format_power(watts: float | None, label: str) -> str:
    try:
        value = float(watts) if watts is not None else float("nan")
    except (TypeError, ValueError):
        value = float("nan")
    if not math.isfinite(value):
        return f"{label} -- W"
    return f"{label} {value:.1f} W"


def format_cpu_power(watts: float | None, short: bool = False) -> str:
    """格式化 CPU 功率文本；short=True 用于悬浮窗紧凑显示。"""
    return _format_power(watts, "CPU 功率" if short else "CPU 实时功率")


def format_gpu_power(watts: float | None, short: bool = False) -> str:
    """格式化 GPU 功率文本；short=True 用于悬浮窗紧凑显示。"""
    return _format_power(watts, "GPU 功率" if short else "GPU 实时功率")


class CpuPowerReader:
    """进程内复用的 PDH 查询句柄。"""

    COUNTER_PATH = r"\Energy Meter(rapl_package0_pkg)\Power"

    def __init__(self, counter_path: str | None = None):
        self.counter_path = counter_path or self.COUNTER_PATH
        self._pdh = None
        self._query = None
        self._counter = None
        self._primed = False
        if sys.platform == "win32":
            self._open()

    def _open(self) -> None:
        try:
            pdh = ctypes.WinDLL("pdh", use_last_error=True)
            pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(wintypes.HANDLE)]
            pdh.PdhOpenQueryW.restype = wintypes.DWORD
            pdh.PdhAddEnglishCounterW.argtypes = [
                wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
            ]
            pdh.PdhAddEnglishCounterW.restype = wintypes.DWORD
            pdh.PdhCollectQueryData.argtypes = [wintypes.HANDLE]
            pdh.PdhCollectQueryData.restype = wintypes.DWORD
            pdh.PdhGetFormattedCounterValue.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(PDH_FMT_COUNTERVALUE),
            ]
            pdh.PdhGetFormattedCounterValue.restype = wintypes.DWORD
            pdh.PdhCloseQuery.argtypes = [wintypes.HANDLE]
            pdh.PdhCloseQuery.restype = wintypes.DWORD

            hq = wintypes.HANDLE()
            if pdh.PdhOpenQueryW(None, None, ctypes.byref(hq)) != 0:
                return
            hc = wintypes.HANDLE()
            if pdh.PdhAddEnglishCounterW(hq, self.counter_path, 0, ctypes.byref(hc)) != 0:
                pdh.PdhCloseQuery(hq)
                return
            self._pdh = pdh
            self._query = hq
            self._counter = hc
        except Exception:
            self._pdh = None
            self._query = None
            self._counter = None

    def read_w(self) -> float | None:
        """返回 CPU 封装功率（W）；首次采样常返回无效值，自动补采一次。"""
        if self._pdh is None or self._query is None or self._counter is None:
            return None
        attempts = 1 if self._primed else 2
        for i in range(attempts):
            try:
                if self._pdh.PdhCollectQueryData(self._query) != 0:
                    continue
                value = PDH_FMT_COUNTERVALUE()
                counter_type = wintypes.DWORD(0)
                rc = self._pdh.PdhGetFormattedCounterValue(
                    self._counter, PDH_FMT_DOUBLE, ctypes.byref(counter_type), ctypes.byref(value)
                )
                if rc == 0 and value.CStatus in (PDH_CSTATUS_VALID_DATA, PDH_CSTATUS_NEW_DATA):
                    mw = float(value.doubleValue)
                    if math.isfinite(mw) and mw >= 0:
                        self._primed = True
                        return round(mw / 1000.0, 3)
                if i + 1 < attempts:
                    time.sleep(0.05)
            except Exception:
                return None
        return None

    def close(self) -> None:
        pdh, hq = self._pdh, self._query
        self._pdh = None
        self._query = None
        self._counter = None
        if pdh is not None and hq is not None:
            try:
                pdh.PdhCloseQuery(hq)
            except Exception:
                pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class GpuPowerReader:
    """进程内复用的 NVIDIA NVML 句柄；多卡时读取 index 0（本机 RTX 5060 Laptop）。"""

    NVML_VALUE_NOT_AVAILABLE = 0xFFFFFFFF

    def __init__(self, device_index: int = 0):
        self.device_index = int(device_index)
        self._nvml = None
        self._device = None
        self._inited = False
        self._available = False
        if sys.platform == "win32":
            self._open()

    def _open(self) -> None:
        try:
            dll_path = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll")
            try:
                nvml = ctypes.WinDLL(dll_path, use_last_error=True)
            except OSError:
                nvml = ctypes.WinDLL("nvml.dll", use_last_error=True)
            nvml.nvmlInit_v2.argtypes = []
            nvml.nvmlInit_v2.restype = ctypes.c_int
            nvml.nvmlShutdown.argtypes = []
            nvml.nvmlShutdown.restype = ctypes.c_int
            nvml.nvmlDeviceGetHandleByIndex_v2.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
            nvml.nvmlDeviceGetHandleByIndex_v2.restype = ctypes.c_int
            nvml.nvmlDeviceGetPowerUsage.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
            nvml.nvmlDeviceGetPowerUsage.restype = ctypes.c_int

            rc_init = nvml.nvmlInit_v2()
            if rc_init == 0:
                self._inited = True
            device = ctypes.c_void_p()
            rc = nvml.nvmlDeviceGetHandleByIndex_v2(self.device_index, ctypes.byref(device))
            if rc != 0 or not device.value:
                if self._inited:
                    try:
                        nvml.nvmlShutdown()
                    except Exception:
                        pass
                self._inited = False
                return
            self._nvml = nvml
            self._device = device
            self._available = True
        except Exception:
            self._nvml = None
            self._device = None
            self._inited = False
            self._available = False

    def read_w(self) -> float | None:
        """返回 GPU 功率（W）；NVML 不可用/不支持的设备返回 None。"""
        if not self._available or self._nvml is None or self._device is None:
            return None
        try:
            mw = ctypes.c_uint(0)
            rc = self._nvml.nvmlDeviceGetPowerUsage(self._device, ctypes.byref(mw))
            if rc != 0 or mw.value == self.NVML_VALUE_NOT_AVAILABLE:
                return None
            return round(float(mw.value) / 1000.0, 3)
        except Exception:
            return None

    def close(self) -> None:
        nvml, inited = self._nvml, self._inited
        self._nvml = None
        self._device = None
        self._inited = False
        self._available = False
        if nvml is not None and inited:
            try:
                nvml.nvmlShutdown()
            except Exception:
                pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass