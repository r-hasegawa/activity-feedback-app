"""まとめて作成: 名簿の全員分を、トレイに置かれた順に抽出して PDF を作る。

置かれたセンサ → シリアル番号 → センサ台帳で管理番号 → 名簿の人、とたどる。
台帳に無いセンサや、名簿に無い管理番号のセンサも抽出だけは先に行い、「未割り当て」として残す
(画面で管理番号を入れると、その人の PDF を作る)。

出力先: output/まとめて作成/[名簿のファイル名]/
    PDF/[管理番号]_[氏名].pdf         全員分の PDF (印刷用にまとめたもの)
    [管理番号]_[氏名]/                一人ずつの CSV・集計・PDF
    進行状況.json                     途中で閉じても続きから再開するための記録
生データは 1人分のときと同じく output/rawData/ にも残す。

作業は名簿のファイル名で見分ける。同じ名前で中身の違う名簿を開いたときに、別人の記録を
引き継がないよう、記録には氏名と生年月日も残して名簿と照らし合わせる (mismatches)。
"""
from __future__ import annotations

import json
import logging
import queue
import shutil
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Callable

from . import paths, pipeline
from .rawdata import RawFile
from .report.template import Template
from .roster import Entry, load_roster
from .sensors import SensorLedger, normalize_number

log = logging.getLogger(__name__)

# 状態
PENDING = "まだ"
READING = "抽出中"
MAKING = "PDF 作成中"
DONE = "完了"
NO_DATA = "完了 (データなし)"
ERROR = "要対応"
FINISHED = (DONE, NO_DATA)
STATE_FILE = "進行状況.json"
PDF_FAILED = "PDF を作れませんでした"   # この言葉で始まる「要対応」は、抽出済みで PDF だけ作り直せばよい
SAVED_KEYS = ("name", "birth", "status", "serial", "message", "raw_file", "pdf", "note")


def _saved_path(path: str) -> str:
    """進行状況に書く場所: output フォルダの中なら、そこからの相対パス (フォルダごと別の PC に移しても使える)。"""
    if not path:
        return ""
    try:
        return Path(path).relative_to(paths.output_dir()).as_posix()
    except ValueError:
        return path


def _loaded_path(text: str, fallback: Path) -> str:
    """進行状況に書かれた場所を、今の output フォルダで引き直す。

    相対パスは今の output フォルダから。絶対パス (前の版の記録) は、そこに無ければ (別の PC や
    別の場所に移したとき) fallback のフォルダで同じファイル名を探す。見つからなければそのまま返す。
    """
    if not text:
        return ""
    win, posix = PureWindowsPath(text), PurePosixPath(text)
    if not (win.drive or posix.is_absolute()):
        return str(paths.output_dir() / posix)
    if Path(text).exists():
        return text
    moved = fallback / (win.name if "\\" in text else posix.name)
    return str(moved) if moved.exists() else text


class AlreadyDone(Exception):
    """完了した人の管理番号を、別のセンサに割り当てようとした。"""


class Busy(Exception):
    """その人は抽出中か PDF 作成中なので、今は割り当てられない。"""


@dataclass
class Row:
    number: str
    name: str
    birth: str = ""        # YYYY/MM/DD
    status: str = PENDING
    serial: str = ""
    message: str = ""
    progress: float = 0.0
    raw_file: str = ""
    pdf: str = ""
    tray: int = 0
    redo: bool = False
    note: str = ""         # 抽出のときに気づいたこと (記録の一部が活動量計に残っていなかったなど)


@dataclass
class Unassigned:
    """名簿の人に結びつかなかった抽出済みのセンサ。"""
    serial: str
    raw_file: str = ""
    number: str = ""      # 台帳にはあるが名簿に無い管理番号
    status: str = READING
    message: str = ""
    progress: float = 0.0
    note: str = ""
    tray: int = 0


@dataclass
class Mismatch:
    """記録と今の名簿で、同じ管理番号の人が違う。"""
    number: str
    saved_name: str
    saved_birth: str
    name: str
    birth: str


def _same_name(a: str, b: str) -> bool:
    return "".join(a.split()) == "".join(b.split())   # 空白 (全角も) の違いは同じ人とみなす


@dataclass
class BatchSession:
    roster_path: Path
    template: Template
    correction: bool
    ledger: SensorLedger
    on_change: Callable[[], None] = lambda: None
    use_id: bool = False                      # レポートに氏名の代わりに ID を印字する
    # PDF ができるたびに呼ぶ (管理番号, PDF, 新しく抽出した分か)。作り直しのときは新しくない (自動で印刷しない)
    on_pdf: Callable[[str, Path, bool], None] = lambda number, pdf, fresh: None
    entries: dict[str, Entry] = field(default_factory=dict)
    rows: dict[str, Row] = field(default_factory=dict)
    unassigned: dict[str, Unassigned] = field(default_factory=dict)

    def __post_init__(self):
        self.roster_path = Path(self.roster_path)
        self.lock = threading.RLock()
        self.folder = paths.output_dir() / "まとめて作成" / pipeline._safe(self.roster_path.stem)
        self.folder.mkdir(parents=True, exist_ok=True)
        entries = load_roster(self.roster_path)
        width = max(3, max(len(e.number) for e in entries))
        self.width = width
        self.entries = {e.number: e for e in entries}
        self.rows = {e.number: Row(e.number, e.person.name, e.person.birth.strftime("%Y/%m/%d")) for e in entries}
        self.mismatches: list[Mismatch] = []
        self._jobs: queue.Queue = queue.Queue()
        self._load_state()
        self._worker = threading.Thread(target=self._pdf_loop, name="pdf", daemon=True)
        if not self.mismatches:   # 違う人がいるときは、どうするか決まるまで何も書き込まない
            self._worker.start()

    # ---------------------------------------------------------------- 記録

    def _load_state(self):
        path = self.folder / STATE_FILE
        if not path.exists():
            return
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.warning("進行状況を読めません: %s", e)
            return
        for number, saved in state.get("rows", {}).items():
            row = self.rows.get(number)
            if not row:
                continue  # 名簿から消えた人
            # 氏名・生年月日の無い記録 (照らし合わせを入れる前のもの) は確かめようがないので引き継ぐ
            saved_name, saved_birth = saved.get("name"), saved.get("birth")
            if (saved_name is not None and not _same_name(saved_name, row.name)) or \
                    (saved_birth is not None and saved_birth != row.birth):
                self.mismatches.append(Mismatch(number, saved_name or "", saved_birth or "", row.name, row.birth))
                continue  # 別の人の記録は引き継がない
            for k in ("status", "serial", "message", "raw_file", "pdf", "note"):
                setattr(row, k, saved.get(k, getattr(row, k)))
            row.raw_file = _loaded_path(row.raw_file, pipeline.raw_dir())
            row.pdf = _loaded_path(row.pdf, self.folder / "PDF")
            if row.status == READING:                     # 抽出の途中で閉じた
                row.status, row.message = PENDING, "前回、抽出の途中で終了しました。もう一度置いてください。"
            elif row.status == MAKING and row.raw_file:   # PDF の途中で閉じた
                self._jobs.put((number, False))
        for serial, saved in state.get("unassigned", {}).items():
            if saved.get("raw_file"):
                u = Unassigned(serial, _loaded_path(saved["raw_file"], pipeline.raw_dir()), saved.get("number", ""), saved.get("status", ""), saved.get("message", ""),
                               note=saved.get("note", ""))
                self.unassigned[serial] = u
        self._rematch_unassigned()

    def _save_state(self):
        rows = {}
        for n, r in self.rows.items():
            if r.status != PENDING or r.message:
                rows[n] = {k: v for k, v in asdict(r).items() if k in SAVED_KEYS}
                rows[n]["raw_file"], rows[n]["pdf"] = _saved_path(r.raw_file), _saved_path(r.pdf)
        unassigned = {s: {**asdict(u), "raw_file": _saved_path(u.raw_file)}
                      for s, u in self.unassigned.items() if u.raw_file}
        # 場所はどれも output フォルダからの相対パス。名簿はファイル名だけ (記録用で、読むときは使わない)
        state = {"roster": self.roster_path.name, "rows": rows, "unassigned": unassigned}
        tmp = self.folder / (STATE_FILE + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.folder / STATE_FILE)

    def _changed(self):
        self._save_state()
        self.on_change()

    def discard_mismatches(self) -> int:
        """違う人の記録を消して、その人たちを「まだ」から始める (生データ・PDF のファイルは消さない)。"""
        with self.lock:
            n = len(self.mismatches)
            for m in self.mismatches:
                log.info("前回の記録を消しました: 管理番号 %s %s (%s) → %s (%s)",
                         m.number, m.saved_name, m.saved_birth, m.name, m.birth)
            self.mismatches = []
            self._changed()
        if not self._worker.is_alive():
            self._worker.start()
        return n

    # ---------------------------------------------------------------- 数え上げ

    def counts(self) -> dict[str, int]:
        with self.lock:
            c = {"total": len(self.rows), "done": 0, "error": 0, "reading": 0, "unassigned": len(self.unassigned)}
            for r in self.rows.values():
                if r.status in FINISHED:
                    c["done"] += 1
                elif r.status == ERROR:
                    c["error"] += 1
                elif r.status in (READING, MAKING):
                    c["reading"] += 1
            return c

    def label(self, number: str) -> str:
        return f"{number.zfill(self.width)} {self.rows[number].name}"

    # ---------------------------------------------------------------- トレイの見張り役から呼ばれる

    def should_extract(self, serial: str, tray_no: int) -> tuple[bool, str]:
        with self.lock:
            number = self.ledger.number_of(serial)
            row = self.rows.get(number) if number else None
            if row:
                if row.status == READING and row.tray != tray_no:
                    return False, f"{self.label(number)} さんは別のトレイで抽出中です"
                if (row.status in FINISHED or row.status == MAKING) and not row.redo:
                    return False, f"{self.label(number)} さんは抽出済みです。取り外してください (やり直すときは表で「再抽出」)"
                row.status, row.serial, row.tray, row.redo = READING, serial, tray_no, False
                row.message, row.progress = f"トレイ{tray_no}", 0.0
            else:
                u = self.unassigned.get(serial)
                if u and u.raw_file:
                    return False, f"センサ {serial} は抽出済みです (未割り当て)。取り外してください"
                self.unassigned[serial] = Unassigned(serial, number=number or "", tray=tray_no,
                                                     message=f"トレイ{tray_no}")
            self._changed()
            return True, ""

    def progress(self, serial: str, value: float):
        """抽出の進み具合 (画面の表示用。記録はしない)。"""
        with self.lock:
            for r in self.rows.values():
                if r.serial == serial and r.status == READING:
                    r.progress = value
            if serial in self.unassigned:
                self.unassigned[serial].progress = value

    def extracted(self, raw: RawFile, tray_no: int) -> str:
        raw_file = raw.save(pipeline.raw_dir())
        with self.lock:
            row = self._row_for_serial(raw.serial)
            if row:
                row.raw_file, row.status, row.message, row.progress = str(raw_file), MAKING, raw.warning, 1.0
                row.note = raw.warning
                self._jobs.put((row.number, True))
                msg = f"{self.label(row.number)} さん 抽出完了。取り外してください"
                if raw.warning:
                    msg += " (最新の記録の一部が欠けています。一覧を確認してください)"
            else:
                u = self.unassigned[raw.serial]
                u.raw_file, u.progress, u.note = str(raw_file), 1.0, raw.warning
                if u.number:
                    u.status, u.message = ERROR, f"管理番号 {u.number} は名簿にありません"
                else:
                    u.status, u.message = ERROR, "未登録のセンサです。管理番号を入力してください"
                if raw.warning:
                    u.message += "。" + raw.warning
                msg = f"センサ {raw.serial} 抽出完了 ({u.message})。取り外してください"
            self._changed()
            return msg

    def failed(self, serial: str, tray_no: int, message: str):
        with self.lock:
            row = self._row_for_serial(serial)
            if row and row.status == READING:
                row.status, row.message, row.progress = ERROR, message, 0.0
            elif serial in self.unassigned and not self.unassigned[serial].raw_file:
                del self.unassigned[serial]
            self._changed()

    def _row_for_serial(self, serial: str) -> Row | None:
        number = self.ledger.number_of(serial)
        return self.rows.get(number) if number else None

    # ---------------------------------------------------------------- 画面の操作

    def assign(self, serial: str, number: str, replace: bool = False, overwrite: bool = False) -> str:
        """未割り当てのセンサに管理番号を付ける (台帳にも登録する)。

        SensorError (台帳とぶつかる)・AlreadyDone (その人は完了済み)・Busy (抽出中) は呼び出し側で確認し、
        よければ replace / overwrite を付けて呼び直す。
        """
        with self.lock:
            row = self.rows.get(normalize_number(number))
            if row and row.status in (READING, MAKING):
                raise Busy(f"{self.label(row.number)} さんは{row.status}です。終わってから入力してください。")
            if row and row.status in FINISHED and not overwrite:
                raise AlreadyDone(f"管理番号 {self.label(row.number)} さんは完了しています。"
                                  f"このセンサ ({serial}) のデータで作り直しますか？")
            sensor = self.ledger.register(number, serial, replace=replace)
            if row and row.status in FINISHED:
                row.redo = True
            self._rematch_unassigned()
            self._changed()
            if sensor.number in self.rows:
                return f"センサ {serial} を管理番号 {sensor.number} ({self.rows[sensor.number].name} さん) に割り当てました"
            return f"センサ {serial} を管理番号 {sensor.number} として登録しました (この番号は名簿にありません)"

    def _rematch_unassigned(self):
        for serial, u in list(self.unassigned.items()):
            if not u.raw_file:
                continue
            number = self.ledger.number_of(serial)
            row = self.rows.get(number) if number else None
            if row and (row.status not in FINISHED or row.redo):
                row.serial, row.raw_file, row.status, row.message, row.redo = serial, u.raw_file, MAKING, u.note, False
                row.note = u.note
                del self.unassigned[serial]
                self._jobs.put((row.number, True))
            elif number and not row:
                u.number, u.message = number, f"管理番号 {number} は名簿にありません"
            elif row:
                u.number, u.message = number, f"{self.label(number)} さんは完了済みです。このセンサで作り直すときは管理番号を入れ直してください"

    def redo(self, number: str):
        """抽出済みの人を、もう一度抽出できるようにする。"""
        with self.lock:
            row = self.rows[number]
            row.redo = True
            row.status, row.message = PENDING, "再抽出: センサを置いてください"
            self._changed()

    def remake_pdfs(self, template: Template, correction: bool, use_id: bool | None = None) -> int:
        """テンプレートを変えたときなどに、抽出済みの人の PDF を作り直す (PDF だけ失敗していた人も)。"""
        with self.lock:
            self.template, self.correction = template, correction
            if use_id is not None:
                self.use_id = use_id
            n = 0
            for row in self.rows.values():
                pdf_failed = row.status == ERROR and row.message.startswith(PDF_FAILED)
                if (row.status in FINISHED or pdf_failed) and row.raw_file:
                    row.status, row.message = MAKING, ""
                    self._jobs.put((row.number, False))
                    n += 1
            self._changed()
            return n

    def set_options(self, template: Template, correction: bool, use_id: bool | None = None):
        with self.lock:
            self.template, self.correction = template, correction
            if use_id is not None:
                self.use_id = use_id

    def missing_ids(self) -> list[str]:
        """名簿で ID が空の人 (管理番号)。"""
        return [n for n, e in self.entries.items() if not e.person.subject_id.strip()]

    def close(self):
        self._jobs.put(None)

    # ---------------------------------------------------------------- PDF 作成 (1本のスレッドで順番に)

    def _pdf_loop(self):
        while True:
            job = self._jobs.get()
            if job is None:
                return
            number, fresh = job
            with self.lock:
                row = self.rows[number]
                entry = self.entries[number]
                raw_file, template, correction, use_id = row.raw_file, self.template, self.correction, self.use_id
            made = None
            try:
                if use_id and not entry.person.subject_id.strip():
                    raise ValueError("ID が空です。名簿に ID を入れて開き直し、「全員の PDF を作り直す」を押してください")
                raw = RawFile.load(Path(raw_file))
                out = self.folder / f"{number.zfill(self.width)}_{pipeline._safe(entry.person.name)}"
                result = {}
                pdf = pipeline.make_feedback(raw, entry.person, template, correction, out, result, use_id=use_id)
                pdf_dir = self.folder / "PDF"
                pdf_dir.mkdir(exist_ok=True)
                copy = pdf_dir / f"{out.name}.pdf"
                shutil.copyfile(pdf, copy)
                with self.lock:
                    row.pdf = str(copy)
                    row.status = DONE if result.get("has_data") else NO_DATA
                    base = "" if result.get("has_data") else "装着400分以上の日がないため、データなしのページを作りました"
                    row.message = "。".join(m for m in (base, row.note) if m)
                log.info("PDF 作成: %s", copy)
                made = copy
            except Exception as e:
                log.exception("PDF 作成失敗: %s", number)
                with self.lock:
                    row.status, row.message = ERROR, f"{PDF_FAILED}: {e}"
            with self.lock:
                self._changed()
            if made:
                self.on_pdf(number, made, fresh)
