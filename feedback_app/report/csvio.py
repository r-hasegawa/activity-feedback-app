"""活動量計の CSV ファイルの読み込み。

被験者フォルダには次のファイルが入っている前提:
    [ユーザ名].csv                    1日ごとのサマリ (機器が出力)
    [ユーザ名]10SECMETS_YYYYMMDD.csv  10秒ごとのMETs
    [ユーザ名]METS_YYYYMMDD.csv       1分ごとのMETs (0補正に使用)
"""
import glob
import os

import pandas as pd

TEN_SEC_PATTERN = "*10SECMETS_*.csv"


def read_csv_auto(path, **kwargs) -> pd.DataFrame:
    """UTF-8 で読み、失敗したら Shift_JIS で読み直す。"""
    try:
        return pd.read_csv(path, encoding="utf-8", **kwargs)
    except UnicodeDecodeError:
        return pd.read_csv(path, encoding="shift_jis", **kwargs)


def read_mets_csv(path) -> pd.DataFrame:
    """10秒・1分の METs CSV を読む (先頭3行はヘッダ情報なので飛ばす)。"""
    return read_csv_auto(path, delimiter=",", header=0, skiprows=3)


def list_10sec_files(directory) -> list[str]:
    return glob.glob(os.path.join(directory, TEN_SEC_PATTERN))


def username_from_10sec_file(path) -> str:
    filename = os.path.basename(path)
    return filename[: filename.find("10SECMETS_")]


def date_from_filename(path) -> str:
    """'..._YYYYMMDD.csv' から 'YYYYMMDD' を取り出す。"""
    return os.path.basename(path).split("_")[-1].split(".")[0]


def read_device_summary(directory, username) -> pd.DataFrame:
    """機器が出力した1日ごとのサマリ ([ユーザ名].csv) を読む。"""
    path = os.path.join(directory, username + ".csv")
    df = read_csv_auto(path, delimiter=",", header=0, usecols=range(26), skiprows=2)
    df["日付"] = pd.to_datetime(df["日付"])
    return df
