"""センサ台帳・名簿・まとめて作成 (トレイなしで、見張り役の呼び出しをまねて確かめる)。"""
from datetime import datetime

import pytest

from feedback_app import paths
from feedback_app.batch import DONE, ERROR, FINISHED, MAKING, NO_DATA, PENDING, READING, AlreadyDone, BatchSession, Busy, STATE_FILE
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
    assert (tmp_path / "blank.csv").read_bytes().decode("cp932").startswith("管理番号,氏名,ID,")   # ひな形は Shift_JIS
    for enc in ("cp932", "utf-8-sig", "utf-8"):                                  # 名簿はどれでも読める
        (tmp_path / "e.csv").write_bytes("管理番号,氏名,ID,生年月日,性別,身長,体重\r\n1,髙橋 花子,,1960/4/1,女性,150,50\r\n".encode(enc))
        assert load_roster(tmp_path / "e.csv")[0].person.name == "髙橋 花子"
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


def _done_session(out, rows):
    """管理番号 1 と 2 の人を完了させて閉じた名簿。"""
    led = SensorLedger(out / "sensors.csv")
    led.register("1", "11110001")
    led.register("2", "11110002")
    roster = _roster(out / "名簿.csv", rows)
    tpl = load_template(paths.assets_dir() / "templates" / "sample")
    s = BatchSession(roster, tpl, True, led)
    for serial in ("11110001", "11110002"):
        assert s.should_extract(serial, 1)[0]
        s.extracted(_raw(serial), 1)
    _wait(s)
    s.close()
    return roster, tpl


def test_reopen_same_name_roster_with_other_people(out):
    roster, tpl = _done_session(out, ["1,山田 太郎,,1960/4/1,男性,165,60", "2,佐藤 花子,,1970/1/1,女性,150,48",
                                      "3,鈴木 一郎,,1980/2/2,男性,170,70"])
    state = (out / "output" / "まとめて作成" / "名簿" / STATE_FILE)
    before = state.read_text(encoding="utf-8")
    # 1 は別人、2 は空白の違いだけ (同じ人)、3 はまだなので比べない
    _roster(roster, ["1,田中 次郎,,1960/4/1,男性,165,60", "2,佐藤花子,,1970/1/1,女性,150,48",
                     "3,高橋 三郎,,1990/3/3,男性,170,70"])
    s = BatchSession(roster, tpl, True, SensorLedger(out / "sensors.csv"))
    assert [(m.number, m.saved_name, m.name) for m in s.mismatches] == [("1", "山田 太郎", "田中 次郎")]
    assert s.rows["1"].status == PENDING and s.rows["2"].status in FINISHED
    assert state.read_text(encoding="utf-8") == before   # 決めるまで記録は書き換えない
    s.close()   # 「やめて名簿を確かめる」

    # 「違う人の記録だけ消して『まだ』から始める」
    s = BatchSession(roster, tpl, True, SensorLedger(out / "sensors.csv"))
    assert s.discard_mismatches() == 1 and not s.mismatches
    assert (s.folder / "PDF" / "001_山田_太郎.pdf").exists()   # 前の人の PDF は残す
    assert s.should_extract("11110001", 1)[0]                  # 新しい人として抽出できる
    s.close()


def test_reopen_with_birthdate_changed_for_everyone(out):
    roster, tpl = _done_session(out, ["1,山田 太郎,,1960/4/1,男性,165,60", "2,佐藤 花子,,1970/1/1,女性,150,48"])
    _roster(roster, ["1,山田 太郎,,1961/4/1,男性,165,60", "2,佐藤 花子,,1971/1/1,女性,150,48"])
    s = BatchSession(roster, tpl, True, SensorLedger(out / "sensors.csv"))
    assert sorted(m.number for m in s.mismatches) == ["1", "2"]
    s.discard_mismatches()
    assert all(r.status == PENDING for r in s.rows.values())
    s.close()
    s = BatchSession(roster, tpl, True, SensorLedger(out / "sensors.csv"))   # 消した後は聞かれない
    assert not s.mismatches
    s.close()


def test_state_without_names_is_carried_over(out):
    """照らし合わせを入れる前の記録 (氏名・生年月日なし) は、そのまま引き継ぐ。"""
    roster, tpl = _done_session(out, ["1,山田 太郎,,1960/4/1,男性,165,60", "2,佐藤 花子,,1970/1/1,女性,150,48"])
    state = out / "output" / "まとめて作成" / "名簿" / STATE_FILE
    import json
    data = json.loads(state.read_text(encoding="utf-8"))
    for row in data["rows"].values():
        row.pop("name"), row.pop("birth")
    state.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    s = BatchSession(roster, tpl, True, SensorLedger(out / "sensors.csv"))
    assert not s.mismatches and s.rows["1"].status in FINISHED
    s.close()


def test_assign_unassigned_sensor_to_finished_person(out):
    roster, tpl = _done_session(out, ["1,山田 太郎,,1960/4/1,男性,165,60", "2,佐藤 花子,,1970/1/1,女性,150,48"])
    led = SensorLedger(out / "sensors.csv")
    s = BatchSession(roster, tpl, True, led)
    assert s.should_extract("33330003", 2)[0]
    s.extracted(_raw("33330003"), 2)

    with pytest.raises(AlreadyDone, match="山田 太郎"):
        s.assign("33330003", "1")
    assert led.number_of("33330003") is None and "33330003" in s.unassigned   # 断れば何も変わらない
    with pytest.raises(SensorError):            # 管理番号 1 は別のセンサで台帳にある
        s.assign("33330003", "1", overwrite=True)
    s.assign("33330003", "1", replace=True, overwrite=True)
    _wait(s)
    assert "33330003" not in s.unassigned
    assert s.rows["1"].serial == "33330003" and s.rows["1"].status in FINISHED

    # 抽出中の人には割り当てられない
    s.redo("2")
    assert s.should_extract("11110002", 1)[0] and s.rows["2"].status == READING
    assert s.should_extract("44440004", 2)[0]
    s.extracted(_raw("44440004"), 2)
    with pytest.raises(Busy):
        s.assign("44440004", "2", overwrite=True)
    s.close()


def test_report_name_and_missing_id(out):
    from feedback_app import pipeline
    from feedback_app.batch import PDF_FAILED
    person = load_roster(_roster(out / "r.csv", ["1,山田 太郎,A001,1960/4/1,男性,165,60"]))[0].person
    assert pipeline.report_name(person, False) == "山田 太郎" and pipeline.report_name(person, True) == "A001"
    person.subject_id = " "
    with pytest.raises(ValueError, match="ID が空"):
        pipeline.report_name(person, True)

    led = SensorLedger(out / "sensors.csv")
    led.register("1", "11110001")
    led.register("2", "11110002")
    roster = _roster(out / "名簿.csv", ["1,山田 太郎,A001,1960/4/1,男性,165,60", "2,佐藤 花子,,1970/1/1,女性,150,48"])
    tpl = load_template(paths.assets_dir() / "templates" / "sample")
    made = []
    s = BatchSession(roster, tpl, True, led, use_id=True, on_pdf=lambda n, pdf, fresh: made.append((n, fresh)))
    assert s.missing_ids() == ["2"]
    for serial in ("11110001", "11110002"):
        assert s.should_extract(serial, 1)[0]
        s.extracted(_raw(serial), 1)
    _wait(s)
    assert s.rows["1"].status in FINISHED and made == [("1", True)]           # 新しく抽出した分は「新しい」
    assert s.rows["2"].status == ERROR and s.rows["2"].message.startswith(PDF_FAILED)

    # 名前を「氏名」に戻して作り直すと、PDF だけ作れなかった人も作る (作り直しは「新しくない」)
    assert s.remake_pdfs(tpl, True, use_id=False) == 2
    _wait(s)
    assert all(r.status in FINISHED for r in s.rows.values())
    assert sorted(made[1:]) == [("1", False), ("2", False)]
    s.close()



def test_vanished_records_note_stays_after_pdf(out):
    """記録の一部が欠けていたという知らせは、PDF ができたあとも表に残る。"""
    led = SensorLedger(out / "sensors.csv")
    led.register("1", "11110001")
    roster = _roster(out / "名簿.csv", ["1,山田 太郎,,1960/4/1,男性,165,60"])
    s = BatchSession(roster, load_template(paths.assets_dir() / "templates" / "sample"), True, led)
    try:
        raw = _raw("11110001")
        raw.warning = "センサ 11110001: 06/03 10:00 〜 06/04 08:00 の記録が活動量計に残っていません"
        assert s.should_extract("11110001", 1)[0]
        assert "欠けています" in s.extracted(raw, 1)
        _wait(s)
        row = s.rows["1"]
        assert row.status in FINISHED and "残っていません" in row.message
    finally:
        s.close()
    again = BatchSession(roster, load_template(paths.assets_dir() / "templates" / "sample"), True, led)
    try:
        assert "残っていません" in again.rows["1"].message and "残っていません" in again.rows["1"].note
    finally:
        again.close()


def test_change_number_of_registered_sensor(tmp_path, monkeypatch):
    """番号を変更: 注意を見せて「はい」のときだけ変える。その番号を使っていた別のセンサは未登録に戻る。"""
    from types import SimpleNamespace
    from feedback_app import gui_multi

    led = SensorLedger(tmp_path / "sensors.csv")
    led.register("1", "11110001")
    led.register("2", "11110002")
    tab = SimpleNamespace(app=SimpleNamespace(ledger=led, log=lambda m: None),
                          tree=SimpleNamespace(selection=lambda: ("11110001",)), refresh=lambda highlight=None: None)
    asked = []

    def change(text, yes):
        asked.clear()
        monkeypatch.setattr(gui_multi.simpledialog, "askstring", lambda *a, **k: text)
        monkeypatch.setattr(gui_multi.messagebox, "askyesno", lambda t, m, **k: asked.append(m) or yes)
        monkeypatch.setattr(gui_multi.messagebox, "showwarning", lambda *a, **k: None)
        gui_multi.RegisterTab.change_number(tab)
        return led.number_of("11110001"), led.number_of("11110002")

    assert change(None, True) == ("1", "2") and not asked         # 取り消し
    assert change("A-1", True) == ("1", "2") and not asked        # 数字でない
    assert change("001", True) == ("1", "2") and not asked        # 同じ番号
    assert change("5", False) == ("1", "2") and "抽出が終わってから" in asked[0]
    assert change("5", True) == ("5", "2")
    assert change("2", True) == ("2", None) and "11110002 は未登録に戻ります" in asked[0]
    assert SensorLedger(tmp_path / "sensors.csv").number_of("11110001") == "2"


def test_register_tab_shows_what_happened_to_placed_sensor(tmp_path):
    """置いたセンサが登録済みならそう出す。登録した・あとで登録にしたときも、入力欄の所に結果を出す。"""
    from types import SimpleNamespace
    from feedback_app import gui_multi

    class Var:
        def __init__(self, value=""): self.value = value
        def get(self): return self.value
        def set(self, value): self.value = value

    led = SensorLedger(tmp_path / "sensors.csv")
    led.register("3", "11110003")
    tab = SimpleNamespace(app=SimpleNamespace(ledger=led, log=lambda m: None, root=SimpleNamespace(bell=lambda: None)),
                          pending=[], idle_text="センサを置いてください", serial_var=Var(), number_var=Var(), queue_var=Var(),
                          entry=SimpleNamespace(state=lambda s: None, focus_set=lambda: None))
    tab._show_pending = lambda: gui_multi.RegisterTab._show_pending(tab)
    tab.refresh = lambda highlight=None: tab._show_pending()

    gui_multi.RegisterTab.on_serial(tab, "11110003", 1)
    assert tab.serial_var.get() == "センサ 11110003 は登録済み (管理番号 3)"
    gui_multi.RegisterTab.on_serial(tab, "11110004", 1)
    gui_multi.RegisterTab.on_serial(tab, "11110005", 2)
    assert tab.serial_var.get() == "センサ 11110004 の管理番号:" and "11110005" in tab.queue_var.get()
    tab.number_var.set("4")
    gui_multi.RegisterTab.register(tab)
    assert led.number_of("11110004") == "4" and tab.serial_var.get() == "センサ 11110005 の管理番号:"
    gui_multi.RegisterTab.skip(tab)
    assert led.number_of("11110005") is None and tab.serial_var.get().startswith("センサ 11110005 はあとで登録します")


def test_progress_survives_moving_the_output_folder(tmp_path, monkeypatch):
    """進行状況の場所は output からの相対パス。フォルダごと別の場所 (別の PC) に移しても、PDF も生データも見つかる。
    前の版の絶対パスの記録 (Windows の C:\\...) も、移した先の rawData/ と PDF/ で同じ名前のファイルを探す。"""
    import json
    import shutil
    from pathlib import Path

    first = tmp_path / "pc1"
    first.mkdir()
    monkeypatch.setattr(paths, "output_dir", lambda: first / "output")
    roster, tpl = _done_session(first, ["1,山田 太郎,,1960/4/1,男性,165,60", "2,佐藤 花子,,1970/1/1,女性,150,48"])
    state_file = first / "output" / "まとめて作成" / "名簿" / "進行状況.json"
    text = state_file.read_text(encoding="utf-8")
    assert str(first) not in text and '"raw_file": "rawData/11110001_' in text

    def reopen(where):
        monkeypatch.setattr(paths, "output_dir", lambda: where / "output")
        s = BatchSession(where / "名簿.csv", tpl, True, SensorLedger(where / "sensors.csv"))
        try:
            for n in ("1", "2"):
                row = s.rows[n]
                assert row.status in FINISHED
                assert Path(row.pdf).exists() and Path(row.pdf).is_relative_to(where), row.pdf
                assert Path(row.raw_file).exists() and Path(row.raw_file).is_relative_to(where), row.raw_file
            assert s.remake_pdfs(tpl, True) == 2   # 生データから作り直せる
            _wait(s)
        finally:
            s.close()

    moved = tmp_path / "pc2"
    shutil.copytree(first, moved)
    shutil.rmtree(first)
    reopen(moved)

    # 前の版の記録: Windows の絶対パス
    state_file = moved / "output" / "まとめて作成" / "名簿" / "進行状況.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    for row in state["rows"].values():
        row["raw_file"] = "C:\\Users\\Owner\\Desktop\\活動量フィードバック\\output\\" + row["raw_file"].replace("/", "\\")
        row["pdf"] = "C:\\Users\\Owner\\Desktop\\活動量フィードバック\\output\\" + row["pdf"].replace("/", "\\")
    state_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    reopen(moved)
    assert "C:\\\\Users" not in state_file.read_text(encoding="utf-8")   # 書き直すときは相対パスになる
