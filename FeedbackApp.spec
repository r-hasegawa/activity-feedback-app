# -*- mode: python ; coding: utf-8 -*-
# ビルド: venv/bin/pyinstaller --noconfirm FeedbackApp.spec
#   Mac     → dist/FeedbackApp.app
#   Windows → dist/FeedbackApp.exe
# ターミナル (コンソール) は表示しない。assets (背景画像・フォント) はアプリに同梱する。
import sys

from PyInstaller.utils.hooks import collect_all

NAME = 'FeedbackApp'

datas, binaries, hiddenimports = [('assets', 'assets')], [], ['hid', 'feedback_app._build_version']
if sys.platform == 'win32':
    # 印刷: PDF を画像にする pypdfium2 (中の pdfium の DLL と版の情報ファイルも) と、Windows の印刷の仕組み
    for package in ('pypdfium2', 'pypdfium2_raw'):
        d, b, h = collect_all(package)
        datas, binaries, hiddenimports = datas + d, binaries + b, hiddenimports + h
    hiddenimports += ['win32print', 'win32ui', 'win32gui', 'win32con']

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

if sys.platform == 'darwin':
    # Mac: .app にまとめる (1ファイル形式の .app は PyInstaller で非推奨のためフォルダ形式)
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name=NAME,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        console=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=True, upx_exclude=[], name=NAME)
    app = BUNDLE(
        coll,
        name=f'{NAME}.app',
        icon=None,
        bundle_identifier=None,
        info_plist={'NSHighResolutionCapable': True},
    )
else:
    # Windows: 1つの .exe
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name=NAME,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
    )
