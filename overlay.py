"""Оверлей эффектов: прозрачное окно поверх экрана, маскот рисует пиксели. Запуск: python overlay.py paint|glitch"""
import ctypes, random, sys, time, tkinter as tk
from pathlib import Path

try: ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception: pass

FX = sys.argv[1] if len(sys.argv) > 1 else "paint"
DURATION, KEY, B = 30, "#010101", 12          # секунд работы, ключ прозрачности, размер пикселя
COLORS = ["#66d933", "#ecebe6", "#0b0b0b", "#b8f08a"]

root = tk.Tk()
root.overrideredirect(True)
root.attributes("-topmost", True)
root.attributes("-transparentcolor", KEY)
W, H = root.winfo_screenwidth(), root.winfo_screenheight()
root.geometry(f"{W}x{H}+0+0")
cv = tk.Canvas(root, width=W, height=H, bg=KEY, highlightthickness=0)
cv.pack()
root.update()
u = ctypes.windll.user32
hwnd = u.GetParent(root.winfo_id()) or root.winfo_id()
u.SetWindowLongW(hwnd, -20, u.GetWindowLongW(hwnd, -20) | 0x80000 | 0x20 | 0x80 | 0x08000000)  # layered + click-through + toolwindow + no-activate

sprite = img = None
here = Path(__file__).parent
png = next((p for p in (here / "static" / "mascot_cut.png", here / "static" / "mascot.png") if p.exists()), here / "mascot.png")
try:
    from PIL import Image, ImageTk
    with Image.open(png) as src:
        im = src.convert("RGBA")
    im.thumbnail((H // 4, H // 4), Image.Resampling.LANCZOS)       # раньше рисовался исходник 4000x2500 на весь экран
    r, g, b, a = im.split()
    dark = lambda v: max(v, 2)                                     # не совпасть с ключом прозрачности
    im = Image.merge("RGBA", (r.point(dark), g.point(dark), b.point(dark), a.point(lambda v: 255 if v > 127 else 0)))
    img = ImageTk.PhotoImage(im)
    sprite = cv.create_image(W // 2, H // 2, image=img)
except Exception:
    pass

x, y = W / 2, H / 2
tx, ty, last = x, y, 0.0
blocks, start = [], time.time()

def block(bx, by, life):
    bx, by = int(bx) // B * B, int(by) // B * B
    rid = cv.create_rectangle(bx, by, bx + B, by + B, fill=random.choice(COLORS), outline="")
    blocks.append((rid, bx, by, time.time(), life))

def tick():
    global x, y, tx, ty, last
    now = time.time()
    if now - start > DURATION:
        root.destroy(); return
    if FX == "paint":                     # бегает по экрану и оставляет пиксельный след
        if abs(x - tx) + abs(y - ty) < 30:
            tx, ty = random.randint(100, W - 100), random.randint(100, H - 100)
        dx, dy = tx - x, ty - y
        d = max(1.0, (dx * dx + dy * dy) ** 0.5)
        x += dx / d * 18; y += dy / d * 18
        for _ in range(3):
            block(x + random.randint(-60, 60), y + random.randint(60, 100), random.uniform(1.0, 2.5))
    elif now - last > 0.12:               # glitch: телепорты и полосы из пикселей
        last = now
        if random.random() < 0.3:
            x, y = random.randint(100, W - 100), random.randint(100, H - 100)
        gx, gy = random.randint(0, W), random.randint(0, H)
        for i in range(random.randint(4, 30)):
            block(gx + i * B, gy, random.uniform(0.3, 1.2))
    if sprite:
        cv.coords(sprite, x, y); cv.tag_raise(sprite)
    for b in blocks[:]:
        rid, bx, by, born, life = b
        f = (now - born) / life
        if f >= 1:
            cv.delete(rid); blocks.remove(b)
        else:
            m = B * f / 2
            cv.coords(rid, bx + m, by + m, bx + B - m, by + B - m)
    root.after(33, tick)

tick()
root.mainloop()
