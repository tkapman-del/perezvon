"""Обновления.

Где искать новую версию, программа узнаёт из маленького файла-манифеста (update/stable.json,
update/beta.json в репозитории). У манифеста несколько адресов-зеркал, и он сам может сообщить
новые адреса (поле "manifests") — так программу можно переименовать или перевезти с GitHub,
и уже установленные копии не потеряются. Если ни один манифест недоступен, остаётся запасной
путь: GitHub API «последний релиз».

Установка: новый exe скачивается рядом со старым и проверяется (размер, SHA-256). Затем .bat:
  1) ждёт, пока программа закроется, и откладывает старый exe как *.old.exe;
  2) ставит новый и запускает его с --updated;
  3) ждёт, пока новая версия отметится в update_ok (окно открылось);
  4) если за 90 секунд не отметилась — гасит её, возвращает старый exe и запускает его
     с --rollback <версия>. Эта версия больше не предлагается.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import core

REPO = "tkapman-del/perezvon"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET = "SvoyRington.exe"
ASSETS = (ASSET, "Perezvon.exe")
DEFAULT_MANIFESTS = {
    ch: [f"https://raw.githubusercontent.com/{REPO}/main/update/{ch}.json",
         f"https://cdn.jsdelivr.net/gh/{REPO}@main/update/{ch}.json"]
    for ch in ("stable", "beta")
}
OK_MARKER = core.DATA / "update_ok"
BOOT_TIMEOUT = 90


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def _get_json(url, timeout=15):
    req = urllib.request.Request(url, headers={**core.UA, "Accept": "application/json", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _from_manifest(m, channel):
    urls = [u for u in [m.get("url")] + list(m.get("mirrors") or []) if u]
    if not m.get("version") or not urls:
        raise ValueError("неполный манифест")
    return {
        "version": str(m["version"]).lstrip("vV"),
        "notes": (m.get("notes") or "").strip()[:2000],
        "urls": urls,
        "size": int(m.get("size") or 0),
        "sha256": (m.get("sha256") or "").lower(),
        "page": m.get("page") or RELEASES_PAGE,
        "channel": channel,
        "manifests": m.get("manifests") if isinstance(m.get("manifests"), dict) else None,
        "links": m.get("links") if isinstance(m.get("links"), dict) else None,
    }


def fetch_channel(channel, manifests=None):
    """Первый доступный манифест канала -> info. Бросает исключение, если недоступны все."""
    errors = []
    for url in (manifests or {}).get(channel) or DEFAULT_MANIFESTS[channel]:
        try:
            return _from_manifest(_get_json(url), channel)
        except Exception as e:  # noqa: BLE001 — пробуем следующее зеркало
            errors.append(f"{url.split('/')[2]}: {e}")
    raise RuntimeError("; ".join(errors))


def _from_github_api():
    rel = _get_json(API_LATEST)
    asset = next((a for a in rel.get("assets", []) if a.get("name") in ASSETS), None)
    if not asset:
        raise RuntimeError("в релизе нет exe")
    digest = asset.get("digest") or ""
    return {
        "version": rel.get("tag_name", "").lstrip("vV"),
        "notes": (rel.get("body") or "").strip()[:2000],
        "urls": [asset["browser_download_url"]],
        "size": asset.get("size", 0),
        "sha256": digest.split(":", 1)[1] if digest.startswith("sha256:") else "",
        "page": rel.get("html_url") or RELEASES_PAGE,
        "channel": "stable",
        "manifests": None,
        "links": None,
    }


def check(channel="stable", manifests=None, skip_version=""):
    """-> (info или None, meta). meta: {"manifests": новые адреса или None, "links": ссылки или None}."""
    found, errors = [], []
    for ch in (["stable", "beta"] if channel == "beta" else ["stable"]):
        try:
            found.append(fetch_channel(ch, manifests))
        except Exception as e:  # noqa: BLE001
            errors.append(str(e))
    if not found:
        try:
            found.append(_from_github_api())
        except Exception as e:  # noqa: BLE001
            errors.append(f"GitHub API: {e}")
            raise RuntimeError("нет связи с сервером обновлений (" + " | ".join(errors) + ")")
    best = max(found, key=lambda i: vtuple(i["version"]))
    meta = {"manifests": next((i["manifests"] for i in found if i.get("manifests")), None),
            "links": next((i["links"] for i in found if i.get("links")), None)}
    if vtuple(best["version"]) <= vtuple(core.VERSION):
        return None, meta
    if skip_version and vtuple(best["version"]) <= vtuple(skip_version):
        return None, meta
    return best, meta


def _download(info, dest, progress):
    last = None
    for url in info["urls"]:
        h = hashlib.sha256()
        got = 0
        try:
            req = urllib.request.Request(url, headers=core.UA)
            with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
                total = info.get("size") or int(r.headers.get("Content-Length") or 0)
                while True:
                    b = r.read(256 * 1024)
                    if not b:
                        break
                    f.write(b)
                    h.update(b)
                    got += len(b)
                    if progress and total:
                        progress(min(got / total, 1.0))
            if info.get("size") and got != info["size"]:
                raise RuntimeError("размер не совпал")
            if info.get("sha256") and h.hexdigest() != info["sha256"]:
                raise RuntimeError("контрольная сумма не совпала")
            return
        except PermissionError:
            raise
        except Exception as e:  # noqa: BLE001 — пробуем следующее зеркало
            last = e
            Path(dest).unlink(missing_ok=True)
    raise RuntimeError(f"Не удалось скачать обновление: {last}")


def download_and_install(info, progress=None):
    """Скачивает и запускает подмену. После успешного вызова программа должна выйти."""
    if not is_frozen():
        raise RuntimeError("Обновлять сам себя умеет только собранный exe.")
    exe = Path(sys.executable).resolve()
    new = exe.with_name(exe.stem + ".new.exe")
    old = exe.with_name(exe.stem + ".old.exe")
    try:
        _download(info, new, progress)
    except PermissionError:
        raise RuntimeError(f"Нет прав на запись в папку {exe.parent}. Скачай новую версию вручную.")
    OK_MARKER.unlink(missing_ok=True)
    ver = info["version"]
    # Каждая пауза — ping на 1 секунду: работает и без консоли, в отличие от timeout.
    script = (
        "@echo off\r\n"
        "set n=0\r\n"
        ":backup\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        f'move /y "{exe}" "{old}" >nul 2>&1\r\n'
        "if not errorlevel 1 goto place\r\n"
        "set /a n+=1\r\n"
        "if %n% lss 60 goto backup\r\n"
        f'start "" "{exe}"\r\n'
        "goto end\r\n"
        ":place\r\n"
        f'move /y "{new}" "{exe}" >nul 2>&1\r\n'
        "if errorlevel 1 goto restore\r\n"
        f'start "" "{exe}" --updated {ver}\r\n'
        "set n=0\r\n"
        ":wait\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        f'if exist "{OK_MARKER}" goto ok\r\n'
        "set /a n+=1\r\n"
        f"if %n% lss {BOOT_TIMEOUT} goto wait\r\n"
        f'taskkill /f /im "{exe.name}" >nul 2>&1\r\n'
        "ping -n 3 127.0.0.1 >nul\r\n"
        ":restore\r\n"
        "set n=0\r\n"
        ":restore_try\r\n"
        f'move /y "{old}" "{exe}" >nul 2>&1\r\n'
        "if not errorlevel 1 goto restored\r\n"
        "set /a n+=1\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        "if %n% lss 30 goto restore_try\r\n"
        ":restored\r\n"
        f'start "" "{exe}" --rollback {ver}\r\n'
        "goto end\r\n"
        ":ok\r\n"
        f'del "{old}" >nul 2>&1\r\n'
        ":end\r\n"
        'del "%~f0"\r\n'
    )
    bat = Path(tempfile.gettempdir()) / "perezvon_update.bat"
    try:
        bat.write_bytes(script.encode("oem"))        # cmd читает .bat в OEM-кодировке (пути с кириллицей)
    except UnicodeEncodeError:
        bat.write_bytes(("@chcp 65001 >nul\r\n" + script).encode("utf-8"))
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"   # новый exe распакуется в свою папку, а не в нашу
    for k in list(env):
        if k.startswith("_PYI") or k == "_MEIPASS2":
            env.pop(k)
    subprocess.Popen(["cmd", "/c", str(bat)], env=env, cwd=str(exe.parent),
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                     close_fds=True)
    return True


def mark_started():
    """Вызывается новой версией, когда окно поднялось: подмена удалась."""
    try:
        OK_MARKER.parent.mkdir(parents=True, exist_ok=True)
        OK_MARKER.write_text(core.VERSION)
    except OSError:
        pass


def cleanup():
    """Убирает хвосты прошлых обновлений рядом с exe."""
    if not is_frozen():
        return
    exe = Path(sys.executable).resolve()
    for suffix in (".new.exe",):
        try:
            exe.with_name(exe.stem + suffix).unlink(missing_ok=True)
        except OSError:
            pass
