# dms-staff-ops-bot

Lark 群机器人：在群里 @ 它，完成 DMS 员工的日常运维操作。一个应用、一个进程、一份 DMS 登录；每个功能独立开关、独立白名单、独立 dry run。

| 功能 | 指令 | 说明 |
|---|---|---|
| 在职状态 | `@bot 改离职 <手机号>` / `@bot 改在职 <手机号>` | **只处理外部员工**（内部员工不在范围内，查不到会如实告知）；**默认仅 `OWNER_OPEN_ID` 本人可用**；`改在职` 直接执行，**`改离职` 先弹确认卡片**（回显姓名、手机号、工号、站点、岗位、当前状态），点确认才写入；已是目标状态则不改 |
| 重置密码 | `@bot 重置 <手机号>` / `@bot 重置 <手机号> <邮箱>` | 外部、内部员工；需点确认卡片。可加 `内部` / `外部` 指定类型 |

所有指令可加 `dry` 或 `试运行`：只预览，不写入。完整环境变量清单见 [`docs/CONFIG.md`](docs/CONFIG.md)；token 怎么拿见 [`docs/GET_DMS_TOKEN.md`](docs/GET_DMS_TOKEN.md)；踩过的坑与上线检查清单见 [`docs/PITFALLS.md`](docs/PITFALLS.md)。

## 指令格式

在群里（或私聊）@ 机器人，一条消息一个指令。**手机号 10 位**（11 位且首位为 1 会去掉 1，可带 `-`、空格、括号）。

| 想做什么 | 写法 | 例子 |
|---|---|---|
| 重置外部员工密码，新密码发到**你自己**的邮箱 | `重置 <手机号>` | `@bot 重置 1121202600` |
| 重置外部员工密码，新密码发到**指定邮箱** | `重置 <手机号> <邮箱>` 或 `reset <手机号> <邮箱>` | `@bot reset 1121202600 name@gofo.com` |
| 重置内部员工密码（`INTERNAL_ENABLED=true` 才可用） | `重置 内部 <手机号>` | `@bot 重置 内部 7725550001` |
| 改在职状态 | `改离职 <手机号>` / `改在职 <手机号>`；手机号与关键词**顺序、空格不限，可连写**；手机号写法不限；也认近义说法（见下） | `@bot 改离职 7725550001`、`@bot 7725550001辞职` |
| 只预览不修改 | 任意指令后加 `dry` 或 `试运行` | `@bot 重置 1121202600 dry` |

**重置的触发词**（任选其一，大小写、空格不敏感）：`重置`、`重置密码`、`密码重置`、`重设`、`重设密码`、`reset`、`reset password`、`reset pwd`、`resetpwd`。
**手机号与邮箱的顺序不限**，也容忍两者之间没有空格（`1121202600name@gofo.com` 会被拆开）。邮箱统一转小写。

**指定邮箱的规则**
- 仅对**外部员工**生效；内部员工的新密码由 DMS 发到系统里已存的邮箱，指令里的邮箱不起作用。
- 邮箱必须属于 `RESET_EMAIL_DOMAINS`，否则在发确认卡片之前就拒绝；**该变量留空 = 不限制域名**，生产环境请务必设置。
- 确认卡片和结果回复里都**明文**显示目标邮箱，点确认前请核对；机器人和 DMS 都无法判断邮箱是否真实存在，写错了密码已改但邮件发不到，需用正确邮箱再重置一次。
- 飞书会把“手机号 邮箱”自动识别成链接，机器人只解析你看得见的文字，忽略隐藏的链接目标。
- 不带邮箱时，邮箱按下面“重置密码的邮箱规则”解析。

## 在职状态的指令识别
手机号和意图词不分先后、不计空格（`改 离 职7725550001`、`7725550001改在职` 都行）。近义词：
- **离职**：离职、离岗、离开、辞职、辞退、解雇、开除、终止合作、停用、禁用、下线、不干了、走人；`deactivate/disable/terminate/resign/quit/fired/offboard/left/leave`
- **在职**：在职、复职、恢复、复工、返岗、回岗、重新入职、重新上岗、返聘、激活、启用；`reactivate/activate/enable/reinstate/rehire/active`
- **否定**：`不在职/未在职/非在职` 视为离职；`未离职/没离职/不离职` 视为在职
- 同时出现两个方向、或夹带「密码/password」的消息不会当作状态修改，bot 回复用法提示，宁可不动也不乱改
- **手机号写法**：`(123)-456-7890`、`123.456.7890`、`123 456 7890`、`+1 (123) 456-7890`、`1-123-456-7890`、`123/456/7890`、中英文括号与各种横线（–、—、‑）、全角数字都认；位数不对（如 9 位、12 位）会提示位数错误，不会截断
- 消息里有日期、数量等其他数字时，优先取格式完整的 10/11 位号码
- 一条消息里有多个不同的手机号：不处理，提示分开发送（避免只改了第一个、其余被悄悄漏掉）

## 在职状态的安全措施
- **仅限 owner**：`STATUS_OWNER_ONLY=true`（默认）。其他人 @ 机器人会被拒绝并记审计；`OWNER_OPEN_ID` 没配则所有人都不能用。要放开给别人，把他们的 open_id 加进 `STATUS_ALLOWED_OPEN_IDS`，或设 `STATUS_OWNER_ONLY=false`
- **离职二次确认**：只有发起人本人能点卡片；卡片 30 分钟后失效；同一张卡片只执行一次。点击时会**重新读取**员工记录并再核对手机号和当前状态（卡片发出后状态可能已变）
- **保存遇限流**：DMS 回 `1100020 请求频繁` 说明这次保存没有生效，等 `DMS_RATE_LIMIT_WAIT_S`（默认 30）秒后自动重试 1 次
- **保存出错时不猜结果**：请求超时/报错后会重新读一次真实状态——若其实已生效就按成功处理，否则转 owner，并写明 DMS 当前状态；保存后读不到状态也转 owner，不会假装成功
- **撤销提示**：成功回复里附一句 `如需撤销，回复：@我 改在职 <手机号>`

## 行为

**输入校验（不调 DMS）**：手机号须为 10 位（11 位且首位为 1 会去掉 1），只校验长度；不合格直接回复原因。

**结果反馈**
- 成功：在提问消息上打 `DONE` 表情，并回复「工号 · 脱敏姓名 · 岗位 · 站点」，便于发现找错人。
- 查不到：群里回「xxx 不存在，请核对手机号后重发」，**不打扰 owner**。
- 异常（多条匹配、详情手机号不符、保存后状态没变、DMS 报错、token 失效、邮箱查不到）：群里回「已转人工」，同时私信 `OWNER_OPEN_ID` 详情。

**重置密码的邮箱规则**
- 外部员工：不在 Lark 群里，通常由内部同事代问。新密码发到哪个邮箱，按优先级：
  1. **指令里写了邮箱**（`重置 <手机号> <邮箱>`）→ 就用它（须在 `RESET_EMAIL_DOMAINS` 内）。
  2. 否则若配置了 **`RESET_EMAIL_MAP`**（`open_id=邮箱`，管理员维护）→ 它是提问人邮箱的**唯一来源**，没登记的人被拒绝并私信 owner。
  3. 否则读提问人 Lark 资料里的邮箱（`enterprise_email`，没有则 `email`）。
  4. 仍没有，则取提问人的 Lark 工号（`employee_no`，如 `GL700509`）→ 到 DMS「内部员工管理」按 `jobNumber` 查（DMS 搜索是模糊匹配，所以只接受**完全相同**、忽略大小写、且在职的记录）→ 读取其邮箱。
  以上邮箱都须在 `RESET_EMAIL_DOMAINS` 内。
- 内部员工：只调用 DMS 的重置接口，由 DMS 发到系统里已存的邮箱（抓包里内部重置没有单独的发送步骤）。
- 只有发起人本人能点确认；同一张卡片只执行一次；非在职员工不重置；搜索结果会再用详情里的完整手机号核对一次，防止模糊匹配到别人。

**审计 / 操作日志**：每次操作写入 SQLite `audit` 表（`feature` 列区分功能），同时打到进程日志。写 DMS **之前**先记 `attempt`，之后记 `ok`；审计写不进去则不改 DMS。手机号、邮箱脱敏，记录时间（UTC）、发起人飞书 id / 名字 / 工号、群 id / 群名、消息 ID、目标工号、前后状态、是否 dry run。发起人工号需要飞书应用有读取工号的权限，未开通时为空。查看：`python -m app.oplog 50`。

## 结构

```
main.py                 入口
app/
  config.py             环境变量；每个功能一份 FeatureCfg（开关 / dry run / 群与人白名单）
  router.py             关键词 → 功能（新增功能只需在此加一条路由）
  bot.py                Lark 事件、确认卡片回调、异常转 owner
  core/                 共用：dms.py（请求 / 登录 / 保活）、lark.py、security.py、audit.py、outcome.py
  features/             status.py（在职状态）、reset_pwd.py（重置密码）
tests/                  53 个单测，DMS 响应格式取自真实 HAR
app/oplog.py            查看操作日志：python -m app.oplog 50
```

加新功能（如改手机号）：新建 `features/xxx.py`，在 `config.py` 加一组 `XXX_*` 开关，在 `router.py` 加关键词，在 `bot.py` 分发。

## DMS 接口

认证：`Authorization: Bearer <JWT>` + 固定头 `auth-tag-x`。`status`：`"0"` 在职，`"1"` 离职。

| 用途 | 请求 | 状态 |
|---|---|---|
| 搜索外部员工 | `POST /bas-baseapi/pc/user-info/externalStaffUserPage/desensitize` | HAR 已验证 |
| 搜索内部员工 | `POST /bas-baseapi/pc/user-info/internalStaffUserPage/desensitize`（`userType:"00"`，按 `jobNumber` 或 `phoneNumber`） | HAR 已验证 |
| 员工详情（内外部通用，含完整邮箱） | `POST /bas-baseapi/pc/user-info/getUserDetail` `{userIdStr}`；带 `/desensitize` 的版本邮箱是打码的，不能用 | HAR 已验证 |
| 保存（改状态） | `POST /bas-baseapi/pc/user-info/externalStaffUserUpdate`，整条记录回传，仅改 `status` | HAR 已验证 |
| 重置密码（外部） | `GET .../resetPwd/{userIdStr}` 然后 `POST .../sendUserPwd {email,userId}` | 来自旧版抓包 |
| 重置密码（内部） | `GET .../resetPwd/{userIdStr}`，返回 `{userId, type:"1"}`；DMS 对短时间重复请求返回 `1100020 请求频繁` | HAR 已验证（发信行为待实测） |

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
| `STATUS_*` / `RESET_*` | 各功能的 `ENABLED`、`DRY_RUN`（默认 true）、`ALLOWED_CHAT_IDS`、`ALLOWED_OPEN_IDS`（空 = 群内任何人；`STATUS_` 默认另受 `STATUS_OWNER_ONLY` 限制，见上） |
| `RESET_EMAIL_DOMAINS` | 重置密码时，为提问人查到的邮箱必须属于这些域名 |
| `INTERNAL_ENABLED` | 是否允许重置**内部员工**密码（默认 `false`）。按提问人工号查邮箱不受此开关影响 |
| `DMS_RATE_LIMIT_WAIT_S` | 重置时遇到 DMS 限流（1100020）会等待该秒数（默认 30）后自动重试 1 次；仍被限流才回复「请稍后再试」。抓包显示间隔约 23 秒后可成功，准确窗口未知 |
| `OWNER_OPEN_ID` | 异常、token 失效的接收人 |
| `RATE_LIMIT_*` | 每人每时间窗口的最大次数 |

## 待办 / 待确认
- 内部员工重置：已实测，被重置员工本人的系统邮箱收到邮件且可登录。可按需设 `INTERNAL_ENABLED=true`
- 内部员工按手机号搜索：请求体里有 `phoneNumber` 字段，抓包里已用过，但需用真实号码再确认结果
- 登录自动化：已实现（无头浏览器走真实登录页，`DMS_USERNAME` / `DMS_PASSWORD`，需 `playwright`）；`DMS_TOKEN` 若设置则优先使用，过期后自动登录。遇验证码/凭证错误时抛 `LoginNeedsHuman`，**尚未用真实账号验证**
- `employee_no`（工号）目前读不到，需要飞书读取工号的权限；名字、邮箱、群名已验证可读
- 长连接收消息必须用应用注册所在的域名：`LARK_DOMAIN=feishu` 对应 open.feishu.cn，填错会报 `Incorrect domain name`
- 旧版只做重置的 `audit.db` 可直接沿用，首次启动自动补列
