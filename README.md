# dms-pwd-bot

a group chat bot to reset pwd

## DMS 外部员工密码重置机器人 (Lark)

群里 `@机器人 重置 <手机号>` → 搜索 → 确认卡片 → 重置密码并发送到**发起人本人**的企业邮箱。（目前bot没有开放读取profile里business emial的权限，因此目标邮箱需要指令里带上，顺序不限）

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
