import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from lc.config import Settings  # noqa: E402
from lc.main import create_app  # noqa: E402


@pytest.fixture()
def settings(tmp_path):
    return Settings(db_path=str(tmp_path / "t.db"), media_dir=str(tmp_path / "media"), cors_origins=[])


@pytest.fixture()
def client(settings):
    return TestClient(create_app(settings))
