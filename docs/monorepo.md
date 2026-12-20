# monorepo 约定

## 目录
- `apps/<名字>/`：一个可以单独运行、单独部署的应用，自带 `README.md`、`tests/`、`deploy/`（如果要部署）。
- `packages/<名字>/`：被多个应用共用的代码。目前只有 `dms_core`。应用 → 包，单向依赖；包不能 import 应用。
- 应用之间**不互相 import**。要共用，就把共用的部分提到 `packages/`。

## 怎么开发
- 开发时不需要安装 `dms_core`：`Makefile`、各应用的 `run.sh`、`conftest.py` 都把 `packages/dms_core` 放进了 `PYTHONPATH`。
- 也可以 `pip install -e packages/dms_core`，效果相同。
- 测试：`make test`，或进入某个应用目录单独 `python -m pytest`。

## 新增一个应用
1. `apps/<名字>/`，放 `README.md`、代码、`tests/`。
2. 在 `Makefile` 加 `test-<名字>`，在 `.github/workflows/ci.yml` 加一个 job。
3. 要访问 DMS：`from dms_core import DmsClient, DmsSettings, build_token_provider`（见 `apps/dms-customization/ops_console/core/dms.py` 的用法）。
4. 在根 `README.md` 的表里加一行，在 `CHANGELOG.md` 里记一条。

## 新增 / 修改公共包
- 改 `packages/dms_core` 会同时影响机器人和运营台，**三个应用的测试都要跑**（`make test`）。
- `apps/staff-ops-bot/app/core/dms.py` 是兼容层（把自己替换成 `dms_core.client`），旧的 `app.core.dms` 导入和测试里的 monkeypatch 都照旧可用；新代码不要再用它。

## 部署
- **运营台**：服务器上 clone 整个仓库，`apps/dms-customization/deploy/install.sh` / `update.sh`（见 `apps/dms-customization/docs/DEPLOY.md`）。服务的 `PYTHONPATH` 指向 `packages/dms_core`。
- **机器人**：`apps/staff-ops-bot/deploy/install.sh` 要在 `apps/staff-ops-bot` 目录下运行，会把 `dms_core` 一起复制到 `/opt/dms-staff-ops-bot`。
  ⚠️ 机器人原来在仓库根目录，线上如果是「在服务器上 `git pull` 后重启」，合并 monorepo 之后目录变了，
  合并前要先到服务器上确认部署目录和启动命令（`WorkingDirectory` 要指到 `apps/staff-ops-bot`，并设 `PYTHONPATH` 含 `packages/dms_core`）。
- **学习中心**：后端 FastAPI + 前端静态文件，部署方式见它自己的 README（还没有写 systemd / nginx 配置）。

## 分支
- 机器人的主阵地分支仍是 `merge-staff-ops`；monorepo 分支合并进去之前要先让用户审。
- 推送前 `git fetch`，只做快进或普通合并，不强推。
