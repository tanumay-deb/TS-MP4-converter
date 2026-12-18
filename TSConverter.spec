# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

import os

_ICON = os.path.join(SPECPATH, 'assets', 'icon.ico')
_BIN = os.path.join(SPECPATH, 'bin')

datas = []
binaries = []
hiddenimports = []
if os.path.exists(_ICON):
    datas += [(_ICON, 'assets')]
# Help > What's new (and the post-update popup) reads this version's section.
datas += [(os.path.join(SPECPATH, 'CHANGELOG.md'), '.')]
# Interface translations (Settings > Language), read from beside the i18n module.
datas += [(os.path.join(SPECPATH, 'tsconverter', 'locales'), os.path.join('tsconverter', 'locales'))]
# Bundle the shared ffmpeg + ffprobe executables (build.ps1 fetches them) as
# binaries, at the bundle root. PyInstaller analyses each exe and pulls in its
# av*.dll dependencies once — adding the DLLs ourselves would duplicate them.
# tsconverter.media.ffmpeg resolves these via sys._MEIPASS at runtime.
for _exe in ('ffmpeg.exe', 'ffprobe.exe'):
    _p = os.path.join(_BIN, _exe)
    if os.path.isfile(_p):
        binaries += [(_p, '.')]
tmp_ret = collect_all('tkinterdnd2')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('sv_ttk')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# pystray picks its backend (e.g. pystray._win32) by a dynamic import that
# PyInstaller's static analysis misses — collect the whole package.
tmp_ret = collect_all('pystray')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # The frozen app uses the bundled shared ffmpeg/ffprobe; don't also pull in
    # imageio-ffmpeg's 83MB binary (it's only a dev/source fallback). numpy/scipy
    # are dragged in by Pillow's hook but unused here (we only draw the tray icon)
    # — excluding them avoids ~40MB of OpenBLAS.
    excludes=['imageio_ffmpeg', 'numpy', 'scipy'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# onedir build: the exe stays small and binaries/datas sit beside it, so the
# installed app launches without re-extracting ~79MB to temp on every run.
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TSConverter',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_ICON if os.path.exists(_ICON) else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    # No UPX: packed ffmpeg DLLs cost ~3s of decompression on EVERY ffmpeg/ffprobe
    # launch (vs 0.04s unpacked). The installer's LZMA2 already compresses downloads.
    upx=False,
    name='TSConverter',
)
