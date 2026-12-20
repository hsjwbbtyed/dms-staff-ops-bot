"""从环境变量读取 DMS 连接配置（变量名与机器人一致，见 apps/staff-ops-bot/docs/CONFIG.md）。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .client import LoginTokenProvider, PluginTokenProvider, StaticTokenProvider


@dataclass
class DmsSettings:
    base_url: str = "https://dms.gofoexpress.com/prod-api"
    auth_tag: str = "unauthorized"
    token: str = ""
    username: str = ""
    password: str = ""
    login_url: str = "https://dms.gofoexpress.com/login"
    token_plugin_config: str = ""
    token_plugin_target: str = ""
    rate_limit_wait_s: float = 30

    @classmethod
    def from_env(cls) -> "DmsSettings":
        e = os.getenv
        return cls(
            base_url=e("DMS_BASE_URL", cls.base_url).rstrip("/"),
            auth_tag=e("DMS_AUTH_TAG", cls.auth_tag),
            token=e("DMS_TOKEN", ""),
            username=e("DMS_USERNAME", ""),
            password=e("DMS_PASSWORD", ""),
            login_url=e("DMS_LOGIN_URL", cls.login_url),
            token_plugin_config=e("DMS_TOKEN_PLUGIN_CONFIG", ""),
            token_plugin_target=e("DMS_TOKEN_PLUGIN_TARGET", ""),
            rate_limit_wait_s=float(e("DMS_RATE_LIMIT_WAIT_S", "30")),
        )

    @property
    def has_auth(self) -> bool:
        return bool(self.token or (self.username and self.password) or self.token_plugin_config)


def build_token_provider(s: DmsSettings):
    """与机器人 main.py 相同的 token 选择顺序：插件 > 静态 token（可回退登录）> 账号密码登录。"""
    login = LoginTokenProvider(s.username, s.password, s.login_url) if s.username and s.password else None
    tokens = StaticTokenProvider(s.token, fallback=login) if s.token else (login or LoginTokenProvider("", ""))
    if s.token_plugin_config:
        target = s.token_plugin_target or str(Path(s.token_plugin_config).with_name("bot-token.env"))
        tokens = PluginTokenProvider(s.token_plugin_config, target)
    return tokens
