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
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Callable

from .rawdata import DAY_BYTES, RawFile

VENDOR_ID = 0x0590
PRODUCT_ID = 0x0094
REPORT_SIZE = 63         # レポートID を除いたレポートの長さ (記述子の Report Count 0x3F。ID 込みで 64 バイト)
READ_CHUNK = 54          # 1 回の読み出しの最大 (これより大きいと 64 バイトのレポートに入らない。108 は実機で 0x6D エラー)
DATA_ADDRESS = 0x1000    # 計測データの先頭アドレス (1 日分ずつ 45 日分の置き場がある)
RING_DAYS = 45           # 日の置き場の数。「45 日を過ぎたら古い順に消して続ける」では、置き場を回して使う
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


WRITE_FLAG = 0xC0          # 書き込みのとき、アドレスの上位バイトに付ける印 (読み出しは 0x00)


def cmd_write(address: int, data: bytes) -> bytes:
    """活動量計のメモリに書き込む命令 (読み出しの命令にアドレスの印とデータを足した形)。"""
    return _with_xor([6 + len(data) + 2, 0x01, WRITE_FLAG | ((address >> 16) & 0x3F), (address >> 8) & 0xFF,
                      address & 0xFF, len(data), *data, 0x00, 0x00])


def _with_sum(values: list[int]) -> bytes:
    """14 バイトの設定の後ろに、合計とその反転 (1 バイトずつ) を付けて 16 バイトにする。"""
    total = sum(values) & 0xFF
    return bytes(values + [total, total ^ 0xFF])


SETTING_START_ADDRESS = 0x09F0   # 0 を書くと計測をやり直す
TIME_ADDRESS = 0x0800            # 時刻
SETTING_ADDRESS = 0x0810         # 記録方式・表示など
MEMORY_STOP_AT_45_DAYS = 0       # 45 日で計測を止める
MEMORY_OVERWRITE = 1             # 45 日を過ぎたら古い順に消して続ける


def time_block(now: datetime) -> bytes:
    """時刻の設定。秒は 0、続く 4・9・0 は固定値 (9 は日本時間の +9 時間と思われる)。"""
    return _with_sum([now.year & 0xFF, now.year >> 8, now.month, now.day, now.hour, now.minute, 0,
                      4, 9, 0, 0xFF, 0xFF, 0xFF, 0xFF])


def setting_block(memory_type: int) -> bytes:
    """記録方式と表示。表示は「時刻・歩数・METs」(1)、気圧・Bluetooth・ブザーは使わない (0)。"""
    return _with_sum([memory_type, 1, 0, 0, 0] + [0xFF] * 9)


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
    return [t["path"] for t in windows_trays()]


def windows_trays() -> list[dict]:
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
    paths = sorted({p for p in buf[:size.value].split("\x00") if p and wanted in p.lower()})
    return [{"path": p.encode("utf-8"), "key": _windows_usb_id(cfgmgr, p)} for p in paths]


TAG_DIGITS = 6


def tray_tag(info: dict) -> str:
    """画面でトレイ番号に添える目印: USB のシリアル番号の末尾 6 桁 (本体に印字は無いので、必要なら自分で書いておく)。

    Mac などは hidapi の serial_number。Windows は機器の ID (USB\\VID_…&PID_…\\シリアル番号) の最後の部分。
    シリアル番号を持たないトレイでは、Windows がその部分に & 入りの番号を作るので使わない。読めなければ ""。
    """
    serial = info.get("serial_number") or ""
    key = info.get("key")
    if not serial and isinstance(key, str) and key.upper().startswith("USB\\"):
        last = key.rsplit("\\", 1)[-1]
        serial = "" if "&" in last else last
    return serial[-TAG_DIGITS:]


def _windows_usb_id(cfgmgr, interface_path: str) -> str:
    """HID の path から、親の USB 機器の ID (USB\\VID_…&PID_…\\シリアル番号) を Windows の機器一覧で引く。

    トレイと通信はしない。シリアル番号を持つトレイなら、どの差し口に挿し直しても同じ ID になる。読めなければ ""。
    """
    import ctypes
    try:
        body = interface_path[4:] if interface_path.startswith("\\\\?\\") else interface_path
        instance = "\\".join(body.split("#")[:3])           # HID\VID_0590&PID_0094\9&...&0000
        node, parent = ctypes.c_ulong(), ctypes.c_ulong()
        if cfgmgr.CM_Locate_DevNodeW(ctypes.byref(node), ctypes.c_wchar_p(instance), 0) != 0:
            return ""
        if cfgmgr.CM_Get_Parent(ctypes.byref(parent), node, 0) != 0:
            return ""
        buf = ctypes.create_unicode_buffer(512)
        if cfgmgr.CM_Get_Device_IDW(parent, buf, 512, 0) != 0:
            return ""
        return buf.value
    except Exception as e:
        log.debug("USB の ID を読めません: %s", e)
        return ""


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
        """つながっている USB 通信トレイ (1台につき1つ。差し口ごとに path が違う)。

        key はトレイを見分ける印 (USB のシリアル番号など。挿し直しても変わらない)。分からなければ path。
        """
        if sys.platform == "win32":
            try:
                return [{"path": t["path"], "key": t["key"] or t["path"]} for t in windows_trays()]
            except Exception as e:  # 念のため、hidapi の探し方に戻す
                log.warning("Windows の機器一覧を読めません。hidapi で探します: %s", e)
        import hid
        found, seen = [], set()
        for info in hid.enumerate(VENDOR_ID, PRODUCT_ID):
            if info.get("usage_page") not in (None, 0, 0xFF00) or info["path"] in seen:
                continue
            seen.add(info["path"])
            info["key"] = info.get("serial_number") or info["path"]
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
            raise DeviceError("USB 通信トレイが見つかりません。パソコンに挿してから、もう一度ボタンを押してください。")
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
                # 待ち時間は 1 ミリ秒。0 を渡すと「返事が来るまでずっと待つ」になり、止まってしまう
                data = bytes(self.dev.read(REPORT_SIZE + 1, 1))
            except Exception:
                return
            if not data:
                return
            self.recent.append(f"late: {_hex(data[:16])}")

    def transceive(self, command: bytes, retry: int = RETRY, wait: float | None = None) -> bytes:
        """命令を送り、応答フレーム (先頭が長さ) を返す。

        wait: 送ってから読みに行くまで待つ秒数 (省略すると WAIT_BEFORE_READ)。読むときは返事が届くまで待つので、
        計測データの読み出しでは 0 にする (実機で 1 回 107 → 53 ミリ秒、600 回続けても失敗なし・同じデータ)。
        """
        last_error = "応答がありません"
        for attempt in range(retry):
            self._discard_late_replies()
            report = bytes([self.report_id]) + command + bytes(REPORT_SIZE - len(command))
            self.recent.append(f"send: {_hex(command)}")
            if self.dev.write(report) < 0:
                raise DeviceError("USB 通信トレイへの送信に失敗しました。")
            time.sleep(WAIT_BEFORE_READ if wait is None else wait)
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


class MeterInfo:
    """活動量計に入っている計測の範囲。start が None なら計測データなし。"""

    def __init__(self, start: datetime | None, end: datetime | None, data_days: int):
        self.start, self.end, self.data_days = start, end, data_days

    @property
    def has_data(self) -> bool:
        return self.start is not None and self.data_days > 0


def _parse_info(res: bytes) -> tuple[datetime | None, datetime | None, int, int]:
    """計測の情報 (INFO_ADDRESS から 0x20 バイト) を読み解く。(開始, 終わり, 日数, いちばん古い日の置き場) を返す。

    中身 (応答の 6 バイト目から、2 バイトずつ下位が先):
      いちばん古い日の置き場 / その日の 5 分のコマ / 今日の置き場 / 今日の 5 分のコマ / … / 計測開始日時 (16 バイト目から)
    置き場は 0〜44 を回して使うので、今日の置き場がいちばん古い日より小さければ一周している。
    計測開始日時は、いちばん古い日の始まり。今日のコマが 0 なら、今日の分はまだ無い。
    """
    year = res[23] * 256 + res[22]
    try:
        start = datetime(year, res[24], res[25], res[26], res[27], res[28])
    except ValueError:
        return None, None, 0, 0
    first_slot = res[7] * 256 + res[6]
    today_slot = res[11] * 256 + res[10]
    pos5min = res[13] * 256 + res[12]
    if first_slot >= RING_DAYS or today_slot >= RING_DAYS:
        raise DeviceError(f"活動量計の記録の位置が読み取れません ({first_slot}, {today_slot})")
    full_days = (today_slot - first_slot) % RING_DAYS
    end = start + timedelta(days=full_days, minutes=5 * pos5min)
    return start, end, full_days + (1 if pos5min > 0 else 0), first_slot


def read_info(tray: "Tray") -> MeterInfo:
    """計測開始日時と日数を読む (準備命令のあとに使う。中身は変えない)。"""
    start, end, data_days, _ = _parse_info(_require(tray.transceive(cmd_read(INFO_ADDRESS, 0x20)), 29))
    return MeterInfo(start, end, data_days)


def wait_for_safe_time(now: Callable[[], datetime] = datetime.now, on_wait: Callable[[int], None] | None = None,
                       sleep: Callable[[float], None] = time.sleep) -> None:
    """毎時 59 分 49 秒〜0 分の間は書き込まない (時の変わり目と重なると時刻がずれるおそれがあるため)。"""
    t = now()
    if t.minute == 59 and t.second >= 49:
        wait = 60 - t.second + 1
        if on_wait:
            on_wait(wait)
        sleep(wait)


def start_measurement(tray: "Tray", memory_type: int, now: datetime | None = None) -> datetime:
    """準備命令が通ったあとの活動量計に、時刻と計測設定を書き込んで計測をやり直させる。

    活動量計の中の前の計測データは読めなくなる。書き込んだ時刻 (秒は 0) を返す。
    """
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    tray.transceive(cmd_write(SETTING_START_ADDRESS, bytes([0])))
    tray.transceive(cmd_write(TIME_ADDRESS, time_block(now)))
    tray.transceive(cmd_write(SETTING_ADDRESS, setting_block(memory_type)))
    tray.transceive(CMD_END)
    time.sleep(1.0)   # 活動量計が設定を仕上げる間
    log.info("測定開始を書き込み: %s (記録方式 %d)", now, memory_type)
    return now


_seen_end: dict[tuple[str, datetime], datetime] = {}   # (シリアル番号, 計測開始) → このアプリで読んだ最も新しい終わり
_seen_lock = threading.Lock()


def _check_shrunk(serial: str, start: datetime, end: datetime) -> str:
    """前に読んだときより記録の終わりが早くなっていたら、その知らせを返す。

    電池が少ない活動量計は、読み込みの途中で止まることがある。止まったあとは、最新の日 (前日の計測開始時刻から)
    の記録が 0 に戻ってしまう。アプリでは取り戻せないので、気づけるように知らせる。
    """
    with _seen_lock:
        before = _seen_end.get((serial, start))
        if before is None or end > before:
            _seen_end[(serial, start)] = end
        if before is None or end >= before:
            return ""
    return (f"センサ {serial}: {end:%m/%d %H:%M} 〜 {before:%m/%d %H:%M} の記録が活動量計に残っていません "
            f"(読み込みの途中で活動量計が止まったため。電池が少ないおそれがあります)")


def read_after_setup(tray: "Tray", serial: str,
                     on_progress: Callable[[int, int], None] | None = None,
                     on_info: Callable[[str, datetime, datetime], None] | None = None) -> RawFile:
    """準備命令が通ったあとの活動量計から、計測データを最後まで読んで通信を終える。"""
    # 計測開始日時・日数
    start, end, data_days, first_slot = _parse_info(_require(tray.transceive(cmd_read(INFO_ADDRESS, 0x20)), 29))
    if start is None:
        raise DeviceError("活動量計に計測データがないか、計測開始日時が読み取れません。")
    if data_days <= 0:
        raise DeviceError("活動量計に計測データがありません。")
    log.info("活動量計 %s: %s 〜 %s (%d 日分)", serial, start, end, data_days)
    warning = _check_shrunk(serial, start, end)
    if warning:
        log.warning("%s", warning)
    if on_info:
        on_info(serial, start, end)

    # 計測データ (いちばん古い日の置き場から 1 日分ずつ。最後の置き場の次は最初の置き場)
    total = data_days * DAY_BYTES
    memory = bytearray()
    for day in range(data_days):
        address = DATA_ADDRESS + (first_slot + day) % RING_DAYS * DAY_BYTES
        for offset in range(0, DAY_BYTES, READ_CHUNK):
            size = min(READ_CHUNK, DAY_BYTES - offset)
            res = _require(tray.transceive(cmd_read(address + offset, size), wait=0), 6 + size)
            memory += res[6:6 + size]
            if on_progress:
                on_progress(len(memory), total)

    tray.transceive(CMD_END)
    log.info("抽出完了: %s %d バイト", serial, total)
    days = [bytes(memory[i:i + DAY_BYTES]) for i in range(0, total, DAY_BYTES)]
    return RawFile(serial, start, end, datetime.now().replace(microsecond=0), days, warning)
