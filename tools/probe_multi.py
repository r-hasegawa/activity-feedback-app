"""つながっている USB 通信トレイを全部同時に動かす確認ツール。

    venv/bin/python -u tools/probe_multi.py          # 全トレイで同時に抽出 (生データを output/rawData に保存)
    venv/bin/python -u tools/probe_multi.py --serial # シリアル番号を読むだけ (数秒)

各トレイに活動量計を置いてから実行する (置いていなければ 60 秒まで待つ)。
"""
import argparse
import logging
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from feedback_app import device, paths  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("--serial", action="store_true", help="シリアル番号を読むだけ")
args = parser.parse_args()

log_dir = paths.output_dir() / "logs"
log_dir.mkdir(parents=True, exist_ok=True)
logging.basicConfig(filename=log_dir / f"probe_multi_{time.strftime('%Y%m%d-%H%M%S')}.log", level=logging.INFO,
                    encoding="utf-8", format="%(asctime)s %(threadName)s %(levelname)s: %(message)s")

trays = device.Tray.find()
print(f"USB 通信トレイ: {len(trays)} 台")
for i, t in enumerate(trays, 1):
    print(f"  トレイ{i}: {t['path'].decode(errors='replace')}")
if not trays:
    sys.exit(1)

lock = threading.Lock()
status = {}


def say(i, msg):
    with lock:
        status[i] = msg
        print(f"[{time.strftime('%H:%M:%S')}] トレイ{i}: {msg}", flush=True)


def work(i, path):
    t0 = time.time()
    try:
        if args.serial:
            say(i, f"シリアル番号 {device.read_serial(path, on_waiting=lambda: None)} ({time.time() - t0:.1f} 秒)")
            return
        last = [-1]

        def progress(done, total):
            pct = done * 100 // total
            if pct // 10 != last[0]:
                last[0] = pct // 10
                el = time.time() - t0
                rest = el / done * (total - done) if done else 0
                say(i, f"{pct:3d}%  経過 {el:5.0f} 秒  残り約 {rest:4.0f} 秒")

        raw = device.download(on_progress=progress, path=path,
                              on_info=lambda s, a, b: say(i, f"活動量計 {s}: {a:%m/%d %H:%M} 〜 {b:%m/%d %H:%M}"))
        file = raw.save(paths.output_dir() / "rawData")
        say(i, f"完了 {len(raw.days)} 日分 {time.time() - t0:.0f} 秒 → {file.name}")
    except Exception as e:
        say(i, f"失敗: {e}")


threads = [threading.Thread(target=work, args=(i, t["path"]), name=f"tray{i}") for i, t in enumerate(trays, 1)]
for th in threads:
    th.start()
for th in threads:
    th.join()
