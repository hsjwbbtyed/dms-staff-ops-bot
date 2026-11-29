# 会话交接笔记（给云端 Claude Code 接续用）

> **注意**：本文写于合并前（旧仓库 dms-pwd-bot，只有重置密码功能），代码结构、环境变量名和待办已有变化。
> 合并后的最新说明以 README.md 和 docs/LARK_SETUP.md 为准；本文保留作为 DMS 接口和安全设计的历史记录。

> 本文件整理自本地会话，目的是让新会话（云端或换电脑）无需重新摸索即可接续开发。
> 不含任何密钥。`.env`、HAR 文件、`audit.db` 均不在仓库中，也不应提交。

## 1. 目标
Lark 群聊机器人：群里 `@机器人 重置 <手机号>` →
按手机号在 DMS 搜外部员工 → 发确认卡片 → 发起人点确认 →
重置该员工密码，并把新密码发到**发起人本人**的飞书企业邮箱（邮箱取自点击者的飞书 profile，绝不取自消息文本）。
只做手机号搜索，不做工号/姓名搜索。

## 2. DMS 接口（来自浏览器 HAR 抓包）
基址 `https://dms.gofoexpress.com/prod-api`

| 作用 | 请求 |
|---|---|
| 搜索 | `POST /bas-baseapi/pc/user-info/externalStaffUserPage/desensitize`，body `{"exactUserName":"","phoneNumber":"…","userType":"01","pageNum":1,"pageSize":10}`；返回 `data.records[]`（`userIdStr` 加密 id、`userNo`、脱敏的 `userName`/`phoneNumber`、`groupNames`、`postName`、`status`，`"0"`=在职） |
| 重置 | `GET /bas-baseapi/pc/user-info/resetPwd/{userIdStr}` |
| 发送 | `POST /bas-baseapi/pc/user-info/sendUserPwd`，body `{"email":"…","userId":"<userIdStr>"}` |

- 成功 `code:200`；`code:1100020` = 请求频繁（DMS 对重复发送限流）；已在 `app/dms.py` 中映射为 `DmsRateLimited`。
- 请求头：静态 `auth-tag-x`（所有请求同一个值，登录前也有）、`lang: zh`、`X-Requested-With: XMLHttpRequest`。
- **token 头未确认**：框架是 RuoYi，默认 `Authorization: Bearer <token>`，但 Chrome 导出 HAR 时会删除 Authorization/Cookie，抓包里看不到。代码按 Bearer 假设实现，需用真实请求验证。

## 3. 登录（未实现，待办）
- `POST /bas-baseapi/pc/login`，body `{username, password(前端加密,44字符), code, uuid, browserFingerprint}`；
  登录前先调 `getLoginNeedRiskVerify`（返回 `needCaptchaVerification`）。响应里有 `data.token`。
- 密码加密算法的前端 JS 没在 HAR 里，需向 DMS 团队确认，或抓取登录页 bundle。
- 可能有验证码（`code`/`uuid`）：自动登录可能受阻，最好直接向 DMS 管理员要**长期有效的 API token**或免验证码的专用账号。
- 开发期：在 `.env` 填 `DMS_TOKEN`（从浏览器实时请求头复制，会过期）。`LoginTokenProvider` 目前是占位。

## 4. 代码结构
- `app/dms.py`：`DmsClient`（搜索、重置并发送）、`TokenProvider`（`StaticTokenProvider` 可用，`LoginTokenProvider` 占位）
- `app/bot.py`：`ResetBot`，lark-oapi 长连接；消息事件 → 搜索 → 确认卡片；卡片回调 → 后台线程执行重置（回调需 3 秒内响应）
- `app/security.py`：手机号提取、群/人白名单、邮箱域名校验、限流、SQLite 审计
- `app/config.py`：环境变量配置；`LARK_DOMAIN=lark|feishu` 选择开放平台域名
- `tests/test_core.py`：6 个单测（`python -m pytest`）

## 5. 安全设计（保持不变）
1. 邮箱只来自点击者本人的飞书 profile，且校验域名白名单（`ALLOWED_EMAIL_DOMAINS`）。
2. 群白名单（`ALLOWED_CHAT_IDS`，空则全部拒绝并回复 chat_id 供配置）+ 可选人员白名单。
3. 必须点确认卡片；只有发起人本人能点；同一卡片同一员工不能重复执行。
4. 本地限流（每人每小时 5 次）+ 审计日志（邮箱、手机号脱敏）。
5. 群里只显示脱敏信息，不输出密码或完整邮箱。
6. 搜索写死 `userType=01`（仅外部员工）。

## 6. 测试数据
DMS 里的测试外部员工：姓名 `reset test`，手机号 `1121202600`。联调只用它，不要拿真人账号测。

## 7. 待办（按顺序）
1. 在 Lark 开放平台建自建应用：加机器人能力；开通 `im:message.group_at_msg`、`im:message:send_as_bot`、读取用户邮箱的通讯录权限；
   事件与回调选**长连接**，订阅 `im.message.receive_v1` 和 `card.action.trigger`（保存前需先启动机器人）；发布版本；拿 App ID/Secret；建测试群并把机器人拉进去。
2. 配 `.env`（见 `.env.example`），`DMS_TOKEN` 先用浏览器复制的；首次 `ALLOWED_CHAT_IDS` 留空，群里 @ 机器人拿 chat_id 再填。
3. 用测试账号联调：搜索 → 卡片 → 确认 → 收邮件；顺便确认 token 头是否真是 `Authorization: Bearer`。
4. 向 DMS 管理员要专用账号/长期 token，实现 `LoginTokenProvider`（含密码加密和验证码处理）。
5. 部署到内网服务器/容器，配置守护进程。

## 8. 注意事项
- 用户的 HAR 文件（含登录凭证）在其本机 `E:\GOFO 工作留痕` 下，已被 `.gitignore` 排除，绝不要提交。
- git 未配置用户身份，已有提交作者是临时的 `dev <dev@localhost>`；建议用户 `git config --global user.name/user.email`。
- 仓库是私有的：`hsjwbbtyed/dms-pwd-bot`。
