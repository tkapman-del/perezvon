# -*- mode: python ; coding: utf-8 -*-
# Сборка: pyinstaller Perezvon.spec  (или build.ps1)
import os

here = SPECPATH

a = Analysis(
    [os.path.join(here, 'main.py')],
    pathex=[here],
    datas=[(os.path.join(here, 'ui.html'), '.'), (os.path.join(here, 'icon.png'), '.')],
    hiddenimports=['pystray._win32'],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='SvoyRington',
    upx=True,
    console=False,
    icon=[os.path.join(here, 'icon.ico')],
)
