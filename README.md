# dms-pwd-bot

a group chat bot to reset pwd

## DMS 外部员工密码重置机器人 (Lark)

群里 `@机器人 重置 <手机号>` → 搜索 → 确认卡片 → 重置密码并发送到**发起人本人**的企业邮箱。（目前bot没有开放读取profile里business emial的权限，因此目标邮箱需要指令里带上，顺序不限）

## 指令格式

在群里 @ 机器人，一条消息一个指令；手机号 10 位（11 位且首位为 1 会去掉 1）。

| 想做什么 | 写法 | 例子 |
|---|---|---|
| 重置外部员工密码 | `重置 <手机号>` | `@机器人 重置 2562778382` |

确认卡片只有发起人本人能点；新密码发到发起人本人的企业邮箱。

> **本分支（main）的代码目前只支持上面这一种写法，邮箱取自发起人本人。** 带邮箱的指令（`重置 <手机号> <邮箱>` / `reset <手机号> <邮箱>`）、`RESET_EMAIL_MAP`、操作日志中的姓名/群名等功能**只在 `merge-staff-ops` 分支实现**；完整说明见该分支的 README 和 `docs/CONFIG.md`。
> 上文“目标邮箱需要指令里带上”指的就是 `merge-staff-ops` 的功能，合并进 main 之前，main 上的机器人还不能这样用。

## 运行
1. `pip install -r requirements.txt`
2. 复制 `.env.example` 为 `.env` 并填写（加载 .env 可用 `dotenv` 或在 shell 里导出）
3. Lark 开放平台：事件订阅选"长连接"，订阅 `im.message.receive_v1`；回调订阅 `card.action.trigger`；
   权限：`im:message.group_at_msg`、`im:message:send_as_bot`、读取用户邮箱的通讯录权限
   （`contact:user.email:readonly` 或 `contact:user.employee:readonly` 视租户而定）；发布版本并把机器人拉进群。
4. 首次 `ALLOWED_CHAT_IDS` 留空，在群里 @机器人，它会回复该群 chat_id，填入后重启。
5. `python main.py`；测试 `python -m pytest`

## 测试账号（DMS 外部员工，仅用于联调）
- 姓名：reset test
- 手机号：1121202600
联调只用这个账号，不要拿真人账号测试。DMS 对重复发送有限流（code 1100020），连续测试请间隔一段时间。

## 换电脑
1. `git clone` 本仓库，`pip install -r requirements.txt`
2. 复制 `.env.example` 为 `.env`，填入密钥（`.env` 不在仓库里，请用密码管理器带过去）
3. `python -m pytest` 确认环境正常

## 待办
- `app/dms.py: LoginTokenProvider`：等 DMS 管理员给专用账号，并确认登录密码前端加密算法后实现；
  在此之前用 `DMS_TOKEN`（浏览器复制的 token，会过期）仅供开发。
- 确认 token 的携带头（RuoYi 默认 `Authorization: Bearer`，HAR 导出时被浏览器隐藏，需用真实请求验证）。
- 部署到内网服务器 / 容器。

## Monorepo 布局（新增）

现有机器人仍在 `app/`（未改动）。新功能按目录拆分，共用 `libs/dms_common`：

| 目录 | 作用 | 状态 |
|---|---|---|
| `libs/dms_common/` | DMS 客户端（`auth-tag-x`、`Authorization: Bearer`） | 前端源码确认头名；**未用真实 token 联调** |
| `apps/task_list/` | 派送任务列表：按运单号查任务 + 任务日志（只读） | 接口来自 HAR，单测通过 |
| `apps/reassign/` | 重派指令：查库存 → 预览 → `giveAnOrder(command=2)` → 回查 | 默认 dry-run；单测通过；**未联调** |

`apps/reassign.reassign(client, 运单号)` 默认只预览；`dry_run=False` 才会写入。0 条、多条、已是重派时一律拒绝。
测试：`python -m pytest`（`pytest.ini` 已设 `pythonpath = .`）。token 只放环境变量，不要提交。
