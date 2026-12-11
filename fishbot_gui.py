"""
Fishing Bot GUI  (อ่านภาพหน้าจอ -> กด Spacebar)
ติดตั้ง:  pip install customtkinter mss opencv-python numpy pydirectinput keyboard pillow dxcam
(dxcam ไม่บังคับ ใช้เมื่อเกม Full Screen แล้วภาพดำ)

ปุ่มลัด:  F8 = แคปหน้าจอ   F9 = เริ่ม/หยุด   F10 = หยุดฉุกเฉิน
"""
import json
import os
import random
import sys
import threading
import time
import tkinter as tk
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

DEFAULTS = {
    "backend": "mss",
    "use_cast": True,
    "cast_key": "n",
    "reel_key": "space",
    "threshold": 0.8,
    "timeout": 30,
    "react_min": 0.2,
    "react_max": 0.6,
    "wait_min": 2.0,
    "wait_max": 4.0,
}

ACCENT = "#22c1c3"
BG_CARD = "#1b1f27"

pydirectinput.PAUSE = 0.0


# ---------------------------------------------------------------- capture
class Grabber:
    """จับภาพหน้าจอ ใช้ mss หรือ dxcam"""

    def __init__(self, backend="mss", gray=True):
        self.gray = gray
        self.backend = backend
        if backend == "dxcam" and dxcam is not None:
            self.cam = dxcam.create(output_color="GRAY" if gray else "BGR")
            self.cam.start(target_fps=30)
            self.sct = None
        else:
            self.backend = "mss"
            self.cam = None
            self.sct = mss.mss()

    def grab(self):
        if self.cam is not None:
            for _ in range(20):
                frame = self.cam.get_latest_frame()
                if frame is not None:
                    return frame
                time.sleep(0.03)
            return None
        img = np.array(self.sct.grab(self.sct.monitors[1]))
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


# ---------------------------------------------------------------- crop window
class CropWindow(ctk.CTkToplevel):
    def __init__(self, master, image_path, on_saved):
        super().__init__(master)
        self.title("ครอปภาพต้นแบบ – ลากเมาส์คลุมเฉพาะข้อความ/ไอคอน")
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
        ctk.CTkButton(bar, text="บันทึกเป็น bite.png", fg_color=ACCENT,
                      text_color="#06262a", hover_color="#1aa0a2",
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
        crop = self.src.crop(tuple(int(v / s) for v in self.box))
        crop.save(TEMPLATE_FILE)
        self.on_saved()
        self.destroy()


# ---------------------------------------------------------------- main app
class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.title("Fishing Bot")
        self.geometry("760x640")
        self.minsize(720, 600)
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
        body.grid_rowconfigure(1, weight=1)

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
            }
        except ValueError:
            self.log("⚠ ค่าตัวเลขในช่องตั้งค่าไม่ถูกต้อง")
            return False
        if cfg["react_min"] > cfg["react_max"] or cfg["wait_min"] > cfg["wait_max"]:
            self.log("⚠ ค่าต่ำสุดต้องไม่มากกว่าค่าสูงสุด")
            return False
        self.cfg = cfg
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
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

    # ---------------- bot thread
    def worker(self):
        cfg = self.cfg
        tpl = cv2.imread(TEMPLATE_FILE, 0)
        if tpl is None:
            self.log("⚠ อ่าน bite.png ไม่ได้")
            self.after(0, self.stop)
            return
        try:
            grab = Grabber(cfg["backend"], gray=True)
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
                    pydirectinput.press(cfg["cast_key"])
                    self.log("เหวี่ยงเบ็ด")

                t0 = time.time()
                hit = False
                while time.time() - t0 < cfg["timeout"] and not self.stop_event.is_set():
                    frame = grab.grab()
                    if frame is not None and frame.shape[0] >= tpl.shape[0] \
                            and frame.shape[1] >= tpl.shape[1]:
                        res = cv2.matchTemplate(frame, tpl, cv2.TM_CCOEFF_NORMED)
                        if res.max() >= cfg["threshold"]:
                            hit = True
                            break
                    time.sleep(0.05)

                if self.stop_event.is_set():
                    break
                if hit:
                    if not self.sleep(random.uniform(cfg["react_min"], cfg["react_max"])):
                        break
                    pydirectinput.press(cfg["reel_key"])
                    self.catches += 1
                    self.log(f"✅ ปลากินเบ็ด  กด {cfg['reel_key']}  (รวม {self.catches})")
                else:
                    self.timeouts += 1
                    self.log("⏱ หมดเวลา ไม่เจอข้อความ")
                if not self.sleep(random.uniform(cfg["wait_min"], cfg["wait_max"])):
                    break
        except Exception as ex:
            self.log(f"⚠ ผิดพลาด: {ex}")
            self.after(0, self.stop)
        finally:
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
