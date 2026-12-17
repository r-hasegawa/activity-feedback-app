"""レポートに載せる値の計算 (7日間の選び方・達成状況・推奨値)。テンプレートとは独立している。"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

# 抽出の閾値 (秒)
WEAR_TIME_MIN = 24000   # 400分未満の日は使わない
WEAR_TIME_FULL = 36000  # 600分未満の日は600分に換算する
MEAN_ROW_DATE = pd.Timestamp("1990-01-01")  # 7日に足りない分の「推測値」の行の日付 (2000年より前は推測値として扱う)
WEEKDAYS = "月火水木金土日"


@dataclass
class FeedbackData:
    name: str
    age: int
    week: pd.DataFrame | None  # 選んだ7日間 (有効な日が無ければ None)

    # ---- 推奨値 (厚生労働省 健康づくりのための身体活動・運動ガイド2023)
    @property
    def is_senior(self) -> bool:
        return self.age >= 65

    @property
    def target_group(self) -> str:
        return "65歳以上" if self.is_senior else "18〜64歳"

    @property
    def ex_target(self) -> float:
        return 15.0 if self.is_senior else 23.0

    @property
    def steps_target(self) -> float:
        return 6000.0 if self.is_senior else 8000.0

    # ---- 結果
    @property
    def has_data(self) -> bool:
        return self.week is not None

    @property
    def ex_week(self) -> float:
        return float(self.week["合計Ex"].sum())

    @property
    def steps_avg(self) -> float:
        return float(self.week["歩数合計(歩)"].mean())

    @property
    def mvpa_avg_min(self) -> float:
        return float(((self.week["MPA(秒)"] + self.week["VPA(秒)"]) / 60).mean())

    @property
    def ex_achieved(self) -> bool:
        return self.ex_week >= self.ex_target

    @property
    def steps_achieved(self) -> bool:
        return self.steps_avg >= self.steps_target

    @property
    def has_converted(self) -> bool:
        return "換算" in self.week.columns and bool((self.week["換算"] == 1).any())

    @property
    def has_estimated(self) -> bool:
        return bool((self.week["日付"] < pd.Timestamp("2000-01-01")).any())

    def flags(self) -> dict[str, bool]:
        """テンプレートの「表示する条件」に使えるもの。"""
        f = {"has_data": self.has_data, "no_data": not self.has_data, "senior": self.is_senior}
        if self.has_data:
            f.update(ex_achieved=self.ex_achieved, steps_achieved=self.steps_achieved,
                     both_achieved=self.ex_achieved and self.steps_achieved,
                     has_converted=self.has_converted, has_estimated=self.has_estimated)
        return f

    def variables(self) -> dict[str, str]:
        """テンプレートの文章に {名前} で差し込めるもの。"""
        v = {"name": self.name, "age": str(self.age), "target_group": self.target_group,
             "ex_target": f"{self.ex_target:g}", "steps_target": f"{self.steps_target:,.0f}"}
        if self.has_data:
            real = self.week[self.week["日付"] >= pd.Timestamp("2000-01-01")]["日付"]
            v.update(
                ex_week=f"{self.ex_week:.1f}", steps_avg=f"{self.steps_avg:,.0f}",
                mvpa_avg=f"{self.mvpa_avg_min:.0f}",
                ex_percent=f"{self.ex_week / self.ex_target * 100:.0f}",
                steps_percent=f"{self.steps_avg / self.steps_target * 100:.0f}",
                period_start=_jp_date(real.min()), period_end=_jp_date(real.max()),
            )
        return v


def _jp_date(d) -> str:
    return f"{d.month}月{d.day}日({WEEKDAYS[d.weekday()]})"


def build_feedback_data(summary_df: pd.DataFrame, name: str, age: int) -> FeedbackData:
    week = extract_seven_days(summary_df, WEAR_TIME_MIN, WEAR_TIME_FULL)
    if week.empty or week["装着時間(秒)"].isna().all():
        return FeedbackData(name, age, None)
    return FeedbackData(name, age, week)


def extract_seven_days(summary_df, th1, th2):
    """レポートに使う7日間を選ぶ。

    1. 装着 th1 秒 (400分) 未満の日を除く
    2. th2 秒 (600分) 以上、なければ th1 秒以上で、連続した7日間のうち合計装着時間が最も長い期間
    3. 連続した7日間がなければ、装着時間の長い順に7日
    4. th1 以上 th2 未満の日は th2 に換算する (換算=1)
    5. 7日に満たなければ、残りを平均値の行 (推測値) で埋める
    """
    filtered_th1 = summary_df[summary_df['装着時間(秒)'] >= th1].reset_index(drop=True)
    filtered_th2 = summary_df[summary_df['装着時間(秒)'] >= th2].reset_index(drop=True)

    def best_consecutive(df):
        max_sum, best = 0, pd.DataFrame()
        for i in range(len(df) - 6):
            week_df = df.iloc[i:i + 7]
            if (week_df['日付'].diff().dropna() == pd.Timedelta(days=1)).all():
                week_sum = week_df['装着時間(秒)'].sum()
                if week_sum > max_sum:
                    max_sum, best = week_sum, week_df
        return best

    best = best_consecutive(filtered_th2)
    if best.empty:
        best = best_consecutive(filtered_th1)
    top = filtered_th1.nlargest(7, '装着時間(秒)') if best.empty else best
    top = top.sort_values('日付').reset_index(drop=True)

    for index, row in top.iterrows():
        if th1 <= row['装着時間(秒)'] < th2:
            ratio = float(th2 / row['装着時間(秒)'])
            for col in ('装着時間(秒)', '歩数合計(歩)', 'MPA(秒)', 'VPA(秒)'):
                top.at[index, col] = int(top.at[index, col] * ratio)
            for col in ('歩行Ex', '生活活動Ex', '合計Ex'):
                top.at[index, col] = top.at[index, col] * ratio
            top.at[index, '換算'] = 1

    if 1 <= len(top) < 7:
        mean_row = pd.DataFrame({
            '日付': [MEAN_ROW_DATE],
            '装着時間(秒)': [int(top['装着時間(秒)'].mean())],
            '歩数合計(歩)': [int(top['歩数合計(歩)'].mean())],
            '歩行Ex': [top['歩行Ex'].mean()],
            '生活活動Ex': [top['生活活動Ex'].mean()],
            '合計Ex': [top['合計Ex'].mean()],
            'MPA(秒)': [int(top['MPA(秒)'].mean())],
            'VPA(秒)': [int(top['VPA(秒)'].mean())],
        })
        while len(top) < 7:
            top = pd.concat([top, mean_row], ignore_index=True)
            mean_row['日付'] = mean_row['日付'] + pd.Timedelta(days=7)
    return top
