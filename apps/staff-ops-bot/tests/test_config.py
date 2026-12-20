import os

from app.config import Config
from main import _load_dotenv


def test_dotenv_ignores_trailing_comments_comment_lines_and_quotes(tmp_path, monkeypatch):
    for k in ("T_DOMAIN", "T_QUOTED", "T_URL", "T_EMPTY"):
        monkeypatch.delenv(k, raising=False)
    f = tmp_path / ".env"
    f.write_text('T_DOMAIN=feishu   # lark = intl, feishu = china\n'
                 '# a full-line comment\n'
                 'T_QUOTED="ou_1=a@gofo.com"\n'
                 'T_URL=https://x.example/a#frag\n'          # a '#' without leading space is data
                 'T_EMPTY=                # nothing here\n', encoding="utf-8")
    _load_dotenv(str(f))
    assert os.environ["T_DOMAIN"] == "feishu"
    assert os.environ["T_QUOTED"] == "ou_1=a@gofo.com"
    assert os.environ["T_URL"] == "https://x.example/a#frag"
    assert os.environ["T_EMPTY"] == ""


def test_real_environment_wins_over_dotenv(tmp_path, monkeypatch):
    monkeypatch.setenv("T_DOMAIN", "from-env")
    f = tmp_path / ".env"
    f.write_text("T_DOMAIN=from-file\n", encoding="utf-8")
    _load_dotenv(str(f))
    assert os.environ["T_DOMAIN"] == "from-env"


def test_email_map_parsing_is_case_and_space_insensitive(monkeypatch):
    monkeypatch.setenv("RESET_EMAIL_MAP", " OU_ABC = Alice@Gofo.COM ,ou_def=bob@gofo.com ,, bad-entry")
    assert Config.from_env().reset_email_map == {"ou_abc": "alice@gofo.com", "ou_def": "bob@gofo.com"}
