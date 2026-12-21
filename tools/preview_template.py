"""テンプレートの PDF 試作。架空のデータで、表示が変わるすべての場合の PDF を作る。

    venv/bin/python tools/preview_template.py templates/xxx          # output/preview/xxx/ に作る
    venv/bin/python tools/preview_template.py templates/xxx --guides # 10mm の目盛りと印刷の余白を重ねる
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from feedback_app import paths  # noqa: E402
from feedback_app.report.preview import preview  # noqa: E402
from feedback_app.report.template import TemplateError, load_template  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("folder", help="テンプレートのフォルダ")
parser.add_argument("--guides", action="store_true", help="目盛りと余白を重ねる")
args = parser.parse_args()
try:
    tpl = load_template(args.folder)
except TemplateError as e:
    sys.exit(str(e))
out = paths.output_dir() / "preview" / tpl.id
made, warnings = preview(tpl, out, paths.default_font(), args.guides)
for p in made:
    print("作成:", p)
for w in warnings:
    print("注意:", w)
