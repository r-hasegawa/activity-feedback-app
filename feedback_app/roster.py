"""名簿 (CSV) の読み込み。

1行目 (列の名前):  管理番号,氏名,ID,生年月日,性別,身長,体重
  管理番号  センサに貼ったシールの番号 (数字。001 と 1 は同じ)
  ID       CSV のファイル名に使う (空でもよい)
  生年月日  YYYY/MM/DD (Excel が 1960/4/1 に変えたものも読む)
  性別     男性 / 女性
  身長・体重 cm・kg (小数は四捨五入)
Excel の「CSV」(Shift_JIS) と「CSV UTF-8」のどちらでも読める。
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .export import ENCODING, calc_round
from .pipeline import Person
from .sensors import SensorError, normalize_number, read_csv_text

COLUMNS = ["管理番号", "氏名", "ID", "生年月日", "性別", "身長", "体重"]
GENDERS = {"男性": 0, "女性": 1}


class RosterError(Exception):
    """名簿の誤り。メッセージは画面にそのまま出す。"""


@dataclass
class Entry:
    number: str   # 管理番号 (先頭の 0 を除いた形)
    person: Person
    line: int     # CSV の行番号


def _parse_date(text: str) -> date:
    m = re.fullmatch(r"(\d{4})/(\d{1,2})/(\d{1,2})", text.strip())
    if not m:
        raise ValueError
    d = date(int(m[1]), int(m[2]), int(m[3]))
    if not date(1900, 1, 1) <= d <= date.today():
        raise ValueError
    return d


def _parse_int(text: str, lo: int, hi: int) -> int:
    v = int(calc_round(float(text.strip())))
    if not lo <= v <= hi:
        raise ValueError
    return v


def load_roster(path) -> list[Entry]:
    """名簿を読む。誤りがあれば、全部の誤りを並べた RosterError。"""
    path = Path(path)
    try:
        text = read_csv_text(path)
    except SensorError as e:
        raise RosterError(str(e)) from None
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise RosterError("名簿が空です")
    header = [c.strip() for c in rows[0]]
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        raise RosterError(f"1行目に {'・'.join(missing)} の列がありません。\n1行目は「{','.join(COLUMNS)}」にしてください。")
    col = {c: header.index(c) for c in COLUMNS}

    entries, problems, seen = [], [], {}
    for line, row in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in row):
            continue
        row = row + [""] * (len(header) - len(row))
        get = lambda c: row[col[c]].strip()  # noqa: E731
        p = []
        number = None
        try:
            number = normalize_number(get("管理番号"))
            if number in seen:
                p.append(f"管理番号 {number} が {seen[number]} 行目と重複しています")
            else:
                seen[number] = line
        except SensorError:
            p.append(f"管理番号「{get('管理番号')}」は数字ではありません")
        name = get("氏名")
        if not name:
            p.append("氏名が空です")
        birth = None
        try:
            birth = _parse_date(get("生年月日"))
        except ValueError:
            p.append(f"生年月日「{get('生年月日')}」は YYYY/MM/DD の形ではありません")
        gender = GENDERS.get(get("性別"))
        if gender is None:
            p.append(f"性別「{get('性別')}」は 男性 か 女性 にしてください")
        height = weight = None
        try:
            height = _parse_int(get("身長"), 50, 250)
        except ValueError:
            p.append(f"身長「{get('身長')}」は 50〜250 の数値にしてください (cm)")
        try:
            weight = _parse_int(get("体重"), 10, 250)
        except ValueError:
            p.append(f"体重「{get('体重')}」は 10〜250 の数値にしてください (kg)")
        if p:
            problems += [f"{line} 行目: {x}" for x in p]
            continue
        entries.append(Entry(number, Person(name, birth, gender, height, weight, get("ID")), line))

    if problems:
        shown = problems[:30] + ([f"…ほか {len(problems) - 30} 件"] if len(problems) > 30 else [])
        raise RosterError(f"名簿 {path.name} に誤りがあります:\n" + "\n".join(shown))
    if not entries:
        raise RosterError("名簿に人が1人もいません")
    return entries


def write_blank(path) -> None:
    """空の名簿 (1行目と記入例) を Shift_JIS (Excel の「CSV」と同じ) で書く。"""
    sample = ["1", "山田 太郎", "A001", "1960/04/01", "男性", "165", "60"]
    Path(path).write_bytes(("\r\n".join([",".join(COLUMNS), ",".join(sample)]) + "\r\n").encode(ENCODING))
