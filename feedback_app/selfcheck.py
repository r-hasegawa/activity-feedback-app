"""ビルドしたアプリが動くかの確かめ (GitHub のビルドで使う。画面は出さない)。

同梱の見本テンプレートで PDF を作り、Windows では「Microsoft Print to PDF」があれば
ファイルへ書き出す形で印刷の仕組みも通す。結果は 出力フォルダ/self-check.txt に書く。
"""
from __future__ import annotations

import sys
import traceback
from pathlib import Path


def run(out_dir: str) -> int:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    lines, ok = [], True
    try:
        from . import paths, printing, version
        lines.append(f"バージョン: {version.VERSION}")
        from .report.preview import preview
        from .report.template import load_template
        made, _ = preview(load_template(paths.assets_dir() / "templates" / "sample"), out, paths.default_font())
        lines.append(f"PDF: {len(made)} 件")
        names, default = printing.list_printers()
        lines.append(f"プリンタ: {names} (いつも使う: {default})")
        if sys.platform == "win32":
            import pypdfium2  # noqa: F401  (同梱されているか)
            if "Microsoft Print to PDF" in names:
                target = out / "printed.pdf"
                printing._print_windows(made[0], "Microsoft Print to PDF", 1, output_file=str(target))
                size = target.stat().st_size if target.exists() else 0
                lines.append(f"印刷 (Microsoft Print to PDF): {size} バイト")
                ok = size > 1000
            else:
                lines.append("印刷: Microsoft Print to PDF が無いので省略")
    except Exception:
        ok = False
        lines.append(traceback.format_exc())
    lines.append("OK" if ok else "NG")
    (out / "self-check.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1
