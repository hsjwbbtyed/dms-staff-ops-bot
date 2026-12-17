# DMS Staff

每个应用可单独安装、启动和部署。司机和 DSP 在同一学习中心按角色查看课程，内容管理与学员端共用课程服务。

| 目录 | 职责 | 运行 |
| --- | --- | --- |
| [apps/staff-bot](apps/staff-bot/) | Lark 机器人、DMS 客户端、权限与审计 | `make bot` |
| [apps/learning-center](apps/learning-center/) | Vue 学员端与内容管理、FastAPI、媒体和学习进度 | `make learning` |
| [packages/dms-config](packages/dms-config/) | 两个服务复用的 Python 环境变量解析包 | `make test-shared` |

## 本地开发

在仓库根目录执行。建议 Python 3.11 或 3.12，每个服务可使用独立虚拟环境。

```sh
python3 -m venv .venv
source .venv/bin/activate
```

### 学习中心

安装 Node.js 22、npm 和 FFmpeg（含 ffprobe）。首次启动生成演示媒体并构建前端。修改前端后用 `make build-web` 重新打包。

```sh
make install-learning
make learning
```

- [知识库](http://127.0.0.1:8001/learning/knowledge) 默认是 DSP。使用顶栏切换司机身份和语言。
- [内容管理](http://127.0.0.1:8001/learning/admin) 可管理课程和分类。
- [接口文档](http://127.0.0.1:8001/docs) 与打包前端由一个进程提供。SQLite 使用本地文件。
- 预览模式允许切换身份，仅限本机。对外开放前需接入登录和管理权限校验。
- 演示媒体、内部课程视频及学习记录不入库。详见[学习中心文档](apps/learning-center/README.md)。

### 机器人

```sh
make install-bot
# 参照 apps/staff-bot/.env.example 在运行环境注入配置
make bot
```

保留根目录的 `pip install -r requirements.txt` 和 `python main.py`。升级时重新安装依赖并保留原工作目录，确保相对路径的审计库仍然可用。无需启动学习中心。

## 测试与扩展

- 分别执行 `make test-bot`、`make test-learning`、`make test-shared`。安装两端依赖后用 `make test` 全量验证。
- 新应用放在 `apps/<name>/`，自行维护入口、依赖、环境变量、数据与测试。应用之间通过公开接口交互。
- 多个应用实际复用的代码放在 `packages/`，配独立测试。共享包不导入应用代码，业务权限、课程和审计数据由各应用负责。
