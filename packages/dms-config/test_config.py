from dms_config import csv_env


def test_csv_env(monkeypatch):
    monkeypatch.delenv("EXAMPLE_LIST", raising=False)
    assert csv_env("EXAMPLE_LIST") == []
    assert csv_env("EXAMPLE_LIST", " a, ,B ") == ["a", "B"]
    monkeypatch.setenv("EXAMPLE_LIST", "")
    assert csv_env("EXAMPLE_LIST", "fallback") == []
    monkeypatch.setenv("EXAMPLE_LIST", "A,B")
    assert csv_env("EXAMPLE_LIST") == ["A", "B"]
