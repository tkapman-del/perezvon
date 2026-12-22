"""Ядро «Свой рингтон»: хранилище, плеер, наблюдатель за Манго, каталог Freesound."""
import array
import logging
import logging.handlers
import sys
import copy
import json
import os
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

import certifi
import miniaudio
import numpy as np

APP = "Свой рингтон"
VERSION = "1.3.4"
DATA = Path(os.environ.get("APPDATA", Path.home())) / "Perezvon"
TONES = DATA / "tones"
MANGO_LOG = Path(os.environ.get("APPDATA", "")) / "Mango Telecom" / "M.TALKER" / "data" / "logs" / "mango-talker.log"
AUDIO_EXT = {".wav", ".mp3", ".flac", ".ogg"}

DEFAULT_SETTINGS = {
    "enabled": True,
    "default_tone": "builtin:morning",
    "mode": "single",            # single | shuffle_fav | shuffle_top
    "volume": 70,
    "device": "",                # имя устройства, "" = по умолчанию
    "device2": "",               # дублировать на второе устройство
    "fade_in": 4,                # секунд нарастания громкости
    "start_volume": 25,          # с какой громкости начинать нарастание, %
    "max_ring": 60,              # максимум секунд звонка
    "call_waiting": True,
    "call_waiting_tone": "builtin:wait",
    "call_waiting_volume": 40,
    "internal_tone": "",         # для внутренних (короткий номер)
    "internal_max_len": 5,
    "rules": [],                 # [{pattern, tone, label}]
    "quiet": {"enabled": False, "from": "20:00", "to": "09:00", "volume": 20, "weekends": False},
    "notify": True,
    "autostart": False,
    "freesound_key": "",
    "log_path": "",
    "muted_until": 0,
    "auto_update": True,         # проверять новые версии
    "update_channel": "stable",  # stable | beta
    "update_manifests": {},      # адреса манифестов, если проект переехал (приходят из манифеста)
    "skip_version": "",          # версия, которая не запустилась и была откачена
    "links": {},                 # ссылки поддержки/донатов (приходят из манифеста)
    "last_version": "",
    "mute_mango": True,
    "mango_gap": 2.5,            # сколько секунд тишины Манго считать «глазиком» (подстраивается сам)          # глушить звонок Манго, пока играет наша мелодия
    "onboarded": False,          # мастер первого запуска пройден
}


log = logging.getLogger("perezvon")
LOG_FILE = DATA / "perezvon.log"


def setup_logging():
    """Журнал программы. Номера и имена звонящих сюда не пишутся."""
    DATA.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=300_000, backupCount=1, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s: %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    wl = logging.getLogger("pywebview")       # ошибки окна (WebView2) — тоже в журнал
    wl.addHandler(h)
    wl.setLevel(logging.INFO)

    def hook(t, v, tb):
        log.critical("необработанная ошибка", exc_info=(t, v, tb))
    sys.excepthook = hook
    threading.excepthook = lambda a: log.error("ошибка в потоке %s", a.thread and a.thread.name,
                                               exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


# ======================================================================= Store
class Store:
    def __init__(self):
        TONES.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.settings = self._load("settings.json", {})
        merged = copy.deepcopy(DEFAULT_SETTINGS)
        merged.update(self.settings)
        if isinstance(self.settings.get("quiet"), dict):
            merged["quiet"] = {**DEFAULT_SETTINGS["quiet"], **self.settings["quiet"]}
        self.settings = merged
        self._apply_bundled_config()
        self.library = self._load("library.json", [])
        self.history = self._load("history.json", [])

    def _apply_bundled_config(self):
        """perezvon.config.json рядом с exe — чтобы раздавать коллегам с готовым ключом."""
        import sys
        base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
        cfg = base / "perezvon.config.json"
        if cfg.exists():
            try:
                c = json.loads(cfg.read_text("utf-8"))
                if c.get("freesound_key") and not self.settings.get("freesound_key"):
                    self.settings["freesound_key"] = c["freesound_key"]
            except Exception:
                pass

    def _load(self, name, default):
        p = DATA / name
        try:
            return json.loads(p.read_text("utf-8"))
        except Exception:
            return default

    def _save(self, name, obj):
        p = DATA / name
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, p)

    def save(self):
        with self.lock:
            self._save("settings.json", self.settings)
            self._save("library.json", self.library)
            self._save("history.json", self.history[-200:])

    # --- библиотека
    def tone(self, tid):
        for t in self.library:
            if t["id"] == tid:
                return t
        return None

    def add_tone(self, **kw):
        with self.lock:
            t = {"id": kw.pop("id", None) or "t:" + uuid.uuid4().hex[:10], "rating": 0, "favorite": False,
                 "plays": 0, "added": now_iso(), "author": "", "license": "", "url": "", "desc": ""}
            t.update(kw)
            self.library.append(t)
            self.save()
            return t

    def ensure_builtins(self):
        import synth
        have = {t["id"] for t in self.library}
        changed = False
        for key, name, desc, fn in synth.preset_list():
            tid = "builtin:" + key
            path = TONES / f"builtin_{key}.wav"
            if not path.exists():
                synth.save_wav(path, fn())
            if tid not in have:
                self.library.append({"id": tid, "name": name, "desc": desc, "file": str(path), "source": "builtin",
                                     "rating": 0, "favorite": False, "plays": 0, "added": now_iso(),
                                     "author": APP, "license": "свободно", "url": ""})
                changed = True
            else:
                self.tone(tid)["file"] = str(path)
        if changed:
            self.save()

    def log_call(self, entry):
        with self.lock:
            self.history.append(entry)
            self.history = self.history[-200:]
            self._save("history.json", self.history)


# ======================================================================= Player
_decode_cache = {}


def decode(path):
    st = os.stat(path)
    key = (path, st.st_mtime, st.st_size)
    if key in _decode_cache:
        return _decode_cache[key]
    snd = miniaudio.decode_file(path, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=2, sample_rate=44100)
    data = np.frombuffer(snd.samples.tobytes(), dtype=np.int16).reshape(-1, 2).astype(np.float32) / 32768
    if len(_decode_cache) > 12:
        _decode_cache.clear()
    _decode_cache[key] = data
    return data


def playback_devices():
    try:
        return [d["name"] for d in miniaudio.Devices().get_playbacks()]
    except Exception:
        return []


def _device_id(name):
    if not name:
        return None
    for d in miniaudio.Devices().get_playbacks():
        if d["name"] == name:
            return d["id"]
    return None


class Player:
    """Один звук за раз; громкость с нарастанием, петля, мягкая остановка."""

    def __init__(self):
        self.dev = None
        self.lock = threading.Lock()
        self.state = None
        self.token = 0

    def play(self, path, volume=0.7, loop=True, fade_in=0.0, start_volume=0.25, device="", max_sec=0):
        data = decode(path)
        self.stop(immediate=True)
        with self.lock:
            self.token += 1
            tok = self.token
            st = {"stopping": False, "gain": 0.0, "done": False}
            self.state = st
            sr = 44100
            g0 = volume * (start_volume if fade_in > 0 else 1.0)
            ramp_frames = int(fade_in * sr) if fade_in > 0 else 0
            max_frames = int(max_sec * sr) if max_sec else 0
            n = len(data)

            def gen():
                pos = 0
                played = 0
                gain = g0
                out_frames = yield b""
                while True:
                    idx = (np.arange(out_frames) + pos)
                    if loop:
                        chunk = data[idx % n]
                    else:
                        valid = idx < n
                        chunk = np.zeros((out_frames, 2), np.float32)
                        chunk[valid] = data[idx[valid]]
                        if not valid.any():
                            st["done"] = True
                    pos = (pos + out_frames) % n if loop else pos + out_frames
                    # громкость
                    t = played + np.arange(out_frames)
                    if ramp_frames:
                        target = g0 + (volume - g0) * np.clip(t / ramp_frames, 0, 1)
                    else:
                        target = np.full(out_frames, volume)
                    if st["stopping"]:
                        # 150 мс затухания
                        dec = np.maximum(0, gain - np.arange(1, out_frames + 1) / (0.15 * sr))
                        target = np.minimum(target, dec)
                        if target[-1] <= 0:
                            st["done"] = True
                    gain = float(target[-1])
                    played += out_frames
                    if max_frames and played > max_frames:
                        st["stopping"] = True
                    pcm = (np.clip(chunk * target[:, None], -1, 1) * 32767).astype(np.int16)
                    out = array.array("h")
                    out.frombytes(pcm.tobytes())
                    out_frames = yield out

            g = gen()
            next(g)
            dev = miniaudio.PlaybackDevice(output_format=miniaudio.SampleFormat.SIGNED16, nchannels=2,
                                           sample_rate=sr, buffersize_msec=100, device_id=_device_id(device),
                                           app_name="Perezvon")
            dev.start(g)
            self.dev = dev
        threading.Thread(target=self._reaper, args=(tok,), daemon=True).start()

    def _reaper(self, tok):
        while True:
            time.sleep(0.1)
            with self.lock:
                if tok != self.token:
                    return
                if self.state and self.state["done"]:
                    self._close()
                    return

    def _close(self):
        if self.dev:
            try:
                self.dev.close()
            except Exception:
                pass
        self.dev = None
        self.state = None

    def stop(self, immediate=False):
        with self.lock:
            if not self.dev:
                return
            if immediate:
                self.token += 1
                self._close()
            elif self.state:
                self.state["stopping"] = True

    @property
    def playing(self):
        return self.dev is not None


# ======================================================================= Watcher
RX_INVITE = re.compile(r'Request msg INVITE.*?From: ?(?:\\"|")?([^"<\\]*)(?:\\"|")? ?<sip:([^@>]+)@')


class MangoWatcher(threading.Thread):
    """Читает лог M.TALKER и сообщает о входящих звонках.

    Файл открывается только на время чтения, чтобы не мешать Манго ротировать лог.
    """

    def __init__(self, path_fn, on_event):
        super().__init__(daemon=True)
        self.path_fn = path_fn
        self.on_event = on_event
        self.pos = None
        self.path = None
        self.ringing = False
        self.waiting = False
        self.caller = ("", "")
        self.last_line_at = 0
        self.alive = True
        self.error = ""
        self.events = 0
        self.last_event = ("", 0.0)
        self.mango_status = ""       # ONLINE / AWAY / DND ... из журнала Манго

    def run(self):
        buf = b""
        while self.alive:
            try:
                p = Path(self.path_fn())
                if p != self.path:
                    self.path, self.pos, buf = p, None, b""
                if not p.exists():
                    if not self.error:
                        log.warning("журнал Манго не найден: %s", p.name)
                    self.error = "Лог Манго не найден"
                    time.sleep(2)
                    continue
                size = p.stat().st_size
                if self.pos is None:
                    self.pos = size              # начинаем с конца
                if size < self.pos:              # лог ротировали
                    log.info("журнал Манго начат заново (ротация)")
                    self.pos, buf = 0, b""
                if size > self.pos:
                    with open(p, "rb") as f:
                        f.seek(self.pos)
                        chunk = f.read(min(size - self.pos, 4 * 1024 * 1024))
                    self.pos += len(chunk)
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    for ln in lines:
                        self.handle(ln.decode("utf-8", "replace"))
                if self.error:
                    log.info("журнал Манго снова читается")
                self.error = ""
            except Exception as e:  # noqa
                if not self.error.startswith("Ошибка"):
                    log.warning("ошибка чтения журнала Манго: %s", e)
                self.error = f"Ошибка чтения лога: {e}"
            time.sleep(0.15)

    def _emit(self, ev, info):
        self.events += 1
        self.last_event = (ev, time.time())
        log.info("событие Манго: %s", ev)
        self.on_event(ev, info)

    def handle(self, line):
        self.last_line_at = time.time()
        if "Request msg INVITE" in line and "RX " in line:
            m = RX_INVITE.search(line)
            if m:
                self.caller = (m.group(1).strip(), m.group(2).strip())
            return
        if '"chat.profile"' in line and '"status"' in line:
            try:
                st = json.loads(line).get("status")
                if st and st != self.mango_status:
                    self.mango_status = st
                    log.info("статус в Манго: %s", st)
            except Exception:  # noqa
                pass
            return
        if '"phone.tonegen"' not in line:
            return
        try:
            j = json.loads(line)
        except Exception:
            return
        msg, tone, cur = j.get("@m"), j.get("tone"), j.get("current")
        if msg == "Setting main tone":
            if tone == "RINGING" and not self.ringing:
                self.ringing = True
                self._emit("ring_start", {"name": self.caller[0], "number": self.caller[1]})
            elif tone != "RINGING" and self.ringing:
                self.ringing = False
                self._emit("ring_stop", {})
        elif msg == "Setting alert tone":
            if tone == "INCOMING" and not self.waiting:
                self.waiting = True
                self._emit("wait_start", {"name": self.caller[0], "number": self.caller[1]})
            elif tone != "INCOMING" and self.waiting:
                self.waiting = False
                self._emit("wait_stop", {})


def file_version(path):
    """Версия exe из его свойств (например, 5.20.1.0) или ''."""
    try:
        import ctypes
        v = ctypes.windll.version
        n = v.GetFileVersionInfoSizeW(str(path), None)
        if not n:
            return ""
        buf = ctypes.create_string_buffer(n)
        v.GetFileVersionInfoW(str(path), 0, n, buf)
        p, ln = ctypes.c_void_p(), ctypes.c_uint()
        v.VerQueryValueW(buf, "\\", ctypes.byref(p), ctypes.byref(ln))
        ms, ls = ctypes.cast(p, ctypes.POINTER(ctypes.c_uint32))[2:4]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:  # noqa
        return ""


def mango_exe():
    try:
        import psutil
        for p in psutil.process_iter(["name", "exe"]):
            if (p.info["name"] or "").lower() == "mango-talker.exe":
                return p.info["exe"]
    except Exception:  # noqa
        pass
    return ""


def mango_running():
    try:
        import psutil
        return any((p.info["name"] or "").lower() == "mango-talker.exe" for p in psutil.process_iter(["name"]))
    except Exception:
        return None


# ======================================================================= Catalog
FS_API = "https://freesound.org/apiv2/search/text/"
UA = {"User-Agent": f"SvoyRington/{VERSION}"}
LICENSES = {
    "creativecommons.org/publicdomain/zero": "CC0",
    "creativecommons.org/licenses/by-nc": "CC BY-NC",
    "creativecommons.org/licenses/by/": "CC BY",
    "creativecommons.org/licenses/sampling+": "Sampling+",
}


def short_license(url):
    for k, v in LICENSES.items():
        if k in (url or ""):
            return v
    return url or ""


def freesound_search(key, query, sort="rating_desc", max_dur=30, min_votes=0, page=1, cc0_only=False):
    if not key:
        raise RuntimeError("Нужен бесплатный API-ключ Freesound (вкладка «Настройки»).")
    flt = [f"duration:[0.5 TO {int(max_dur)}]"]
    if min_votes:
        flt.append(f"num_ratings:[{int(min_votes)} TO *]")
    if cc0_only:
        flt.append('license:"Creative Commons 0"')
    params = {
        "query": query or "ringtone",
        "filter": " ".join(flt),
        "sort": sort,
        "page": page,
        "page_size": 30,
        "fields": "id,name,username,duration,avg_rating,num_ratings,num_downloads,license,previews,url,tags",
        "token": key,
    }
    url = FS_API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise RuntimeError("Freesound отклонил ключ. Проверь API-ключ в настройках.")
        raise RuntimeError(f"Freesound ответил ошибкой {e.code}")
    out = []
    for s in data.get("results", []):
        out.append({
            "fs_id": s["id"], "name": s["name"], "author": s["username"], "duration": round(s["duration"], 1),
            "rating": round(s.get("avg_rating") or 0, 2), "votes": s.get("num_ratings", 0),
            "downloads": s.get("num_downloads", 0), "license": short_license(s.get("license")),
            "license_url": s.get("license"), "url": s.get("url"),
            "preview": (s.get("previews") or {}).get("preview-hq-mp3"),
            "tags": (s.get("tags") or [])[:6],
        })
    return {"count": data.get("count", 0), "results": out, "next": bool(data.get("next"))}


def ssl_context():
    """Корни Windows + набор certifi. Windows докачивает корни по мере надобности, и Python видит только
    уже скачанные: на части компьютеров нет корня, которым подписан github.com."""
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(cafile=certifi.where())
    return ctx


def setup_https():
    """Все urlopen программы пойдут с этим контекстом."""
    try:
        ctx = ssl_context()
    except Exception as e:  # noqa
        log.warning("набор сертификатов не загрузился, остаются только корни Windows: %s", e)
        return
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx)))


def download(url, dest):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
        while True:
            b = r.read(65536)
            if not b:
                break
            f.write(b)
    return dest


setup_https()
