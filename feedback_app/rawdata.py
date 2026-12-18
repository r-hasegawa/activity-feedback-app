"""活動量計の生データ(メモリの中身)の保存・読み込み・変換。

保存形式:
    1行目: シリアルNo,計測開始(yyyyMMdd-HHmmss),計測終了,データ収集日時
    2行目以降: 1日分(11008 バイト)を 16進数 22016 文字で 1行
ファイル名: [シリアルNo]_[計測開始]_[終了].csv
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

DAY_BYTES = 11008                 # 1日分のメモリ
LINE_LENGTH = DAY_BYTES * 2       # 16進文字列の長さ (22016)
SAMPLES_PER_DAY = 8640            # 10秒 × 8640 = 24時間
FILE_TIME_FORMAT = "%Y%m%d-%H%M%S"


class RawDataError(Exception):
    """生データの読み取りに失敗したとき。メッセージは画面にそのまま出す。"""


@dataclass
class RawFile:
    """保存した生データ(メモリの中身のまま)。"""
    serial: str
    start: datetime
    end: datetime
    collected: datetime
    days: list[bytes]  # 1日 11008 バイト
    warning: str = ""  # 抽出のときに気づいたこと (ファイルには残さない)

    @property
    def file_name(self) -> str:
        return f"{self.serial}_{self.start:{FILE_TIME_FORMAT}}_{self.end:{FILE_TIME_FORMAT}}.csv"

    def save(self, folder: Path) -> Path:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / self.file_name
        lines = [",".join([self.serial, f"{self.start:{FILE_TIME_FORMAT}}",
                           f"{self.end:{FILE_TIME_FORMAT}}", f"{self.collected:{FILE_TIME_FORMAT}}"])]
        lines += [day.hex().upper() for day in self.days]
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines), encoding="ascii")
        tmp.replace(path)
        return path

    @staticmethod
    def load(path) -> "RawFile":
        path = Path(path)
        try:
            text = path.read_text(encoding="ascii")
        except FileNotFoundError:
            raise RawDataError(f"ファイルが存在しません: {path.name}")
        except UnicodeDecodeError:
            raise RawDataError(f"活動量計の生データファイルではありません: {path.name}")
        lines = text.splitlines()
        if not lines:
            raise RawDataError("ファイルが空です")
        columns = [c.strip() for c in lines[0].split(",")]
        if len(columns) != 4:
            raise RawDataError("データ情報の形式が誤っています")
        try:
            serial = columns[0]
            start, end, collected = (datetime.strptime(c, FILE_TIME_FORMAT) for c in columns[1:])
        except ValueError:
            raise RawDataError("計測開始・終了時刻が読み取れません")
        days = []
        for i, line in enumerate(lines[1:]):
            if len(line) != LINE_LENGTH:
                break
            try:
                days.append(bytes.fromhex(line))
            except ValueError:
                raise RawDataError(f"{i + 1}日目のデータが壊れています")
        if not days:
            raise RawDataError("計測データが含まれていません")
        return RawFile(serial, start, end, collected, days)


@dataclass
class MeasuredData:
    """生データを時刻順の配列にしたもの。配列はすべて計測開始日の 0:00 起点。"""
    serial: str
    start: datetime
    end: datetime
    n_days: int
    steps: np.ndarray   # 1時間ごとの歩数 (24 × 日数) int
    mets: np.ndarray    # 10秒ごとの METs (8640 × 日数) float
    action: np.ndarray  # 10秒ごとの運動種別の生の値 0〜3 (8640 × 日数) int

    def day(self, i: int) -> date:
        return self.start.date() + timedelta(days=i)


def to_measured(raw: RawFile) -> MeasuredData:
    """メモリの中身を時刻順の配列に変換する。

    1日 11008 バイト = 先頭50バイト: 25時間分の歩数(2バイトずつ、リトルエンディアン)
                      以降 38バイト × 288: 5分ごと (METs 30バイト + 運動種別 2ビット×32 の 8バイト)
    メモリの1日目は計測開始時刻から始まるので、開始時刻の分だけずらして日付の 0:00 起点に並べる。
    """
    n_days = (raw.end.date() - raw.start.date()).days + 1
    if n_days <= 0:
        raise RawDataError("計測期間が不正です")
    start_tod = raw.start.hour * 3600 + raw.start.minute * 60 + raw.start.second
    offset_step = raw.start.hour
    offset_mets = start_tod // 10

    steps = np.zeros(24 * n_days, dtype=np.int64)
    mets = np.zeros(SAMPLES_PER_DAY * n_days, dtype=np.float64)
    action = np.zeros(SAMPLES_PER_DAY * n_days, dtype=np.int64)

    step25 = 0
    for d, mem in enumerate(raw.days[:n_days]):
        # 1時間ごとの歩数 (25個目は翌日の最初の1時間に足す)
        for h in range(24):
            pos = d * 24 + h + offset_step
            if pos >= n_days * 24:
                break
            v = mem[h * 2] | (mem[h * 2 + 1] << 8)
            steps[pos] = (v & 0x7FFF) if v != 0xFFFF else 0
            if h == 0:
                steps[d * 24 + offset_step] += step25
        v = mem[48] | (mem[49] << 8)
        step25 = (v & 0x7FFF) if v != 0xFFFF else 0

        # 5分ごとの METs と運動種別
        for i in range(288):
            base = d * SAMPLES_PER_DAY + i * 30 + offset_mets
            if base + 30 > mets.size:
                break
            block = mem[50 + i * 38: 50 + (i + 1) * 38]
            m = np.frombuffer(block[:30], dtype=np.uint8)
            a = np.frombuffer(block[30:38], dtype=np.uint8)
            a = np.stack([(a >> (2 * j)) & 0x03 for j in range(4)], axis=1).reshape(-1)[:30]
            no_data = m == 0xFF  # データなしは METs も運動種別も 0
            mets[base:base + 30] = np.where(no_data, 0.0, m / 10.0)
            action[base:base + 30] = np.where(no_data, 0, a)

    _clear_after_end(raw.start, raw.end, mets, action)
    return MeasuredData(raw.serial, raw.start, raw.end, n_days, steps, mets, action)


def _clear_after_end(start: datetime, end: datetime, mets: np.ndarray, action: np.ndarray) -> None:
    """計測終了時刻(抽出時に活動量計が記録していた位置)以降を 0 にする。

    終了時刻 = 開始日時 + N日 + 5分 × 位置(0〜287)。位置が 287 のときは区切らない。
    """
    minutes = int((end - start).total_seconds() // 60)
    if minutes < 0:
        return
    pos5min = (minutes % 1440) // 5
    if pos5min == 287:
        return
    t2 = end - timedelta(minutes=pos5min * 5)
    t2_seconds = (t2 - datetime.combine(start.date(), datetime.min.time())).total_seconds()
    cut = int(math.ceil(t2_seconds / 10)) + pos5min * 30
    mets[max(cut, 0):] = 0.0
    action[max(cut, 0):] = 0
