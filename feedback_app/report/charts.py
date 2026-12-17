"""レポートの4種類のグラフ。テンプレートの枠の大きさに合わせて PNG で描く。

グラフは幅 6.4 インチ・文字 20pt を基準に描き、枠の大きさに縮小して貼る
(枠が小さいほど文字も小さくなる。font_scale で調整できる)。
"""
from __future__ import annotations

import io

import matplotlib

matplotlib.use("Agg")  # 画面に出さずに画像として描く
import matplotlib.font_manager as fm  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.ticker import MaxNLocator  # noqa: E402

from .feedback_data import FeedbackData  # noqa: E402

BASE_WIDTH_IN = 6.4
BASE_FONT = 20
PRINT_DPI = 300
DAYS_JP = "月火水木金土日"

CHARTS = {
    "weekly_ex": "1週間の身体活動量と推奨値",
    "daily_ex": "日ごとの身体活動量 (歩行 / 生活活動)",
    "steps": "歩数(1日平均)と推奨値",
    "daily_mvpa": "日ごとの中・高強度の活動時間",
}

_registered = set()


def _use_font(font_path: str) -> None:
    if font_path not in _registered:
        fm.fontManager.addfont(font_path)
        _registered.add(font_path)
    plt.rcParams["font.family"] = fm.FontProperties(fname=font_path).get_name()


def render_chart(kind: str, data: FeedbackData, width_mm: float, height_mm: float,
                 font_path: str, font_scale: float = 1.0) -> bytes:
    """グラフを透明背景の PNG で返す (印刷用の解像度)。"""
    if kind not in CHARTS:
        raise ValueError(f"グラフの種類が違います: {kind} (使えるもの: {', '.join(CHARTS)})")
    _use_font(font_path)
    fs = BASE_FONT * font_scale
    plt.rcParams["font.size"] = fs
    fig_w = BASE_WIDTH_IN
    fig_h = BASE_WIDTH_IN * height_mm / width_mm
    dpi = width_mm / 25.4 * PRINT_DPI / fig_w
    fig, ax = plt.subplots(figsize=(fig_w, fig_h), facecolor="none")
    try:
        ax.set_facecolor("none")
        {"weekly_ex": _weekly_ex, "daily_ex": _daily_ex, "steps": _steps, "daily_mvpa": _daily_mvpa}[kind](ax, data, fs)
        ax.spines["right"].set_visible(False)
        ax.spines["top"].set_visible(False)
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=dpi, transparent=True)
        return buf.getvalue()
    finally:
        plt.close(fig)


# ---------------------------------------------------------------- 日付の目盛り

def _date_labels(data: FeedbackData):
    week = data.week
    labels = [d.strftime("%m/%d") + f" ({DAYS_JP[d.weekday()]})" if d.year >= 2000 else "推測値"
              for d in week["日付"]]
    padding = ""
    for i, label in enumerate(labels):  # 推測値が重複しないよう空白で区別する
        if label == "推測値":
            labels[i] = padding + label
            padding += " "
    converted = set(week.index[week["換算"] == 1]) if "換算" in week.columns else set()
    for i in converted:
        labels[i] += "*"
    sat = [i for i, d in enumerate(week["日付"]) if d.year >= 2000 and d.weekday() == 5]
    sun = [i for i, d in enumerate(week["日付"]) if d.year >= 2000 and d.weekday() == 6]
    estimated = [i for i, d in enumerate(week["日付"]) if d.year < 2000]
    return labels, sat, sun, sorted(set(estimated) | converted)


def _color_ticks(ax, labels, sat, sun):
    x = np.arange(len(labels))
    ax.set_xticks(x - 0.2, labels=labels, rotation=70)
    for i in sat:
        ax.get_xticklabels()[i].set_color("mediumblue")
    for i in sun:
        ax.get_xticklabels()[i].set_color("crimson")


# ---------------------------------------------------------------- 4種類

LINE_Z = 3   # 推奨値の点線は棒 (zorder 1) より手前に描く


def _readable_ticks(ax):
    """縦軸の目盛りを読める数だけ付ける。

    枠が低いと matplotlib の自動の目盛りは 0 と 20 だけのように少なくなりすぎる。
    単位はグラフには描かず、テンプレートの文字で置く (テンプレートごとに書き方が違うため)。
    """
    ax.yaxis.set_major_locator(MaxNLocator(nbins=3, steps=[1, 2, 5, 10], min_n_ticks=3))


def _vs_target(ax, fs, values, target, categories, unit_text, small_ratio, yticks):
    ax.axhline(y=100, color="black", linestyle="--", zorder=LINE_Z)
    percents = [v / target * 100 for v in values]
    bars = ax.bar(categories, percents, color="lightpink")
    bars[1].set_color("lightgray")
    y_max = ax.get_ylim()[1]
    for value, bar in zip(values, bars):
        h = bar.get_height()
        ax.text(bar.get_x() + bar.get_width() / 2, h + y_max * 0.1 if h < y_max * small_ratio else h / 2,
                unit_text(value), ha="center", va="center", color="black", fontsize=fs)
    ax.set_yticks(yticks(percents))


def _weekly_ex(ax, data, fs):
    def yticks(p):
        if p[0] < p[1] * 2:
            return np.arange(0, 101, 25)
        if p[1] * 2 < p[0] < p[1] * 4:
            return np.arange(0, 101, 50)
        return np.arange(0, 101, 100)
    _vs_target(ax, fs, [data.ex_week, data.ex_target],
               data.ex_target, ["あなたの\n1週間の活動量", f"{data.target_group}の推奨値\n(厚生労働省)"],
               lambda v: f"{v:.1f} \n[メッツ・時]", 0.15, yticks)


def _steps(ax, data, fs):
    _vs_target(ax, fs, [data.steps_avg, data.steps_target],
               data.steps_target, ["あなたの\n歩数(1日平均)", f"{data.target_group}の推奨値\n(厚生労働省)"],
               lambda v: f"{int(v)} 歩", 0.1, lambda p: np.arange(0, 101, 25))


def _daily_ex(ax, data, fs):
    week = data.week
    labels, sat, sun, gray = _date_labels(data)
    x = np.arange(len(labels))
    walk = ax.bar(x, week["歩行Ex"], align="center", color="cornflowerblue")
    life = ax.bar(x, week["生活活動Ex"], align="center", color="darkorange", bottom=week["歩行Ex"])
    for bar in walk:
        h = bar.get_height()
        ax.text(bar.get_x() + bar.get_width() / 2, h / 2, f"{h:.1f}", ha="center", va="center", fontsize=fs)
    y_max = ax.get_ylim()[1]
    for bar, below in zip(life, walk):
        h = bar.get_height()
        y = h + below.get_height() + y_max * 0.1 if h < y_max * 0.1 else h / 2 + below.get_height()
        ax.text(bar.get_x() + bar.get_width() / 2, y, f"{h:.1f}", ha="center", va="center", fontsize=fs)
    for i in gray:
        life[i].set_color("gray")
        walk[i].set_color("lightgray")
    _readable_ticks(ax)
    _color_ticks(ax, labels, sat, sun)


def _daily_mvpa(ax, data, fs):
    week = data.week
    labels, sat, sun, gray = _date_labels(data)
    x = np.arange(len(labels))
    mpa = ax.bar(x, week["MPA(秒)"] / 60, align="center", color="#ff99cc")
    vpa = ax.bar(x, week["VPA(秒)"] / 60, align="center", color="red", bottom=week["MPA(秒)"] / 60)
    ax.axhline(y=22, color="black", linestyle="--", zorder=LINE_Z)
    _readable_ticks(ax)
    for i in gray:
        vpa[i].set_color("gray")
        mpa[i].set_color("lightgray")
    _color_ticks(ax, labels, sat, sun)
