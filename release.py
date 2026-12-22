"""Выпуск версии.

  python release.py beta   --notes "что нового"   # собрать, выложить тестовую версию
  python release.py stable --notes "что нового"   # собрать, выложить сразу для всех
  python release.py promote                       # текущую бету отдать всем

Версия берётся из core.VERSION. Скрипт собирает exe (build.ps1), создаёт релиз на GitHub,
пишет update/<канал>.json (его читают установленные программы) и пушит его в main.
Поля "links" и "manifests" в манифесте сохраняются: ими можно менять ссылку поддержки,
донатов и адреса обновлений без выпуска новой версии.
"""
import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core  # noqa: E402
import updater  # noqa: E402

UPD = HERE / "update"


def run(*cmd, **kw):
    print("$", " ".join(cmd))
    return subprocess.run(cmd, check=True, cwd=HERE, **kw)


def manifest_path(ch):
    return UPD / f"{ch}.json"


def read_manifest(ch):
    p = manifest_path(ch)
    return json.loads(p.read_text("utf-8")) if p.exists() else {}


def write_manifest(ch, m):
    UPD.mkdir(exist_ok=True)
    manifest_path(ch).write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def push_mirror(ver, exe):
    """Копия exe на raw.githubusercontent.com: у него другой корневой сертификат, чем у github.com, и
    версии до 1.3.4 скачают файл оттуда, если github.com у них не проходит проверку.
    Файл лежит в отдельном коммите без истории под тегом dl-<версия>, в main не попадает."""
    def git(*a, **kw):
        return subprocess.run(["git", *a], cwd=HERE, check=True, capture_output=True, **kw).stdout.decode().strip()
    tag = f"dl-{ver}"
    blob = git("hash-object", "-w", "--no-filters", str(exe))
    tree = git("mktree", input=f"100644 blob {blob}\t{updater.ASSET}\n".encode())   # байты: иначе Windows добавит \r к имени
    c = git("commit-tree", tree, "-m",
            f"SvoyRington.exe {ver}\n\nCo-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>")
    run("git", "push", "origin", f"{c}:refs/tags/{tag}")
    return [f"https://raw.githubusercontent.com/{updater.REPO}/{tag}/{updater.ASSET}"]


def publish(channel, notes, build=True):
    ver = core.VERSION
    tag = f"v{ver}"
    if subprocess.run(["gh", "release", "view", tag], cwd=HERE, capture_output=True).returncode == 0:
        sys.exit(f"Релиз {tag} уже есть. Подними VERSION в core.py.")
    if build:
        run("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "build.ps1")
    exe = HERE / "release" / "SvoyRington.exe"
    zipf = HERE / "release" / f"SvoyRington-{ver}.zip"
    data = exe.read_bytes()
    args = ["gh", "release", "create", tag, str(exe), str(zipf), "--title", f"Свой рингтон {ver}",
            "--notes", notes or f"Версия {ver}"]
    if channel == "beta":
        args += ["--prerelease", "--latest=false"]
    run(*args)
    old = read_manifest(channel)
    m = {
        "version": ver,
        "url": f"https://github.com/{updater.REPO}/releases/download/{tag}/SvoyRington.exe",
        "mirrors": push_mirror(ver, exe),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "notes": notes,
        "page": f"https://github.com/{updater.REPO}/releases/tag/{tag}",
        "published": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    for k in ("links", "manifests"):
        if old.get(k):
            m[k] = old[k]
    write_manifest(channel, m)
    if channel == "stable":                      # бета не должна отставать от стабильной
        b = read_manifest("beta")
        if updater.vtuple(b.get("version")) < updater.vtuple(ver):
            for k in ("links", "manifests"):
                if b.get(k):
                    m[k] = b[k]
            write_manifest("beta", m)
    commit(f"Release {ver} ({channel})")


def promote():
    b = read_manifest("beta")
    if not b:
        sys.exit("Беты нет.")
    s = read_manifest("stable")
    for k in ("links", "manifests"):
        if s.get(k):
            b[k] = s[k]
    run("gh", "release", "edit", f"v{b['version']}", "--prerelease=false", "--latest")
    write_manifest("stable", b)
    commit(f"Promote {b['version']} to stable")


def commit(msg):
    run("git", "add", "update")
    run("git", "commit", "-m", msg + "\n\nCo-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>")
    run("git", "push")


# ---------------------------------------------------------------- Telegram-канал
# Токен бота и id канала берутся из переменных окружения PEREZVON_TG_TOKEN и PEREZVON_TG_CHANNEL.
# В репозиторий они не попадают: репозиторий публичный.
def tg_caption(m, beta=False):
    import html
    notes = "\n".join(html.escape(x) for x in (m.get("notes") or "").splitlines() if x.strip())
    head = f"🧪 <b>Тестовая версия {m['version']}</b>" if beta else f"🔔 <b>Новая версия {m['version']}</b>"
    tail = ("Программа уже стоит? Она обновится сама: появится кнопка «Обновить»."
            if not beta else "Придёт тем, у кого в Настройках выбраны «Тестовые» версии.")
    return (f"{head}\n\n{notes}\n\n{tail}\n\nПервый раз? Скачай файл ниже и запусти. Если Windows предупредит "
            "о неизвестном издателе: «Подробнее» → «Выполнить в любом случае».")[:1024]


def tg_send(m, beta=False, dry=False):
    import urllib.request
    import uuid
    cap = tg_caption(m, beta)
    if dry:
        print("---- пост в канал ----\n" + cap + "\n---- + файл SvoyRington.exe ----")
        return
    import os
    tok, chat = os.environ.get("PEREZVON_TG_TOKEN"), os.environ.get("PEREZVON_TG_CHANNEL")
    if not tok or not chat:
        print("Telegram: нет PEREZVON_TG_TOKEN / PEREZVON_TG_CHANNEL, пропускаю пост.")
        return
    exe = HERE / "release" / "SvoyRington.exe"
    data = exe.read_bytes() if exe.exists() else b""
    if hashlib.sha256(data).hexdigest() != m.get("sha256"):
        print("Скачиваю exe этой версии для поста…")
        with urllib.request.urlopen(m["url"], timeout=120) as r:
            data = r.read()
    bnd = uuid.uuid4().hex
    parts = []
    for k, v in (("chat_id", chat), ("caption", cap), ("parse_mode", "HTML")):
        parts.append(f'--{bnd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{bnd}\r\nContent-Disposition: form-data; name="document"; filename="SvoyRington.exe"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n")
    parts.append(f"--{bnd}--\r\n".encode())
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendDocument", data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={bnd}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        res = json.loads(r.read())
    print("Telegram:", "опубликовано" if res.get("ok") else res)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["beta", "stable", "promote", "announce"])
    ap.add_argument("--notes", default="")
    ap.add_argument("--notes-file")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--no-tg", action="store_true", help="не публиковать в Telegram-канал")
    ap.add_argument("--dry-run", action="store_true", help="announce: только показать текст поста")
    a = ap.parse_args()
    notes = Path(a.notes_file).read_text("utf-8") if a.notes_file else a.notes
    if a.what == "announce":                     # опубликовать в канал текущую стабильную версию
        tg_send(read_manifest("stable"), dry=a.dry_run)
    elif a.what == "promote":
        promote()
        if not a.no_tg:
            tg_send(read_manifest("stable"))
    else:
        publish(a.what, notes.strip(), build=not a.no_build)
        if not a.no_tg:
            tg_send(read_manifest(a.what), beta=a.what == "beta")
