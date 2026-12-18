"""PDF をプリンタで印刷する (印刷の画面は出さない)。

Mac:     CUPS の lp コマンドに PDF をそのまま渡す。
Windows: PDF を画像にして (pypdfium2)、Windows の印刷の仕組み (GDI, pywin32) でプリンタに送る。
         Windows には PDF をそのまま印刷する標準の方法が無く、既定の PDF アプリに任せると
         そのアプリの画面が開いたり、アプリによって動きが違ったりするため。

用紙の大きさと向きは PDF に合わせ、印刷できる範囲に収まるように縮める。
カラー/白黒・両面などの細かい設定は、プリンタ側の既定値を使う。
"""
from __future__ import annotations

import logging
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

PT_PER_MM = 72 / 25.4
RENDER_DPI = 300   # Windows で PDF を画像にするときの細かさ (印刷には十分)

# 用紙 (縦向きの幅×高さ mm) → CUPS の用紙名 / Windows の用紙番号 (DMPAPER_*)
PAPERS = [
    ((297, 420), "iso_a3_297x420mm", 8),
    ((210, 297), "iso_a4_210x297mm", 9),
    ((148, 210), "iso_a5_148x210mm", 11),
    ((257, 364), "jis_b4_257x364mm", 12),
    ((182, 257), "jis_b5_182x257mm", 13),
    ((215.9, 279.4), "na_letter_8.5x11in", 1),
]


class PrintError(Exception):
    pass


def paper_for(width_mm: float, height_mm: float):
    """PDF のページの大きさに合う用紙 (向きは問わない)。無ければ None。"""
    w, h = sorted((width_mm, height_mm))
    for (pw, ph), cups, win in PAPERS:
        if abs(pw - w) < 2 and abs(ph - h) < 2:
            return cups, win
    return None


def pdf_page_mm(pdf: Path) -> tuple[float, float]:
    """1ページ目の大きさ (mm)。このアプリが作る PDF (reportlab) の MediaBox を読む。"""
    m = re.search(rb"/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]", Path(pdf).read_bytes())
    if not m:
        raise PrintError(f"PDF の用紙の大きさが分かりません: {Path(pdf).name}")
    x0, y0, x1, y1 = (float(v) for v in m.groups())
    return (x1 - x0) / PT_PER_MM, (y1 - y0) / PT_PER_MM


# ---------------------------------------------------------------- プリンタの一覧

def list_printers() -> tuple[list[str], str | None]:
    """(プリンタの名前の一覧, いつも使うプリンタ)。"""
    if sys.platform == "win32":
        import win32print
        flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        names = [p[2] for p in win32print.EnumPrinters(flags)]
        try:
            default = win32print.GetDefaultPrinter()
        except Exception:
            default = None
        return names, default
    out = _run(["lpstat", "-e"]).stdout
    names = [line.strip() for line in out.splitlines() if line.strip()]
    # 「system default destination: X」(日本語の Mac では「システムのデフォルトの送信先: X」)
    default_line = _run(["lpstat", "-d"], check=False).stdout.strip()
    default = default_line.rsplit(":", 1)[1].strip() if ":" in default_line else None
    return names, (default if default in names else None)


def _run(cmd, check=True):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PrintError(f"印刷の仕組みを呼び出せません: {e}") from e
    if check and r.returncode != 0:
        raise PrintError((r.stderr or r.stdout).strip() or f"{cmd[0]} が失敗しました")
    return r


# ---------------------------------------------------------------- 印刷

def print_pdf(pdf: Path, printer: str, copies: int = 1) -> str:
    """PDF をプリンタに送る。送った印刷の番号 (分かれば) を返す。"""
    pdf = Path(pdf)
    if not pdf.exists():
        raise PrintError(f"PDF がありません: {pdf}")
    if not printer:
        raise PrintError("プリンタを選んでください")
    copies = max(1, int(copies))
    if sys.platform == "win32":
        _print_windows(pdf, printer, copies)
        return ""
    return _print_cups(pdf, printer, copies)


def cups_command(pdf: Path, printer: str, copies: int) -> list[str]:
    cmd = ["lp", "-d", printer, "-n", str(copies), "-o", "fit-to-page"]
    paper = paper_for(*pdf_page_mm(pdf))
    if paper:
        cmd += ["-o", f"media={paper[0]}"]   # 向きは CUPS が PDF に合わせて回す
    return cmd + ["--", str(pdf)]


def _print_cups(pdf: Path, printer: str, copies: int) -> str:
    out = _run(cups_command(pdf, printer, copies)).stdout
    return job_id(out, printer)


def job_id(lp_output: str, printer: str) -> str:
    """lp の返事から印刷の番号を取り出す。
    「request id is P-22 (1 file(s))」/「要求IDはP-22です（1個のファイル）」"""
    m = re.search(re.escape(printer) + r"-\d+", lp_output)
    return m.group(0) if m else ""


def _print_windows(pdf: Path, printer: str, copies: int, output_file: str | None = None) -> None:
    """output_file を渡すと、プリンタではなくそのファイルに書く (試験用。Microsoft Print to PDF など)。"""
    try:
        import pypdfium2 as pdfium
        import win32con
        import win32gui
        import win32print
        import win32ui
        from PIL import ImageWin
    except ImportError as e:
        raise PrintError(f"印刷用のライブラリが見つかりません ({e})") from e

    doc = pdfium.PdfDocument(str(pdf))
    try:
        w_pt, h_pt = doc[0].get_size()
        landscape = w_pt > h_pt
        handle = win32print.OpenPrinter(printer)
        try:
            devmode = win32print.GetPrinter(handle, 2)["pDevMode"]
        finally:
            win32print.ClosePrinter(handle)
        if devmode is None:
            raise PrintError(f"プリンタ「{printer}」の設定を読めません")
        devmode.Orientation = win32con.DMORIENT_LANDSCAPE if landscape else win32con.DMORIENT_PORTRAIT
        devmode.Fields |= win32con.DM_ORIENTATION
        paper = paper_for(w_pt / PT_PER_MM, h_pt / PT_PER_MM)
        if paper:
            devmode.PaperSize = paper[1]
            devmode.Fields |= win32con.DM_PAPERSIZE
        devmode.Copies = 1   # 部数は自分で繰り返す (ドライバによって部数の設定が効かないため)

        dc = win32ui.CreateDCFromHandle(win32gui.CreateDC("WINSPOOL", printer, devmode))
        try:
            area_w, area_h = dc.GetDeviceCaps(win32con.HORZRES), dc.GetDeviceCaps(win32con.VERTRES)
            dpi = dc.GetDeviceCaps(win32con.LOGPIXELSX)
            if output_file:
                dc.StartDoc(pdf.name, output_file)
            else:
                dc.StartDoc(pdf.name)
            try:
                for _ in range(copies):
                    for i in range(len(doc)):
                        page = doc[i]
                        pw_pt, ph_pt = page.get_size()
                        # 印刷できる範囲に収まるよう縮め (拡大はしない)、真ん中に置く
                        w_dev, h_dev = pw_pt / 72 * dpi, ph_pt / 72 * dpi
                        s = min(1.0, area_w / w_dev, area_h / h_dev)
                        w_dev, h_dev = int(w_dev * s), int(h_dev * s)
                        x0, y0 = (area_w - w_dev) // 2, (area_h - h_dev) // 2
                        image = page.render(scale=RENDER_DPI / 72).to_pil().convert("RGB")
                        dc.StartPage()
                        ImageWin.Dib(image).draw(dc.GetHandleOutput(), (x0, y0, x0 + w_dev, y0 + h_dev))
                        dc.EndPage()
                dc.EndDoc()
            except Exception:
                dc.AbortDoc()
                raise
        finally:
            dc.DeleteDC()
    except PrintError:
        raise
    except Exception as e:
        raise PrintError(f"プリンタ「{printer}」に送れませんでした: {e}") from e
    finally:
        doc.close()


# ---------------------------------------------------------------- 順番に印刷する係

class PrintQueue:
    """印刷を 1本のスレッドで順番に行う (画面を止めないため)。"""

    def __init__(self, on_result: Callable[[Path, bool, str], None]):
        self.on_result = on_result
        self._jobs: queue.Queue = queue.Queue()
        threading.Thread(target=self._loop, name="print", daemon=True).start()

    def add(self, pdf: Path, printer: str, copies: int):
        self._jobs.put((Path(pdf), printer, copies))

    def _loop(self):
        while True:
            pdf, printer, copies = self._jobs.get()
            try:
                job = print_pdf(pdf, printer, copies)
                log.info("印刷: %s → %s (%d 部) %s", pdf.name, printer, copies, job)
                self.on_result(pdf, True, f"{pdf.name} を「{printer}」に送りました ({copies} 部)")
            except PrintError as e:
                log.warning("印刷できません: %s: %s", pdf, e)
                self.on_result(pdf, False, f"{pdf.name} を印刷できませんでした: {e}")
            except Exception as e:  # 予期しないもの
                log.exception("印刷で予期しないエラー: %s", pdf)
                self.on_result(pdf, False, f"{pdf.name} を印刷できませんでした: {type(e).__name__}: {e}")
