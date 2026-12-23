"""トレイの見張り役を、にせの通信トレイで動かす (実機なし)。"""
import threading
import time
from datetime import datetime

import pytest

from feedback_app import device, paths, tray_watch
from feedback_app.batch import DONE, ERROR, NO_DATA, BatchSession
from feedback_app.rawdata import DAY_BYTES
from feedback_app.report.template import load_template
from feedback_app.sensors import SensorLedger


class FakeMeter:
    def __init__(self, serial: str, days: int = 2, fail_at: int | None = None):
        self.serial, self.days, self.fail_at = serial, days, fail_at
        self.reads = 0

    def setup_frame(self):
        f = bytearray(24)
        f[12], f[13] = int(self.serial[:2]), int(self.serial[2:4])
        n = int(self.serial[4:])
        f[16], f[17] = n // 256, n % 256
        return bytes(f)

    def info_frame(self):
        f = bytearray(40)
        f[10], f[11] = self.days, 0
        f[12], f[13] = 0, 0
        f[22], f[23] = 2026 % 256, 2026 // 256
        f[24:29] = bytes([6, 1, 10, 0, 0])
        return bytes(f)


class FakeTray:
    """device.Tray の代わり。slots[path] に置いた FakeMeter に答える。"""
    slots: dict = {}
    plugged: set = set()

    def __init__(self):
        self.last_status = None
        self.recent = []
        self.path = None

    @classmethod
    def find(cls):
        return [{"path": p} for p in sorted(cls.plugged)]

    @classmethod
    def find_path(cls, path):
        return path in cls.plugged

    def open(self, path=None):
        self.path = path

    def close(self):
        pass

    def transceive(self, command, retry=5, wait=None):
        if self.path not in self.plugged:
            raise OSError("unplugged")
        meter = self.slots.get(self.path)
        if meter is None:
            self.last_status = 0x65
            raise device.DeviceError("活動量計が見つかりません")
        self.last_status = 0
        if command == device.CMD_SETUP:
            return meter.setup_frame()
        if command in (device.CMD_END, device.CMD_ABORT):
            return bytes(8)
        if command[1] == 0x01:
            address = (command[2] << 16) | (command[3] << 8) | command[4]
            size = command[5]
            if address == device.INFO_ADDRESS:
                return meter.info_frame()
            meter.reads += 1
            if meter.fail_at and meter.reads == meter.fail_at:
                self.last_status = 0x65
                raise device.DeviceError("活動量計が見つかりません (途中で外された)")
            return bytes(6) + bytes(size) + bytes(2)
        raise AssertionError(command)


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "output_dir", lambda: tmp_path / "output")
    monkeypatch.setattr(device, "Tray", FakeTray)
    monkeypatch.setattr(device, "WAIT_AFTER_SETUP", 0.01)
    monkeypatch.setattr(tray_watch, "POLL_SEC", 0.05)
    monkeypatch.setattr(tray_watch, "SCAN_SEC", 0.1)
    FakeTray.slots, FakeTray.plugged = {}, {b"A", b"B"}
    return tmp_path


def _until(cond, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("時間内に終わりません")


def test_two_trays_extract_in_parallel_and_wait_for_removal(fake):
    led = SensorLedger(fake / "sensors.csv")
    for n, serial in ((1, "24040001"), (2, "24040002"), (3, "24040003")):
        led.register(n, serial)
    roster = fake / "名簿.csv"
    roster.write_text("管理番号,氏名,ID,生年月日,性別,身長,体重\n1,一,,1960/1/1,男性,160,60\n2,二,,1960/1/1,女性,150,50\n"
                      "3,三,,1960/1/1,男性,170,70\n", encoding="utf-8")
    session = BatchSession(roster, load_template(paths.assets_dir() / "templates" / "sample"), True, led)
    states = []
    lock = threading.Lock()

    def on_state(no, st, msg, pr):
        with lock:
            states.append((no, st, msg))

    mgr = tray_watch.TrayManager(session, on_state)
    mgr.start()
    try:
        FakeTray.slots[b"A"] = FakeMeter("24040001")
        FakeTray.slots[b"B"] = FakeMeter("24040002", fail_at=50)   # 1回目は途中で失敗 → 自動でやり直す
        _until(lambda: session.rows["1"].status in (DONE, NO_DATA) and session.rows["2"].status in (DONE, NO_DATA))
        assert any(st == "error" and no == 2 for no, st, _ in states)
        # 置いたままのセンサは、もう一度抽出しない
        reads = FakeTray.slots[b"A"].reads
        time.sleep(0.5)
        assert FakeTray.slots[b"A"].reads == reads
        # 外して次のセンサを置く
        FakeTray.slots[b"A"] = None
        _until(lambda: any(no == 1 and st == "empty" for no, st, _ in states[-5:]))
        FakeTray.slots[b"A"] = FakeMeter("24040003")
        _until(lambda: session.rows["3"].status in (DONE, NO_DATA))
        # 抽出済みのセンサを置き直すと「抽出済み」で止まる
        FakeTray.slots[b"A"] = None
        time.sleep(0.3)
        FakeTray.slots[b"A"] = FakeMeter("24040001")
        _until(lambda: any(no == 1 and st == "remove" and "抽出済み" in msg for no, st, msg in states[-5:]))
        # トレイを抜くと見張り役が終わる
        FakeTray.plugged.discard(b"B")
        _until(lambda: any(no == 2 and st == "gone" for no, st, _ in states))
    finally:
        mgr.stop()
        session.close()
    assert session.rows["2"].status != ERROR


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows の機器一覧")
def test_windows_tray_paths_reads_device_list():
    """トレイと通信せずに機器一覧を読めること (トレイが無ければ空)。hidapi の探し方と同じ path になること。"""
    import hid
    paths = device.windows_tray_paths()
    assert isinstance(paths, list) and all(isinstance(p, bytes) for p in paths)
    by_hidapi = sorted({d["path"] for d in hid.enumerate(device.VENDOR_ID, device.PRODUCT_ID)})
    assert [p.lower() for p in paths] == [p.lower() for p in by_hidapi]
    assert all(isinstance(t["key"], str) for t in device.windows_trays())   # トレイが無くても呼べること


def test_watcher_survives_no_reply_to_end(fake):
    """抽出済みの活動量計が終了の命令に答えなくても、見張りは落ちず「取り外して」のまま。"""
    class Handler:
        def should_extract(self, serial, tray_no):
            return False, "抽出済みです。取り外してください"

        def extracted(self, raw, tray_no):
            return ""

        def failed(self, serial, tray_no, message):
            pass

    class SilentEnd(FakeTray):
        def transceive(self, command, retry=5, wait=None):
            if command == device.CMD_END:
                raise device.DeviceError("活動量計から応答がありません")
            return super().transceive(command, retry)

    FakeTray.slots[b"A"] = FakeMeter("24040001")
    states = []
    w = tray_watch.TrayWatcher(1, b"A", Handler(), lambda no, st, msg, pr: states.append(st))
    tray_cls = device.Tray
    device.Tray = SilentEnd
    try:
        w.start()
        time.sleep(0.6)
        assert w.is_alive() and "gone" not in states and states[-1] == "remove"
    finally:
        w.stop()
        w.join(5)
        device.Tray = tray_cls


def test_late_reply_is_discarded_before_next_command():
    """前の命令への返事が遅れて残っていても、次の命令の返事と取り違えない。"""
    def reply(cmd_byte, status=0):
        body = bytes([8, 0x80 | cmd_byte, 0, 0, 0, 0, status])
        x = 0
        for b in body:
            x ^= b
        return bytes([1]) + body + bytes([x]) + bytes(55)

    class Dev:
        def __init__(self):
            self.queue = [reply(0x0F, 0x64)]       # 遅れて届いた終了の命令への返事
            self.sent = []

        def write(self, data):
            self.sent.append(bytes(data))
            self.queue.append(reply(data[2]))
            return len(data)

        def read(self, size, timeout):
            # 本物の hidapi は timeout 0 だと「来るまでずっと待つ」。ここでは来ないまま待てば失敗にする
            assert timeout > 0 or self.queue, "timeout 0 で返事を待つと止まってしまう"
            return list(self.queue.pop(0)) if self.queue else []

    tray = device.Tray.__new__(device.Tray)
    tray.dev, tray.report_id, tray.last_status = Dev(), 1, None
    tray.recent = __import__("collections").deque(maxlen=20)
    frame = tray.transceive(device.CMD_SETUP, retry=1)
    assert frame[1] == 0x80 and any(r.startswith("late:") for r in tray.recent)


def test_second_app_instance_is_refused(monkeypatch, tmp_path):
    from feedback_app import gui
    monkeypatch.setattr(paths, "output_dir", lambda: tmp_path)
    first = gui._single_instance()
    assert first is not None
    if __import__("sys").platform == "win32":
        assert gui._single_instance() is None       # 同じプロセスでも別の開き方なら取れない
    else:   # flock は同じプロセスなら取れてしまうので、別プロセスで確かめる
        import subprocess, sys
        code = ("import sys; sys.path.insert(0, %r); from feedback_app import paths, gui; "
                "paths.output_dir = lambda: __import__('pathlib').Path(%r); "
                "print(gui._single_instance() is None)") % (str(__import__('pathlib').Path.cwd()), str(tmp_path))
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        assert out.stdout.strip() == "True", out.stderr
    first.close()
    second = gui._single_instance()
    assert second is not None
    second.close()


def test_start_tab_does_not_erase_unextracted_data(fake):
    """測定開始: 未抽出のデータがあれば書き込まない。抽出済み・チェックあり・データなしなら書き込む。"""
    import queue
    from feedback_app import pipeline
    from feedback_app.gui_multi import StartHandler

    writes = []

    class RecTray(FakeTray):
        def transceive(self, command, retry=5, wait=None):
            if command[1] == 0x01 and command[2] & 0xC0:
                writes.append(command)
                return bytes([8, 0x81, 0, 0, 0, 0, 0, 0x89])
            return super().transceive(command, retry)

    class Empty(FakeMeter):
        def info_frame(self):
            return bytes(40)

    device.Tray = RecTray
    handler = StartHandler(SensorLedger(fake / "s.csv"), queue.Queue())

    def run(meter):
        writes.clear()
        tray = RecTray()
        tray.open(b"A")
        FakeTray.slots[b"A"] = meter
        return handler.handle_meter(tray, meter.serial, 1, lambda m: None)

    state, msg = run(FakeMeter("24040001"))
    assert state == "error" and "まだ抽出していません" in msg and writes == []
    pipeline.raw_dir().mkdir(parents=True, exist_ok=True)
    (pipeline.raw_dir() / "24040001_20260601-100000_20260603-100000.csv").write_text("x")
    state, msg = run(FakeMeter("24040001"))
    assert state == "remove" and "測定を開始しました" in msg and len(writes) == 3
    handler.force = True
    assert run(FakeMeter("24040002"))[0] == "remove" and len(writes) == 3
    handler.force = False
    assert run(Empty("24040003"))[0] == "remove" and len(writes) == 3


def test_same_tray_keeps_number_after_replug(fake):
    """挿し直して path が変わっても、同じトレイ (同じ印) なら同じ番号。新しい numbers なら 1 から振り直す。"""
    class KeyedTray(FakeTray):
        keys: dict = {}

        @classmethod
        def find(cls):
            return [{"path": p, "key": cls.keys[p]} for p in sorted(cls.plugged)]

    device.Tray = KeyedTray
    KeyedTray.keys = {b"A": "SER-1", b"B": "SER-2", b"A2": "SER-1"}
    seen = []
    mgr = tray_watch.TrayManager(None, lambda *a: None, on_trays=lambda nums: seen.append(nums))
    numbers = mgr.numbers
    KeyedTray.plugged = {b"A", b"B"}
    mgr.start()
    try:
        _until(lambda: len(mgr.watchers) == 2, 10)
        first = {p: w.tray_no for p, w in mgr.watchers.items()}
        KeyedTray.plugged = {b"A2", b"B"}             # トレイ1 を別の差し口に挿し直した
        _until(lambda: b"A2" in mgr.watchers and b"A" not in mgr.watchers, 10)
        assert mgr.watchers[b"A2"].tray_no == first[b"A"] and len(numbers) == 2
    finally:
        mgr.stop()
    mgr2 = tray_watch.TrayManager(None, lambda *a: None)   # 「つなぎ直す」: 新しい番号表で振り直す
    KeyedTray.plugged = {b"B"}
    mgr2.start()
    try:
        _until(lambda: len(mgr2.watchers) == 1, 10)
        assert mgr2.watchers[b"B"].tray_no == 1
    finally:
        mgr2.stop()


def test_remove_message_stays_while_meter_replies_badly_after_extraction(fake):
    """抽出が済んだ直後に活動量計の応答が乱れても (応答なし・壊れた応答)、「取り外してください」のまま。"""
    class Handler:
        def should_extract(self, serial, tray_no):
            return True, ""

        def extracted(self, raw, tray_no):
            return "抽出完了。取り外してください"

        def failed(self, serial, tray_no, message):
            pass

    class Garbled(FakeTray):
        done = False

        def transceive(self, command, retry=5, wait=None):
            if command == device.CMD_END:
                Garbled.done = True
            elif command == device.CMD_SETUP and Garbled.done and self.slots.get(self.path):
                self.last_status = None
                raise device.DeviceError("応答が壊れています (08 8F 00 00 00 00 64 E3)")
            return super().transceive(command, retry)

    FakeTray.slots[b"A"] = FakeMeter("24040001", days=1)
    states = []
    w = tray_watch.TrayWatcher(1, b"A", Handler(), lambda no, st, msg, pr: states.append((st, msg)))
    tray_cls = device.Tray
    device.Tray = Garbled
    try:
        w.start()
        _until(lambda: Garbled.done, 30)
        time.sleep(0.6)
        assert states[-1][0] == "remove" and "取り外して" in states[-1][1]
        FakeTray.slots[b"A"] = None                     # 外すと空になる
        _until(lambda: states[-1][0] == "empty", 10)
    finally:
        w.stop()
        w.join(5)
        device.Tray = tray_cls


def test_warns_when_latest_records_vanish_after_failed_read(fake):
    """途中で止まった活動量計 (電池切れ間近) は、やり直すと最新の日の記録が 0 に戻る。気づけるように知らせる。"""
    class Shrinking(FakeMeter):
        pos = 100                                   # 今日の 5 分のコマ数

        def info_frame(self):
            f = bytearray(super().info_frame())
            f[12], f[13] = self.pos % 256, self.pos // 256
            return bytes(f)

    meter = Shrinking("21050999", days=1)
    FakeTray.slots[b"A"] = meter
    tray = FakeTray()
    tray.open(b"A")
    first = device.read_after_setup(tray, meter.serial)
    assert first.warning == "" and len(first.days) == 2
    again = device.read_after_setup(tray, meter.serial)        # 同じなら知らせない
    assert again.warning == ""
    meter.pos = 0                                              # 途中で止まって、今日の分が 0 に戻った
    raw = device.read_after_setup(tray, meter.serial)
    assert len(raw.days) == 1 and "06/02 10:00 〜 06/02 18:20" in raw.warning and "電池" in raw.warning


def test_overwrite_mode_reads_days_from_oldest_slot_around_the_ring(fake):
    """「45 日を過ぎたら古い順に消して続ける」で一周したら、いちばん古い日の置き場から順に読む (44 の次は 0)。"""
    class Wrapped(FakeMeter):
        first, today, pos = 40, 2, 12           # 置き場 40〜44, 0, 1, 2 (今日は 1 時間分)

        def info_frame(self):
            f = bytearray(super().info_frame())
            f[6], f[7] = self.first, 0
            f[10], f[11] = self.today, 0
            f[12], f[13] = self.pos, 0
            return bytes(f)

    class SlotTray(FakeTray):
        reads = []

        def transceive(self, command, retry=5, wait=None):
            frame = super().transceive(command, retry, wait)
            address = (command[2] << 16) | (command[3] << 8) | command[4]
            if command[1] == 0x01 and address >= device.DATA_ADDRESS:
                SlotTray.reads.append((address, command[5]))
                slot = (address - device.DATA_ADDRESS) // DAY_BYTES
                return frame[:6] + bytes([slot]) * command[5] + frame[6 + command[5]:]
            return frame

    meter = Wrapped("21050998")
    FakeTray.slots[b"A"] = meter
    tray = SlotTray()
    tray.open(b"A")
    info = device.read_info(tray)
    assert info.data_days == 8 and info.end == datetime(2026, 6, 8, 11, 0)
    raw = device.read_after_setup(tray, meter.serial)
    assert [d[0] for d in raw.days] == [40, 41, 42, 43, 44, 0, 1, 2]
    assert all(len(set(d)) == 1 for d in raw.days) and raw.end == datetime(2026, 6, 8, 11, 0)
    assert all(size <= device.READ_CHUNK for _, size in SlotTray.reads)

    # 一周していなければ、今までどおり置き場 0 から続けて読む (読むアドレスも同じ)
    meter.first, meter.today, meter.pos = 0, 2, 12
    SlotTray.reads = []
    raw = device.read_after_setup(tray, meter.serial)
    assert [d[0] for d in raw.days] == [0, 1, 2] and raw.end == datetime(2026, 6, 3, 11, 0)
    spans = sorted(SlotTray.reads)
    assert spans[0][0] == device.DATA_ADDRESS and all(a + n == b for (a, n), (b, _) in zip(spans, spans[1:]))
    assert spans[-1][0] + spans[-1][1] == device.DATA_ADDRESS + 3 * DAY_BYTES


def test_tray_tag_is_last_six_of_usb_serial():
    """画面でトレイに添える目印はシリアル番号の末尾 6 桁。シリアル番号が無いトレイ (Windows の & 入りの番号や path) は空。"""
    assert device.tray_tag({"serial_number": "BC007F833A", "key": "BC007F833A"}) == "7F833A"
    assert device.tray_tag({"key": "USB\\VID_0590&PID_0094\\BC00620FAD"}) == "620FAD"
    assert device.tray_tag({"key": "USB\\VID_0590&PID_0094\\5&2C3A1B&0&3"}) == ""
    assert device.tray_tag({"key": b"\\\\?\\hid#vid_0590&pid_0094#7&1&0&0000#{4d1e55b2}"}) == ""
    assert device.tray_tag({"serial_number": "", "key": "DevSrvsID:4296765737"}) == ""


def test_manager_reports_tray_tags(fake):
    """トレイが増減したときの知らせは 番号 → 目印。"""
    class SerialTray(FakeTray):
        @classmethod
        def find(cls):
            return [{"path": p, "key": p.decode(), "serial_number": p.decode()} for p in sorted(cls.plugged)]

    device.Tray = SerialTray
    seen = []
    mgr = tray_watch.TrayManager(None, lambda *a: None, on_trays=lambda trays: seen.append(trays))
    SerialTray.plugged = {b"BC007F833A", b"BC007FAD9C"}
    mgr.start()
    try:
        _until(lambda: seen and len(seen[-1]) == 2, 10)
        assert sorted(seen[-1].values()) == ["7F833A", "7FAD9C"] and sorted(seen[-1]) == [1, 2]
    finally:
        mgr.stop()
