"""连接真实 DMS：鉴权、token 续期、自动登录、token 插件、限流重试全部复用机器人的 app.core.dms.DmsClient。

各功能模块不直接建 HTTP 连接，只通过 DmsGateway.call() 调接口，接口路径写在各自的 backend.py 里。
配置沿用机器人的环境变量（DMS_BASE_URL / DMS_AUTH_TAG / DMS_TOKEN / DMS_USERNAME / DMS_PASSWORD /
DMS_TOKEN_PLUGIN_*），见仓库 docs/CONFIG.md。
"""
from __future__ import annotations

from pathlib import Path

from dms_core import DmsAuthError, DmsClient, DmsSettings, StaticTokenProvider, build_token_provider  # noqa: F401


class ConsoleDmsClient(DmsClient):
    def call(self, method: str, path: str, json: dict | None = None) -> dict:
        return self._call(method, path, json=json)


def build_client(cfg: DmsSettings | None = None, transport=None) -> tuple[ConsoleDmsClient, bool]:
    """与机器人相同的 token 选择逻辑（dms_core.build_token_provider）。返回 (client, 是否配置了任何凭证)。"""
    cfg = cfg or DmsSettings.from_env()
    client = ConsoleDmsClient(cfg.base_url, cfg.auth_tag, build_token_provider(cfg), transport=transport,
                              rate_limit_wait_s=cfg.rate_limit_wait_s)
    return client, cfg.has_auth


class DmsGateway:
    def __init__(self, client: ConsoleDmsClient | None = None, has_auth: bool = True):
        if client is None:
            client, has_auth = build_client()
        self.client, self.has_auth = client, has_auth

    def call(self, method: str, path: str, json: dict | None = None) -> dict:
        if not self.has_auth:            # 没配凭证就不打 DMS
            raise DmsAuthError(401, "未配置 DMS 凭证（DMS_TOKEN / DMS_USERNAME+DMS_PASSWORD / token 插件）")
        return self.client.call(method, path, json)

    def data(self, method: str, path: str, json: dict | None = None) -> dict:
        return self.call(method, path, json).get("data") or {}
