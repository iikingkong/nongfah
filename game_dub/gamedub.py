#!/usr/bin/env python3
"""gamedub - อ่านซับไตเติลในเกมจากหน้าจอ แปลเป็นไทย แล้วพากย์เสียงไทยแบบเรียลไทม์

ขั้นตอน: จับภาพบริเวณซับ (mss) -> อ่านตัวอักษร (RapidOCR) -> แปล (Google หรือ Claude)
        -> สร้างเสียงพูดไทย (Edge TTS) -> เล่นเสียง (pygame) + แสดงคำแปลบนจอ (ถ้าเปิด overlay)

เริ่มใช้งาน:
    python gamedub.py select            # ลากเลือกบริเวณที่ซับขึ้น (บันทึกลง config.json)
    python gamedub.py run               # เริ่มอ่าน-แปล-พากย์
    python gamedub.py run --translator claude --overlay
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import os
import queue
import re
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

CONFIG_PATH = Path(__file__).with_name("config.json")

DEFAULT_CONFIG = {
    "region": None,                 # {"left":..,"top":..,"width":..,"height":..}
    "monitor": 1,                   # จอที่ใช้ตอนเลือกบริเวณ (1 = จอหลัก)
    "interval": 0.35,               # วินาทีระหว่างการจับภาพแต่ละครั้ง
    "stable_reads": 2,              # ต้องอ่านได้ข้อความเดิมกี่ครั้งติดกันจึงจะพากย์ (กันซับแบบพิมพ์ทีละตัว)
    "min_chars": 2,                 # ข้อความสั้นกว่านี้จะข้าม
    "min_confidence": 0.6,          # ค่าความมั่นใจขั้นต่ำของ OCR ต่อบรรทัด
    "similarity": 0.85,             # ถ้าคล้ายประโยคก่อนหน้ามากกว่านี้ถือว่าเป็นประโยคเดิม
    "translator": "google",         # google | claude | none (none = พากย์ข้อความต้นฉบับ)
    "source_lang": "auto",
    "claude_model": "claude-opus-5-5",
    "claude_effort": "low",         # low เร็วที่สุด เหมาะกับงานเรียลไทม์
    "game_context": "",             # เช่น "เกม RPG แฟนตาซี ตัวเอกชื่อ Arin พูดสุภาพ"
    "glossary": {},                 # {"Elden": "เอลเดน"} ชื่อเฉพาะที่ต้องการให้แปลแบบนี้เสมอ
    "voice": "th-TH-PremwadeeNeural",  # หรือ th-TH-NiwatNeural (เสียงผู้ชาย)
    "rate": "+15%",                 # ความเร็วเสียงพูด
    "volume": "+0%",
    "interrupt": True,              # ประโยคใหม่มาแล้วตัดเสียงเก่าทิ้ง เพื่อให้ทันเกม
    "overlay": False,
    "overlay_font_size": 26,
    "ignore_patterns": [],          # regex ข้อความที่ไม่ต้องการพากย์ เช่น "^Press .* to"
}


def log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


# =============================================================== region selection

def select_region(cfg: dict) -> None:
    """แสดงภาพหน้าจอเต็มจอ ให้ผู้ใช้ลากกรอบครอบบริเวณที่ซับขึ้น"""
    import tkinter as tk

    import mss
    from PIL import Image, ImageTk

    with mss.mss() as sct:
        mon = sct.monitors[cfg["monitor"]]
        shot = sct.grab(mon)
    img = Image.frombytes("RGB", shot.size, shot.rgb)

    root = tk.Tk()
    root.attributes("-fullscreen", True)
    root.attributes("-topmost", True)
    root.geometry(f"{mon['width']}x{mon['height']}+{mon['left']}+{mon['top']}")
    canvas = tk.Canvas(root, cursor="cross", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    photo = ImageTk.PhotoImage(img)
    canvas.create_image(0, 0, image=photo, anchor="nw")
    canvas.create_text(mon["width"] // 2, 40, fill="yellow", font=("Tahoma", 20, "bold"),
                       text="ลากกรอบครอบบริเวณที่ซับขึ้น แล้วปล่อยเมาส์  (Esc = ยกเลิก)")
    state = {"x": 0, "y": 0, "rect": None}

    def press(e):
        state["x"], state["y"] = e.x, e.y
        state["rect"] = canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="red", width=3)

    def drag(e):
        canvas.coords(state["rect"], state["x"], state["y"], e.x, e.y)

    def release(e):
        x1, x2 = sorted((state["x"], e.x))
        y1, y2 = sorted((state["y"], e.y))
        if x2 - x1 < 20 or y2 - y1 < 10:
            return
        cfg["region"] = {"left": mon["left"] + x1, "top": mon["top"] + y1,
                         "width": x2 - x1, "height": y2 - y1}
        save_config(cfg)
        log(f"บันทึกบริเวณซับแล้ว: {cfg['region']}")
        root.destroy()

    canvas.bind("<ButtonPress-1>", press)
    canvas.bind("<B1-Motion>", drag)
    canvas.bind("<ButtonRelease-1>", release)
    root.bind("<Escape>", lambda e: root.destroy())
    root.mainloop()


# =============================================================== OCR

class SubtitleReader:
    def __init__(self, cfg: dict):
        import mss
        from rapidocr_onnxruntime import RapidOCR

        self.cfg = cfg
        self.sct = mss.mss()
        self.ocr = RapidOCR()
        self.last_frame_sig = None
        self.last_text = ""

    def grab(self):
        import numpy as np

        shot = self.sct.grab(self.cfg["region"])
        frame = np.asarray(shot)[:, :, :3][:, :, ::-1]  # BGRA -> RGB
        return frame

    @staticmethod
    def _signature(frame):
        # ลายเซ็นภาพแบบหยาบ ใช้ตรวจว่าภาพเปลี่ยนไหม จะได้ไม่ต้อง OCR ทุกเฟรม
        small = frame[::8, ::8].astype("int16")
        return small

    def read(self) -> str:
        frame = self.grab()
        sig = self._signature(frame)
        if self.last_frame_sig is not None and sig.shape == self.last_frame_sig.shape:
            if abs(sig - self.last_frame_sig).mean() < 1.5:
                return self.last_text
        self.last_frame_sig = sig

        result, _ = self.ocr(frame)
        if not result:
            self.last_text = ""
            return ""
        lines = []
        for box, text, score in result:
            if float(score) < self.cfg["min_confidence"]:
                continue
            top = min(p[1] for p in box)
            left = min(p[0] for p in box)
            lines.append((top, left, text.strip()))
        # เรียงบนลงล่าง แล้วซ้ายไปขวา (ปัดค่าแนวตั้งให้บรรทัดเดียวกันอยู่กลุ่มเดียวกัน)
        lines.sort(key=lambda t: (round(t[0] / 12), t[1]))
        text = " ".join(t for _, _, t in lines if t)
        self.last_text = re.sub(r"\s+", " ", text).strip()
        return self.last_text


# =============================================================== translation

class Translator:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.kind = cfg["translator"]
        self.cache: dict[str, str] = {}
        self.history: deque[tuple[str, str]] = deque(maxlen=6)
        if self.kind == "google":
            from deep_translator import GoogleTranslator
            self.google = GoogleTranslator(source=cfg["source_lang"], target="th")
        elif self.kind == "claude":
            import anthropic
            self.anthropic = anthropic
            self.client = anthropic.Anthropic()

    def _apply_glossary(self, thai: str) -> str:
        for src, dst in self.cfg["glossary"].items():
            thai = re.sub(re.escape(src), dst, thai, flags=re.IGNORECASE)
        return thai

    def translate(self, text: str) -> str:
        if self.kind == "none":
            return text
        if text in self.cache:
            return self.cache[text]
        if self.kind == "google":
            thai = self.google.translate(text) or text
        else:
            thai = self._claude(text)
        thai = self._apply_glossary(thai)
        self.cache[text] = thai
        self.history.append((text, thai))
        return thai

    def _claude(self, text: str) -> str:
        system = (
            "You translate video game subtitles into natural, spoken Thai for a voice-over. "
            "Keep the speaker's tone and personality, use wording that sounds good when read aloud, "
            "and keep it about as long as the original so the dub stays in sync. "
            "If the line starts with a speaker name such as 'Name:', drop the name from the translation. "
            "The subtitle text comes from OCR and may contain small recognition errors; infer the intended meaning. "
            "Reply with only the Thai translation, with no notes, quotes or romanization."
        )
        if self.cfg["game_context"]:
            system += f"\n\nGame context: {self.cfg['game_context']}"
        if self.cfg["glossary"]:
            terms = "\n".join(f"- {k} -> {v}" for k, v in self.cfg["glossary"].items())
            system += f"\n\nAlways translate these names/terms this way:\n{terms}"

        recent = "\n".join(f"{s}\n=> {t}" for s, t in self.history)
        user = (f"Recent lines for context (already translated):\n{recent}\n\n" if recent else "")
        user += f"Translate this line:\n{text}"

        try:
            response = self.client.beta.messages.create(
                model=self.cfg["claude_model"],
                max_tokens=2000,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": self.cfg["claude_effort"]},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except self.anthropic.AuthenticationError:
            sys.exit("ไม่พบ API key ของ Claude: ตั้งค่า ANTHROPIC_API_KEY หรือใช้ --translator google")
        except self.anthropic.RateLimitError:
            log("Claude ถูกจำกัดอัตราการเรียก ข้ามประโยคนี้")
            return ""
        except self.anthropic.APIStatusError as exc:
            log(f"Claude ตอบกลับผิดพลาด ({exc.status_code}) ข้ามประโยคนี้")
            return ""
        except self.anthropic.APIConnectionError:
            log("เชื่อมต่อ Claude ไม่ได้ ข้ามประโยคนี้")
            return ""

        if response.stop_reason == "refusal":
            return ""
        return "".join(b.text for b in response.content if b.type == "text").strip()


# =============================================================== speech

class Speaker(threading.Thread):
    """สร้างเสียงด้วย Edge TTS แล้วเล่นด้วย pygame ในเธรดแยก เพื่อไม่ให้การอ่านซับสะดุด"""

    def __init__(self, cfg: dict):
        super().__init__(daemon=True)
        import pygame

        self.cfg = cfg
        self.pygame = pygame
        pygame.mixer.init()
        self.jobs: queue.Queue[str] = queue.Queue()
        self.tmpdir = Path(tempfile.mkdtemp(prefix="gamedub_"))
        self.counter = 0

    def say(self, text: str) -> None:
        if self.cfg["interrupt"]:
            # ทิ้งประโยคที่ค้างคิว และหยุดเสียงที่กำลังเล่น ให้ประโยคล่าสุดได้พูดทันที
            while not self.jobs.empty():
                try:
                    self.jobs.get_nowait()
                except queue.Empty:
                    break
            self.pygame.mixer.music.stop()
        self.jobs.put(text)

    async def _synth(self, text: str, path: Path) -> None:
        import edge_tts

        comm = edge_tts.Communicate(text, self.cfg["voice"], rate=self.cfg["rate"], volume=self.cfg["volume"])
        await comm.save(str(path))

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        while True:
            text = self.jobs.get()
            self.counter += 1
            path = self.tmpdir / f"line{self.counter % 8}.mp3"
            try:
                self.pygame.mixer.music.unload()
                loop.run_until_complete(self._synth(text, path))
                if not self.jobs.empty() and self.cfg["interrupt"]:
                    continue  # มีประโยคใหม่เข้ามาระหว่างสร้างเสียง ข้ามอันเก่า
                self.pygame.mixer.music.load(str(path))
                self.pygame.mixer.music.play()
                while self.pygame.mixer.music.get_busy():
                    time.sleep(0.05)
            except Exception as exc:  # noqa: BLE001
                log(f"สร้าง/เล่นเสียงไม่สำเร็จ: {exc}")


# =============================================================== overlay

class Overlay:
    """หน้าต่างโปร่งใสลอยเหนือเกม แสดงคำแปลไทยใต้บริเวณซับ"""

    def __init__(self, cfg: dict):
        import tkinter as tk

        self.tk = tk
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-alpha", 0.85)
        except tk.TclError:
            pass
        r = cfg["region"]
        h = cfg["overlay_font_size"] * 4
        self.root.geometry(f"{r['width']}x{h}+{r['left']}+{r['top'] + r['height'] + 8}")
        self.root.configure(bg="black")
        self.label = tk.Label(self.root, text="", fg="#FFE066", bg="black", wraplength=r["width"] - 20,
                              font=("Tahoma", cfg["overlay_font_size"], "bold"), justify="center")
        self.label.pack(fill="both", expand=True)
        self.messages: queue.Queue[str] = queue.Queue()
        self.root.after(100, self._poll)

    def show(self, text: str) -> None:
        self.messages.put(text)

    def _poll(self) -> None:
        while not self.messages.empty():
            self.label.config(text=self.messages.get())
        self.root.after(100, self._poll)

    def mainloop(self) -> None:
        self.root.mainloop()


# =============================================================== main loop

def worker(cfg: dict, stop: threading.Event, overlay: Overlay | None) -> None:
    reader = SubtitleReader(cfg)
    translator = Translator(cfg)
    speaker = Speaker(cfg)
    speaker.start()
    ignore = [re.compile(p, re.IGNORECASE) for p in cfg["ignore_patterns"]]

    candidate, count, spoken = "", 0, ""
    log(f"เริ่มทำงาน: แปลด้วย {cfg['translator']}, เสียง {cfg['voice']}  (Ctrl+C เพื่อหยุด)")
    while not stop.is_set():
        start = time.monotonic()
        try:
            text = reader.read()
        except Exception as exc:  # noqa: BLE001
            log(f"อ่านหน้าจอไม่สำเร็จ: {exc}")
            text = ""

        # รอจนข้อความนิ่ง (ซับบางเกมค่อยๆ พิมพ์ทีละตัว)
        same = text == candidate or (
            text and candidate and difflib.SequenceMatcher(None, text, candidate).ratio() >= 0.97)
        if same:
            count += 1
        else:
            candidate, count = text, 1

        ready = (
            candidate
            and count == cfg["stable_reads"]
            and len(candidate) >= cfg["min_chars"]
            and difflib.SequenceMatcher(None, candidate, spoken).ratio() < cfg["similarity"]
            and not any(p.search(candidate) for p in ignore)
        )
        if ready:
            spoken = candidate
            try:
                thai = translator.translate(candidate)
            except Exception as exc:  # noqa: BLE001
                log(f"แปลไม่สำเร็จ: {exc}")
                thai = ""
            if thai:
                log(f"{candidate}\n           -> {thai}")
                speaker.say(thai)
                if overlay:
                    overlay.show(thai)
        elif not text and spoken and count >= cfg["stable_reads"]:
            spoken = ""  # ซับหายไปแล้ว ประโยคเดิมที่ขึ้นซ้ำภายหลังจะได้พากย์ใหม่
            if overlay:
                overlay.show("")

        time.sleep(max(0.0, cfg["interval"] - (time.monotonic() - start)))


def run(cfg: dict) -> None:
    if not cfg["region"]:
        sys.exit("ยังไม่ได้เลือกบริเวณซับ ให้รัน: python gamedub.py select")
    stop = threading.Event()
    overlay = Overlay(cfg) if cfg["overlay"] else None
    thread = threading.Thread(target=worker, args=(cfg, stop, overlay), daemon=True)
    thread.start()
    try:
        if overlay:
            overlay.mainloop()  # tkinter ต้องรันบนเธรดหลัก
        else:
            while thread.is_alive():
                thread.join(0.5)
    except KeyboardInterrupt:
        pass
    stop.set()
    log("หยุดทำงาน")


def test_image(cfg: dict, path: str) -> None:
    """ทดสอบ OCR + แปล กับไฟล์ภาพ (ไม่ต้องเปิดเกม)"""
    from rapidocr_onnxruntime import RapidOCR

    result, _ = RapidOCR()(path)
    text = " ".join(t for _, t, s in (result or []) if float(s) >= cfg["min_confidence"])
    print("OCR :", text or "(ไม่พบข้อความ)")
    if text:
        print("แปล:", Translator(cfg).translate(text))


def main() -> None:
    p = argparse.ArgumentParser(prog="gamedub", description="อ่านซับในเกม แปล และพากย์เป็นภาษาไทย")
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("select", help="ลากเลือกบริเวณที่ซับขึ้นบนจอ").add_argument("--monitor", type=int)
    r = sp.add_parser("run", help="เริ่มอ่าน-แปล-พากย์")
    r.add_argument("--translator", choices=["google", "claude", "none"])
    r.add_argument("--voice", help="th-TH-PremwadeeNeural (หญิง) หรือ th-TH-NiwatNeural (ชาย)")
    r.add_argument("--rate", help="ความเร็วเสียง เช่น +20%% หรือ -10%%")
    r.add_argument("--overlay", action="store_true", help="แสดงคำแปลบนจอด้วย")
    r.add_argument("--no-interrupt", action="store_true", help="พูดให้จบทุกประโยค ไม่ตัดเสียงเก่า")
    t = sp.add_parser("test", help="ทดสอบ OCR และการแปลกับไฟล์ภาพ")
    t.add_argument("image")
    t.add_argument("--translator", choices=["google", "claude", "none"])
    args = p.parse_args()

    cfg = load_config()
    for key in ("translator", "voice", "rate", "monitor"):
        if getattr(args, key, None) is not None:
            cfg[key] = getattr(args, key)
    if getattr(args, "overlay", False):
        cfg["overlay"] = True
    if getattr(args, "no_interrupt", False):
        cfg["interrupt"] = False

    if args.cmd == "select":
        select_region(cfg)
    elif args.cmd == "run":
        run(cfg)
    elif args.cmd == "test":
        test_image(cfg, args.image)


if __name__ == "__main__":
    main()
