"""アプリのバージョン。

ビルドのとき (GitHub Actions) に _build_version.py が作られ、Releases 用なら "v1.0.4"、
そうでなければ "開発版 (commit の先頭 7 文字)" が入る。手元で main.py から動かすと "開発版"。
"""
try:
    from ._build_version import VERSION
except ImportError:
    VERSION = "開発版"

APP_NAME = "活動量計 フィードバック作成"
TITLE = f"{APP_NAME} {VERSION}"
