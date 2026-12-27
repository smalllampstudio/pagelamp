import subprocess
import sys
import pytest

from pagelamp.cli import _looks_like_url, build_parser, main


def test_typo_is_not_read_as_a_url():
    assert not _looks_like_url("red")
    assert _looks_like_url("example.com")
    with pytest.raises(SystemExit) as e:
        main(["red", "https://example.com"])
    assert e.value.code == 2


@pytest.mark.parametrize("args", [
    ["read", "x.com", "--max-browser-pages", "0"],
    ["read", "x.com", "--timeout", "0"],
    ["read", "x.com", "--max-chars", "-5"],
    ["serve", "--port", "99999"],
])
def test_bad_numbers_are_rejected(args):
    with pytest.raises(SystemExit) as e:
        build_parser().parse_args(args)
    assert e.value.code == 2


def test_failed_run_leaves_output_file_alone(tmp_path):
    out = tmp_path / "out.md"
    out.write_text("keep me", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        main(["read", "http://127.0.0.1:9/nothing", "-o", str(out)])  # private: refused at once
    assert e.value.code == 1 and out.read_text(encoding="utf-8") == "keep me"


def test_missing_output_folder_is_a_short_error(tmp_path, capsys, monkeypatch):
    from pagelamp.core import Page, Reader

    async def fake(self, urls, **kw):
        return [Page(url=u, ok=True, markdown="text", chars=4) for u in urls]

    monkeypatch.setattr(Reader, "read_many", fake)
    (tmp_path / "afile").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        main(["read", "example.com", "-o", str(tmp_path / "afile" / "out.md")])
    assert e.value.code == 1
    assert "could not write" in capsys.readouterr().err


def test_local_files_are_read(tmp_path, capsys):
    import sys
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
    from test_formats import make_xlsx

    sheet = tmp_path / "prices.xlsx"
    sheet.write_bytes(make_xlsx())
    page = tmp_path / "page.html"
    page.write_text("<html><head><title>Local</title></head><body><article><h1>Local page</h1><p>"
                    + "Words on a saved page. " * 30 + "</p></article></body></html>", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        main([str(sheet), str(page)])
    out = capsys.readouterr().out
    assert e.value.code == 0
    assert "| Pro | 9.99 |" in out and "Words on a saved page" in out


def test_output_folders_are_created_and_missing_files_are_named(tmp_path, capsys, monkeypatch):
    from pagelamp.core import Page, Reader

    async def fake(self, urls, **kw):
        return [Page(url=u, ok=True, markdown="text", chars=4) for u in urls]

    monkeypatch.setattr(Reader, "read_many", fake)
    with pytest.raises(SystemExit) as e:
        main(["read", "example.com", "-o", str(tmp_path / "new" / "out.md")])
    assert e.value.code == 0 and (tmp_path / "new" / "out.md").exists()
    with pytest.raises(SystemExit) as e:
        main(["read", "nothere.html"])
    assert e.value.code == 1 and "no such file" in capsys.readouterr().err


def test_links_of_a_saved_page_do_not_hold_the_page(tmp_path, capsys):
    page = tmp_path / "page.html"
    page.write_text("<html><body><main><h1>Lamps</h1><p>" + "Words on a saved page. " * 30
                    + "See <a href='?size=2'>the large one</a>, <a href='/all.html'>all</a> or <a href=''>none</a>.</p></main></body></html>", encoding="utf-8")
    for more in ([], ["--full-page"]):
        with pytest.raises(SystemExit):
            main(["read", *more, str(page)])
        out = capsys.readouterr().out
        assert "raw:" not in out and "about:" not in out and "[all](/all.html)" in out and "or none" in out


def test_output_is_utf8_on_any_system(monkeypatch):
    import io
    import sys

    from pagelamp.cli import _utf8_output

    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    _utf8_output()
    sys.stdout.write("中文 ✓")
    sys.stdout.flush()
    assert raw.getvalue().decode("utf-8") == "中文 ✓"


def test_paths_as_windows_writes_them():
    from pagelamp.cli import _looks_like_missing_file

    assert _looks_like_missing_file(r"C:\notes\page") and _looks_like_missing_file(r"\\server\page")
    assert not _looks_like_missing_file("docs.python.org/3") and not _looks_like_missing_file("a:b")


def test_nothing_is_said_about_a_package_that_is_not_needed(tmp_path):
    told = "<p>Last winter we carried the lamp up to the tower and wrote down every evening how long the oil lasted.</p>" * 6
    page = tmp_path / "story.html"
    page.write_text(f"<html><head><title>A lamp</title></head><body><article><h1>A lamp</h1>{told}</article></body></html>", encoding="utf-8")
    done = subprocess.run([sys.executable, "-m", "pagelamp", str(page)], capture_output=True, encoding="utf-8", timeout=60)
    assert "up to the tower" in done.stdout and not done.stderr
