"""センサ台帳: センサに貼った管理番号 (シール) と、センサのシリアル番号の対応表。

アプリと同じフォルダの sensors.csv に保存する (どの名簿でも共通)。Excel で開けるよう UTF-8 (BOM 付き)。
    管理番号,シリアル番号,登録日,メモ
    1,24040145,2026/12/17,
管理番号は数字だけ。先頭の 0 は無視する (001 と 1 は同じ番号)。
"""
from __future__ import annotations

import csv
import io
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import paths

FILE_NAME = "sensors.csv"
HEADER = ["管理番号", "シリアル番号", "登録日", "メモ"]


class SensorError(Exception):
    """台帳の読み書き・登録の問題。メッセージは画面にそのまま出す。"""


def normalize_number(text) -> str:
    """管理番号を比べられる形にする ('001' → '1')。数字でなければ SensorError。"""
    s = str(text).strip()
    if s.endswith(".0"):  # Excel が数値として保存した場合
        s = s[:-2]
    if not s.isdigit():
        raise SensorError(f"管理番号「{text}」は数字ではありません")
    return str(int(s))


def read_csv_text(path: Path) -> str:
    """Excel の「CSV」(Shift_JIS) と「CSV UTF-8」のどちらでも読む。"""
    data = Path(path).read_bytes()
    for enc in ("utf-8-sig", "cp932"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SensorError(f"{Path(path).name} の文字コードが読めません。Excel で「CSV UTF-8」として保存し直してください。")


@dataclass
class Sensor:
    number: str
    serial: str
    registered: str = ""
    memo: str = ""


class SensorLedger:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.app_dir() / FILE_NAME
        self.sensors: dict[str, Sensor] = {}  # シリアル番号 → センサ
        self._lock = threading.Lock()
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        rows = list(csv.reader(io.StringIO(read_csv_text(self.path))))
        if not rows or [c.strip() for c in rows[0][:2]] != HEADER[:2]:
            raise SensorError(f"{self.path.name} の1行目が「{','.join(HEADER)}」ではありません")
        for i, row in enumerate(rows[1:], start=2):
            if not any(c.strip() for c in row):
                continue
            row = (row + ["", "", "", ""])[:4]
            try:
                number = normalize_number(row[0])
            except SensorError as e:
                raise SensorError(f"{self.path.name} の {i} 行目: {e}") from None
            serial = row[1].strip()
            self.sensors[serial] = Sensor(number, serial, row[2].strip(), row[3].strip())

    def save(self) -> None:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(HEADER)
        for s in sorted(self.sensors.values(), key=lambda s: int(s.number)):
            w.writerow([s.number, s.serial, s.registered, s.memo])
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(buf.getvalue().encode("utf-8-sig"))
        tmp.replace(self.path)

    # ---------------------------------------------------------------- 引く

    def number_of(self, serial: str) -> str | None:
        with self._lock:
            s = self.sensors.get(serial)
            return s.number if s else None

    def serial_of(self, number) -> str | None:
        n = normalize_number(number)
        with self._lock:
            return next((s.serial for s in self.sensors.values() if s.number == n), None)

    # ---------------------------------------------------------------- 登録

    def register(self, number, serial: str, replace: bool = False) -> Sensor:
        """管理番号とシリアル番号を結びつけて保存する。

        replace=False のとき、そのセンサが別の番号で登録済み、またはその番号が別のセンサに使われていれば
        SensorError (画面で確認してから replace=True で呼び直す)。replace=True なら古い対応を消す。
        """
        n = normalize_number(number)
        with self._lock:
            current = self.sensors.get(serial)
            other = next((s for s in self.sensors.values() if s.number == n and s.serial != serial), None)
            if not replace:
                if current and current.number != n:
                    raise SensorError(f"このセンサ ({serial}) は管理番号 {current.number} として登録済みです")
                if other:
                    raise SensorError(f"管理番号 {n} は別のセンサ ({other.serial}) に登録済みです")
            if other:
                del self.sensors[other.serial]
            sensor = Sensor(n, serial, f"{date.today():%Y/%m/%d}", current.memo if current else "")
            self.sensors[serial] = sensor
            self.save()
            return sensor

    def remove(self, serial: str) -> None:
        with self._lock:
            self.sensors.pop(serial, None)
            self.save()

    def all(self) -> list[Sensor]:
        with self._lock:
            return sorted(self.sensors.values(), key=lambda s: int(s.number))
