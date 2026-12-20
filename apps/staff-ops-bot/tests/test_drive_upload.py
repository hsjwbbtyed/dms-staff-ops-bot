import types

import pytest

from app import drive_upload


class _Resp:
    def __init__(self, ok, token="tok", code=0, msg=""):
        self._ok, self.code, self.msg = ok, code, msg
        self.data = types.SimpleNamespace(file_token=token)

    def success(self):
        return self._ok


def _lark(resp, seen):
    def upload_all(req):
        b = req.request_body
        seen.update(name=b.file_name, parent=b.parent_node, ptype=b.parent_type, size=b.size)
        return resp
    file_api = types.SimpleNamespace(upload_all=upload_all)
    client = types.SimpleNamespace(drive=types.SimpleNamespace(v1=types.SimpleNamespace(file=file_api)))
    return types.SimpleNamespace(client=client)


def test_upload_sends_folder_name_and_size(tmp_path):
    p = tmp_path / "a.db.gz"
    p.write_bytes(b"12345")
    seen = {}
    assert drive_upload.upload(_lark(_Resp(True, "ft1"), seen), str(p), "fld123", "x.gz") == "ft1"
    assert seen == {"name": "x.gz", "parent": "fld123", "ptype": "explorer", "size": 5}


def test_upload_failure_raises_with_lark_message(tmp_path):
    p = tmp_path / "a"
    p.write_bytes(b"1")
    with pytest.raises(RuntimeError, match="99991672"):
        drive_upload.upload(_lark(_Resp(False, code=99991672, msg="no scope"), {}), str(p), "f")


def test_upload_refuses_over_20mb(tmp_path, monkeypatch):
    p = tmp_path / "big"
    p.write_bytes(b"1")
    monkeypatch.setattr(drive_upload, "MAX_SINGLE", 0)
    with pytest.raises(RuntimeError, match="20 MB"):
        drive_upload.upload(_lark(_Resp(True), {}), str(p), "f")


def test_cli_needs_credentials(monkeypatch, capsys):
    monkeypatch.delenv("LARK_APP_ID", raising=False)
    monkeypatch.delenv("LARK_APP_SECRET", raising=False)
    assert drive_upload.main(["f.txt", "--folder=abc"]) == 2
