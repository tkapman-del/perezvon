"""«Свой рингтон» — свои рингтоны для Манго Офис (M.TALKER)."""
import json
import os
import random
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import webview  # noqa: E402

import core  # noqa: E402
import mangomute  # noqa: E402
import synth  # noqa: E402
import updater  # noqa: E402



def resource(name):
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    return base / name


class App:
    def __init__(self, start_hidden=False):
        self.store = core.Store()
        self.store.ensure_builtins()
        self.ring = core.Player()
        self.ring2 = core.Player()
        self.preview_player = core.Player()
        self.window = None
        self.tray = None
        self.ringing = None          # info о текущем звонке
        self.ring_started = 0
        self._click = None           # слежение за кликами по окошку Манго
        self.start_hidden = start_hidden
        self.quitting = False
        self.watcher = core.MangoWatcher(self._log_path, self.on_event)
        self.watcher.start()
        self._mango = None
        threading.Thread(target=self._status_loop, daemon=True).start()
        self.update = None           # данные о новой версии с GitHub
        self.update_busy = ""        # checking | downloading
        self.update_progress = 0.0
        self.update_error = ""
        self._update_notified = ""
        threading.Thread(target=self._update_loop, daemon=True).start()

    # ------------------------------------------------------------ helpers
    @property
    def s(self):
        return self.store.settings

    def _log_path(self):
        return self.s.get("log_path") or str(core.MANGO_LOG)

    def _status_loop(self):
        while True:
            self._mango = core.mango_running()
            time.sleep(5)

    def _in_quiet(self):
        q = self.s["quiet"]
        if not q.get("enabled"):
            return False
        now = datetime.now()
        if q.get("weekends") and now.weekday() >= 5:
            return True
        try:
            f = datetime.strptime(q["from"], "%H:%M").time()
            t = datetime.strptime(q["to"], "%H:%M").time()
        except ValueError:
            return False
        cur = now.time()
        return (f <= cur < t) if f < t else (cur >= f or cur < t)

    def _match_rule(self, number, name):
        digits = re.sub(r"\D", "", number or "")
        for r in self.s.get("rules", []):
            pat = (r.get("pattern") or "").strip()
            if not pat or not self.store.tone(r.get("tone")):
                continue
            if re.search(r"[^\d*+\s()-]", pat):          # текст — ищем в имени
                if pat.lower() in (name or "").lower():
                    return r
                continue
            p = re.sub(r"[^\d*]", "", pat)
            rx = "^" + re.escape(p).replace(r"\*", ".*") + "$"
            if re.match(rx, digits) or (len(p) >= 10 and "*" not in p and digits.endswith(p[-10:])):
                return r
        return None

    def pick_tone(self, number="", name=""):
        r = self._match_rule(number, name)
        if r:
            return self.store.tone(r["tone"]), f"правило «{r.get('label') or r['pattern']}»"
        digits = re.sub(r"\D", "", number or "")
        is_internal = number and (not digits or len(digits) <= int(self.s.get("internal_max_len", 5)))
        if is_internal and self.store.tone(self.s.get("internal_tone")):
            return self.store.tone(self.s["internal_tone"]), "внутренний звонок"
        lib = [t for t in self.store.library if os.path.exists(t["file"])]
        mode = self.s.get("mode")
        if mode == "shuffle_fav":
            fav = [t for t in lib if t.get("favorite")]
            if fav:
                return random.choice(fav), "случайный из избранного"
        if mode == "shuffle_top":
            top = [t for t in lib if t.get("rating", 0) >= 3]
            if top:
                w = [t["rating"] ** 2 for t in top]
                return random.choices(top, weights=w)[0], "случайный из топа"
        t = self.store.tone(self.s.get("default_tone"))
        if t and os.path.exists(t["file"]):
            return t, "по умолчанию"
        return (lib[0] if lib else None), "по умолчанию"

    def _notify(self, text, title=core.APP):
        if self.s.get("notify") and self.tray:
            try:
                self.tray.notify(text, title)
            except Exception:
                pass

    # ------------------------------------------------------------ events
    def on_event(self, ev, info):
        try:
            if ev == "ring_start":
                self.start_ring(info.get("number", ""), info.get("name", ""))
            elif ev == "ring_stop":
                self.stop_ring()
            elif ev == "wait_start" and self.s.get("call_waiting"):
                t = self.store.tone(self.s.get("call_waiting_tone"))
                if t and self.s.get("enabled"):
                    self.ring.play(t["file"], self.s["call_waiting_volume"] / 100, loop=True, device=self.s["device"],
                                   max_sec=self.s["max_ring"])
            elif ev == "wait_stop":
                if not self.ringing:
                    self.ring.stop()
        except Exception as e:
            core.log.exception("ошибка обработки события %s", ev)

    def start_ring(self, number="", name="", test=False):
        muted = time.time() < self.s.get("muted_until", 0) or not self.s.get("enabled")
        tone, why = self.pick_tone(number, name)
        quiet = self._in_quiet()
        vol = (self.s["quiet"]["volume"] if quiet else self.s["volume"]) / 100
        who = name if name and name != number else ""
        self.ringing = {"number": number, "name": who, "tone": tone["name"] if tone else "", "why": why,
                        "muted": muted, "quiet": quiet, "test": test}
        self.ring_started = time.time()
        if tone and not muted:
            self._play_tone(tone["file"], vol)
            if not test:
                tone["plays"] = tone.get("plays", 0) + 1
                self.store.save()
                self._watch_clicks(self.ringing)
                if self.s.get("mute_mango", True):
                    mangomute.mute()
                    threading.Thread(target=self._watch_eye, args=(self.ringing, tone["file"], vol),
                                     daemon=True).start()
        label = " ".join(x for x in (who, number) if x) or "неизвестный номер"
        self._notify(f"{label}\n♪ {tone['name'] if tone else '—'}" + (" (без звука)" if muted else ""),
                     "Тестовый звонок" if test else "Входящий звонок")

    def _play_tone(self, file, vol, fade=True):
        for pl, dev in ((self.ring, self.s["device"]), (self.ring2, self.s.get("device2"))):
            if pl is self.ring2 and not dev:
                continue
            try:
                pl.play(file, vol, loop=True, fade_in=self.s["fade_in"] if fade else 0,
                        start_volume=self.s["start_volume"] / 100 if fade else 1.0, device=dev,
                        max_sec=self.s["max_ring"])
            except Exception:  # noqa
                core.log.exception("не удалось проиграть мелодию")

    def _watch_clicks(self, call):
        """Клик по окошку звонка Манго (глазик, принять, отклонить) — мелодия молкнет сразу."""
        def hit():
            if self.ringing is call:
                core.log.info("клик по окошку звонка Манго через %.1f с, останавливаю мелодию",
                              time.time() - self.ring_started)
                self.ring.stop()
                self.ring2.stop()
                mangomute.unmute()
                call["ignored"] = True
        try:
            if self._click:
                self._click.stop()
            self._click = mangomute.ClickWatch(hit, max_sec=self.s["max_ring"] + 10)
        except Exception as e:  # noqa
            core.log.warning("слежение за кликами по Манго не запустилось: %s", e)

    def _watch_eye(self, call, file, vol):
        """Глазик в Манго: журнал приходит с опозданием, поэтому слушаем, не замолчала ли Манго."""
        det = mangomute.EyeDetector(float(self.s.get("mango_gap", 2.5)))
        level = mangomute.MangoLevel()
        t0 = time.time()
        wins = None
        try:
            while self.ringing is call and time.time() - t0 < self.s["max_ring"] + 5:
                try:
                    w = mangomute.popup_windows()
                    if w != wins:
                        core.log.info("окна Манго (+%.1f с): %s", time.time() - t0,
                                      {h: v for h, v in w.items() if (wins or {}).get(h) != v}
                                      or "закрыты: %s" % [h for h in (wins or {}) if h not in w])
                        wins = w
                except Exception as e:  # noqa
                    core.log.warning("окна Манго: %s", e)
                act = det.feed(time.time(), level.peak())
                if act == "stop":
                    core.log.info("Манго замолчала посреди звонка (глазик?), останавливаю мелодию")
                    self.ring.stop()
                    self.ring2.stop()
                    mangomute.unmute()
                    call["ignored"] = True
                elif act == "resume" and self.ringing is call:
                    core.log.info("это была пауза в мелодии Манго, продолжаю; порог теперь %s с", det.threshold)
                    call["ignored"] = False
                    mangomute.mute()
                    self._play_tone(file, vol, fade=False)
                time.sleep(0.1)
        except Exception as e:  # noqa
            core.log.warning("слежение за звуком Манго прервано: %s", e)
        core.log.info("звук Манго за звонок: %s, паузы %s, порог %s с",
                      "был" if det.heard else "не было", det.gaps[:10], det.threshold)
        if det.learned and det.learned != self.s.get("mango_gap"):
            self.s["mango_gap"] = det.learned
            self.store.save()

    def stop_ring(self):
        self.ring.stop()
        self.ring2.stop()
        mangomute.unmute()
        if self._click:
            self._click.stop()
            self._click = None
        if self.ringing:
            r = self.ringing
            if not r.get("test"):
                self.store.log_call({"at": core.now_iso(), "number": r["number"], "name": r["name"],
                                     "tone": r["tone"], "why": r["why"], "muted": r["muted"],
                                     "rang": round(time.time() - self.ring_started, 1)})
        self.ringing = None

    # ------------------------------------------------------------ updates
    def _after_start(self):
        """Вызывается, когда окно поднялось."""
        updater.cleanup()
        mangomute.unmute()                 # если в прошлый раз упали посреди звонка
        self._guard = mangomute.start_guard()
        args = sys.argv[1:]
        if "--updated" in args:
            updater.mark_started()
            core.log.info("запущена после обновления")
        if "--rollback" in args:
            i = args.index("--rollback")
            bad = args[i + 1] if i + 1 < len(args) else ""
            self.s["skip_version"] = bad
            core.log.error("версия %s не запустилась, вернулись на %s", bad, core.VERSION)
            self._notify(f"Новая версия {bad} не запустилась, поэтому вернул {core.VERSION}. "
                         "Пожалуйста, сообщи о проблеме в Настройках.", "Обновление откатилось")
        last = self.s.get("last_version")
        if last and last != core.VERSION and "--rollback" not in args:
            self._notify(f"«Свой рингтон» обновлён до версии {core.VERSION}.")
        self.s["last_version"] = core.VERSION
        self.store.save()

    def _update_loop(self):
        time.sleep(20)
        while True:
            if self.s.get("auto_update", True):
                self.check_update()
            time.sleep(6 * 3600)

    def check_update(self):
        if self.update_busy:
            return {"busy": True}
        self.update_busy = "checking"
        self.update_error = ""
        try:
            self.update, meta = updater.check(self.s.get("update_channel", "stable"),
                                              self.s.get("update_manifests"), self.s.get("skip_version", ""))
            if meta["manifests"] and meta["manifests"] != self.s.get("update_manifests"):
                core.log.info("адреса обновлений изменились: %s", meta["manifests"])
                self.s["update_manifests"] = meta["manifests"]
                self.store.save()
            if meta["links"] is not None and meta["links"] != self.s.get("links"):
                self.s["links"] = meta["links"]
                self.store.save()
            core.log.info("проверка обновлений: %s", self.update["version"] if self.update else "нет новых")
        except Exception as e:
            core.log.warning("проверка обновлений не удалась: %s", e)
            self.update_error = f"Не удалось проверить обновления: {e}"
        finally:
            self.update_busy = ""
        if self.update and self._update_notified != self.update["version"]:
            self._update_notified = self.update["version"]
            self._notify(f"Доступна новая версия {self.update['version']}. Обновить можно в окне программы или из трея.")
            self._refresh_tray()
        return {"update": self.update, "error": self.update_error}

    def install_update(self):
        if not self.update:
            return {"ok": False, "error": "Нет новой версии."}
        if not updater.is_frozen():
            self.open_url(self.update["page"])
            return {"ok": False, "error": "Это запуск из исходников: открыл страницу релиза."}
        if self.update_busy:
            return {"ok": False, "error": "Уже идёт."}
        self.update_busy = "downloading"
        self.update_progress = 0.0
        self.update_error = ""
        core.log.info("обновление до %s: скачиваю", self.update["version"])
        try:
            updater.download_and_install(self.update, lambda p: setattr(self, "update_progress", p))
        except Exception as e:
            core.log.warning("обновление не удалось: %s", e)
            self.update_busy = ""
            self.update_error = str(e)
            return {"ok": False, "error": str(e)}
        core.log.info("обновление до %s: перезапуск", self.update["version"])
        threading.Timer(0.5, self.quit).start()
        return {"ok": True}

    def _install_from_tray(self):
        r = self.install_update()
        if not r.get("ok") and r.get("error"):
            self._notify(r["error"], "Обновление")

    # ------------------------------------------------------------ problem report
    def _diagnostics(self):
        """Сводка для отчёта о проблеме. Без номеров, имён и пути с именем пользователя."""
        import platform
        home = str(Path.home())

        def anon(x):
            return str(x).replace(home, "%USERPROFILE%")

        def scrub(t):
            return re.sub(r"\d{5,}", "#", t)

        w = self.watcher
        mexe = core.mango_exe()
        lp = Path(self._log_path())
        st = lp.stat() if lp.exists() else None
        lines = [
            f"Свой рингтон {core.VERSION} ({'exe' if updater.is_frozen() else 'исходники'}), канал {self.s.get('update_channel')}",
            f"Windows: {platform.platform()}",
            f"Папка программы: {anon(Path(sys.executable).parent)}",
            f"Манго запущен: {self._mango}; версия: {core.file_version(mexe) if mexe else '?'}; статус: {w.mango_status or '?'}",
            f"Журнал Манго: {anon(lp)}; есть: {bool(st)}"
            + (f"; {st.st_size // 1024} КБ, изменён {datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M}" if st else ""),
            f"Ошибка чтения: {w.error or 'нет'}; событий с запуска: {w.events}; последнее: {w.last_event[0] or '—'}"
            + (f" в {datetime.fromtimestamp(w.last_event[1]):%H:%M:%S}" if w.last_event[1] else ""),
            f"Режим: {self.s.get('mode')}, громкость {self.s.get('volume')}%, "
            f"устройство: {'выбрано' if self.s.get('device') else 'по умолчанию'}{', дубль' if self.s.get('device2') else ''}, "
            f"правил: {len(self.s.get('rules', []))}, тихие часы: {self.s['quiet'].get('enabled')}, "
            f"автозапуск: {self.s.get('autostart')}, включено: {self.s.get('enabled')}",
            f"Мелодий: {len(self.store.library)}, звонков в истории: {len(self.store.history)}, "
            f"устройств вывода: {len(core.playback_devices())}",
        ]
        out = "\n".join(lines)
        try:
            tail = core.LOG_FILE.read_text("utf-8", "replace").splitlines()[-150:]
            out += "\n\n--- журнал программы ---\n" + scrub(anon("\n".join(tail)))
        except OSError:
            pass
        if st:
            try:
                with open(lp, "rb") as f:
                    f.seek(max(0, st.st_size - 3_000_000))
                    tg = [ln for ln in f.read().decode("utf-8", "replace").splitlines() if '"phone.tonegen"' in ln][-30:]
                out += "\n\n--- сигналы Манго (последние 30) ---\n" + scrub("\n".join(tg))
            except OSError:
                pass
        return out

    def report_problem(self, text):
        """Сохраняет отчёт на рабочий стол и открывает страницу, куда его отправить."""
        import urllib.parse
        core.log.info("готовлю отчёт о проблеме")
        diag = self._diagnostics()
        desk = Path.home() / "Desktop"
        if not desk.exists():
            desk = core.DATA
        f = desk / f"perezvon-otchet-{datetime.now():%Y%m%d-%H%M}.txt"
        f.write_text(f"Что случилось:\n{text or '(не написано)'}\n\n{diag}\n", encoding="utf-8")
        support = (self.s.get("links") or {}).get("support")
        if support:
            self.open_url(support)
        else:
            body = (f"**Что случилось:**\n{text or ''}\n\n**Версия:** {core.VERSION}\n\n"
                    f"Перетащи сюда файл `{f.name}` с рабочего стола.")
            q = urllib.parse.urlencode({"title": (text or "Проблема")[:80], "body": body})
            self.open_url(f"https://github.com/{updater.REPO}/issues/new?{q}")
        open_select(f)
        return {"ok": True, "file": f.name, "support": support or "github"}

    # ------------------------------------------------------------ first-run wizard
    def wizard_check(self):
        lp = Path(self._log_path())
        mexe = core.mango_exe()
        return {"mango": core.mango_running(), "log": lp.exists(), "log_path": str(lp),
                "mango_version": core.file_version(mexe) if mexe else ""}

    def pick_log(self):
        r = self.window.create_file_dialog(webview.FileDialog.OPEN, file_types=("Журнал (*.log)", "Все файлы (*.*)"))
        if r:
            self.set_setting("log_path", r[0])
            return r[0]
        return ""

    def finish_wizard(self, autostart):
        self.s["onboarded"] = True
        self.s["hint_done"] = True
        self.store.save()
        if autostart is not None:
            self.set_setting("autostart", bool(autostart))
        core.log.info("мастер первого запуска пройден")
        return True

    # ------------------------------------------------------------ JS API
    def get_state(self):
        lib = []
        for t in self.store.library:
            d = dict(t)
            d["missing"] = not os.path.exists(t["file"])
            lib.append(d)
        log_exists = Path(self._log_path()).exists()
        return {
            "version": core.VERSION,
            "settings": self.s,
            "library": lib,
            "history": list(reversed(self.store.history[-100:])),
            "devices": core.playback_devices(),
            "status": {
                "mango": self._mango, "log": log_exists, "log_path": self._log_path(),
                "error": self.watcher.error, "ringing": self.ringing,
                "muted": time.time() < self.s.get("muted_until", 0),
                "muted_until": self.s.get("muted_until", 0),
                "quiet_now": self._in_quiet(), "previewing": self.preview_player.playing,
                "update": self.update, "update_busy": self.update_busy,
                "update_progress": round(self.update_progress, 3), "update_error": self.update_error,
                "mango_status": self.watcher.mango_status,
            },
        }

    def get_status(self):
        return self.get_state()["status"]

    def set_setting(self, key, value):
        if key.startswith("quiet."):
            self.s["quiet"][key.split(".", 1)[1]] = value
        else:
            self.s[key] = value
        if key == "autostart":
            set_autostart(bool(value))
        self.store.save()
        return True

    def mute(self, minutes):
        self.s["muted_until"] = time.time() + minutes * 60 if minutes else 0
        self.store.save()
        if minutes:
            self.stop_ring()
        self._refresh_tray()
        return True

    # --- библиотека
    def preview(self, tid):
        t = self.store.tone(tid)
        if not t:
            return False
        self.preview_player.play(t["file"], self.s["volume"] / 100, loop=False, device=self.s["device"])
        return True

    def stop_preview(self):
        self.preview_player.stop()
        return True

    def set_rating(self, tid, n):
        t = self.store.tone(tid)
        if t:
            t["rating"] = 0 if t.get("rating") == n else int(n)
            self.store.save()
        return True

    def toggle_fav(self, tid):
        t = self.store.tone(tid)
        if t:
            t["favorite"] = not t.get("favorite")
            self.store.save()
        return True

    def rename(self, tid, name):
        t = self.store.tone(tid)
        if t and name.strip():
            t["name"] = name.strip()[:60]
            self.store.save()
        return True

    def delete_tone(self, tid):
        t = self.store.tone(tid)
        if not t or t["source"] == "builtin":
            return False
        self.store.library.remove(t)
        try:
            if Path(t["file"]).parent == core.TONES:
                os.remove(t["file"])
        except OSError:
            pass
        for k in ("default_tone", "internal_tone", "call_waiting_tone"):
            if self.s.get(k) == tid:
                self.s[k] = "builtin:morning" if k == "default_tone" else ("builtin:wait" if k == "call_waiting_tone" else "")
        self.store.save()
        return True

    def add_files(self):
        res = self.window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True,
                                             file_types=("Аудио (*.mp3;*.wav;*.flac;*.ogg)",))
        added = 0
        for src in res or []:
            src = Path(src)
            if src.suffix.lower() not in core.AUDIO_EXT:
                continue
            dest = core.TONES / f"user_{int(time.time()*1000)}_{src.name}"
            shutil.copy2(src, dest)
            try:
                core.decode(str(dest))
            except Exception:
                dest.unlink(missing_ok=True)
                continue
            self.store.add_tone(name=src.stem[:60], file=str(dest), source="file", desc="Свой файл")
            added += 1
        return added

    def generate_tone(self):
        name, desc, st, seed = synth.generate()
        dest = core.TONES / f"gen_{seed}.wav"
        synth.save_wav(dest, st)
        t = self.store.add_tone(name=name, desc=desc, file=str(dest), source="generated", author=core.APP,
                                license="свободно")
        return t["id"]

    # --- каталог Freesound
    def catalog_search(self, query, sort, max_dur, min_votes, page, cc0):
        try:
            res = core.freesound_search(self.s.get("freesound_key"), query, sort, max_dur, min_votes, page, cc0)
            have = {t.get("fs_id") for t in self.store.library}
            for r in res["results"]:
                r["in_library"] = r["fs_id"] in have
            return {"ok": True, **res}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def catalog_preview(self, url):
        try:
            cache = Path(tempfile.gettempdir()) / "perezvon_preview"
            cache.mkdir(exist_ok=True)
            dest = cache / (str(abs(hash(url))) + ".mp3")
            if not dest.exists():
                core.download(url, dest)
            self.preview_player.play(str(dest), self.s["volume"] / 100, loop=False, device=self.s["device"])
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def catalog_add(self, item):
        try:
            dest = core.TONES / f"fs_{item['fs_id']}.mp3"
            core.download(item["preview"], dest)
            name = re.sub(r"\.(wav|mp3|aiff?|flac|ogg)$", "", item["name"], flags=re.I)[:60]
            t = self.store.add_tone(name=name, file=str(dest), source="freesound", fs_id=item["fs_id"],
                                    author=item["author"], license=item["license"], url=item["url"],
                                    desc=f"Freesound · ★{item['rating']} ({item['votes']} оценок)",
                                    community_rating=item["rating"], community_votes=item["votes"])
            return {"ok": True, "id": t["id"]}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # --- подборки (поделиться с коллегами)
    def export_pack(self, ids):
        tones = [self.store.tone(i) for i in ids]
        tones = [t for t in tones if t and os.path.exists(t["file"])]
        if not tones:
            return {"ok": False, "error": "Нечего экспортировать"}
        res = self.window.create_file_dialog(webview.FileDialog.SAVE, save_filename="Моя подборка.perezvon",
                                             file_types=("Подборка мелодий (*.perezvon)",))
        if not res:
            return {"ok": False}
        path = res if isinstance(res, str) else res[0]
        manifest = {"app": "Perezvon", "version": core.VERSION, "created": core.now_iso(),
                    "from": os.environ.get("USERNAME", ""), "tones": []}
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for i, t in enumerate(tones):
                arc = f"tones/{i:02d}{Path(t['file']).suffix}"
                z.write(t["file"], arc)
                manifest["tones"].append({k: t.get(k) for k in ("name", "desc", "author", "license", "url",
                                                                "rating", "source", "fs_id")} | {"file": arc})
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
        return {"ok": True, "count": len(tones), "path": path}

    def import_pack(self, path=None):
        if not path:
            res = self.window.create_file_dialog(webview.FileDialog.OPEN,
                                                 file_types=("Подборка мелодий (*.perezvon;*.zip)",))
            if not res:
                return {"ok": False}
            path = res[0]
        try:
            with zipfile.ZipFile(path) as z:
                m = json.loads(z.read("manifest.json").decode("utf-8"))
                frm = m.get("from") or Path(path).stem
                n = 0
                for t in m.get("tones", []):
                    if t.get("fs_id") and any(x.get("fs_id") == t["fs_id"] for x in self.store.library):
                        continue
                    data = z.read(t["file"])
                    dest = core.TONES / f"pack_{int(time.time()*1000)}_{n}{Path(t['file']).suffix}"
                    dest.write_bytes(data)
                    self.store.add_tone(name=t.get("name") or "Без названия", desc=t.get("desc", ""), file=str(dest),
                                        source="pack", author=t.get("author", ""), license=t.get("license", ""),
                                        url=t.get("url", ""), fs_id=t.get("fs_id"),
                                        pack_rating=t.get("rating", 0), pack_from=frm)
                    n += 1
            return {"ok": True, "count": n}
        except Exception as e:
            return {"ok": False, "error": f"Не удалось открыть подборку: {e}"}

    # --- прочее
    def test_call(self, seconds=8):
        if self.ringing:
            self.stop_ring()
            return False
        self.start_ring("74951234567", "Тестовый звонок", test=True)

        def end():
            time.sleep(seconds)
            if self.ringing and self.ringing.get("test"):
                self.stop_ring()
        threading.Thread(target=end, daemon=True).start()
        return True

    def stop_ring_api(self):
        self.stop_ring()
        return True

    def clear_history(self):
        self.store.history.clear()
        self.store.save()
        return True

    def open_folder(self):
        os.startfile(core.DATA)
        return True

    def open_url(self, url):
        import webbrowser
        if url.startswith("https://"):
            webbrowser.open(url)
        return True

    def hide(self):
        self.window.hide()
        return True

    # ------------------------------------------------------------ tray
    def _tray_image(self):
        from PIL import Image
        return Image.open(resource("icon.png"))

    def _refresh_tray(self):
        if self.tray:
            try:
                self.tray.update_menu()
            except Exception:
                pass

    def start_tray(self):
        import pystray
        from pystray import Menu, MenuItem as I

        def muted(_=None):
            return time.time() < self.s.get("muted_until", 0)

        menu = Menu(
            I("Открыть «Свой рингтон»", lambda: self.show(), default=True),
            I("Тестовый звонок", lambda: self.test_call()),
            I(lambda i: f"⬆ Обновить до {self.update['version']}" if self.update else "Обновить",
              lambda: threading.Thread(target=self._install_from_tray, daemon=True).start(),
              visible=lambda i: bool(self.update)),
            Menu.SEPARATOR,
            I("Без звука на 1 час", lambda: self.mute(60), checked=lambda i: muted(), visible=lambda i: not muted()),
            I("Включить звук", lambda: self.mute(0), visible=lambda i: muted()),
            I("Рингтоны включены", lambda: (self.set_setting("enabled", not self.s["enabled"]), self._refresh_tray()),
              checked=lambda i: self.s.get("enabled")),
            Menu.SEPARATOR,
            I("Выход", lambda: self.quit()),
        )
        self.tray = pystray.Icon("Perezvon", self._tray_image(), core.APP, menu)
        self.tray.run_detached()

    def show(self):
        if self.window:
            self.window.show()
            self.window.restore()

    def quit(self):
        self.quitting = True
        mangomute.unmute()
        self.ring.stop(True)
        self.ring2.stop(True)
        self.preview_player.stop(True)
        if self.tray:
            self.tray.stop()
        if self.window:
            self.window.destroy()


API_METHODS = ["get_state", "get_status", "set_setting", "mute", "preview", "stop_preview", "set_rating",
               "toggle_fav", "rename", "delete_tone", "add_files", "generate_tone", "catalog_search",
               "catalog_preview", "catalog_add", "export_pack", "import_pack", "test_call", "stop_ring_api",
               "clear_history", "open_folder", "open_url", "hide", "check_update", "install_update",
               "report_problem", "wizard_check", "pick_log", "finish_wizard"]


class Api:
    """Только то, что видно из интерфейса (pywebview не лезет во внутренности App)."""

    def __init__(self, app):
        self._app = app


def _mk(name):
    def f(self, *args):
        return getattr(self._app, name)(*args)
    f.__name__ = name
    return f


for _n in API_METHODS:
    setattr(Api, _n, _mk(_n))


def open_select(path):
    """Открывает Проводник с выделенным файлом."""
    import subprocess
    try:
        subprocess.Popen(["explorer", "/select,", str(path)])
    except OSError:
        pass


# ---------------------------------------------------------------- autostart
def set_autostart(on):
    import winreg
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                         winreg.KEY_SET_VALUE)
    try:
        if on:
            exe = sys.executable if getattr(sys, "frozen", False) else f'"{sys.executable}" "{Path(__file__).resolve()}"'
            cmd = f'"{exe}" --tray' if getattr(sys, "frozen", False) else f"{exe} --tray"
            winreg.SetValueEx(key, "Perezvon", 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, "Perezvon")
            except FileNotFoundError:
                pass
    finally:
        winreg.CloseKey(key)


# ---------------------------------------------------------------- single instance
def single_instance(app_ref):
    """Второй запуск просит первый показать окно (или импортировать подборку) и выходит."""
    msg = "show"
    if len(sys.argv) > 1 and sys.argv[1].lower().endswith((".perezvon", ".zip")):
        msg = "import:" + sys.argv[1]
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    # После обновления/отката прежняя копия может ещё закрываться: ждём её до 60 секунд.
    after_update = "--updated" in sys.argv or "--rollback" in sys.argv
    wait_until = time.time() + (60 if after_update else 0)
    while True:
        app_ref["_mutex"] = k32.CreateMutexW(None, False, "Local\\PerezvonSingleInstance")
        busy = k32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
        if not busy or time.time() >= wait_until:
            break
        k32.CloseHandle(app_ref["_mutex"])
        time.sleep(0.5)
    if busy:
        core.log.info("«Свой рингтон» уже запущен%s, передаю ему управление",
                      " (прежняя копия не закрылась за минуту)" if after_update else "")
    port_file = core.DATA / "instance.port"
    if busy:
        try:
            port = int(port_file.read_text())
            with socket.create_connection(("127.0.0.1", port), timeout=2) as c:
                c.sendall(msg.encode("utf-8"))
        except (OSError, ValueError):
            pass
        sys.exit(0)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)
    core.DATA.mkdir(parents=True, exist_ok=True)
    port_file.write_text(str(srv.getsockname()[1]))

    def serve():
        while True:
            c, _ = srv.accept()
            with c:
                data = c.recv(4096).decode("utf-8", "replace")
            a = app_ref.get("app")
            if not a:
                continue
            if data.startswith("import:"):
                r = a.import_pack(data[7:])
                a.show()
                if r.get("ok"):
                    a._notify(f"Добавлено мелодий: {r['count']}", "Подборка импортирована")
            else:
                a.show()
    threading.Thread(target=serve, daemon=True).start()


def main():
    core.setup_logging()
    mangomute.FLAG = str(core.DATA / "mango_muted")
    if "--mute-guard" in sys.argv:
        mangomute.guard_main(int(sys.argv[sys.argv.index("--mute-guard") + 1]))
        return
    core.log.info("старт %s, аргументы: %s", core.VERSION, " ".join(a for a in sys.argv[1:] if a.startswith("--")))
    ref = {}
    single_instance(ref)
    hidden = "--tray" in sys.argv
    app = App(start_hidden=hidden)
    ref["app"] = app
    html = resource("ui.html").read_text("utf-8")
    win = webview.create_window(f"{core.APP}", html=html, js_api=Api(app), width=1040, height=720,
                                min_size=(820, 560), hidden=hidden, background_color="#0f1115")
    app.window = win

    def on_closing():
        if app.quitting:
            return True
        win.hide()
        if not getattr(app, "_told_tray", False):
            app._told_tray = True
            app._notify("«Свой рингтон» работает в трее и ждёт звонков.")
        return False

    win.events.closing += on_closing

    def started():
        app.start_tray()
        app._after_start()
        if len(sys.argv) > 1 and sys.argv[1].lower().endswith((".perezvon", ".zip")):
            app.import_pack(sys.argv[1])

    core.log.info("открываю окно")
    webview.start(started, private_mode=True)


if __name__ == "__main__":
    main()
