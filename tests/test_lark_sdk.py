"""The real lark_oapi client has the attribute paths the bot calls (a typo here only shows up in production logs)."""
import lark_oapi as lark


def test_reaction_api_path_exists_on_the_installed_sdk():
    c = lark.Client.builder().app_id("a").app_secret("b").build()
    assert hasattr(c.im.v1, "message_reaction") and hasattr(c.im.v1.message_reaction, "create")
    for name in ("create", "reply", "delete"):
        assert hasattr(c.im.v1.message, name)


def test_lark_react_uses_message_reaction(monkeypatch):
    from types import SimpleNamespace as NS
    from app.config import Config
    from app.core.lark import Lark
    calls = []
    lk = Lark.__new__(Lark)
    lk.cfg = Config()
    lk.client = NS(im=NS(v1=NS(message_reaction=NS(create=lambda req: calls.append(req) or NS(success=lambda: True)))))
    lk.react("om_1")
    assert len(calls) == 1
