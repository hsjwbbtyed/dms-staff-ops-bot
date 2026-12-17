"""真实 DMS 适配器：鉴权、token 续期、自动登录、限流重试全部复用机器人的 app.core.dms.DmsClient。

问题件工作台（接口来自浏览器 HAR，未用真实账号联调）：
  查询  POST /epss/web/work/all/page?pageNum=&pageSize=
  关单  POST /epss/web/abnormal/complete  {ids, handleResultDetail, handleResultDetailSub, remark}
派送任务列表：机器人的 DmsClient.driver_tasks() 已有 /task-service/.../hubAssignTask/pageList（只读），
  控制台还没接；编辑/推送/撤回等写接口尚未抓包。

配置与机器人共用同一套环境变量（DMS_BASE_URL / DMS_AUTH_TAG / DMS_TOKEN / DMS_USERNAME / DMS_PASSWORD /
DMS_TOKEN_PLUGIN_*），见仓库 docs/CONFIG.md。另有 CLOSE_REASONS_FILE：关单原因字典，默认 data/close_reasons.json。
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from typing import Dict, List

from app.config import Config
from app.core.dms import (DmsAuthError, DmsClient, DmsError, LoginTokenProvider, PluginTokenProvider,
                          StaticTokenProvider)

from ..models import ProblemItem
from .base import DmsAdapter

APP_ROOT = Path(__file__).resolve().parents[2]          # apps/ops-console


class EpssClient(DmsClient):
    """问题件工作台（epss）的接口。只加业务方法，HTTP/鉴权/重试都用父类的 _call。"""

    def problem_page(self, body: dict, page: int, size: int) -> dict:
        return self._call("POST", f"/epss/web/work/all/page?pageNum={page}&pageSize={size}", json=body).get("data") or {}

    def abnormal_complete(self, ids: List[int], detail: str, detail_sub: str | None, remark: str) -> None:
        body = {"ids": ids, "handleResultDetail": detail, "remark": remark}
        if detail_sub:
            body["handleResultDetailSub"] = detail_sub
        self._call("POST", "/epss/web/abnormal/complete", json=body)


def build_client(cfg: Config | None = None, transport=None) -> tuple[EpssClient, bool]:
    """与机器人 main.py 相同的 token 选择逻辑。返回 (client, 是否配置了任何凭证)。"""
    cfg = cfg or Config.from_env()
    login = (LoginTokenProvider(cfg.dms_username, cfg.dms_password, cfg.dms_login_url)
             if cfg.dms_username and cfg.dms_password else None)
    tokens = StaticTokenProvider(cfg.dms_token, fallback=login) if cfg.dms_token else (login or LoginTokenProvider("", ""))
    if cfg.token_plugin_config:
        target = cfg.token_plugin_target or str(Path(cfg.token_plugin_config).with_name("bot-token.env"))
        tokens = PluginTokenProvider(cfg.token_plugin_config, target)
    has_auth = bool(cfg.dms_token or login or cfg.token_plugin_config)
    return EpssClient(cfg.dms_base_url, cfg.dms_auth_tag, tokens, transport=transport,
                      rate_limit_wait_s=cfg.dms_rate_limit_wait_s), has_auth


class DmsConsoleAdapter(DmsAdapter):
    name = "dms"

    def __init__(self, client: EpssClient | None = None, has_auth: bool = True, reasons_file: str | None = None):
        if client is None:
            client, has_auth = build_client()
        self.client, self.has_auth = client, has_auth
        self.reasons_file = Path(reasons_file or os.environ.get("CLOSE_REASONS_FILE", APP_ROOT / "data" / "close_reasons.json"))

    def _need_auth(self):
        if not self.has_auth:
            raise DmsAuthError(401, "未配置 DMS 凭证（DMS_TOKEN / DMS_USERNAME+DMS_PASSWORD / token 插件）")

    # ---------- 问题件工作台 ----------
    def list_problems(self, waybill_nos=None, status_name=None):
        self._need_auth()
        end = datetime.date.today()
        begin = end - datetime.timedelta(days=30)
        body = {
            "orderNumberType": 1, "orderNumberList": waybill_nos or [], "numberCodeList": [],
            "createGroupIdList": [], "dutyGroupList": [], "dutyGroupCategory": 0, "handleResultList": [],
            "arbitrationHandlerIdList": [], "assigneeGroupList": [], "handleCommandList": [],
            "beginTime": f"{begin} 00:00:00", "endTime": f"{end} 23:59:59", "timeType": 1, "sort": 4,
        }
        out: List[ProblemItem] = []
        for page in range(1, 11):                       # 最多 10 页 × 50 条
            data = self.client.problem_page(body, page, 50)
            for it in data.get("list") or []:
                i18n = it.get("i18nFields") or {}
                p = ProblemItem(
                    id=it["id"], waybill_no=it.get("waybillNo", ""),
                    type_name=i18n.get("numberCodeI18nName") or str(it.get("numberCode")),
                    sub_type_name=i18n.get("subNumberCodeI18nName"),
                    status_name=i18n.get("statusI18nName") or str(it.get("status")),
                    command_name=i18n.get("handleCommandI18nName"), create_date=it.get("createDate"))
                if not status_name or p.status_name == status_name:
                    out.append(p)
            if page >= int(data.get("pages") or 0):
                break
        return out

    def list_close_reasons(self):
        if not self.reasons_file.exists():
            raise NotImplementedError(f"关单原因字典不存在：{self.reasons_file}")
        return json.loads(self.reasons_file.read_text(encoding="utf-8"))["reasons"]

    def close_problems(self, ids, reason, sub_reason, remark) -> Dict[str, str]:
        self._need_auth()
        try:
            self.client.abnormal_complete(ids, reason, sub_reason, remark)
        except DmsAuthError:
            raise
        except DmsError as e:                           # 含限流 1100020：DMS 没执行，整批失败
            return {str(i): f"失败：{e.msg or e}" for i in ids}
        return {str(i): "成功" for i in ids}            # DMS 只返回整体结果，逐单状态需关单后再查询确认

    # ---------- 派送任务列表：待接入 ----------
    def _todo(self, what: str):
        raise NotImplementedError(f"DMS 适配器尚未接入：{what}")

    def list_tasks(self, station=None, status=None, dispatcher=None, keyword=None): self._todo("查询派送任务")
    def get_task(self, code): self._todo("查询单个任务")
    def list_dispatchers(self, station=None): self._todo("查询派送方列表")
    def list_couriers(self, station=None): self._todo("查询快递员列表")
    def update_task(self, code, new_dispatcher, pre_courier): self._todo("编辑任务")
    def run_action(self, action, codes): self._todo(f"任务操作 {action}")
