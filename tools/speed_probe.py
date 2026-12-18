"""抽出の速さを測る (読み出しだけ。活動量計の中身は変えない)。

    venv/bin/python -u tools/speed_probe.py

活動量計をトレイに置いてから実行する。次の 3 つを順に試す。
  A. 今のやり方      : 1 回 54 バイト、送ってから 0.1 秒待って読む
  B. 待たない         : 1 回 54 バイト、送ってすぐ読む (返事が届くまでは待つ)
  C. 1 回 108 バイト  : 返事が 64 バイトの箱 2 つに分かれて届くかを見る
B と C は、A で読んだデータと 1 バイトも違わないかを確かめる。
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from feedback_app import device  # noqa: E402

N_A = 60        # A の回数 (約 6 秒)
N_B = 600       # B の回数 (A と同じ範囲 + その先。長めに回して安定するかも見る)
N_C = 10        # C の回数


def read_range(tray, start, count, size, wait):
    device.WAIT_BEFORE_READ = wait
    data = bytearray()
    errors = 0
    t0 = time.perf_counter()
    for i in range(count):
        try:
            res = tray.transceive(device.cmd_read(start + i * size, size))
        except device.DeviceError as e:
            errors += 1
            print(f"    {i + 1} 回目で失敗: {e}")
            if errors >= 3:
                break
            continue
        data += res[6:6 + size]
    return bytes(data), time.perf_counter() - t0, errors


def try_108(tray, address):
    """1 回 108 バイトを頼み、届いた箱をすべて受け取って並べる。"""
    command = device.cmd_read(address, 108)
    tray.recent.append(f"send: {device._hex(command)}")
    tray.dev.write(bytes([tray.report_id]) + command + bytes(device.REPORT_SIZE - len(command)))
    boxes = []
    t0 = time.perf_counter()
    while True:
        box = bytes(tray.dev.read(device.REPORT_SIZE + 1, 1500 if not boxes else 300))
        if not box:
            break
        boxes.append(box)
        if len(boxes) >= 4:
            break
    return boxes, time.perf_counter() - t0


tray = device.Tray()
tray.open()
print("USB 通信トレイを開きました。活動量計を探しています…")
try:
    last = [None]

    def waiting():
        status = tray.last_status
        if status != last[0]:
            last[0] = status
            text = {0x65: "活動量計が見つかりません (載せてください)",
                    0x72: "活動量計が応答しません (持ち上げて置き直してください)"}.get(status, f"状態 {status}")
            print(f"   {time.strftime('%H:%M:%S')} {text}")

    serial = device.parse_serial(device._wait_for_meter(tray, waiting))
    time.sleep(device.WAIT_AFTER_SETUP)
    info = device.read_info(tray)
    print(f"活動量計 {serial}: {info.start} から {info.data_days} 日分\n")
    base = device.DATA_ADDRESS

    print(f"A. 今のやり方 (54 バイト・0.1 秒待つ) を {N_A} 回…")
    a, ta, ea = read_range(tray, base, N_A, 54, 0.1)
    print(f"   1 回 {ta / N_A * 1000:.0f} ミリ秒 / 失敗 {ea} 回\n")

    print(f"B. 待たない (54 バイト・すぐ読む) を {N_B} 回…")
    b, tb, eb = read_range(tray, base, N_B, 54, 0.0)
    same = b[:len(a)] == a
    print(f"   1 回 {tb / max(1, N_B) * 1000:.0f} ミリ秒 / 失敗 {eb} 回 / A と同じデータ: {'はい' if same else 'いいえ'}")
    if ta and tb:
        print(f"   → 24 日分 (約 4,900 回) の見込み: 今 {ta / N_A * 4893 / 60:.1f} 分 → {tb / N_B * 4893 / 60:.1f} 分\n")

    print(f"C. 1 回 108 バイトを {N_C} 回 (失敗してもかまわない試し)…")
    device.WAIT_BEFORE_READ = 0.0
    ok = 0
    for i in range(N_C):
        boxes, t = try_108(tray, base + i * 108)
        frames = [box[1:] if tray.report_id else box for box in boxes]
        print(f"   {i + 1} 回目: 箱 {len(boxes)} 個 / {t * 1000:.0f} ミリ秒 / 先頭: "
              + " | ".join(device._hex(f[:10]) for f in frames))
        joined = b"".join(frames)
        if len(boxes) >= 2 and joined[0] >= 6 + 108 and joined[6:6 + 108] == b[i * 108:(i + 1) * 108]:
            ok += 1
        elif i >= 2 and ok == 0:
            print("   108 バイトは受け取れないようなので、ここでやめます")
            break
    print(f"   108 バイトを正しく受け取れた回数: {ok}\n")
finally:
    device.WAIT_BEFORE_READ = 0.1
    device._abort(tray)
    tray.close()
    print("終わりました。活動量計をトレイから外してください。")
