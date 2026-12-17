# -*- mode: python ; coding: utf-8 -*-
# ビルド: venv/bin/pyinstaller --noconfirm FeedbackApp.spec
#   Mac     → dist/FeedbackApp.app
#   Windows → dist/FeedbackApp.exe
# ターミナル (コンソール) は表示しない。assets (背景画像・フォント) はアプリに同梱する。
import sys

NAME = 'FeedbackApp'

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('assets', 'assets')],
    hiddenimports=['hid'],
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
