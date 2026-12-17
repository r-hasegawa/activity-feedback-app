"""テンプレートからの PDF 作成。"""
import json
import shutil
from pathlib import Path

import pytest

from feedback_app import paths
from feedback_app.report.feedback_data import FeedbackData
from feedback_app.report.preview import CASES, preview
from feedback_app.report.template import (TemplateError, layout_warnings, list_templates, load_template,
                                          paper_size, wrap_text, _register_font)

SAMPLE = paths.assets_dir() / "templates" / "sample"


def test_sample_template_renders_every_case(tmp_path):
    made, warnings = preview(load_template(SAMPLE), tmp_path, paths.default_font())
    assert len(made) == len(CASES)
    assert all(p.stat().st_size > 1000 and p.read_bytes().startswith(b"%PDF") for p in made)
    assert warnings == []


def test_flags_follow_achievement():
    both = CASES["1_両方達成"]().flags()
    none = CASES["4_どちらも未達成"]().flags()
    senior = CASES["5_65歳以上_換算と推測値あり"]()
    assert both["both_achieved"] and not none["ex_achieved"] and not none["steps_achieved"]
    assert senior.is_senior and senior.ex_target == 15 and senior.flags()["has_converted"]
    assert senior.flags()["has_estimated"]
    assert FeedbackData("x", 30, None).flags()["no_data"]


def test_paper_sizes():
    assert paper_size({"size": "A4", "orientation": "landscape"}) == (297, 210)
    assert paper_size({"size": "B5"}) == (182, 257)
    assert paper_size({"width": 100, "height": 150}) == (100, 150)


def _copy_sample(tmp_path) -> Path:
    folder = tmp_path / "t"
    shutil.copytree(SAMPLE, folder)
    return folder


def test_validation_reports_mistakes(tmp_path):
    folder = _copy_sample(tmp_path)
    spec = json.loads((folder / "template.json").read_text(encoding="utf-8"))
    els = spec["pages"]["report"]["elements"]
    els.append({"type": "chart", "chart": "pie", "x": 1, "y": 1, "w": 1, "h": 1})
    els.append({"type": "image", "src": "images/none.png", "x": 1, "y": 1, "w": 1, "h": 1})
    els.append({"type": "text", "text": "{nam}", "x": 1, "y": 1, "w": 1, "h": 1, "when": ["rich"]})
    spec["paper"]["size"] = "A9"
    (folder / "template.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(TemplateError) as e:
        load_template(folder)
    msg = str(e.value)
    for word in ("pie", "none.png", "{nam}", "rich", "A9"):
        assert word in msg


def test_broken_json_is_reported_with_line(tmp_path):
    folder = _copy_sample(tmp_path)
    (folder / "template.json").write_text('{\n "name": "x",\n}', encoding="utf-8")
    with pytest.raises(TemplateError, match="3 行目"):
        load_template(folder)


def test_margin_warning(tmp_path):
    folder = _copy_sample(tmp_path)
    spec = json.loads((folder / "template.json").read_text(encoding="utf-8"))
    spec["pages"]["report"]["elements"].append({"type": "text", "text": "端", "x": 1, "y": 100, "w": 10, "h": 5})
    (folder / "template.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    assert len(layout_warnings(load_template(folder))) == 1


def test_list_templates_prefers_first_dir(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    shutil.copytree(SAMPLE, a / "sample")
    shutil.copytree(SAMPLE, b / "sample")
    (b / "broken").mkdir()
    (b / "broken" / "template.json").write_text("{}", encoding="utf-8")
    found, errors = list_templates([a, b])
    assert [t.folder for t in found] == [a / "sample"] and len(errors) == 1


def test_wrap_text():
    font = _register_font(str(paths.default_font()))
    lines = wrap_text("あいうえおかきくけこ\n次の行", font, 10, 35)
    assert lines[-1] == "次の行" and all(len(l) <= 4 for l in lines[:-1]) and "".join(lines[:-1]) == "あいうえおかきくけこ"


def test_zip_from_editor_is_unpacked(tmp_path):
    import zipfile
    d = tmp_path / "templates"
    d.mkdir()
    with zipfile.ZipFile(d / "city-a.zip", "w") as zf:
        zf.write(SAMPLE / "template.json", "city-a/template.json")
        zf.writestr("../evil.txt", "x")
    found, errors = list_templates([d])
    assert errors == [] and [t.id for t in found] == ["city-a"]
    assert not (tmp_path / "evil.txt").exists()
    found, errors = list_templates([d])  # 2回目は展開し直さない
    assert [t.id for t in found] == ["city-a"]


def test_editor_sample_matches_app_sample():
    docs = Path(__file__).resolve().parent.parent / "docs" / "sample" / "template.json"
    assert docs.read_bytes() == (SAMPLE / "template.json").read_bytes()
