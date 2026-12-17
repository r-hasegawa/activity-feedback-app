"""実行環境 (スクリプト / PyInstaller でビルドしたアプリ) に応じたパス。"""
import sys
from pathlib import Path


def app_dir() -> Path:
    """アプリの置き場所。ビルド版は実行ファイル (Mac は .app) のあるフォルダ、スクリプト実行時はプロジェクト直下。"""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        # Mac の .app は XXX.app/Contents/MacOS/XXX なので、.app の外を返す
        for parent in exe.parents:
            if parent.suffix == ".app":
                return parent.parent
        return exe.parent
    return Path(__file__).resolve().parent.parent


def assets_dir() -> Path:
    """背景画像とフォントのフォルダ。ビルド版では実行ファイルに同梱されたものを使う。"""
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled and (Path(bundled) / "assets").is_dir():
        return Path(bundled) / "assets"
    return app_dir() / "assets"


def output_dir() -> Path:
    """レポートなどの出力先 (なければ作る)。"""
    d = app_dir() / "output"
    d.mkdir(parents=True, exist_ok=True)
    return d
