# 站点运营台（ops-console）

浏览器里用的 DMS 套壳控制台，和飞书机器人放在同一个仓库（monorepo），**直接复用机器人的 `app.core.dms.DmsClient`**：
鉴权头、token 续期、自动登录、token 插件、DMS 限流重试都和机器人同一套代码、同一套环境变量。

## 运行（在仓库根目录）
```bash
pip install -r apps/dms-customization/requirements.txt
apps/dms-customization/run.sh                              # 演示数据，打开 http://127.0.0.1:8000
ADAPTER=dms apps/dms-customization/run.sh                  # 真实 DMS，凭证用机器人的环境变量（见 docs/CONFIG.md 第 2 节）
python -m pytest apps/dms-customization/tests              # 控制台单测
```
> 控制台**还没有登录和权限控制**，`run.sh` 只监听 127.0.0.1。不要改成 0.0.0.0 或放到公网/内网共享地址。

## 功能
左侧导航按 **DMS 的菜单层级**（系统 › 菜单 › 页面）排列；页面顶部显示层级和 DMS 路由。
路由来自真实 DMS 地址的会显示出来；中文名标「名称待核对」的，是按路由翻译的，需要和 DMS 菜单对一遍。

| 页面（DMS 层级） | 能做什么 | 真实 DMS |
|---|---|---|
| 运营系统 › 站点扫描 › 中心退件 › **退回站点管理**（`/gofo-ops/StationScanning/centerReturn/ReturnSiteManage`） | 按运单号查库内件、多选、**下达重派指令**；按 SOP 对「不可重派」原因（地址错误、拒收等）给出提示（不拦截） | 查询 / 下达指令接口已按 HAR 接入，**未联调**；只接了「重派」（指令码 2），退回客户 / 销毁等指令码未抓到 |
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
| `CONSOLE_AUDIT_DB` | `apps/dms-customization/data/audit.db` | 控制台审计库 |
| `CLOSE_REASONS_FILE` | `apps/dms-customization/data/close_reasons.json` | 关单原因字典 |
| `PORT` | `8000` | 端口 |

DMS 凭证不新增变量，沿用机器人的 `DMS_BASE_URL` / `DMS_AUTH_TAG` / `DMS_TOKEN` / `DMS_USERNAME` / `DMS_PASSWORD` / `DMS_TOKEN_PLUGIN_*`。

## 目录（按功能模块拆分）
```
apps/dms-customization/
  ops_console/
    core/             公共：dms（复用机器人的 DmsClient）· registry（模块注册 + DMS 层级导航）· errors · audit
    features/         每个功能一个文件夹：__init__（FEATURE：层级、标题）· api · service（校验+审计）· backend（Mock / Dms）· models
      redelivery/  problems/  tasks/  audit/
    main.py           create_app()：按 features/__init__.py 里登记的模块组装路由
  frontend/
    core.js           公共：api / toast / 弹窗 · 侧边导航 · 路由
    modules/<id>.js   每个功能一个文件，Modules.register(id, render)
  data/               关单原因字典；审计库（不入库）
  docs/               ARCHITECTURE.md（为什么套壳、怎么加功能）、业务流程总结
  tests/              单测（假 DMS，不连真实系统）
```

## 加一个功能模块
1. 新建 `ops_console/features/<id>/`：`backend.py`（Mock + Dms，接口路径写在这里）、`service.py`（校验、审计）、`api.py`（`build(mode, gateway)` 返回路由）、`__init__.py`（`FEATURE`，写清在 DMS 里的层级）。
2. 在 `ops_console/features/__init__.py` 的 `ALL` 里加一行（顺序 = 导航顺序）。
3. 新建 `frontend/modules/<id>.js`，最后 `Modules.register("<id>", render)`，并在 `index.html` 里引入。
4. 在 `tests/` 加测试：演示数据跑通 + 用 `httpx.MockTransport` 断言真实接口的请求体和 HAR 一致。
不需要改其他模块。
