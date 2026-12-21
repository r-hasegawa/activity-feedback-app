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


def test_commands():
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


@pytest.mark.skipif(not LEGACY_TESTDATA.exists(), reason="FEEDBACK_REFERENCE_DATA が未設定")
def test_hourly_calorie_and_ex_match_legacy_output():
    """時間別のカロリー・エクササイズが、参照データ ([ID]CAL.csv / [ID]EX.csv) と1文字も違わないこと。"""
    from feedback_app.export import ACTION_NAME, hourly_lines
    checked = 0
    for cal_file in sorted(glob.glob(str(LEGACY_TESTDATA / "**" / "*CAL.csv"), recursive=True)):
        folder, uid = Path(cal_file).parent, Path(cal_file).name[:-len("CAL.csv")]
        read = lambda p: open(p, encoding="cp932").read().replace('"', "").splitlines()   # Excel で保存し直したものは引用符付き
        if not (folder / f"{uid}.csv").exists() or not (folder / f"{uid}EX.csv").exists():
            continue
        bmr = {r.split(",")[0]: int(r.split(",")[24]) for r in read(folder / f"{uid}.csv")[3:] if r}
        cal_ref = {r.split(",")[0]: r for r in read(cal_file)[3:] if r}
        ex_ref = {r.split(",")[0]: r for r in read(folder / f"{uid}EX.csv")[3:] if r}
        for f10 in sorted(folder.glob(f"{uid}10SECMETS_*.csv")):
            rows = read(f10)
            day, rows10 = rows[1], rows[4:]
            if len(rows10) != 8640 or day not in cal_ref or day not in bmr:
                continue
            mets = np.array([float(r.split(",")[1]) for r in rows10])
            kind = np.array([ACTION_NAME.index(r.split(",")[2]) for r in rows10])
            d = datetime.strptime(day, "%Y/%m/%d")
            data = MeasuredData("x", d, d, 1, np.zeros(24, int), mets, kind)
            _, cal, ex = hourly_lines(data, kind, 0, bmr[day])
            assert cal == cal_ref[day], (f10, day)
            assert ex == ex_ref[day], (f10, day)
            checked += 1
    assert checked > 0


def test_hourly_csv_files(tmp_path):
    from feedback_app.export import write_csv_folder
    raw = RawFile("24040145", datetime(2026, 11, 24, 0, 0), datetime(2026, 11, 24, 23, 55),
                  datetime(2026, 11, 25), [make_day(0x1E, 0b11)])  # 3.0 METs 歩行 一日中、1時間に10歩
    write_csv_folder(to_measured(raw), tmp_path, "U1", 170, 60, 1500)
    step = (tmp_path / "U1STEP.csv").read_bytes().decode("cp932").split("\r\n")
    assert step[0] == "U1" and step[1] == "" and step[2].startswith("日付,無効フラグ,０時歩数(歩),")
    assert step[3] == "2026/11/24,," + "10," * 24
    cal = (tmp_path / "U1CAL.csv").read_bytes().decode("cp932").split("\r\n")
    assert cal[3].startswith("2026/11/24,,") and cal[3].count(",") == 2 + 24 * 6
    ex = (tmp_path / "U1EX.csv").read_bytes().decode("cp932").split("\r\n")
    assert ex[3].count(",") == 2 + 24 * 4 and ex[3].split(",")[2:6] == ["0", "3", "0", "0"]   # 3METs×1時間 = 3Ex (歩行・中)


def _reference_setting_commands(now, memory_type, display_mode=1):
    """計測設定の命令を、符号付きのバイトで別に組み立てたもの (照合用)。"""
    def b(v):
        return ((v + 128) % 256) - 128
    c1 = [24, 1, -64, 8, 0, 16, b(now.year), b(now.year >> 8), now.month, now.day, now.hour, now.minute, 0,
          4, 9, 0, -1, -1, -1, -1, 0, 0, 0, 0]
    total = sum(c1[6:20])
    c1[20] = b(total); c1[21] = b(total ^ 0xFF)
    x = 0
    for v in c1[:-1]:
        x ^= v
    c1[-1] = b(x)
    c2 = [24, 1, -64, 8, 16, 16, memory_type, display_mode, 0, 0, 0, -1, -1, -1, -1, -1, -1, -1, -1, -1, -8, 7, 0, 0]
    s = memory_type + display_mode
    c2[-4] = b(s - 9); c2[-3] = b(8 - s)
    x = 0
    for v in c2[:-1]:
        x ^= v
    c2[-1] = b(x)
    return bytes(v & 0xFF for v in c1), bytes(v & 0xFF for v in c2)


def test_start_measurement_commands():
    assert device.cmd_write(device.SETTING_START_ADDRESS, bytes([0])) == bytes([9, 1, 0xC0, 9, 0xF0, 1, 0, 0, 0x30])
    for now in (datetime(2026, 12, 18, 13, 5), datetime(2027, 1, 1, 0, 0), datetime(2026, 2, 28, 23, 59)):
        for memory in (device.MEMORY_STOP_AT_45_DAYS, device.MEMORY_OVERWRITE):
            c1, c2 = _reference_setting_commands(now, memory)
            assert device.cmd_write(device.TIME_ADDRESS, device.time_block(now)) == c1
            assert device.cmd_write(device.SETTING_ADDRESS, device.setting_block(memory)) == c2


def test_wait_for_safe_time():
    slept = []
    device.wait_for_safe_time(lambda: datetime(2026, 1, 1, 9, 59, 48), sleep=slept.append)
    assert slept == []
    device.wait_for_safe_time(lambda: datetime(2026, 1, 1, 9, 59, 50), sleep=slept.append)
    assert slept == [11]


def test_version_shown_in_title():
    from feedback_app import version
    assert version.VERSION and version.TITLE == f"{version.APP_NAME} {version.VERSION}"


def test_detects_mac_app_started_from_translocation(monkeypatch):
    """ダウンロードしたまま開いた .app (一時フォルダから起動) を見分け、案内だけ出して終わる。"""
    import sys
    from feedback_app import gui, paths
    moved = "/private/var/folders/xx/T/AppTranslocation/ABCD/d/FeedbackApp.app/Contents/MacOS/FeedbackApp"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "executable", moved)
    assert paths.translocated()
    monkeypatch.setattr(sys, "executable", "/Users/someone/Desktop/FeedbackApp.app/Contents/MacOS/FeedbackApp")
    assert not paths.translocated()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", moved)
    assert not paths.translocated()

    shown = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(gui, "setup_logging", lambda: pytest.fail("一時フォルダにログを作ろうとした"))
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, msg: shown.append(msg))
    monkeypatch.setattr(gui.tk, "Tk", lambda: type("R", (), {"withdraw": lambda s: None, "destroy": lambda s: None})())
    gui.main()
    assert shown == [paths.TRANSLOCATED_MESSAGE]
