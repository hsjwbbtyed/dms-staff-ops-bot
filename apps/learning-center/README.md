# 学习中心（learning-center）

DSP 线上培训的学习中心：知识库（PDF / 视频 / 外部链接）、学习状态自动判定、学习记录。前后端分离：

- `backend/`：FastAPI + SQLite（`lc` 包），提供 `/api/v1/...`
- `frontend/`：Vue 3 + Vite。学员页面（知识库、学习记录）+ 后台「内容管理」（课程列表、新建/编辑课程、上下架、分类与标签）
- 学员分两类：**DSP（车队管理者）** 和 **司机**。每门课设受众（DSP / 司机 / 全部），各自只看到自己的课。开发期顶栏可切换身份预览

## 跑起来

请在仓库根目录激活虚拟环境，执行 `make install-learning` 安装共享包和后端依赖。准备 npm、FFmpeg 和 ffprobe。

```bash
apps/learning-center/run.sh          # 生成演示素材 + 打包前端 + 启动，打开 http://127.0.0.1:8001
```

分开开发：

```bash
cd apps/learning-center/backend && uvicorn lc.main:app --port 8001 --reload
cd apps/learning-center/frontend && npm ci && npm run dev      # http://localhost:5173，/api 代理到 8001
cd apps/learning-center/backend && python -m pytest -q tests        # 后端单测
```

演示数据：14 门课，分类按培训体系草案分成 4 个大类、13 个子类（公司政策 / DSP 入驻与系统 / 作业标准 / 激励与星级），
命名和归属可在后台「分类与标签」里随时改。`demo-dsp` 身份能看到 12 门（另 2 门只给司机）。
顶栏可切换用户、身份（DSP / 司机）和语言（中 / 英 / 西），都是开发用，接入 DSP 登录后由账号决定。

## 原型需求对照

| 需求 | 状态 | 实现 |
|---|---|---|
| 分类、标签后台可自定义（增删改） | ✅ | 后台「分类与标签」页：分类两级（大类 → 子类），三语名称、排序、停用；有课程或子类的分类不让删 |
| 后台创建课程（原型「内容管理」「新建课程」） | ✅ | 列表：搜索、分类、类型筛选，上架状态，创建/更新时间，编辑 / 上架·下架 / 删除，分页 20 条。抽屉表单：标题(100)、分类、类型、展示顺序、受众、必学/可下载/NEW、标签、简介(200)、来源、封面(选填)、资料文件(必填)、版本、预计时长；中/英/西分 tab 填写 |
| 可上传各种形式的资料 | ✅ | 视频（mp4/mov/m4v/webm/mkv，≤5 GB）、PDF（≤300 MB）、链接、封面图。浏览器直传存储（S3 预签名），大文件不经过后端；本地模式视频上传后自动转 HLS |
| 新建默认下架，上架后学员才看到 | ✅ | 上架前校验中文内容完整、视频没转码失败；删除为软删除，学习记录保留 |
| 按学习进度筛选：待学习 / 学习中 / 已完成 | ✅ | 知识库状态 tab；另有分类 tab、标签、仅必学、标题搜索，筛选条件写进地址栏可分享 |
| 状态按视频观看时长、PDF 浏览进度自动判定 | ✅ | 见下方「状态规则」 |
| 大视频（几百 MB～1 GB+）S3 分片播放 | ✅ | HLS：`tools/transcode_hls.sh` 切片上传；私有桶由后端改写 m3u8 为预签名分片地址；前端 hls.js 只预取约 30 秒。实测打开视频只请求了播放列表和前 2 段 |
| 隐藏原学习记录入口，用 Tooltip 引导点击进入，支持重新学习 | ✅ | 左侧菜单只留「知识库」；进度卡片悬停提示「点击查看学习记录」；记录表每行可「重新学习」 |
| 学习记录随时可查（图 6） | ✅ | 内容、类型、版本、必学、状态、累计时长、完成时间 |
| 下载记录前端隐藏、仅后台留存 | ✅ | 下载时写 `downloads` 表，前台不展示；`GET /api/v1/admin/downloads` 可查 |
| 封面图非必填，未上传留空 | ✅ | 卡片封面区没有图就空着 |
| 图文只支持 PDF（PPT 需转换） | ✅ | 上传 PPT/Word 直接提示「请先导出为 PDF」 |
| 中英西三语，按用户选择展示；西语先机翻 | ✅ | 每门课每种语言一份标题/简介/文件；缺语言时按 中→英 回退；西语标「机器翻译」提示 |
| 后台课程上传维护（先在 DSP，后迁 DMS） | ✅ 原型 | 页面按 DSP 系统风格做；迁 DMS 时沿用同一套接口 |
| 专项宣导（大促等时效政策）单独发布 | ⏳ | 不放进知识库；建议做成单独的「宣导」类型或页面，等确认 |
| 强制学习考核 | ⏳ 按计划暂不做 | 数据已备：学习事件 `events`、下载记录、首次完成时间、重学次数 |

## 状态规则（`backend/lc/services/progress.py`）

- **打开任何内容** → 学习中。
- **视频**：按 10 秒一段记录*真正连续播放过*的段（拖进度条跳过的不算），覆盖 ≥ 90% → 已完成（`LC_VIDEO_DONE_RATIO`）。
- **PDF**：记录看过的页，所有页都看过 → 已完成。
- **外部链接**：外站无法回传进度；打开 → 学习中，学员点「我已学完」→ 已完成（记为自报，后台可区分）。
- **学习时长**：页面可见、视频在播放时才计时，每 15 秒上报，每次最多计 60 秒；切走标签页不计。
- 已完成不会因再次观看倒退；「重新学习」清空进度回到学习中，首次完成时间和重学次数保留在后台。

## 后台上传流程

`POST /admin/uploads/init`（校验格式和大小，返回直传地址）→ 浏览器 `PUT` 文件（带进度条）→ `POST /admin/uploads/complete`
（校验文件、读 PDF 页数 / 视频时长）。本地模式下视频在后台线程里用 ffmpeg 转成 HLS，转好后课程自动改用 HLS，转码期间可先保存。
S3 模式不在本服务转码（1 GB 文件来回下载不划算）：请用 `tools/transcode_hls.sh` 预先切片上传，或接 AWS MediaConvert；
没转码的 MP4 按原文件播放（需 faststart）。

## 大视频上 S3

1. `tools/transcode_hls.sh 原视频.mp4 video/<课程code>/<语言>`（设 `S3_BUCKET` 会直接 `aws s3 sync` 上传）。
2. 课程的文件地址填 `video/<课程code>/<语言>/index.m3u8`，时长填脚本输出的秒数。
3. 后端用 `LC_STORAGE=s3 LC_S3_BUCKET=... LC_S3_REGION=...` 启动；AWS 凭证走默认链（实例角色 / 环境变量），不写进配置。
4. **S3 桶要配 CORS**，允许前端域名 `GET`（hls.js 用 XHR 取分片）和 `PUT`（后台直传），否则浏览器会拦截。
5. 播放时后端把 m3u8 里的每个分片换成预签名地址（有效期 `LC_SIGN_TTL_S`，默认 1 小时）。如果以后用 CloudFront，可改成签名 Cookie，免去改写。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `LC_DB` | `backend/data/learning.db` | SQLite 文件 |
| `LC_STORAGE` | `local` | `local`（文件放 `backend/media`，对外 `/media/`）或 `s3` |
| `LC_MEDIA_DIR` | `backend/media` | local 模式目录 |
| `LC_S3_BUCKET` / `LC_S3_REGION` / `LC_S3_PREFIX` | — | S3 模式 |
| `LC_SIGN_TTL_S` | `3600` | 预签名有效期 |
| `LC_CORS_ORIGINS` | `http://localhost:5173,...` | 前端分开部署时允许的来源 |
| `LC_FRONTEND_DIST` | — | 设了就由后端顺带托管前端打包产物 |
| `LC_VIDEO_DONE_RATIO` | `0.9` | 视频完成比例 |
| `LC_SEED_DEMO` | `1` | 空库时写入演示数据，生产设 `0` |

## 接口（学员端，`X-User` 头为开发期身份）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/meta?lang=` | 分类、标签、状态选项 |
| GET | `/api/v1/courses?lang=&category=&tag=&status=&q=&required_only=` | 课程列表（含本人状态） |
| GET | `/api/v1/courses/{id}?lang=` | 详情 + 播放信息（HLS / PDF / 外链） |
| POST | `/api/v1/courses/{id}/events` | 学习事件：open / heartbeat / video_progress / pdf_page / link_open / mark_done / restart |
| GET | `/api/v1/progress/summary` | 整体、必学进度 |
| GET | `/api/v1/records` | 学习记录 |
| POST | `/api/v1/courses/{id}/download` | 下载（后台留痕） |
| GET | `/api/v1/media/hls/{id}/{lang}/index.m3u8` | S3 模式下的签名播放列表 |

后台：`/api/v1/admin/courses`（列表/详情/新建/编辑/上下架/删除）、`/uploads/*`、`/categories`、`/tags`、`/downloads`、`/records`。
学员身份：开发期 `X-Role: dsp|driver` 头。**后台目前没有鉴权**，上线前必须接 DSP 的登录和管理员权限。

## 目录

```
backend/lc/   config · db（表结构）· i18n · seed（演示数据）· storage（local / S3 + m3u8 改写）
              services/progress（状态规则）· services/catalog（列表、详情、汇总、记录）· api/user · api/admin · main
frontend/src/ App（DSP 风格外框）· views/KnowledgeBase · views/Records
              components/CourseCard · CourseDetail · VideoPlayer（hls.js，按需加载）· PdfViewer（pdf.js，按需加载）· ProgressCards
tools/        make_demo_media.py（演示 PDF / HLS）· transcode_hls.sh（真实视频切片上传）
```

## 待办

1. 接入 DSP 登录：去掉 `X-User` / `X-Role`，学员身份从账号来；后台接口加管理员权限。
2. 后台查看学习记录、下载记录的页面（接口已有），以及以后进 DSP 考核的统计口径。
3. S3 模式的自动转码（MediaConvert 或转码服务）。
4. 生产数据库：SQLite 够原型用；迁 DMS 时按 DMS 的库和接口规范换存储层（表结构见 `lc/db.py`）。
5. 专项宣导内容的形式待确认。
