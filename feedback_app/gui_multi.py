"""画面: 「まとめて作成」と「センサの登録」のタブ。どちらもトレイの見張り (tray_watch) を使う。

見張り役のスレッドからの知らせは、App.events (キュー) を通して画面のスレッドで処理する。
"""
from __future__ import annotations

import logging
import tkinter as tk
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import device, paths, pipeline
from .batch import DONE, ERROR, FINISHED, MAKING, NO_DATA, PENDING, READING, AlreadyDone, BatchSession, Busy, Mismatch
from .roster import RosterError, write_blank
from .sensors import SensorError, SensorLedger, normalize_number

log = logging.getLogger(__name__)

def wrap_to_width(label: ttk.Label) -> ttk.Label:
    """文を、置かれた枠の幅で折り返す (枠より長い文の右側が切れて見えなくならないように)。

    label は fill="x" (grid なら sticky="ew" で列に weight) で置き、枠の幅いっぱいを使えるようにしておく。
    """
    def fit(event):
        width = max(event.width - 4, 80)
        if label.cget("wraplength") != width:
            label.configure(wraplength=width)
    label.configure(wraplength=1)      # 文の長さで枠を押し広げない
    label.bind("<Configure>", fit, add="+")
    return label


TRAY_TEXT = {
    "empty": "活動量計を置いてください",
    "reading": "",
    "remove": "",
    "error": "",
    "gone": "外されました",
    "wait": "",
}


class TrayPanel(ttk.LabelFrame):
    """トレイごとの様子 (1台1行)。"""

    SEARCHING = "通信トレイを探しています… (見つからなければ USB ケーブルを確認)"

    def __init__(self, parent, on_reconnect=None):
        super().__init__(parent, text="USB 通信トレイ")
        self.rows: dict[int, tuple[tk.StringVar, ttk.Progressbar, ttk.Label]] = {}
        self.tags: dict[int, str] = {}           # トレイ番号 → 目印 (シリアル番号の末尾)
        self.names: dict[int, ttk.Label] = {}    # トレイ番号 → 「トレイ1 (7F833A)」の表示
        if on_reconnect:
            bar = ttk.Frame(self)
            bar.pack(fill="x", padx=8, pady=(2, 0))
            self.btn_reconnect = ttk.Button(bar, text="通信トレイをつなぎ直す", command=on_reconnect)
            self.btn_reconnect.pack(side="right")
        self.none = wrap_to_width(ttk.Label(self, text=self.SEARCHING, foreground="gray"))
        self.none.pack(fill="x", padx=8, pady=4)

    def show_reconnecting(self):
        """行を全部消して、番号を振り直せるようにする。"""
        for _var, _bar, label in self.rows.values():
            label.master.destroy()
        self.rows.clear()
        self.names.clear()
        self.tags.clear()
        self.none.configure(text="つなぎ直しています…")
        self.none.pack(fill="x", padx=8, pady=4)

    def reconnected(self):
        self.none.configure(text=self.SEARCHING)

    @staticmethod
    def tray_name(no: int, tag: str) -> str:
        return f"トレイ{no} ({tag})" if tag else f"トレイ{no}"

    def set_trays(self, trays: dict[int, str]):
        """今つながっているトレイ (番号 → 目印)。"""
        self.tags.update(trays)
        for no, label in self.names.items():
            label.configure(text=self.tray_name(no, self.tags.get(no, "")))
        for no in list(self.rows):
            if no not in trays:
                self.update_tray(no, "gone", "", 0)
        self.none.pack_forget() if trays or self.rows else None

    def update_tray(self, no: int, state: str, message: str, progress: float):
        if no not in self.rows:
            self.none.pack_forget()
            frame = ttk.Frame(self)
            frame.pack(fill="x", padx=8, pady=2)
            name = ttk.Label(frame, text=self.tray_name(no, self.tags.get(no, "")), width=16)
            name.pack(side="left")
            self.names[no] = name
            bar = ttk.Progressbar(frame, length=140, maximum=1)
            bar.pack(side="left", padx=6)
            var = tk.StringVar()
            label = wrap_to_width(ttk.Label(frame, textvariable=var))
            label.pack(side="left", fill="x", expand=True)
            self.rows[no] = (var, bar, label)
        var, bar, label = self.rows[no]
        text = message or TRAY_TEXT.get(state, "")
        if state == "reading":
            text = f"{message}  {progress * 100:.0f}%"
        var.set(text)
        bar.configure(value=progress if state in ("reading", "remove") else 0)
        color = {"reading": "#1d4ed8", "remove": "#15803d", "error": "#c2410c", "gone": "gray", "wait": "gray"}.get(state, "")
        label.configure(foreground=color)


class Dispatcher:
    """見張り役からの問い合わせを、今表示しているタブに渡す。"""

    def __init__(self):
        self.target = None

    def should_extract(self, serial, tray_no):
        if self.target is None:
            return False, "名簿を開くと抽出を始めます"
        return self.target.should_extract(serial, tray_no)

    def writer(self):
        """今のタブが「測定開始」なら、その書き込み役を返す。"""
        target = self.target
        return target if target is not None and hasattr(target, "handle_meter") else None

    def progress(self, serial, value):
        if self.target is not None and hasattr(self.target, "progress"):
            self.target.progress(serial, value)

    def extracted(self, raw, tray_no):
        return self.target.extracted(raw, tray_no)

    def failed(self, serial, tray_no, message):
        if self.target is not None:
            self.target.failed(serial, tray_no, message)


# ====================================================================== まとめて作成

FILTERS = {
    "すべて": None,
    "まだ": (PENDING,),
    "抽出中・作成中": (READING, MAKING),
    "完了": FINISHED,
    "要対応": (ERROR,),
}


class BatchTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.session: BatchSession | None = None
        self._refresh_pending = False

        top = ttk.Frame(self)
        top.pack(fill="x", padx=8, pady=(8, 4))
        ttk.Button(top, text="名簿を開く…", command=self.open_roster).pack(side="left")
        ttk.Button(top, text="空の名簿を保存…", command=self.save_blank).pack(side="left", padx=4)
        self.roster_label = tk.StringVar(value="名簿 (CSV) を開いてください")
        wrap_to_width(ttk.Label(top, textvariable=self.roster_label)).pack(side="left", fill="x", expand=True, padx=8)

        self.trays = TrayPanel(self, on_reconnect=app.reconnect_trays)
        self.trays.pack(fill="x", padx=8, pady=4)

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=8, pady=(6, 2))
        self.counts = tk.StringVar()
        ttk.Label(bar, textvariable=self.counts, font=("", 12, "bold")).pack(side="left")
        self.filter = tk.StringVar(value="すべて")
        f = ttk.Combobox(bar, textvariable=self.filter, values=list(FILTERS), state="readonly", width=12)
        f.pack(side="right")
        f.bind("<<ComboboxSelected>>", lambda _e: self.refresh())
        ttk.Label(bar, text="表示:").pack(side="right", padx=4)

        tf = ttk.Frame(self)
        tf.pack(fill="both", expand=True, padx=8)
        cols = ("number", "name", "status", "detail")
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", height=10, selectmode="extended")
        for c, text, w in zip(cols, ("管理番号", "氏名", "状態", "詳細"), (70, 140, 120, 420)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=w, stretch=(c == "detail"), anchor="center" if c == "number" else "w")
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        for tag, color in (("done", "#15803d"), ("error", "#c2410c"), ("busy", "#1d4ed8"), ("unassigned", "#b45309")):
            self.tree.tag_configure(tag, foreground=color)
        self.tree.bind("<Double-1>", lambda _e: self.on_double())

        btns = ttk.Frame(self)
        btns.pack(side="bottom", fill="x", padx=8, pady=6, before=tf)   # 縦が足りないときは表が縮む
        self.b_assign = ttk.Button(btns, text="管理番号を入力", command=self.assign_selected)
        self.b_assign.pack(side="left")
        self.b_redo = ttk.Button(btns, text="再抽出", command=self.redo_selected)
        self.b_redo.pack(side="left", padx=4)
        self.b_pdf = ttk.Button(btns, text="PDF を開く", command=self.open_selected_pdf)
        self.b_pdf.pack(side="left", padx=4)
        ttk.Button(btns, text="PDF のフォルダを開く", command=self.open_folder).pack(side="right")
        ttk.Button(btns, text="全員の PDF を作り直す", command=self.remake_all).pack(side="right", padx=4)
        pbtns = ttk.Frame(self)
        pbtns.pack(side="bottom", fill="x", padx=8, pady=(0, 4), before=btns)
        ttk.Label(pbtns, text="印刷:").pack(side="left")
        ttk.Button(pbtns, text="選んだ人を印刷", command=self.print_selected).pack(side="left", padx=4)
        ttk.Button(pbtns, text="完了した全員を印刷 (管理番号順)", command=self.print_all).pack(side="left", padx=4)
        wrap_to_width(ttk.Label(pbtns, text="Shift / ⌘(Ctrl) + クリックで複数選択",
                                foreground="gray")).pack(side="left", fill="x", expand=True, padx=8)
        wrap_to_width(ttk.Label(self, text="完了したら外して次を置く。ダブルクリック: PDF を開く / 管理番号を入力",
                                foreground="gray")).pack(side="bottom", fill="x", padx=8, pady=(0, 6), before=pbtns)
        self.refresh()

    # ------------------------------------------------------------ 名簿

    def _roster_dir(self) -> str:
        """名簿を選ぶ画面で最初に出すフォルダ。前に開いたフォルダが無くなっていれば (別の PC など) アプリの場所。"""
        last = self.app.settings.get("roster_dir")
        return last if last and Path(last).is_dir() else str(paths.app_dir())

    def open_roster(self):
        if self.app.manager_busy():
            messagebox.showwarning("確認", "抽出中は名簿を切り替えられません。抽出が終わってから開いてください。")
            return
        path = filedialog.askopenfilename(title="名簿 (CSV) を選択", filetypes=[("CSV", "*.csv")],
                                          initialdir=self._roster_dir())
        if not path:
            return
        tpl = self.app.current_template()
        if tpl is None:
            return
        try:
            session = BatchSession(path, tpl, self.app.correction.get(), self.app.ledger,
                                   on_change=lambda: self.app.events.put(("batch_changed", None)),
                                   use_id=self.app.use_id.get(),
                                   on_pdf=lambda number, pdf, fresh: self.app.events.put(("batch_pdf", (pdf, fresh))))
        except RosterError as e:
            messagebox.showerror("名簿を読めません", str(e))
            return
        if session.mismatches:
            if not ask_mismatches(self, session.roster_path.name, session.mismatches):
                session.close()
                logging.info("名簿の中身が前回と違うため、開くのをやめました: %s", session.roster_path)
                return
            n = session.discard_mismatches()
            self.app.log(f"前回と違う {n} 人の記録を消し、「まだ」から始めます (生データと PDF のファイルは残っています)")
        if self.session:
            self.session.close()
        self.session = session
        self.app.settings["roster_dir"] = str(session.roster_path.parent)
        self.app.save_settings()
        self.roster_label.set(f"名簿: {session.roster_path.name} ({len(session.rows)} 人)  出力先: {session.folder}")
        logging.info("名簿を開きました: %s (%d 人)", session.roster_path, len(session.rows))
        self.app.dispatcher.target = session if self.app.active_tab() == "batch" else self.app.dispatcher.target
        self.refresh()
        self.warn_missing_ids()

    def warn_missing_ids(self):
        """名前を「ID」にしているのに、名簿で ID が空の人がいれば知らせる。"""
        s = self.session
        if not s or not self.app.use_id.get():
            return
        missing = sorted(s.missing_ids(), key=int)
        if missing:
            shown = "、".join(s.label(n) for n in missing[:10]) + (f" ほか {len(missing) - 10} 人" if len(missing) > 10 else "")
            messagebox.showwarning("ID が空の人がいます", f"レポートの名前を「ID」にしていますが、名簿で ID が空の人が {len(missing)} 人います。\n"
                                   f"{shown}\n\nこの人たちの PDF は作れません (「要対応」になります)。"
                                   "名簿に ID を入れて開き直すか、名前を「氏名」にしてください。")

    def save_blank(self):
        path = filedialog.asksaveasfilename(title="空の名簿を保存", defaultextension=".csv", initialfile="名簿.csv",
                                            filetypes=[("CSV", "*.csv")])
        if path:
            write_blank(path)
            messagebox.showinfo("保存しました", f"{path}\n\nExcel で開いて記入し、「CSV」で保存してください。\n"
                                "生年月日は YYYY/MM/DD (例 1960/04/01)、性別は 男性 か 女性 です。")

    def activate(self):
        self.app.dispatcher.target = self.session

    def options_changed(self):
        if self.session:
            tpl = self.app.current_template(quiet=True)
            if tpl:
                self.session.set_options(tpl, self.app.correction.get(), self.app.use_id.get())

    # ------------------------------------------------------------ 表

    def schedule_refresh(self):
        if not self._refresh_pending:
            self._refresh_pending = True
            self.after(250, self.refresh)

    def refresh(self):
        self._refresh_pending = False
        s = self.session
        if not s:
            self.counts.set("")
            return
        wanted = FILTERS[self.filter.get()]
        selected = self.tree.selection()
        items = []
        with s.lock:
            for serial, u in s.unassigned.items():
                if wanted is None or ERROR in (wanted or ()):
                    st = "抽出中" if not u.raw_file else "未割り当て"
                    detail = (f"センサ {serial}  " + (f"{u.message} {u.progress * 100:.0f}%" if not u.raw_file else u.message))
                    items.append((f"u:{serial}", (u.number or "?", "", st, detail), "unassigned"))
            for number, r in sorted(s.rows.items(), key=lambda kv: int(kv[0])):
                if wanted is not None and r.status not in wanted:
                    continue
                detail = r.message
                if r.status == READING:
                    detail = f"{r.message} {r.progress * 100:.0f}%"
                elif r.status in FINISHED and not r.message:
                    detail = f"センサ {r.serial}"
                tag = {DONE: "done", NO_DATA: "done", ERROR: "error", READING: "busy", MAKING: "busy"}.get(r.status, "")
                items.append((f"r:{number}", (number.zfill(s.width), r.name, r.status, detail), tag))
            c = s.counts()
        existing = set(self.tree.get_children())
        keep = {iid for iid, _, _ in items}
        for iid in existing - keep:
            self.tree.delete(iid)
        for index, (iid, values, tag) in enumerate(items):
            if iid in existing:
                self.tree.item(iid, values=values, tags=(tag,))
                self.tree.move(iid, "", index)
            else:
                self.tree.insert("", index, iid=iid, values=values, tags=(tag,))
        keep = [iid for iid in selected if self.tree.exists(iid)]
        if keep and tuple(keep) != self.tree.selection():
            self.tree.selection_set(keep)
        text = f"完了 {c['done']} / {c['total']} 人"
        if c["reading"]:
            text += f"   抽出・作成中 {c['reading']}"
        if c["error"]:
            text += f"   要対応 {c['error']}"
        if c["unassigned"]:
            text += f"   未割り当てのセンサ {c['unassigned']}"
        self.counts.set(text)

    def _selected(self):
        sel = self.tree.selection()
        return sel[0] if sel else None

    def on_double(self):
        iid = self._selected()
        if not iid:
            return
        if iid.startswith("u:"):
            self.assign_selected()
        else:
            self.open_selected_pdf()

    def assign_selected(self):
        iid, s = self._selected(), self.session
        if not s or not iid or not iid.startswith("u:"):
            messagebox.showinfo("確認", "表で「未割り当て」のセンサを選んでください。")
            return
        serial = iid[2:]
        if not s.unassigned.get(serial) or not s.unassigned[serial].raw_file:
            messagebox.showinfo("確認", "抽出が終わってから入力してください。")
            return
        text = simpledialog.askstring("管理番号を入力", f"センサ {serial} に貼ってあるシールの番号を入力してください。",
                                      parent=self)
        if not text:
            return
        replace = overwrite = False
        while True:   # 確認が要るたびに聞いて、よければ付け足して呼び直す
            try:
                normalize_number(text)
                msg = s.assign(serial, text, replace=replace, overwrite=overwrite)
                break
            except Busy as e:
                messagebox.showwarning("確認", str(e))
                return
            except AlreadyDone as e:
                if not messagebox.askyesno("確認", f"{e}\n\n(いまの PDF は上書きされます。前の生データは残ります)"):
                    return
                overwrite = True
            except SensorError as e:
                if "数字" in str(e):
                    messagebox.showwarning("確認", str(e))
                    return
                if not messagebox.askyesno("確認", f"{e}\n\n台帳を書き換えて、この番号にしますか？"):
                    return
                replace = True
        self.app.log(msg)
        self.refresh()

    def redo_selected(self):
        iid, s = self._selected(), self.session
        if not s or not iid or not iid.startswith("r:"):
            return
        number = iid[2:]
        row = s.rows[number]
        if row.status in (READING, MAKING):
            return
        if row.status in FINISHED and not messagebox.askyesno(
                "再抽出", f"{s.label(number)} さんは完了しています。もう一度抽出しますか？\n(PDF は上書きされます)"):
            return
        s.redo(number)
        self.refresh()

    def print_selected(self):
        s = self.session
        if not s:
            return
        numbers = [iid[2:] for iid in self.tree.selection() if iid.startswith("r:")]
        pdfs = _finished_pdfs(s, numbers)
        if not pdfs:
            messagebox.showinfo("確認", "表で、完了した人を選んでください。")
            return
        if len(pdfs) < len(numbers):
            self.app.log(f"選んだ {len(numbers)} 人のうち、完了していない {len(numbers) - len(pdfs)} 人は印刷しません")
        self.app.print_pdfs(pdfs)

    def print_all(self):
        s = self.session
        if not s:
            return
        pdfs = _finished_pdfs(s, list(s.rows))
        if not pdfs:
            messagebox.showinfo("確認", "完了した人がまだいません。")
            return
        if messagebox.askyesno("確認", f"完了した {len(pdfs)} 人分を、管理番号順に印刷しますか？\n"
                                     f"プリンタ: {self.app.printer.get() or '(未選択)'}  /  {self.app.copies_count()} 部ずつ"):
            self.app.print_pdfs(pdfs)

    def open_selected_pdf(self):
        iid, s = self._selected(), self.session
        if s and iid and iid.startswith("r:"):
            pdf = s.rows[iid[2:]].pdf
            if pdf:
                self.app.open_file(pdf)

    def open_folder(self):
        if self.session:
            folder = self.session.folder / "PDF"
            self.app.open_file(folder if folder.exists() else self.session.folder)

    def remake_all(self):
        s = self.session
        tpl = self.app.current_template()
        if not s or not tpl:
            return
        name = "ID" if self.app.use_id.get() else "氏名"
        if messagebox.askyesno("確認", f"完了した人の PDF を、テンプレート「{tpl.name}」・名前は{name}で作り直しますか？\n"
                                     "(PDF だけ作れなかった人も作り直します。作り直した PDF は自動では印刷しません)"):
            n = s.remake_pdfs(tpl, self.app.correction.get(), self.app.use_id.get())
            self.app.log(f"{n} 人分の PDF を作り直します")


def ask_mismatches(parent, roster_name: str, mismatches: list[Mismatch]) -> bool:
    """名簿の中身が前回の記録と違う人を一覧で見せる。True: 違う人の記録を消して続ける / False: やめる。"""
    win = tk.Toplevel(parent)
    win.title("名簿が前回と違います")
    win.transient(parent.winfo_toplevel())
    win.resizable(True, True)
    ttk.Label(win, justify="left", wraplength=620, padding=(12, 12, 12, 6), text=(
        f"「{roster_name}」は前にも開いた名簿ですが、次の {len(mismatches)} 人は、"
        "同じ管理番号に前回とは違う人 (氏名か生年月日) が書かれています。\n"
        "このまま前回の記録を使うと、別の人のデータで PDF ができてしまいます。")).pack(fill="x")
    frame = ttk.Frame(win, padding=(12, 0))
    frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(frame, columns=("no", "old", "new"), show="headings", height=min(12, len(mismatches)))
    for col, text, width in (("no", "管理番号", 80), ("old", "前回の記録", 260), ("new", "今の名簿", 260)):
        tree.heading(col, text=text)
        tree.column(col, width=width, anchor="w")
    for m in sorted(mismatches, key=lambda m: int(m.number)):
        tree.insert("", "end", values=(m.number, f"{m.saved_name}  {m.saved_birth}", f"{m.name}  {m.birth}"))
    bar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=bar.set)
    tree.pack(side="left", fill="both", expand=True)
    bar.pack(side="left", fill="y")
    ttk.Label(win, justify="left", wraplength=620, padding=(12, 6), text=(
        "・違う人の記録だけ消して「まだ」から始める: ほかの人の記録はそのまま続きから。"
        "消した人の生データと PDF のファイルは残ります。\n"
        "・やめて名簿を確かめる: 何も変えずに閉じます。")).pack(fill="x")
    answer = {"ok": False}

    def choose(ok):
        answer["ok"] = ok
        win.destroy()

    btns = ttk.Frame(win, padding=12)
    btns.pack(fill="x")
    ttk.Button(btns, text="やめて名簿を確かめる", command=lambda: choose(False)).pack(side="right", padx=(6, 0))
    ttk.Button(btns, text="違う人の記録だけ消して「まだ」から始める", command=lambda: choose(True)).pack(side="right")
    win.protocol("WM_DELETE_WINDOW", lambda: choose(False))
    win.grab_set()
    win.wait_window()
    return answer["ok"]


def _finished_pdfs(session, numbers) -> list:
    rows = [session.rows[n] for n in sorted(numbers, key=int)]
    return [r.pdf for r in rows if r.status in FINISHED and r.pdf]


# ====================================================================== センサの登録

CHANGE_WARNING = ("【注意】このセンサや番号を配っている途中なら、全員の抽出が終わってから変えてください。\n"
                  "途中で変えると、別の人のデータとして PDF ができるおそれがあります。")


class RegisterHandler:
    def __init__(self, ledger: SensorLedger, events):
        self.ledger, self.events = ledger, events

    def should_extract(self, serial, tray_no):
        number = self.ledger.number_of(serial)
        self.events.put(("reg_serial", (serial, tray_no)))
        if number:
            return False, f"センサ {serial} は管理番号 {number} で登録済みです。取り外してください"
        return False, f"センサ {serial}: 下の欄に管理番号を入力してください (取り外して次を置いても大丈夫です)"

    def failed(self, *args):
        pass


class RegisterTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.handler = RegisterHandler(app.ledger, app.events)
        self.pending: list[str] = []   # 管理番号の入力待ちのシリアル番号
        self.idle_text = "センサを置いてください"   # 入力待ちがないときの表示 (直前に置いた・登録したセンサ)

        wrap_to_width(ttk.Label(self, text="センサをトレイに置き、シールの管理番号を入力して Enter")).pack(fill="x", padx=8, pady=(8, 4))
        self.trays = TrayPanel(self, on_reconnect=app.reconnect_trays)
        self.trays.pack(fill="x", padx=8, pady=4)

        box = ttk.LabelFrame(self, text="管理番号の入力")
        box.pack(fill="x", padx=8, pady=6)
        self.serial_var = tk.StringVar(value="センサを置いてください")
        ttk.Label(box, textvariable=self.serial_var, font=("", 12, "bold")).pack(side="left", padx=8, pady=8)
        self.number_var = tk.StringVar()
        self.entry = ttk.Entry(box, textvariable=self.number_var, width=10, font=("", 14))
        self.entry.pack(side="left", padx=4)
        self.entry.bind("<Return>", lambda _e: self.register())
        ttk.Button(box, text="登録", command=self.register).pack(side="left", padx=4)
        ttk.Button(box, text="あとで登録", command=self.skip).pack(side="left", padx=4)
        self.queue_var = tk.StringVar()
        wrap_to_width(ttk.Label(box, textvariable=self.queue_var, foreground="gray")).pack(
            side="left", fill="x", expand=True, padx=8)

        lf = ttk.LabelFrame(self, text=f"センサ台帳 ({app.ledger.path})")
        lf.pack(fill="both", expand=True, padx=8, pady=(0, 4))
        cols = ("number", "serial", "date", "memo")
        self.tree = ttk.Treeview(lf, columns=cols, show="headings", height=10, selectmode="browse")
        for c, text, w in zip(cols, ("管理番号", "シリアル番号", "登録日", "メモ"), (80, 120, 100, 300)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=w, anchor="center" if c != "memo" else "w", stretch=(c == "memo"))
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        btns = ttk.Frame(self)
        btns.pack(side="bottom", fill="x", padx=8, pady=(0, 8), before=lf)   # 縦が足りないときは表が縮む
        self.count_var = tk.StringVar()
        ttk.Label(btns, textvariable=self.count_var).pack(side="left")
        ttk.Button(btns, text="選んだ登録を削除", command=self.remove_selected).pack(side="right")
        ttk.Button(btns, text="番号を変更…", command=self.change_number).pack(side="right", padx=4)
        ttk.Button(btns, text="台帳のフォルダを開く", command=lambda: app.open_file(app.ledger.path)).pack(side="right", padx=4)
        self.refresh()

    def activate(self):
        self.app.dispatcher.target = self.handler
        self.entry.focus_set()

    def refresh(self, highlight: str | None = None):
        self.tree.delete(*self.tree.get_children())
        sensors = self.app.ledger.all()
        for s in sensors:
            self.tree.insert("", "end", iid=s.serial, values=(s.number, s.serial, s.registered, s.memo))
        self.count_var.set(f"登録済み {len(sensors)} 台")
        if highlight and self.tree.exists(highlight):
            self.tree.selection_set(highlight)
            self.tree.see(highlight)
        self._show_pending()

    def on_serial(self, serial: str, tray_no: int):
        number = self.app.ledger.number_of(serial)
        if number:
            self.idle_text = f"センサ {serial} は登録済み (管理番号 {number})"
            self.refresh(highlight=serial)
            self.app.log(f"トレイ{tray_no}: センサ {serial} は管理番号 {number} で登録済みです")
            return
        if serial not in self.pending:
            self.pending.append(serial)
            self.app.root.bell()
        self._show_pending()

    def _show_pending(self):
        if self.pending:
            self.serial_var.set(f"センサ {self.pending[0]} の管理番号:")
            self.entry.state(["!disabled"])
            self.entry.focus_set()
        else:
            self.serial_var.set(self.idle_text)
            self.number_var.set("")
        rest = len(self.pending) - 1
        self.queue_var.set(f"ほかに入力待ち {rest} 台: {', '.join(self.pending[1:4])}" if rest > 0 else "")

    def register(self):
        if not self.pending:
            return
        serial, text = self.pending[0], self.number_var.get().strip()
        try:
            normalize_number(text)
            sensor = self.app.ledger.register(text, serial)
        except SensorError as e:
            if "数字" in str(e) or not text:
                messagebox.showwarning("確認", str(e) if text else "管理番号を入力してください")
                return
            if not messagebox.askyesno("確認", f"{e}\n\n台帳を書き換えて、センサ {serial} を管理番号 {normalize_number(text)} にしますか？\n\n"
                                               f"{CHANGE_WARNING}", icon="warning", default="no"):
                return
            sensor = self.app.ledger.register(text, serial, replace=True)
        self.app.log(f"登録: 管理番号 {sensor.number} = センサ {serial}")
        self.idle_text = f"センサ {serial} を管理番号 {sensor.number} で登録しました"
        self.pending.pop(0)
        self.number_var.set("")
        self.refresh(highlight=serial)

    def skip(self):
        if self.pending:
            serial = self.pending.pop(0)
            self.idle_text = f"センサ {serial} はあとで登録します"
            self.number_var.set("")
            self._show_pending()

    def change_number(self):
        """選んだセンサの管理番号を変える (トレイに置かなくてもよい)。"""
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("番号を変更", "表で、番号を変えるセンサを選んでください。")
            return
        serial = sel[0]
        old = self.app.ledger.number_of(serial)
        text = simpledialog.askstring("番号を変更", f"センサ {serial} (今の管理番号 {old}) の新しい管理番号:", parent=self)
        if text is None:
            return
        try:
            new = normalize_number(text)
        except SensorError as e:
            messagebox.showwarning("確認", str(e) if text.strip() else "管理番号を入力してください")
            return
        if new == old:
            return
        other = self.app.ledger.serial_of(new)
        lost = f"管理番号 {new} は今、センサ {other} が使っています。センサ {other} は未登録に戻ります。\n\n" if other else ""
        if not messagebox.askyesno("確認", f"センサ {serial} の管理番号を {old} から {new} に変えますか？\n\n{lost}{CHANGE_WARNING}",
                                   icon="warning", default="no"):
            return
        self.app.ledger.register(new, serial, replace=True)
        self.app.log(f"番号を変更: センサ {serial} 管理番号 {old} → {new}" + (f" (センサ {other} は未登録に戻りました)" if other else ""))
        self.refresh(highlight=serial)

    def remove_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        serial = sel[0]
        number = self.app.ledger.number_of(serial)
        if messagebox.askyesno("確認", f"管理番号 {number} (センサ {serial}) の登録を削除しますか？"):
            self.app.ledger.remove(serial)
            self.app.log(f"登録を削除: 管理番号 {number} = センサ {serial}")
            self.refresh()


# ====================================================================== 測定開始

MEMORY_CHOICES = (
    (device.MEMORY_STOP_AT_45_DAYS, "45 日で計測を止める"),
    (device.MEMORY_OVERWRITE, "45 日を過ぎたら古い順に消して続ける"),
)


def extracted_before(serial: str, start: datetime) -> bool:
    """この計測 (シリアル番号と計測開始日時) を、このアプリで抽出して生データを残したことがあるか。"""
    folder = pipeline.raw_dir()
    return folder.exists() and any(folder.glob(f"{serial}_{start:%Y%m%d-%H%M%S}_*.csv"))


class StartHandler:
    """見張り役のスレッドから呼ばれ、置かれた活動量計に測定開始を書き込む。"""

    def __init__(self, ledger: SensorLedger, events):
        self.ledger, self.events = ledger, events
        self.memory_type = device.MEMORY_STOP_AT_45_DAYS
        self.force = False          # 抽出していないデータがあっても書き込む

    def should_extract(self, serial, tray_no):   # 使わない (writer があるので呼ばれない)
        return False, ""

    def failed(self, *args):
        pass

    def handle_meter(self, tray, serial: str, tray_no: int, show) -> tuple[str, str]:
        number = self.ledger.number_of(serial)
        who = f"管理番号 {number} (センサ {serial})" if number else f"センサ {serial} (未登録)"
        info = device.read_info(tray)
        if info.has_data and not self.force and not extracted_before(serial, info.start):
            self._end(tray)
            self.events.put(("start_row", (tray_no, number, serial, "止めた", f"{info.start:%m/%d %H:%M} からのデータが未抽出")))
            return "error", (f"{who}: {info.start:%m/%d %H:%M} からのデータ ({info.data_days} 日分) を、まだ抽出していません。"
                             "抽出してから置き直してください (消してよければ下のチェックを入れて置き直す)")
        if info.start is not None and not info.has_data and not self.force and \
                datetime.now() - info.start < timedelta(hours=1):
            self._end(tray)
            return "remove", f"{who}: {info.start:%H:%M} に測定を開始済みです。取り外してください"
        device.wait_for_safe_time(on_wait=lambda sec: show(f"{who}: 時刻の切り替わりを避けて {sec} 秒待っています…"))
        show(f"{who}: 測定開始を書き込んでいます…")
        started = device.start_measurement(tray, self.memory_type)
        memory = dict(MEMORY_CHOICES)[self.memory_type]
        self.events.put(("start_row", (tray_no, number, serial, "開始", f"{started:%m/%d %H:%M} 開始 / {memory}")))
        return "remove", f"{who}: {started:%H:%M} に測定を開始しました。取り外してください"

    @staticmethod
    def _end(tray):
        try:
            tray.transceive(device.CMD_END, retry=1)
        except device.DeviceError:
            pass


class StartTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.handler = StartHandler(app.ledger, app.events)
        wrap_to_width(ttk.Label(self, text="トレイに置くと測定を開始します。未抽出のデータがあるものは止めます")
                      ).pack(fill="x", padx=8, pady=(8, 4))
        self.trays = TrayPanel(self, on_reconnect=app.reconnect_trays)
        self.trays.pack(fill="x", padx=8, pady=4)

        box = ttk.LabelFrame(self, text="書き込む設定")
        box.pack(fill="x", padx=8, pady=6)
        row = ttk.Frame(box)
        row.pack(fill="x", padx=8, pady=(4, 0))
        ttk.Label(row, text="記録方式:").pack(side="left")
        saved = app.settings.get("start_memory_type", device.MEMORY_STOP_AT_45_DAYS)
        self.memory = tk.IntVar(value=saved if saved in dict(MEMORY_CHOICES) else device.MEMORY_STOP_AT_45_DAYS)
        for value, text in MEMORY_CHOICES:
            ttk.Radiobutton(row, text=text, value=value, variable=self.memory,
                            command=self._options_changed).pack(side="left", padx=6)
        wrap_to_width(ttk.Label(box, text="本体の表示: 時刻・歩数・METs / 時計: PC の時刻",
                                foreground="gray")).pack(fill="x", padx=8, pady=2)
        self.force = tk.BooleanVar(value=False)
        ttk.Checkbutton(box, text="抽出していないデータがあっても開始する (データは消えます)",
                        variable=self.force, command=self._options_changed).pack(anchor="w", padx=8, pady=(0, 6))

        lf = ttk.LabelFrame(self, text="この画面で処理した活動量計")
        lf.pack(fill="both", expand=True, padx=8, pady=(0, 4))
        cols = ("time", "tray", "number", "serial", "result", "detail")
        self.tree = ttk.Treeview(lf, columns=cols, show="headings", height=8, selectmode="browse")
        for c, text, w in zip(cols, ("時刻", "トレイ", "管理番号", "シリアル番号", "結果", "内容"),
                              (70, 60, 80, 110, 60, 300)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=w, anchor="w" if c == "detail" else "center", stretch=(c == "detail"))
        self.tree.tag_configure("stopped", foreground="#c2410c")
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        btns = ttk.Frame(self)
        btns.pack(side="bottom", fill="x", padx=8, pady=(0, 8), before=lf)   # 縦が足りないときは表が縮む
        self.count_var = tk.StringVar(value="開始した活動量計: 0 台")
        ttk.Label(btns, textvariable=self.count_var).pack(side="left")
        self.started = 0
        self._options_changed(save=False)

    def _options_changed(self, save=True):
        self.handler.memory_type = self.memory.get()
        self.handler.force = self.force.get()
        if save:
            self.app.settings["start_memory_type"] = self.memory.get()
            self.app.save_settings()

    def activate(self):
        self.app.dispatcher.target = self.handler

    def add_row(self, tray_no, number, serial, result, detail):
        item = self.tree.insert("", 0, values=(f"{datetime.now():%H:%M:%S}", tray_no, number or "未登録", serial,
                                               result, detail), tags=("stopped",) if result != "開始" else ())
        self.tree.see(item)
        if result == "開始":
            self.started += 1
            self.count_var.set(f"開始した活動量計: {self.started} 台")
        self.app.log(f"トレイ{tray_no}: {number or '未登録'} ({serial}) {result}: {detail}")
