"""连接真实 DMS：鉴权、token 续期、自动登录、token 插件、限流重试全部复用机器人的 app.core.dms.DmsClient。

各功能模块不直接建 HTTP 连接，只通过 DmsGateway.call() 调接口，接口路径写在各自的 backend.py 里。
配置沿用机器人的环境变量（DMS_BASE_URL / DMS_AUTH_TAG / DMS_TOKEN / DMS_USERNAME / DMS_PASSWORD /
DMS_TOKEN_PLUGIN_*），见仓库 docs/CONFIG.md。
"""
from __future__ import annotations

from pathlib import Path

from app.config import Config
from app.core.dms import (DmsAuthError, DmsClient, LoginTokenProvider, PluginTokenProvider,
                          StaticTokenProvider)


class ConsoleDmsClient(DmsClient):
    def call(self, method: str, path: str, json: dict | None = None) -> dict:
        return self._call(method, path, json=json)


def build_client(cfg: Config | None = None, transport=None) -> tuple[ConsoleDmsClient, bool]:
    """与机器人 main.py 相同的 token 选择逻辑。返回 (client, 是否配置了任何凭证)。"""
    cfg = cfg or Config.from_env()
    login = (LoginTokenProvider(cfg.dms_username, cfg.dms_password, cfg.dms_login_url)
             if cfg.dms_username and cfg.dms_password else None)
    tokens = StaticTokenProvider(cfg.dms_token, fallback=login) if cfg.dms_token else (login or LoginTokenProvider("", ""))
    if cfg.token_plugin_config:
        target = cfg.token_plugin_target or str(Path(cfg.token_plugin_config).with_name("bot-token.env"))
        tokens = PluginTokenProvider(cfg.token_plugin_config, target)
    has_auth = bool(cfg.dms_token or login or cfg.token_plugin_config)
    return ConsoleDmsClient(cfg.dms_base_url, cfg.dms_auth_tag, tokens, transport=transport,
                            rate_limit_wait_s=cfg.dms_rate_limit_wait_s), has_auth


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
