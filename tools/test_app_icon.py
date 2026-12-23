# -*- coding: utf-8 -*-
"""Tests for the NightWatch application / taskbar icon (assets + Tk binding). No hardware writes."""
import ctypes
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

import nightwatch.config as CFG  # noqa: E402
import nightwatch.controller as C  # noqa: E402
import nightwatch.ui as UI  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_test_icon_"))
C.LOG_FILE = TMP / "test.log"
C.save_config = lambda cfg: None
UI.NightWatchUI._build_tray = lambda self: None

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + detail) if detail and not ok else ""))


PNG = ROOT / "assets" / "nightwatch.png"
ICO = ROOT / "assets" / "nightwatch.ico"

# T1 master PNG exists and is 1024 RGBA
ok = PNG.exists()
img = Image.open(PNG).convert("RGBA") if ok else None
check("T1 master PNG exists and is 1024 RGBA",
      ok and img.size == (1024, 1024) and img.mode == "RGBA",
      f"{PNG} size={getattr(img, 'size', None)} mode={getattr(img, 'mode', None)}")

# T2 transparent border is clean (no residual watermark pixels outside the badge)
if img is not None:
    a = img.getchannel("A")
    border_max = max(
        a.crop((0, 0, 1024, 24)).getextrema()[1],
        a.crop((0, 1000, 1024, 1024)).getextrema()[1],
        a.crop((0, 0, 24, 1024)).getextrema()[1],
        a.crop((1000, 0, 1024, 1024)).getextrema()[1],
    )
    corners = [img.getpixel(p)[3] for p in ((0, 0), (1023, 0), (0, 1023), (1023, 1023))]
else:
    border_max, corners = 255, []
check("T2 transparent border clean", border_max == 0 and corners == [0, 0, 0, 0],
      f"border_max={border_max} corners={corners}")

# T3 multi-size ICO contains all Windows sizes
want = {(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)}
sizes = set(Image.open(ICO).info.get("sizes", set())) if ICO.exists() else set()
check("T3 ICO has 16-256 sizes", want.issubset(sizes), f"got={sorted(sizes)}")

# T4 icon path helper resolves to assets/nightwatch.ico
p = UI.app_icon_path()
check("T4 app_icon_path resolves", p == ICO and p.exists(), str(p))

# T5 process AppUserModelID can be set (avoids inheriting host taskbar identity)
check("T5 AppUserModelID set", UI.set_app_user_model_id() is True)

# T6 main panel wrapper receives non-zero big/small icon handles
eng = C.Engine(CFG.DEFAULT_CONFIG)
app = UI.NightWatchUI(eng)
app.show_panel()
app.root.update_idletasks()
handles = {}
if sys.platform == "win32":
    u = ctypes.windll.user32
    u.SendMessageW.restype = ctypes.c_void_p
    u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
    hwnd = app.panel.winfo_id()
    wrapper = u.GetParent(ctypes.c_void_p(hwnd))
    handles = {
        "big": int(u.SendMessageW(ctypes.c_void_p(wrapper), 0x7F, 1, None) or 0),
        "small": int(u.SendMessageW(ctypes.c_void_p(wrapper), 0x7F, 2, None) or 0),
    }
check("T6 main panel has icon handles",
      (not sys.platform == "win32") or (handles["big"] > 0 and handles["small"] > 0),
      repr(handles))

# T7 settings window also gets an icon handle
app.show_settings()
app.root.update_idletasks()
ok_settings = True
if sys.platform == "win32":
    u = ctypes.windll.user32
    u.SendMessageW.restype = ctypes.c_void_p
    u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
    w2 = app.settings_win.winfo_id()
    wrap2 = u.GetParent(ctypes.c_void_p(w2))
    ok_settings = int(u.SendMessageW(ctypes.c_void_p(wrap2), 0x7F, 1, None) or 0) > 0
check("T7 settings window has icon handle", ok_settings)

app.engine.stop = lambda: None
try:
    app.quit_app()
except Exception as exc:  # noqa: BLE001
    print("quit ex", exc)

ok = all(p for _, p, _ in results)
print(f"{sum(1 for _, p, _ in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)