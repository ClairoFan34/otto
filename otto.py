"""Otto: an image-based autoclicker

Finds a button on screen from a reference image and clicks it.
Optionally scrolls the page (for websites) to look for it.

Run:  python otto.py
Hotkeys (work even when the window isn't focused):
    F8  start / stop
    F9  stop
Fail-safe: slam the mouse into any screen corner to abort instantly.
"""
from __future__ import annotations

import json
import os
import platform
import queue
import random
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

# --- Make coordinates consistent on high-DPI Windows displays (must run before Tk) ---
if platform.system() == "Windows":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

import cv2
import numpy as np
import pyautogui
from PIL import Image, ImageTk

from matcher import ScreenGrabber, find_template, scale_list

try:
    from pynput import keyboard as pynput_keyboard
except Exception:  # pynput can fail on Wayland / headless
    pynput_keyboard = None

APP_DIR = Path(__file__).resolve().parent


def _data_dir() -> Path:
    """Where settings and captured images live.

    When running from source: next to the script. When packaged as an app:
    the normal per-user app-data folder (the app bundle itself is read-only).
    """
    if not getattr(sys, "frozen", False):
        return APP_DIR
    system = platform.system()
    if system == "Darwin":
        base = Path.home() / "Library" / "Application Support"
    elif system == "Windows":
        base = Path(os.environ.get("APPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / "Otto"
    d.mkdir(parents=True, exist_ok=True)
    return d


DATA_DIR = _data_dir()
TEMPLATE_DIR = DATA_DIR / "templates"
SETTINGS_FILE = DATA_DIR / "settings.json"

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.02

DEFAULTS = {
    "template_path": "",
    "confidence": 0.85,
    "interval": 1.0,
    "random_delay": False,
    "delay_min": 0.5,
    "delay_max": 2.0,
    "max_clicks": 0,
    "click_type": "left",
    "offset_x": 0,
    "offset_y": 0,
    "multi_scale": False,
    "grayscale": True,
    "monitor": 1,
    "scroll_enabled": True,
    "scroll_amount": 5,
    "max_scrolls": 15,
    "after_scroll_fail": "scroll back up and keep looking",
    "move_back": True,
}


def imread_unicode(path: str):
    """cv2.imread chokes on non-ASCII paths on Windows; this doesn't."""
    data = np.fromfile(path, dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_UNCHANGED)


def frames_similar(a: np.ndarray, b: np.ndarray, max_changed_px: int = 60) -> bool:
    """True when two screenshots are basically identical (the page didn't scroll).

    Counts pixels that changed noticeably, so even a sparse, mostly-white page
    that scrolled a little is detected as "moved".
    """
    if a is None or b is None or a.shape != b.shape:
        return False
    h, w = a.shape[:2]
    size = (max(1, w // 2), max(1, h // 2))
    sa = cv2.resize(cv2.cvtColor(a, cv2.COLOR_BGRA2GRAY), size, interpolation=cv2.INTER_AREA)
    sb = cv2.resize(cv2.cvtColor(b, cv2.COLOR_BGRA2GRAY), size, interpolation=cv2.INTER_AREA)
    diff = cv2.absdiff(sa, sb)
    # a blinking text cursor changes a handful of pixels; a real scroll changes far more
    return int(np.count_nonzero(diff > 25)) < max_changed_px


# ---------------------------------------------------------------------------
# Worker thread
# ---------------------------------------------------------------------------
class ClickerWorker(threading.Thread):
    def __init__(self, cfg: dict, template: np.ndarray, log_q: queue.Queue, stop_evt: threading.Event,
                 get_own_rect=lambda: None):
        super().__init__(daemon=True)
        self.get_own_rect = get_own_rect  # our own window (screen coords), masked out of searches
        self.cfg = cfg
        self.template = template
        self.log_q = log_q
        self.stop_evt = stop_evt

    def log(self, msg: str):
        self.log_q.put(f"[{time.strftime('%H:%M:%S')}] {msg}")

    def click_delay(self) -> float:
        """Seconds to wait after a click: fixed, or random within the user's range."""
        c = self.cfg
        if c.get("random_delay"):
            lo, hi = sorted((c["delay_min"], c["delay_max"]))
            return random.uniform(lo, hi)
        return c["interval"]

    def sleep(self, secs: float) -> bool:
        """Interruptible sleep. Returns False if stop was requested."""
        return not self.stop_evt.wait(secs)

    def run(self):
        try:
            self._run()
        except pyautogui.FailSafeException:
            self.log("Fail-safe triggered (mouse in a screen corner). Stopped.")
        except Exception as e:  # keep GUI alive and tell the user
            self.log(f"Error: {e!r}")
        finally:
            self.log_q.put("__STOPPED__")

    def _run(self):
        c = self.cfg
        grabber = ScreenGrabber(c["monitor"])
        left, top = grabber.origin

        # Screenshot pixels -> pyautogui (logical) pixels. On a Retina Mac this is 0.5.
        import mss
        with mss.mss() as s:
            primary = s.monitors[1]
        lw, lh = pyautogui.size()
        sx, sy = lw / primary["width"], lh / primary["height"]
        if abs(sx - 1) > 0.01:
            self.log(f"Display scaling detected (x{1/sx:.2f}); adjusting click coordinates.")

        scales = scale_list(c["multi_scale"])
        clicks = 0
        scrolls_done = 0
        direction = -1  # pyautogui: negative = scroll down
        prev_frame = None
        misses = 0
        stuck_edges = 0  # consecutive edges hit without managing to scroll at all

        mon = grabber.monitor
        scroll_point = (int((left + mon["width"] / 2) * sx), int((top + mon["height"] / 2) * sy))

        self.log("Started. Searching...")
        while not self.stop_evt.is_set():
            frame = grabber.grab()
            self._mask_own_window(frame, left, top, sx, sy)
            m = find_template(frame, self.template, c["confidence"], scales, c["grayscale"])

            if m:
                x = int((left + m.x) * sx) + c["offset_x"]
                y = int((top + m.y) * sy) + c["offset_y"]
                old_pos = pyautogui.position()
                if c["click_type"] == "double":
                    pyautogui.doubleClick(x, y)
                else:
                    pyautogui.click(x, y, button=c["click_type"])
                if c["move_back"]:
                    pyautogui.moveTo(*old_pos)
                clicks += 1
                misses = 0
                scrolls_done = 0
                prev_frame = None
                self.log(f"Clicked at ({x}, {y})  confidence {m.confidence:.2f}"
                         + (f"  scale {m.scale:.2f}" if m.scale != 1 else "")
                         + f"  [#{clicks}]")
                if c["max_clicks"] and clicks >= c["max_clicks"]:
                    self.log(f"Reached {clicks} clicks. Done.")
                    return
                wait = self.click_delay()
                if c.get("random_delay"):
                    self.log(f"Waiting {wait:.2f}s")
                if not self.sleep(wait):
                    return
                continue

            # ---- not found ----
            misses += 1
            if not c["scroll_enabled"]:
                if misses == 1 or misses % 10 == 0:
                    self.log("Not found on screen; waiting...")
                if not self.sleep(c["interval"]):
                    return
                continue

            # Reached end of page? (screen didn't change after the last scroll)
            if prev_frame is not None and frames_similar(prev_frame, frame):
                edge = "bottom" if direction < 0 else "top"
                stuck_edges = stuck_edges + 1 if scrolls_done <= 1 else 0
                if stuck_edges >= 2:
                    self.log("The page doesn't seem to scroll. Make sure the browser window is "
                             "under the scroll point (centre of the screen). Waiting...")
                    stuck_edges = 0
                    scrolls_done = 0
                    prev_frame = None
                    if not self.sleep(max(2.0, c["interval"])):
                        return
                    continue
                self.log(f"Reached the {edge} of the page.")
                scrolls_done = c["max_scrolls"]  # treat as exhausted in this direction

            if scrolls_done >= c["max_scrolls"]:
                mode = c["after_scroll_fail"]
                if mode == "stop":
                    self.log("Button not found after scrolling. Stopping.")
                    return
                if mode == "scroll back up and keep looking":
                    direction = -direction
                    self.log("Not found. Reversing scroll direction.")
                else:  # "wait in place"
                    self.log("Not found after scrolling; waiting in place.")
                    if not self.sleep(c["interval"]):
                        return
                    scrolls_done = 0
                    prev_frame = None
                    continue
                scrolls_done = 0
                prev_frame = None

            pyautogui.moveTo(*scroll_point)
            pyautogui.scroll(direction * c["scroll_amount"] * self._scroll_unit())
            scrolls_done += 1
            prev_frame = frame
            if scrolls_done == 1 or scrolls_done % 5 == 0:
                self.log(f"Not found; scrolling {'down' if direction < 0 else 'up'} "
                         f"({scrolls_done}/{c['max_scrolls']})")
            if not self.sleep(max(0.35, min(c["interval"], 1.0))):  # let the page settle
                return

    def _mask_own_window(self, frame, left, top, sx, sy):
        """Black out Otto's own window so it never matches its own preview image."""
        r = self.get_own_rect()
        if not r:
            return
        x0, y0, x1, y1 = r
        h, w = frame.shape[:2]
        fx0, fy0 = max(0, int(x0 / sx - left)), max(0, int(y0 / sy - top))
        fx1, fy1 = min(w, int(x1 / sx - left) + 1), min(h, int(y1 / sy - top) + 1)
        if fx1 > fx0 and fy1 > fy0:
            frame[fy0:fy1, fx0:fx1] = 0

    @staticmethod
    def _scroll_unit() -> int:
        # Convert "scroll step" into roughly one mouse-wheel notch per unit on each OS.
        # (Windows uses raw wheel delta, 120 = one notch; macOS uses lines; Linux uses notches.)
        return 120 if platform.system() == "Windows" else (3 if platform.system() == "Darwin" else 1)


# ---------------------------------------------------------------------------
# Region selector for capturing a template from the screen
# ---------------------------------------------------------------------------
class RegionSelector(tk.Toplevel):
    def __init__(self, master, screenshot_bgra: np.ndarray, on_done):
        super().__init__(master)
        self.on_done = on_done
        self.full = screenshot_bgra
        self.attributes("-fullscreen", True)
        self.attributes("-topmost", True)
        self.configure(cursor="crosshair")
        self.update_idletasks()

        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        ih, iw = screenshot_bgra.shape[:2]
        self.ratio_x, self.ratio_y = iw / sw, ih / sh
        rgb = cv2.cvtColor(screenshot_bgra, cv2.COLOR_BGRA2RGB)
        img = Image.fromarray(rgb).resize((sw, sh))
        dark = Image.blend(img, Image.new("RGB", img.size, (0, 0, 0)), 0.35)
        self.photo = ImageTk.PhotoImage(dark)
        self.bright = img

        self.canvas = tk.Canvas(self, width=sw, height=sh, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")
        self.canvas.create_text(sw // 2, 30, fill="white", font=("Segoe UI", 16, "bold"),
                                text="Drag a box around the button.  Esc to cancel.")
        self.rect = None
        self.start = None
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.bind("<Escape>", lambda e: self._finish(None))
        self.focus_force()

    def _press(self, e):
        self.start = (e.x, e.y)
        self.rect = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#00ff66", width=2)

    def _drag(self, e):
        if self.rect:
            self.canvas.coords(self.rect, *self.start, e.x, e.y)

    def _release(self, e):
        if not self.start:
            return
        x0, y0 = self.start
        x1, y1 = e.x, e.y
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        if x1 - x0 < 5 or y1 - y0 < 5:
            self._finish(None)
            return
        crop = self.full[int(y0 * self.ratio_y):int(y1 * self.ratio_y),
                         int(x0 * self.ratio_x):int(x1 * self.ratio_x)]
        self._finish(crop.copy())

    def _finish(self, crop):
        self.destroy()
        self.on_done(crop)


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Otto")
        self.minsize(520, 640)
        self.log_q: queue.Queue = queue.Queue()
        self.stop_evt = threading.Event()
        self.worker: ClickerWorker | None = None
        self.template: np.ndarray | None = None
        self._preview_photo = None
        self._own_rect = None  # (x0, y0, x1, y1) of this window, refreshed on the Tk thread

        self.cfg = dict(DEFAULTS)
        if SETTINGS_FILE.exists():
            try:
                self.cfg.update(json.loads(SETTINGS_FILE.read_text()))
            except Exception:
                pass

        self._build_ui()
        if self.cfg["template_path"] and os.path.exists(self.cfg["template_path"]):
            self._load_template(self.cfg["template_path"])

        self._start_hotkeys()
        self.after(100, self._drain_log)
        self.after(200, self._track_own_rect)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- UI ----------
    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}
        root = ttk.Frame(self, padding=10)
        root.pack(fill="both", expand=True)

        # Template
        tf = ttk.LabelFrame(root, text="1. Button image", padding=8)
        tf.pack(fill="x", **pad)
        btns = ttk.Frame(tf)
        btns.pack(fill="x")
        ttk.Button(btns, text="Capture from screen", command=self.capture_template).pack(side="left")
        ttk.Button(btns, text="Load image...", command=self.browse_template).pack(side="left", padx=6)
        ttk.Button(btns, text="Test find", command=self.test_find).pack(side="left")
        self.preview = ttk.Label(tf, text="No image loaded", anchor="center")
        self.preview.pack(fill="x", pady=(8, 0))

        # Matching
        mf = ttk.LabelFrame(root, text="2. Matching & clicking", padding=8)
        mf.pack(fill="x", **pad)
        mf.columnconfigure(1, weight=1)

        self.v_conf = tk.DoubleVar(value=self.cfg["confidence"])
        ttk.Label(mf, text="Confidence").grid(row=0, column=0, sticky="w")
        ttk.Scale(mf, from_=0.5, to=0.99, variable=self.v_conf,
                  command=lambda _: self.conf_lbl.config(text=f"{self.v_conf.get():.2f}")).grid(
            row=0, column=1, sticky="ew", padx=6)
        self.conf_lbl = ttk.Label(mf, text=f"{self.v_conf.get():.2f}", width=5)
        self.conf_lbl.grid(row=0, column=2)

        self.v_interval = tk.DoubleVar(value=self.cfg["interval"])
        self.v_random = tk.BooleanVar(value=self.cfg["random_delay"])
        self.v_dmin = tk.DoubleVar(value=self.cfg["delay_min"])
        self.v_dmax = tk.DoubleVar(value=self.cfg["delay_max"])
        ttk.Label(mf, text="Delay between clicks (s)").grid(row=1, column=0, sticky="w")
        dl = ttk.Frame(mf)
        dl.grid(row=1, column=1, columnspan=2, sticky="w", padx=6)
        self.interval_box = ttk.Spinbox(dl, from_=0.05, to=3600, increment=0.25,
                                        textvariable=self.v_interval, width=7)
        self.interval_box.pack(side="left")
        ttk.Checkbutton(dl, text="Random between", variable=self.v_random,
                        command=self._update_delay_state).pack(side="left", padx=(10, 4))
        self.dmin_box = ttk.Spinbox(dl, from_=0.05, to=3600, increment=0.25, textvariable=self.v_dmin, width=6)
        self.dmin_box.pack(side="left")
        ttk.Label(dl, text="and").pack(side="left", padx=4)
        self.dmax_box = ttk.Spinbox(dl, from_=0.05, to=3600, increment=0.25, textvariable=self.v_dmax, width=6)
        self.dmax_box.pack(side="left")
        self._update_delay_state()

        self.v_max = tk.IntVar(value=self.cfg["max_clicks"])
        ttk.Label(mf, text="Stop after N clicks (0 = never)").grid(row=2, column=0, sticky="w")
        ttk.Spinbox(mf, from_=0, to=1_000_000, textvariable=self.v_max, width=8).grid(
            row=2, column=1, sticky="w", padx=6)

        self.v_click = tk.StringVar(value=self.cfg["click_type"])
        ttk.Label(mf, text="Click").grid(row=3, column=0, sticky="w")
        ttk.Combobox(mf, textvariable=self.v_click, values=["left", "right", "middle", "double"],
                     state="readonly", width=8).grid(row=3, column=1, sticky="w", padx=6)

        off = ttk.Frame(mf)
        off.grid(row=4, column=1, sticky="w", padx=6)
        ttk.Label(mf, text="Click offset x / y").grid(row=4, column=0, sticky="w")
        self.v_offx = tk.IntVar(value=self.cfg["offset_x"])
        self.v_offy = tk.IntVar(value=self.cfg["offset_y"])
        ttk.Spinbox(off, from_=-2000, to=2000, textvariable=self.v_offx, width=6).pack(side="left")
        ttk.Spinbox(off, from_=-2000, to=2000, textvariable=self.v_offy, width=6).pack(side="left", padx=4)

        self.v_monitor = tk.IntVar(value=self.cfg["monitor"])
        ttk.Label(mf, text="Monitor (0 = all)").grid(row=5, column=0, sticky="w")
        ttk.Spinbox(mf, from_=0, to=8, textvariable=self.v_monitor, width=6).grid(
            row=5, column=1, sticky="w", padx=6)

        self.v_multiscale = tk.BooleanVar(value=self.cfg["multi_scale"])
        self.v_gray = tk.BooleanVar(value=self.cfg["grayscale"])
        self.v_moveback = tk.BooleanVar(value=self.cfg["move_back"])
        chk = ttk.Frame(mf)
        chk.grid(row=6, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Checkbutton(chk, text="Allow size changes (80-120%)", variable=self.v_multiscale).pack(side="left")
        ttk.Checkbutton(chk, text="Ignore colour", variable=self.v_gray).pack(side="left", padx=8)
        ttk.Checkbutton(chk, text="Return mouse after click", variable=self.v_moveback).pack(side="left")

        # Scrolling
        sf = ttk.LabelFrame(root, text="3. Scroll to search (websites)", padding=8)
        sf.pack(fill="x", **pad)
        sf.columnconfigure(1, weight=1)
        self.v_scroll = tk.BooleanVar(value=self.cfg["scroll_enabled"])
        ttk.Checkbutton(sf, text="Scroll the page when the button isn't visible",
                        variable=self.v_scroll).grid(row=0, column=0, columnspan=3, sticky="w")
        self.v_scroll_amt = tk.IntVar(value=self.cfg["scroll_amount"])
        ttk.Label(sf, text="Scroll step").grid(row=1, column=0, sticky="w")
        ttk.Spinbox(sf, from_=1, to=50, textvariable=self.v_scroll_amt, width=6).grid(
            row=1, column=1, sticky="w", padx=6)
        self.v_max_scrolls = tk.IntVar(value=self.cfg["max_scrolls"])
        ttk.Label(sf, text="Max scrolls per direction").grid(row=2, column=0, sticky="w")
        ttk.Spinbox(sf, from_=1, to=500, textvariable=self.v_max_scrolls, width=6).grid(
            row=2, column=1, sticky="w", padx=6)
        self.v_after = tk.StringVar(value=self.cfg["after_scroll_fail"])
        ttk.Label(sf, text="If still not found").grid(row=3, column=0, sticky="w")
        ttk.Combobox(sf, textvariable=self.v_after, state="readonly", width=32,
                     values=["scroll back up and keep looking", "wait in place", "stop"]).grid(
            row=3, column=1, sticky="w", padx=6)

        # Controls
        cf = ttk.Frame(root)
        cf.pack(fill="x", **pad)
        self.start_btn = ttk.Button(cf, text="Start  (F8)", command=self.start)
        self.start_btn.pack(side="left", expand=True, fill="x")
        self.stop_btn = ttk.Button(cf, text="Stop  (F8 / F9)", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", expand=True, fill="x", padx=(6, 0))
        self.status = ttk.Label(root, text="Idle", foreground="gray")
        self.status.pack(anchor="w", padx=8)

        # Log
        lf = ttk.LabelFrame(root, text="Log", padding=4)
        lf.pack(fill="both", expand=True, **pad)
        self.log_txt = tk.Text(lf, height=10, state="disabled", wrap="word", font=("Consolas", 9))
        sb = ttk.Scrollbar(lf, command=self.log_txt.yview)
        self.log_txt.configure(yscrollcommand=sb.set)
        self.log_txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def _update_delay_state(self):
        rnd = bool(self.v_random.get())
        self.interval_box.configure(state="disabled" if rnd else "normal")
        for b in (self.dmin_box, self.dmax_box):
            b.configure(state="normal" if rnd else "disabled")

    # ---------- template ----------
    def capture_template(self):
        self.withdraw()
        self.after(350, self._do_capture)  # give the window time to disappear

    def _do_capture(self):
        try:
            g = ScreenGrabber(1)
            shot = g.grab()
            g.close()
        except Exception as e:
            self.deiconify()
            messagebox.showerror("Capture failed", str(e))
            return
        RegionSelector(self, shot, self._capture_done)

    def _capture_done(self, crop):
        self.deiconify()
        if crop is None or crop.size == 0:
            self.log("Capture cancelled.")
            return
        TEMPLATE_DIR.mkdir(exist_ok=True)
        path = TEMPLATE_DIR / f"button_{time.strftime('%Y%m%d_%H%M%S')}.png"
        ok, buf = cv2.imencode(".png", crop)
        if ok:
            buf.tofile(str(path))
        self._load_template(str(path))

    def browse_template(self):
        path = filedialog.askopenfilename(
            title="Choose button image", initialdir=str(TEMPLATE_DIR if TEMPLATE_DIR.exists() else Path.home()),
            filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp"), ("All files", "*.*")])
        if path:
            self._load_template(path)

    def _load_template(self, path: str):
        img = imread_unicode(path)
        if img is None:
            messagebox.showerror("Error", f"Could not read image:\n{path}")
            return
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        self.template = img
        self.cfg["template_path"] = path
        rgb = cv2.cvtColor(img, cv2.COLOR_BGRA2RGBA if img.shape[2] == 4 else cv2.COLOR_BGR2RGB)
        pil = Image.fromarray(rgb)
        pil.thumbnail((360, 120))
        self._preview_photo = ImageTk.PhotoImage(pil)
        self.preview.configure(image=self._preview_photo, text="")
        self.log(f"Loaded {Path(path).name} ({img.shape[1]}x{img.shape[0]})")
        if float(np.std(cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2GRAY))) < 4:
            self.log("Warning: this image is almost a single flat colour, so it may match the wrong place. "
                     "Capture the button's text or icon too.")

    def test_find(self):
        if self.template is None:
            messagebox.showinfo("No image", "Capture or load a button image first.")
            return
        self._collect()
        self.withdraw()
        self.after(350, self._do_test)

    def _do_test(self):
        try:
            g = ScreenGrabber(self.cfg["monitor"])
            frame = g.grab()
            g.close()
            m = find_template(frame, self.template, 0.0, scale_list(self.cfg["multi_scale"]),
                              self.cfg["grayscale"])
        finally:
            self.deiconify()
        if m is None:
            self.log("Test: no match at all.")
        else:
            verdict = "WOULD CLICK" if m.confidence >= self.cfg["confidence"] else "below threshold"
            self.log(f"Test: best match {m.confidence:.2f} at ({m.x}, {m.y}) -> {verdict}")

    # ---------- run control ----------
    def _collect(self) -> dict:
        try:
            self.cfg.update(
                confidence=round(float(self.v_conf.get()), 3),
                interval=max(0.05, float(self.v_interval.get())),
                random_delay=bool(self.v_random.get()),
                delay_min=max(0.05, float(self.v_dmin.get())),
                delay_max=max(0.05, float(self.v_dmax.get())),
                max_clicks=max(0, int(self.v_max.get())),
                click_type=self.v_click.get(),
                offset_x=int(self.v_offx.get()),
                offset_y=int(self.v_offy.get()),
                monitor=max(0, int(self.v_monitor.get())),
                multi_scale=bool(self.v_multiscale.get()),
                grayscale=bool(self.v_gray.get()),
                move_back=bool(self.v_moveback.get()),
                scroll_enabled=bool(self.v_scroll.get()),
                scroll_amount=max(1, int(self.v_scroll_amt.get())),
                max_scrolls=max(1, int(self.v_max_scrolls.get())),
                after_scroll_fail=self.v_after.get(),
            )
        except (tk.TclError, ValueError) as e:
            raise ValueError(f"Invalid setting: {e}")
        return self.cfg

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        if self.template is None:
            messagebox.showinfo("No image", "Capture or load a button image first.")
            return
        try:
            cfg = dict(self._collect())
        except ValueError as e:
            messagebox.showerror("Settings", str(e))
            return
        self._save_settings()
        self.stop_evt.clear()
        self.worker = ClickerWorker(cfg, self.template, self.log_q, self.stop_evt,
                                    get_own_rect=lambda: self._own_rect)
        self.worker.start()
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.status.config(text="Running... press F8 or F9 to stop", foreground="green")

    def stop(self):
        self.stop_evt.set()

    def toggle(self):
        if self.worker and self.worker.is_alive():
            self.stop()
        else:
            self.start()

    def _on_stopped(self):
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.status.config(text="Idle", foreground="gray")

    # ---------- hotkeys ----------
    def _start_hotkeys(self):
        if pynput_keyboard is None:
            self.log("Global hotkeys unavailable (pynput not working). Use the buttons or the mouse fail-safe.")
            return
        try:
            self._hk = pynput_keyboard.GlobalHotKeys({
                # Hotkey callbacks run on pynput's thread; hand them to the Tk thread via the queue.
                "<f8>": lambda: self.log_q.put("__TOGGLE__"),
                "<f9>": lambda: self.log_q.put("__STOP__"),
            })
            self._hk.daemon = True
            self._hk.start()
        except Exception as e:
            self.log(f"Global hotkeys unavailable: {e}")

    def _track_own_rect(self):
        try:
            if self.state() == "normal":
                x, y = self.winfo_rootx(), self.winfo_rooty()
                # include a margin for the title bar / borders
                self._own_rect = (x - 10, y - 40, x + self.winfo_width() + 10, y + self.winfo_height() + 10)
            else:
                self._own_rect = None
        except tk.TclError:
            pass
        self.after(300, self._track_own_rect)

    # ---------- log ----------
    def log(self, msg: str):
        self.log_q.put(f"[{time.strftime('%H:%M:%S')}] {msg}")

    def _drain_log(self):
        try:
            while True:
                msg = self.log_q.get_nowait()
                if msg == "__STOPPED__":
                    self._on_stopped()
                    continue
                if msg == "__TOGGLE__":
                    self.toggle()
                    continue
                if msg == "__STOP__":
                    self.stop()
                    continue
                self.log_txt.configure(state="normal")
                self.log_txt.insert("end", msg + "\n")
                lines = int(self.log_txt.index("end-1c").split(".")[0])
                if lines > 1000:
                    self.log_txt.delete("1.0", f"{lines - 1000}.0")
                self.log_txt.see("end")
                self.log_txt.configure(state="disabled")
        except queue.Empty:
            pass
        self.after(100, self._drain_log)

    # ---------- persistence ----------
    def _save_settings(self):
        try:
            SETTINGS_FILE.write_text(json.dumps(self.cfg, indent=2))
        except Exception:
            pass

    def _on_close(self):
        self.stop()
        try:
            self._collect()
            self._save_settings()
        except Exception:
            pass
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
