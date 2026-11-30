# 配置清单（环境变量）

本文件只列变量名、含义和示例占位，**不含任何真实值**。真实值放在运行环境的环境变量里，不要提交到仓库。
变量由 `app/config.py` 读取；`main.py` 启动时会读本地 `.env`（仅作开发便利，**真实环境变量优先**）。`.env` 文件里可以用 `#` 写注释：整行注释，或者写在值后面（`#` 前要有空格）。**云环境设置页的环境变量只有“名称 + 值”两栏，没有注释**，值里不要写 `# …`。
改完环境变量后，已运行的会话/进程不会生效，需要重启进程（云端环境则新开会话）。

标记：🔒 = 密钥，请用平台的 Secrets 功能保存。

## 1. 飞书应用（必填）

| 变量 | 说明 |
|---|---|
| 🔒 `LARK_APP_ID` | 开放平台 → 应用 → 凭证与基础信息 |
| 🔒 `LARK_APP_SECRET` | 同上 |
| `LARK_DOMAIN` | `feishu` = open.feishu.cn；`lark` = open.larksuite.com。**必须与应用所在的开放平台一致**，否则鉴权失败（见下方说明） |

> 判断方法：用你登录开放平台创建应用时的网址。`open.feishu.cn` 填 `feishu`，`open.larksuite.com` 填 `lark`。
> 产品都叫 Lark / 飞书，用户在界面里看到的名字不决定填哪个，**应用注册在哪个开放平台才决定**。
>
> 实测（本仓库的应用，注册在 open.feishu.cn）：普通 HTTP 接口（取 token、读用户）两个域名都能通，
> 但**长连接接收消息只有 `feishu` 能建立**，填 `lark` 会报 `1000040351 Incorrect domain name`，
> 机器人收不到任何消息。所以长连接模式下必须填应用注册所在的域名。

飞书应用需要：
- 机器人能力；事件与回调订阅方式选**长连接**，订阅 `im.message.receive_v1`，回调订阅 `card.action.trigger`。
- 权限：`im:message.group_at_msg`、`im:message:send_as_bot`、`contact:user.base:readonly`（读取姓名，用于转人工通知）。
- 改动后需**创建版本并发布**才生效。

## 2. DMS 认证（必填，二选一）

| 变量 | 说明 |
|---|---|
| `DMS_BASE_URL` | 默认 `https://dms.gofoexpress.com/prod-api`，一般不用动 |
| `DMS_AUTH_TAG` | 静态请求头 `auth-tag-x`，默认 `unauthorized` |
| 🔒 `DMS_TOKEN` | 开发用：从已登录浏览器复制的 Bearer token（不带 `Bearer ` 前缀），**会过期** |
| 🔒 `DMS_USERNAME` / 🔒 `DMS_PASSWORD` | 专用账号，启用自动登录（无头浏览器）。同时设了 `DMS_TOKEN` 时先用 token，过期后自动登录 |
| `DMS_LOGIN_URL` | 默认 `https://dms.gofoexpress.com/login` |
| `DMS_KEEPALIVE_S` | 保活间隔秒数，默认 `600`，`0` 关闭 |
| `DMS_RATE_LIMIT_WAIT_S` | DMS 返回 1100020（请求频繁）时重试前等待秒数，默认 `30` |

## 3. 密码重置功能（必填）

| 变量 | 说明 |
|---|---|
| `RESET_ENABLED` | 默认 `true` |
| `RESET_DRY_RUN` | `true` 只预览不写 DMS；`false` 真的重置。默认 `true`。上线前确认 |
| `RESET_ALLOWED_CHAT_IDS` | 允许使用的会话 chat_id，逗号分隔。**为空则全部拒绝**，并回复当前 chat_id 供配置 |
| `BOT_ALLOWED_OPEN_IDS` | **整个机器人**的使用者名单（飞书 open_id，逗号分隔，不区分大小写）。**设置后只有名单里的人能使用任何功能**，其他人一律拒绝，例如只允许 IT 部门。为空 = 不限制。它叠加在各功能自己的白名单之上 |
| `RESET_ALLOWED_OPEN_IDS` | 可选，限定谁能发起；空 = 允许会话里的所有人 |
| `RESET_EMAIL_DOMAINS` | 新密码邮箱的域名白名单，例如 `example.com` |
| `RESET_EMAIL_MAP` | `open_id=邮箱`，逗号分隔，例如 `ou_aaa=a@gofo.com,ou_bbb=b@gofo.com`；open_id 和邮箱都**不区分大小写**，空格会被忽略。**配置后是发起人邮箱的唯一来源**；不在名单里的人被拒绝并转人工 |
| `OWNER_OPEN_ID` | 转人工通知、DMS 保活失败通知发给谁（open_id） |
| `INTERNAL_ENABLED` | 内部员工重置，默认 `false` |

`RESET_EMAIL_MAP` 与 `OWNER_OPEN_ID` 含个人标识，不要提交到仓库。

### 两种指令

- `重置 <手机号>`：新密码发到发起人**自己**的邮箱，来源见上面的 `RESET_EMAIL_MAP`。
- `重置 <手机号> <邮箱>` 或 `reset <手机号> <邮箱>`：新密码发到**指令里指定的邮箱**（仅外部员工；大小写、空格不敏感，邮箱统一转小写，手机号与邮箱顺序不限）。
  触发词：`重置`、`重置密码`、`密码重置`、`重设`、`重设密码`、`reset`、`reset password`、`reset pwd`、`resetpwd`。
  确认卡片会显示完整的目标邮箱，点确认才执行。

指令里的邮箱必须在 `RESET_EMAIL_DOMAINS` 的域名内，否则拒绝；确认时再校验一次。
**`RESET_EMAIL_DOMAINS` 为空 = 不限制域名**，任何地址都能收到新密码，生产环境请务必设置。
谁能发起由 `RESET_ALLOWED_CHAT_IDS` / `RESET_ALLOWED_OPEN_IDS` 控制；`RESET_ALLOWED_OPEN_IDS` 为空表示群里所有人都能发起。

## 4. 状态变更功能（合并自 status bot）

| 变量 | 说明 |
|---|---|
| `STATUS_ENABLED` | 默认 `true` |
| `STATUS_DRY_RUN` | 默认 `true`，只预览不写 |
| `STATUS_ALLOWED_CHAT_IDS` / `STATUS_ALLOWED_OPEN_IDS` | 同上，独立于重置功能的白名单 |

## 4b. 改手机号功能（仅外部员工 / 司机）

| 变量 | 说明 |
|---|---|
| `CHANGE_PHONE_ENABLED` | 默认 `true` |
| `CHANGE_PHONE_DRY_RUN` | `true` 只预览，不发验证码、不写 DMS；`false` 真改。默认 `true`，上线前确认 |
| `CHANGE_PHONE_ALLOWED_CHAT_IDS` / `CHANGE_PHONE_ALLOWED_OPEN_IDS` | 同上，独立于其他功能的白名单 |

指令：`<旧手机号> 改手机号 <新手机号>`，再回复 `验证码 <验证码>` 完成。DMS 要求短信验证码（发到新手机号，机器人读不到），所以是两条消息；验证码请求 10 分钟内有效，过期需重新发起第一步。新手机号已被其他外部员工占用时，回一张信息卡片说明无法修改，不发验证码。

## 4c. 批量加菜单权限功能

| 变量 | 说明 |
|---|---|
| `GRANT_ENABLED` | 默认 `true` |
| `GRANT_DRY_RUN` | `true` 只预览不写 DMS，默认 `true`。第一次真写之前先用 dry 看名单 |
| `GRANT_ALLOWED_CHAT_IDS` | 允许使用的会话，逗号分隔；**为空则全部拒绝**，并回复当前 chat_id |
| `GRANT_ALLOWED_OPEN_IDS` | 强烈建议设置：只有这些人能发起，空 = 会话里所有人 |

## 5. 通用

| 变量 | 默认 | 说明 |
|---|---|---|
| `RATE_LIMIT_COUNT` / `RATE_LIMIT_WINDOW_S` | `30` / `3600` | 每人在窗口内的次数上限 |
| `AUDIT_DB_PATH` | `audit.db` | SQLite 审计库。云端临时容器回收后会丢，需要长期保留时放持久化位置 |
| `DONE_EMOJI` | `DONE` | 处理成功后给原消息加的表情 |

## 6. 最小可运行示例（占位）

```
LARK_APP_ID=cli_xxxxxxxx
LARK_APP_SECRET=<secret>
LARK_DOMAIN=feishu
DMS_TOKEN=<token>
RESET_ALLOWED_CHAT_IDS=oc_xxxxxxxx
RESET_EMAIL_DOMAINS=example.com
RESET_EMAIL_MAP=ou_xxxxxxxx=name@example.com
OWNER_OPEN_ID=ou_xxxxxxxx
RESET_DRY_RUN=true
```

先用 `RESET_DRY_RUN=true` 验证流程，再改 `false`。

## 7. 操作日志（审计库）

每条指令的每个步骤（搜索、尝试、成功、拒绝、转人工）都会写入 SQLite（`AUDIT_DB_PATH`），同时打到进程日志。字段：

| 字段 | 来源 |
|---|---|
| 时间 `ts` | 写入时间，**UTC** |
| 飞书 id `requester_open_id` | 消息事件 |
| 名字 `requester_name` | 飞书通讯录，需要 `contact:user.base:readonly` |
| 工号 `requester_employee_no` | 飞书通讯录的 `employee_no`。**需要读取工号的权限，未开通时为空**（只要能读到就自动填） |
| 群 `chat_id` / `chat_name` | 消息事件 / 飞书群信息；私聊的群名显示为“私聊” |
| 目标员工工号、脱敏手机号、脱敏邮箱、结果 | 重置流程本身 |

名字、群名查询有 1 小时缓存，查询失败不会影响指令执行，只是对应字段为空。查看最近记录：

```
python -m app.oplog 50
```

## 8. 三个容易混淆的变量

### `LARK_DOMAIN`
机器人去哪个开放平台收发消息：`feishu` = open.feishu.cn，`lark` = open.larksuite.com。**默认是 `lark`**。
应用在哪个平台注册，就填哪个。填错（包括不填而应用在 feishu）时，机器人**启动即崩**，报 `Lark connect failed: 1000040351 Incorrect domain name`。
普通接口两个域名都能通，只有“长连接收消息”认注册所在的域名，所以不要用“某个接口能通”来判断。

### `RESET_DRY_RUN` / `STATUS_DRY_RUN`（dry run，试运行）
| 值 | 行为 |
|---|---|
| `true`（**默认**） | 整个流程都走：收指令、查 DMS、发确认卡片、你点确认。但最后一步**不写 DMS、不改密码、不发邮件**，只回复“[试运行] 将重置工号 xxx 的密码，并发送到 xxx，未写入 DMS”，审计记为 `dry_run` |
| `false` | **真的执行**：重置密码并发邮件（或真的改在职状态） |

两个功能各有一个开关，互相独立。另外，**单条指令**也可以加 `dry` 或 `试运行`，只对这一条生效，即使开关是 `false` 也只预览：`@bot 重置 <手机号> dry`。确认卡片会标注“【试运行】”。
建议：新环境先用 `true` 验证，再改 `false`。

### `OWNER_OPEN_ID`
**负责人**的飞书 open_id（形如 `ou_xxxxxxxx`）。机器人遇到需要人处理的异常时，会私信这个人：多条匹配、读不到发起人邮箱、发起人不在登记名单、DMS token 失效、保活失败、未捕获的错误。消息里带发起人姓名、群名和消息 ID。
不设置时，这些提醒只会出现在日志里，没有人会收到私信。
open_id 是**按应用区分**的：同一个人在不同飞书应用里的 open_id 不同。拿法：让这个人给机器人发一条消息，在日志或审计里就能看到他的 `requester_open_id`（`python -m app.oplog`）。

### 怎么把“只允许 IT 部门”配出来
飞书应用现在的**通讯录可见范围只包含 1 个人**，读不到部门和部门成员，所以不能按“部门”自动判断。可行的办法（任选）：
1. **用 IT 部门的群导出名单**：把机器人拉进 IT 部门的群，运行 `python -m app.members <群 chat_id>`，输出 `open_id=姓名`，核对后把需要的 open_id 填进 `BOT_ALLOWED_OPEN_IDS`。机器人必须在群里。
2. **扩大应用的通讯录可见范围**：飞书开放平台 → 权限管理 → 数据权限 → 通讯录权限范围，设为“指定部门（IT）”，需要管理员审批。之后可按部门读取成员。
3. **手工提供名单**：每位 IT 同事给机器人发一条消息，日志和审计里会出现他们的 open_id（`python -m app.oplog`）。
新人入职/离职时要手工更新这个变量。

## 9. 各功能开关的默认值（2026-11-30 追加）
所有功能（`STATUS_`、`RESET_`、`GRANT_`、`CHANGE_PHONE_`）用同一套开关，默认值相同：

| 变量 | 默认 | 含义 |
|---|---|---|
| `<前缀>_ENABLED` | `true` | 功能本身是启用的，**不要靠把它设成 `false` 来“关闭”** |
| `<前缀>_DRY_RUN` | `true` | 只预览，不写 DMS |
| `<前缀>_ALLOWED_CHAT_IDS` | 空 | **空 = 所有群都被拒绝**（回复“尚未配置允许的群”） |
| `<前缀>_ALLOWED_OPEN_IDS` | 空 | 空 = 允许群里所有人（再受 `BOT_ALLOWED_OPEN_IDS` 约束） |

所以“默认不可用”的准确说法是：**默认拒绝（群白名单为空）+ 默认只预览**。配了群之后仍然只预览，要真正写入必须再把 `<前缀>_DRY_RUN` 设为 `false`。
`加权限` 的触发词还有 `开权限`、`添加权限`、`分配权限`、`开通权限`、`菜单权限`。

