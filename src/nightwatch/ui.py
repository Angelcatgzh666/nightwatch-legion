# -*- coding: utf-8 -*-
"""NightWatch UI: system tray (pystray) + Tkinter panel + floating one-click switch."""
from __future__ import annotations

import ctypes
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from PIL import Image, ImageDraw

from .config import RANGE, clamp_tier, save_config, validate_night_window
from .power import CpuPowerReader, GpuPowerReader, format_cpu_power, format_gpu_power

BG = "#1b1d2a"
BG2 = "#252839"
FG = "#e8eaf2"
DIM = "#9aa0b4"
ACCENT = "#ffd166"
GREEN = "#3ddc97"
RED = "#ff6b6b"
WARN = "#ffb86b"
# 输入框/应用按钮统一白底深字，和深色面板拉开对比（档位下拉框也显式沿用这套颜色）
FIELD_BG = "#ffffff"
FIELD_FG = "#1b1d2a"
FIELD_ACTIVE_BG = "#e7ebf5"
FIELD_BORDER = "#c9cedb"


def describe_mode(st: dict) -> dict:
    """把 engine.status() 变成「当前模式」大标题/副标题/颜色（主面板顶部卡片用；纯函数，可单测）。"""
    if st.get("read_only"):
        reasons = [str(x) for x in (st.get("read_only_reasons") or []) if str(x).strip()]
        sub = "只读模式：未写入硬件，仅显示读数"
        if reasons:
            sub += " · " + "；".join(reasons[:2])
        return {"title": "只读模式（未写入硬件）", "sub": sub, "color": WARN}
    engaged = bool(st.get("engaged"))
    tier_name = st.get("tier_name") or ""
    if engaged:
        sources = []
        if st.get("night_active"):
            sources.append("夜间时段自动")
        if st.get("switch_on"):
            sources.append("手动开关")
        src = " + ".join(sources) or "已开启"
        title = tier_name or "档位已启用"
        freq_mhz = int(st.get("cpuMaxFreqMhz") or 0)
        freq_note = f" · CPU 频率上限 {freq_mhz}MHz" if freq_mhz > 0 else ""
        cores_pct = int(st.get("cpuMaxCoresPct") or 0)
        cores_note = f" · CPU 最大核心 {cores_pct}%" if cores_pct > 0 else ""
        sub = (f"来源：{src} · 目标风扇 ≤ {st.get('fan_cap_rpm')} RPM · "
               f"当前功耗 PL1 {st.get('cpuPl1')}W / PL2 {st.get('cpuPl2')}W / TGP {st.get('gpuTgp')}W · 热模式 {st.get('smartFanMode')}{freq_note}{cores_note}")
        color = ACCENT if "满血" in tier_name else GREEN
    else:
        title = "出厂默认（未启用任何档位）"
        sub = (f"当前功耗 PL1 {st.get('cpuPl1')}W / PL2 {st.get('cpuPl2')}W / TGP {st.get('gpuTgp')}W · 热模式 {st.get('smartFanMode')} · "
               f"CPU 频率上限 不限 · CPU 最大核心 不限 · 点下方档位 + 开关即可启用")
        color = DIM
    if st.get("stale"):
        sub += " · 数据刷新中…"
    return {"title": title, "sub": sub, "color": color}


def app_icon_path() -> Path:
    """应用图标（多尺寸 .ico）；由项目根目录 assets/ 提供。"""
    return Path(__file__).resolve().parents[2] / "assets" / "nightwatch.ico"


def set_app_user_model_id(app_id: str = "NightWatch.NightWatch.0.1") -> bool:
    """给当前进程设置独立 AppUserModelID，避免任务栏沿用宿主（如 DSH）图标/分组。"""
    try:
        fn = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        fn.argtypes = [ctypes.c_wchar_p]
        fn.restype = ctypes.c_long
        return fn(app_id) == 0
    except Exception:
        return False


def enable_dpi_awareness() -> bool:
    """让 Tk 在高分屏（如 2560x1600 @200%）按物理像素渲染，避免系统位图拉伸导致发虚。

    必须在创建 tk.Tk() 之前调用；失败时静默回退到系统默认（DPI 不感知）。
    """
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return True
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return True
    except Exception:
        return False


def _make_icon(active: bool) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if active:
        d.ellipse((10, 10, 54, 54), fill=(255, 209, 102, 255))
        d.ellipse((24, 6, 62, 44), fill=(0, 0, 0, 0))
        d.ellipse((42, 38, 46, 42), fill=(255, 209, 102, 255))
    else:
        d.ellipse((10, 10, 54, 54), outline=(154, 160, 180, 255), width=5)
        d.ellipse((26, 12, 60, 46), fill=(0, 0, 0, 0))
    return img


class NightWatchUI:
    def __init__(self, engine, ipc_url: str = ""):
        self.engine = engine
        self.ipc_url = ipc_url
        set_app_user_model_id()
        enable_dpi_awareness()
        self.root = tk.Tk()
        self._icon_path = app_icon_path()
        try:
            if self._icon_path.exists():
                self.root.iconbitmap(default=str(self._icon_path))
                self.root.iconbitmap(str(self._icon_path))
        except Exception:
            pass
        try:
            # 当前屏幕缩放倍数（96 DPI = 1.0；200% 缩放 = 2.0），像素级尺寸/画布坐标按它放大
            self.scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        except Exception:
            self.scale = 1.0
        self.root.title("守夜人 NightWatch")
        self.root.withdraw()
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)
        self._q: "queue.Queue" = queue.Queue()
        self.panel: tk.Toplevel | None = None
        self.settings_win: tk.Toplevel | None = None
        self.switch_win: tk.Toplevel | None = None
        self._last_icon_state = None
        self._icon = None
        self._power_reader = None
        self._gpu_power_reader = None
        self._cpu_power_w = None
        self._gpu_power_w = None
        self._power_miss = 0
        self._gpu_power_miss = 0
        try:
            self._power_reader = CpuPowerReader()
            self._cpu_power_w = self._power_reader.read_w()
            if self._cpu_power_w is None:
                self._power_miss = 3
        except Exception:
            self._power_reader = None
            self._cpu_power_w = None
            self._power_miss = 3
        try:
            self._gpu_power_reader = GpuPowerReader()
            self._gpu_power_w = self._gpu_power_reader.read_w()
            if self._gpu_power_w is None:
                self._gpu_power_miss = 3
        except Exception:
            self._gpu_power_reader = None
            self._gpu_power_w = None
            self._gpu_power_miss = 3
        self._build_tray()
        self._start_switch()
        self.root.after(120, self._pump)
        self.root.after(800, self._refresh)

    # ------------------------------------------------------------------ thread-safe marshalling
    def call_ui(self, fn):
        self._q.put(fn)

    def _pump(self):
        try:
            while True:
                fn = self._q.get_nowait()
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    try:
                        self.engine._warn_throttled("ui_pump", f"界面队列任务异常：{e}")
                    except Exception:
                        pass
        except queue.Empty:
            pass
        try:
            self.root.after(120, self._pump)
        except Exception:
            pass

    # ------------------------------------------------------------------ tray
    def _build_tray(self):
        import pystray

        eng = self.engine

        def menu_status(item):
            st = eng.status()
            if st.get("read_only"):
                return "⚠ 当前：只读模式（未写入硬件）"
            if st.get("engaged"):
                src = "夜间时段" if st.get("night_active") else "手动"
                return f"● 当前：{st.get('tier_name') or '档位已启用'}（{src}）"
            return "○ 当前：出厂默认（未启用）"

        def editable(item):
            return not eng.read_only

        def on_toggle(icon, item):
            try:
                eng.toggle()
            except Exception as e:  # noqa: BLE001
                eng.log(f"一键开关失败：{e}", "WARN")

        def on_restore(icon, item):
            # 托盘误点风险高：与主面板一致，先弹确认框；对话框必须回到 Tk 主线程创建
            self.call_ui(self._on_restore)

        def on_full_power(icon, item):
            try:
                eng.full_power()
            except Exception as e:  # noqa: BLE001
                eng.log(f"一键回满血失败：{e}", "WARN")

        def on_open(icon, item):
            self.call_ui(self.show_panel)

        def on_switch_win(icon, item):
            self.call_ui(self._toggle_switch_window)

        def on_quit(icon, item):
            self.call_ui(self.quit_app)

        def make_tier_action(tid):
            def _f(icon, item):
                try:
                    eng.set_manual_tier(tid)
                except Exception as e:  # noqa: BLE001
                    eng.log(f"切换手动档位失败：{e}", "WARN")
            return _f

        def tier_checked(tid):
            return lambda item: int(eng.cfg["manual_tier"]) == int(tid)

        def on_night_toggle(icon, item):
            try:
                eng.set_night(enabled=not eng.cfg["night"]["enabled"])
            except Exception as e:  # noqa: BLE001
                eng.log(f"切换夜间自动失败：{e}", "WARN")

        def night_checked(item):
            return bool(eng.cfg["night"]["enabled"])

        items = [
            pystray.MenuItem(menu_status, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("一键开关（开启/关闭）", on_toggle, enabled=editable),
            pystray.MenuItem("一键回满血（切五档满血）", on_full_power, enabled=editable),
            pystray.MenuItem("手动档位", pystray.Menu(*[
                pystray.MenuItem(lambda item, t=t: f"{t['name']}（风扇≤{t['fan_cap_rpm']}）", make_tier_action(t["id"]),
                                 checked=tier_checked(t["id"]), radio=True, enabled=editable)
                for t in eng.cfg["tiers"]
            ]), enabled=editable),
            pystray.MenuItem("夜间时段自动", on_night_toggle, checked=night_checked),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("打开主面板…", on_open, default=True),
            pystray.MenuItem("悬浮一键开关", on_switch_win),
            pystray.MenuItem("回出厂设置（恢复默认功耗）", on_restore, enabled=editable),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出守夜人", on_quit),
        ]
        self._icon = pystray.Icon("NightWatch", _make_icon(bool(eng.cfg.get("switch_on"))), "守夜人 NightWatch", pystray.Menu(*items))
        threading.Thread(target=self._icon.run, name="nw-tray", daemon=True).start()

    def _refresh_icon(self, engaged: bool, tier_name: str | None = None):
        if self._icon is None:
            return
        key = (bool(engaged), tier_name or "")
        if key != self._last_icon_state:
            self._last_icon_state = key
            try:
                self._icon.icon = _make_icon(bool(engaged))
                self._icon.title = f"守夜人 · {tier_name}" if engaged and tier_name else ("守夜人 · 档位已启用" if engaged else "守夜人 · 出厂默认（未启用）")
                self._icon.update_menu()
            except Exception:
                pass

    def _apply_window_icon(self, win):
        try:
            if getattr(self, "_icon_path", None) is not None and self._icon_path.exists():
                win.iconbitmap(str(self._icon_path))
        except Exception:
            pass

    # ------------------------------------------------------------------ main panel
    def show_panel(self):
        if self.panel is not None and self.panel.winfo_exists():
            self.panel.deiconify()
            self.panel.lift()
            return
        w = tk.Toplevel(self.root)
        self._apply_window_icon(w)
        self.panel = w
        w.title("守夜人 NightWatch · 主面板")
        w.configure(bg=BG, padx=14, pady=12)
        w.attributes("-topmost", False)
        w.protocol("WM_DELETE_WINDOW", w.withdraw)

        self.v_status = tk.StringVar(value="…")
        self.v_detail = tk.StringVar(value="…")
        self.v_power = tk.StringVar(value=format_cpu_power(self._cpu_power_w))
        self.v_gpu_power = tk.StringVar(value=format_gpu_power(self._gpu_power_w))
        self.v_sensor = tk.StringVar(value="…")
        self.v_batt = tk.StringVar(value="…")
        self.v_night = tk.StringVar(value="…")

        # 当前模式卡片：实时显示「现在处于什么模式」（每秒按 engine.status() 刷新）
        card = tk.Frame(w, bg=BG2, padx=12, pady=8, highlightbackground="#3a3f63", highlightthickness=1)
        card.pack(fill="x", pady=(0, 8))
        tk.Label(card, text="当前模式 · 实时", bg=BG2, fg=DIM, font=("Microsoft YaHei UI", 8)).pack(anchor="w")
        self.lbl_mode = tk.Label(card, textvariable=self.v_status, bg=BG2, fg=FG, font=("Microsoft YaHei UI", 15, "bold"))
        self.lbl_mode.pack(anchor="w")
        self.lbl_power = tk.Label(card, textvariable=self.v_power, bg=BG2, fg=ACCENT, font=("Microsoft YaHei UI", 11, "bold"))
        self.lbl_power.pack(anchor="w", pady=(2, 0))
        self.lbl_gpu_power = tk.Label(card, textvariable=self.v_gpu_power, bg=BG2, fg=ACCENT, font=("Microsoft YaHei UI", 11, "bold"))
        self.lbl_gpu_power.pack(anchor="w")
        tk.Label(card, textvariable=self.v_detail, bg=BG2, fg=DIM, font=("Microsoft YaHei UI", 9), justify="left",
                 wraplength=int(440 * self.scale)).pack(anchor="w", pady=(2, 0))

        # big switch + one-click full power
        fr_switch = tk.Frame(w, bg=BG)
        fr_switch.pack(fill="x")
        self.btn_switch = tk.Button(fr_switch, text="一键开关", command=self._on_toggle, bg=BG2, fg=ACCENT,
                                    activebackground="#343850", activeforeground=ACCENT, relief="flat",
                                    font=("Microsoft YaHei UI", 12, "bold"), height=2, cursor="hand2")
        self.btn_switch.pack(side="left", fill="both", expand=True)
        self.btn_full = tk.Button(fr_switch, text="一键回满血", command=self._on_full_power, bg="#d9a441", fg="#171a2b",
                                  activebackground="#f2c35f", activeforeground="#171a2b", relief="flat",
                                  font=("Microsoft YaHei UI", 10, "bold"), padx=12, pady=4, cursor="hand2")
        self.btn_full.pack(side="right", fill="y", padx=(8, 0))

        # tiers
        fr_tier = tk.Frame(w, bg=BG)
        fr_tier.pack(fill="x", pady=(10, 0))
        tk.Label(fr_tier, text="手动档位（点选即生效）", bg=BG, fg=DIM, font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        self.v_tier = tk.IntVar(value=int(self.engine.cfg["manual_tier"]))
        row = tk.Frame(fr_tier, bg=BG)
        row.pack(fill="x", pady=2)
        self.tier_buttons = []
        for t in self.engine.cfg["tiers"]:
            rb = tk.Radiobutton(row, text=f"{t['name']}\n≤{t['fan_cap_rpm']} RPM", value=int(t["id"]), variable=self.v_tier,
                                command=lambda: self.engine.set_manual_tier(self.v_tier.get()), indicatoron=False,
                                bg=BG2, fg=FG, selectcolor="#3a3f63", activebackground="#343850", activeforeground=FG,
                                font=("Microsoft YaHei UI", 9), relief="flat", padx=4, pady=6, cursor="hand2")
            rb.pack(side="left", fill="x", expand=True, padx=2)
            self.tier_buttons.append(rb)

        # night schedule
        try:
            style = ttk.Style()
            style.configure("NightWatch.TCombobox", fieldbackground=FIELD_BG, background=FIELD_BG,
                            foreground=FIELD_FG, arrowcolor=FIELD_FG)
            style.map("NightWatch.TCombobox", fieldbackground=[("readonly", FIELD_BG)],
                      foreground=[("readonly", FIELD_FG)])
        except Exception:
            pass
        fr_n = tk.LabelFrame(w, text=" 夜间时段（到点自动进入指定档位） ", bg=BG, fg=DIM, font=("Microsoft YaHei UI", 9))
        fr_n.pack(fill="x", pady=(10, 0))
        self.v_night_en = tk.BooleanVar(value=bool(self.engine.cfg["night"]["enabled"]))
        tk.Checkbutton(fr_n, text="启用夜间自动", variable=self.v_night_en, command=self._on_night_change, bg=BG, fg=FG,
                       selectcolor=BG2, activebackground=BG, activeforeground=FG, font=("Microsoft YaHei UI", 9)).grid(row=0, column=0, sticky="w")
        tk.Label(fr_n, text="开始", bg=BG, fg=DIM).grid(row=1, column=0, sticky="e")
        self.e_start = tk.Entry(fr_n, width=7, bg=FIELD_BG, fg=FIELD_FG, insertbackground=FIELD_FG, relief="flat",
                                justify="center", highlightthickness=1, highlightbackground=FIELD_BORDER, highlightcolor=ACCENT)
        self.e_start.insert(0, self.engine.cfg["night"]["start"])
        self.e_start.grid(row=1, column=1, padx=4, pady=3, ipady=2)
        tk.Label(fr_n, text="结束", bg=BG, fg=DIM).grid(row=1, column=2, sticky="e")
        self.e_end = tk.Entry(fr_n, width=7, bg=FIELD_BG, fg=FIELD_FG, insertbackground=FIELD_FG, relief="flat",
                              justify="center", highlightthickness=1, highlightbackground=FIELD_BORDER, highlightcolor=ACCENT)
        self.e_end.insert(0, self.engine.cfg["night"]["end"])
        self.e_end.grid(row=1, column=3, padx=4, pady=3, ipady=2)
        tk.Label(fr_n, text="档位", bg=BG, fg=DIM).grid(row=1, column=4, sticky="e")
        tiers = self.engine.cfg["tiers"]
        self.cb_night_tier = ttk.Combobox(fr_n, width=14, state="readonly", style="NightWatch.TCombobox",
                                          foreground=FIELD_FG, values=[f"{t['id']}: {t['name']}" for t in tiers])
        cur_idx = next((i for i, t in enumerate(tiers) if int(t["id"]) == int(self.engine.cfg["night"]["tier"])), 0)
        self.cb_night_tier.current(cur_idx)
        self.cb_night_tier.grid(row=1, column=5, padx=4)
        tk.Button(fr_n, text="应用", command=self._on_night_change, bg=FIELD_BG, fg=FIELD_FG,
                  activebackground=FIELD_ACTIVE_BG, activeforeground=FIELD_FG, relief="flat",
                  padx=10, pady=2, cursor="hand2").grid(row=1, column=6, padx=4)
        tk.Label(w, textvariable=self.v_night, bg=BG, fg=DIM, font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(2, 0))

        # battery
        fr_b = tk.LabelFrame(w, text=" 电池养护 ", bg=BG, fg=DIM, font=("Microsoft YaHei UI", 9))
        fr_b.pack(fill="x", pady=(10, 0))
        self.v_batt_en = tk.BooleanVar(value=bool(self.engine.cfg["battery"]["conservation"]))
        tk.Checkbutton(fr_b, text="插电时启用养护模式（充到约 80% 停止）", variable=self.v_batt_en, command=self._on_batt_change,
                       bg=BG, fg=FG, selectcolor=BG2, activebackground=BG, activeforeground=FG, font=("Microsoft YaHei UI", 9)).grid(row=0, column=0, columnspan=4, sticky="w")
        tk.Label(fr_b, text="低电量提醒阈值 %", bg=BG, fg=DIM).grid(row=1, column=0, sticky="w")
        self.e_low = tk.Entry(fr_b, width=5, bg=FIELD_BG, fg=FIELD_FG, insertbackground=FIELD_FG, relief="flat",
                              justify="center", highlightthickness=1, highlightbackground=FIELD_BORDER, highlightcolor=ACCENT)
        self.e_low.insert(0, str(self.engine.cfg["battery"]["low_percent"]))
        self.e_low.grid(row=1, column=1, sticky="w", padx=4, ipady=2)
        tk.Button(fr_b, text="应用", command=self._on_batt_change, bg=FIELD_BG, fg=FIELD_FG,
                  activebackground=FIELD_ACTIVE_BG, activeforeground=FIELD_FG, relief="flat",
                  padx=10, pady=2, cursor="hand2").grid(row=1, column=2, sticky="w", padx=4)
        tk.Label(w, textvariable=self.v_batt, bg=BG, fg=DIM, font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(4, 0))

        # sensor line
        tk.Label(w, textvariable=self.v_sensor, bg=BG, fg=FG, font=("Consolas", 10)).pack(anchor="w", pady=(8, 0))

        # buttons
        fr_btn = tk.Frame(w, bg=BG)
        fr_btn.pack(fill="x", pady=(10, 0))
        tk.Button(fr_btn, text="进阶设置（各档功耗/转速）…", command=self.show_settings, bg=BG2, fg=FG, relief="flat", padx=10, pady=4).pack(side="left")
        self.btn_restore = tk.Button(fr_btn, text="回出厂设置", command=self._on_restore, bg="#5a2d2d", fg="#ffd9d9", relief="flat", padx=10, pady=4)
        self.btn_restore.pack(side="right")

        # log
        self.txt_log = tk.Text(w, height=7, width=66, bg="#12131d", fg=DIM, relief="flat", font=("Consolas", 9), state="disabled")
        self.txt_log.pack(fill="both", expand=True, pady=(10, 0))

    def _on_toggle(self):
        if self.engine.read_only:
            return
        try:
            self.engine.toggle()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("一键开关失败", f"切换失败：{e}", parent=self.panel or self.root)
            return
        self._refresh_panel(self.engine.status())

    def _on_full_power(self):
        if self.engine.read_only:
            return
        try:
            self.engine.full_power()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("一键回满血失败", f"切到五档满血失败：{e}", parent=self.panel or self.root)
            return
        self._refresh_panel(self.engine.status())

    def _dialog_parent(self):
        try:
            if self.panel is not None and self.panel.winfo_exists() and self.panel.winfo_viewable():
                return self.panel
        except Exception:
            pass
        return self.root

    def _on_restore(self):
        if self.engine.read_only:
            return
        try:
            ok = messagebox.askyesno("回出厂设置", "将关闭夜间自动与静音开关，并把 CPU/GPU 功耗、温度墙恢复为出厂默认，确定吗？", parent=self._dialog_parent())
            if not ok:
                return
            self.engine.restore_full()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("回出厂设置失败", f"恢复出厂设置失败：{e}", parent=self._dialog_parent())
            return
        if self.panel is not None and self.panel.winfo_exists():
            self._refresh_panel(self.engine.status())

    def _sync_night_widgets_from_cfg(self, force_entries: bool = False):
        n = self.engine.cfg["night"]
        try:
            self.v_night_en.set(bool(n.get("enabled", False)))
        except Exception:
            pass
        if force_entries:
            try:
                self.e_start.delete(0, "end")
                self.e_start.insert(0, n.get("start", "23:00"))
                self.e_end.delete(0, "end")
                self.e_end.insert(0, n.get("end", "07:00"))
                tiers = self.engine.cfg["tiers"]
                idx = next((i for i, t in enumerate(tiers) if int(t["id"]) == int(n.get("tier", 1))), 0)
                self.cb_night_tier.current(idx)
            except Exception:
                pass

    def _on_night_change(self):
        s_raw = self.e_start.get().strip()
        e_raw = self.e_end.get().strip()
        try:
            s, e = validate_night_window(s_raw, e_raw)
        except ValueError as exc:
            messagebox.showerror("时间设置错误", str(exc), parent=self.panel or self.root)
            self._sync_night_widgets_from_cfg(force_entries=True)
            return
        # 规范化为 HH:MM（例如 7:5 -> 07:05），避免显示与保存不一致
        for entry, val in ((self.e_start, s), (self.e_end, e)):
            entry.delete(0, "end")
            entry.insert(0, val)
        sel = self.cb_night_tier.current()
        tiers = self.engine.cfg["tiers"]
        tier = int(tiers[sel]["id"]) if 0 <= sel < len(tiers) else int(self.engine.cfg["night"]["tier"])
        try:
            self.engine.set_night(enabled=self.v_night_en.get(), start=s, end=e, tier=tier)
        except Exception as exc:
            messagebox.showerror("保存失败", f"夜间设置保存失败：{exc}", parent=self.panel or self.root)
            self._sync_night_widgets_from_cfg(force_entries=True)
            return
        self.v_night.set(("夜间自动：已启用 " if self.engine.cfg["night"]["enabled"] else "夜间自动：未启用 ")
                         + f"{s} – {e} → 档位 {tier}")

    def _on_batt_change(self):
        raw = self.e_low.get().strip()
        try:
            val = int(raw)
            if not (5 <= val <= 50):
                raise ValueError("range")
        except ValueError:
            messagebox.showerror("输入错误", "低电量提醒阈值应为 5–50 的整数", parent=self.panel or self.root)
            b = self.engine.cfg["battery"]
            self.v_batt_en.set(bool(b.get("conservation", False)))
            self.e_low.delete(0, "end")
            self.e_low.insert(0, str(b.get("low_percent", 20)))
            return
        with self.engine.lock:
            b = self.engine.cfg["battery"]
            old_cons, old_low = b.get("conservation"), b.get("low_percent")
            b["conservation"] = bool(self.v_batt_en.get())
            b["low_percent"] = val
            try:
                save_config(self.engine.cfg)
            except Exception as exc:
                b["conservation"], b["low_percent"] = old_cons, old_low
                self.v_batt_en.set(bool(old_cons))
                self.e_low.delete(0, "end")
                self.e_low.insert(0, str(old_low))
                messagebox.showerror("保存失败", f"电池设置保存失败：{exc}", parent=self.panel or self.root)
                return
        self.e_low.delete(0, "end")
        self.e_low.insert(0, str(val))

    # ------------------------------------------------------------------ floating one-click switch
    def _start_switch(self):
        if not self.engine.cfg.get("ui", {}).get("floating_switch", True):
            return
        self._create_switch_window()

    def _create_switch_window(self):
        if self.switch_win is not None and self.switch_win.winfo_exists():
            return
        w = tk.Toplevel(self.root)
        self.switch_win = w
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg=BG2, highlightthickness=1, highlightbackground="#4a5070")
        s = self.scale
        W, H = int(round(168 * s)), int(round(90 * s))
        sw, sh = W, H
        try:
            sw = int(w.winfo_screenwidth())
            sh = int(w.winfo_screenheight())
        except Exception:
            pass
        cx = self.engine.cfg["ui"].get("switch_x")
        cy = self.engine.cfg["ui"].get("switch_y")
        x = int(cx) if cx is not None else sw - int(round(260 * s))
        y = int(cy) if cy is not None else sh - int(round(140 * s))
        # 夹回当前虚拟桌面可见范围，避免换分辨率/拔显示器后悬浮窗停在屏幕外找不到
        try:
            vx, vy = int(w.winfo_vrootx()), int(w.winfo_vrooty())
            vw, vh = int(w.winfo_vrootwidth()), int(w.winfo_vrootheight())
        except Exception:
            vx, vy, vw, vh = 0, 0, sw, sh

        def clamp_pos(px, py):
            return (max(vx, min(int(px), vx + max(0, vw - W))),
                    max(vy, min(int(py), vy + max(0, vh - H))))

        x, y = clamp_pos(x, y)
        w.geometry(f"{W}x{H}+{x}+{y}")
        cv = tk.Canvas(w, width=W, height=H, bg=BG2, highlightthickness=0, cursor="hand2")
        cv.pack(fill="both", expand=True)
        self._sw_canvas = cv
        self._sw_drag = {"x": 0, "y": 0, "moved": False, "press_x": 0, "press_y": 0, "cur": (x, y)}
        self._sw_threshold = max(4, int(round(4 * s)))

        def press(ev):
            self._sw_drag = {"x": ev.x_root - w.winfo_x(), "y": ev.y_root - w.winfo_y(), "moved": False,
                             "press_x": ev.x_root, "press_y": ev.y_root, "cur": (w.winfo_x(), w.winfo_y())}

        def motion(ev):
            d = self._sw_drag
            if not d.get("moved"):
                if max(abs(ev.x_root - d["press_x"]), abs(ev.y_root - d["press_y"])) < self._sw_threshold:
                    return  # 手抖/轻点不算拖动，避免误点被当成拖拽而不切换
                d["moved"] = True
            nx, ny = ev.x_root - d["x"], ev.y_root - d["y"]
            nx, ny = clamp_pos(nx, ny)
            d["cur"] = (nx, ny)
            w.geometry(f"+{nx}+{ny}")

        def release(ev):
            d = self._sw_drag
            if d.get("moved"):
                # 用拖动时算出的目标坐标保存（w.winfo_x() 在 Tk 处理几何请求前仍是旧值）
                px, py = d.get("cur") or (ev.x_root - d["x"], ev.y_root - d["y"])
                px, py = clamp_pos(px, py)
                with self.engine.lock:
                    old = (self.engine.cfg["ui"].get("switch_x"), self.engine.cfg["ui"].get("switch_y"))
                    self.engine.cfg["ui"]["switch_x"] = int(px)
                    self.engine.cfg["ui"]["switch_y"] = int(py)
                    try:
                        save_config(self.engine.cfg)
                    except Exception as exc:  # noqa: BLE001
                        self.engine.cfg["ui"]["switch_x"], self.engine.cfg["ui"]["switch_y"] = old
                        self.engine._warn_throttled("ui_sw_save", f"悬浮窗位置保存失败：{exc}")
            else:
                if self.engine.read_only:
                    return
                try:
                    self.engine.toggle()
                except Exception as exc:  # noqa: BLE001
                    self.engine._warn_throttled("ui_sw_toggle", f"悬浮窗一键开关失败：{exc}")
                try:
                    self._refresh_panel(self.engine.status()) if self.panel is not None and self.panel.winfo_exists() and self.panel.winfo_viewable() else None
                except Exception:
                    pass

        cv.bind("<ButtonPress-1>", press)
        cv.bind("<B1-Motion>", motion)
        cv.bind("<ButtonRelease-1>", release)
        self._sw_handlers = (press, motion, release)
        self._draw_switch(self.engine.engaged, None, self._cpu_power_w, self._gpu_power_w,
                          read_only=self.engine.read_only)

    def _draw_switch(self, engaged: bool, label: str | None = None, power_w: float | None = None,
                     gpu_power_w: float | None = None, read_only: bool = False):
        cv = getattr(self, "_sw_canvas", None)
        if cv is None or not cv.winfo_exists():
            return
        cv.delete("all")
        s = self.scale
        r = lambda *vals: tuple(v * s for v in vals)  # noqa: E731
        if read_only:
            col = "#6b7086"
            icon = "!"
            title = "只读模式"
            subtitle = "未写入硬件 · 仅显示读数"
        else:
            col = GREEN if engaged else "#6b7086"
            icon = "✓" if engaged else "☾"
            title = (label or "夜间静音") if engaged else (label or "出厂默认")
            subtitle = "已开启 · 点击关闭" if engaged else "未启用 · 点击开启"
        # pill switch（坐标为 168x90 基准，按缩放倍数放大）
        cv.create_oval(*r(12, 12, 40, 40), fill=col, outline="")
        cv.create_text(*r(26, 26), text=icon, fill="#10131f", font=("Segoe UI Symbol", 11, "bold"))
        cv.create_text(*r(48, 17), text=title, anchor="w", fill=FG, font=("Microsoft YaHei UI", 10, "bold"))
        cv.create_text(*r(48, 33), text=subtitle, anchor="w", fill=DIM, font=("Microsoft YaHei UI", 8))
        cv.create_line(*r(12, 45, 156, 45), fill="#3a3f63", width=1)
        cv.create_text(*r(48, 56), text=format_cpu_power(power_w, short=True), anchor="w", fill=ACCENT,
                       font=("Microsoft YaHei UI", 9, "bold"))
        cv.create_text(*r(48, 72), text=format_gpu_power(gpu_power_w, short=True), anchor="w", fill=ACCENT,
                       font=("Microsoft YaHei UI", 9, "bold"))

    def _toggle_switch_window(self):
        if self.switch_win is not None and self.switch_win.winfo_exists():
            self.switch_win.destroy()
            self.switch_win = None
        else:
            self._create_switch_window()

    # ------------------------------------------------------------------ advanced settings window
    def show_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.deiconify(); self.settings_win.lift(); return
        w = tk.Toplevel(self.root)
        self._apply_window_icon(w)
        self.settings_win = w
        w.title("守夜人 · 进阶设置")
        w.configure(bg=BG, padx=12, pady=10)
        w.protocol("WM_DELETE_WINDOW", w.withdraw)
        tk.Label(w, text="各档参数（数值会被硬件范围自动夹取）。风扇目标转速是验收线：引擎会降功耗把风扇压到该转速以下，温度达到护栏时优先降温。CPU 限频/限核列由 Windows 电源计划执行，0=不限制；限核 50=停一半核心（本机 18→9），设置 0 并保存即可撤销。",
                 bg=BG, fg=DIM, wraplength=int(860 * self.scale), justify="left", font=("Microsoft YaHei UI", 9)).grid(row=0, column=0, columnspan=12, sticky="w", pady=(0, 8))
        heads = ["档位", "风扇≤RPM", "PL1长时W", "PL2短时W", "CPU峰值W", "CPU护栏℃", "GPU TGP W", "GPU护栏℃", "CPU温度墙", "GPU温度墙", "CPU限频MHz(0不限)", "CPU限核%(0不限)"]
        for j, h in enumerate(heads):
            tk.Label(w, text=h, bg=BG, fg=ACCENT, font=("Microsoft YaHei UI", 9, "bold")).grid(row=1, column=j, padx=3, pady=2)
        self._set_entries = {}
        for i, t in enumerate(self.engine.cfg["tiers"]):
            r = i + 2
            tk.Label(w, text=t["name"], bg=BG, fg=FG, font=("Microsoft YaHei UI", 9)).grid(row=r, column=0, sticky="w", padx=3, pady=3)
            keys = ["fan_cap_rpm", "cpu_pl1", "cpu_pl2", "cpu_peak", "cpu_guard", "gpu_tgp", "gpu_guard", "cpu_temp_limit", "gpu_temp_limit", "cpu_max_freq_mhz", "cpu_max_cores_pct"]
            self._set_entries[int(t["id"])] = {}
            for j, k in enumerate(keys, start=1):
                e = tk.Entry(w, width=7, bg=BG2, fg=FG, insertbackground=FG, relief="flat", justify="center")
                e.insert(0, str(t.get(k, "")))
                e.grid(row=r, column=j, padx=3, pady=3)
                self._set_entries[int(t["id"])][k] = e
        tk.Label(w, text="范围：PL1 40–105 · PL2 60–125 · 峰值 60–271 · TGP 45–115 · CPU温度墙 85–103 · GPU温度墙 75–87（℃）· CPU限频 400–5000 或 0=不限 · CPU限核 50–99 或 0=不限（50=停一半核）",
                 bg=BG, fg=DIM, font=("Microsoft YaHei UI", 8)).grid(row=7, column=0, columnspan=12, sticky="w", pady=(6, 0))
        bar = tk.Frame(w, bg=BG)
        bar.grid(row=8, column=0, columnspan=12, sticky="e", pady=(8, 0))
        tk.Button(bar, text="保存并立即生效", command=self._save_settings, bg="#2e5a44", fg="#d8ffe9", relief="flat", padx=12, pady=4).pack(side="right")
        tk.Button(bar, text="关闭", command=w.withdraw, bg=BG2, fg=FG, relief="flat", padx=12, pady=4).pack(side="right", padx=6)

    def _save_settings(self):
        parsed = []
        errors = []
        for t in self.engine.cfg["tiers"]:
            tid = int(t["id"])
            vals = {}
            for k, e in self._set_entries[tid].items():
                raw = e.get().strip()
                try:
                    vals[k] = int(float(raw))
                except Exception:
                    errors.append(f"{t['name']} · {k}：{raw!r} 不是有效数字")
            parsed.append((t, vals))
        if errors:
            messagebox.showerror("输入格式错误", "以下参数不是有效数字，未保存任何修改：\n" + "\n".join(errors[:8]),
                                 parent=self.settings_win)
            return
        new_tiers = [clamp_tier({**t, **vals}) for t, vals in parsed]
        try:
            self.engine.update_tiers(new_tiers)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("保存失败", f"各档参数保存失败，未保存任何修改：{exc}", parent=self.settings_win)
            self._reload_settings_entries()
            return
        self._reload_settings_entries()
        messagebox.showinfo("已保存", "各档参数已保存；若当前正处于档位模式，将按新档位重新应用。", parent=self.settings_win)
        # 后台线程重新下发（helper 调用可能耗时数秒，不能卡住 Tk 主线程）
        if self.engine.engaged and self.engine.active_tier_id is not None:
            threading.Thread(target=self._reapply_after_settings, daemon=True).start()

    def _reload_settings_entries(self):
        if not getattr(self, "_set_entries", None):
            return
        for t in self.engine.cfg["tiers"]:
            entries = self._set_entries.get(int(t["id"])) or {}
            for k, e in entries.items():
                try:
                    e.delete(0, "end")
                    e.insert(0, str(t.get(k, "")))
                except Exception:
                    pass

    def _reapply_after_settings(self):
        try:
            self.engine.reapply_active_tier(reason="设置已更新")
        except Exception as exc:  # noqa: BLE001
            self.engine._warn_throttled("ui_reapply", f"按新档位重新应用失败：{exc}")

    # ------------------------------------------------------------------ periodic refresh
    def _sample_cpu_power(self):
        """每秒采样一次 CPU 封装功率；偶发失败保留上次值，连续失败 3 次显示 -- W。"""
        if self._power_reader is None:
            return
        try:
            w = self._power_reader.read_w()
        except Exception:
            w = None
        if w is not None:
            self._cpu_power_w = w
            self._power_miss = 0
        else:
            self._power_miss += 1
            if self._power_miss >= 3:
                self._cpu_power_w = None

    def _sample_gpu_power(self):
        """每秒采样一次 GPU 功率；偶发失败保留上次值，连续失败 3 次显示 -- W。"""
        if self._gpu_power_reader is None:
            return
        try:
            w = self._gpu_power_reader.read_w()
        except Exception:
            w = None
        if w is not None:
            self._gpu_power_w = w
            self._gpu_power_miss = 0
        else:
            self._gpu_power_miss += 1
            if self._gpu_power_miss >= 3:
                self._gpu_power_w = None

    def _refresh(self):
        try:
            self._sample_cpu_power()
            self._sample_gpu_power()
            st = self.engine.status()
            self._refresh_icon(bool(st["engaged"]), st.get("tier_name") if st.get("engaged") else None)
            if self.switch_win is not None and self.switch_win.winfo_exists():
                self._draw_switch(bool(st["engaged"]), st.get("tier_name") if st.get("engaged") else None,
                                  self._cpu_power_w, self._gpu_power_w, read_only=bool(st.get("read_only")))
            if self.panel is not None and self.panel.winfo_exists() and self.panel.winfo_viewable():
                self._refresh_panel(st)
        except Exception as e:  # noqa: BLE001
            try:
                self.engine._warn_throttled("ui_refresh", f"界面刷新异常：{e}")
            except Exception:
                pass
        try:
            self.root.after(1000, self._refresh)
        except Exception:
            pass

    def _refresh_panel(self, st: dict):
        d = describe_mode(st)
        self.v_status.set(d["title"])
        self.v_detail.set(d["sub"])
        if hasattr(self, "v_power"):
            self.v_power.set(format_cpu_power(self._cpu_power_w))
        if hasattr(self, "v_gpu_power"):
            self.v_gpu_power.set(format_gpu_power(self._gpu_power_w))
        try:
            self.lbl_mode.configure(fg=d["color"])
        except Exception:
            pass
        ro = bool(st.get("read_only"))
        if ro:
            self.btn_switch.configure(text="只读模式（未写入硬件）", bg=BG2, fg=DIM, state="disabled")
            self.btn_full.configure(state="disabled")
            self.btn_restore.configure(state="disabled")
            for rb in getattr(self, "tier_buttons", []):
                rb.configure(state="disabled")
        else:
            self.btn_switch.configure(state="normal")
            self.btn_full.configure(state="normal")
            self.btn_restore.configure(state="normal")
            for rb in getattr(self, "tier_buttons", []):
                rb.configure(state="normal")
            if st["engaged"]:
                if st.get("night_active") and not st.get("switch_on"):
                    self.btn_switch.configure(text="点击关闭（关闭夜间自动并恢复默认）", bg="#274d3b", fg="#d8ffe9")
                else:
                    self.btn_switch.configure(text="点击关闭（恢复出厂默认）", bg="#274d3b", fg="#d8ffe9")
            else:
                self.btn_switch.configure(text="一键开启（按手动档位生效）", bg=BG2, fg=ACCENT)
        try:
            self.v_tier.set(int(st["manual_tier"]))
        except Exception:
            pass
        n = st["night"]
        # 托盘或 IPC 改动夜间开关后，主面板控件同步，避免复选框与引擎状态不一致
        self._sync_night_widgets_from_cfg()
        try:
            focus = self.panel.focus_get() if self.panel is not None else None
        except Exception:
            focus = None
        if focus not in (self.e_start, self.e_end):
            if self.e_start.get().strip() != n["start"]:
                self.e_start.delete(0, "end"); self.e_start.insert(0, n["start"])
            if self.e_end.get().strip() != n["end"]:
                self.e_end.delete(0, "end"); self.e_end.insert(0, n["end"])
        self.v_night.set(("夜间自动：已启用 " if n["enabled"] else "夜间自动：未启用 ") + f"{n['start']} – {n['end']} → 档位 {n['tier']}" + ("　★ 当前在时段内" if st["night_active"] else ""))
        b = st["battery"]
        pct = b.get("percent")
        ac = "插电" if b.get("ac") else ("电池供电" if b.get("ac") is False else "未知")
        mode = st.get("batt_charge_mode") or "未读取"
        want = "养护模式" if st.get("battery_cfg", {}).get("conservation") else "普通充电"
        self.v_batt.set(f"电量 {pct if pct is not None else '?'}% · {ac} · 充电模式：{mode}（目标：{want}）")
        self.v_sensor.set(f"CPU {st.get('cpuTemp')}℃  GPU {st.get('gpuTemp')}℃  |  风扇 CPU {st.get('cpuFan')} / GPU {st.get('gpuFan')} RPM  |  PL1 {st.get('cpuPl1')}W  PL2 {st.get('cpuPl2')}W  TGP {st.get('gpuTgp')}W  模式 {st.get('smartFanMode')}" + ("  （刷新中…）" if st.get("stale") else ""))
        logs = list(self.engine.logs)[-9:]
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.insert("end", "\n".join(logs))
        self.txt_log.configure(state="disabled")
        self.txt_log.see("end")

    # ------------------------------------------------------------------ lifecycle
    def quit_app(self):
        try:
            if self.engine.engaged:
                try:
                    self.engine._disengage("退出程序")
                except Exception as e:  # noqa: BLE001
                    try:
                        self.engine.log(f"退出时恢复出厂功耗基线失败：{e}", "WARN")
                    except Exception:
                        pass
            try:
                self.engine.stop()
            except Exception:
                pass
        finally:
            try:
                if self._power_reader is not None:
                    self._power_reader.close()
            except Exception:
                pass
            try:
                if self._gpu_power_reader is not None:
                    self._gpu_power_reader.close()
            except Exception:
                pass
            try:
                if self._icon is not None:
                    self._icon.stop()
            except Exception:
                pass
            self.root.quit()
            self.root.destroy()

    def run(self):
        self.root.mainloop()