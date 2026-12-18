import pytest


@pytest.fixture(autouse=True)
def _own_cwd(tmp_path, monkeypatch):
    """Tests that build a Config() without audit_db_path would all share ./audit.db (undo snapshots) and lock each other."""
    monkeypatch.chdir(tmp_path)
