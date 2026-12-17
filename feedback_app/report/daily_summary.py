"""10秒METsデータから1日ごとの身体活動指標を計算する。"""
import pandas as pd

from .csvio import (
    date_from_filename,
    list_10sec_files,
    read_device_summary,
    read_mets_csv,
    username_from_10sec_file,
)
from .zero_correction import corrected_intensity_and_type

STAT_COLUMNS = ["歩行Ex", "生活活動Ex", "合計Ex", "歩行時間(秒)", "生活活動時間(秒)",
                "SB(秒)", "LPA(秒)", "MPA(秒)", "VPA(秒)", "装着時間(秒)"]
CORRECTED_PREFIX = "0補_"
CORRECTED_STAT_COLUMNS = [CORRECTED_PREFIX + c for c in STAT_COLUMNS]


def daily_stats(intensity: pd.Series, kind: pd.Series) -> list:
    """10秒ごとの活動強度 (METs) と運動種別から、STAT_COLUMNS の順で指標を返す。

    Ex (エクササイズ) = 3METs 以上の METs × 時間 (10秒 = 1/360 時間)
    時間は 10秒 × 該当する行数。
      SB: 1.0〜1.5 / LPA: 1.5超〜3.0未満 / MPA: 3.0〜6.0未満 / VPA: 6.0以上
    """
    ex_walk = intensity[(kind == "歩行") & (intensity >= 3.0)].sum() / 360.0
    ex_life = intensity[(kind == "生活活動") & (intensity >= 3.0)].sum() / 360.0
    time_walk = int((kind == "歩行").sum()) * 10
    time_life = int((kind == "生活活動").sum()) * 10
    time_sb = int(((intensity >= 1.0) & (intensity <= 1.5)).sum()) * 10
    time_lpa = int(((intensity > 1.5) & (intensity < 3.0)).sum()) * 10
    time_mpa = int(((intensity >= 3.0) & (intensity < 6.0)).sum()) * 10
    time_vpa = int((intensity >= 6.0).sum()) * 10
    time_total = time_sb + time_lpa + time_mpa + time_vpa
    return [ex_walk, ex_life, ex_walk + ex_life, time_walk, time_life,
            time_sb, time_lpa, time_mpa, time_vpa, time_total]


def build_daily_summary(directory, correction: bool = True) -> pd.DataFrame | None:
    """被験者フォルダの全日分を集計し、機器のサマリ ([ユーザ名].csv) に列を足して返す。

    correction=True のときは 0補正後の指標を「0補_」付きの列として追加する。
    10秒METsファイルがなければ None。
    """
    csv_files = list_10sec_files(directory)
    if not csv_files:
        print(f"該当するCSVファイルが見つかりませんでした: {directory}")
        return None

    device_summary = read_device_summary(directory, username_from_10sec_file(csv_files[0]))

    rows = []
    for file in csv_files:
        df = read_mets_csv(file)
        row = [date_from_filename(file)] + daily_stats(df["活動強度"], df["運動種別"])
        if correction:
            row += daily_stats(*corrected_intensity_and_type(df, file))
        rows.append(row)

    columns = ["日付"] + STAT_COLUMNS + (CORRECTED_STAT_COLUMNS if correction else [])
    summary_df = pd.DataFrame(rows, columns=columns)
    summary_df["日付"] = pd.to_datetime(summary_df["日付"])
    summary_df = summary_df.sort_values(by="日付").reset_index(drop=True)

    return pd.merge(device_summary, summary_df, on="日付", how="left")
