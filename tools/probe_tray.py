"""USB 通信トレイの動作確認 (最初の実機テスト用)。

    venv/bin/python tools/probe_tray.py

活動量計が見つかるまで最大 60 秒、準備命令を送り続け、見つかったらシリアル番号と計測期間を表示する。\n計測データの読み出しはしない。
"""
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from feedback_app import device  # noqa: E402

logging.basicConfig(level=logging.DEBUG, format="    [log] %(message)s")
tray = device.Tray()
tray.open()
print(f"USB 通信トレイを開きました (送信レポートID {tray.report_id})。活動量計をトレイに置いてください…")
last = None
try:
    deadline = time.time() + 60
    while time.time() < deadline:
        logging.getLogger().setLevel(logging.WARNING)  # 待っている間の送受信は表示しない
        tray.dev.write(bytes([tray.report_id]) + device.CMD_SETUP + bytes(device.REPORT_SIZE - len(device.CMD_SETUP)))
        time.sleep(device.WAIT_BEFORE_READ)
        data = bytes(tray.dev.read(device.REPORT_SIZE + 1, device.RESPONSE_TIMEOUT_MS))
        frame = data[1:1 + data[1]] if len(data) > 1 else b""
        if frame != last:
            print(f"{time.strftime('%H:%M:%S')} 応答: {device._hex(frame) or '(なし)'}")
            last = frame
        if len(frame) >= 18:
            print("シリアル番号:", f"{frame[12]:02d}{frame[13] & 0x0F:02d}{frame[16] * 256 + frame[17]:04d}")
            time.sleep(device.WAIT_AFTER_SETUP)
            info = tray.transceive(device.cmd_read(device.INFO_ADDRESS, 0x20))
            print("計測情報の応答:", device._hex(info))
            print(f"計測開始: {info[23] * 256 + info[22]}/{info[24]}/{info[25]} {info[26]}:{info[27]:02d}:{info[28]:02d}"
                  f"  経過日数: {info[11] * 256 + info[10]}  5分位置: {info[13] * 256 + info[12]}")
            print("終了命令の応答:", device._hex(tray.transceive(device.CMD_END)))
            print("送受信:\n  " + "\n  ".join(tray.recent))
            break
        time.sleep(0.5)
    else:
        print("60 秒たっても活動量計が見つかりませんでした")
finally:
    tray.close()
