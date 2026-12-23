"""USB 通信トレイの見張り: つながっているトレイ1台ごとに見張り役 (スレッド) を立て、
活動量計が置かれたら抽出し、外されるのを待って次に備える。トレイの抜き差しにも追従する。

見張り役は、置かれた活動量計のシリアル番号を handler.should_extract(serial, tray_no) に渡して
抽出するかどうかを聞き、抽出できたら handler.extracted(raw, tray_no) を呼ぶ。
トレイの様子は on_state(tray_no, state, message, progress) で知らせる (どれも見張り役のスレッドから呼ばれる)。

state:
  "empty"    活動量計なし (置いてください)
  "reading"  抽出中 (progress 0〜1)
  "remove"   終わったので取り外し待ち (message に理由)
  "error"    失敗 (message。置き直せばやり直す)
  "gone"     トレイが外された
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Protocol

from . import device
from .rawdata import RawFile

log = logging.getLogger(__name__)

POLL_SEC = 0.8          # 活動量計が置かれたか・外されたかを見る間隔
SCAN_SEC = 2.0          # トレイの抜き差しを見る間隔
NOT_READY_SEC = 20.0    # 0x72 (置いてあるが応じない) がこれだけ続いたら「置き直して」と出す。
                        # 置いた直後や起動直後は 10 秒ほど応じないことがある (実機のログより)
MAX_FAILURES = 2        # 同じ活動量計で続けて失敗したら、取り外すまで再挑戦しない


class Handler(Protocol):
    def should_extract(self, serial: str, tray_no: int) -> tuple[bool, str]: ...
    def extracted(self, raw: RawFile, tray_no: int) -> str: ...
    def failed(self, serial: str, tray_no: int, message: str) -> None: ...


StateCallback = Callable[[int, str, str, float], None]


class TrayWatcher(threading.Thread):
    def __init__(self, tray_no: int, path: bytes, handler: Handler, on_state: StateCallback):
        super().__init__(name=f"tray{tray_no}", daemon=True)
        self.tray_no, self.path, self.handler, self.on_state = tray_no, path, handler, on_state
        self.stop_event = threading.Event()
        self.busy = False          # 抽出中
        self._last = None

    def _state(self, state: str, message: str = "", progress: float = 0.0, force: bool = False):
        if force or (state, message) != self._last:
            self._last = (state, message)
            self.on_state(self.tray_no, state, message, progress)

    def stop(self):
        self.stop_event.set()

    def _end(self, tray):
        """活動量計との通信を終える。返事が来なくても見張りは続ける (外された・済んだ活動量計ではよくある)。"""
        try:
            tray.transceive(device.CMD_END, retry=1)
        except device.DeviceError as e:
            log.debug("トレイ%d: 終了の命令に返事なし: %s", self.tray_no, e)

    def run(self):
        tray = device.Tray()
        try:
            tray.open(self.path)
        except device.DeviceError as e:
            self._state("gone", str(e))
            return
        log.info("トレイ%d の見張りを開始", self.tray_no)
        self._state("wait", "トレイの様子を確かめています…")
        done_serial = None        # 抽出が終わって、まだ外されていない活動量計
        failures: dict[str, int] = {}
        not_ready_since = None
        try:
            while not self.stop_event.is_set():
                tray.last_status = None
                try:
                    frame = tray.transceive(device.CMD_SETUP, retry=1)
                except device.DeviceError as e:
                    status = tray.last_status
                    if status == 0x65:                    # 活動量計なし
                        done_serial, not_ready_since = None, None
                        failures.clear()
                        self._state("empty")
                    elif status == 0x72:                  # 置いてあるが応じない
                        if done_serial is None:
                            not_ready_since = not_ready_since or time.time()
                            if time.time() - not_ready_since <= NOT_READY_SEC:
                                self._state("wait", "活動量計の応答を待っています…")
                            else:
                                self._state("error", "活動量計が応答しません。抽出が済んだものなら取り外し、"
                                                     "まだなら置き直してください。")
                    elif status is None and not device.Tray.find_path(self.path):
                        raise                                # トレイが外された
                    elif done_serial is not None and status != 0xD1:
                        pass    # 抽出が済んだ直後の活動量計は、しばらく応答が乱れる。「取り外してください」のままにする
                    else:
                        self._state("error", str(e))
                        if status == 0xD1:
                            self.stop_event.wait(3)
                    self.stop_event.wait(POLL_SEC)
                    continue

                not_ready_since = None
                serial = device.parse_serial(frame)
                if serial == done_serial or failures.get(serial, 0) >= MAX_FAILURES:
                    self._end(tray)
                    self.stop_event.wait(POLL_SEC)
                    continue

                writer = self.handler.writer() if hasattr(self.handler, "writer") else None
                if writer is not None:                 # 「測定開始」タブ: 抽出せずに設定を書き込む
                    self.busy = True
                    self._state("reading", f"{serial} を確かめています", 0.3, force=True)
                    try:
                        time.sleep(device.WAIT_AFTER_SETUP)
                        state, message = writer.handle_meter(
                            tray, serial, self.tray_no, lambda m: self._state("reading", m, 0.6, force=True))
                    except device.DeviceError as e:
                        log.warning("トレイ%d: %s への書き込み失敗: %s\n直近の送受信:\n  %s", self.tray_no, serial, e,
                                    "\n  ".join(tray.recent))
                        device._abort(tray)
                        failures[serial] = failures.get(serial, 0) + 1
                        msg = (f"{serial} への書き込みに失敗しました ({e})。"
                               + ("取り外して、置き直してください。" if failures[serial] >= MAX_FAILURES else "もう一度試します。"))
                        self._state("error", msg)
                        self.stop_event.wait(1.5)
                        continue
                    finally:
                        self.busy = False
                    done_serial = serial
                    failures.pop(serial, None)
                    self._state(state, message, 1.0 if state == "remove" else 0.0, force=True)
                    continue

                ok, reason = self.handler.should_extract(serial, self.tray_no)
                if not ok:
                    time.sleep(device.WAIT_AFTER_SETUP)
                    self._end(tray)
                    done_serial = serial
                    self._state("remove", reason)
                    continue

                self.busy = True
                self._state("reading", f"{serial} を抽出中", 0.0, force=True)
                time.sleep(device.WAIT_AFTER_SETUP)
                last_pct = [-1]

                def progress(done, total):
                    pct = done * 100 // total
                    if pct != last_pct[0]:
                        last_pct[0] = pct
                        if hasattr(self.handler, "progress"):
                            self.handler.progress(serial, done / total)
                        self._state("reading", f"{serial} を抽出中", done / total, force=True)

                try:
                    raw = device.read_after_setup(tray, serial, progress)
                except Exception as e:
                    if not isinstance(e, device.DeviceError):  # トレイが外されたなど
                        self.handler.failed(serial, self.tray_no, "抽出中にトレイが外されました")
                        raise
                    log.warning("トレイ%d: %s の抽出失敗: %s\n直近の送受信:\n  %s", self.tray_no, serial, e,
                                "\n  ".join(tray.recent))
                    device._abort(tray)
                    failures[serial] = failures.get(serial, 0) + 1
                    msg = (f"{serial} の抽出に失敗しました ({e})。"
                           + ("取り外して、置き直してください。" if failures[serial] >= MAX_FAILURES else "もう一度試します。"))
                    self.handler.failed(serial, self.tray_no, msg)
                    self._state("error", msg)
                    self.stop_event.wait(1.5)
                    continue
                finally:
                    self.busy = False
                done_serial = serial
                failures.pop(serial, None)
                message = self.handler.extracted(raw, self.tray_no)
                self._state("remove", message, 1.0, force=True)
        except Exception as e:  # トレイが外されたなど
            log.info("トレイ%d の見張りを終了: %s", self.tray_no, e)
            self._state("gone", "トレイが外されました")
        finally:
            tray.close()


class TrayManager:
    """トレイの抜き差しを見て、見張り役を増やしたり減らしたりする。"""

    def __init__(self, handler: Handler, on_state: StateCallback,
                 on_trays: Callable[[dict[int, str]], None] | None = None):
        self.handler, self.on_state, self.on_trays = handler, on_state, on_trays
        self.watchers: dict[bytes, TrayWatcher] = {}
        self.numbers: dict = {}   # トレイの印 (USB のシリアル番号など) → トレイ番号 (挿し直しても同じ番号)
        self.tags: dict[int, str] = {}   # トレイ番号 → 画面で添える目印 (シリアル番号の末尾。読めなければ "")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def busy(self) -> bool:
        return any(w.busy for w in self.watchers.values())

    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._scan_loop, name="tray-scan", daemon=True)
        self._thread.start()

    def stop(self, wait: bool = True):
        self._stop.set()
        for w in list(self.watchers.values()):
            w.stop()
        if wait:
            for w in list(self.watchers.values()):
                if w.is_alive():          # 作ったばかりでまだ動いていないものは待たない
                    w.join(timeout=5)
            if self._thread:
                self._thread.join(timeout=5)
        self.watchers.clear()

    def _scan_loop(self):
        while not self._stop.is_set():
            try:
                found = device.Tray.find()
            except Exception as e:
                log.warning("トレイを探せません: %s", e)
                found = []
            changed = False
            for path, w in list(self.watchers.items()):
                if not w.is_alive():
                    del self.watchers[path]
                    changed = True
            for info in found:
                path = info["path"]
                if path not in self.watchers:
                    no = self.numbers.setdefault(info.get("key") or path, len(self.numbers) + 1)
                    self.tags[no] = device.tray_tag(info)
                    w = TrayWatcher(no, path, self.handler, self.on_state)
                    w.start()                 # 動かしてから登録する (止めるときに、動く前のものを待たないように)
                    self.watchers[path] = w
                    changed = True
            if changed and self.on_trays:
                # 今つながっているトレイの 番号 → 目印
                self.on_trays({no: self.tags.get(no, "") for no in sorted(w.tray_no for w in self.watchers.values())})
            self._stop.wait(SCAN_SEC)
