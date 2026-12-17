# 学习中心（learning-center）

DSP 线上培训的学习中心：知识库（PDF / 视频 / 外部链接）、学习状态自动判定、学习记录。前后端分离：

- `backend/`：FastAPI + SQLite（`lc` 包），提供 `/api/v1/...`
- `frontend/`：Vue 3 + Vite，学员页面（知识库、学习记录）
- 管理员页面下一步做（接口已留：分类、标签增删改，下载记录、学习记录查询）

## 跑起来

```bash
apps/learning-center/run.sh          # 生成演示素材 + 打包前端 + 启动，打开 http://127.0.0.1:8001
```

分开开发：

```bash
cd apps/learning-center/backend && pip install -r requirements.txt && uvicorn lc.main:app --port 8001 --reload
cd apps/learning-center/frontend && npm install && npm run dev      # http://localhost:5173，/api 代理到 8001
cd apps/learning-center/backend && python -m pytest -q tests        # 后端单测
```

演示数据按原型截图录入：7 个分类、11 个标签、14 门课（4 门必学），`demo-dsp` 用户的进度是「6/14 · 42%、必学 2/4」。
顶栏可以切换用户（开发用，接入 DSP 登录后去掉）和语言（中 / 英 / 西）。

## 原型需求对照

| 需求 | 状态 | 实现 |
|---|---|---|
| 分类、标签后台可自定义（增删改） | ✅ 接口 | `POST/PUT/DELETE /api/v1/admin/categories|tags`，三语名称；停用后前台不显示；分类下还有课程时不让删。管理页面待做 |
| 按学习进度筛选：待学习 / 学习中 / 已完成 | ✅ | 知识库状态 tab；另有分类 tab、标签、仅必学、标题搜索，筛选条件写进地址栏可分享 |
| 状态按视频观看时长、PDF 浏览进度自动判定 | ✅ | 见下方「状态规则」 |
| 大视频（几百 MB～1 GB+）S3 分片播放 | ✅ | HLS：`tools/transcode_hls.sh` 切片上传；私有桶由后端改写 m3u8 为预签名分片地址；前端 hls.js 只预取约 30 秒。实测打开视频只请求了播放列表和前 2 段 |
| 隐藏原学习记录入口，用 Tooltip 引导点击进入，支持重新学习 | ✅ | 左侧菜单只留「知识库」；进度卡片悬停提示「点击查看学习记录」；记录表每行可「重新学习」 |
| 学习记录随时可查（图 6） | ✅ | 内容、类型、版本、必学、状态、累计时长、完成时间 |
| 下载记录前端隐藏、仅后台留存 | ✅ | 下载时写 `downloads` 表，前台不展示；`GET /api/v1/admin/downloads` 可查 |
| 封面图非必填，未上传留空 | ✅ | 卡片封面区没有图就空着 |
| 图文只支持 PDF（PPT 需转换） | ✅ 数据层 | 课程类型只有 video / pdf / link；上传校验随管理页面一起做 |
| 中英西三语，按用户选择展示；西语先机翻 | ✅ | 每门课每种语言一份标题/简介/文件；缺语言时按 中→英 回退；西语标「机器翻译」提示 |
| 后台课程上传维护（先在 DSP，后迁 DMS） | ⏳ | 等管理员页面设计 |
| 专项宣导（大促等时效政策）单独发布 | ⏳ | 不放进知识库；建议做成单独的「宣导」类型或页面，等确认 |
| 强制学习考核 | ⏳ 按计划暂不做 | 数据已备：学习事件 `events`、下载记录、首次完成时间、重学次数 |

## 状态规则（`backend/lc/services/progress.py`）

- **打开任何内容** → 学习中。
- **视频**：按 10 秒一段记录*真正连续播放过*的段（拖进度条跳过的不算），覆盖 ≥ 90% → 已完成（`LC_VIDEO_DONE_RATIO`）。
- **PDF**：记录看过的页，所有页都看过 → 已完成。
- **外部链接**：外站无法回传进度；打开 → 学习中，学员点「我已学完」→ 已完成（记为自报，后台可区分）。
- **学习时长**：页面可见、视频在播放时才计时，每 15 秒上报，每次最多计 60 秒；切走标签页不计。
- 已完成不会因再次观看倒退；「重新学习」清空进度回到学习中，首次完成时间和重学次数保留在后台。

## 大视频上 S3

1. `tools/transcode_hls.sh 原视频.mp4 video/<课程code>/<语言>`（设 `S3_BUCKET` 会直接 `aws s3 sync` 上传）。
2. 课程的文件地址填 `video/<课程code>/<语言>/index.m3u8`，时长填脚本输出的秒数。
3. 后端用 `LC_STORAGE=s3 LC_S3_BUCKET=... LC_S3_REGION=...` 启动；AWS 凭证走默认链（实例角色 / 环境变量），不写进配置。
4. **S3 桶要配 CORS**，允许前端域名 `GET`（hls.js 用 XHR 取分片），否则浏览器会拦截。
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

后台：`/api/v1/admin/categories`、`/tags`（增删改查）、`/downloads`、`/records`。**目前没有鉴权**，上线前必须接 DSP 的登录和管理员权限。

## 目录

```
backend/lc/   config · db（表结构）· i18n · seed（演示数据）· storage（local / S3 + m3u8 改写）
              services/progress（状态规则）· services/catalog（列表、详情、汇总、记录）· api/user · api/admin · main
frontend/src/ App（DSP 风格外框）· views/KnowledgeBase · views/Records
              components/CourseCard · CourseDetail · VideoPlayer（hls.js，按需加载）· PdfViewer（pdf.js，按需加载）· ProgressCards
tools/        make_demo_media.py（演示 PDF / HLS）· transcode_hls.sh（真实视频切片上传）
```

## 待办

1. 管理员页面（课程上传 / 编辑、分类标签管理、学习与下载记录查看）——等设计。
2. 接入 DSP 登录：去掉 `X-User`，后台接口加管理员权限。
3. 生产数据库：SQLite 够原型用；迁 DMS 时按 DMS 的库和接口规范换存储层（表结构见 `lc/db.py`）。
4. 专项宣导内容的形式待确认。
5. 内容按 DSP 端 / 司机端区分受众（表里已有 `audience` 字段，前台还没按身份过滤）。
