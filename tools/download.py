"""USB 通信トレイで活動量計から抽出して、生データを output/rawData に保存する (画面なしの動作確認用)。

    venv/bin/python -u tools/download.py
"""
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from feedback_app import device, pipeline  # noqa: E402

log_dir = Path(__file__).resolve().parent.parent / "output" / "logs"
log_dir.mkdir(parents=True, exist_ok=True)
logging.basicConfig(filename=log_dir / f"download_{time.strftime('%Y%m%d-%H%M%S')}.log", level=logging.INFO,
                    format="%(asctime)s %(message)s")

t0 = time.time()
last = [0]


def progress(done, total):
    pct = done * 100 // total
    if pct >= last[0] + 5 or done == total:
        last[0] = pct
        print(f"{pct:3d}%  {done}/{total} バイト  {time.time() - t0:.0f} 秒", flush=True)


print("活動量計を待っています…", flush=True)
raw = device.download(on_progress=progress,
                      on_info=lambda s, a, b: print(f"センサID {s}: {a} 〜 {b}", flush=True))
path = raw.save(pipeline.raw_dir())
print(f"保存しました: {path}  ({time.time() - t0:.0f} 秒)")
