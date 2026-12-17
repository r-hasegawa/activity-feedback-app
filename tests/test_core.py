"""venv/bin/python -m pytest tests"""
import glob
import os
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from feedback_app import device
from feedback_app.export import (activity_kind, calc_age, calc_round, format3, format_number,
                                 net_round1, one_min_csv, summary_line)
from feedback_app.rawdata import DAY_BYTES, MeasuredData, RawFile, to_measured

# 10秒・1分の METs CSV が入った参照用データのフォルダ (環境変数で指定。無ければそのテストは飛ばす)
LEGACY_TESTDATA = Path(os.environ.get("FEEDBACK_REFERENCE_DATA", "/nonexistent"))


def make_day(mets_byte=0x0F, action_bits=0b01, steps=10) -> bytes:
    mem = bytearray(DAY_BYTES)
    for h in range(25):
        mem[h * 2:h * 2 + 2] = steps.to_bytes(2, "little")
    for i in range(288):
        base = 50 + i * 38
        mem[base:base + 30] = bytes([mets_byte]) * 30
        mem[base + 30:base + 38] = bytes([action_bits * 0b01010101]) * 8
    return bytes(mem)


def test_raw_file_roundtrip(tmp_path):
    raw = RawFile("18090281", datetime(2026, 9, 1, 14, 40, 30), datetime(2026, 9, 2, 10, 25, 30),
                  datetime(2026, 9, 2, 11, 0, 0), [make_day(), make_day(0x20)])
    path = raw.save(tmp_path)
    assert path.name == "18090281_20260901-144030_20260902-102530.csv"
    assert RawFile.load(path) == raw


def test_measured_is_aligned_to_midnight_and_cleared_after_end():
    raw = RawFile("1", datetime(2026, 9, 1, 12, 0, 0), datetime(2026, 9, 2, 12, 30, 0),
                  datetime(2026, 9, 2, 13, 0, 0), [make_day(0x0F), make_day(0xFF)])
    data = to_measured(raw)
    assert data.n_days == 2
    assert data.mets[4319] == 0 and data.mets[4320] == pytest.approx(1.5)   # 12:00 から
    assert data.mets[8640] == pytest.approx(1.5)                             # 2日目 0:00 もメモリ1日目
    assert data.mets[8640 + 4320] == 0 and data.action[8640 + 4320] == 0      # 0xFF はデータなし
    assert data.steps[11] == 0 and data.steps[12] == 10


def test_rounding_matches_dotnet():
    assert calc_round(2.5) == 3 and calc_round(-2.5) == -3
    assert format3(0.27) == "0.27" and format3(0.0) == "0" and format3(1.2345) == "1.235"
    assert format_number(2.0) == "2" and format_number(0.1) == "0.1"
    assert net_round1(1.25) == 1.3
    assert calc_age(datetime(2000, 4, 2).date(), datetime(2026, 4, 1).date()) == 25


def test_activity_kind():
    mets = np.array([0.0, 1.5, 1.5, 1.8, 1.9, 3.0])
    action = np.array([1, 0, 2, 3, 3, 1])
    assert activity_kind(mets, action).tolist() == [0, 0, 1, 1, 2, 1]


def test_commands_match_android_app():
    assert device.CMD_SETUP == bytes([8, 0, 0, 0, 0, 16, 0, 24])
    assert device.CMD_END == bytes([8, 15, 0, 0, 0, 0, 0, 7])
    assert device.cmd_read(0x0850, 0x20) == bytes([8, 1, 0, 8, 80, 32, 0, 113])


@pytest.mark.skipif(not LEGACY_TESTDATA.exists(), reason="FEEDBACK_REFERENCE_DATA が未設定")
def test_one_minute_values_match_legacy_output():
    """参照データの 10秒→1分 の結果と、値・計測なしの判定が一致すること。"""
    checked = 0
    for f10 in sorted(glob.glob(str(LEGACY_TESTDATA / "**" / "*10SECMETS_*.csv"), recursive=True))[:30]:
        rows10 = open(f10, encoding="cp932").read().splitlines()[4:]
        rows1 = open(f10.replace("10SECMETS", "METS"), encoding="cp932").read().splitlines()[4:]
        if len(rows10) != 8640 or len(rows1) != 1440:
            continue
        mets = np.array([float(r.split(",")[1]) for r in rows10])
        names = [r.split(",")[2] for r in rows10]
        # CSV からは生の運動種別 1/2 を区別できないので、歩行=3(1.9以上)・それ以外=1 として再現する
        action = np.array([0 if n == "計測なし" else (3 if n == "歩行" else 1) for n in names])
        data = MeasuredData("x", datetime(2024, 1, 1), datetime(2024, 1, 1), 1, np.zeros(24, int), mets, action)
        got = one_min_csv(data, 0, "x").split("\r\n")[4:-1]
        for g, e in zip(got, rows1):
            g, e = g.split(","), e.split(",")
            assert g[1] == e[1], (f10, g, e)
            assert (g[2] == "計測なし") == (e[2] == "計測なし"), (f10, g, e)
        checked += 1
    assert checked > 0


def test_summary_line_format():
    raw = RawFile("24040145", datetime(2026, 11, 24, 0, 0), datetime(2026, 11, 24, 23, 55),
                  datetime(2026, 11, 25), [make_day(0x1E, 0b11)])  # 3.0 METs 歩行 一日中
    data = to_measured(raw)
    line = summary_line(data, activity_kind(data.mets, data.action), 0, 170, 60, 1500)
    f = line.split(",")
    assert f[0] == "2026/11/24" and f[1] == "火" and len(f) == 26 and f[-1] == "24040145"
    assert f[11] == "240"          # 歩数 10 × 24
    assert f[15] == "1440"         # 活動時間3 = 24時間
