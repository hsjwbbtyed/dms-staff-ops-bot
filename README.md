# dms-staff-ops-bot

Lark 群机器人：在群里 @ 它，完成 DMS 员工的日常运维操作。一个应用、一个进程、一份 DMS 登录；每个功能独立开关、独立白名单、独立 dry run。

| 功能 | 指令 | 说明 |
|---|---|---|
| 在职状态 | `@bot 离职 <手机号>` / `@bot 在职 <手机号>` | 仅外部员工；已是目标状态则不改 |
| 重置密码 | `@bot 重置 <手机号>` / `@bot 重置 <手机号> <邮箱>` | 外部、内部员工；需点确认卡片。可加 `内部` / `外部` 指定类型 |
| 改手机号 | `@bot <旧手机号> 改手机号 <新手机号>`，再回复 `验证码 <验证码>` | 仅外部员工（司机）；DMS 要求短信验证码，分两条消息完成，见下 |
| 批量加菜单权限 | `@bot 加权限 <站点> <菜单系统> <菜单名>` | 内部员工里的**单站点临时工**；追加权限；需点确认卡片 |

群里 `@机器人 重置 <手机号>` → 搜索 → 确认卡片 → 重置密码并发送到**发起人本人**的企业邮箱。（目前bot没有开放读取profile里business emial的权限，因此目标邮箱需要指令里带上，顺序不限）

## 指令格式

在群里 @ 机器人，一条消息一个指令；手机号 10 位（11 位且首位为 1 会去掉 1）。

| 想做什么 | 写法 | 例子 |
|---|---|---|
| 重置外部员工密码 | `重置 <手机号>` | `@机器人 重置 2562778382` |

确认卡片只有发起人本人能点；新密码发到发起人本人的企业邮箱。

> **本分支（main）的代码目前只支持上面这一种写法，邮箱取自发起人本人。** 带邮箱的指令（`重置 <手机号> <邮箱>` / `reset <手机号> <邮箱>`）、`RESET_EMAIL_MAP`、操作日志中的姓名/群名等功能**只在 `merge-staff-ops` 分支实现**；完整说明见该分支的 README 和 `docs/CONFIG.md`。
> 上文“目标邮箱需要指令里带上”指的就是 `merge-staff-ops` 的功能，合并进 main 之前，main 上的机器人还不能这样用。
所有指令可加 `dry` 或 `试运行`：只预览，不写入。完整环境变量清单见 [`docs/CONFIG.md`](docs/CONFIG.md)；token 怎么拿见 [`docs/GET_DMS_TOKEN.md`](docs/GET_DMS_TOKEN.md)；踩过的坑与上线检查清单见 [`docs/PITFALLS.md`](docs/PITFALLS.md)。

## 指令格式

在群里（或私聊）@ 机器人，一条消息一个指令。**手机号 10 位**（11 位且首位为 1 会去掉 1，可带 `-`、空格、括号）。

| 想做什么 | 写法 | 例子 |
|---|---|---|
| 重置外部员工密码，新密码发到**你自己**的邮箱 | `重置 <手机号>` | `@bot 重置 1121202600` |
| 重置外部员工密码，新密码发到**指定邮箱** | `重置 <手机号> <邮箱>` 或 `reset <手机号> <邮箱>` | `@bot reset 1121202600 name@gofo.com` |
| 重置内部员工密码（`INTERNAL_ENABLED=true` 才可用） | `重置 内部 <手机号>` | `@bot 重置 内部 7725550001` |
| 改在职状态 | `离职 <手机号>` / `在职 <手机号>`（`复职`、`恢复` 同 `在职`） | `@bot 离职 7725550001` |
| 给站点的临时工批量加菜单权限 | `加权限 <站点> <菜单系统> <菜单名>` | `@bot 加权限 DFW01 站点PDA 站点签入` |
| 只预览不修改 | 任意指令后加 `dry` 或 `试运行` | `@bot 重置 1121202600 dry` |

**重置的触发词**（任选其一，大小写、空格不敏感）：`重置`、`重置密码`、`密码重置`、`重设`、`重设密码`、`reset`、`reset password`、`reset pwd`、`resetpwd`。
**手机号与邮箱的顺序不限**，也容忍两者之间没有空格（`1121202600name@gofo.com` 会被拆开）。邮箱统一转小写。

**批量加菜单权限（`加权限`）**
- 触发词：`加权限`、`开权限`、`添加权限`、`分配权限`、`开通权限`、`菜单权限`。
- `站点` = DMS 里的**所属组织**，如 `DFW01`（不区分大小写，必须完全一致，找不到会提示相近的）。`菜单系统` = DMS 菜单分配页的系统，如 `站点PDA`、`Sort-PDA`、`Hub PDA`。`菜单名` 在该系统的菜单树里查；重名时写路径，如 `入库/集包签入`（机器人会列出所有重名的完整路径）。
- 对象：内部员工里 `用户类型 = 临时工`、**在职**、且所属组织**只有这一个站点**的人。所属组织里还有别的站点的临时工，只在卡片和结果里**列出来，不修改**，请人工确认。离职的忽略。
- 动作：追加（不删已有权限）。写入内容与在 DMS 页面勾选该菜单时一致：该菜单 + 它的所有子菜单 + 它的所有上级；已经有的人跳过。
- 流程：先发确认卡片（站点、菜单、人数、名单、多站点名单），发起人点确认后才写入；写入时会重新读取，以点击时的数据为准。每人写入前先记审计（`menu_grant`），写入后回读校验；单个失败不影响其他人，失败的列在结果里并私信 owner；连续 5 人失败则中止。一次最多 200 人，超过拒绝。
- 建议配置 `GRANT_ALLOWED_OPEN_IDS`，只让少数人能发放权限。

**指定邮箱的规则**
- 仅对**外部员工**生效；内部员工的新密码由 DMS 发到系统里已存的邮箱，指令里的邮箱不起作用。
- 邮箱必须属于 `RESET_EMAIL_DOMAINS`，否则在发确认卡片之前就拒绝；**该变量留空 = 不限制域名**，生产环境请务必设置。
- 确认卡片和结果回复里都**明文**显示目标邮箱，点确认前请核对；机器人和 DMS 都无法判断邮箱是否真实存在，写错了密码已改但邮件发不到，需用正确邮箱再重置一次。
- 飞书会把“手机号 邮箱”自动识别成链接，机器人只解析你看得见的文字，忽略隐藏的链接目标。
- 不带邮箱时，邮箱按下面“重置密码的邮箱规则”解析。

**改手机号（仅外部员工 / 司机 tab）**
- 指令：`<旧手机号> 改手机号 <新手机号>`，空格、`-`、括号都会被忽略，顺序固定（旧号在前）。
- DMS 的修改弹窗要求短信验证码：点保存前会先调 `sendSmsCaptcha` 把验证码发到**新手机号**，保存时把验证码一起传回去（抓包验证）。机器人读不到发到司机手机上的短信，所以分两步：
  1. 发送上面的指令：机器人按旧手机号找到该司机（须在职、仅外部员工），核对新手机号**没有被其他员工占用**（占用会回一张“无法修改”的信息卡片，不会往下走），然后让 DMS 把验证码发到新手机号，回复提示你向司机要验证码。
  2. 拿到验证码后回复：`验证码 <验证码>`（如 `验证码 1481`），机器人用它完成修改并核对新手机号已生效。
  验证码请求 10 分钟内有效（`PENDING_TTL_S`），过期需从第 1 步重新发起。
- 加 `dry` / `试运行` 只预览（不发验证码、不写 DMS）。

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
  features/             status.py（在职状态）、reset_pwd.py（重置密码）、change_phone.py（改手机号）、menu_grant.py（批量加菜单权限）
tests/                  单测，DMS 响应格式取自真实 HAR
app/oplog.py            查看操作日志：python -m app.oplog 50
```

加新功能：新建 `features/xxx.py`，在 `config.py` 加一组 `XXX_*` 开关，在 `router.py` 加关键词，在 `bot.py` 分发。

## DMS 接口

认证：`Authorization: Bearer <JWT>` + 固定头 `auth-tag-x`。`status`：`"0"` 在职，`"1"` 离职。

| 用途 | 请求 | 状态 |
|---|---|---|
| 搜索外部员工 | `POST /bas-baseapi/pc/user-info/externalStaffUserPage/desensitize` | HAR 已验证 |
| 搜索内部员工 | `POST /bas-baseapi/pc/user-info/internalStaffUserPage/desensitize`（`userType:"00"`，按 `jobNumber` 或 `phoneNumber`） | HAR 已验证 |
| 员工详情（内外部通用，含完整邮箱） | `POST /bas-baseapi/pc/user-info/getUserDetail` `{userIdStr}`；带 `/desensitize` 的版本邮箱是打码的，不能用 | HAR 已验证 |
| 保存（改状态 / 改手机号） | `POST /bas-baseapi/pc/user-info/externalStaffUserUpdate`，整条记录回传；改手机号时额外带 `phoneCaptcha` | HAR 已验证 |
| 发短信验证码（改手机号用） | `POST /bas-baseapi/web/sms/sendSmsCaptcha {appid:"web",areaCode,phone}`，发到**新**手机号 | HAR 已验证 |
| 重置密码（外部） | `GET .../resetPwd/{userIdStr}` 然后 `POST .../sendUserPwd {email,userId}` | 来自旧版抓包 |
| 重置密码（内部） | `GET .../resetPwd/{userIdStr}`，返回 `{userId, type:"1"}`；DMS 对短时间重复请求返回 `1100020 请求频繁` | HAR 已验证（发信行为待实测） |

| 所属组织列表（站点名 → groupId） | `GET /bas-baseapi/pc/auth-group/getActiveAuthGroupDropBox` | HAR 已验证 |
| 按所属组织、用户类型筛内部员工 | 同搜索内部员工，加 `groupId`、`userMold:"1"`（临时工），`pageNum`/`pageSize` 翻页 | HAR 已验证（`pageSize` 取 50 未验证，只抓到 10） |
| 菜单系统 / 菜单树 | `GET /base/menu/getMenuSystemType`、`GET /base/menu/getTreeList/{systemType}` | HAR 已验证 |
| 用户已有菜单 | `POST /bas-baseapi/pc/user-info/getUserBindMenu {userIdStr}` | HAR 已验证（只抓到空数组，有数据时的格式是推测的，已做容错） |
| 追加菜单权限 | `POST /bas-baseapi/pc/user-info/userBindMenu {list:[{menuId,userId,systemType,parentNode?}],userIdStr}` | HAR 已验证；追加语义由你确认 |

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
| `STATUS_*` / `RESET_*` / `CHANGE_PHONE_*` / `GRANT_*` | 各功能的 `ENABLED`、`DRY_RUN`（默认 true）、`ALLOWED_CHAT_IDS`、`ALLOWED_OPEN_IDS`（空 = 群内任何人） |
| `RESET_EMAIL_DOMAINS` | 重置密码时，为提问人查到的邮箱必须属于这些域名 |
| `INTERNAL_ENABLED` | 是否允许重置**内部员工**密码（默认 `false`）。按提问人工号查邮箱不受此开关影响 |
| `DMS_RATE_LIMIT_WAIT_S` | 重置时遇到 DMS 限流（1100020）会等待该秒数（默认 30）后自动重试 1 次；仍被限流才回复「请稍后再试」。抓包显示间隔约 23 秒后可成功，准确窗口未知 |
| `OWNER_OPEN_ID` | 异常、token 失效的接收人 |
| `RATE_LIMIT_*` | 每人每时间窗口的最大次数 |

## 待办 / 待确认
- 改手机号：验证码发送、改号本身已 HAR 验证；但验证码**错误/过期**时 DMS 返回什么 code 未知（抓包只有成功路径），目前归类为通用 DMS 错误并转人工，需用真实账号测一次错误验证码来确认具体行为
- 内部员工重置：已实测，被重置员工本人的系统邮箱收到邮件且可登录。可按需设 `INTERNAL_ENABLED=true`
- 内部员工按手机号搜索：请求体里有 `phoneNumber` 字段，抓包里已用过，但需用真实号码再确认结果
- 登录自动化：已实现（无头浏览器走真实登录页，`DMS_USERNAME` / `DMS_PASSWORD`，需 `playwright`）；`DMS_TOKEN` 若设置则优先使用，过期后自动登录。遇验证码/凭证错误时抛 `LoginNeedsHuman`，**尚未用真实账号验证**
- `employee_no`（工号）目前读不到，需要飞书读取工号的权限；名字、邮箱、群名已验证可读
- 长连接收消息必须用应用注册所在的域名：`LARK_DOMAIN=feishu` 对应 open.feishu.cn，填错会报 `Incorrect domain name`
- 旧版只做重置的 `audit.db` 可直接沿用，首次启动自动补列

## 功能状态（2026-11-30）
| 功能 | 状态 |
|---|---|
| 重置密码 | 已在真实 DMS 验证，已对“US 产品与技术支持组”开放 |
| 改在职状态、加权限、改手机号 | 代码和单测（假 DMS）已就绪，**尚未在真实 DMS 验证，默认对群关闭**（对应的 `*_ALLOWED_CHAT_IDS` 为空）。先用 `dry` 预览，再配置群白名单 |
| 临时工开通 | 在 `feature/provision-on-merged` 分支，未写完，未合并 |

文档分工与合并规则见 [`CLAUDE.md`](CLAUDE.md)；进度、待办见 [`docs/PROGRESS.md`](docs/PROGRESS.md)。

