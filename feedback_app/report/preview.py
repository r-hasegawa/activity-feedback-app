"""テンプレートの PDF 試作: 架空のデータで、表示が変わるすべての場合の PDF を作る。"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from .feedback_data import MEAN_ROW_DATE, FeedbackData
from .template import Template, layout_warnings, render_pdf


def _week(ex_scale: float, steps: int, days: int = 7, converted: tuple = ()) -> pd.DataFrame:
    dates = pd.date_range("2026-06-06", periods=days, freq="D")
    walk = [1.5, 2.2, 0.9, 1.1, 1.8, 2.4, 1.2]
    life = [2.0, 1.4, 1.1, 0.8, 1.6, 2.2, 1.0]
    rows = []
    for i, d in enumerate(dates):
        rows.append({"日付": d, "装着時間(秒)": 40000, "歩数合計(歩)": int(steps * (0.8 + 0.06 * i)),
                     "歩行Ex": walk[i] * ex_scale, "生活活動Ex": life[i] * ex_scale,
                     "合計Ex": (walk[i] + life[i]) * ex_scale,
                     "MPA(秒)": int(1500 * ex_scale + 120 * i), "VPA(秒)": int(120 * ex_scale * (i % 3)),
                     "換算": 1 if i in converted else 0})
    df = pd.DataFrame(rows)
    if days < 7:  # 足りない日は推測値 (平均) で埋める
        mean = df.drop(columns=["日付", "換算"]).mean()
        for k in range(7 - days):
            df = pd.concat([df, pd.DataFrame([{**mean.to_dict(), "日付": MEAN_ROW_DATE + pd.Timedelta(days=7 * k), "換算": 0}])],
                           ignore_index=True)
    return df


CASES = {
    "1_両方達成": lambda: FeedbackData("見本 花子", 45, _week(1.4, 9500)),
    "2_身体活動量のみ達成": lambda: FeedbackData("見本 花子", 45, _week(1.4, 5200)),
    "3_歩数のみ達成": lambda: FeedbackData("見本 花子", 45, _week(0.6, 9500)),
    "4_どちらも未達成": lambda: FeedbackData("見本 花子", 45, _week(0.6, 5200)),
    "5_65歳以上_換算と推測値あり": lambda: FeedbackData("見本 一郎", 72, _week(0.9, 6500, days=5, converted=(1, 3))),
    "6_データなし": lambda: FeedbackData("見本 花子", 45, None),
}


def preview(tpl: Template, out_dir: Path, default_font: Path, guides: bool = False) -> tuple[list[Path], list[str]]:
    """すべての場合の PDF を out_dir に作る。戻り値: (作った PDF, 印刷の余白についての警告)"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    made = []
    for name, make in CASES.items():
        suffix = "_目盛り付き" if guides else ""
        made.append(render_pdf(tpl, make(), out_dir / f"{name}{suffix}.pdf", default_font, guides))
    return made, layout_warnings(tpl)
