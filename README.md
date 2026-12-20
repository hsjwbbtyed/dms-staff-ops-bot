# GOFO DMS 运维工具集（monorepo）

目标：把日常对 DMS 的操作，逐步改成「脚本 / 套壳网页 / 机器人」来做。一个仓库，多个应用，共用同一个 DMS 接入层。

```
apps/
  staff-ops-bot/     飞书机器人：员工账号开通 / 重置密码 / 上下架权限 / 查询（已在线上跑）
  dms-customization/ DMS 二次开发：运营台网页：问题件批量关单、退回站点重派、操作日志（还没接真实 DMS 验证）
  learning-center/   学习中心：视频 / PDF / 链接课程，学习进度，多语言，后台内容管理
packages/
  dms_core/          共用的 DMS 接入层：鉴权、token 续期、限流重试、手机号匹配、查询函数
docs/
  monorepo.md        约定：怎么加应用 / 加公共包、怎么测试、怎么部署、分支规则
CHANGELOG.md         所有应用共用的更新日志
```

| 应用 | 说明文档 | 启动 | 测试 |
|---|---|---|---|
| staff-ops-bot | `apps/staff-ops-bot/README.md` | `cd apps/staff-ops-bot && python main.py`（需要 `.env`） | `make test-bot` |
| dms-customization | `apps/dms-customization/README.md`、`docs/DEPLOY.md` | `make run-customization`（演示数据）→ http://127.0.0.1:8000 | `make test-customization` |
| learning-center | `apps/learning-center/README.md` | `make run-learning` → http://127.0.0.1:8001 | `make test-learning` |

全部测试：`make test`（机器人 643、运营台 40、学习中心 27）。CI 在 `.github/workflows/ci.yml`。

## 几条要紧的规矩
- **不要把任何密钥、token、邮箱、手机号写进仓库。** DMS 凭证只通过环境变量传入。
- 运营台和学习中心**目前没有登录**，只能监听本机；要给别人用，先按 `apps/dms-customization/docs/DEPLOY.md` 在前面放 nginx 登录。
- 机器人的 `README.md` 和 `docs/` 由文档会话维护，只追加，见 `CLAUDE.md`。
- 要碰 DMS 的新应用，用 `from dms_core import ...`，不要再写第二份 DMS 客户端。

更多见 [docs/monorepo.md](docs/monorepo.md)。
