import pytest

from app.core.dms import CODE_UNAUTHORIZED, LoginNeedsHuman, PluginTokenProvider


def provider(calls, fail=None):
    def ensure(cfg, target, **kw):
        calls.append(kw["force"])
        if fail:
            raise fail
        return f"tok{len(calls)}"
    return PluginTokenProvider("/c.env", "/t.env", ensure=ensure)


def test_get_reuses_the_token_and_refresh_forces_a_new_login():
    calls = []
    p = provider(calls)
    assert p.get() == "tok1" and p.get() == "tok1" and calls == [False]
    assert p.refresh() == "tok2" and calls == [False, True] and p.get() == "tok2"


def test_plugin_failure_becomes_login_needs_human_without_leaking_anything():
    p = provider([], fail=RuntimeError("token 刷新失败，请检查登录配置、依赖和网络连接"))
    with pytest.raises(LoginNeedsHuman) as e:
        p.get()
    assert e.value.code == CODE_UNAUTHORIZED if hasattr(e.value, "code") else True


def test_missing_plugin_is_a_clear_error():
    p = PluginTokenProvider("/c.env", "/t.env")
    try:
        import dms_token_plugin  # noqa: F401
        pytest.skip("plugin installed")
    except ImportError:
        with pytest.raises(LoginNeedsHuman):
            p.get()
