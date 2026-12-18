"""印刷 (プリンタには送らず、送る内容を確かめる。Windows では PDF 化するプリンタがあれば実際に通す)。"""
import sys
from pathlib import Path

import pytest

from feedback_app import paths, printing
from feedback_app.report.preview import preview
from feedback_app.report.template import load_template


@pytest.fixture(scope="module")
def pdfs(tmp_path_factory):
    out = tmp_path_factory.mktemp("pdf")
    made, _ = preview(load_template(paths.assets_dir() / "templates" / "sample"), out, paths.default_font())
    report = next(p for p in made if "両方達成" in p.name)
    no_data = next(p for p in made if "データなし" in p.name)
    return report, no_data


def test_paper_and_page_size(pdfs):
    report, no_data = pdfs
    w, h = printing.pdf_page_mm(report)
    assert round(w) == 297 and round(h) == 210                     # 見本は A4 横
    assert printing.paper_for(w, h)[0] == "iso_a4_210x297mm"
    assert printing.paper_for(*printing.pdf_page_mm(no_data))[1] == 9   # Windows の A4
    assert printing.paper_for(257, 364)[0] == "jis_b4_257x364mm"
    assert printing.paper_for(100, 100) is None


def test_cups_command(pdfs):
    report, _ = pdfs
    cmd = printing.cups_command(report, "My_Printer", 2)
    assert cmd[:5] == ["lp", "-d", "My_Printer", "-n", "2"]
    assert "fit-to-page" in cmd and "media=iso_a4_210x297mm" in cmd and cmd[-1] == str(report)
    assert printing.job_id("request id is My_Printer-12 (1 file(s))", "My_Printer") == "My_Printer-12"
    assert printing.job_id("要求IDはMy_Printer-22です（1個のファイル）", "My_Printer") == "My_Printer-22"


@pytest.mark.skipif(sys.platform == "win32", reason="Mac の lpstat の読み取り")
def test_list_printers_reads_lpstat(monkeypatch):
    class R:
        def __init__(self, out): self.stdout, self.stderr, self.returncode = out, "", 0
    answers = {"-e": R("Office_A\nHome_B\n"), "-d": R("システムのデフォルトの送信先: Home_B\n")}
    monkeypatch.setattr(printing, "_run", lambda cmd, check=True: answers[cmd[1]])
    assert printing.list_printers() == (["Office_A", "Home_B"], "Home_B")
    answers["-d"] = R("no system default destination\n")
    assert printing.list_printers() == (["Office_A", "Home_B"], None)


def test_print_queue_reports_results(monkeypatch, pdfs):
    import queue
    sent, results = [], queue.Queue()

    def fake(pdf, printer, copies):
        if printer == "broken":
            raise printing.PrintError("用紙がありません")
        sent.append((Path(pdf).name, printer, copies))
        return "job-1"
    monkeypatch.setattr(printing, "print_pdf", fake)
    q = printing.PrintQueue(lambda pdf, ok, msg: results.put((ok, msg)))
    q.add(pdfs[0], "Office_A", 2)
    q.add(pdfs[1], "broken", 1)
    first, second = results.get(timeout=5), results.get(timeout=5)
    assert first[0] and "Office_A" in first[1] and sent == [(pdfs[0].name, "Office_A", 2)]
    assert not second[0] and "用紙がありません" in second[1]


def test_print_pdf_checks_arguments(tmp_path):
    with pytest.raises(printing.PrintError):
        printing.print_pdf(tmp_path / "none.pdf", "Office_A")
    (tmp_path / "a.pdf").write_bytes(b"%PDF")
    with pytest.raises(printing.PrintError, match="プリンタ"):
        printing.print_pdf(tmp_path / "a.pdf", "")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows の印刷の仕組み")
def test_windows_print_to_pdf_printer(pdfs, tmp_path):
    """Windows に入っている「Microsoft Print to PDF」に、ファイルへ書き出す形で通す。"""
    names, _ = printing.list_printers()
    print("プリンタ:", names)
    if "Microsoft Print to PDF" not in names:
        pytest.skip("Microsoft Print to PDF がありません")
    for pdf in pdfs:
        out = tmp_path / f"printed_{pdf.stem}.pdf"
        printing._print_windows(pdf, "Microsoft Print to PDF", 1, output_file=str(out))
        assert out.exists() and out.stat().st_size > 1000
