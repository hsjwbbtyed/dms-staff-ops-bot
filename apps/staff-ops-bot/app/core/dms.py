"""兼容层：DMS 客户端已移到 packages/dms_core（dms_core.client）。

这里把本模块直接替换成它，所以 `app.core.dms` 的所有 import 和测试里的 monkeypatch 都照旧生效。
新代码请直接 `from dms_core import ...`。
"""
import sys

from dms_core import client as _client

sys.modules[__name__] = _client
