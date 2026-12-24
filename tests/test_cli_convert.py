"""The CLI converts existing HTML without fetching it again."""

import io
from unittest.mock import AsyncMock

import pytest

from mdcrawl.cli import main

HTML = "<html><script>hidden_code()</script><h1>Saved heading</h1><p>Body</p></html>"


def test_convert_local_file(tmp_path, monkeypatch, capsys):
    path = tmp_path / "saved page.html"
    path.write_text(HTML, encoding="utf-8")
    fetch = AsyncMock(side_effect=AssertionError("must not fetch local HTML"))
    monkeypatch.setattr("mdcrawl.fetch.fetch_text", fetch)
    assert main(["convert", str(path)]) == 0
    captured = capsys.readouterr()
    assert "# Saved heading" in captured.out
    assert "hidden_code" not in captured.out
    assert captured.err == ""
    fetch.assert_not_called()


def test_convert_stdin(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(HTML))
    fetch = AsyncMock(side_effect=AssertionError("must not fetch stdin"))
    monkeypatch.setattr("mdcrawl.fetch.fetch_text", fetch)
    assert main(["convert", "-"]) == 0
    captured = capsys.readouterr()
    assert "# Saved heading" in captured.out
    assert "hidden_code" not in captured.out
    assert captured.err == ""
    fetch.assert_not_called()


def test_convert_missing_file(tmp_path, capsys):
    assert main(["convert", str(tmp_path / "missing.html")]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error:")


def test_convert_replaces_invalid_utf8(tmp_path, capsys):
    path = tmp_path / "legacy.html"
    path.write_bytes(b"<p>caf\xe9</p>")
    assert main(["convert", str(path)]) == 0
    assert "caf\ufffd" in capsys.readouterr().out


@pytest.mark.parametrize("url", ["http://example.test/page", "HTTPS://example.test/page"])
def test_convert_url_still_fetches(url, monkeypatch, capsys):
    fetch = AsyncMock(return_value=HTML)
    monkeypatch.setattr("mdcrawl.fetch.fetch_text", fetch)
    assert main(["convert", url]) == 0
    fetch.assert_awaited_once_with(url)
    assert "# Saved heading" in capsys.readouterr().out
