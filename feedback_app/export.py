"""計測データから CSV を作る。

  [ID].csv                    1日ごとのサマリ
  [ID]10SECMETS_YYYYMMDD.csv  10秒ごとの METs
  [ID]METS_YYYYMMDD.csv       1分ごとの METs (0補正に使う)
  [ID]STEP.csv                時間別 (0〜23時) の歩数
  [ID]CAL.csv                 時間別の活動カロリー (歩行/生活活動 × 高/中/低)
  [ID]EX.csv                  時間別のエクササイズ (歩行/生活活動 × 高/中)

文字コードは Shift_JIS、改行は CRLF。
"""
from __future__ import annotations

import math
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import numpy as np

from .rawdata import SAMPLES_PER_DAY, MeasuredData

ENCODING = "cp932"
NL = "\r\n"
WEEK_NAME = ["月", "火", "水", "木", "金", "土", "日"]
ACTION_NAME = ["計測なし", "生活活動", "歩行"]

# ヘッダは末尾にカンマあり (データ行には無い)
SUMMARY_HEADER = (
    "日付,曜日,無効フラグ,メモ,歩行カロリー合計(kcal),生活活動カロリー合計(kcal),カロリー合計(kcal),"
    "総カロリー合計(kcal),歩行エクササイズ合計(Ex),生活活動エクササイズ合計(Ex),エクササイズ合計(Ex),"
    "歩数合計(歩),歩行時間(分),活動時間１(分),活動時間２(分),活動時間３(分),活動時間４(分),活動時間５(分),"
    "活動時間６(分),活動時間７(分),活動時間８(分),装着時間(分),身長(cm),体重(kg),基礎代謝(kcal),活動量計シリアルID,"
)
METS_HEADER = "時刻,活動強度,運動種別"

_ZEN = str.maketrans("0123456789", "０１２３４５６７８９")


def _hours(fmt: str) -> list[str]:
    return [fmt.format(h=str(h).translate(_ZEN)) for h in range(24)]


# 時間別の CSV の見出し (歩数だけ末尾にカンマなし)
STEP_HEADER = "日付,無効フラグ," + ",".join(_hours("{h}時歩数(歩)"))
CAL_HEADER = "日付,無効フラグ," + "".join(
    f"{h}時{kind}カロリー[{band}](kcal)," for h in _hours("{h}") for kind in ("歩行", "生活活動") for band in "高中低")
EX_HEADER = "日付,無効フラグ," + "".join(
    f"{h}時{kind}エクササイズ[{band}](Ex)," for h in _hours("{h}") for kind in ("歩行", "生活活動") for band in "高中")


# ---------------------------------------------------------------- 丸め・書式

def calc_round(value: float) -> int:
    """四捨五入 (0 から遠い方へ)。"""
    return int(Decimal(repr(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def round3(value: float) -> float:
    """小数3桁で四捨五入 (0 から遠い方へ)。参照データと同じく、
    表示上の値ではなく実際の数 (0.5075 と見えても中身は 0.50749999…) を 1000 倍して丸める。"""
    scaled = value * 1000.0
    frac, whole = math.modf(scaled)
    if abs(frac) >= 0.5:
        whole += math.copysign(1.0, frac)
    return whole / 1000.0


def format3(value: float) -> str:
    """小数3桁まで、末尾の 0 は書かない (0.270 → "0.27")。"""
    d = Decimal(repr(value)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP).normalize()
    s = format(d, "f")
    return "0" if s in ("-0", "0") else s


def format_number(value: float) -> str:
    """整数なら小数点なし (2.0 → "2")。"""
    return str(int(value)) if value == math.floor(value) else repr(float(value))


def net_round1(value: float) -> float:
    """小数1桁に四捨五入 (10倍して端数を見る。0 から遠い方へ)。"""
    v = value * 10.0
    whole = math.trunc(v)
    if abs(v - whole) >= 0.5:
        whole += math.copysign(1.0, v)
    return whole / 10.0


# ---------------------------------------------------------------- 個人情報

BMR_UNDER20_BASE = [
    [48.7, 53.6, 56.2, 57.2, 56.5, 55.1, 52.9, 51.1, 49.3, 47.5, 46.2, 45.3, 44.5, 43.5, 42.6, 41.7, 41.0, 40.3, 39.6, 38.8],
    [48.4, 52.6, 55.1, 55.6, 54.0, 51.6, 49.5, 47.6, 46.2, 44.8, 44.1, 43.1, 42.2, 41.2, 39.8, 38.1, 36.9, 36.0, 35.6, 35.1],
]


def calc_age(birth: date, today: date) -> int:
    """満年齢 (負なら 0)。"""
    age = today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))
    return max(age, 0)


def calc_bmr(height: int, weight: int, age: int, gender: int) -> int:
    """基礎代謝 (gender 0: 男性, 1: 女性)。"""
    if age >= 20:
        value = (0.048 * weight + 0.0234 * height - 0.0138 * age - 0.5473 * (gender + 1) + 0.1238) * 239.0
    else:
        surface = weight ** 0.444 * height ** 0.663 * 0.008883  # CalcBodySurfaceArea
        value = BMR_UNDER20_BASE[gender][age] * surface * 24.0
    return calc_round(value)


# ---------------------------------------------------------------- 運動種別

def activity_kind(mets: np.ndarray, action: np.ndarray) -> np.ndarray:
    """10秒ごとの運動種別 0: 計測なし, 1: 生活活動, 2: 歩行。"""
    kind = np.zeros(mets.shape, dtype=np.int64)
    valid = mets > 0
    kind[valid & ((action == 1) | (action == 2))] = 1
    kind[valid & (action == 3)] = np.where(mets[valid & (action == 3)] >= 1.9, 2, 1)
    return kind


def _activity_calorie(mets: float, bmr: int) -> float:
    """10秒あたりの活動カロリー"""
    return mets * (bmr / 8640.0) * 1.1 - bmr / 8640.0


# ---------------------------------------------------------------- CSV の中身

def ten_sec_csv(data: MeasuredData, kind: np.ndarray, day: int, user_id: str) -> str:
    lines = [user_id, f"{data.day(day):%Y/%m/%d}", "", METS_HEADER]
    base = day * SAMPLES_PER_DAY
    for i in range(SAMPLES_PER_DAY):
        s = i * 10
        lines.append(f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d},"
                     f"{format_number(data.mets[base + i])},{ACTION_NAME[kind[base + i]]}")
    return NL.join(lines) + NL


def one_min_csv(data: MeasuredData, day: int, user_id: str) -> str:
    """10秒値を 6個(1分)ずつまとめる。

    計測なしが半分を超えれば 0・計測なし。そうでなければ 平均(最低1.0)、
    運動種別は 歩行らしい区間(種別3で1.9METs以上)が最多なら歩行、それ以外は生活活動。
    """
    lines = [user_id, f"{data.day(day):%Y/%m/%d}", "", METS_HEADER]
    base = day * SAMPLES_PER_DAY
    for minute in range(1440):
        total = 0.0
        none = life = low = walk = 0
        for k in range(6):
            m = float(data.mets[base + minute * 6 + k])
            a = int(data.action[base + minute * 6 + k])
            total += m
            if a == 1:
                life += 1
            elif a == 2:
                low += 1
            elif a == 3:
                if m < 1.9:
                    low += 1
                else:
                    walk += 1
            else:
                none += 1
        if none <= low + walk + life:
            kind = (1 if walk < life else 2) if low < walk else 1
            value = max(total / 6.0, 1.0)
        else:
            kind, value = 0, 0.0
        lines.append(f"{minute // 60:02d}:{minute % 60:02d}:00,{format_number(net_round1(value))},{ACTION_NAME[kind]}")
    return NL.join(lines) + NL


def hourly(data: MeasuredData, kind: np.ndarray, day: int, bmr: int):
    """1日分を時間帯ごとに集計する。

    返り値: (歩行カロリー[24][高中低], 生活活動カロリー[24][高中低], 歩行Ex[24][高中], 生活活動Ex[24][高中],
            強度ごとの秒数[0..8], 歩行の秒数)
    強度は 高: 6METs以上 / 中: 3以上 / 低: それ未満。エクササイズは 3METs 以上だけ数える。
    """
    walk_cal = np.zeros((24, 3)); actv_cal = np.zeros((24, 3))
    walk_ex = np.zeros((24, 2)); actv_ex = np.zeros((24, 2))
    rank_sec = [0] * 9
    walk_sec = 0
    for hour in range(24):
        for k in range(360):
            idx = day * SAMPLES_PER_DAY + hour * 360 + k
            mets = float(data.mets[idx])
            if mets <= 0.0:
                continue
            rank = min(int(math.floor(mets)), 8)
            cal = _activity_calorie(mets, bmr)
            ex = 0.0 if rank < 3 else mets / 360.0
            rank_sec[rank] += 10
            cal_band = 0 if rank >= 6 else (1 if rank >= 3 else 2)
            ex_band = 0 if rank >= 6 else 1
            if kind[idx] == 1:
                actv_cal[hour][cal_band] += cal
                actv_ex[hour][ex_band] += ex
            elif kind[idx] == 2:
                walk_cal[hour][cal_band] += cal
                walk_ex[hour][ex_band] += ex
                walk_sec += 10
    return walk_cal, actv_cal, walk_ex, actv_ex, rank_sec, walk_sec


def summary_line(data: MeasuredData, kind: np.ndarray, day: int, height: int, weight: int, bmr: int) -> str:
    """サマリ1日分。

    カロリーは 時間帯 × 強度(高:6METs以上/中:3以上/低) ごとに四捨五入してから合計、
    エクササイズは 時間帯 × 強度(高/中) ごとに小数3桁で四捨五入してから合計する。
    """
    walk_cal, actv_cal, walk_ex, actv_ex, rank_sec, walk_sec = hourly(data, kind, day, bmr)
    walk_cal_sum = float(sum(calc_round(float(v)) for v in walk_cal.flat))
    actv_cal_sum = float(sum(calc_round(float(v)) for v in actv_cal.flat))
    walk_ex_sum = sum(round3(float(v)) for v in walk_ex.flat)
    actv_ex_sum = sum(round3(float(v)) for v in actv_ex.flat)
    cal_sum = walk_cal_sum + actv_cal_sum
    all_cal_sum = cal_sum + bmr + bmr / 6.0
    step_sum = int(data.steps[day * 24:(day + 1) * 24].sum())

    d = data.day(day)
    fields = [f"{d:%Y/%m/%d}", WEEK_NAME[d.weekday()], "", "",
              calc_round(walk_cal_sum), calc_round(actv_cal_sum), calc_round(cal_sum), calc_round(all_cal_sum),
              format3(walk_ex_sum), format3(actv_ex_sum), format3(walk_ex_sum + actv_ex_sum),
              step_sum, calc_round(walk_sec / 60.0)]
    wear = 0
    for rank in range(1, 9):
        minutes = calc_round(rank_sec[rank] / 60.0)
        wear += minutes
        fields.append(minutes)
    fields += [wear, height, weight, bmr, data.serial]
    return ",".join(str(f) for f in fields)


def hourly_lines(data: MeasuredData, kind: np.ndarray, day: int, bmr: int) -> tuple[str, str, str]:
    """時間別の 歩数・カロリー・エクササイズ の1日分 (値ごとに末尾にカンマ)。"""
    walk_cal, actv_cal, walk_ex, actv_ex, _, _ = hourly(data, kind, day, bmr)
    head = f"{data.day(day):%Y/%m/%d},,"
    steps = "".join(f"{int(v)}," for v in data.steps[day * 24:(day + 1) * 24])
    cal = "".join(
        "".join(f"{calc_round(float(arr[h][b]))}," for arr in (walk_cal, actv_cal) for b in range(3)) for h in range(24))
    ex = "".join(
        "".join(f"{format3(round3(float(arr[h][b])))}," for arr in (walk_ex, actv_ex) for b in range(2)) for h in range(24))
    return head + steps, head + cal, head + ex


def write_csv_folder(data: MeasuredData, folder: Path, user_id: str, height: int, weight: int, bmr: int) -> Path:
    """サマリ・10秒METs・1分METs・時間別 (歩数・カロリー・エクササイズ) の CSV を folder に書く。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    kind = activity_kind(data.mets, data.action)

    def write(name, text):
        with open(folder / name, "w", encoding=ENCODING, newline="") as f:
            f.write(text)

    summary = [user_id, "", SUMMARY_HEADER]
    step_rows, cal_rows, ex_rows = [user_id, "", STEP_HEADER], [user_id, "", CAL_HEADER], [user_id, "", EX_HEADER]
    for day in range(data.n_days):
        stamp = f"{data.day(day):%Y%m%d}"
        write(f"{user_id}10SECMETS_{stamp}.csv", ten_sec_csv(data, kind, day, user_id))
        write(f"{user_id}METS_{stamp}.csv", one_min_csv(data, day, user_id))
        summary.append(summary_line(data, kind, day, height, weight, bmr))
        step, cal, ex = hourly_lines(data, kind, day, bmr)
        step_rows.append(step); cal_rows.append(cal); ex_rows.append(ex)
    write(f"{user_id}.csv", NL.join(summary) + NL)
    write(f"{user_id}STEP.csv", NL.join(step_rows) + NL)
    write(f"{user_id}CAL.csv", NL.join(cal_rows) + NL)
    write(f"{user_id}EX.csv", NL.join(ex_rows) + NL)
    return folder
