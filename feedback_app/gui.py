"""画面: 対象者の情報を入れて、活動量計から抽出 → フィードバック PDF を作る (1人分)。"""
from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
from datetime import date, datetime
from tkinter import filedialog, messagebox, ttk

from . import device, paths, pipeline, printing, version
from .rawdata import RawDataError, RawFile
from .report.preview import preview
from .report.template import TemplateError, list_templates
from .sensors import SensorError, SensorLedger
from .tray_watch import TrayManager
from .gui_multi import BatchTab, Dispatcher, RegisterTab, StartTab, wrap_to_width

PAD = {"padx": 8, "pady": 4}


def setup_logging() -> str:
    """動作の要点を output/logs に残す。USB 通信トレイとの送受信は失敗したときだけ直近分を書く。"""
    log_dir = paths.output_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{datetime.now():%Y%m%d}.log"
    logging.basicConfig(
        filename=path, level=logging.INFO, encoding="utf-8",
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("matplotlib").setLevel(logging.WARNING)
    logging.getLogger("PIL").setLevel(logging.WARNING)
    return str(path)


SETTINGS_FILE = "settings.json"


def load_settings() -> dict:
    try:
        return json.loads((paths.app_dir() / SETTINGS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(settings: dict) -> None:
    try:
        (paths.app_dir() / SETTINGS_FILE).write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        logging.exception("設定を保存できません")


def open_in_file_manager(path) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", str(path)], check=False)
    elif sys.platform == "win32":
        subprocess.run(["explorer", "/select,", str(path)], check=False)


TAB_NAMES = ("single", "batch", "register", "start")   # タブの並び順


def work_area(root: tk.Tk) -> tuple[int, int, int, int]:
    """ウィンドウを置ける画面の範囲 (x, y, 幅, 高さ)。Windows はタスクバーを除く。"""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0):   # SPI_GETWORKAREA
                return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
        except Exception as e:
            logging.info("画面の大きさを読めません: %s", e)
    root.update_idletasks()
    w, h = root.wm_maxsize()           # Mac: メニューバーと Dock を除いた大きさ
    return 0, 0, min(w, root.winfo_screenwidth()), min(h, root.winfo_screenheight())


def fit_to_screen(root: tk.Tk, want_w: int, want_h: int) -> int:
    """画面に収まる大きさで開く。収まるなら want_w × want_h、はみ出すなら画面に合わせて小さくし、上に寄せる。"""
    x0, y0, aw, ah = work_area(root)
    title_bar, edge = 40, 8              # タイトルバーと枠のぶん
    w = max(640, min(want_w, aw - 2 * edge))
    h = max(420, min(want_h, ah - title_bar - edge))
    x = x0 + max(0, (aw - w) // 2)
    y = y0 + (max(0, (ah - title_bar - h) // 2) if h == want_h else 0)
    root.geometry(f"{w}x{h}+{x}+{y}")
    logging.info("画面 %dx%d → ウィンドウ %dx%d", aw, ah, w, h)
    return h


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(version.TITLE)
        self.window_height = fit_to_screen(root, 900, 790)
        root.minsize(640, 420)
        self.events: queue.Queue = queue.Queue()
        self.busy = False
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.settings = load_settings()

        # レポートのテンプレートと 0補正 (どのタブでも共通)
        tbox = ttk.LabelFrame(root, text="レポートのテンプレート")
        tbox.pack(fill="x", padx=12, pady=(12, 4))
        self.templates = []
        self.template_name = tk.StringVar()
        self.template_combo = ttk.Combobox(tbox, textvariable=self.template_name, state="readonly", width=40)
        self.template_combo.pack(side="left", padx=8, pady=6)
        self.template_combo.bind("<<ComboboxSelected>>", lambda _e: self._template_changed())
        self.btn_preview = ttk.Button(tbox, text="PDF 試作", command=self.preview_template)
        self.btn_preview.pack(side="left", padx=4)
        ttk.Button(tbox, text="再読み込み", command=self.reload_templates).pack(side="left", padx=4)
        self.correction = tk.BooleanVar(value=True)
        ttk.Checkbutton(tbox, text="0補正を行う", variable=self.correction,
                        command=self._template_changed).pack(side="left", padx=12)

        # レポートに印字する名前と、印刷 (どのタブでも共通)
        obox = ttk.LabelFrame(root, text="レポートの名前と印刷")
        obox.pack(fill="x", padx=12, pady=4)
        ttk.Label(obox, text="名前:").pack(side="left", padx=(8, 2), pady=6)
        self.use_id = tk.BooleanVar(value=self.settings.get("name_on_report") == "id")
        for text, value in (("氏名", False), ("ID", True)):
            ttk.Radiobutton(obox, text=text, variable=self.use_id, value=value,
                            command=self._name_mode_changed).pack(side="left", padx=2)
        ttk.Separator(obox, orient="vertical").pack(side="left", fill="y", padx=10, pady=4)
        ttk.Label(obox, text="プリンタ:").pack(side="left", padx=(0, 2))
        self.printer = tk.StringVar()
        self.printer_combo = ttk.Combobox(obox, textvariable=self.printer, state="readonly", width=26)
        self.printer_combo.pack(side="left")
        self.printer_combo.bind("<<ComboboxSelected>>", lambda _e: self._print_settings_changed())
        ttk.Label(obox, text="部数").pack(side="left", padx=(8, 2))
        self.copies = tk.StringVar(value=str(self.settings.get("copies", 1)))
        ttk.Spinbox(obox, from_=1, to=20, width=3, textvariable=self.copies,
                    command=self._print_settings_changed).pack(side="left")
        self.copies.trace_add("write", lambda *_: self._print_settings_changed())
        self.auto_print = tk.BooleanVar(value=bool(self.settings.get("auto_print", False)))
        ttk.Checkbutton(obox, text="作ったらすぐ印刷", variable=self.auto_print,
                        command=self._print_settings_changed).pack(side="left", padx=8)
        ttk.Button(obox, text="一覧を更新", command=self.reload_printers).pack(side="left", padx=4)
        self.print_queue = printing.PrintQueue(lambda pdf, ok, msg: self.events.put(("printed", (ok, msg))))
        self._print_error_shown = False

        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=4)
        single = ttk.Frame(self.notebook)
        self.notebook.add(single, text="1人ずつ")
        self._build_single(single)

        # センサ台帳 (まとめて作成・センサの登録で使う)
        self.ledger = None
        try:
            self.ledger = SensorLedger()
        except SensorError as e:
            messagebox.showerror("センサ台帳を読めません", f"{e}\n\n「まとめて作成」と「センサの登録」は使えません。")
        self.dispatcher = Dispatcher()
        self.manager: TrayManager | None = None
        self.tray_numbers: dict = {}   # トレイの印 → トレイ番号 (挿し直しても同じ。「つなぎ直す」で 1 から振り直す)
        self.reconnecting = False
        self.batch_tab = self.register_tab = self.start_tab = None
        if self.ledger is not None:
            self.batch_tab = BatchTab(self.notebook, self)
            self.notebook.add(self.batch_tab, text="まとめて作成")
            self.register_tab = RegisterTab(self.notebook, self)
            self.notebook.add(self.register_tab, text="センサの登録")
            self.start_tab = StartTab(self.notebook, self)
            self.notebook.add(self.start_tab, text="測定開始")
        self._tab = "single"
        self.notebook.bind("<<NotebookTabChanged>>", lambda _e: self._tab_changed())

        # 縦の短い画面では、ログを 3 行にして表の場所を空ける
        self.log_text = tk.Text(root, height=6 if self.window_height >= 700 else 3, state="disabled", wrap="word")
        # 下から詰めて置く: 縦が足りないときはログではなくタブの中 (表) が縮む
        self.log_text.pack(side="bottom", fill="x", padx=12, pady=(4, 12), before=self.notebook)

        self.reload_templates()
        self.reload_printers()
        root.after(100, self._poll)

    def _build_single(self, root):
        form = ttk.LabelFrame(root, text="対象者")
        form.pack(fill="x", padx=12, pady=(12, 6))
        self.name = tk.StringVar()
        self.subject_id = tk.StringVar()
        self.birth = [tk.StringVar(), tk.StringVar(), tk.StringVar()]   # 年・月・日
        self.gender = tk.IntVar(value=0)
        self.height = tk.StringVar()
        self.weight = tk.StringVar()
        self._entry(form, 0, "氏名", self.name, 16, "「名前: 氏名」のとき PDF に印字")
        self._entry(form, 1, "ID", self.subject_id, 16,
                    "「名前: ID」のとき PDF に印字。CSV のファイル名にも使用")
        self._birth_entry(form, 2)
        ttk.Label(form, text="性別").grid(row=3, column=0, sticky="w", **PAD)
        g = ttk.Frame(form)
        g.grid(row=3, column=1, columnspan=2, sticky="w")
        ttk.Radiobutton(g, text="男性", variable=self.gender, value=0).pack(side="left", padx=(8, 4))
        ttk.Radiobutton(g, text="女性", variable=self.gender, value=1).pack(side="left", padx=4)
        self._entry(form, 4, "身長 (cm)", self.height, 6)
        self._entry(form, 5, "体重 (kg)", self.weight, 6)
        ttk.Button(form, text="テスト用の人を入れる", command=self.fill_test_person).grid(
            row=5, column=2, sticky="e", padx=8, pady=4)
        form.columnconfigure(2, weight=1)    # 説明文の列は、枠の残りの幅で折り返す

        buttons = ttk.Frame(root)
        buttons.pack(fill="x", padx=12, pady=6)
        self.btn_device = ttk.Button(buttons, text="活動量計から抽出して PDF を作成", command=self.from_device)
        self.btn_device.pack(side="left", expand=True, fill="x", padx=4, ipady=6)
        self.btn_file = ttk.Button(buttons, text="保存済みの生データから作成", command=self.from_file)
        self.btn_file.pack(side="left", padx=4, ipady=6)
        self.last_pdf = None
        self.btn_print = ttk.Button(buttons, text="作った PDF を印刷", command=lambda: self.print_pdfs([self.last_pdf]))
        self.btn_print.pack(side="left", padx=4, ipady=6)
        self.btn_print.state(["disabled"])

        self.progress = ttk.Progressbar(root, mode="determinate", maximum=1)
        self.progress.pack(fill="x", padx=12, pady=(6, 0))
        self.status = tk.StringVar(value="通信トレイをパソコンにつないで、上のボタンを押してください")
        wrap_to_width(ttk.Label(root, textvariable=self.status)).pack(fill="x", padx=12)

    # ------------------------------------------------------------ タブと通信トレイの見張り

    def active_tab(self) -> str:
        index = self.notebook.index(self.notebook.select())
        return TAB_NAMES[index]

    def tray_tabs(self):
        """通信トレイの見張りを使うタブ。"""
        return [t for t in (self.batch_tab, self.register_tab, self.start_tab) if t is not None]

    def manager_busy(self) -> bool:
        return bool(self.manager and self.manager.busy)

    def _tab_changed(self):
        new = self.active_tab()
        if new == self._tab:
            return
        if self.busy and new != "single":
            messagebox.showwarning("確認", "「1人ずつ」の処理が終わってから切り替えてください。")
            self.notebook.select(0)
            return
        if self.manager_busy() and new != self._tab:
            messagebox.showwarning("確認", "抽出中です。抽出が終わってから切り替えてください。")
            self.notebook.select(TAB_NAMES.index(self._tab))
            return
        self._tab = new
        if new == "single":
            self._stop_manager()
            return
        {"batch": self.batch_tab, "register": self.register_tab, "start": self.start_tab}[new].activate()
        if self.manager is None and not self.reconnecting:   # つなぎ直しの途中なら、終わってから始める
            self._start_manager()

    def _start_manager(self):
        self.manager = TrayManager(
            self.dispatcher,
            on_state=lambda no, st, msg, pr: self.events.put(("tray", (no, st, msg, pr))),
            on_trays=lambda nums: self.events.put(("trays", nums)))
        self.manager.numbers = self.tray_numbers
        self.manager.start()
        logging.info("通信トレイの見張りを開始")

    def reconnect_trays(self):
        """USB 通信トレイとの接続をいったん全部切り、探し直してつなぎ直す。"""
        if self.reconnecting:
            return
        if self.manager_busy():
            messagebox.showwarning("確認", "抽出中のトレイがあります。抽出が終わってから押してください。\n"
                                   "(抽出の途中で切ると、データが読み取れません)")
            return
        if not messagebox.askyesno(
                "通信トレイをつなぎ直す",
                "USB 通信トレイとの接続をいったん全部切って、探し直してからつなぎ直します。\n\n"
                "・トレイの番号は、今つながっているものだけで 1 から振り直します\n"
                "・トレイに置いてある活動量計は、もう一度読み取ります (抽出済みの人は抽出しません)\n"
                "・数秒かかります。その間はトレイを使えません\n"
                "・ランプが点いたまま反応しないなど、これで直らないときは、USB ケーブルを抜き差ししてください\n\n"
                "つなぎ直しますか？"):
            return
        old, self.manager, self.reconnecting = self.manager, None, True
        for tab in self.tray_tabs():
            if tab:
                tab.trays.show_reconnecting()
                tab.trays.btn_reconnect.state(["disabled"])
        self.log("通信トレイをつなぎ直します…")

        def stop_old():
            # 前の接続が本当に終わるまで待つ (終わる前に開き直すと、Mac では「開けません」になる)
            if old:
                threads = list(old.watchers.values()) + [old._thread]
                old.stop(wait=False)
                deadline = time.monotonic() + 60
                while any(t and t.is_alive() for t in threads) and time.monotonic() < deadline:
                    time.sleep(0.2)
                if any(t and t.is_alive() for t in threads):
                    logging.warning("前の接続が 60 秒たっても終わりません")
            self.events.put(("reconnected", None))

        threading.Thread(target=stop_old, name="tray-reconnect", daemon=True).start()

    def _stop_manager(self):
        if self.manager:
            self.manager.stop()
            self.manager = None
            logging.info("通信トレイの見張りを終了")

    def _template_changed(self):
        self._remember_template()
        if self.batch_tab:
            self.batch_tab.options_changed()

    def current_template(self, quiet: bool = False):
        tpl = self._template()
        if tpl is None and not quiet:
            messagebox.showwarning("確認", "レポートのテンプレートを選んでください")
        return tpl

    TEST_PERSON = {"name": "山田 太郎", "id": "TEST", "birth": ("2000", "4", "1"), "gender": 0, "height": "175", "weight": "65"}

    def fill_test_person(self):
        """動作確認用に、決まったテスト用の人を一度に入れる。"""
        t = self.TEST_PERSON
        self.name.set(t["name"])
        self.subject_id.set(t["id"])
        for var, value in zip(self.birth, t["birth"]):
            var.set(value)
        self.gender.set(t["gender"])
        self.height.set(t["height"])
        self.weight.set(t["weight"])

    def save_settings(self):
        save_settings(self.settings)

    def open_file(self, path):
        open_in_file_manager(path)

    def log(self, message):
        logging.info(message)
        self._log(message)

    # ------------------------------------------------------------ レポートの名前と印刷

    def _name_mode_changed(self):
        self.settings["name_on_report"] = "id" if self.use_id.get() else "name"
        save_settings(self.settings)
        self.log("レポートの名前: " + ("ID" if self.use_id.get() else "氏名"))
        if self.batch_tab:
            self.batch_tab.options_changed()
            self.batch_tab.warn_missing_ids()

    def reload_printers(self):
        try:
            names, default = printing.list_printers()
        except Exception as e:
            logging.exception("プリンタの一覧を読めません")
            names, default = [], None
            self._log(f"× プリンタの一覧を読めません: {e}")
        self.printer_combo["values"] = names
        saved = self.settings.get("printer")
        self.printer.set(saved if saved in names else default or (names[0] if names else ""))
        if not names:
            self._log("プリンタが見つかりません (印刷するときは、PC にプリンタを追加してから「一覧を更新」を押してください)")

    def copies_count(self) -> int:
        try:
            return min(20, max(1, int(self.copies.get())))
        except ValueError:
            return 1

    def _print_settings_changed(self):
        self.settings.update(printer=self.printer.get(), copies=self.copies_count(), auto_print=self.auto_print.get())
        save_settings(self.settings)

    def print_pdfs(self, pdfs, auto: bool = False) -> bool:
        """PDF を順番に印刷に送る。auto (作ったらすぐ印刷) のときは、確認の画面を出さない。"""
        pdfs = [p for p in pdfs if p]
        if not pdfs:
            return False
        printer = self.printer.get()
        if not printer:
            if not self._print_error_shown:
                self._print_error_shown = True
                messagebox.showwarning("確認", "プリンタを選んでください (一覧に無ければ、PC にプリンタを追加して「一覧を更新」)。")
            return False
        for pdf in pdfs:
            self.print_queue.add(pdf, printer, self.copies_count())
        if not auto:
            self._log(f"印刷に送ります: {len(pdfs)} 件 → {printer} ({self.copies_count()} 部ずつ)")
        return True

    # ------------------------------------------------------------ テンプレート

    def reload_templates(self):
        self.templates, errors = list_templates(paths.template_dirs())
        self.template_combo["values"] = [t.name for t in self.templates]
        last = self.settings.get("template")
        chosen = next((t for t in self.templates if t.id == last), self.templates[0] if self.templates else None)
        self.template_name.set(chosen.name if chosen else "")
        for e in errors:
            self._log("× " + e.replace("\n", " "))
        if errors:
            messagebox.showwarning("読めないテンプレートがあります", "\n\n".join(errors))

    def _template(self):
        return next((t for t in self.templates if t.name == self.template_name.get()), None)

    def _remember_template(self):
        tpl = self._template()
        if tpl:
            self.settings["template"] = tpl.id
            save_settings(self.settings)

    def preview_template(self):
        tpl = self._template()
        if not tpl:
            messagebox.showwarning("確認", "テンプレートを選んでください")
            return

        def task():
            self.events.put(("status", f"「{tpl.name}」の試作 PDF を作っています…"))
            out = paths.output_dir() / "preview" / tpl.id
            made, warnings = preview(tpl, out, paths.default_font())
            for w in warnings:
                self.events.put(("log", "注意: " + w))
            self.events.put(("previewed", made[0]))

        self._start(task)

    def close(self):
        if getattr(self, "_closing", False):
            return
        if (self.busy or self.manager_busy()) and not messagebox.askyesno(
                "確認", "処理中です。終了すると、抽出中のデータは保存されません。終了しますか？"):
            return
        self._closing = True
        # トレイの見張りに終わるよう伝え、画面を止めずに待つ (通信中の命令が終わるまで数秒かかることがある)
        threads = []
        if self.manager:
            threads = [w for w in self.manager.watchers.values()] + [self.manager._thread]
            self.manager.stop(wait=False)
            self.manager = None
        if self.batch_tab and self.batch_tab.session:
            self.batch_tab.session.close()
        self.root.title(f"{version.TITLE} (終了しています…)")
        self.status.set("終了しています…")
        deadline = time.monotonic() + 4

        def finish():
            if any(t and t.is_alive() for t in threads) and time.monotonic() < deadline:
                self.root.after(100, finish)
                return
            logging.info("終了")
            self.root.quit()
            self.root.destroy()

        finish()

    def _birth_entry(self, parent, row):
        """生年月日: 西暦・月・日の3つの欄。数字だけ入り、欄が埋まったら次の欄へ進む。"""
        ttk.Label(parent, text="生年月日").grid(row=row, column=0, sticky="w", **PAD)
        box = ttk.Frame(parent)
        box.grid(row=row, column=1, sticky="w", **PAD)
        entries = []
        for i, (var, digits) in enumerate(zip(self.birth, (4, 2, 2))):
            if i:
                ttk.Label(box, text="/").pack(side="left", padx=4)
            check = (box.register(lambda text, n=digits: text.isdigit() and len(text) <= n or text == ""), "%P")
            entry = ttk.Entry(box, textvariable=var, width=digits + 1, validate="key", validatecommand=check)
            entry.pack(side="left")
            entries.append(entry)
        for entry, var, digits, following in zip(entries[:2], self.birth, (4, 2), entries[1:]):
            # 打って欄が埋まったときだけ進む (「テスト用の人を入れる」で値を入れたときは動かない)
            entry.bind("<KeyRelease>", lambda e, v=var, n=digits, nxt=following:
                       nxt.focus_set() if e.char.isdigit() and len(v.get()) == n else None)
        wrap_to_width(ttk.Label(parent, text="西暦 / 月 / 日 (例: 1960 / 4 / 1)", foreground="gray")).grid(
            row=row, column=2, sticky="ew", padx=(0, 8))

    def _entry(self, parent, row, label, var, width, hint=""):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", **PAD)
        ttk.Entry(parent, textvariable=var, width=width).grid(row=row, column=1, sticky="w", **PAD)
        if hint:
            wrap_to_width(ttk.Label(parent, text=hint, foreground="gray")).grid(row=row, column=2, sticky="ew", padx=(0, 8))

    # ------------------------------------------------------------ 入力チェック

    def _person(self) -> pipeline.Person | None:
        problems = []
        name = self.name.get().strip()
        if not name:
            problems.append("氏名を入力してください")
        birth = None
        try:
            birth = date(*(int(v.get()) for v in self.birth))
            if not date(1900, 1, 1) <= birth <= date.today():
                raise ValueError
        except ValueError:
            problems.append("生年月日を 西暦 / 月 / 日 の数字で入力してください (例: 1960 / 4 / 1)")
        height = self._int(self.height.get(), 50, 250)
        if height is None:
            problems.append("身長を cm の整数で入力してください (50〜250)")
        weight = self._int(self.weight.get(), 10, 250)
        if weight is None:
            problems.append("体重を kg の整数で入力してください (10〜250)")
        if self.use_id.get() and not self.subject_id.get().strip():
            problems.append("上の「名前」を「ID」にしているので、ID を入力してください")
        if problems:
            messagebox.showwarning("入力を確認してください", "\n".join(problems))
            return None
        return pipeline.Person(name, birth, self.gender.get(), height, weight, self.subject_id.get().strip())

    @staticmethod
    def _int(text, lo, hi):
        try:
            v = int(round(float(text.strip())))
        except ValueError:
            return None
        return v if lo <= v <= hi else None

    # ------------------------------------------------------------ 実行

    def from_device(self):
        person, tpl = self._person(), self._template()
        if person and self._check_template(tpl):
            use_id = self.use_id.get()
            self._start(lambda: self._device_task(person, tpl, use_id))

    def _check_template(self, tpl) -> bool:
        if tpl is None:
            messagebox.showwarning("確認", "レポートのテンプレートを選んでください")
            return False
        self._remember_template()
        return True

    def from_file(self):
        person, tpl = self._person(), self._template()
        if not person or not self._check_template(tpl):
            return
        path = filedialog.askopenfilename(
            title="生データを選択", initialdir=pipeline.raw_dir() if pipeline.raw_dir().exists() else paths.app_dir(),
            filetypes=[("生データ", "*.csv")])
        if path:
            use_id = self.use_id.get()
            self._start(lambda: self._file_task(person, path, tpl, use_id))

    def _start(self, task):
        if self.busy:
            return
        self.busy = True
        for b in (self.btn_device, self.btn_file, self.btn_preview):
            b.state(["disabled"])
        self.progress.configure(value=0, maximum=1)

        def run():
            try:
                task()
            except (device.DeviceError, RawDataError, TemplateError) as e:
                logging.exception("失敗")
                self.events.put(("error", str(e)))
            except Exception as e:
                logging.exception("予期しないエラー")
                traceback.print_exc()
                self.events.put(("error", f"予期しないエラーが発生しました。\n{type(e).__name__}: {e}"))
            finally:
                self.events.put(("idle", None))

        threading.Thread(target=run, daemon=True).start()

    def _device_task(self, person, tpl, use_id):
        self.events.put(("status", "活動量計と通信しています…"))
        raw = device.download(
            on_progress=lambda done, total: self.events.put(("progress", (done, total))),
            on_waiting=lambda: self.events.put(("status", "活動量計を待っています… 通信トレイの上にのせてください")),
            on_info=lambda serial, start, end: self.events.put(
                ("log", f"センサID {serial}: {start:%Y/%m/%d %H:%M} 〜 {end:%Y/%m/%d %H:%M}")),
        )
        saved = raw.save(pipeline.raw_dir())
        self.events.put(("log", f"生データを保存しました: {saved.name}"))
        if raw.warning:
            self.events.put(("warning", raw.warning))
        self._make(person, raw, tpl, use_id)

    def _file_task(self, person, path, tpl, use_id):
        raw = RawFile.load(path)
        self.events.put(("log", f"センサID {raw.serial}: {raw.start:%Y/%m/%d %H:%M} 〜 {raw.end:%Y/%m/%d %H:%M}"))
        self._make(person, raw, tpl, use_id)

    def _make(self, person, raw, tpl, use_id):
        self.events.put(("status", "PDF を作成しています…"))
        pdf = pipeline.make_feedback(raw, person, tpl, self.correction.get(), use_id=use_id)
        logging.info("PDF 作成: %s (生データ %s, 0補正 %s)", pdf, raw.file_name, "あり" if self.correction.get() else "なし")
        self.events.put(("done", pdf))

    def _poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "status":
                    self.status.set(value)
                elif kind == "progress":
                    done, total = value
                    self.progress.configure(maximum=total, value=done)
                    self.status.set(f"データを読み込んでいます… {done * 100 // total}%")
                elif kind == "log":
                    self._log(value)
                elif kind == "error":
                    self.status.set("失敗しました")
                    self._log("× " + value.replace("\n", " "))
                    messagebox.showerror("失敗しました", value)
                elif kind == "warning":
                    self._log("⚠ " + value)
                    messagebox.showwarning("記録の一部が欠けています", value + "\n\nPDF はこのまま作ります。")
                elif kind == "done":
                    self.status.set("完了しました")
                    self._log(f"PDF を作成しました: {value}")
                    self.last_pdf = value
                    self.btn_print.state(["!disabled"])
                    printed = self.auto_print.get() and self.print_pdfs([value], auto=True)
                    note = "印刷に送りました。\n\n" if printed else ""
                    if messagebox.askyesno("完了", f"PDF を作成しました。\n{value.name}\n\n{note}保存先のフォルダを開きますか？"):
                        open_in_file_manager(value)
                elif kind == "printed":
                    ok, msg = value
                    self._log(("印刷: " if ok else "× ") + msg)
                    if ok:
                        self._print_error_shown = False
                    elif not self._print_error_shown:   # 続けて失敗しても、画面で知らせるのは1回
                        self._print_error_shown = True
                        messagebox.showerror("印刷できませんでした", msg + "\n\nプリンタの電源・用紙・接続を確かめてください。")
                elif kind == "batch_pdf":
                    pdf, fresh = value
                    if fresh and self.auto_print.get():
                        self.print_pdfs([pdf], auto=True)
                elif kind == "previewed":
                    self.status.set("試作 PDF を作りました")
                    self._log(f"試作 PDF: {value.parent}")
                    open_in_file_manager(value)
                elif kind == "tray":
                    no, st, msg, pr = value
                    for tab in self.tray_tabs():
                        tab.trays.update_tray(no, st, msg, pr)
                    if st == "remove" and pr >= 1.0:
                        self.root.bell()
                    if st in ("remove", "error"):
                        logging.info("トレイ%d: %s", no, msg)
                    if self.batch_tab:
                        self.batch_tab.schedule_refresh()
                elif kind == "trays":
                    for tab in self.tray_tabs():
                        tab.trays.set_trays(value)
                    self._log(f"USB 通信トレイ: {len(value)} 台")
                elif kind == "reconnected":
                    self.reconnecting = False
                    self.tray_numbers = {}          # 今つながっているトレイだけで 1 から振り直す
                    for tab in self.tray_tabs():
                        tab.trays.reconnected()
                    for tab in self.tray_tabs():
                        if tab:
                            tab.trays.btn_reconnect.state(["!disabled"])
                    if self.active_tab() != "single" and self.manager is None:
                        self._start_manager()
                    self.log("通信トレイをつなぎ直しました")
                elif kind == "batch_changed":
                    self.batch_tab.schedule_refresh()
                elif kind == "reg_serial":
                    self.register_tab.on_serial(*value)
                elif kind == "start_row":
                    self.start_tab.add_row(*value)
                elif kind == "idle":
                    self.busy = False
                    for b in (self.btn_device, self.btn_file, self.btn_preview):
                        b.state(["!disabled"])
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _log(self, message):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")


def _single_instance():
    """同じフォルダのアプリが2つ同時に動かないようにする (トレイの取り合いになるため)。

    ロックは開いたファイルに付く。アプリが終われば (落ちても) OS が外す。戻り値は終了まで持っておく。
    """
    path = paths.output_dir() / "logs" / ".running.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def main():
    if paths.translocated():
        # 一時フォルダは書き込めず、ログも作れないので、案内だけ出して終わる
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(version.TITLE, paths.TRANSLOCATED_MESSAGE)
        root.destroy()
        return
    log_path = setup_logging()
    lock = _single_instance()
    if lock is None:
        logging.info("すでに起動しているので終了")
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(version.TITLE,
                            "このアプリはすでに起動しています。\n開いているウィンドウを使ってください。")
        root.destroy()
        return
    logging.info("start %s (log: %s)", version.VERSION, log_path)
    device.prepare()
    root = tk.Tk()
    App(root)
    root.mainloop()
