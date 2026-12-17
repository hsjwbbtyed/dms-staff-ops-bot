# 站点运营台（ops-console）

浏览器里用的 DMS 套壳控制台，和飞书机器人放在同一个仓库（monorepo），**直接复用机器人的 `app.core.dms.DmsClient`**：
鉴权头、token 续期、自动登录、token 插件、DMS 限流重试都和机器人同一套代码、同一套环境变量。

## 运行（在仓库根目录）
```bash
pip install -r apps/ops-console/requirements.txt
apps/ops-console/run.sh                              # 演示数据，打开 http://127.0.0.1:8000
ADAPTER=dms apps/ops-console/run.sh                  # 真实 DMS，凭证用机器人的环境变量（见 docs/CONFIG.md 第 2 节）
python -m pytest apps/ops-console/tests              # 控制台单测
```
> 控制台**还没有登录和权限控制**，`run.sh` 只监听 127.0.0.1。不要改成 0.0.0.0 或放到公网/内网共享地址。

## 功能
| 页面 | 能做什么 | 真实 DMS |
|---|---|---|
| 问题件工作台 | 按运单号查问题件、多选、**关单**（详情一级 → 二级分类 → 备注，必填，≤300 字） | 查询/关单接口已按 HAR 接入，**未联调**；关单原因的 DMS 编码未配置，补齐前真实关单会被拦住 |
| 派送任务列表 | 查询/筛选、编辑派送方和预分快递员、合并、确认、推送、撤回、导出 CSV | 仅演示数据；写接口未抓包 |
| 操作日志 | 所有写操作（谁、哪个入口、对象、结果） | 本地 SQLite（`CONSOLE_AUDIT_DB`） |
| 其余菜单 | 占位，标「待接入」 | — |

## 关单原因字典
`data/close_reasons.json`：选项来自 DMS 关单弹窗截图（错误登记 / 路线规划错误 / 非虚假签收 各有二级；问题无法解决、其他没有二级）。
每项的 `code` 是提交给 DMS 的 `handleResultDetail` / `handleResultDetailSub`，**目前为空**。获取方式：已登录 DMS 时在开发者工具
Sources 里全局搜索「证据不足」，把那段字典代码里的编码填进来。

## 环境变量（控制台新增的）
| 变量 | 默认 | 说明 |
|---|---|---|
| `ADAPTER` | `mock` | `mock` 演示数据；`dms` 连真实 DMS |
| `CONSOLE_AUDIT_DB` | `apps/ops-console/data/audit.db` | 控制台审计库 |
| `CLOSE_REASONS_FILE` | `apps/ops-console/data/close_reasons.json` | 关单原因字典 |
| `PORT` | `8000` | 端口 |

DMS 凭证不新增变量，沿用机器人的 `DMS_BASE_URL` / `DMS_AUTH_TAG` / `DMS_TOKEN` / `DMS_USERNAME` / `DMS_PASSWORD` / `DMS_TOKEN_PLUGIN_*`。

## 目录
```
apps/ops-console/
  ops_console/        后端（FastAPI）：main 路由 · services 校验+审计 · adapters（mock / dms）
  frontend/           前端（原生 JS，无构建）：在 app.js 的 MODULES 里加页面
  data/               关单原因字典；审计库（不入库）
  docs/               ARCHITECTURE.md（为什么套壳、怎么加功能）、业务流程总结
  tests/              单测（假 DMS，不连真实系统）
```
