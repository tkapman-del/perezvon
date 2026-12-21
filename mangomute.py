"""Глушит звук Манго средствами Windows (микшер громкости), пока звучит наш рингтон.

У M.TALKER одна аудиосессия на всё: и рингтон, и разговор. Поэтому глушим только
на время звонка и включаем обратно при ответе или сбросе. Чтобы Манго не осталась
немой, если программа упадёт посреди звонка:
  * при запуске программы звук Манго всегда включается;
  * сторож (тот же exe с --mute-guard) ждёт завершения программы и включает звук;
  * глушение снимается само через MAX_SEC, что бы ни случилось.
"""
import os
import sys
import threading
import time

from core import log

MANGO_EXE = {"mango-talker.exe"}
MAX_SEC = 120
FLAG = None  # путь к файлу-флагу «Манго заглушена», задаётся из main

_lock = threading.Lock()
_timer = None
muted = False


class _Worker(threading.Thread):
    """Вся работа с COM идёт в одном своём потоке. В потоке звонка COM уже
    инициализирует плеер (в своём режиме), и comtypes там падает с RPC_E_CHANGED_MODE."""

    def __init__(self):
        super().__init__(daemon=True, name="mango-mute")
        import queue
        self.q = queue.Queue()
        self.start()

    def run(self):
        import comtypes  # noqa: F401  импорт инициализирует COM в этом, чистом потоке
        while True:
            fn, box, done = self.q.get()
            try:
                box.append(fn())
            except BaseException as e:  # noqa
                box.append(e)
            done.set()

    def call(self, fn, timeout=5):
        box, done = [], threading.Event()
        self.q.put((fn, box, done))
        if not done.wait(timeout):
            raise TimeoutError("микшер Windows не ответил")
        if isinstance(box[0], BaseException):
            raise box[0]
        return box[0]


_worker = None
_wlock = threading.Lock()


def _in_worker(fn):
    global _worker
    with _wlock:
        if _worker is None:
            _worker = _Worker()
    return _worker.call(fn)


def _com_init():
    pass  # COM инициализирован в потоке _Worker


def _mango_volumes():
    """ISimpleAudioVolume всех сессий Манго на всех активных устройствах вывода."""
    _com_init()
    import psutil
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioSessionManager2, IAudioSessionControl2, ISimpleAudioVolume
    pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() in MANGO_EXE}
    if not pids:
        return []
    out = []
    enum = AudioUtilities.GetDeviceEnumerator()
    coll = enum.EnumAudioEndpoints(0, 1)  # eRender, DEVICE_STATE_ACTIVE
    for i in range(coll.GetCount()):
        try:
            mgr = coll.Item(i).Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None)
            mgr = mgr.QueryInterface(IAudioSessionManager2)
            se = mgr.GetSessionEnumerator()
            for j in range(se.GetCount()):
                c2 = se.GetSession(j).QueryInterface(IAudioSessionControl2)
                if c2.GetProcessId() in pids:
                    out.append(c2.QueryInterface(ISimpleAudioVolume))
        except Exception as e:  # noqa
            log.debug("устройство %s пропущено: %s", i, e)
    return out


def _set(on):
    return _in_worker(lambda: _set_here(on))


def _set_here(on):
    n = 0
    for v in _mango_volumes():
        try:
            v.SetMute(1 if on else 0, None)
            n += 1
        except Exception as e:  # noqa
            log.warning("не удалось %s звук Манго: %s", "выключить" if on else "включить", e)
    return n


def mute():
    """Глушит Манго на время звонка. Возвращает число заглушённых сессий."""
    global muted, _timer
    with _lock:
        try:
            n = _set(True)
        except Exception as e:  # noqa
            log.warning("глушение Манго не удалось: %s", e)
            return 0
        if n:
            muted = True
            _write_flag(True)
            if _timer:
                _timer.cancel()
            _timer = threading.Timer(MAX_SEC, unmute)
            _timer.daemon = True
            _timer.start()
        log.info("звук Манго выключен (сессий: %s)", n)
        return n


def unmute(force=False):
    """Возвращает звук Манго. force: даже если мы его не глушили (при запуске)."""
    global muted, _timer
    with _lock:
        if _timer:
            _timer.cancel()
            _timer = None
        if not (muted or force or _flag_set()):
            return 0
        try:
            n = _set(False)
        except Exception as e:  # noqa
            log.warning("не удалось вернуть звук Манго: %s", e)
            return 0
        muted = False
        _write_flag(False)
        log.info("звук Манго включён (сессий: %s)", n)
        return n


def _flag_set():
    return bool(FLAG) and os.path.exists(FLAG)


def _write_flag(on):
    if not FLAG:
        return
    try:
        if on:
            open(FLAG, "w").close()
        elif os.path.exists(FLAG):
            os.remove(FLAG)
    except OSError:
        pass


def start_guard():
    """Запускает сторожа: отдельный процесс, который вернёт звук Манго, если мы упадём."""
    import subprocess
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--mute-guard", str(os.getpid())]
    else:
        cmd = [sys.executable, os.path.abspath(sys.argv[0]), "--mute-guard", str(os.getpid())]
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    try:
        return subprocess.Popen(cmd, env=env, creationflags=0x08000000 | 0x00000200,  # NO_WINDOW | NEW_GROUP
                                close_fds=True)
    except Exception as e:  # noqa
        log.warning("сторож звука Манго не запустился: %s", e)


def guard_main(pid):
    """Режим сторожа: ждём, пока программа завершится, и если Манго осталась заглушённой, включаем её."""
    import psutil
    try:
        psutil.Process(pid).wait()
    except psutil.NoSuchProcess:
        pass
    except Exception:  # noqa
        while psutil.pid_exists(pid):
            time.sleep(2)
    if _flag_set():
        unmute(force=True)


# ---------------------------------------------------------------- «глазик» в Манго
# Манго пишет журнал пачками по 4–8 КБ, поэтому строка о нажатом «глазике» может дойти
# до нас через десятки секунд. Зато по индикатору уровня видно сразу: Манго перестала
# подавать звук рингтона. Индикатор сессии показывает сигнал до нашего глушения.

def _peak_here(meters):
    return max((m.GetPeakValue() for m in meters), default=None)


class MangoLevel:
    """Читает уровень звука Манго. Список сессий обновляется раз в 2 секунды."""

    def __init__(self):
        self.meters, self.at = [], 0.0

    def _refresh(self):
        from pycaw.pycaw import IAudioMeterInformation
        self.meters = [v.QueryInterface(IAudioMeterInformation) for v in _mango_volumes()]
        self.at = time.time()

    def peak(self):
        def f():
            if time.time() - self.at > 2:
                self._refresh()
            return _peak_here(self.meters)
        return _in_worker(f)


class EyeDetector:
    """Решает по уровню звука Манго, замолчала ли она посреди звонка.

    feed(t, peak) возвращает "stop", когда Манго молчит дольше порога после того, как
    звучала, и "resume", если звук вернулся вскоре после stop (значит, это была пауза
    в самой мелодии; порог увеличивается и запоминается)."""

    LOUD = 0.01
    RESUME_WITHIN = 8.0

    def __init__(self, threshold=2.5):
        self.threshold = threshold
        self.heard = False
        self.silent_since = None
        self.stopped_at = None
        self.gaps = []          # паузы в мелодии Манго, для лога
        self.learned = None     # новый порог, если узнали более длинную паузу
        self.done = False

    def feed(self, t, peak):
        if self.done or peak is None:
            return None
        if peak > self.LOUD:
            act = None
            if self.silent_since is not None and self.heard:
                gap = t - self.silent_since
                self.gaps.append(round(gap, 2))
                if self.stopped_at is not None:
                    if t - self.stopped_at <= self.RESUME_WITHIN:
                        self.learned = round(min(10.0, max(self.threshold, gap + 1.0)), 1)
                        self.threshold = self.learned
                        act = "resume"
                    else:
                        self.done = True   # вероятно, уже разговор: больше не вмешиваемся
                        return None
                    self.stopped_at = None
            self.heard = True
            self.silent_since = None
            return act
        if not self.heard:
            return None
        if self.silent_since is None:
            self.silent_since = t
        if self.stopped_at is None and t - self.silent_since >= self.threshold:
            self.stopped_at = t
            return "stop"
        return None


# ---------------------------------------------------------------- окна Манго (для разбора глазика)
_pids, _pids_at = set(), 0.0


def popup_windows():
    """Небольшие окна Манго (всплывашка звонка): {hwnd: (видно, ширина, высота, x, y)}."""
    import ctypes
    import ctypes.wintypes as wt
    import psutil
    u = ctypes.windll.user32
    global _pids, _pids_at
    if time.time() - _pids_at > 10:
        try:
            _pids = {p.pid for p in psutil.process_iter(["name"])
                     if (p.info["name"] or "").lower() == "mango-talker.exe"}
        except Exception:  # noqa
            _pids = set()
        _pids_at = time.time()
    pids = _pids
    out = {}

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(h, _l):
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids:
            c = ctypes.create_unicode_buffer(128)
            u.GetClassNameW(h, c, 128)
            if c.value.startswith("Qt") and "ToolSaveBits" in c.value:
                r = wt.RECT()
                u.GetWindowRect(h, ctypes.byref(r))
                out[h] = (bool(u.IsWindowVisible(h)), r.right - r.left, r.bottom - r.top, r.left, r.top)
        return True
    u.EnumWindows(cb, 0)
    return out


# ---------------------------------------------------------------- клик по окошку звонка Манго
POPUP_CLASS = "ToolSaveBits"     # у всплывашки входящего Манго класс вида Qt683QWindowToolSaveBits


def is_mango_popup(hwnd, pids=None):
    """Окно (или его корень) — всплывашка звонка Манго?"""
    import ctypes
    import ctypes.wintypes as wt
    u = ctypes.windll.user32
    u.GetAncestor.argtypes = (wt.HWND, wt.UINT)
    u.GetAncestor.restype = wt.HWND
    root = u.GetAncestor(hwnd, 2) or hwnd            # GA_ROOT
    c = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(root, c, 128)
    if POPUP_CLASS not in c.value:
        return False
    pid = wt.DWORD()
    u.GetWindowThreadProcessId(root, ctypes.byref(pid))
    if pids is None:
        global _pids, _pids_at
        if time.time() - _pids_at > 10 or pid.value not in _pids:
            import psutil
            try:
                _pids = {p.pid for p in psutil.process_iter(["name"])
                         if (p.info["name"] or "").lower() == "mango-talker.exe"}
            except Exception:  # noqa
                pass
            _pids_at = time.time()
        pids = _pids
    return pid.value in pids


class ClickWatch:
    """Пока звонит: ловит клик мыши по всплывашке звонка Манго и сразу зовёт on_click.
    Любая кнопка там (принять, отклонить, глазик) означает, что нашей мелодии пора замолчать."""

    def __init__(self, on_click, max_sec=180, pids=None):
        self.on_click = on_click
        self.max_sec = max_sec
        self.pids = pids
        self.tid = None
        self.fired = False
        self._ready = threading.Event()
        self.th = threading.Thread(target=self._run, name="mango-clicks", daemon=True)
        self.th.start()
        self._ready.wait(2)

    def _run(self):
        import ctypes
        import ctypes.wintypes as wt
        u, k = ctypes.windll.user32, ctypes.windll.kernel32
        self.tid = k.GetCurrentThreadId()

        class MSLL(ctypes.Structure):
            _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                        ("time", wt.DWORD), ("extra", ctypes.c_void_p)]
        PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)
        u.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM)
        u.CallNextHookEx.restype = ctypes.c_ssize_t
        u.SetWindowsHookExW.argtypes = (ctypes.c_int, PROC, ctypes.c_void_p, wt.DWORD)
        u.SetWindowsHookExW.restype = ctypes.c_void_p
        u.WindowFromPoint.argtypes = (wt.POINT,)
        u.WindowFromPoint.restype = wt.HWND

        def proc(code, wp, lp):
            if code == 0 and wp in (0x0201, 0x0204) and not self.fired:   # левая / правая кнопка
                try:
                    pt = ctypes.cast(lp, ctypes.POINTER(MSLL)).contents.pt
                    h = u.WindowFromPoint(pt)
                    if h and is_mango_popup(h, self.pids):
                        self.fired = True
                        threading.Thread(target=self.on_click, daemon=True).start()
                except Exception as e:  # noqa
                    log.warning("клик по Манго: %s", e)
            return u.CallNextHookEx(None, code, wp, lp)
        self._proc = PROC(proc)
        k.GetModuleHandleW.argtypes = (wt.LPCWSTR,)
        k.GetModuleHandleW.restype = ctypes.c_void_p
        hook = u.SetWindowsHookExW(14, self._proc, k.GetModuleHandleW(None), 0)   # WH_MOUSE_LL
        if not hook:
            log.warning("не удалось следить за кликами по Манго (%s)", k.GetLastError())
            self._ready.set()
            return
        timer = threading.Timer(self.max_sec, self.stop)
        timer.daemon = True
        timer.start()
        self._ready.set()
        msg = wt.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        timer.cancel()
        u.UnhookWindowsHookEx(ctypes.c_void_p(hook))

    def stop(self):
        if self.tid:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(self.tid, 0x0012, 0, 0)   # WM_QUIT
            self.tid = None
