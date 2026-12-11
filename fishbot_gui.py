"""
Fishing Bot GUI  (อ่านภาพหน้าจอ -> กด Spacebar -> คุมแถบมินิเกมให้ครอบปลา)
ติดตั้ง:  pip install customtkinter mss opencv-python numpy pydirectinput keyboard pillow dxcam
(dxcam ไม่บังคับ ใช้เมื่อเกม Full Screen แล้วภาพดำ)

ปุ่มลัด:  F8 = แคปหน้าจอ   F9 = เริ่ม/หยุด   F10 = หยุดฉุกเฉิน
"""
import ctypes
import json
import os
import random
import sys
import threading
import time
import tkinter as tk
from collections import deque
from datetime import datetime

import customtkinter as ctk
import cv2
import keyboard
import mss
import numpy as np
import pydirectinput
from PIL import Image, ImageTk

try:
    import dxcam
except ImportError:
    dxcam = None

# ตอนเป็น .exe ให้เก็บไฟล์ (bite.png, config.json) ไว้ข้างๆ ตัว exe
if getattr(sys, "frozen", False):
    BASE = os.path.dirname(sys.executable)
else:
    BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE, "config.json")
TEMPLATE_FILE = os.path.join(BASE, "bite.png")
SHOT_FILE = os.path.join(BASE, "capture.png")
DEBUG_FILE = os.path.join(BASE, "debug_bar.png")

DEFAULTS = {
    "backend": "mss",
    "use_cast": True,
    "cast_key": "n",
    "reel_key": "space",
    "threshold": 0.7,
    "timeout": 30,
    "react_min": 0.2,
    "react_max": 0.6,
    "wait_min": 2.0,
    "wait_max": 4.0,
    # มินิเกม
    "bar_region": None,      # [x, y, w, h] ของแถบแนวตั้ง (พิกัดบนหน้าจอหลัก)
    "hold_dir": "up",        # up = กดค้างแล้วกรอบเขียวขึ้น / down = กดค้างแล้วกรอบลง
    "kd": 0.15,              # ตัวช่วยเบรก (ยิ่งมากยิ่งเบรกเร็ว)
    "lead": 0.10,            # เล็งล่วงหน้าตามความเร็วปลา (วินาที) ยิ่งมากยิ่งไล่ปลาทัน/อาจเกินเป้า
    "game_timeout": 60,
}

ACCENT = "#22c1c3"
BG_CARD = "#1b1f27"

pydirectinput.PAUSE = 0.0


def timer_resolution(on):
    """ปรับความละเอียดนาฬิกา Windows เป็น 1ms  (ไม่งั้น sleep สั้นๆ จะหน่วงถึง ~15ms)"""
    try:
        if on:
            ctypes.windll.winmm.timeBeginPeriod(1)
        else:
            ctypes.windll.winmm.timeEndPeriod(1)
    except Exception:
        pass


def velocity(hist, span=0.045):
    """ความเร็ว (px/วินาที) จากประวัติ (เวลา, ตำแหน่ง) ใช้ช่วงอย่างน้อย span วินาทีเพื่อลดสัญญาณสะเทือน"""
    if len(hist) < 2:
        return 0.0
    t1, y1 = hist[-1]
    ref = hist[0]
    for item in reversed(hist):
        if t1 - item[0] >= span:
            ref = item
            break
    dt = t1 - ref[0]
    return (y1 - ref[1]) / dt if dt > 0.015 else 0.0


def tap(key, hold=0.09):
    """กดปุ่มแล้วค้างสั้นๆ (เกมส่วนใหญ่ไม่รับการกดที่เร็วเกินไป)"""
    pydirectinput.keyDown(key)
    time.sleep(hold + random.uniform(0, 0.04))
    pydirectinput.keyUp(key)


def match_score(gray, tpl, tpl_bin):
    """คะแนนความเหมือน 0-1  ลองทั้งภาพเทาปกติ และภาพขาวดำ (ทนพื้นหลังโปร่งใสที่เปลี่ยนไป)"""
    s1 = float(np.nan_to_num(cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED).max()))
    _, g_bin = cv2.threshold(gray, 170, 255, cv2.THRESH_BINARY)
    s2 = float(np.nan_to_num(cv2.matchTemplate(g_bin, tpl_bin, cv2.TM_CCOEFF_NORMED).max()))
    return max(s1, s2)


# ---------------------------------------------------------------- capture
class Grabber:
    """จับภาพหน้าจอ ใช้ mss หรือ dxcam  (คืนภาพ BGR หรือ GRAY)"""

    def __init__(self, backend="mss", gray=True):
        self.gray = gray
        self.backend = backend
        if backend == "dxcam" and dxcam is not None:
            self.cam = dxcam.create(output_color="GRAY" if gray else "BGR")
            self.cam.start(target_fps=240)
            self.sct = None
        else:
            self.backend = "mss"
            self.cam = None
            self.sct = mss.mss()

    def grab(self, region=None):
        """region = (x, y, w, h) ถ้าไม่ใส่จะเอาทั้งจอ"""
        if self.cam is not None:
            frame = None
            for _ in range(20):
                frame = self.cam.get_latest_frame()
                if frame is not None:
                    break
                time.sleep(0.03)
            if frame is None:
                return None
            if region:
                x, y, w, h = region
                frame = frame[y:y + h, x:x + w]
            return frame
        mon = self.sct.monitors[1]
        if region:
            x, y, w, h = region
            box = {"left": mon["left"] + x, "top": mon["top"] + y, "width": w, "height": h}
        else:
            box = mon
        img = np.array(self.sct.grab(box))
        code = cv2.COLOR_BGRA2GRAY if self.gray else cv2.COLOR_BGRA2BGR
        return cv2.cvtColor(img, code)

    def close(self):
        try:
            if self.cam is not None:
                self.cam.stop()
                del self.cam
            if self.sct is not None:
                self.sct.close()
        except Exception:
            pass


# ---------------------------------------------------------------- bar detection
def _longest_run(mask1d, min_len):
    """หาช่วง True ที่ยาวที่สุดในอาร์เรย์ 1 มิติ คืน (start, end) หรือ None"""
    m = np.concatenate(([0], mask1d.astype(np.int8), [0]))
    d = np.diff(m)
    starts = np.where(d == 1)[0]
    ends = np.where(d == -1)[0] - 1
    best = None
    for s, e in zip(starts, ends):
        if e - s + 1 >= min_len and (best is None or e - s > best[1] - best[0]):
            best = (int(s), int(e))
    return best


def detect_bar(bgr):
    """
    หาตำแหน่งในแถบมินิเกม (ภาพ BGR ที่ครอปมาเฉพาะแถบ)
    คืน (box_top, box_bottom, fish_y, is_green)
      fish_y   เป็น None ได้ถ้าไม่เจอปลา
      is_green True = กรอบเขียว (ครอบปลาอยู่)  False = กรอบฟ้า/น้ำเงิน (ยังไม่โดนปลา)
    คืน None ถ้าไม่เจอกรอบ

    สีในเกม (OpenCV HSV):
      กรอบฟ้า  h~101 s~155 v~69   กรอบเขียว h~76 s~139 v~77   (สีเข้ม v ต่ำ)
      ปลา: ขาว (s ต่ำ v สูง) ตอนอยู่นอกกรอบ / เขียวสว่าง ตอนอยู่ในกรอบ
      แถบ progress ด้านขวา: ฟ้าสว่าง v>160  (ต้องไม่เอามาปน)
    """
    if bgr is None or bgr.ndim != 3 or bgr.shape[0] < 20:
        return None
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    H, W = h.shape

    # --- กรอบ: สีเขียว/ฟ้าแบบเข้ม (ไม่รวมแถบ progress ที่สว่างจ้า และไม่รวมพื้นหลังน้ำเงินเข้มมาก)
    F = (h >= 60) & (h <= 115) & (s >= 100) & (v >= 45) & (v <= 150)
    cnt = F.sum(axis=1)
    mx = int(cnt.max())
    if mx < 8:
        return None
    rows = (cnt >= 0.5 * mx).astype(np.uint8).reshape(-1, 1)
    rows = cv2.morphologyEx(rows, cv2.MORPH_CLOSE, np.ones((15, 1), np.uint8))
    run = _longest_run(rows.reshape(-1), 10)
    if run is None:
        return None
    top, bot = run

    # --- สีกรอบ: เขียว (h<90) หรือ ฟ้า
    hs = h[top:bot + 1][F[top:bot + 1]]
    is_green = bool(np.median(hs) < 90) if hs.size else True

    # --- ช่วงคอลัมน์ของตัวหลอด (ตัดแถบ progress ข้างๆ ทิ้ง)
    colmask = F[top:bot + 1].sum(axis=0) >= 0.5 * (bot - top + 1)
    cr = _longest_run(colmask, 4)
    xl, xr = cr if cr is not None else (0, W - 1)
    xl, xr = max(0, xl - 2), min(W - 1, xr + 2)
    bw = xr - xl + 1

    # --- ปลา: ขาว (นอกกรอบ) หรือเขียวสว่าง (ในกรอบ) เฉพาะในหลอด
    white = (s < 70) & (v > 190)
    greenb = (h >= 50) & (h <= 92) & (s >= 100) & (v >= 170)
    m = (white | greenb)
    m[:, :xl] = False
    m[:, xr + 1:] = False
    m[m.sum(axis=1) > 0.7 * bw] = False          # ตัดเส้นขอบกรอบที่สว่างยาวเต็มความกว้าง
    m = cv2.morphologyEx(m.astype(np.uint8) * 255, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, _, stats, cents = cv2.connectedComponentsWithStats(m)
    fish, best = None, 20
    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA]
        if stats[i, cv2.CC_STAT_WIDTH] > 0.8 * bw:
            continue
        if area >= best:
            best = area
            fish = float(cents[i][1])
    return top, bot, fish, is_green


# ---------------------------------------------------------------- crop window
class CropWindow(ctk.CTkToplevel):
    """mode = 'template' -> บันทึก bite.png ,  mode = 'bar' -> บันทึกพิกัดแถบมินิเกม"""

    def __init__(self, master, image_path, on_saved, mode="template"):
        super().__init__(master)
        self.mode = mode
        self.title("ครอปภาพต้นแบบ – ลากเมาส์คลุมเฉพาะข้อความ/ไอคอน" if mode == "template"
                   else "ลากคลุมเฉพาะ 'แถบแนวตั้ง' ของมินิเกม (กรอบเขียว + ปลา)")
        self.configure(fg_color="#11141a")
        self.on_saved = on_saved
        self.src = Image.open(image_path).convert("RGB")
        sw, sh = self.winfo_screenwidth() - 120, self.winfo_screenheight() - 220
        self.scale = min(sw / self.src.width, sh / self.src.height, 1.0)
        w, h = int(self.src.width * self.scale), int(self.src.height * self.scale)
        self.tkimg = ImageTk.PhotoImage(self.src.resize((w, h)))

        self.canvas = tk.Canvas(self, width=w, height=h, highlightthickness=0,
                                cursor="crosshair", bg="#000")
        self.canvas.pack(padx=12, pady=(12, 6))
        self.canvas.create_image(0, 0, anchor="nw", image=self.tkimg)
        self.rect = None
        self.start = None
        self.box = None
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.release)

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(pady=(0, 12))
        self.info = ctk.CTkLabel(bar, text="ลากเมาส์เลือกพื้นที่")
        self.info.pack(side="left", padx=10)
        ctk.CTkButton(bar, text="บันทึกเป็น bite.png" if mode == "template" else "บันทึกแถบมินิเกม",
                      fg_color=ACCENT, text_color="#06262a", hover_color="#1aa0a2",
                      command=self.save).pack(side="left", padx=6)
        ctk.CTkButton(bar, text="ยกเลิก", fg_color="#3a3f4b", hover_color="#4a5060",
                      command=self.destroy).pack(side="left", padx=6)
        self.after(150, self.focus_force)

    def press(self, e):
        self.start = (e.x, e.y)
        if self.rect:
            self.canvas.delete(self.rect)
        self.rect = self.canvas.create_rectangle(e.x, e.y, e.x, e.y,
                                                 outline=ACCENT, width=2)

    def drag(self, e):
        if self.rect:
            self.canvas.coords(self.rect, self.start[0], self.start[1], e.x, e.y)

    def release(self, e):
        x1, y1 = self.start
        x2, y2 = e.x, e.y
        self.box = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
        w = int((self.box[2] - self.box[0]) / self.scale)
        h = int((self.box[3] - self.box[1]) / self.scale)
        self.info.configure(text=f"ขนาดที่เลือก {w}x{h} px")

    def save(self):
        if not self.box or self.box[2] - self.box[0] < 4 or self.box[3] - self.box[1] < 4:
            self.info.configure(text="ยังไม่ได้เลือกพื้นที่")
            return
        s = self.scale
        x1, y1, x2, y2 = (int(v / s) for v in self.box)
        if self.mode == "template":
            self.src.crop((x1, y1, x2, y2)).save(TEMPLATE_FILE)
            self.on_saved()
        else:
            self.on_saved([x1, y1, x2 - x1, y2 - y1])
        self.destroy()


# ---------------------------------------------------------------- main app
class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.title("Fishing Bot")
        self.geometry("760x830")
        self.minsize(720, 790)
        self.configure(fg_color="#11141a")

        self.cfg = dict(DEFAULTS)
        self.load_config()
        self.running = False
        self.stop_event = threading.Event()
        self.thread = None
        self.catches = 0
        self.timeouts = 0
        self.started_at = None

        self.build_ui()
        self.refresh_template_status()
        self.refresh_bar_status()
        self.after(500, self.tick)

        keyboard.add_hotkey("f9", lambda: self.after(0, self.toggle))
        keyboard.add_hotkey("f10", lambda: self.after(0, self.stop))
        keyboard.add_hotkey("f8", lambda: self.after(0, self.take_shot))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.log("พร้อมใช้งาน  |  F8 แคปหน้าจอ  •  F9 เริ่ม/หยุด  •  F10 หยุดฉุกเฉิน")

    # ---------------- ui
    def card(self, parent, title):
        f = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=14)
        ctk.CTkLabel(f, text=title, font=ctk.CTkFont(size=14, weight="bold"),
                     text_color=ACCENT).pack(anchor="w", padx=16, pady=(12, 4))
        return f

    def build_ui(self):
        # header
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=20, pady=(16, 8))
        ctk.CTkLabel(head, text="🎣  Fishing Bot",
                     font=ctk.CTkFont(size=26, weight="bold")).pack(side="left")
        self.status = ctk.CTkLabel(head, text="●  หยุดอยู่", text_color="#8a93a5",
                                   font=ctk.CTkFont(size=14, weight="bold"))
        self.status.pack(side="right")

        # stats
        stats = ctk.CTkFrame(self, fg_color="transparent")
        stats.pack(fill="x", padx=20)
        self.stat_labels = {}
        for i, (key, name) in enumerate([("catch", "ตกได้"), ("timeout", "หมดเวลา"),
                                         ("time", "เวลารัน")]):
            c = ctk.CTkFrame(stats, fg_color=BG_CARD, corner_radius=14)
            c.grid(row=0, column=i, padx=(0 if i == 0 else 8, 0), sticky="ew")
            stats.grid_columnconfigure(i, weight=1)
            v = ctk.CTkLabel(c, text="0", font=ctk.CTkFont(size=28, weight="bold"))
            v.pack(pady=(10, 0))
            ctk.CTkLabel(c, text=name, text_color="#8a93a5").pack(pady=(0, 10))
            self.stat_labels[key] = v

        # main body
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=20, pady=10)
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)

        # settings: keys
        c1 = self.card(body, "ปุ่มควบคุม")
        c1.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=(0, 8))
        self.use_cast = ctk.CTkSwitch(c1, text="เหวี่ยงเบ็ดอัตโนมัติ", progress_color=ACCENT)
        self.use_cast.pack(anchor="w", padx=16, pady=4)
        if self.cfg["use_cast"]:
            self.use_cast.select()
        self.cast_key = self.entry_row(c1, "ปุ่มเหวี่ยงเบ็ด", self.cfg["cast_key"])
        self.reel_key = self.entry_row(c1, "ปุ่มดึงเบ็ด", self.cfg["reel_key"])
        ctk.CTkLabel(c1, text="วิธีจับภาพ").pack(anchor="w", padx=16, pady=(6, 0))
        self.backend = ctk.CTkSegmentedButton(c1, values=["mss", "dxcam"],
                                              selected_color=ACCENT,
                                              selected_hover_color="#1aa0a2",
                                              unselected_color="#2a2f3a")
        self.backend.set(self.cfg["backend"])
        self.backend.pack(fill="x", padx=16, pady=(2, 14))

        # settings: timing
        c2 = self.card(body, "ความแม่นและเวลา")
        c2.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=(0, 8))
        self.thr_label = ctk.CTkLabel(c2, text=f"ความเหมือนของภาพ  {self.cfg['threshold']:.2f}")
        self.thr_label.pack(anchor="w", padx=16)
        self.thr = ctk.CTkSlider(c2, from_=0.5, to=0.95, number_of_steps=45,
                                 progress_color=ACCENT, button_color=ACCENT,
                                 command=lambda v: self.thr_label.configure(
                                     text=f"ความเหมือนของภาพ  {v:.2f}"))
        self.thr.set(self.cfg["threshold"])
        self.thr.pack(fill="x", padx=16, pady=(2, 6))
        self.timeout = self.entry_row(c2, "รอปลากินสูงสุด (วินาที)", self.cfg["timeout"])
        self.react = self.pair_row(c2, "หน่วงก่อนกด (วิ)", self.cfg["react_min"], self.cfg["react_max"])
        self.wait = self.pair_row(c2, "พักหลังตก (วิ)", self.cfg["wait_min"], self.cfg["wait_max"])

        # template
        c3 = self.card(body, "ภาพต้นแบบ (ข้อความ \"กด Spacebar\")")
        c3.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(0, 8))
        row = ctk.CTkFrame(c3, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 6))
        self.tpl_status = ctk.CTkLabel(row, text="", anchor="w")
        self.tpl_status.pack(side="left")
        self.tpl_preview = ctk.CTkLabel(row, text="")
        self.tpl_preview.pack(side="right")
        btns = ctk.CTkFrame(c3, fg_color="transparent")
        btns.pack(fill="x", padx=16, pady=(0, 10))
        ctk.CTkButton(btns, text="📸 แคปหน้าจอ (F8)", width=150, fg_color="#2a2f3a",
                      hover_color="#3a4150", command=self.take_shot).pack(side="left")
        ctk.CTkButton(btns, text="✂️ ครอปภาพต้นแบบ", width=150, fg_color="#2a2f3a",
                      hover_color="#3a4150", command=self.open_crop).pack(side="left", padx=8)
        ctk.CTkLabel(btns, text="ในเกมให้รอข้อความขึ้น แล้วกด F8 จากนั้นมาครอปทีหลัง",
                     text_color="#8a93a5").pack(side="left", padx=6)

        # minigame
        c4 = self.card(body, "มินิเกมดึงปลา (คุมกรอบเขียวให้ครอบปลา)")
        c4.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(0, 8))
        r1 = ctk.CTkFrame(c4, fg_color="transparent")
        r1.pack(fill="x", padx=16, pady=(0, 4))
        self.bar_status = ctk.CTkLabel(r1, text="", anchor="w")
        self.bar_status.pack(side="left")
        r2 = ctk.CTkFrame(c4, fg_color="transparent")
        r2.pack(fill="x", padx=16, pady=(0, 4))
        ctk.CTkButton(r2, text="🎯 ครอปแถบมินิเกม", width=150, fg_color="#2a2f3a",
                      hover_color="#3a4150", command=self.open_bar_crop).pack(side="left")
        ctk.CTkButton(r2, text="🧪 ทดสอบตรวจจับ", width=150, fg_color="#2a2f3a",
                      hover_color="#3a4150", command=self.test_bar).pack(side="left", padx=8)
        ctk.CTkLabel(r2, text="แคป (F8) ตอนแถบขึ้น → ครอปแถบ → ทดสอบ",
                     text_color="#8a93a5").pack(side="left", padx=6)
        r3 = ctk.CTkFrame(c4, fg_color="transparent")
        r3.pack(fill="x", padx=16, pady=(2, 12))
        ctk.CTkLabel(r3, text="กดค้างแล้วกรอบเขียว").pack(side="left")
        self.hold_dir = ctk.CTkSegmentedButton(r3, values=["ขึ้น", "ลง"], width=120,
                                               selected_color=ACCENT,
                                               selected_hover_color="#1aa0a2",
                                               unselected_color="#2a2f3a")
        self.hold_dir.set("ขึ้น" if self.cfg["hold_dir"] == "up" else "ลง")
        self.hold_dir.pack(side="left", padx=8)
        ctk.CTkLabel(r3, text="ตัวเบรก").pack(side="left", padx=(12, 4))
        self.kd = ctk.CTkEntry(r3, width=60, justify="center")
        self.kd.insert(0, str(self.cfg["kd"]))
        self.kd.pack(side="left")
        ctk.CTkLabel(r3, text="จบมินิเกมสูงสุด (วิ)").pack(side="left", padx=(12, 4))
        self.game_timeout = ctk.CTkEntry(r3, width=60, justify="center")
        self.game_timeout.insert(0, str(self.cfg["game_timeout"]))
        self.game_timeout.pack(side="left")
        r4 = ctk.CTkFrame(c4, fg_color="transparent")
        r4.pack(fill="x", padx=16, pady=(0, 12))
        ctk.CTkLabel(r4, text="เล็งล่วงหน้า (วิ)").pack(side="left")
        self.lead = ctk.CTkEntry(r4, width=60, justify="center")
        self.lead.insert(0, str(self.cfg["lead"]))
        self.lead.pack(side="left", padx=8)
        ctk.CTkLabel(r4, text="ปลาไวแล้วตามไม่ทัน → เพิ่มค่า (0.1-0.25)  |  กรอบแกว่งเกินปลา → ลดค่า",
                     text_color="#8a93a5").pack(side="left", padx=6)

        # log
        self.logbox = ctk.CTkTextbox(self, height=110, fg_color=BG_CARD, corner_radius=14,
                                     font=ctk.CTkFont(family="Consolas", size=12))
        self.logbox.pack(fill="x", padx=20, pady=(0, 8))
        self.logbox.configure(state="disabled")

        # start button
        self.btn = ctk.CTkButton(self, text="▶  เริ่มตกปลา (F9)", height=48, corner_radius=14,
                                 font=ctk.CTkFont(size=16, weight="bold"),
                                 fg_color=ACCENT, text_color="#06262a",
                                 hover_color="#1aa0a2", command=self.toggle)
        self.btn.pack(fill="x", padx=20, pady=(0, 16))

    def entry_row(self, parent, label, value):
        f = ctk.CTkFrame(parent, fg_color="transparent")
        f.pack(fill="x", padx=16, pady=3)
        ctk.CTkLabel(f, text=label).pack(side="left")
        e = ctk.CTkEntry(f, width=90, justify="center")
        e.insert(0, str(value))
        e.pack(side="right")
        return e

    def pair_row(self, parent, label, a, b):
        f = ctk.CTkFrame(parent, fg_color="transparent")
        f.pack(fill="x", padx=16, pady=3)
        ctk.CTkLabel(f, text=label).pack(side="left")
        e2 = ctk.CTkEntry(f, width=50, justify="center")
        e2.insert(0, str(b))
        e2.pack(side="right")
        ctk.CTkLabel(f, text="–").pack(side="right", padx=3)
        e1 = ctk.CTkEntry(f, width=50, justify="center")
        e1.insert(0, str(a))
        e1.pack(side="right")
        return (e1, e2)

    # ---------------- helpers
    def log(self, msg):
        line = f"[{datetime.now():%H:%M:%S}] {msg}\n"

        def _write():
            self.logbox.configure(state="normal")
            self.logbox.insert("end", line)
            self.logbox.see("end")
            self.logbox.configure(state="disabled")

        self.after(0, _write)

    def load_config(self):
        try:
            with open(CONFIG_FILE, encoding="utf-8") as f:
                self.cfg.update(json.load(f))
        except Exception:
            pass

    def save_config(self):
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f, indent=2)

    def read_settings(self):
        """อ่านค่าจาก UI แล้วเซฟ คืน False ถ้าค่าผิด"""
        try:
            cfg = {
                "backend": self.backend.get(),
                "use_cast": bool(self.use_cast.get()),
                "cast_key": self.cast_key.get().strip(),
                "reel_key": self.reel_key.get().strip() or "space",
                "threshold": round(float(self.thr.get()), 2),
                "timeout": float(self.timeout.get()),
                "react_min": float(self.react[0].get()),
                "react_max": float(self.react[1].get()),
                "wait_min": float(self.wait[0].get()),
                "wait_max": float(self.wait[1].get()),
                "bar_region": self.cfg.get("bar_region"),
                "hold_dir": "up" if self.hold_dir.get() == "ขึ้น" else "down",
                "kd": float(self.kd.get()),
                "lead": float(self.lead.get()),
                "game_timeout": float(self.game_timeout.get()),
            }
        except ValueError:
            self.log("⚠ ค่าตัวเลขในช่องตั้งค่าไม่ถูกต้อง")
            return False
        if cfg["react_min"] > cfg["react_max"] or cfg["wait_min"] > cfg["wait_max"]:
            self.log("⚠ ค่าต่ำสุดต้องไม่มากกว่าค่าสูงสุด")
            return False
        self.cfg = cfg
        self.save_config()
        return True

    def refresh_template_status(self):
        if os.path.exists(TEMPLATE_FILE):
            img = Image.open(TEMPLATE_FILE)
            self.tpl_status.configure(text=f"✅ มี bite.png แล้ว ({img.width}x{img.height})",
                                      text_color="#4ade80")
            prev = img.copy()
            prev.thumbnail((220, 50))
            self.prev_img = ctk.CTkImage(prev, size=prev.size)
            self.tpl_preview.configure(image=self.prev_img)
        else:
            self.tpl_status.configure(text="❌ ยังไม่มี bite.png", text_color="#f87171")
            self.tpl_preview.configure(image=None)

    def refresh_bar_status(self):
        r = self.cfg.get("bar_region")
        if r:
            self.bar_status.configure(text=f"✅ ตั้งค่าแถบแล้ว  x={r[0]} y={r[1]} {r[2]}x{r[3]}",
                                      text_color="#4ade80")
        else:
            self.bar_status.configure(text="❌ ยังไม่ได้ครอปแถบมินิเกม", text_color="#f87171")

    # ---------------- screenshot / crop
    def take_shot(self):
        if self.running:
            self.log("หยุดบอทก่อนแล้วค่อยแคปหน้าจอ")
            return

        def work():
            try:
                g = Grabber(self.backend.get(), gray=False)
                frame = g.grab()
                g.close()
                if frame is None:
                    self.log("⚠ แคปไม่ได้ ลองเปลี่ยนวิธีจับภาพเป็น dxcam")
                    return
                cv2.imwrite(SHOT_FILE, frame)
                dark = frame.mean() < 3
                self.log("📸 บันทึก capture.png แล้ว" + ("  (ภาพดำ! ลองสลับ mss/dxcam)" if dark else ""))
            except Exception as ex:
                self.log(f"⚠ แคปผิดพลาด: {ex}")

        threading.Thread(target=work, daemon=True).start()

    def open_crop(self):
        if not os.path.exists(SHOT_FILE):
            self.log("ยังไม่มี capture.png  กด F8 ในเกมตอนข้อความขึ้นก่อน")
            return
        CropWindow(self, SHOT_FILE, self.after_crop)

    def after_crop(self):
        self.refresh_template_status()
        self.log("✂️ บันทึก bite.png แล้ว")

    def open_bar_crop(self):
        if not os.path.exists(SHOT_FILE):
            self.log("ยังไม่มี capture.png  กด F8 ในเกมตอนแถบมินิเกมขึ้นก่อน")
            return
        CropWindow(self, SHOT_FILE, self.after_bar_crop, mode="bar")

    def after_bar_crop(self, region):
        self.cfg["bar_region"] = region
        self.save_config()
        self.refresh_bar_status()
        self.log(f"🎯 บันทึกแถบมินิเกมแล้ว {region}")

    def test_bar(self):
        """ทดสอบตรวจจับกรอบเขียว/ปลา จาก capture.png ที่แคปไว้"""
        r = self.cfg.get("bar_region")
        if not r or not os.path.exists(SHOT_FILE):
            self.log("ต้องมี capture.png และครอปแถบมินิเกมก่อน")
            return
        img = cv2.imread(SHOT_FILE)
        x, y, w, h = r
        crop = img[y:y + h, x:x + w]
        d = detect_bar(crop)
        vis = crop.copy()
        if d is None:
            self.log("🧪 ไม่เจอกรอบเขียวในภาพ (ครอปให้ชิดแถบมากขึ้น หรือแคปตอนแถบขึ้นอยู่)")
        else:
            top, bot, fish, is_green = d
            cv2.rectangle(vis, (0, top), (w - 1, bot), (0, 0, 255), 1)
            if fish is not None:
                cv2.line(vis, (0, int(fish)), (w - 1, int(fish)), (255, 0, 255), 1)
            fs = f"{fish:.0f}" if fish is not None else "ไม่เจอ"
            self.log(f"🧪 กรอบ {top}-{bot} ({'เขียว' if is_green else 'ฟ้า'})  ปลา y={fs}  → ดูรูป debug_bar.png")
        vis = cv2.resize(vis, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
        cv2.imwrite(DEBUG_FILE, vis)

    # ---------------- control
    def toggle(self):
        self.stop() if self.running else self.start()

    def start(self):
        if self.running:
            return
        if not os.path.exists(TEMPLATE_FILE):
            self.log("⚠ ยังไม่มี bite.png  ทำขั้นแคปและครอปก่อน")
            return
        if not self.read_settings():
            return
        if not self.cfg.get("bar_region"):
            self.log("⚠ ยังไม่ได้ครอปแถบมินิเกม  ทำขั้นแคปและครอปแถบก่อน")
            return
        self.stop_event.clear()
        self.running = True
        self.catches = self.timeouts = 0
        self.started_at = time.time()
        self.btn.configure(text="■  หยุด (F9 / F10)", fg_color="#ef4444",
                           hover_color="#dc2626", text_color="white")
        self.status.configure(text="●  กำลังทำงาน", text_color="#4ade80")
        self.thread = threading.Thread(target=self.worker, daemon=True)
        self.thread.start()

    def stop(self):
        if not self.running:
            return
        self.stop_event.set()
        self.running = False
        self.btn.configure(text="▶  เริ่มตกปลา (F9)", fg_color=ACCENT,
                           hover_color="#1aa0a2", text_color="#06262a")
        self.status.configure(text="●  หยุดอยู่", text_color="#8a93a5")
        self.log("หยุดบอท")

    def sleep(self, secs):
        """sleep ที่ถูกขัดจังหวะได้ทันทีเมื่อกดหยุด"""
        return not self.stop_event.wait(secs)

    # ---------------- minigame
    def play_minigame(self, grab, cfg):
        """คุมแถบมินิเกมแบบ realtime: กดค้าง/ปล่อย Spacebar ให้กรอบ (ฟ้า→เขียว) ครอบปลา
        - ประเมินความเร็วปลาแล้วเล็งล่วงหน้า (lead)  - ประเมินความเร็วกรอบแล้วเบรก (kd)
        คืน True ถ้าเล่นจนจบ"""
        region = cfg["bar_region"]
        key = cfg["reel_key"]
        up = cfg["hold_dir"] == "up"
        kd = cfg["kd"]
        lead = cfg.get("lead", 0.10)
        pc = time.perf_counter
        held = False
        seen = False
        lost_since = None
        fish_hist = deque(maxlen=16)
        bar_hist = deque(maxlen=16)
        last_fish = None
        last_fish_t = 0.0
        t0 = pc()
        last_log = 0.0
        H = region[3]

        def set_hold(want):
            nonlocal held
            if want and not held:
                pydirectinput.keyDown(key)
                held = True
            elif not want and held:
                pydirectinput.keyUp(key)
                held = False

        timer_resolution(True)
        try:
            while not self.stop_event.is_set():
                if pc() - t0 > cfg["game_timeout"]:
                    self.log("⏱ มินิเกมนานเกินกำหนด")
                    return seen
                frame = grab.grab(region)
                now = pc()
                d = detect_bar(frame)
                if d is None:
                    set_hold(False)
                    bar_hist.clear()
                    if not seen:
                        if now - t0 > 5:
                            self.log("⚠ ไม่เจอแถบมินิเกม (เช็กการครอปแถบ/กดทดสอบตรวจจับ)")
                            return False
                    else:
                        lost_since = lost_since or now
                        if now - lost_since > 1.2:
                            return True
                    time.sleep(0.002)
                    continue

                if not seen:
                    self.log("🎮 เริ่มมินิเกม")
                seen = True
                lost_since = None
                top, bot, fish, is_green = d

                fish_v = velocity(fish_hist)
                if fish is not None:
                    fish_hist.append((now, fish))
                    fish_v = velocity(fish_hist)
                    last_fish, last_fish_t = fish, now
                elif last_fish is not None:
                    # ปลาหาย/ถูกบัง: เดาตำแหน่งต่อจากความเร็วล่าสุด (ไม่เกิน 0.25 วิ)
                    dt = min(now - last_fish_t, 0.25)
                    fish = min(max(last_fish + fish_v * dt, 0.0), H - 1.0)
                else:
                    time.sleep(0.002)
                    continue

                center = (top + bot) / 2.0
                bar_hist.append((now, center))
                bar_v = velocity(bar_hist)

                # เล็งล่วงหน้า: ปลากำลังลอยไปทางไหนก็ไปรอทางนั้น (กรอบฟ้า = ไล่ปลาแรงขึ้น)
                boost = 1.0 if is_green else 1.6
                target = fish + fish_v * lead * boost
                # ตำแหน่งกรอบที่จะเป็นในอีกนิด (ชดเชยดีเลย์ + เบรกไม่ให้เลย)
                predicted = center + bar_v * kd
                u = predicted - target          # บวก = กรอบต่ำกว่าเป้า (ภาพ y ลง = ค่ามาก)
                set_hold((u > 0) if up else (u < 0))

                if now - last_log > 2:
                    last_log = now
                    self.log(f"   กรอบ{'เขียว' if is_green else 'ฟ้า'} {top}-{bot}  ปลา {fish:.0f} "
                             f"(v={fish_v:+.0f})  {'กด' if held else 'ปล่อย'}")
                time.sleep(0.001)
        finally:
            timer_resolution(False)
            try:
                pydirectinput.keyUp(key)
            except Exception:
                pass
        return seen

    # ---------------- bot thread
    def worker(self):
        cfg = self.cfg
        tpl = cv2.imread(TEMPLATE_FILE, 0)
        if tpl is None:
            self.log("⚠ อ่าน bite.png ไม่ได้")
            self.after(0, self.stop)
            return
        _, tpl_bin = cv2.threshold(tpl, 170, 255, cv2.THRESH_BINARY)
        try:
            grab = Grabber(cfg["backend"], gray=False)
        except Exception as ex:
            self.log(f"⚠ เปิดตัวจับภาพไม่ได้: {ex}")
            self.after(0, self.stop)
            return

        self.log(f"เริ่มใน 5 วินาที  สลับกลับไปที่เกม  (จับภาพด้วย {grab.backend})")
        if not self.sleep(5):
            grab.close()
            return

        try:
            while not self.stop_event.is_set():
                if cfg["use_cast"] and cfg["cast_key"]:
                    tap(cfg["cast_key"])
                    self.log("เหวี่ยงเบ็ด")

                t0 = time.time()
                hit = False
                best = 0.0
                last_log = t0
                while time.time() - t0 < cfg["timeout"] and not self.stop_event.is_set():
                    frame = grab.grab()
                    if frame is not None:
                        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
                        if gray.shape[0] >= tpl.shape[0] and gray.shape[1] >= tpl.shape[1]:
                            sc = match_score(gray, tpl, tpl_bin)
                            best = max(best, sc)
                            if sc >= cfg["threshold"]:
                                hit = True
                                break
                    if time.time() - last_log > 3:
                        last_log = time.time()
                        self.log(f"   รอปลากิน... คะแนนสูงสุดตอนนี้ {best:.2f} (ต้อง ≥ {cfg['threshold']:.2f})")
                        best = 0.0
                    time.sleep(0.03)

                if self.stop_event.is_set():
                    break
                if hit:
                    if not self.sleep(random.uniform(cfg["react_min"], cfg["react_max"])):
                        break
                    tap(cfg["reel_key"])
                    self.log(f"✅ ปลากินเบ็ด  กด {cfg['reel_key']}")
                    if self.play_minigame(grab, cfg):
                        self.catches += 1
                        self.log(f"🐟 จบมินิเกม  (รวม {self.catches})")
                else:
                    self.timeouts += 1
                    self.log("⏱ หมดเวลา ไม่เจอข้อความ")
                if not self.sleep(random.uniform(cfg["wait_min"], cfg["wait_max"])):
                    break
        except Exception as ex:
            self.log(f"⚠ ผิดพลาด: {ex}")
            self.after(0, self.stop)
        finally:
            try:
                pydirectinput.keyUp(cfg["reel_key"])
            except Exception:
                pass
            grab.close()

    # ---------------- periodic ui update
    def tick(self):
        self.stat_labels["catch"].configure(text=str(self.catches))
        self.stat_labels["timeout"].configure(text=str(self.timeouts))
        if self.running and self.started_at:
            s = int(time.time() - self.started_at)
            self.stat_labels["time"].configure(text=f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}")
        self.after(500, self.tick)

    def on_close(self):
        self.stop_event.set()
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
