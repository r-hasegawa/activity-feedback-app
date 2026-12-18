"""USB 通信トレイを使った活動量計からのデータ抽出。

USB 通信トレイは USB HID 機器 (VID 0x0590 / PID 0x0094)。通信の仕組み:
  - 64 バイトの HID レポート (送信 ID 2 / 受信 ID 1) に、活動量計への命令を入れて送る
  - 応答も 64 バイトのレポートで、先頭 (レポートID の後) が「長さ, 応答コード, ...」の応答フレーム
  - 応答は 長さ, 0x80|命令番号, アドレス3バイト, サイズ, データ(サイズ分), 状態, XOR
    状態 0 が成功。失敗時はデータなしで状態にエラーコード (0x65: 活動量計が見つからない)
    (実機で確認: 準備命令の応答 18 80 00 00 00 10 [16バイト] 00 DA)
  - 読み出しは 1 回 54 バイトまで

複数のトレイは差し口ごとに別の機器として見えるので、それぞれ開いて同時に使える (tray_watch.py)。
"""
from __future__ import annotations

import logging
import sys
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Callable

from .rawdata import DAY_BYTES, RawFile

VENDOR_ID = 0x0590
PRODUCT_ID = 0x0094
REPORT_SIZE = 63         # レポートID を除いたレポートの長さ (記述子の Report Count 0x3F。ID 込みで 64 バイト)
READ_CHUNK = 54          # 1 回の読み出しの最大 (これより大きいと 64 バイトのレポートに入らない)
DATA_ADDRESS = 0x1000    # 計測データの先頭アドレス
INFO_ADDRESS = 0x0850    # 計測開始日時などの情報
RESPONSE_TIMEOUT_MS = 2000
RETRY = 5
# 命令の間の待ち時間。待たずに次の命令を送ると、トレイが 0xD1 を返し続ける状態になる
# (USB を挿し直すまで戻らない)
WAIT_AFTER_SETUP = 0.5   # 準備命令のあと
WAIT_BEFORE_READ = 0.1   # 送信してから応答を読むまで

log = logging.getLogger(__name__)


class DeviceError(Exception):
    """抽出に失敗したとき。メッセージは画面にそのまま出す。"""


def _with_xor(command: list[int]) -> bytes:
    """最後の1バイトを、それより前のバイトの XOR にする。"""
    x = 0
    for b in command[:-1]:
        x ^= b
    command[-1] = x
    return bytes(command)


CMD_SETUP = _with_xor([0x08, 0x00, 0x00, 0x00, 0x00, 0x10, 0x00, 0x00])  # 08 00 00 00 00 10 00 18
CMD_END = _with_xor([0x08, 0x0F, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])    # 08 0F 00 00 00 00 00 07
CMD_ABORT = _with_xor([0x08, 0x0F, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00])  # 08 0F FF FF FF 00 00 F8


def cmd_read(address: int, size: int) -> bytes:
    return _with_xor([0x08, 0x01, (address >> 16) & 0x3F, (address >> 8) & 0xFF, address & 0xFF, size, 0x00, 0x00])


def _hex(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


def prepare() -> None:
    """hidapi をメインスレッドで読み込んでおく (アプリの起動時に呼ぶ)。

    macOS の hidapi は、最初に読み込んだスレッドに USB の見張りを結びつけ、終了時にそこで後片付けをする。
    トレイの見張りや抽出のスレッドで初めて読み込むと、終了時にはそのスレッドが無く、アプリが落ちる。
    """
    try:
        import hid  # noqa: F401
    except ImportError:
        pass  # 抽出するときに「見つかりません」と伝える


def windows_tray_paths() -> list[bytes]:
    """Windows: つながっている USB 通信トレイの path を、トレイと通信せずに得る。

    hidapi の enumerate は Windows では機器ごとに名前やメーカーを問い合わせる。
    数秒おきに探すと、活動量計とやり取りしているトレイを待たせて通信が失敗したり、
    返事を待つ間アプリ全体が止まったりするため、Windows の機器一覧 (cfgmgr32) から path だけを読む。
    path の形は hidapi と同じ (…HID#VID_0590&PID_0094#…#{4d1e55b2-…})。
    """
    import ctypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                    ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

    hid_guid = GUID(0x4D1E55B2, 0xF16F, 0x11CF, (ctypes.c_ubyte * 8)(0x88, 0xCB, 0x00, 0x11, 0x11, 0x00, 0x00, 0x30))
    cfgmgr = ctypes.WinDLL("cfgmgr32")
    CR_SUCCESS, CR_BUFFER_SMALL, PRESENT = 0, 0x1A, 0   # PRESENT: 今つながっている機器だけ
    for _ in range(5):   # 一覧の大きさを聞いてから読む間に機器が増えたら、読み直す
        size = ctypes.c_ulong(0)
        cr = cfgmgr.CM_Get_Device_Interface_List_SizeW(ctypes.byref(size), ctypes.byref(hid_guid), None, PRESENT)
        if cr != CR_SUCCESS:
            raise OSError(f"CM_Get_Device_Interface_List_SizeW: {cr:#x}")
        buf = ctypes.create_unicode_buffer(size.value)
        cr = cfgmgr.CM_Get_Device_Interface_ListW(ctypes.byref(hid_guid), None, buf, size.value, PRESENT)
        if cr == CR_SUCCESS:
            break
        if cr != CR_BUFFER_SMALL:
            raise OSError(f"CM_Get_Device_Interface_ListW: {cr:#x}")
    else:
        raise OSError("機器の一覧を読めません")
    wanted = f"vid_{VENDOR_ID:04x}&pid_{PRODUCT_ID:04x}"
    paths = [p for p in buf[:size.value].split("\x00") if p]
    return sorted({p.encode("utf-8") for p in paths if wanted in p.lower()})


class Tray:
    """USB 通信トレイとの送受信。"""

    def __init__(self):
        try:
            import hid  # hidapi
        except ImportError as e:
            raise DeviceError("USB 通信用のライブラリ (hidapi) が見つかりません") from e
        self._hid = hid
        self.dev = None
        self.report_id = 0
        self.last_status = None
        # 直近の送受信。ふだんはログに出さず、失敗したときだけ書き出す
        self.recent: deque[str] = deque(maxlen=20)

    @staticmethod
    def find() -> list[dict]:
        """つながっている USB 通信トレイ (1台につき1つ。差し口ごとに path が違う)。"""
        if sys.platform == "win32":
            try:
                return [{"path": p} for p in windows_tray_paths()]
            except Exception as e:  # 念のため、hidapi の探し方に戻す
                log.warning("Windows の機器一覧を読めません。hidapi で探します: %s", e)
        import hid
        found, seen = [], set()
        for info in hid.enumerate(VENDOR_ID, PRODUCT_ID):
            if info.get("usage_page") not in (None, 0, 0xFF00) or info["path"] in seen:
                continue
            seen.add(info["path"])
            found.append(info)
        return found

    @classmethod
    def find_path(cls, path: bytes) -> bool:
        """その差し口のトレイが今もつながっているか。"""
        try:
            return any(f["path"] == path for f in cls.find())
        except Exception:
            return False

    def open(self, path: bytes | None = None) -> None:
        """path を指定しなければ、見つかった最初のトレイを開く。"""
        found = self.find()
        if not found:
            raise DeviceError("USB 通信トレイが見つかりません。USB ケーブルの接続を確認してください。")
        info = next((f for f in found if f["path"] == path), None) if path else found[0]
        if info is None:
            raise DeviceError("USB 通信トレイが外されました。USB ケーブルの接続を確認してください。")
        log.info("USB 通信トレイ: %s", {k: info.get(k) for k in ("path", "product_string", "release_number", "usage_page", "usage")})
        dev = self._hid.device()
        try:
            dev.open_path(info["path"])
        except OSError as e:
            raise DeviceError(f"USB 通信トレイを開けません。ほかのアプリが使っていないか確認してください。({e})") from e
        self.dev = dev
        self.report_id = self._detect_report_id()

    def _detect_report_id(self) -> int:
        """送信 (Output) レポートの Report ID。記述子に無ければ 0 (番号なし)。

        USB 通信トレイは 受信(Input)=1 / 送信(Output)=2 / Feature=3。送信には Output の ID を使う。
        """
        try:
            desc = bytes(self.dev.get_report_descriptor())
        except Exception as e:  # 古い hidapi など
            log.warning("report descriptor を読めません: %s", e)
            return 0
        log.debug("report descriptor: %s", _hex(desc))
        current_id = 0
        i = 0
        while i < len(desc):
            prefix = desc[i]
            size = (0, 1, 2, 4)[prefix & 0x03]
            tag = prefix & 0xFC
            if tag == 0x84 and size >= 1:    # Report ID
                current_id = desc[i + 1]
            elif tag == 0x90:                # Output
                return current_id
            i += 1 + size
        return current_id

    def close(self) -> None:
        if self.dev is not None:
            try:
                self.dev.close()
            finally:
                self.dev = None

    def _discard_late_replies(self) -> None:
        """前の命令への返事が遅れて届いて残っていたら捨てる (次の命令の返事と取り違えないように)。"""
        for _ in range(8):
            try:
                data = bytes(self.dev.read(REPORT_SIZE + 1, 0))
            except Exception:
                return
            if not data:
                return
            self.recent.append(f"late: {_hex(data[:16])}")

    def transceive(self, command: bytes, retry: int = RETRY) -> bytes:
        """命令を送り、応答フレーム (先頭が長さ) を返す。"""
        last_error = "応答がありません"
        for attempt in range(retry):
            self._discard_late_replies()
            report = bytes([self.report_id]) + command + bytes(REPORT_SIZE - len(command))
            self.recent.append(f"send: {_hex(command)}")
            if self.dev.write(report) < 0:
                raise DeviceError("USB 通信トレイへの送信に失敗しました。")
            time.sleep(WAIT_BEFORE_READ)
            data = bytes(self.dev.read(REPORT_SIZE + 1, RESPONSE_TIMEOUT_MS))
            self.recent.append(f"recv: {_hex(data[:48])}")
            if not data:
                last_error = "活動量計から応答がありません"
                continue
            if self.report_id:  # 番号付きレポートなら先頭は受信用の ID (このトレイは 1)
                data = data[1:]
            length = data[0]
            if length < 2 or length > len(data):
                last_error = f"応答の形式が想定と違います ({_hex(data[:8])})"
                continue
            frame = data[:length]
            x = 0
            for b in frame[:-1]:
                x ^= b
            if x != frame[-1] or frame[1] != (0x80 | command[1]):
                last_error = f"応答が壊れています ({_hex(frame[:8])})"
                continue
            status = frame[-2]
            self.last_status = status
            if status != 0:  # 0x65: 活動量計が見つからない
                last_error = ("活動量計が見つかりません。通信トレイの上にのせてください。" if status == 0x65
                              else f"活動量計との通信でエラーが発生しました (コード 0x{status:02X})")
                if status == 0xD1:
                    raise DeviceError("通信トレイがエラー状態です。通信トレイの USB を挿し直してから、もう一度やり直してください。")
                time.sleep(0.3)
                continue
            return frame
        raise DeviceError(last_error)


def _require(frame: bytes, length: int) -> bytes:
    if len(frame) < length:
        raise DeviceError(f"活動量計からの応答が短すぎます ({len(frame)} / {length} バイト)")
    return frame


WAIT_FOR_METER_SEC = 60
NOT_READY = (0x65, 0x72)  # 0x65: 活動量計が見つからない / 0x72: 直前の通信の直後などでまだ応じない (置き直すと直る)


def _wait_for_meter(tray: "Tray", on_waiting: Callable[[], None] | None) -> bytes:
    deadline = time.time() + WAIT_FOR_METER_SEC
    while True:
        try:
            return tray.transceive(CMD_SETUP, retry=1)
        except DeviceError as e:
            if tray.last_status not in NOT_READY or time.time() > deadline:
                if tray.last_status in NOT_READY:
                    raise DeviceError("活動量計が見つかりません。通信トレイの上にのせ直してから、もう一度やり直してください。") from e
                raise
            if on_waiting:
                on_waiting()
            time.sleep(0.5)


def _abort(tray: "Tray") -> None:
    try:
        tray.transceive(CMD_ABORT, retry=1)
    except Exception:
        pass


def parse_serial(setup_frame: bytes) -> str:
    res = _require(setup_frame, 18)
    return f"{res[12]:02d}{res[13] & 0x0F:02d}{res[16] * 256 + res[17]:04d}"


def read_serial(path: bytes | None = None, on_waiting: Callable[[], None] | None = None) -> str:
    """トレイに置いた活動量計のシリアル番号だけを読む (センサの登録用。数秒で終わる)。"""
    tray = Tray()
    tray.open(path)
    try:
        serial = parse_serial(_wait_for_meter(tray, on_waiting))
        time.sleep(WAIT_AFTER_SETUP)
        tray.transceive(CMD_END)
        return serial
    except Exception as e:
        log.warning("シリアル番号の読み取り失敗: %s\n直近の送受信:\n  %s", e, "\n  ".join(tray.recent))
        _abort(tray)
        raise
    finally:
        tray.close()


def download(on_progress: Callable[[int, int], None] | None = None,
             on_info: Callable[[str, datetime, datetime], None] | None = None,
             on_waiting: Callable[[], None] | None = None,
             path: bytes | None = None) -> RawFile:
    """トレイに置いた活動量計からデータを抽出する。path で使うトレイを選ぶ (省略すると最初のトレイ)。"""
    tray = Tray()
    tray.open(path)
    try:
        # 準備 (シリアル番号)。活動量計が見つかるまで繰り返す
        serial = parse_serial(_wait_for_meter(tray, on_waiting))
        time.sleep(WAIT_AFTER_SETUP)
        return read_after_setup(tray, serial, on_progress, on_info)
    except Exception as e:
        log.warning("抽出失敗: %s\n直近の送受信:\n  %s", e, "\n  ".join(tray.recent))
        _abort(tray)
        raise
    finally:
        tray.close()


def read_after_setup(tray: "Tray", serial: str,
                     on_progress: Callable[[int, int], None] | None = None,
                     on_info: Callable[[str, datetime, datetime], None] | None = None) -> RawFile:
    """準備命令が通ったあとの活動量計から、計測データを最後まで読んで通信を終える。"""
    # 計測開始日時・日数
    res = _require(tray.transceive(cmd_read(INFO_ADDRESS, 0x20)), 29)
    year = res[23] * 256 + res[22]
    try:
        start = datetime(year, res[24], res[25], res[26], res[27], res[28])
    except ValueError as e:
        raise DeviceError("活動量計に計測データがないか、計測開始日時が読み取れません。") from e
    full_days = res[11] * 256 + res[10]
    pos5min = res[13] * 256 + res[12]
    end = start + timedelta(days=full_days, minutes=5 * pos5min)
    data_days = full_days + (1 if pos5min > 0 else 0)
    if data_days <= 0:
        raise DeviceError("活動量計に計測データがありません。")
    log.info("活動量計 %s: %s 〜 %s (%d 日分)", serial, start, end, data_days)
    if on_info:
        on_info(serial, start, end)

    # 計測データ
    total = data_days * DAY_BYTES
    memory = bytearray()
    address = DATA_ADDRESS
    while len(memory) < total:
        size = min(READ_CHUNK, total - len(memory))
        res = _require(tray.transceive(cmd_read(address, size)), 6 + size)
        memory += res[6:6 + size]
        address += size
        if on_progress:
            on_progress(len(memory), total)

    tray.transceive(CMD_END)
    log.info("抽出完了: %s %d バイト", serial, total)
    days = [bytes(memory[i:i + DAY_BYTES]) for i in range(0, total, DAY_BYTES)]
    return RawFile(serial, start, end, datetime.now().replace(microsecond=0), days)
