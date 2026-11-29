# dms-pwd-bot

a group chat bot to reset pwd

## DMS 外部员工密码重置机器人 (Lark)

群里 `@机器人 重置 <手机号>` → 搜索 → 确认卡片 → 重置密码并发送到**发起人本人**的企业邮箱。

## 指令格式

在群里 @ 机器人，一条消息一个指令；手机号 10 位（11 位且首位为 1 会去掉 1）。

| 想做什么 | 写法 | 例子 |
|---|---|---|
| 重置外部员工密码 | `重置 <手机号>` | `@机器人 重置 2562778382` |
| 新增临时工并分配站点 PDA 权限 | 自然语言描述站点和功能 | `@机器人 帮忙开一个DEN01的虚拟号，功能需要站点签入、签到签退…` |

> **本分支的重置密码只支持不带邮箱的写法，邮箱取自发起人本人。** 带邮箱的指令（`重置 <手机号> <邮箱>` / `reset <手机号> <邮箱>`）、`RESET_EMAIL_MAP`、操作日志中的姓名/群名等功能**只在 `merge-staff-ops` 分支实现**；完整说明见该分支的 README 和 `docs/CONFIG.md`。

## 运行
1. `pip install -r requirements.txt`
2. 复制 `.env.example` 为 `.env` 并填写（加载 .env 可用 `dotenv` 或在 shell 里导出）
3. Lark 开放平台：事件订阅选"长连接"，订阅 `im.message.receive_v1`；回调订阅 `card.action.trigger`；
   权限：`im:message.group_at_msg`、`im:message:send_as_bot`、读取用户邮箱的通讯录权限
   （`contact:user.email:readonly` 或 `contact:user.employee:readonly` 视租户而定）；发布版本并把机器人拉进群。
4. 首次 `ALLOWED_CHAT_IDS` 留空，在群里 @机器人，它会回复该群 chat_id，填入后重启。
5. `python main.py`；测试 `python -m pytest`

## 新增临时工（虚拟号）
群里 `@机器人 帮忙开一个DEN01的虚拟号，功能需要站点签入、签到签退、退回站点、扫描查单、重派扫描、上架`
→ 机器人解析站点/权限并发出预填表单卡片 → 发起人核对（姓名、手机号、组织、权限）后提交 →
创建临时工 → 按手机号检索 → 菜单分配「站点PDA」→ 初始密码发到发起人本人飞书企业邮箱。
代码：`app/provision.py`（解析/卡片/菜单匹配）、`app/bot.py: _do_provision`、`app/dms.py` 末尾的 provisioning 方法。

接口均来自 HAR 抓包（创建：`internalStaffInformalUserAdd`；检索：`internalStaffUserPage/desensitize`；菜单：`getTreeList/{systemType}` + `userBindMenu`；密码：`sendUserPwd`）。
站点 → group（`activeGroupTree`），所属组织默认按站点所属大区映射（美西大区→WE Team 等，见 `app/provision.py: REGION_TEAM`，表单可手填覆盖），岗位固定为「PDA签到、签退、查单」。

**待联调**：表单卡片 JSON 需在真实 Lark 租户验证；`userBindMenu` 的 `parentNode` 规则是按一次抓包推断的（叶子节点带 parentNode，有子节点/顶层的不带）。

## 测试账号（DMS 外部员工，仅用于联调）
- 姓名：reset test
- 手机号：1121202600
联调只用这个账号，不要拿真人账号测试。DMS 对重复发送有限流（code 1100020），连续测试请间隔一段时间。

## 多个机器人（每个 Lark 应用一份 env 文件）
每个机器人的 App ID/Secret 不同：为每个应用建一份 env 文件（如 `.env.staffops`、`.env.other`，已被 `.gitignore` 排除），启动时指定：
`python main.py --env .env.staffops`（或 `BOT_ENV_FILE=.env.staffops python main.py`）。已导出的同名环境变量优先于文件。
私聊使用：给机器人发任意消息，它会回复该私聊的 chat_id，填入 `ALLOWED_CHAT_IDS` 后重启。

## 换电脑
1. `git clone` 本仓库，`pip install -r requirements.txt`
2. 复制 `.env.example` 为 `.env`，填入密钥（`.env` 不在仓库里，请用密码管理器带过去）
3. `python -m pytest` 确认环境正常

## 待办
- `app/dms.py: LoginTokenProvider`：等 DMS 管理员给专用账号，并确认登录密码前端加密算法后实现；
  在此之前用 `DMS_TOKEN`（浏览器复制的 token，会过期）仅供开发。
- 确认 token 的携带头（RuoYi 默认 `Authorization: Bearer`，HAR 导出时被浏览器隐藏，需用真实请求验证）。
- 部署到内网服务器 / 容器。
