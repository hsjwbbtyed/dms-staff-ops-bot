import pytest

from app.router import QUERY_ORG, route


@pytest.mark.parametrize("text", ["查车队 TPA-TGD", "车队 TPA-TGD 存在吗", "TPA-TGD 是否存在", "check fleet TPA-TGD exists",
                                  "查 TPA-TGD 组织", "fleet TPA-TGD exist?", "有没有 TPA-TGD 这个车队"])
def test_fleet_exists_phrasings(text):
    r = route("@_user_1 " + text)
    assert r and r.feature == QUERY_ORG and r.words == ("TPA-TGD",), (text, r)


def test_phone_commands_are_untouched():
    assert route("查 7725550001").feature == "query"
    assert route("添加 7725550001 LDJ-M88 Driver").feature == "fleet_add"
