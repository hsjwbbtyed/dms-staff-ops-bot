# 给在这个仓库里工作的 Claude 会话

## 文档归属（用户 2026-11-30 指定）
- `README.md` 和 `docs/` 下的所有 Markdown（`PROGRESS.md`、`CONFIG.md`、`PITFALLS.md`、`GET_DMS_TOKEN.md`）
  由会话 **「机器人重置密码测试」**（`session_01DvkywXo1B79nUZrSMw3uMB`）统一维护。
- **其他会话不要修改这些文件。** 做完功能后，在你最后的回复里写清楚：指令格式、新增的环境变量、
  状态（单测 / 是否在真实 DMS 验证过 / 默认是否开放），用户或文档会话会负责追加进文档。
- 代码、测试、`.env.example` 仍然由各功能会话自己改。

## 合并分支时
- **`README.md` 和 `docs/*.md` 只能追加，不能覆盖。** 两边都改了同一个文件时，两边的内容都要保留；
  不要对这些文件用 `git checkout --ours/--theirs`、`git merge -X ours/theirs`，也不要整个文件重写。
  `.gitattributes` 已把它们设为 `merge=union`（冲突时保留两边的行），合并后仍要人工检查有没有重复或丢失。
- 主阵地分支是 `merge-staff-ops`。推送前先 `git fetch`，只做快进或普通合并，**不要强推**。
- 任何密钥、token、邮箱、手机号都不要写进仓库或文档。

## 其他
- 机器人的使用者限定 `BOT_ALLOWED_OPEN_IDS` 对所有功能生效：新增功能的每个入口（含卡片点击）都必须经过
  `check_access(..., self.cfg.bot_allowed_open_ids)`，并补一条测试。

## 新功能的收尾清单（用户 2026-12-05 要求，每次都要做）
- 每个新功能或用户可见的行为变化，都要在 **`CHANGELOG.md`** 里加一条（日期、指令/入口、权限、默认开关、验证状态、新增环境变量）。
- 同一时间更新飞书 **SOP 文档**（新功能加一节，已有功能的说明有变化就改对应处，并在「功能速查表」里补一行）。
- 最后回复里仍要写清楚指令格式、新增环境变量、验证状态，供文档会话维护 `README.md` / `docs/`。

## monorepo 布局（2026-12-20 起，追加说明，上面的规则不变）
- 机器人在 `apps/staff-ops-bot/`：上文说的 `README.md`、`docs/*.md`、`app/`、`tests/`、`deploy/` 都在这个目录下，归属和「只能追加」规则不变。
- 其他应用在 `apps/dms-customization/`、`apps/learning-center/`；共用的 DMS 接入层在 `packages/dms_core/`（新代码直接 `from dms_core import ...`，
  `app.core.dms` 只是兼容层）。根目录 `README.md` 和 `docs/monorepo.md` 讲整体布局。`CHANGELOG.md` 仍在根目录，所有应用共用。
