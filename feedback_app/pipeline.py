"""抽出した生データ → CSV → フィードバック PDF の一連の処理 (1人分)。

出力先: output/
  rawData/[シリアル]_[開始]_[終了].csv      抽出した生データ (控えとして全部残す)
  [氏名]_[開始日]/
      csv/                                 サマリ・10秒METs・1分METs の CSV
      [ID]_summary.csv                     日ごとの集計
      [氏名].pdf                           フィードバックレポート
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from . import paths
from .export import calc_age, calc_bmr, write_csv_folder
from .rawdata import RawFile, to_measured
from .report.daily_summary import CORRECTED_PREFIX, STAT_COLUMNS, build_daily_summary
from .report.feedback_data import build_feedback_data
from .report.template import Template, render_pdf


@dataclass
class Person:
    name: str
    birth: date
    gender: int  # 0: 男性, 1: 女性
    height: int  # cm
    weight: int  # kg
    subject_id: str = ""  # CSV のファイル名に使う。空ならシリアル番号


def raw_dir() -> Path:
    return paths.output_dir() / "rawData"


def _safe(name: str) -> str:
    """ファイル名に使えない文字を置き換える。"""
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_") or "noname"


def report_name(person: Person, use_id: bool) -> str:
    """レポートに印字する名前。use_id なら氏名の代わりに ID (空ならエラー)。"""
    if not use_id:
        return person.name
    if not person.subject_id.strip():
        raise ValueError("ID が空です (レポートの名前を「ID」にしているので、ID が必要です)")
    return person.subject_id.strip()


def make_feedback(raw: RawFile, person: Person, template: Template, correction: bool = True,
                  output_dir: Path | None = None, result: dict | None = None, use_id: bool = False) -> Path:
    """生データからフィードバック PDF を作り、PDF のパスを返す。

    result を渡すと、有効なデータがあったか (has_data) を入れて返す。
    use_id なら、レポートには氏名の代わりに ID を印字する (ファイル名は氏名のまま)。
    """
    shown = report_name(person, use_id)   # 先に確かめて、CSV だけできて終わることが無いように
    measured = to_measured(raw)
    out = Path(output_dir) if output_dir else paths.output_dir() / f"{_safe(person.name)}_{raw.start:%Y%m%d}"
    csv_dir = out / "csv"
    user_id = _safe(person.subject_id) if person.subject_id else raw.serial

    # 基礎代謝は抽出時点の年齢、レポートの推奨値はデータ初日時点の年齢
    bmr = calc_bmr(person.height, person.weight, calc_age(person.birth, raw.collected.date()), person.gender)
    write_csv_folder(measured, csv_dir, user_id, person.height, person.weight, bmr)

    summary_df = build_daily_summary(str(csv_dir), correction)
    if summary_df is None:
        raise ValueError("10秒METsのCSVファイルが作れませんでした")
    summary_df.to_csv(out / f"{user_id}_summary.csv", index=False, encoding="cp932")

    if correction:
        # 補正後の値を補正前の列名に置き換えてグラフに使う
        summary_df = summary_df.drop(columns=STAT_COLUMNS)
        summary_df.columns = summary_df.columns.str.replace(CORRECTED_PREFIX, "", regex=False)

    pdf = out / f"{_safe(person.name)}.pdf"
    age = calc_age(person.birth, pd.to_datetime(summary_df["日付"]).min().date())
    data = build_feedback_data(summary_df, shown, age)
    render_pdf(template, data, pdf, paths.default_font())
    if result is not None:
        result["has_data"] = data.has_data
    return pdf
