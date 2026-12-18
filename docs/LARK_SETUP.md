# Lark 应用配置清单

本机器人（dms-staff-ops-bot）在 Lark 开放平台上的配置步骤。完整的运行说明见 README.md，这里只列开放平台里要点的地方。
国际版入口 `open.larksuite.com`（`LARK_DOMAIN=lark`），国内飞书入口 `open.feishu.cn`（`LARK_DOMAIN=feishu`）。应用必须建在与 `LARK_DOMAIN` 一致的平台上。

建议新建一个专用应用，不要和问答类机器人（如数字分身）共用：事件订阅会互相抢，且本机器人需要读取邮箱等敏感权限。

## 1. 创建应用
1. 开放平台 → 创建企业自建应用，名称例如「DMS 员工运维」。图标、名称、描述之后都可以在「凭证与基础信息」里修改。
2. 添加应用能力 → 机器人。
3. 「凭证与基础信息」复制 App ID 和 App Secret，填入本机 `.env`（`LARK_APP_ID`、`LARK_APP_SECRET`）。App Secret 不要提交、不要贴到聊天里。

## 2. 权限（Permissions & Scopes）
| 权限 | 用途 |
|---|---|
| `im:message.group_at_msg` | 接收群里 @ 机器人的消息 |
| `im:message:send_as_bot` | 回复消息、发确认卡片 |
| `im:message.reactions:write_only` | 在提问消息上打 DONE 表情 |
| 通讯录：读取用户工号（`employee_no`）与邮箱 | 按提问人工号查 DMS 内部员工邮箱；具体权限名以后台为准 |

应用的「可用范围」必须包含会使用机器人的人，否则读不到他们的工号和邮箱。

## 3. 事件与回调（长连接）
1. 先在本机启动机器人：`python main.py`（保持 `STATUS_DRY_RUN=true`、`RESET_DRY_RUN=true`，白名单留空）。长连接要在机器人运行时才能保存。
2. 「事件与回调」→ 订阅方式选「使用长连接接收事件」。
3. 添加事件 `im.message.receive_v1`；回调配置里添加 `card.action.trigger`。

## 4. 发布
创建版本 → 设置可用范围 → 发布。租户管理员可能需要审批。每次改权限或订阅后都要重新发布才生效。

## 5. 拿 chat_id 和 open_id
1. 建测试群，把机器人拉进去。
2. 群里 `@机器人 离职 1234567890`，机器人会回复该群 `chat_id`。填入 `STATUS_ALLOWED_CHAT_IDS` 和 `RESET_ALLOWED_CHAT_IDS`。
3. 自己的 open_id 查法见 README「首次启动拿 chat_id / open_id」，填入 `OWNER_OPEN_ID`。
4. 重启机器人。

## 6. 联调
按 README 第 5 步：先 dry run，再用测试账号（reset test，手机号 1121202600）真实执行一次，查审计表里有 `attempt` 和 `ok`。DMS 对重复重置有限流（1100020），连续测试请间隔一段时间。

## 常见问题
- 报应用不存在或凭证无效：多半是 `LARK_DOMAIN` 与应用所在平台不一致。
- 群里 @ 没反应：检查是否已发布、机器人是否在群里、是否订阅了 `im.message.receive_v1`。
- 点卡片没反应：检查是否订阅了 `card.action.trigger` 回调。
- 查不到邮箱：检查通讯录权限、可用范围，以及 Lark 个人资料里是否有工号。
