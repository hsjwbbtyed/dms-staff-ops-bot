# dms-staff-ops-bot

Lark 群机器人：在群里 @ 它，完成 DMS 员工的日常运维操作。一个应用、一个进程、一份 DMS 登录；每个功能独立开关、独立白名单、独立 dry run。

| 功能 | 指令 | 说明 |
|---|---|---|
| 在职状态 | `@bot 离职 <手机号>` / `@bot 在职 <手机号>` | 仅外部员工；已是目标状态则不改 |
| 重置密码 | `@bot 重置 <手机号>` | 外部、内部员工；需点确认卡片。可加 `内部` / `外部` 指定类型 |

所有指令可加 `dry` 或 `试运行`：只预览，不写入。

## 行为

**输入校验（不调 DMS）**：手机号须为 10 位（11 位且首位为 1 会去掉 1），区号不能以 0/1 开头；不合格直接回复原因。

**结果反馈**
- 成功：在提问消息上打 `DONE` 表情，并回复「工号 · 脱敏姓名 · 岗位 · 站点」，便于发现找错人。
- 查不到：群里回「xxx 不存在，请核对手机号后重发」，**不打扰 owner**。
- 异常（多条匹配、详情手机号不符、保存后状态没变、DMS 报错、token 失效、邮箱查不到）：群里回「已转人工」，同时私信 `OWNER_OPEN_ID` 详情。

**重置密码的邮箱规则**
- 外部员工：不在 Lark 群里，通常由内部同事代问。bot 取**提问人**的 Lark 工号（`employee_no`）→ 到 DMS「内部员工管理」查该工号对应的邮箱 → 填入 DMS 重置所需的邮箱框。邮箱永远不取自消息文本，且须在 `RESET_EMAIL_DOMAINS` 内。
- 内部员工：由 DMS 直接发到系统里已存的邮箱。
- 只有发起人本人能点确认；同一张卡片只执行一次；非在职员工不重置。

**审计**：每次操作写入 SQLite `audit` 表（`feature` 列区分功能）。写 DMS **之前**先记 `attempt`，之后记 `ok`；审计写不进去则不改 DMS。手机号、邮箱脱敏，记录发起人、群、消息 ID、工号、前后状态、是否 dry run。

## 结构

```
main.py                 入口
app/
  config.py             环境变量；每个功能一份 FeatureCfg（开关 / dry run / 群与人白名单）
  router.py             关键词 → 功能（新增功能只需在此加一条路由）
  bot.py                Lark 事件、确认卡片回调、异常转 owner
  core/                 共用：dms.py（请求 / 登录 / 保活）、lark.py、security.py、audit.py、outcome.py
  features/             status.py（在职状态）、reset_pwd.py（重置密码）
tests/                  27 个单测，DMS 响应格式取自真实 HAR
```

加新功能（如改手机号）：新建 `features/xxx.py`，在 `config.py` 加一组 `XXX_*` 开关，在 `router.py` 加关键词，在 `bot.py` 分发。

## DMS 接口

认证：`Authorization: Bearer <JWT>` + 固定头 `auth-tag-x`。`status`：`"0"` 在职，`"1"` 离职。

| 用途 | 请求 | 状态 |
|---|---|---|
| 搜索外部员工 | `POST /bas-baseapi/pc/user-info/externalStaffUserPage/desensitize` | HAR 已验证 |
| 员工详情 | `POST /bas-baseapi/pc/user-info/getUserDetail` `{userIdStr}` | HAR 已验证 |
| 保存（改状态） | `POST /bas-baseapi/pc/user-info/externalStaffUserUpdate`，整条记录回传，仅改 `status` | HAR 已验证 |
| 重置 / 发送密码 | `GET .../resetPwd/{userIdStr}`、`POST .../sendUserPwd {email,userId}` | 来自旧版抓包 |
| **内部员工**：搜索、按工号查邮箱、重置 | — | **未抓包，代码里抛 `DmsNotSupported`，触发时转人工** |

改状态时保存前后各读一次详情，确认状态确实变了。

## 从零跑起来

Python 3.10+。

**1. 取代码**
```bash
git clone https://github.com/hsjwbbtyed/dms-staff-ops-bot.git && cd dms-staff-ops-bot
pip install -r requirements.txt
cp .env.example .env      # 机密只放 .env（已在 .gitignore），勿提交、勿贴聊天
```

**2. 建 Lark 应用**：开放平台（国际版 open.larksuite.com；飞书中国区设 `LARK_DOMAIN=feishu`）→ 企业自建应用 → 添加机器人能力 → 权限：
`im:message.group_at_msg`、`im:message:send_as_bot`、`im:message.reactions:write_only`、通讯录里读取用户**工号**与邮箱的权限（权限名以后台为准）。复制 App ID / Secret 到 `.env`。

**3. 填 DMS token（临时方案）**：浏览器登录 DMS → F12 → Network → 任一 `prod-api` 请求 → 复制 `Authorization: Bearer ` 之后的内容到 `DMS_TOKEN`。会过期；过期时 bot 私信 owner。长期方案：向 DMS 管理员要免验证码的服务账号或长期 token。`DMS_KEEPALIVE_S` 定时保活以防闲置掉线（效果待实测）。

**4. 首次启动拿 chat_id / open_id**
1. 保持两个 `*_DRY_RUN=true`，白名单与 `OWNER_OPEN_ID` 留空，`python main.py`
2. 开放平台：事件与回调 → 长连接，订阅 `im.message.receive_v1`，回调订阅 `card.action.trigger`（保存前 bot 须在运行）→ 创建版本并发布 → 把机器人拉进测试群
3. 群里 `@bot 离职 1234567890`，bot 会回复该群 `chat_id`，填入 `STATUS_ALLOWED_CHAT_IDS` / `RESET_ALLOWED_CHAT_IDS`
4. 你的 open_id：`sqlite3 audit.db "select requester_open_id from audit where event='denied' order by id desc limit 1"`，填入 `OWNER_OPEN_ID`
5. 重启

**5. 联调**：先 dry run（正常号、9 位号、不存在的号各一次）→ 用测试账号把 `*_DRY_RUN=false` 真改一次再改回 → 查审计里有 `attempt`、`ok`：
```bash
sqlite3 audit.db "select ts,feature,event,target_user_no,detail from audit order by id desc limit 10"
```
6. 部署到常驻服务器（长连接，须 24 小时在线）。

## 测试账号（DMS 外部员工，仅用于联调）
- 姓名：reset test
- 手机号：1121202600

联调只用这个账号，不要拿真人账号测试。DMS 对重复发送有限流（code 1100020），连续测试请间隔一段时间。

## 配置要点

| 变量 | 说明 |
|---|---|
| `STATUS_*` / `RESET_*` | 各功能的 `ENABLED`、`DRY_RUN`（默认 true）、`ALLOWED_CHAT_IDS`、`ALLOWED_OPEN_IDS`（空 = 群内任何人） |
| `RESET_EMAIL_DOMAINS` | 重置密码时，为提问人查到的邮箱必须属于这些域名 |
| `INTERNAL_ENABLED` | 内部员工支持，接口抓包前保持 `false` |
| `OWNER_OPEN_ID` | 异常、token 失效的接收人 |
| `RATE_LIMIT_*` | 每人每时间窗口的最大次数 |

## 待办 / 待确认
- 抓包「内部员工管理」：搜索、按工号查邮箱、重置密码，实现 `core/dms.py` 中三个 `DmsNotSupported` 方法后设 `INTERNAL_ENABLED=true`
- 登录自动化（密码前端加密 + 偶发验证码）未实现，暂用 `DMS_TOKEN`
- 确认 Lark 权限名与 `employee_no` 可读
- 旧版只做重置的 `audit.db` 可直接沿用，首次启动自动补列
