"""Numeric settings fail with their variable name before services start."""

from unittest.mock import Mock

import pytest

from mdcrawl.cli import main
from mdcrawl.config import Settings

FIELDS = {
    "MDCRAWL_FETCH_TIMEOUT": "fetch_timeout",
    "MDCRAWL_MAX_PAGE_BYTES": "max_page_bytes",
    "MDCRAWL_WORKER_CONCURRENCY": "worker_concurrency",
    "MDCRAWL_TASK_RESULT_TTL": "task_result_ttl",
    "MDCRAWL_LLM_MAX_CHARS": "llm_max_chars",
}


@pytest.fixture(autouse=True)
def clean_numeric_settings(monkeypatch):
    for name in FIELDS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("mdcrawl.config.load_dotenv", lambda: None)


@pytest.mark.parametrize("name", FIELDS)
@pytest.mark.parametrize("value", ["20s", "0", "-1"])
def test_invalid_numeric_settings_name_variable(name, value, monkeypatch):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        Settings.from_env()


@pytest.mark.parametrize("name, field", FIELDS.items())
@pytest.mark.parametrize("value", [None, "", "1", "42"])
def test_numeric_defaults_and_positive_values(name, field, value, monkeypatch):
    if value is not None:
        monkeypatch.setenv(name, value)
    settings = Settings.from_env()
    expected = int(value) if value else getattr(Settings(), field)
    assert getattr(settings, field) == expected


@pytest.mark.parametrize("command", ["serve", "worker"])
def test_cli_rejects_invalid_settings_before_starting(command, monkeypatch, capsys):
    server = Mock()
    worker = Mock()
    monkeypatch.setattr("uvicorn.run", server)
    monkeypatch.setattr("mdcrawl.worker.run", worker)
    monkeypatch.setenv("MDCRAWL_FETCH_TIMEOUT", "20s")
    with pytest.raises(SystemExit) as exc:
        main([command])
    assert exc.value.code == 2
    server.assert_not_called()
    worker.assert_not_called()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "MDCRAWL_FETCH_TIMEOUT" in captured.err
    assert "Traceback" not in captured.err
