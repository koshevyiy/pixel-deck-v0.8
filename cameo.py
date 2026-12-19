"""Маскот-камео на ПК: по команде от агента выходит из-за края экрана, комментирует действие и уходит.
Запускается агентом сам (читает события из stdin). Проверка без телефона: python cameo.py --demo
Картинка: static/mascot_cut.png (голова и плечи), если её нет — static/mascot.png."""
import ctypes, json, math, queue, random, sys, threading, time, tkinter as tk
from ctypes import wintypes
from pathlib import Path
from tkinter import font as tkfont

from PIL import Image, ImageTk

try: ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception: pass
try: sys.stdin.reconfigure(encoding="utf-8")
except Exception: pass

u, k32 = ctypes.windll.user32, ctypes.windll.kernel32
try:  # низкий приоритет: маскот не отнимает ресурсы у игры
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)
except Exception: pass

KEY, INK, PAPER, ACC, ACC2 = "#010101", "#0b0b0b", "#ecebe6", "#66d933", "#b8f08a"
IN, HOLD, OUT = 0.45, 2.0, 0.35          # секунды: выход, пауза, уход

LINES = {  # реплики; можно дописывать свои
    "up": ["Громче? Ну ладно.", "Вот теперь слышно!", "Соседи оценят."],
    "down": ["Так спокойнее.", "Тише, тише...", "Наконец-то тишина."],
    "zero": ["Полная тишина.", "Я тебя не слышу!"],
    "volume": ["Настраиваю звук.", "Так нормально?"],
    "media": ["Хороший выбор.", "О, люблю эту!", "Музыка - моё."],
    "mode": ["Переключаю всё.", "Новый настрой!", "Готово, командир."],
    "launch": ["Уже открываю.", "Секунду...", "Запускаю!"],
    "key": ["Нажала за тебя.", "Сделано.", "Легко!"],
    "hello": ["Я снова здесь.", "Скучал?"],
}

root = tk.Tk()
root.withdraw()
root.overrideredirect(True)
root.attributes("-topmost", True)
root.attributes("-transparentcolor", KEY)
K = max(1.0, root.winfo_fpixels("1i") / 96)      # масштаб Windows (125%, 150%...)
px = lambda v: round(v * K)
WIN_W, WIN_H, IMG_H = px(640), px(290), px(240)

wa = wintypes.RECT()                             # рабочая область без панели задач
if not u.SystemParametersInfoW(0x30, 0, ctypes.byref(wa), 0):
    wa.right, wa.bottom = root.winfo_screenwidth(), root.winfo_screenheight() - px(48)
root.geometry(f"{WIN_W}x{WIN_H}+{wa.right - WIN_W}+{wa.bottom - WIN_H}")
cv = tk.Canvas(root, width=WIN_W, height=WIN_H, bg=KEY, highlightthickness=0)
cv.pack()
root.update_idletasks()
u.GetParent.restype = wintypes.HWND
u.GetParent.argtypes = [wintypes.HWND]
hwnd = u.GetParent(root.winfo_id()) or root.winfo_id()
u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
# layered + click-through + toolwindow + no-activate (не отбирает фокус у игры)
def set_style():
    u.SetWindowLongW(hwnd, -20, u.GetWindowLongW(hwnd, -20) | 0x80000 | 0x20 | 0x80 | 0x08000000)

def raise_top():  # показать поверх всех без активации: фокус и окно игры не трогаем
    u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040 | 0x0200)

def load_frames():
    """Кадры покачивания. Прозрачность — жёсткая: полупрозрачный край дал бы тёмную кайму."""
    here = Path(__file__).parent
    png = next((p for p in (here / "static" / "mascot_cut.png", here / "static" / "mascot.png", here / "mascot.png") if p.exists()), None)
    if not png: return []
    with Image.open(png) as src:
        im = src.convert("RGBA")
    im.thumbnail((px(300) * 2, IMG_H * 2), Image.Resampling.LANCZOS)
    frames = []
    for a in range(-3, 4):
        f = im.rotate(a, Image.Resampling.BICUBIC, center=(im.width / 2, im.height))
        f = f.resize((im.width // 2, im.height // 2), Image.Resampling.LANCZOS)
        r, g, b, al = f.split()
        dark = lambda v: max(v, 2)               # не совпасть с ключом прозрачности
        f = Image.merge("RGBA", (r.point(dark), g.point(dark), b.point(dark), al.point(lambda v: 255 if v > 127 else 0)))
        frames.append(ImageTk.PhotoImage(f))
    return frames

try: frames = load_frames()
except Exception as e:
    print("cameo: картинка не загрузилась:", e, file=sys.stderr); frames = []
iw, ih = (frames[0].width(), frames[0].height()) if frames else (0, 0)

q = queue.Queue()
state = {"phase": "idle", "t0": 0.0, "hold_until": 0.0, "burst": 0.0}
cur = {"text": "", "value": None, "line": "", "group": ""}
last_vol, parts, fonts = {}, [], {}

def fit_font(text, family, size, width):
    """Самый крупный шрифт, с которым текст помещается в ширину."""
    while True:
        f = fonts.setdefault((family, size), tkfont.Font(family=family, size=-px(size)))
        if size <= 12 or f.measure(text) <= width: return f
        size -= 2

def burst(cx, cy, now):
    state["burst"] = now
    for _ in range(12):
        a, v = random.uniform(0, 6.28), random.uniform(80, 220) * K
        parts.append([cx, cy, math.cos(a) * v, math.sin(a) * v - 60 * K, now, random.choice((ACC, PAPER, ACC2))])

def on_event(ev, now):
    kind, text, val = str(ev.get("kind")), str(ev.get("text", ""))[:40], ev.get("value")
    group = kind
    if kind == "volume" and isinstance(val, (int, float)):
        val = max(0, min(100, val))
        prev = last_vol.get(text)
        if val == 0: group = "zero"
        elif prev is not None and val != prev: group = "up" if val > prev else "down"
        elif cur["group"] in ("up", "down"): group = cur["group"]
        last_vol[text] = val
        arrow = {"up": "▲ ", "down": "▼ "}.get(group, "")
        cur.update(text=f"{arrow}{text} {val}", value=val)
    else:
        cur.update(text=text, value=None)
    ph = state["phase"]
    if ph == "idle" or group != cur["group"] or kind not in ("volume",):   # при движении ползунка реплика не мелькает
        cur.update(line=random.choice(LINES.get(group, [""])), group=group)
    if ph == "idle":
        raise_top()
        state.update(phase="in", t0=now)
    elif ph == "out":                            # уже уходила — возвращается с того же места
        f = min(1.0, (now - state["t0"]) / OUT)
        back = 1 - (1 - f * f) ** (1 / 3)        # обратная к ease-out: та же точка на пути «выхода»
        state.update(phase="in", t0=now - back * IN)
    else:
        state["hold_until"] = now + HOLD
    if now - state["burst"] > 0.4:
        burst(WIN_W - iw - px(20), px(90), now)

def draw(pos, frame, bob, now):
    """pos: 0 — за краем экрана, 1 — на месте."""
    cv.delete("all")
    off = (1 - pos) * (iw + px(40))
    if frames:
        cv.create_image(WIN_W + px(10) + off, WIN_H + px(10) - bob, image=frames[frame], anchor="se")
    if pos > 0.6:                                # облачко появляется, когда персонаж почти вышел
        s = (pos - 0.6) / 0.4
        bx1, by0, by1 = WIN_W - iw + px(34), px(24), px(150)
        bx0 = bx1 - (bx1 - px(12)) * (0.6 + 0.4 * s)
        w = bx1 - bx0 - px(36)
        mid = (bx0 + bx1) / 2
        cv.create_rectangle(bx0 + px(6), by0 + px(6), bx1 + px(6), by1 + px(6), fill=INK, outline="")
        cv.create_rectangle(bx0, by0, bx1, by1, fill=PAPER, outline=INK, width=px(3))
        ty = by1 - px(20)                        # хвостик облачка
        cv.create_polygon(bx1 - px(50), by1 - px(2), bx1 - px(8), by1 + px(26), bx1 - px(20), by1 - px(2), fill=PAPER, outline="")
        cv.create_line(bx1 - px(50), by1, bx1 - px(8), by1 + px(26), bx1 - px(20), by1, fill=INK, width=px(3))
        v = cur["value"]
        cv.create_text(mid, by0 + px(32 if v is not None else 44), text=cur["text"], font=fit_font(cur["text"], "Impact", 34, w), fill=INK)
        cv.create_text(mid, ty - (0 if v is not None else px(14)), text=cur["line"], font=fit_font(cur["line"], "Segoe UI Semibold", 18, w), fill="#3c3c3a")
        if v is not None:
            full, step = round(v / 5), w / 20
            for i in range(20):
                x = bx0 + px(18) + i * step
                cv.create_rectangle(x, by0 + px(60), x + step - px(3), by0 + px(86), fill=ACC if i < full else PAPER, outline=INK, width=px(2))
    for p in parts[:]:
        age = now - p[4]
        if age > 0.5:
            parts.remove(p); continue
        x, y, s = p[0] + p[2] * age, p[1] + p[3] * age + 300 * K * age * age, max(2, px(10) * (1 - age / 0.5))
        x, y = x // 4 * 4, y // 4 * 4
        cv.create_rectangle(x, y, x + s, y + s, fill=p[5], outline="")

def tick():
    now = time.time()
    try:
        while True:
            ev = q.get_nowait()
            if ev is None:
                root.destroy(); return
            on_event(ev, now)
    except queue.Empty:
        pass
    ph, pos, frame, bob = state["phase"], 1.0, 3, 0.0
    if ph == "in":                               # выходит «шагами»: покачивается и подпрыгивает
        f = (now - state["t0"]) / IN
        if f >= 1: state.update(phase="hold", hold_until=now + HOLD); f = 1
        pos = 1 - (1 - f) ** 3
        frame = 3 + round(3 * math.sin(f * 4 * math.pi) * (1 - f))
        bob = abs(math.sin(f * 4 * math.pi)) * px(10) * (1 - f)
    elif ph == "hold":                           # спокойно дышит и слегка качает головой
        frame = 3 + round(1.4 * math.sin(now * 2.6))
        bob = (math.sin(now * 5.2) + 1) * px(2)
        if now >= state["hold_until"]: state.update(phase="out", t0=now)
    elif ph == "out":
        f = (now - state["t0"]) / OUT
        if f >= 1:
            state["phase"] = "idle"; cv.delete("all"); parts.clear()
            root.after(80, tick); return
        pos = 1 - f * f
        frame = 3 - round(2 * f)
    if state["phase"] != "idle":
        draw(pos, frame, bob, now)
    root.after(25 if state["phase"] != "idle" else 80, tick)

def reader():
    for line in sys.stdin:
        try:
            ev = json.loads(line)
            if isinstance(ev, dict): q.put(ev)
        except Exception: pass
    q.put(None)                                  # агент закрылся — выходим

if "--demo" in sys.argv:
    def demo():
        for k, t, v in [("hello", "ПРИВЕТ!", None), ("volume", "VOL", 35), ("volume", "VOL", 60), ("volume", "VOL", 85), ("mode", "MODE GAME", None),
                        ("media", "PLAY / PAUSE", None), ("launch", "OPEN STEAM", None)]:
            q.put({"kind": k, "text": t, "value": v})
            time.sleep(1.0 if k == "volume" else 3.2)
        q.put(None)
    threading.Thread(target=demo, daemon=True).start()
else:
    threading.Thread(target=reader, daemon=True).start()
set_style()
raise_top()
root.deiconify()
set_style()
tick()
root.mainloop()
