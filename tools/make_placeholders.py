"""仮の背景画像 (assets/placeholder/) を作る。

本物の背景画像は公開リポジトリに含めないので、代わりにグラフや氏名が入る位置だけを示した画像を用意する。
位置は feedback_app/report/report.py の定数から描くので、レポートと必ず一致する。

    venv/bin/python tools/make_placeholders.py
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from feedback_app.report import report  # noqa: E402

ASSETS = ROOT / "assets"
OUT = ASSETS / "placeholder"
FONT = str(ASSETS / report.FONT_FILE)

MAIN_SIZE = (4900, 3674)    # 本物の background_1〜4.png と同じ大きさ
ERROR_SIZE = (2625, 3791)   # 本物の background_error.png と同じ大きさ

VARIANTS = {
    "background_1.png": "身体活動量・歩数とも推奨値を達成",
    "background_2.png": "身体活動量のみ達成",
    "background_3.png": "どちらも未達成",
    "background_4.png": "歩数のみ達成",
}
GRAPH_NAMES = [
    "グラフ1: 1週間の身体活動量と推奨値",
    "グラフ2: 日ごとの身体活動量 (歩行 / 生活活動)",
    "グラフ3: 歩数(1日平均)と推奨値",
    "グラフ4: 日ごとの中・高強度の活動時間",
]
LINE = (120, 120, 120)
FILL = (235, 240, 248)
TEXT = (80, 80, 80)


def font(size):
    return ImageFont.truetype(FONT, size)


def name_box(draw, center, font_size, label):
    x, y = center
    w, h = font_size * 8, int(font_size * 1.6)
    draw.rectangle([x - w // 2, y - h // 2, x + w // 2, y + h // 2], outline=LINE, width=4)
    draw.text((x + w // 2 + 30, y), label, fill=TEXT, font=font(font_size // 2), anchor="lm")


def main_page(path, variant):
    im = Image.new("RGB", MAIN_SIZE, "white")
    d = ImageDraw.Draw(im)
    d.text((MAIN_SIZE[0] // 2, 3450), f"仮の背景画像 ({path.name}: {variant})",
           fill=TEXT, font=font(90), anchor="mm")
    d.text((MAIN_SIZE[0] // 2, 3570), "本物の背景画像は assets/backgrounds/ に置いてください",
           fill=TEXT, font=font(70), anchor="mm")
    name_box(d, report.NAME_POSITION, report.NAME_FONT_SIZE, "← 氏名")
    for (x1, y1, x2, y2), label in zip(report.GRAPH_POSITIONS, GRAPH_NAMES):
        d.rectangle([x1, y1, x2, y2], fill=FILL, outline=LINE, width=6)
        d.text((x1, y1 - 20), label, fill=TEXT, font=font(48), anchor="lb")  # グラフで隠れないよう枠の上に
    for x, y in report.NOTE_POSITIONS:
        d.text((x, y - 50), "↓ 0補正の注記 (*補正値です。)", fill=TEXT, font=font(30))
    im.save(path)


def error_page(path):
    im = Image.new("RGB", ERROR_SIZE, "white")
    d = ImageDraw.Draw(im)
    name_box(d, report.ERROR_NAME_POSITION, report.ERROR_NAME_FONT_SIZE, "← 氏名")
    d.multiline_text((ERROR_SIZE[0] // 2, ERROR_SIZE[1] // 2),
                     "仮の背景画像 (background_error.png)\n装着400分以上の日が1日もないときのページ\n\n"
                     "本物の背景画像は assets/backgrounds/ に置いてください",
                     fill=TEXT, font=font(70), anchor="mm", align="center", spacing=30)
    im.save(path)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, variant in VARIANTS.items():
        main_page(OUT / name, variant)
    error_page(OUT / "background_error.png")
    print("作成しました:", ", ".join(sorted(p.name for p in OUT.glob("*.png"))))
