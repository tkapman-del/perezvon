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


def publish(channel, notes, build=True):
    ver = core.VERSION
    tag = f"v{ver}"
    if subprocess.run(["gh", "release", "view", tag], cwd=HERE, capture_output=True).returncode == 0:
        sys.exit(f"Релиз {tag} уже есть. Подними VERSION в core.py.")
    if build:
        run("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "build.ps1")
    exe = HERE / "release" / "Perezvon.exe"
    zipf = HERE / "release" / f"Perezvon-{ver}.zip"
    data = exe.read_bytes()
    args = ["gh", "release", "create", tag, str(exe), str(zipf), "--title", f"Перезвон {ver}",
            "--notes", notes or f"Версия {ver}"]
    if channel == "beta":
        args += ["--prerelease", "--latest=false"]
    run(*args)
    old = read_manifest(channel)
    m = {
        "version": ver,
        "url": f"https://github.com/{updater.REPO}/releases/download/{tag}/Perezvon.exe",
        "mirrors": [],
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
    run("git", "commit", "-m", msg + "\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
    run("git", "push")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["beta", "stable", "promote"])
    ap.add_argument("--notes", default="")
    ap.add_argument("--notes-file")
    ap.add_argument("--no-build", action="store_true")
    a = ap.parse_args()
    notes = Path(a.notes_file).read_text("utf-8") if a.notes_file else a.notes
    if a.what == "promote":
        promote()
    else:
        publish(a.what, notes.strip(), build=not a.no_build)
