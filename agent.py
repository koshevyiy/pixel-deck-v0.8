"""PC-агент для Pixel Deck. Запуск: python agent.py"""
import asyncio, atexit, ctypes, gc, json, secrets, socket, subprocess, sys, threading, time
from ctypes import POINTER, cast, wintypes
from pathlib import Path

import uvicorn, yaml
from comtypes import CLSCTX_ALL
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
from pynput.keyboard import Controller, Key, KeyCode

try:  # «что играет»: системный медиа-сеанс Windows (pip install -r requirements.txt)
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as MediaMgr
except Exception:
    MediaMgr = None

BASE = Path(__file__).parent
PORT = 8765
VERSION = "0.9"
tok_file = BASE / "token.txt"
TOKEN = tok_file.read_text(encoding="utf-8-sig").strip() if tok_file.exists() else ""
if not TOKEN:   # пустой token.txt открыл бы доступ всем в сети
    TOKEN = secrets.token_urlsafe(8)
    tok_file.write_text(TOKEN, encoding="utf-8")

app = FastAPI()
kb = Controller()
state = {"mode": None}

DEFAULT_MODES = r'''# Каждый режим = вкладка. apps/hotkeys — кнопки на вкладке.
# cmd — любая команда Windows (start discord: / код / путь к exe).
game:
  title: GAME
  volumes: { master: 80, discord: 100, spotify: 30 }   # имена процессов без .exe
  close: ["slack.exe"]
  apps:
    - { title: Steam,   cmd: "start steam:" }
    - { title: Discord, cmd: "start discord:" }
    - { title: YT Music, cmd: "start https://music.youtube.com" }
    - { title: Telegram, cmd: "start tg:" }
  hotkeys:
    - { title: Mic mute,       keys: "ctrl+alt+m" }
    - { title: "Voice - robot",   keys: "ctrl+alt+1" }
    - { title: "Voice - low",     keys: "ctrl+alt+2" }
    - { title: "Voice - normal",  keys: "ctrl+alt+0" }
work:
  title: WORK
  volumes: { master: 40, spotify: 20 }
  close: ["steam.exe", "discord.exe"]
  apps:
    - { title: VS Code,  cmd: "code" }
    - { title: Chrome,   cmd: "start chrome" }
    - { title: Telegram, cmd: "start tg:" }
    - { title: Firefox,  cmd: "start firefox" }
  hotkeys:
    - { title: Mic mute, keys: "ctrl+alt+m" }
content:
  title: CONTENT
  volumes: { master: 60 }
  close: []
  apps:
    - { title: YouTube, cmd: "start https://youtube.com" }
    - { title: Telegram, cmd: "start tg:" }
    - { title: YT Music, cmd: "start https://music.youtube.com" }
  hotkeys: []
night:
  title: NIGHT
  volumes: { master: 15 }
  close: []
  apps: []
  hotkeys: []
'''

def _norm(raw) -> dict:
    """Приводим modes.yaml к одному виду: пустые и неполные записи не должны ронять агент."""
    out = {}
    for k, m in (raw.items() if isinstance(raw, dict) else ()):
        if not isinstance(m, dict) or "title" not in m:
            continue
        pick = lambda kind, key: [{**x, "title": str(x["title"]), key: str(x[key])} for x in m.get(kind) or []
                                  if isinstance(x, dict) and "title" in x and key in x]
        vols = m.get("volumes")
        out[str(k)] = {"title": str(m["title"]),
                       "volumes": {str(n).lower(): v for n, v in vols.items() if isinstance(v, (int, float))} if isinstance(vols, dict) else {},
                       "close": [str(x) for x in m.get("close") or []],
                       "apps": pick("apps", "cmd"), "hotkeys": pick("hotkeys", "keys")}
    if not out:
        raise ValueError("нет ни одного режима с title")
    return out

_cfg = {"stamp": None, "modes": None, "error": ""}
def cfg() -> dict:
    """Режимы из modes.yaml. Если в файле ошибка — работаем на последней удачной версии."""
    p = BASE / "modes.yaml"
    if not p.exists():
        p.write_text(DEFAULT_MODES, encoding="utf-8")
    st = p.stat()
    stamp = (st.st_mtime_ns, st.st_size)
    if stamp != _cfg["stamp"]:
        _cfg["stamp"] = stamp
        try:
            _cfg.update(modes=_norm(yaml.safe_load(p.read_text(encoding="utf-8-sig"))), error="")
        except Exception as e:
            line = getattr(getattr(e, "problem_mark", None), "line", None)
            _cfg["error"] = "modes.yaml" + (f" : {line + 1}" if line is not None else "")
            print("ОШИБКА в modes.yaml:", e)
            if _cfg["modes"] is None:
                _cfg["modes"] = _norm(yaml.safe_load(DEFAULT_MODES))
    return _cfg["modes"]

def send(name: str, mt: str = None):
    p = asset(name)
    if not p.exists():
        raise HTTPException(404, name + " not found")
    return FileResponse(p, media_type=mt, headers={"Cache-Control": "no-cache"})   # после обновления телефон не держит старую версию

def asset(name: str) -> Path:  # ищем в static/, потом рядом с agent.py
    p = BASE / "static" / name
    return p if p.exists() else BASE / name

@app.middleware("http")
async def auth(request: Request, call_next):
    if request.url.path.startswith("/api") and not secrets.compare_digest(
            request.query_params.get("t", "").encode(), TOKEN.encode()):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return await call_next(request)

# ---------- звук ----------
def _master():
    dev = AudioUtilities.GetSpeakers()
    iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(iface, POINTER(IAudioEndpointVolume))

_last = {"master": 0}
def get_master() -> int:
    try:  # устройство вывода могло смениться — не роняем весь /api/state
        _last["master"] = round(_master().GetMasterVolumeLevelScalar() * 100)
    except Exception:
        pass
    return _last["master"]

def set_master(v: int):
    _master().SetMasterVolumeLevelScalar(max(0, min(100, v)) / 100, None)

def app_sessions():
    out = {}
    try:
        sessions = AudioUtilities.GetAllSessions()
    except Exception:
        return out
    for s in sessions:
        try:  # процесс мог закрыться между вызовами
            if s.Process:
                out.setdefault(s.Process.name().lower().removesuffix(".exe"), []).append(s)
        except Exception:
            continue
    return out

def app_volumes():
    r = {}
    for n, ss in app_sessions().items():
        try:
            r[n] = round(ss[0].SimpleAudioVolume.GetMasterVolume() * 100)
        except Exception:
            pass
    return r

def set_app(name: str, v: int):
    for s in app_sessions().get(name.lower().removesuffix(".exe"), []):
        try:
            s.SimpleAudioVolume.SetMasterVolume(max(0, min(100, v)) / 100, None)
        except Exception:   # приложение закрылось, пока двигали ползунок
            pass

# ---------- клавиши ----------
VK = {"playpause": 0xB3, "next": 0xB0, "prev": 0xB1, "mute": 0xAD}
def media(action: str):
    code = VK[action]
    ctypes.windll.user32.keybd_event(code, 0, 0, 0)
    ctypes.windll.user32.keybd_event(code, 0, 2, 0)

ALIAS = {"win": "cmd", "control": "ctrl", "del": "delete", "ins": "insert", "return": "enter", "escape": "esc",
         "pgup": "page_up", "pgdn": "page_down", "pageup": "page_up", "pagedown": "page_down"}
def parse_key(k: str):
    k = ALIAS.get(k, k)
    if len(k) == 1:   # буквы и цифры — по коду клавиши, иначе при русской раскладке хоткей не срабатывает
        return KeyCode.from_vk(ord(k.upper())) if k.isascii() and k.isalnum() else k
    if k in Key.__members__:
        return Key[k]
    raise HTTPException(400, f"unknown key: {k!r}")

def press(combo: str):
    keys = [parse_key(k.strip()) for k in combo.lower().split("+")]   # сначала проверяем всё, потом нажимаем
    down = []
    try:
        for k in keys:
            kb.press(k); down.append(k)
    finally:   # что бы ни случилось, Ctrl/Alt не остаются зажатыми
        for k in reversed(down): kb.release(k)

# ---------- режимы ----------
def apply_mode(name: str):
    m = cfg().get(name)
    if not m:
        raise HTTPException(404, "no such mode")
    for exe in m["close"]:
        subprocess.run(["taskkill", "/F", "/IM", exe], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    for k, v in m["volumes"].items():
        try:
            set_master(int(v)) if k == "master" else set_app(k, int(v))
        except Exception as e:   # нет устройства вывода — остальное в режиме всё равно применяем
            print("громкость", k, "не изменена:", e)
    state["mode"] = name

def _mode_thread(name: str):   # taskkill может думать секунды — не держим из-за него весь пульт
    ctypes.windll.ole32.CoInitializeEx(None, 0)   # звук работает через COM, он нужен в каждом потоке
    try:
        apply_mode(name)
    finally:
        gc.collect()   # отпустить COM-объекты до CoUninitialize
        ctypes.windll.ole32.CoUninitialize()

def item(mode: str, kind: str, i: int) -> dict:
    items = cfg().get(mode, {}).get(kind, [])
    if not 0 <= i < len(items):
        raise HTTPException(404, "no such item")
    return items[i]

# ---------- маскот-камео ----------
SET_FILE = BASE / "settings.json"
settings = {"mascot": True, "games": True}
try:
    settings.update(json.loads(SET_FILE.read_text(encoding="utf-8")))
except Exception:
    pass

def save_settings():
    SET_FILE.write_text(json.dumps(settings), encoding="utf-8")

class _MI(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

def foreground_fullscreen() -> bool:
    """True, если активное окно занимает весь монитор (игра или видео на весь экран)."""
    try:
        u = ctypes.windll.user32
        hw = u.GetForegroundWindow()
        if not hw: return False
        cls = ctypes.create_unicode_buffer(64); u.GetClassNameW(hw, cls, 64)
        if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"): return False
        r = wintypes.RECT(); u.GetWindowRect(hw, ctypes.byref(r))
        mi = _MI(); mi.cbSize = ctypes.sizeof(_MI)
        u.GetMonitorInfoW(u.MonitorFromWindow(hw, 2), ctypes.byref(mi))
        m = mi.rcMonitor
        return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
    except Exception:
        return False

cameo = {"p": None, "t": 0.0}
def cameo_start():
    p = cameo["p"]
    if p and p.poll() is None:
        return
    cameo["t"] = time.time()
    cameo["p"] = subprocess.Popen([sys.executable, str(BASE / "cameo.py")], stdin=subprocess.PIPE,
                                  text=True, encoding="utf-8", bufsize=1)

def cameo_stop():
    p, cameo["p"] = cameo["p"], None
    if p and p.poll() is None:
        p.terminate()

def cameo_send(kind: str, text: str, value=None):
    if not settings["mascot"]:
        return
    if not settings["games"] and foreground_fullscreen():   # «GAMES: OFF» — над полноэкранными окнами не показываем
        return
    p = cameo["p"]
    if p is None or p.poll() is not None:
        if time.time() - cameo["t"] < 5:   # не перезапускаем в цикле, если cameo.py не стартует
            return
        cameo_start(); p = cameo["p"]
    try:
        p.stdin.write(json.dumps({"kind": kind, "text": text, "value": value}, ensure_ascii=False) + "\n")
        p.stdin.flush()
    except Exception:
        pass

MEDIA_TXT = {"playpause": "PLAY / PAUSE", "next": "NEXT >>", "prev": "<< PREV", "mute": "MUTE"}

# ---------- что играет ----------
now = {"title": "", "artist": "", "playing": False}

def media_watcher():  # отдельный поток со своим event loop (WinRT не любит STA-поток uvicorn)
    async def loop():
        mgr = None
        while True:
            try:
                mgr = mgr or await MediaMgr.request_async()
                s = mgr.get_current_session()
                if s:
                    info = await s.try_get_media_properties_async()
                    now.update(title=info.title or "", artist=info.artist or "",
                               playing=int(s.get_playback_info().playback_status) == 4)
                else:
                    now.update(title="", artist="", playing=False)
            except Exception:
                mgr = None   # сеанс мог отвалиться — запросим заново
            await asyncio.sleep(1.5)
    asyncio.run(loop())

# ---------- API ----------
@app.get("/api/state")
async def get_state():
    modes = cfg()
    return {
        "mode": state["mode"],
        "master": get_master(),
        "apps": app_volumes(),
        "now": dict(now),
        "mascot": settings["mascot"],
        "games": settings["games"],
        "modes": {k: {"title": m["title"],
                      "apps": [a["title"] for a in m["apps"]],
                      "hotkeys": [h["title"] for h in m["hotkeys"]],
                      "volumes": m["volumes"],
                      "close": [c.lower().removesuffix(".exe") for c in m["close"]]}
                  for k, m in modes.items()},
        "error": _cfg["error"],
    }

@app.post("/api/master/{v}")
async def api_master(v: int):
    v = max(0, min(100, v))
    set_master(v); cameo_send("volume", "VOL", v); return {"ok": True}

@app.post("/api/app/{name}/{v}")
async def api_app(name: str, v: int):
    v = max(0, min(100, v))
    set_app(name, v); cameo_send("volume", name.upper(), v); return {"ok": True}

@app.post("/api/media/{action}")
async def api_media(action: str):
    if action not in VK: raise HTTPException(404)
    media(action); cameo_send("media", MEDIA_TXT[action]); return {"ok": True}

@app.post("/api/hotkey/{mode}/{i}")
async def api_hotkey(mode: str, i: int):
    it = item(mode, "hotkeys", i)
    press(it["keys"]); cameo_send("key", it["title"]); return {"ok": True}

@app.post("/api/launch/{mode}/{i}")
async def api_launch(mode: str, i: int):
    it = item(mode, "apps", i)
    subprocess.Popen(it["cmd"], shell=True); cameo_send("launch", "OPEN " + it["title"]); return {"ok": True}

@app.post("/api/mode/{name}")
async def api_mode(name: str):
    await asyncio.to_thread(_mode_thread, name); cameo_send("mode", "MODE " + cfg()[name]["title"]); return {"ok": True}

@app.post("/api/mascot/{flag}")
async def api_mascot(flag: str):
    if flag not in ("on", "off"): raise HTTPException(404)
    settings["mascot"] = flag == "on"; save_settings()
    if settings["mascot"]:
        cameo_start(); cameo_send("hello", "MASCOT ON")
    else:
        cameo_stop()
    return {"ok": True}

@app.post("/api/games/{flag}")
async def api_games(flag: str):
    if flag not in ("on", "off"): raise HTTPException(404)
    settings["games"] = flag == "on"; save_settings()
    return {"ok": True}

fx_proc = {"p": None}

@atexit.register
def stop_children():
    cameo_stop()
    if fx_proc["p"] and fx_proc["p"].poll() is None: fx_proc["p"].terminate()

@app.post("/api/fx/{name}")
async def api_fx(name: str):
    if name not in ("paint", "glitch", "off"): raise HTTPException(404)
    p = fx_proc["p"]
    if p and p.poll() is None: p.terminate()
    fx_proc["p"] = None if name == "off" else subprocess.Popen([sys.executable, str(BASE / "overlay.py"), name])
    return {"ok": True}

@app.get("/mascot.png")
async def mascot():   # телефону — лёгкая вырезанная версия, а не исходник 4000x2500
    return send("mascot_cut.png" if asset("mascot_cut.png").exists() else "mascot.png", "image/png")

@app.get("/manifest.json")
async def manifest(): return send("manifest.json", "application/manifest+json")

@app.get("/icon.svg")
async def icon(): return send("icon.svg", "image/svg+xml")

@app.get("/")
async def index(): return send("index.html")

def lan_ip() -> str:
    """Адрес в той сети, через которую ПК выходит наружу (а не VirtualBox/WSL). Пакеты не отправляются."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return socket.gethostbyname(socket.gethostname())

if __name__ == "__main__":
    for n in ("index.html", "mascot.png"):
        if not asset(n).exists():
            print("ВНИМАНИЕ: не найден файл", n, "- положи его в папку static")
    ip = lan_ip()
    print(f"\nPixel Deck v{VERSION}")
    print(f"Открой на телефоне:  http://{ip}:{PORT}/?t={TOKEN}\n")
    if settings["mascot"]:
        cameo_start()
    if MediaMgr:
        threading.Thread(target=media_watcher, daemon=True).start()
    else:
        print("ВНИМАНИЕ: нет winrt — «что играет» не работает. Выполни: pip install -r requirements.txt")
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
