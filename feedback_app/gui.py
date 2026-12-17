"""画面: 対象者の情報を入れて、活動量計から抽出 → フィードバック PDF を作る (1人分)。"""
from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import traceback
from datetime import date, datetime
from tkinter import filedialog, messagebox, ttk

from . import device, paths, pipeline
from .rawdata import RawDataError, RawFile
from .report.preview import preview
from .report.template import TemplateError, list_templates
from .sensors import SensorError, SensorLedger
from .tray_watch import TrayManager
from .gui_multi import BatchTab, Dispatcher, RegisterTab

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


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("活動量計 フィードバック作成")
        root.geometry("900x760")
        root.minsize(720, 600)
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
        self.btn_preview = ttk.Button(tbox, text="試し刷り", command=self.preview_template)
        self.btn_preview.pack(side="left", padx=4)
        ttk.Button(tbox, text="再読み込み", command=self.reload_templates).pack(side="left", padx=4)
        self.correction = tk.BooleanVar(value=True)
        ttk.Checkbutton(tbox, text="0補正を行う", variable=self.correction,
                        command=self._template_changed).pack(side="left", padx=12)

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
        self.batch_tab = self.register_tab = None
        if self.ledger is not None:
            self.batch_tab = BatchTab(self.notebook, self)
            self.notebook.add(self.batch_tab, text="まとめて作成")
            self.register_tab = RegisterTab(self.notebook, self)
            self.notebook.add(self.register_tab, text="センサの登録")
        self._tab = "single"
        self.notebook.bind("<<NotebookTabChanged>>", lambda _e: self._tab_changed())

        self.log_text = tk.Text(root, height=6, state="disabled", wrap="word")
        self.log_text.pack(fill="x", padx=12, pady=(4, 12))

        self.reload_templates()
        root.after(100, self._poll)

    def _build_single(self, root):
        form = ttk.LabelFrame(root, text="対象者")
        form.pack(fill="x", padx=12, pady=(12, 6))
        self.name = tk.StringVar()
        self.subject_id = tk.StringVar()
        self.birth = tk.StringVar()
        self.gender = tk.IntVar(value=0)
        self.height = tk.StringVar()
        self.weight = tk.StringVar()
        self._entry(form, 0, "氏名", self.name, 24, "PDF に印字します")
        self._entry(form, 1, "ID (任意)", self.subject_id, 16, "CSV のファイル名に使います (空ならシリアル番号)")
        self._entry(form, 2, "生年月日", self.birth, 12, "例: 1960/04/01")
        ttk.Label(form, text="性別").grid(row=3, column=0, sticky="w", **PAD)
        g = ttk.Frame(form)
        g.grid(row=3, column=1, columnspan=2, sticky="w")
        ttk.Radiobutton(g, text="男性", variable=self.gender, value=0).pack(side="left", padx=(8, 4))
        ttk.Radiobutton(g, text="女性", variable=self.gender, value=1).pack(side="left", padx=4)
        self._entry(form, 4, "身長 (cm)", self.height, 6)
        self._entry(form, 5, "体重 (kg)", self.weight, 6)

        buttons = ttk.Frame(root)
        buttons.pack(fill="x", padx=12, pady=6)
        self.btn_device = ttk.Button(buttons, text="活動量計から抽出して PDF を作成", command=self.from_device)
        self.btn_device.pack(side="left", expand=True, fill="x", padx=4, ipady=6)
        self.btn_file = ttk.Button(buttons, text="保存済みの生データから作成", command=self.from_file)
        self.btn_file.pack(side="left", padx=4, ipady=6)

        self.progress = ttk.Progressbar(root, mode="determinate", maximum=1)
        self.progress.pack(fill="x", padx=12, pady=(6, 0))
        self.status = tk.StringVar(value="活動量計を USB 通信トレイに置いて、上のボタンを押してください")
        ttk.Label(root, textvariable=self.status).pack(anchor="w", padx=12)

    # ------------------------------------------------------------ タブと通信トレイの見張り

    def active_tab(self) -> str:
        index = self.notebook.index(self.notebook.select())
        return ("single", "batch", "register")[index]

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
            self.notebook.select(("single", "batch", "register").index(self._tab))
            return
        self._tab = new
        if new == "single":
            self._stop_manager()
            return
        (self.batch_tab if new == "batch" else self.register_tab).activate()
        if self.manager is None:
            self.manager = TrayManager(
                self.dispatcher,
                on_state=lambda no, st, msg, pr: self.events.put(("tray", (no, st, msg, pr))),
                on_trays=lambda nums: self.events.put(("trays", nums)))
            self.manager.start()
            logging.info("通信トレイの見張りを開始")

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

    def save_settings(self):
        save_settings(self.settings)

    def open_file(self, path):
        open_in_file_manager(path)

    def log(self, message):
        logging.info(message)
        self._log(message)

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
            self.events.put(("status", f"「{tpl.name}」の試し刷りを作っています…"))
            out = paths.output_dir() / "preview" / tpl.id
            made, warnings = preview(tpl, out, paths.default_font())
            for w in warnings:
                self.events.put(("log", "注意: " + w))
            self.events.put(("previewed", made[0]))

        self._start(task)

    def close(self):
        if (self.busy or self.manager_busy()) and not messagebox.askyesno(
                "確認", "処理中です。終了すると、抽出中のデータは保存されません。終了しますか？"):
            return
        self._stop_manager()
        if self.batch_tab and self.batch_tab.session:
            self.batch_tab.session.close()
        self.root.quit()
        self.root.destroy()

    def _entry(self, parent, row, label, var, width, hint=""):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", **PAD)
        ttk.Entry(parent, textvariable=var, width=width).grid(row=row, column=1, sticky="w", **PAD)
        if hint:
            ttk.Label(parent, text=hint, foreground="gray").grid(row=row, column=2, sticky="w")

    # ------------------------------------------------------------ 入力チェック

    def _person(self) -> pipeline.Person | None:
        problems = []
        name = self.name.get().strip()
        if not name:
            problems.append("氏名を入力してください")
        birth = None
        try:
            birth = datetime.strptime(self.birth.get().strip(), "%Y/%m/%d").date()
            if not date(1900, 1, 1) <= birth <= date.today():
                raise ValueError
        except ValueError:
            problems.append("生年月日を 1960/4/1 の形で入力してください")
        height = self._int(self.height.get(), 50, 250)
        if height is None:
            problems.append("身長を cm の整数で入力してください (50〜250)")
        weight = self._int(self.weight.get(), 10, 250)
        if weight is None:
            problems.append("体重を kg の整数で入力してください (10〜250)")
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
            self._start(lambda: self._device_task(person, tpl))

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
            self._start(lambda: self._file_task(person, path, tpl))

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

    def _device_task(self, person, tpl):
        self.events.put(("status", "活動量計と通信しています…"))
        raw = device.download(
            on_progress=lambda done, total: self.events.put(("progress", (done, total))),
            on_waiting=lambda: self.events.put(("status", "活動量計を待っています… 通信トレイの上にのせてください")),
            on_info=lambda serial, start, end: self.events.put(
                ("log", f"センサID {serial}: {start:%Y/%m/%d %H:%M} 〜 {end:%Y/%m/%d %H:%M}")),
        )
        saved = raw.save(pipeline.raw_dir())
        self.events.put(("log", f"生データを保存しました: {saved.name}"))
        self._make(person, raw, tpl)

    def _file_task(self, person, path, tpl):
        raw = RawFile.load(path)
        self.events.put(("log", f"センサID {raw.serial}: {raw.start:%Y/%m/%d %H:%M} 〜 {raw.end:%Y/%m/%d %H:%M}"))
        self._make(person, raw, tpl)

    def _make(self, person, raw, tpl):
        self.events.put(("status", "PDF を作成しています…"))
        pdf = pipeline.make_feedback(raw, person, tpl, self.correction.get())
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
                elif kind == "done":
                    self.status.set("完了しました")
                    self._log(f"PDF を作成しました: {value}")
                    if messagebox.askyesno("完了", f"PDF を作成しました。\n{value.name}\n\n保存先のフォルダを開きますか？"):
                        open_in_file_manager(value)
                elif kind == "previewed":
                    self.status.set("試し刷りを作りました")
                    self._log(f"試し刷り: {value.parent}")
                    open_in_file_manager(value)
                elif kind == "tray":
                    no, st, msg, pr = value
                    for tab in (self.batch_tab, self.register_tab):
                        tab.trays.update_tray(no, st, msg, pr)
                    if st == "remove" and pr >= 1.0:
                        self.root.bell()
                    if st in ("remove", "error"):
                        logging.info("トレイ%d: %s", no, msg)
                    if self.batch_tab:
                        self.batch_tab.schedule_refresh()
                elif kind == "trays":
                    for tab in (self.batch_tab, self.register_tab):
                        tab.trays.set_trays(value)
                    self._log(f"USB 通信トレイ: {len(value)} 台")
                elif kind == "batch_changed":
                    self.batch_tab.schedule_refresh()
                elif kind == "reg_serial":
                    self.register_tab.on_serial(*value)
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


def main():
    log_path = setup_logging()
    logging.info("start (log: %s)", log_path)
    device.prepare()
    root = tk.Tk()
    App(root)
    root.mainloop()
