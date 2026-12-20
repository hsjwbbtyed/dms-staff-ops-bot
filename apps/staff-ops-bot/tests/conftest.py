import sys
from pathlib import Path

_DMS_CORE = str(Path(__file__).resolve().parents[3] / "packages" / "dms_core")   # 没 pip install -e 时的兜底
if _DMS_CORE not in sys.path:
    sys.path.insert(0, _DMS_CORE)

import pytest


@pytest.fixture(autouse=True)
def _own_cwd(tmp_path, monkeypatch):
    """Tests that build a Config() without audit_db_path would all share ./audit.db (undo snapshots) and lock each other."""
    monkeypatch.chdir(tmp_path)
