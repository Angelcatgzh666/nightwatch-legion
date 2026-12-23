# -*- coding: utf-8 -*-
"""Windows 电源计划：处理器最大频率（PROCFREQMAX）、睿频模式（PERFBOOSTMODE）与最大核心数（CPMAXCORES）。

守夜人用它做「降功耗」之外的二级刹车：
- 给档位配 cpu_max_freq_mhz 后，进入档位时把 CPU 最高频率压到该值并关闭睿频；
- 给档位配 cpu_max_cores_pct 后，进入档位时通过处理器核心停驻把可用核心压到该百分比
  （本机 18 核实测下限约 50%，即 9 核停驻 / 9 核可用）。
退出档位 / 换到不限制档位 / 异常重启时恢复原值。改动只落在当前活动电源方案，原值先存
state.json，保证任何情况下都能还原；旧版 state.json 缺核心字段时还原会自动跳过核心部分。
"""
from __future__ import annotations

import re
import subprocess

SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"
PROCFREQMAX = "75b0ae3f-bce0-45a7-8c89-c9611c25e100"   # 处理器最大频率（MHz，0=不限制）
PERFBOOSTMODE = "be337238-0d82-4146-a960-4f3749d470c7"  # 处理器性能提升模式（0=关闭睿频）
CPMAXCORES = "ea062031-0e34-4ff1-9b6d-eb1059334028"   # 处理器性能核心放置最大核心数量（%）
CPMAXCORES1 = "ea062031-0e34-4ff1-9b6d-eb1059334029"  # 处理器性能核心放置最大核心数量（类 1，%）

BOOST_DISABLED = 0
BOOST_DEFAULT = 2
DEFAULT_CORE_PCT = 100
CORE_FIELDS = ("cores_ac", "cores_dc", "cores1_ac", "cores1_dc")

_CREATE_NO_WINDOW = 0x08000000
_GUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_HEX_RE = re.compile(r"0x([0-9a-fA-F]+)")


class CpuFreqError(RuntimeError):
    pass


# ---------------------------------------------------------------------- pure parsers (unit-testable)

def parse_active_scheme(text: str) -> str | None:
    """从 powercfg /getactivescheme 输出里取方案 GUID。"""
    m = _GUID_RE.search(text or "")
    return m.group(0).lower() if m else None


def parse_indexes(text: str) -> dict:
    """从 powercfg /query /qh 输出里解析 AC / DC 当前设置索引（十六进制）。

    中英文系统都能识别：交流/直流 或 AC/DC 关键字所在行里的 0x 值。
    """
    ac = dc = None
    for line in (text or "").splitlines():
        m = _HEX_RE.search(line)
        if not m:
            continue
        val = int(m.group(1), 16)
        if ac is None and ("交流" in line or re.search(r"\bAC\b", line, re.IGNORECASE)):
            ac = val
        elif dc is None and ("直流" in line or re.search(r"\bDC\b", line, re.IGNORECASE)):
            dc = val
    return {"ac": ac, "dc": dc}


# ---------------------------------------------------------------------- powercfg wrapper

def _run(args: list[str], timeout: float = 15.0) -> str:
    try:
        r = subprocess.run(["powercfg", *args], capture_output=True, timeout=timeout,
                           creationflags=_CREATE_NO_WINDOW)
    except FileNotFoundError as e:
        raise CpuFreqError("找不到 powercfg.exe") from e
    except subprocess.TimeoutExpired as e:
        raise CpuFreqError(f"powercfg 超时：{args[:2]}") from e
    out = (r.stdout or b"").decode("mbcs", errors="replace")
    err = (r.stderr or b"").decode("mbcs", errors="replace")
    if r.returncode != 0:
        raise CpuFreqError(f"powercfg 失败 rc={r.returncode}（{' '.join(args[:3])}）：{err.strip()}")
    return out


def active_scheme() -> str:
    s = parse_active_scheme(_run(["/getactivescheme"]))
    if not s:
        raise CpuFreqError("无法读取当前电源方案 GUID")
    return s


def query_indexes(scheme: str, setting_guid: str) -> dict:
    text = _run(["/qh", scheme, SUB_PROCESSOR, setting_guid])
    got = parse_indexes(text)
    if got["ac"] is None or got["dc"] is None:
        raise CpuFreqError(f"无法解析电源设置 {setting_guid} 当前值")
    return got


def _read_cores(scheme: str) -> dict:
    c = query_indexes(scheme, CPMAXCORES)
    c1 = query_indexes(scheme, CPMAXCORES1)
    return {"cores_ac": c["ac"], "cores_dc": c["dc"],
            "cores1_ac": c1["ac"], "cores1_dc": c1["dc"]}


def read(scheme: str | None = None) -> dict:
    """读取指定（默认当前活动）电源方案的 最大频率 + 睿频模式 + 最大核心数 原值。"""
    sch = (scheme or active_scheme()).lower()
    freq = query_indexes(sch, PROCFREQMAX)
    boost = query_indexes(sch, PERFBOOSTMODE)
    try:
        cores = _read_cores(sch)
    except CpuFreqError:
        # 某些机型没有核心停驻设置：不能因此拖垮频率/睿频主功能
        cores = {k: None for k in CORE_FIELDS}
    return {"scheme": sch, "freq_ac": freq["ac"], "freq_dc": freq["dc"],
            "boost_ac": boost["ac"], "boost_dc": boost["dc"], **cores}


def _set_values(scheme: str, freq_ac: int, freq_dc: int, boost_ac: int, boost_dc: int) -> None:
    _run(["/setacvalueindex", scheme, SUB_PROCESSOR, PROCFREQMAX, str(int(freq_ac))])
    _run(["/setdcvalueindex", scheme, SUB_PROCESSOR, PROCFREQMAX, str(int(freq_dc))])
    _run(["/setacvalueindex", scheme, SUB_PROCESSOR, PERFBOOSTMODE, str(int(boost_ac))])
    _run(["/setdcvalueindex", scheme, SUB_PROCESSOR, PERFBOOSTMODE, str(int(boost_dc))])


def _set_cores(scheme: str, cores_ac: int, cores_dc: int, cores1_ac: int, cores1_dc: int) -> None:
    _run(["/setacvalueindex", scheme, SUB_PROCESSOR, CPMAXCORES, str(int(cores_ac))])
    _run(["/setdcvalueindex", scheme, SUB_PROCESSOR, CPMAXCORES, str(int(cores_dc))])
    _run(["/setacvalueindex", scheme, SUB_PROCESSOR, CPMAXCORES1, str(int(cores1_ac))])
    _run(["/setdcvalueindex", scheme, SUB_PROCESSOR, CPMAXCORES1, str(int(cores1_dc))])


def _reactivate(scheme: str) -> None:
    """只有该方案仍是活动方案时才重新 setactive，避免改动用户当前方案。"""
    try:
        if active_scheme() == scheme:
            _run(["/setactive", scheme])
    except CpuFreqError:
        pass


def apply_cap(scheme: str, mhz: int) -> dict:
    """把指定电源方案的 CPU 最高频率压到 mhz，并关闭睿频；返回回读值。"""
    mhz = int(mhz)
    _set_values(scheme, mhz, mhz, BOOST_DISABLED, BOOST_DISABLED)
    _run(["/setactive", scheme])
    return read(scheme)


def apply_core_cap(scheme: str, pct: int) -> dict:
    """把指定电源方案的最大核心数压到 pct（%），返回回读值。"""
    pct = int(pct)
    _set_cores(scheme, pct, pct, pct, pct)
    _run(["/setactive", scheme])
    return read(scheme)


def restore_freq_only(orig: dict) -> dict:
    """仅恢复频率/睿频原值（不碰核心停驻设置）。"""
    sch = str(orig["scheme"]).lower()
    _set_values(sch, orig["freq_ac"], orig["freq_dc"], orig["boost_ac"], orig["boost_dc"])
    _reactivate(sch)
    return read(sch)


def restore_cores_only(orig: dict) -> dict:
    """仅恢复核心停驻原值；原值不完整（旧版快照）时不做任何写入。"""
    sch = str(orig["scheme"]).lower()
    vals = [orig.get(k) for k in CORE_FIELDS]
    if all(v is not None for v in vals):
        _set_cores(sch, *vals)
        _reactivate(sch)
    return read(sch)


def restore(orig: dict) -> dict:
    """恢复进入档位前记录的原值（频率/睿频 + 核心停驻）；旧版快照缺核心字段时跳过核心部分。"""
    sch = str(orig["scheme"]).lower()
    _set_values(sch, orig["freq_ac"], orig["freq_dc"], orig["boost_ac"], orig["boost_dc"])
    vals = [orig.get(k) for k in CORE_FIELDS]
    if all(v is not None for v in vals):
        _set_cores(sch, *vals)
    _reactivate(sch)
    return read(sch)