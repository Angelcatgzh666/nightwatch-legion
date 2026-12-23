# -*- coding: utf-8 -*-
"""Tests for real-time CPU/GPU power display (PDH + NVML readers, main panel, floating switch). No hardware writes."""
import copy
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import nightwatch.config as CFG  # noqa: E402
import nightwatch.controller as C  # noqa: E402
import nightwatch.power as P  # noqa: E402
import nightwatch.ui as UI  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_test_power_"))
C.LOG_FILE = TMP / "test.log"
C.save_config = lambda cfg: None
UI.NightWatchUI._build_tray = lambda self: None

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + detail) if detail and not ok else ""))


# T1-T6 formatters
check("T1 CPU formatter normal", P.format_cpu_power(28.44) == "CPU 实时功率 28.4 W", P.format_cpu_power(28.44))
check("T2 CPU formatter unavailable", P.format_cpu_power(None) == "CPU 实时功率 -- W", P.format_cpu_power(None))
check("T3 CPU formatter short", P.format_cpu_power(28.44, short=True) == "CPU 功率 28.4 W",
      P.format_cpu_power(28.44, short=True))
check("T4 GPU formatter normal", P.format_gpu_power(15.26) == "GPU 实时功率 15.3 W", P.format_gpu_power(15.26))
check("T5 GPU formatter unavailable", P.format_gpu_power(None) == "GPU 实时功率 -- W", P.format_gpu_power(None))
check("T6 GPU formatter short", P.format_gpu_power(15.26, short=True) == "GPU 功率 15.3 W",
      P.format_gpu_power(15.26, short=True))

# T7 invalid CPU counter path degrades to None
bad = P.CpuPowerReader(counter_path=r"\NightWatchNoSuchCounter\Power")
check("T7 missing CPU counter returns None", bad.read_w() is None, repr(bad.read_w()))
bad.close()

# T8-T9 real readers return plausible wattages (read-only)
cpu = P.CpuPowerReader()
cpu_val = cpu.read_w()
if cpu_val is None and sys.platform == "win32":
    time.sleep(1.05)
    cpu_val = cpu.read_w()
cpu.close()
check("T8 real CPU PDH reading plausible", sys.platform != "win32" or (cpu_val is not None and 0.0 <= cpu_val < 400.0),
      repr(cpu_val))
print(f"INFO real CPU package power = {cpu_val} W")

gpu = P.GpuPowerReader()
gpu_val = gpu.read_w()
gpu.close()
check("T9 real GPU NVML reading plausible", sys.platform != "win32" or (gpu_val is not None and 0.0 <= gpu_val < 300.0),
      repr(gpu_val))
print(f"INFO real GPU power = {gpu_val} W")


class _FakeCpuReader:
    value = 42.34
    closed = False
    raise_on_read = False

    def __init__(self):
        pass

    def read_w(self):
        if _FakeCpuReader.raise_on_read:
            raise RuntimeError("simulated CPU PDH failure")
        return _FakeCpuReader.value

    def close(self):
        _FakeCpuReader.closed = True


class _FakeGpuReader:
    value = 12.34
    closed = False
    raise_on_read = False

    def __init__(self):
        pass

    def read_w(self):
        if _FakeGpuReader.raise_on_read:
            raise RuntimeError("simulated NVML failure")
        return _FakeGpuReader.value

    def close(self):
        _FakeGpuReader.closed = True


UI.CpuPowerReader = _FakeCpuReader
UI.GpuPowerReader = _FakeGpuReader
eng = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
eng.cfg["night"] = {"enabled": True, "start": "23:00", "end": "07:00", "tier": 1}
app = UI.NightWatchUI(eng)
app.show_panel()
app.root.update_idletasks()

# T10 main panel shows initial CPU and GPU power
check("T10 panel initial power", app.v_power.get() == "CPU 实时功率 42.3 W"
      and app.v_gpu_power.get() == "GPU 实时功率 12.3 W",
      f"{app.v_power.get()} / {app.v_gpu_power.get()}")

# T11-T12 refresh updates panel and floating window
_FakeCpuReader.value = 55.56
_FakeGpuReader.value = 23.46
app._sample_cpu_power()
app._sample_gpu_power()
app._refresh_panel(eng.status())
app._draw_switch(bool(eng.engaged), None, app._cpu_power_w, app._gpu_power_w)
texts = [app._sw_canvas.itemcget(i, "text") for i in app._sw_canvas.find_all() if app._sw_canvas.type(i) == "text"]
check("T11 panel refresh updates CPU & GPU", app.v_power.get() == "CPU 实时功率 55.6 W"
      and app.v_gpu_power.get() == "GPU 实时功率 23.5 W",
      f"{app.v_power.get()} / {app.v_gpu_power.get()}")
check("T12 floating window shows CPU & GPU", any(t == "CPU 功率 55.6 W" for t in texts)
      and any(t == "GPU 功率 23.5 W" for t in texts), repr(texts))
canvas_h = int(float(app._sw_canvas.cget("height")))
check("T13 floating window height for 4 lines", canvas_h == int(round(90 * app.scale)), str(canvas_h))

# T14 unavailable shows -- W for both and does not throw
_FakeCpuReader.value = None
_FakeGpuReader.value = None
for _ in range(3):
    app._sample_cpu_power()
    app._sample_gpu_power()
app._refresh_panel(eng.status())
app._draw_switch(bool(eng.engaged), None, app._cpu_power_w, app._gpu_power_w)
texts2 = [app._sw_canvas.itemcget(i, "text") for i in app._sw_canvas.find_all() if app._sw_canvas.type(i) == "text"]
check("T14 unavailable shows -- W", app.v_power.get() == "CPU 实时功率 -- W"
      and app.v_gpu_power.get() == "GPU 实时功率 -- W"
      and any(t == "CPU 功率 -- W" for t in texts2)
      and any(t == "GPU 功率 -- W" for t in texts2),
      f"{app.v_power.get()} / {app.v_gpu_power.get()} / {texts2}")

# T15 reader exceptions hidden
_FakeCpuReader.raise_on_read = True
_FakeGpuReader.raise_on_read = True
try:
    for _ in range(3):
        app._sample_cpu_power()
        app._sample_gpu_power()
    app._refresh_panel(eng.status())
    ok_exc = app.v_power.get() == "CPU 实时功率 -- W" and app.v_gpu_power.get() == "GPU 实时功率 -- W"
except Exception as exc:  # noqa: BLE001
    ok_exc = False
    print("EXC", exc)
_FakeCpuReader.raise_on_read = False
_FakeGpuReader.raise_on_read = False
check("T15 reader exceptions hidden", ok_exc, f"{app.v_power.get()} / {app.v_gpu_power.get()}")

# T16 quit closes both handles
_FakeCpuReader.closed = False
_FakeGpuReader.closed = False
app.engine.stop = lambda: None
try:
    app.quit_app()
except Exception as exc:  # noqa: BLE001
    print("quit ex", exc)
check("T16 quit closes CPU & GPU readers", _FakeCpuReader.closed and _FakeGpuReader.closed)

ok = all(p for _, p, _ in results)
print(f"{sum(1 for _, p, _ in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)