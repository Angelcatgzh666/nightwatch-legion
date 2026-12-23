# -*- coding: utf-8 -*-
"""发布前全量按钮审计：真实 Tk 控件 + 真实托盘菜单枚举，逐一点击并覆盖误点/取消/只读/保存失败/拖动场景。
不触碰真实硬件：nw_helper / cpufreq / 配置保存全部用内存 fake 替换。
"""
from __future__ import annotations

import copy
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import nightwatch.config as CFG  # noqa: E402
import nightwatch.controller as C  # noqa: E402
import nightwatch.ui as UI  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_buttons_audit_"))
CFG.CONFIG_DIR = TMP
CFG.CONFIG_FILE = TMP / "config.json"
CFG.STATE_FILE = TMP / "state.json"
CFG.IPC_FILE = TMP / "ipc.json"
C.LOG_FILE = TMP / "nightwatch.log"

saved = []
save_state = {"fail": False}
hardware_calls = []


def fake_save(cfg):
    if save_state["fail"]:
        raise OSError("disk full (simulated)")
    saved.append(copy.deepcopy(cfg))


UI.save_config = fake_save
C.save_config = fake_save
C.save_state = lambda st: None
C.load_state = lambda: {}

# 硬件层全部 fake，只记录调用，不写 WMI / 电池 / powercfg
C.helper.set_feature = lambda fid, val: (hardware_calls.append(("set", fid, val)), val)[1]
C.helper.smartfan_read = lambda: 3
C.helper.smartfan = lambda mode: (hardware_calls.append(("smartfan", mode)), mode)[1]
C.helper.thermals = lambda timeout=10.0: {"cpuTemp": 50, "gpuTemp": 40, "cpuFan": 2000, "gpuFan": 2100}
C.helper.snapshot = lambda timeout=20.0: {"cpuTemp": 50, "gpuTemp": 40, "cpuFan": 2000, "gpuFan": 2100,
                                         "cpuPl1": 65, "cpuPl2": 80, "gpuTgp": 60, "smartFanMode": 3}
C.helper.batt_read = lambda: {"state": "conservation", "raw": "0x0", "code": 2}
C.helper.batt_mode = lambda mode: (hardware_calls.append(("batt", mode)), {"state": mode, "verified": True, "raw": "0x0"})[1]
_cpu_orig = {"scheme": "00000000-0000-0000-0000-000000000001", "freq_ac": 0, "freq_dc": 0,
             "boost_ac": 2, "boost_dc": 2, "cores_ac": 100, "cores_dc": 100, "cores1_ac": 100, "cores1_dc": 100}
C.cpufreq.read = lambda scheme=None: dict(_cpu_orig)
C.cpufreq.apply_cap = lambda scheme, mhz: {**_cpu_orig, "freq_ac": mhz, "freq_dc": mhz, "boost_ac": 0, "boost_dc": 0}
C.cpufreq.apply_core_cap = lambda scheme, pct: {**_cpu_orig, "cores_ac": pct, "cores_dc": pct, "cores1_ac": pct, "cores1_dc": pct}
C.cpufreq.restore_freq_only = lambda orig: dict(orig)
C.cpufreq.restore_cores_only = lambda orig: dict(orig)
C.cpufreq.restore = lambda orig: dict(orig)

# 屏蔽真实电量/功率读取（UI 初始化会开 WMI 读取器）
UI.CpuPowerReader = lambda: SimpleNamespace(read_w=lambda: 20.0, close=lambda: None)
UI.GpuPowerReader = lambda: SimpleNamespace(read_w=lambda: 30.0, close=lambda: None)

errors = []
infos = []
asks = []
answer = {"yes": True}


class FakeMessagebox:
    @staticmethod
    def showerror(title, msg, **kw):
        errors.append((title, msg))

    @staticmethod
    def showinfo(title, msg, **kw):
        infos.append((title, msg))

    @staticmethod
    def askyesno(title, msg, **kw):
        asks.append((title, msg))
        return answer["yes"]


UI.messagebox = FakeMessagebox

# 替换 pystray.Icon，保留真实 Menu/MenuItem，但不创建真实系统托盘图标
class FakeIcon:
    instances = []

    def __init__(self, name, icon, title, menu):
        self.name, self.icon_img, self.title, self.menu = name, icon, title, menu
        self._stop_ev = threading.Event()
        self.stop_called = False
        self.notifications = []
        FakeIcon.instances.append(self)

    def run(self):
        self._stop_ev.wait()

    def stop(self):
        self.stop_called = True
        self._stop_ev.set()

    def update_menu(self):
        pass

    def notify(self, msg, title):
        self.notifications.append((title, msg))


import pystray  # noqa: E402
pystray.Icon = FakeIcon

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + detail) if detail and not ok else ""))


def walk(w):
    yield w
    for c in w.winfo_children():
        yield from walk(c)


def collect(win):
    out = {"button": [], "radio": [], "check": [], "entry": [], "combo": [], "text": [], "canvas": []}
    for w in walk(win):
        if isinstance(w, ttk.Combobox):
            out["combo"].append(w)
        elif isinstance(w, tk.Radiobutton):
            out["radio"].append(w)
        elif isinstance(w, tk.Checkbutton):
            out["check"].append(w)
        elif isinstance(w, (tk.Button, ttk.Button)):
            out["button"].append(w)
        elif isinstance(w, (tk.Entry, ttk.Entry)):
            out["entry"].append(w)
        elif isinstance(w, tk.Text):
            out["text"].append(w)
        elif isinstance(w, tk.Canvas):
            out["canvas"].append(w)
    return out


def text_of(w):
    try:
        return str(w.cget("text"))
    except Exception:
        return ""


def by_text(widgets, pred):
    return next(w for w in widgets if pred(text_of(w)))


def drain_queue(app):
    while not app._q.empty():
        app._q.get_nowait()()


def fresh_engine(read_only=False):
    cfg = copy.deepcopy(CFG.DEFAULT_CONFIG)
    compat = C.doctor.allow_all_report()
    if read_only:
        compat = {**compat, "ok": False, "read_only": True, "read_only_reasons": ["测试只读"]}
    return C.Engine(cfg, compat=compat)


def make_app(eng):
    app = UI.NightWatchUI(eng)
    tk_errors = []
    app.root.report_callback_exception = lambda exc, val, tb: tk_errors.append((exc, val))
    app.root.update_idletasks()
    return app, tk_errors


# ====================================================================== Phase A: 正常模式
eng = fresh_engine()
app, tk_errors = make_app(eng)
app.show_panel()
app.root.update_idletasks()
main_w = collect(app.panel)
main_buttons = main_w["button"]
check("A01 main panel widget inventory",
      len(main_buttons) == 6 and len(main_w["radio"]) == 5 and len(main_w["check"]) == 2
      and len(main_w["entry"]) == 3 and len(main_w["combo"]) == 1 and len(main_w["text"]) == 1,
      f"buttons={len(main_buttons)} radios={len(main_w['radio'])} checks={len(main_w['check'])} entries={len(main_w['entry'])} combos={len(main_w['combo'])}")

btn_switch = app.btn_switch
btn_full = app.btn_full
btn_restore = app.btn_restore


def parent_text(w):
    try:
        return str(w.master.cget("text"))
    except Exception:
        return ""


night_apply = next(w for w in main_buttons if text_of(w) == "应用" and "夜间" in parent_text(w))
batt_apply = next(w for w in main_buttons if text_of(w) == "应用" and "电池" in parent_text(w))
btn_advanced = by_text(main_buttons, lambda t: t.startswith("进阶设置"))
chk_night = by_text(main_w["check"], lambda t: t == "启用夜间自动")
chk_batt = by_text(main_w["check"], lambda t: t.startswith("插电时启用养护模式"))

# A02 一键开关：两次点击 = 开→关，不依赖 tick 先进入 engaged
saved.clear(); errors.clear(); tk_errors.clear()
eng.cfg["switch_on"] = False; eng.engaged = False
btn_switch.invoke()
on1 = bool(eng.cfg["switch_on"])
btn_switch.invoke()
on2 = bool(eng.cfg["switch_on"])
check("A02 一键开关 click on→off", on1 is True and on2 is False and not tk_errors, f"on1={on1} on2={on2} tk={tk_errors}")

# A03 一键回满血：五档 + 开关开 + 夜间关；连点两次幂等
saved.clear()
btn_full.invoke(); snap1 = (eng.cfg["manual_tier"], eng.cfg["switch_on"], eng.cfg["night"]["enabled"])
btn_full.invoke(); snap2 = (eng.cfg["manual_tier"], eng.cfg["switch_on"], eng.cfg["night"]["enabled"])
check("A03 一键回满血 -> 五档满血/开关开/夜间关，双击幂等",
      snap1 == (5, True, False) and snap2 == snap1 and not tk_errors, f"snap1={snap1} snap2={snap2} tk={tk_errors}")

# A04 五个手动档位按钮逐一点击
saved.clear(); tiers_ok = True; tier_detail = []
for rb in main_w["radio"]:
    rb.invoke()
    got = int(eng.cfg["manual_tier"])
    tier_detail.append(got)
    tiers_ok = tiers_ok and got == int(rb.cget("value"))
check("A04 5 个档位 Radiobutton 全量点击", tiers_ok and tier_detail == [1, 2, 3, 4, 5], f"got={tier_detail}")

# A05 夜间“启用夜间自动”复选框：点击关闭/开启
eng.set_night(enabled=True, start="23:00", end="07:00", tier=1)
app._sync_night_widgets_from_cfg(force_entries=True)
saved.clear()
chk_night.invoke()
off_got = eng.cfg["night"]["enabled"]
chk_night.invoke()
on_got = eng.cfg["night"]["enabled"]
check("A05 启用夜间自动 Checkbutton on→off→on", off_got is False and on_got is True, f"off={off_got} on={on_got}")

# A06 夜间时间错误：复选框误点后回滚，输入框恢复，不保存
errors.clear(); saved.clear()
app.v_night_en.set(True)
app.e_start.delete(0, "end"); app.e_start.insert(0, "25:99")
chk_night.invoke()  # 会先切到 False，再被校验回滚到 True
check("A06 夜间复选框+非法时间：报错、复选框/输入框回滚、不保存",
      len(errors) == 1 and app.v_night_en.get() is True and app.e_start.get() == "23:00"
      and eng.cfg["night"]["start"] == "23:00" and len(saved) == 0,
      f"errors={errors} en={app.v_night_en.get()} start={app.e_start.get()} saved={len(saved)}")

# A07 夜间开始=结束 + 应用按钮
errors.clear(); saved.clear()
app.e_start.delete(0, "end"); app.e_start.insert(0, "07:00")
app.e_end.delete(0, "end"); app.e_end.insert(0, "07:00")
night_apply.invoke()
check("A07 夜间应用按钮：开始=结束被拒并回滚",
      len(errors) == 1 and app.e_start.get() == "23:00" and app.e_end.get() == "07:00" and len(saved) == 0,
      f"errors={errors} start={app.e_start.get()} end={app.e_end.get()}")

# A08 夜间档位 Combobox 全枚举 + 应用；时间规范化为 HH:MM
errors.clear(); saved.clear(); combo_ok = True; combo_tiers = []
for i, t in enumerate(eng.cfg["tiers"]):
    app.cb_night_tier.current(i)
    app.e_start.delete(0, "end"); app.e_start.insert(0, "7:5")
    app.e_end.delete(0, "end"); app.e_end.insert(0, "6:30")
    saved.clear(); errors.clear()
    night_apply.invoke()
    combo_tiers.append(eng.cfg["night"]["tier"])
    combo_ok = combo_ok and not errors and eng.cfg["night"]["tier"] == int(t["id"]) and len(saved) == 1
check("A08 夜间 Combobox 5 个选项逐一选择并应用",
      combo_ok and combo_tiers == [1, 2, 3, 4, 5] and eng.cfg["night"]["start"] == "07:05"
      and eng.cfg["night"]["end"] == "06:30" and app.e_start.get() == "07:05",
      f"combo_tiers={combo_tiers} errors={errors} night={eng.cfg['night']}")

# 恢复夜间设置
eng.set_night(enabled=True, start="23:00", end="07:00", tier=1)
app._refresh_panel(eng.status())

# A09 电池养护复选框 on→off→on
saved.clear()
chk_batt.invoke(); b1 = eng.cfg["battery"]["conservation"]
chk_batt.invoke(); b2 = eng.cfg["battery"]["conservation"]
check("A09 电池养护 Checkbutton on→off→on", b1 is False and b2 is True, f"b1={b1} b2={b2}")

# A10 电池阈值非法输入：报错并回滚控件
errors.clear(); saved.clear(); app.e_low.delete(0, "end"); app.e_low.insert(0, "999")
app.v_batt_en.set(False)
batt_apply.invoke()
check("A10 电池应用：阈值 999 被拒并回滚",
      len(errors) == 1 and eng.cfg["battery"]["low_percent"] == 20 and app.e_low.get() == "20"
      and app.v_batt_en.get() is True and len(saved) == 0,
      f"errors={errors} low={app.e_low.get()} en={app.v_batt_en.get()} saved={len(saved)}")

# A11 电池设置保存失败：配置/复选框/输入框全部回滚
errors.clear(); save_state["fail"] = True
app.e_low.delete(0, "end"); app.e_low.insert(0, "30"); app.v_batt_en.set(False)
batt_apply.invoke()
save_state["fail"] = False
check("A11 电池应用保存失败：报错并回滚配置与控件",
      len(errors) == 1 and eng.cfg["battery"]["low_percent"] == 20 and eng.cfg["battery"]["conservation"] is True
      and app.e_low.get() == "20" and app.v_batt_en.get() is True,
      f"errors={errors} cfg={eng.cfg['battery']} low={app.e_low.get()} en={app.v_batt_en.get()}")

# A12 电池合法应用
errors.clear(); saved.clear()
app.e_low.delete(0, "end"); app.e_low.insert(0, "25"); app.v_batt_en.set(False)
batt_apply.invoke()
check("A12 电池应用合法值保存", not errors and eng.cfg["battery"]["low_percent"] == 25
      and eng.cfg["battery"]["conservation"] is False and len(saved) == 1,
      f"cfg={eng.cfg['battery']} errors={errors}")
eng.cfg["battery"]["conservation"] = True; eng.cfg["battery"]["low_percent"] = 20
fake_save(eng.cfg)

# A13 主面板关闭按钮（WM_DELETE_WINDOW）只是隐藏，不退出
try:
    app.panel.tk.call(app.panel.protocol("WM_DELETE_WINDOW"))
    app.root.update_idletasks()
    hidden = app.panel.state() == "withdrawn"
except Exception:
    app.panel.withdraw()
    hidden = app.panel.state() == "withdrawn"
app.show_panel(); app.root.update_idletasks()
check("A13 主面板关闭=隐藏，可重新打开", hidden and app.panel.winfo_exists() and app.panel.state() != "withdrawn",
      f"hidden={hidden} state={app.panel.state()}")

# A14 进阶设置按钮打开/重复点击/关闭/重开
btn_advanced.invoke(); app.root.update_idletasks()
settings1 = app.settings_win
btn_advanced.invoke(); app.root.update_idletasks()
settings_ok = (
    settings1 is not None and settings1.winfo_exists() and app.settings_win is settings1
    and len(collect(settings1)["entry"]) == 55 and len(collect(settings1)["button"]) == 2
)
setw = collect(settings1)
btn_set_close = by_text(setw["button"], lambda t: t == "关闭")
btn_set_save = by_text(setw["button"], lambda t: t == "保存并立即生效")
btn_set_close.invoke(); app.root.update_idletasks()
closed = settings1.state() == "withdrawn"
btn_advanced.invoke(); app.root.update_idletasks()
reopened = settings1.winfo_exists() and settings1.state() != "withdrawn"
check("A14 进阶设置：打开/重复点击不重复建窗/55 输入框/关闭/重开",
      settings_ok and closed and reopened,
      f"settings_ok={settings_ok} 55entries={len(collect(settings1)['entry']) if settings1 else None} closed={closed} reopened={reopened}")

# A15 进阶设置：55 个输入框逐一填入非法值并点击“保存并立即生效”，全部被拒且不保存
orig_pl1 = int(eng.cfg["tiers"][0]["cpu_pl1"])
err_base = len(errors); saved.clear(); bad_count = 0
for tid, entries in app._set_entries.items():
    for key, e in entries.items():
        old_text = e.get()
        e.delete(0, "end"); e.insert(0, "not-a-number")
        errors.clear()
        btn_set_save.invoke()
        if len(errors) == 1:
            bad_count += 1
        e.delete(0, "end"); e.insert(0, old_text)
check("A15 进阶设置 55 个输入框逐一非法输入均被拒且不保存",
      bad_count == 55 and not saved and int(eng.cfg["tiers"][0]["cpu_pl1"]) == orig_pl1,
      f"bad_count={bad_count} saved={len(saved)} pl1={eng.cfg['tiers'][0]['cpu_pl1']}")

# A16 进阶设置：55 个输入框全部填入越界/极端值，保存时统一夹取并刷新界面
extremes = {"fan_cap_rpm": "1", "cpu_pl1": "-10", "cpu_pl2": "9999", "cpu_peak": "999999", "cpu_guard": "-5",
            "gpu_tgp": "0", "gpu_guard": "999", "cpu_temp_limit": "0", "gpu_temp_limit": "0",
            "cpu_max_freq_mhz": "1", "cpu_max_cores_pct": "1"}
for entries in app._set_entries.values():
    for k, e in entries.items():
        e.delete(0, "end"); e.insert(0, extremes[k])
saved.clear(); errors.clear(); infos.clear()
btn_set_save.invoke()
t0 = eng.cfg["tiers"][0]
expect = {"fan_cap_rpm": 500, "cpu_pl1": 40, "cpu_pl2": 125, "cpu_peak": 271, "cpu_guard": 60,
          "gpu_tgp": 45, "gpu_guard": 105, "cpu_temp_limit": 85, "gpu_temp_limit": 75,
          "cpu_max_freq_mhz": 400, "cpu_max_cores_pct": 50}
entry_show_ok = all(app._set_entries[1][k].get() == str(v) for k, v in expect.items())
check("A16 进阶设置越界值统一夹取、一次原子保存并回显",
      not errors and len(infos) == 1 and len(saved) == 1 and all(int(t0[k]) == v for k, v in expect.items()) and entry_show_ok,
      f"errors={errors} infos={infos} saved={len(saved)} t0={t0} show_ok={entry_show_ok}")

# 恢复默认档位并重载界面
eng.update_tiers(copy.deepcopy(CFG.DEFAULT_TIERS)); app._reload_settings_entries()

# A17 进阶设置保存失败：不半保存，界面回滚
errors.clear(); infos.clear(); saved.clear(); save_state["fail"] = True
e_pl1 = app._set_entries[1]["cpu_pl1"]
old_pl1 = int(eng.cfg["tiers"][0]["cpu_pl1"])
e_pl1.delete(0, "end"); e_pl1.insert(0, "77")
btn_set_save.invoke()
save_state["fail"] = False
check("A17 进阶设置保存失败：整体回滚且界面恢复原值",
      len(errors) == 1 and not infos and not saved and int(eng.cfg["tiers"][0]["cpu_pl1"]) == old_pl1
      and e_pl1.get() == str(old_pl1),
      f"errors={errors} pl1={eng.cfg['tiers'][0]['cpu_pl1']} entry={e_pl1.get()}")

# A18 进阶设置在启用档位时点击保存：后台重新下发
errors.clear(); infos.clear(); saved.clear(); hardware_calls.clear()
eng.engaged = True; eng.active_tier_id = 1
e_pl1.delete(0, "end"); e_pl1.insert(0, str(old_pl1))
btn_set_save.invoke()
deadline = time.time() + 2.0
while time.time() < deadline and not any(c[0] == "set" for c in hardware_calls):
    time.sleep(0.02)
time.sleep(0.1)
reapplied = any(c[0] == "set" for c in hardware_calls)
eng._disengage("审计测试收尾")
eng.engaged = False; eng.active_tier_id = None
app._reload_settings_entries()
check("A18 启用档位时保存进阶设置触发后台重新应用", not errors and len(infos) == 1 and reapplied,
      f"errors={errors} infos={infos} calls={hardware_calls[:3]}")

# A19 回出厂设置按钮：确认“否”不改任何东西；确认“是”关闭开关/夜间并还原
eng.cfg["switch_on"] = True; eng.cfg["night"]["enabled"] = True
eng.engaged = True; eng.active_tier_id = 2; eng._orig_fan_mode = 3
eng._orig_cpu_power = dict(_cpu_orig)
asks.clear(); saved.clear(); answer["yes"] = False
btn_restore.invoke()
no_change = (asks and eng.cfg["switch_on"] is True and eng.cfg["night"]["enabled"] is True and eng.engaged is True)
asks.clear(); saved.clear(); answer["yes"] = True; hardware_calls.clear()
btn_restore.invoke()
yes_done = (asks and eng.cfg["switch_on"] is False and eng.cfg["night"]["enabled"] is False
            and eng.engaged is False and len(saved) >= 1 and any(c[0] == "set" for c in hardware_calls))
answer["yes"] = True
check("A19 回出厂设置：取消不改；确认后关闭夜间/开关并恢复基线",
      no_change and yes_done, f"no_change={no_change} yes_done={yes_done} asks={len(asks)} saved={len(saved)}")

# A20 悬浮窗：轻点切换 / 2px 手抖仍算点击 / 拖动不切换并保存位置 / 越界夹回 / 保存失败回滚
sw = app.switch_win
app.root.update_idletasks()
canvas = collect(sw)["canvas"][0]
press, motion, release = app._sw_handlers
x0, y0 = sw.winfo_x(), sw.winfo_y()
start_pos = (x0, y0)
eng.cfg["switch_on"] = False; eng.engaged = False
fake_save(eng.cfg)
press(SimpleNamespace(x_root=x0 + 10, y_root=y0 + 10))
release(SimpleNamespace(x_root=x0 + 10, y_root=y0 + 10))
click1 = bool(eng.cfg["switch_on"])
pos_after_click = (sw.winfo_x(), sw.winfo_y())
press(SimpleNamespace(x_root=x0 + 10, y_root=y0 + 10))
motion(SimpleNamespace(x_root=x0 + 12, y_root=y0 + 11))
release(SimpleNamespace(x_root=x0 + 12, y_root=y0 + 11))
click2 = bool(eng.cfg["switch_on"])
pos_after_jitter = (sw.winfo_x(), sw.winfo_y())
check("A20 悬浮窗轻点与 2px 手抖均切换状态、不移动窗口",
      click1 is True and click2 is False and pos_after_click == start_pos and pos_after_jitter == start_pos,
      f"click={click1}/{click2} pos={start_pos}->{pos_after_click}->{pos_after_jitter}")
before_drag_switch = bool(eng.cfg["switch_on"])
saved.clear()
press(SimpleNamespace(x_root=sw.winfo_x() + 10, y_root=sw.winfo_y() + 10))
motion(SimpleNamespace(x_root=sw.winfo_x() + 50, y_root=sw.winfo_y() + 30))
release(SimpleNamespace(x_root=sw.winfo_x() + 50, y_root=sw.winfo_y() + 30))
drag_ok = (bool(eng.cfg["switch_on"]) == before_drag_switch and len(saved) == 1
           and saved[0]["ui"]["switch_x"] is not None and saved[0]["ui"]["switch_y"] is not None)
# 越界拖动
press(SimpleNamespace(x_root=sw.winfo_x() + 10, y_root=sw.winfo_y() + 10))
motion(SimpleNamespace(x_root=99999, y_root=99999))
release(SimpleNamespace(x_root=99999, y_root=99999))
sw_w = int(round(168 * app.scale))
sw_h = int(round(90 * app.scale))
vx, vy = sw.winfo_vrootx(), sw.winfo_vrooty()
vw, vh = sw.winfo_vrootwidth(), sw.winfo_vrootheight()
sx, sy = eng.cfg["ui"]["switch_x"], eng.cfg["ui"]["switch_y"]
clamped_ok = (vx <= sx <= vx + vw - sw_w) and (vy <= sy <= vy + vh - sw_h)
# 拖动保存失败回滚
old_pos = (sx, sy)
save_state["fail"] = True
press(SimpleNamespace(x_root=sw.winfo_x() + 10, y_root=sw.winfo_y() + 10))
motion(SimpleNamespace(x_root=sw.winfo_x() - 30, y_root=sw.winfo_y() - 20))
release(SimpleNamespace(x_root=sw.winfo_x() - 30, y_root=sw.winfo_y() - 20))
save_state["fail"] = False
save_fail_rollback = (eng.cfg["ui"]["switch_x"], eng.cfg["ui"]["switch_y"]) == old_pos
check("A21 悬浮窗拖动：不切换只保存、越界夹回可见区、保存失败回滚",
      drag_ok and clamped_ok and save_fail_rollback,
      f"drag_ok={drag_ok} clamped={clamped_ok} ({sx},{sy}) in ({vx},{vy},{vw},{vh}) rollback={save_fail_rollback}")

# A22 夜间自动生效时主按钮“点击关闭”能真正关闭（同时关闭夜间自动并退出档位）
eng2 = fresh_engine()
app2, tk_errors2 = make_app(eng2)
app2.show_panel(); app2.root.update_idletasks()
eng2.cfg["night"] = {"enabled": True, "start": "23:00", "end": "07:00", "tier": 1}
eng2.night_active = True; eng2.engaged = True; eng2.active_tier_id = 1
eng2._orig_fan_mode = 3
app2._refresh_panel(eng2.status())
label_before = app2.btn_switch.cget("text")
app2.btn_switch.invoke()
closed_by_click = (eng2.cfg["night"]["enabled"] is False and eng2.cfg["switch_on"] is False)
C.save_state = lambda st: None
eng2._tick()  # 下一次 tick：退出夜间自动并还原
disengaged = eng2.engaged is False and eng2.night_active is False
app2._refresh_panel(eng2.status())
label_after = app2.btn_switch.cget("text")
check("A22 夜间自动中点击主按钮“点击关闭”：关闭夜间自动并退出档位",
      "点击关闭" in label_before and closed_by_click and disengaged and "一键开启" in label_after and not tk_errors2,
      f"before={label_before!r} after={label_after!r} closed={closed_by_click} disengaged={disengaged} tk={tk_errors2}")
app2.quit_app()
eng2.engaged = False

# A23 托盘菜单全量枚举
icon = app._icon
menu = icon.menu
items = [it for it in menu.items if it.text != "- - - -"]
non_sep = items
status_item = non_sep[0]
toggle_item = next(it for it in non_sep if it.text.startswith("一键开关"))
full_item = next(it for it in non_sep if it.text.startswith("一键回满血"))
sub_item = next(it for it in non_sep if it.text == "手动档位")
night_item = next(it for it in non_sep if it.text == "夜间时段自动")
open_item = next(it for it in non_sep if it.text.startswith("打开主面板"))
float_item = next(it for it in non_sep if it.text == "悬浮一键开关")
restore_item = next(it for it in non_sep if it.text.startswith("回出厂设置"))
quit_item = next(it for it in non_sep if it.text == "退出守夜人")
check("A23 托盘菜单枚举完整（状态+开关+满血+5档子菜单+夜间+打开+悬浮+出厂+退出）",
      status_item.enabled is False and sub_item.submenu is not None and len(sub_item.submenu.items) == 5
      and all(it.enabled is True for it in (toggle_item, full_item, sub_item, night_item, open_item, float_item, restore_item, quit_item)),
      f"names={[it.text for it in non_sep]}")

# A24 托盘：一键开关、回满血、5 个档位、夜间切换
eng.cfg["switch_on"] = False; eng.engaged = False
toggle_item(icon); t_on = bool(eng.cfg["switch_on"])
toggle_item(icon); t_off = bool(eng.cfg["switch_on"])
full_item(icon); full_state = (eng.cfg["manual_tier"], eng.cfg["switch_on"], eng.cfg["night"]["enabled"])
tier_ok = True; got_tiers = []
for it in sub_item.submenu.items:
    it(icon)
    got_tiers.append(int(eng.cfg["manual_tier"]))
    tier_ok = tier_ok and it.checked is True
night_item(icon); n1 = eng.cfg["night"]["enabled"]
night_item(icon); n2 = eng.cfg["night"]["enabled"]
check("A24 托盘一键开关/回满血/5 档/夜间切换全部触发",
      t_on is True and t_off is False and full_state == (5, True, False)
      and tier_ok and got_tiers == [1, 2, 3, 4, 5] and n1 is True and n2 is False,
      f"toggle={t_on}/{t_off} full={full_state} tiers={got_tiers} night={n1}/{n2}")

# A25 托盘：打开面板、隐藏/显示悬浮窗、回出厂确认取消/确认
app.panel.withdraw(); app.root.update_idletasks()
open_item(icon); drain_queue(app); app.root.update_idletasks()
panel_open = app.panel.state() != "withdrawn"
float_item(icon); drain_queue(app)
float_hidden = app.switch_win is None
float_item(icon); drain_queue(app); app.root.update_idletasks()
float_shown = app.switch_win is not None and app.switch_win.winfo_exists()
eng.cfg["switch_on"] = True; eng.cfg["night"]["enabled"] = True; eng.engaged = True; eng.active_tier_id = 2
eng._orig_fan_mode = 3; eng._orig_cpu_power = dict(_cpu_orig)
asks.clear(); answer["yes"] = False
restore_item(icon); drain_queue(app)
tray_no = (len(asks) == 1 and eng.cfg["switch_on"] is True and eng.cfg["night"]["enabled"] is True)
asks.clear(); answer["yes"] = True
restore_item(icon); drain_queue(app)
tray_yes = (len(asks) == 1 and eng.cfg["switch_on"] is False and eng.cfg["night"]["enabled"] is False and eng.engaged is False)
check("A25 托盘打开面板/悬浮窗显隐/回出厂确认框（否=不改，是=还原）",
      panel_open and float_hidden and float_shown and tray_no and tray_yes,
      f"panel={panel_open} float={float_hidden}/{float_shown} tray_no={tray_no} tray_yes={tray_yes} asks={len(asks)} sig={eng.cfg['switch_on']}/{eng.cfg['night']['enabled']}/{eng.engaged}")

# A26 托盘“退出守夜人”：队列执行 quit_app，停止图标并销毁根窗口
quit_item(icon); drain_queue(app)
try:
    root_alive = bool(app.root.winfo_exists())
except Exception:
    root_alive = False
check("A26 托盘退出守夜人：停止图标并销毁根窗口", icon.stop_called and not root_alive,
      f"stop_called={icon.stop_called} root_alive={root_alive}")
check("A27 正常阶段无未捕获 Tk 回调异常", not tk_errors, str(tk_errors[:3]))

# ====================================================================== Phase B: 只读模式
eng_ro = fresh_engine(read_only=True)
app_ro, tk_errors_ro = make_app(eng_ro)
app_ro.show_panel(); app_ro.root.update_idletasks()
app_ro._refresh_panel(eng_ro.status())
ro_main = collect(app_ro.panel)
ro_disabled_ok = (
    app_ro.btn_switch.cget("state") == "disabled" and app_ro.btn_full.cget("state") == "disabled"
    and app_ro.btn_restore.cget("state") == "disabled"
    and all(rb.cget("state") == "disabled" for rb in ro_main["radio"])
)
saved.clear()
# 即使绕过 disabled 直接调用回调，也只读无副作用
eng_ro.cfg["switch_on"] = False
app_ro._on_toggle(); app_ro._on_full_power(); app_ro._on_restore()
ro_noop = (eng_ro.cfg["switch_on"] is False and eng_ro.cfg["manual_tier"] == 2 and len(saved) == 0)
# 只读悬浮窗点击不切换
ro_sw = app_ro.switch_win; app_ro.root.update_idletasks()
rp, rm, rr = app_ro._sw_handlers
rx, ry = ro_sw.winfo_x(), ro_sw.winfo_y()
rp(SimpleNamespace(x_root=rx + 10, y_root=ry + 10)); rr(SimpleNamespace(x_root=rx + 10, y_root=ry + 10))
ro_float_noop = bool(eng_ro.cfg["switch_on"]) is False and len(saved) == 0
# 只读托盘项 disabled + 回调保护
ro_icon = app_ro._icon
ro_items = [it for it in ro_icon.menu.items if it.text != "- - - -"]
ro_toggle = next(it for it in ro_items if it.text.startswith("一键开关"))
ro_full = next(it for it in ro_items if it.text.startswith("一键回满血"))
ro_restore = next(it for it in ro_items if it.text.startswith("回出厂设置"))
ro_sub = next(it for it in ro_items if it.text == "手动档位")
ro_status = ro_items[0].text
ro_disabled_tray = (not ro_toggle.enabled and not ro_full.enabled and not ro_restore.enabled
                    and not ro_sub.enabled and all(not it.enabled for it in ro_sub.submenu.items)
                    and "只读" in ro_status)
ro_toggle(ro_icon); ro_full(ro_icon); ro_restore(ro_icon)
for it in ro_sub.submenu.items:
    it(ro_icon)
ro_tray_noop = bool(eng_ro.cfg["switch_on"]) is False and int(eng_ro.cfg["manual_tier"]) == 2 and len(saved) == 0
check("B01 只读模式主面板硬件按钮全禁用，回调/悬浮窗直接调用也不写配置",
      ro_disabled_ok and ro_noop and ro_float_noop, f"disabled={ro_disabled_ok} noop={ro_noop} float_noop={ro_float_noop}")
check("B02 只读模式托盘硬件项禁用且回调无副作用，状态显示只读",
      ro_disabled_tray and ro_tray_noop and not tk_errors_ro,
      f"disabled_tray={ro_disabled_tray} tray_noop={ro_tray_noop} status={ro_status!r} tk={tk_errors_ro}")
app_ro.quit_app()

ok = all(p for _, p, _ in results)
print(f"{sum(1 for _, p, _ in results if p)}/{len(results)} passed")
print("AUDIT_INVENTORY: main_buttons=6 main_radios=5 main_checks=2 main_entries=3 combo=1 text=1 settings_entries=55 settings_buttons=2 tray_items=14 (1 status + 1 toggle + 1 full + 1 submenu + 5 tiers + 1 night + 1 open + 1 float + 1 restore + 1 quit)")
sys.exit(0 if ok else 1)