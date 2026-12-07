"""Обновление через GitHub Releases.

Новая версия = релиз с тегом vX.Y.Z и файлом Perezvon.exe в репозитории REPO.
Программа сравнивает тег со своей версией, скачивает exe рядом со старым,
проверяет размер и SHA-256, а затем маленький .bat ждёт выхода программы,
подменяет exe и запускает новую версию.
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
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET = "Perezvon.exe"


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def check():
    """-> None, если обновлений нет; иначе dict с данными о новой версии."""
    req = urllib.request.Request(API_LATEST, headers={**core.UA, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        rel = json.loads(r.read().decode("utf-8"))
    tag = rel.get("tag_name", "")
    if vtuple(tag) <= vtuple(core.VERSION):
        return None
    asset = next((a for a in rel.get("assets", []) if a.get("name") == ASSET), None)
    if not asset:
        return None
    digest = asset.get("digest") or ""
    return {
        "version": tag.lstrip("vV"),
        "notes": (rel.get("body") or "").strip()[:2000],
        "url": asset["browser_download_url"],
        "size": asset.get("size", 0),
        "sha256": digest.split(":", 1)[1] if digest.startswith("sha256:") else "",
        "page": rel.get("html_url") or RELEASES_PAGE,
    }


def download_and_install(info, progress=None):
    """Скачивает новый exe и запускает подмену. После успешного вызова программа должна выйти."""
    if not is_frozen():
        raise RuntimeError("Обновлять сам себя умеет только собранный Perezvon.exe.")
    exe = Path(sys.executable).resolve()
    new = exe.with_name(exe.stem + ".new.exe")
    try:
        f = open(new, "wb")
    except OSError:
        raise RuntimeError(f"Нет прав на запись в папку {exe.parent}. Скачай новую версию вручную.")
    h = hashlib.sha256()
    got = 0
    req = urllib.request.Request(info["url"], headers=core.UA)
    try:
        with urllib.request.urlopen(req, timeout=60) as r, f:
            total = info.get("size") or int(r.headers.get("Content-Length") or 0)
            while True:
                b = r.read(256 * 1024)
                if not b:
                    break
                f.write(b)
                h.update(b)
                got += len(b)
                if progress and total:
                    progress(got / total)
    except Exception:
        new.unlink(missing_ok=True)
        raise
    if (info.get("size") and got != info["size"]) or (info.get("sha256") and h.hexdigest() != info["sha256"]):
        new.unlink(missing_ok=True)
        raise RuntimeError("Файл скачался с ошибкой. Попробуй ещё раз.")

    bat = Path(tempfile.gettempdir()) / "perezvon_update.bat"
    bat.write_text(
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        ":wait\r\n"
        f'tasklist /FI "PID eq {os.getpid()}" 2>nul | find "{os.getpid()}" >nul && (timeout /t 1 /nobreak >nul & goto wait)\r\n'
        "set n=0\r\n"
        ":move\r\n"
        f'move /y "{new}" "{exe}" >nul 2>&1 || (set /a n+=1 & timeout /t 1 /nobreak >nul & if %n% lss 20 goto move)\r\n'
        f'start "" "{exe}"\r\n'
        'del "%~f0"\r\n',
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"   # новый exe распакуется в свою папку, а не в нашу
    for k in list(env):
        if k.startswith("_PYI") or k == "_MEIPASS2":
            env.pop(k)
    subprocess.Popen(["cmd", "/c", str(bat)], env=env, cwd=str(exe.parent),
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS,
                     close_fds=True)
    return True
