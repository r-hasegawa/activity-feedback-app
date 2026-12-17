"""センサ台帳・名簿・まとめて作成 (トレイなしで、見張り役の呼び出しをまねて確かめる)。"""
from datetime import datetime

import pytest

from feedback_app import paths
from feedback_app.batch import DONE, ERROR, MAKING, NO_DATA, PENDING, BatchSession
from feedback_app.rawdata import DAY_BYTES, RawFile
from feedback_app.report.template import load_template
from feedback_app.roster import RosterError, load_roster, write_blank
from feedback_app.sensors import SensorError, SensorLedger, normalize_number


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "output_dir", lambda: tmp_path / "output")
    return tmp_path


def _roster(path, rows):
    text = "管理番号,氏名,ID,生年月日,性別,身長,体重\r\n" + "".join(r + "\r\n" for r in rows)
    path.write_bytes(text.encode("cp932"))
    return path


def test_normalize_number():
    assert normalize_number("001") == "1" and normalize_number(" 12 ") == "12" and normalize_number("7.0") == "7"
    with pytest.raises(SensorError):
        normalize_number("A-1")


def test_ledger_register_and_conflicts(tmp_path):
    led = SensorLedger(tmp_path / "sensors.csv")
    led.register("001", "24040145")
    assert led.number_of("24040145") == "1" and led.serial_of("1") == "24040145"
    with pytest.raises(SensorError, match="別のセンサ"):
        led.register("1", "24040188")
    with pytest.raises(SensorError, match="登録済み"):
        led.register("2", "24040145")
    led.register("1", "24040188", replace=True)  # 番号を別のセンサに付け替える
    again = SensorLedger(tmp_path / "sensors.csv")
    assert again.number_of("24040188") == "1" and again.number_of("24040145") is None
    assert (tmp_path / "sensors.csv").read_bytes().startswith(b"\xef\xbb\xbf")


def test_roster_reads_excel_csv_and_reports_errors(tmp_path):
    p = _roster(tmp_path / "名簿.csv", ["001,山田 太郎,A1,1960/4/1,男性,165.4,60", "2,佐藤 花子,,1970/12/31,女性,150,48.5"])
    e = load_roster(p)
    assert [x.number for x in e] == ["1", "2"] and e[0].person.height == 165 and e[1].person.gender == 1
    bad = _roster(tmp_path / "bad.csv", ["1,a,,1960-04-01,男性,165,60", "1,b,,1960/4/1,男,165,999"])
    with pytest.raises(RosterError) as err:
        load_roster(bad)
    msg = str(err.value)
    assert "YYYY/MM/DD" in msg and "重複" in msg and "性別" in msg and "体重" in msg
    write_blank(tmp_path / "blank.csv")
    assert load_roster(tmp_path / "blank.csv")[0].person.name == "山田 太郎"


def _raw(serial):
    start = datetime(2026, 6, 1, 10, 0)
    return RawFile(serial, start, datetime(2026, 6, 3, 10, 0), datetime(2026, 6, 4, 9, 0), [bytes(DAY_BYTES)] * 3)


def _wait(session, timeout=60):
    import time
    end = time.time() + timeout
    while time.time() < end:
        if all(r.status != MAKING for r in session.rows.values()):
            return
        time.sleep(0.1)
    raise AssertionError("PDF 作成が終わりません")


def test_batch_flow(out):
    led = SensorLedger(out / "sensors.csv")
    led.register("1", "11110001")
    roster = _roster(out / "テスト名簿.csv", ["1,山田 太郎,,1960/4/1,男性,165,60", "2,佐藤 花子,,1970/1/1,女性,150,48"])
    tpl = load_template(paths.assets_dir() / "templates" / "sample")
    s = BatchSession(roster, tpl, True, led)

    # 登録済みのセンサ → 名簿の人
    assert s.should_extract("11110001", 1) == (True, "")
    s.extracted(_raw("11110001"), 1)
    _wait(s)
    assert s.rows["1"].status == NO_DATA and (s.folder / "PDF" / "001_山田_太郎.pdf").exists()
    # 抽出済みのセンサをもう一度置いても抽出しない
    ok, reason = s.should_extract("11110001", 2)
    assert not ok and "抽出済み" in reason

    # 未登録のセンサ → 抽出だけして、あとで管理番号を付ける
    assert s.should_extract("22220002", 2)[0]
    s.extracted(_raw("22220002"), 2)
    assert s.unassigned["22220002"].status == ERROR
    s.assign("22220002", "002")
    _wait(s)
    assert "22220002" not in s.unassigned and s.rows["2"].status in (DONE, NO_DATA)
    assert led.number_of("22220002") == "2"

    # 再抽出
    s.redo("1")
    assert s.rows["1"].status == PENDING and s.should_extract("11110001", 1)[0]
    s.failed("11110001", 1, "途中で外されました")
    assert s.rows["1"].status == ERROR
    s.close()

    # 閉じて開き直すと続きから
    s2 = BatchSession(roster, tpl, True, SensorLedger(out / "sensors.csv"))
    assert s2.rows["2"].status in (DONE, NO_DATA) and s2.rows["1"].status == ERROR
    s2.close()
