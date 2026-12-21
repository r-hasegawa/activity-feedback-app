"""テンプレート (フォルダ) からフィードバック PDF を組み立てる。

テンプレートのフォルダ:
    template.json   レイアウトと文章 (必須)
    images/ など     ロゴ・イラスト・背景画像 (template.json からの相対パス)
    fonts/          使いたいフォント (任意。無ければアプリ同梱のフォント)

template.json の形 (位置と大きさは mm、左上が原点):
{
  "name": "表示名",
  "paper": {"size": "A4", "orientation": "landscape"},   # size: A3 A4 A5 B4 B5 Letter / または {"width": mm, "height": mm}
  "margin": 5,                                           # 印刷の余白の目安 (mm)。はみ出すと PDF 試作で警告
  "font": "fonts/xxx.ttf",                               # 任意
  "pages": {
    "report":  {"elements": [...]},                      # 通常のレポート
    "no_data": {"paper": {...}, "elements": [...]}       # 有効なデータが1日も無いとき (paper は省略可)
  }
}
部品 (elements は書いた順に下から重なる):
  {"type": "text",  "x", "y", "w", "h", "text": "{name} さん", "size": 12, "color": "#000000",
                    "align": "left|center|right", "valign": "top|middle|bottom", "line_spacing": 1.3}
  {"type": "image", "x", "y", "w", "h", "src": "images/logo.png", "fit": "contain|cover|stretch"}
  {"type": "rect",  "x", "y", "w", "h", "fill": "#ffffff", "stroke": "#888888", "stroke_width": 0.5, "radius": 3}
  {"type": "chart", "x", "y", "w", "h", "chart": "weekly_ex|daily_ex|steps|daily_mvpa", "font_scale": 1.0}
どの部品にも "when": ["ex_achieved", "!steps_achieved"] のように表示する条件を付けられる (すべて満たすとき表示)。
"""
from __future__ import annotations

import io
import json
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from .charts import CHARTS, render_chart
from .feedback_data import FeedbackData

TEMPLATE_FILE = "template.json"
PAPER_SIZES = {  # 縦向きの 幅, 高さ (mm)
    "A3": (297, 420), "A4": (210, 297), "A5": (148, 210),
    "B4": (257, 364), "B5": (182, 257), "Letter": (215.9, 279.4),
}
PAGE_KINDS = ("report", "no_data")
ELEMENT_TYPES = ("text", "image", "rect", "chart")

# 表示する条件 (when) に使えるもの
FLAGS = {
    "ex_achieved": "身体活動量が推奨値を達成",
    "steps_achieved": "歩数が推奨値を達成",
    "both_achieved": "身体活動量・歩数とも達成",
    "senior": "65歳以上",
    "has_converted": "装着時間を換算した日がある",
    "has_estimated": "7日に足りず推測値の日がある",
}
# 文章に差し込めるもの
VARIABLES = {
    "name": "氏名 (アプリで「ID」を選ぶと ID)", "age": "年齢", "target_group": "推奨値の対象 (18〜64歳 / 65歳以上)",
    "ex_week": "1週間の身体活動量 (メッツ・時)", "ex_target": "身体活動量の推奨値",
    "ex_percent": "身体活動量の達成度 (%)", "steps_avg": "1日平均の歩数", "steps_target": "歩数の推奨値",
    "steps_percent": "歩数の達成度 (%)", "mvpa_avg": "1日平均の中・高強度の活動時間 (分)",
    "period_start": "期間の初日", "period_end": "期間の最終日",
}


class TemplateError(Exception):
    """テンプレートの書き間違い。メッセージは画面にそのまま出す。"""


@dataclass
class Template:
    folder: Path
    spec: dict

    @property
    def id(self) -> str:
        return self.folder.name

    @property
    def name(self) -> str:
        return self.spec.get("name") or self.folder.name

    def page(self, kind: str) -> dict:
        return self.spec["pages"][kind]

    def paper_mm(self, kind: str) -> tuple[float, float]:
        return paper_size(self.page(kind).get("paper") or self.spec["paper"])

    @property
    def margin(self) -> float:
        return float(self.spec.get("margin", 5))


# ---------------------------------------------------------------- 読み込みと確認

def paper_size(paper: dict) -> tuple[float, float]:
    if "width" in paper and "height" in paper:
        return float(paper["width"]), float(paper["height"])
    w, h = PAPER_SIZES[paper.get("size", "A4")]
    return (h, w) if paper.get("orientation", "portrait") == "landscape" else (w, h)


def load_template(folder) -> Template:
    folder = Path(folder)
    path = folder / TEMPLATE_FILE
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise TemplateError(f"{folder.name}: {TEMPLATE_FILE} がありません")
    except json.JSONDecodeError as e:
        raise TemplateError(f"{folder.name}/{TEMPLATE_FILE} の {e.lineno} 行目 {e.colno} 文字目が JSON として読めません: {e.msg}")
    problems = validate(spec, folder)
    if problems:
        raise TemplateError(f"テンプレート「{folder.name}」に誤りがあります:\n" + "\n".join("・" + p for p in problems))
    return Template(folder, spec)


def list_templates(dirs) -> tuple[list[Template], list[str]]:
    """dirs の下の各フォルダからテンプレートを集める。戻り値: (読めたもの, 読めなかったものの理由)。同じ名前は先の場所を優先。"""
    found, errors, seen = [], [], set()
    for d in dirs:
        d = Path(d)
        if not d.is_dir():
            continue
        errors += unpack_zips(d)
        for folder in sorted(p for p in d.iterdir() if (p / TEMPLATE_FILE).exists()):
            if folder.name in seen:
                continue
            seen.add(folder.name)
            try:
                found.append(load_template(folder))
            except TemplateError as e:
                errors.append(str(e))
    return found, errors


def unpack_zips(d: Path) -> list[str]:
    """編集ツールで保存した zip (d/xxx.zip) を d/xxx/ に展開する。zip の方が新しければ展開し直す。"""
    errors = []
    for z in sorted(d.glob("*.zip")):
        dest = d / z.stem
        stamp = dest / ".from_zip"
        if dest.exists() and not stamp.exists():
            errors.append(f"{z.name}: 同じ名前のフォルダ {dest.name} があるので展開しません (どちらかの名前を変えてください)")
            continue
        if stamp.exists() and stamp.stat().st_mtime >= z.stat().st_mtime:
            continue
        try:
            with zipfile.ZipFile(z) as zf:
                names = [n for n in zf.namelist() if not n.endswith("/") and not n.startswith("__MACOSX/")]
                tpl_files = sorted((n for n in names if n.split("/")[-1] == TEMPLATE_FILE), key=len)
                if not tpl_files:
                    errors.append(f"{z.name}: {TEMPLATE_FILE} が入っていません")
                    continue
                root = tpl_files[0][: -len(TEMPLATE_FILE)]
                if dest.exists():
                    shutil.rmtree(dest)
                dest.mkdir()
                for n in names:
                    if not n.startswith(root):
                        continue
                    target = (dest / n[len(root):]).resolve()
                    if dest.resolve() not in target.parents:  # zip の外へ書き出すような名前は無視する
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(n))
                stamp.write_text(z.name, encoding="utf-8")
        except (zipfile.BadZipFile, OSError) as e:
            errors.append(f"{z.name}: 展開できません ({e})")
    return errors


def validate(spec: dict, folder: Path) -> list[str]:
    problems = []

    def check_paper(paper, where):
        if not isinstance(paper, dict):
            problems.append(f"{where}: paper の形が違います")
        elif not ("width" in paper and "height" in paper):
            if paper.get("size", "A4") not in PAPER_SIZES:
                problems.append(f"{where}: 用紙 {paper.get('size')} は使えません ({' '.join(PAPER_SIZES)})")
            if paper.get("orientation", "portrait") not in ("portrait", "landscape"):
                problems.append(f"{where}: orientation は portrait (縦) か landscape (横) です")

    check_paper(spec.get("paper", {}), "paper")
    if spec.get("font") and not (folder / spec["font"]).exists():
        problems.append(f"font: {spec['font']} が見つかりません")
    pages = spec.get("pages")
    if not isinstance(pages, dict) or not all(k in pages for k in PAGE_KINDS):
        problems.append('pages に "report" と "no_data" の両方が必要です')
        return problems
    for kind in PAGE_KINDS:
        page = pages[kind]
        if "paper" in page:
            check_paper(page["paper"], f"pages.{kind}.paper")
        for i, el in enumerate(page.get("elements", [])):
            where = f"pages.{kind}.elements[{i}]"
            t = el.get("type")
            if t not in ELEMENT_TYPES:
                problems.append(f"{where}: type「{t}」は使えません ({' / '.join(ELEMENT_TYPES)})")
                continue
            for key in ("x", "y", "w", "h"):
                if not isinstance(el.get(key), (int, float)):
                    problems.append(f"{where}: {key} (mm) を数値で書いてください")
            for cond in el.get("when", []):
                if cond.lstrip("!") not in FLAGS:
                    problems.append(f"{where}: 条件「{cond}」は使えません ({' / '.join(FLAGS)})")
            if t == "image" and not (folder / str(el.get("src", ""))).is_file():
                problems.append(f"{where}: 画像 {el.get('src')} が見つかりません")
            if t == "chart" and el.get("chart") not in CHARTS:
                problems.append(f"{where}: グラフ「{el.get('chart')}」は使えません ({' / '.join(CHARTS)})")
            if t == "chart" and kind == "no_data":
                problems.append(f"{where}: データが無いページにはグラフを置けません")
            if t == "text":
                for var in re.findall(r"\{(\w+)\}", str(el.get("text", ""))):
                    if var not in VARIABLES:
                        problems.append(f"{where}: 差し込み {{{var}}} は使えません ({' '.join('{' + v + '}' for v in VARIABLES)})")
    return problems


def layout_warnings(tpl: Template) -> list[str]:
    """印刷の余白 (margin) にかかる部品。ページ全体に敷いた背景は除く。"""
    warnings = []
    for kind in PAGE_KINDS:
        pw, ph = tpl.paper_mm(kind)
        m = tpl.margin
        for i, el in enumerate(tpl.page(kind).get("elements", [])):
            x, y, w, h = el["x"], el["y"], el["w"], el["h"]
            full_page = x <= 0 and y <= 0 and x + w >= pw and y + h >= ph
            if not full_page and (x < m or y < m or x + w > pw - m or y + h > ph - m):
                label = el.get("text", el.get("src", el.get("chart", el["type"])))
                warnings.append(f"{kind} の {i + 1} 番目 ({str(label)[:20]}) が余白 {m:g}mm にかかっています")
    return warnings


# ---------------------------------------------------------------- 描画

def render_pdf(tpl: Template, data: FeedbackData, output_pdf, default_font: Path, guides: bool = False) -> Path:
    """PDF を作る。guides=True なら 10mm の目盛りと印刷の余白を重ねる (位置合わせ用)。"""
    kind = "report" if data.has_data else "no_data"
    pw, ph = tpl.paper_mm(kind)
    font_path = str(tpl.folder / tpl.spec["font"]) if tpl.spec.get("font") else str(default_font)
    font = _register_font(font_path)
    flags = data.flags()
    variables = data.variables()

    c = canvas.Canvas(str(output_pdf), pagesize=(pw * mm, ph * mm))
    c.setTitle(f"{data.name} さんの身体活動レポート")
    for el in tpl.page(kind).get("elements", []):
        if not _visible(el, flags):
            continue
        # PDF は左下原点なので、上からの位置 y を変換する
        x, w, h = el["x"] * mm, el["w"] * mm, el["h"] * mm
        y = (ph - el["y"] - el["h"]) * mm
        t = el["type"]
        if t == "rect":
            _draw_rect(c, el, x, y, w, h)
        elif t == "image":
            _draw_image(c, tpl.folder / el["src"], el.get("fit", "contain"), x, y, w, h)
        elif t == "chart":
            png = render_chart(el["chart"], data, el["w"], el["h"], font_path, float(el.get("font_scale", 1.0)))
            c.drawImage(ImageReader(io.BytesIO(png)), x, y, w, h, mask="auto")
        elif t == "text":
            _draw_text(c, el, font, _fill(el.get("text", ""), variables), x, y, w, h)
    if guides:
        _draw_guides(c, font, pw, ph, tpl.margin)
    c.showPage()
    c.save()
    return Path(output_pdf)


def _draw_guides(c, font, pw, ph, margin):
    c.saveState()
    c.setLineWidth(0.2)
    c.setFont(font, 5)
    for i in range(0, int(pw) + 1, 10):
        c.setStrokeColor(HexColor("#4A90D9" if i % 50 == 0 else "#BBD3F0"))
        c.line(i * mm, 0, i * mm, ph * mm)
        if i % 50 == 0:
            c.setFillColor(HexColor("#4A90D9"))
            c.drawString(i * mm + 1, ph * mm - 6, str(i))
    for j in range(0, int(ph) + 1, 10):
        c.setStrokeColor(HexColor("#4A90D9" if j % 50 == 0 else "#BBD3F0"))
        c.line(0, (ph - j) * mm, pw * mm, (ph - j) * mm)
        if j % 50 == 0 and j:
            c.setFillColor(HexColor("#4A90D9"))
            c.drawString(1, (ph - j) * mm + 1, str(j))
    if margin:
        c.setStrokeColor(HexColor("#E03030"))
        c.setDash(3, 2)
        c.rect(margin * mm, margin * mm, (pw - 2 * margin) * mm, (ph - 2 * margin) * mm)
    c.restoreState()


def _visible(el: dict, flags: dict) -> bool:
    for cond in el.get("when", []):
        want = not cond.startswith("!")
        if flags.get(cond.lstrip("!"), False) != want:
            return False
    return True


def _fill(text: str, variables: dict) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: variables.get(m.group(1), ""), text)


_fonts: dict[str, str] = {}


def _register_font(path: str) -> str:
    if path not in _fonts:
        name = f"F{len(_fonts)}"
        pdfmetrics.registerFont(TTFont(name, path))
        _fonts[path] = name
    return _fonts[path]


def _draw_rect(c, el, x, y, w, h):
    fill, stroke = el.get("fill"), el.get("stroke")
    if fill:
        c.setFillColor(HexColor(fill))
    if stroke:
        c.setStrokeColor(HexColor(stroke))
        c.setLineWidth(float(el.get("stroke_width", 0.3)) * mm)
    radius = float(el.get("radius", 0)) * mm
    if radius:
        c.roundRect(x, y, w, h, radius, stroke=1 if stroke else 0, fill=1 if fill else 0)
    else:
        c.rect(x, y, w, h, stroke=1 if stroke else 0, fill=1 if fill else 0)


def _draw_image(c, path: Path, fit: str, x, y, w, h):
    with Image.open(path) as im:
        iw, ih = im.size
    if fit == "stretch":
        c.drawImage(str(path), x, y, w, h, mask="auto")
        return
    scale = (min if fit == "contain" else max)(w / iw, h / ih)
    dw, dh = iw * scale, ih * scale
    dx, dy = x + (w - dw) / 2, y + (h - dh) / 2
    if fit == "cover":  # 枠からはみ出す分は切り取る
        c.saveState()
        p = c.beginPath()
        p.rect(x, y, w, h)
        c.clipPath(p, stroke=0, fill=0)
        c.drawImage(str(path), dx, dy, dw, dh, mask="auto")
        c.restoreState()
    else:
        c.drawImage(str(path), dx, dy, dw, dh, mask="auto")


def wrap_text(text: str, font: str, size: float, width: float) -> list[str]:
    """枠の幅で折り返す (日本語は1文字ずつ、明示の改行はそのまま)。"""
    lines = []
    for para in text.split("\n"):
        line = ""
        for ch in para:
            if line and pdfmetrics.stringWidth(line + ch, font, size) > width:
                lines.append(line)
                line = ch
            else:
                line += ch
        lines.append(line)
    return lines


def _draw_text(c, el, font, text, x, y, w, h):
    size = float(el.get("size", 10))
    leading = size * float(el.get("line_spacing", 1.3))
    lines = wrap_text(text, font, size, w)
    block = size + leading * (len(lines) - 1)
    valign = el.get("valign", "top")
    top = y + h  # 枠の上端
    if valign == "middle":
        top = y + (h + block) / 2
    elif valign == "bottom":
        top = y + block
    c.setFillColor(HexColor(el.get("color", "#000000")))
    c.setFont(font, size)
    align = el.get("align", "left")
    for i, line in enumerate(lines):
        baseline = top - size * 0.88 - leading * i
        if align == "center":
            c.drawCentredString(x + w / 2, baseline, line)
        elif align == "right":
            c.drawRightString(x + w, baseline, line)
        else:
            c.drawString(x, baseline, line)
