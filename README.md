# 言影智剪

> 用自然语言驱动 AI，一句话完成音视频处理 — 微信小程序

## 项目简介

言影智剪是一个基于 **AI（DeepSeek / Agnes 2.5 Flash）+ FFmpeg** 的微信小程序，用户上传音视频文件后用自然语言描述处理需求（如"转为 MP3"、"裁剪前 30 秒"、"加个水印"、"压缩到 10MB"、"倒放"），AI 自动理解意图、生成处理参数，后端拼装 FFmpeg 命令执行，完成后即可下载结果。

**核心链路**：上传文件 → 描述任务 → AI Function Calling 生成结构化参数（DeepSeek / Agnes 免费模型） → arq 异步队列执行 FFmpeg → 下载结果

## 功能特性

- **自然语言驱动** — 说句话就能处理，无需学习任何命令
- **格式转换** — MP4、AVI、MOV、MP3、WAV、AAC、FLAC、OGG、M4A、WMA 等互转
- **视频裁剪** — 截取前 N 秒、后 N 秒或任意中间片段
- **分辨率调整** — 480p / 720p / 1080p / 4K 自由切换
- **提取音频** — 从视频中独立提取音轨
- **添加水印** — 自定义文字、位置和大小（支持中文）
- **变速播放** — 0.25~4.0 倍速自由调节
- **旋转翻转** — 90°/180°/270° 旋转、水平/垂直镜像
- **音量调节** — 0~5.0 倍音量调整
- **视频压缩** — 按质量或目标体积压缩
- **画面裁剪** — 居中裁剪到指定宽高比（1:1、16:9、4:3 等）
- **倒放** — 视频画面与声音同时倒放，纯音频仅倒放声音（视频限 1 分钟内）
- **多文件操作** — 支持一次处理最多 9 个文件，含：合并视频、音频拼接、替换音轨、图片水印、混音
- **图片上传** — 支持 PNG/JPG/JPEG/WebP 图片上传（≤10MB），用于图片水印等辅助场景
- **双 AI 服务** — 可自备 DeepSeek API Key，未配置时自动使用平台免费的 Agnes 2.5 Flash 模型，支持手动切换
- **结果操作** — 视频可保存到相册，文件可转发给好友或保存到本地
- **继续处理** — 在成功处理的结果文件基础上继续加工，无需重新上传（首页结果卡片与历史记录均可入口，结果未过期时可用）
- **版本更新记录** — "我的"页面查看全部历史版本的功能与发布日期
- **文件自动清理** — 原始文件处理完即删，结果文件 30 分钟后自动清理

## 技术架构

```
微信小程序（原生框架）
       │  HTTPS
       ▼
  Nginx（反向代理）
       │
       ▼
  FastAPI（Python 后端）
       │
       ├── SQLite（数据库）
       ├── arq + Redis（异步任务队列）
       ├── DeepSeek / Agnes API（AI 服务，OpenAI 兼容 Function Calling）
       └── FFmpeg（音视频处理引擎）
```

## 技术栈

| 层级 | 技术 |
|------|------|
| 前端 | 微信小程序原生框架 |
| 后端框架 | FastAPI |
| 异步队列 | arq + Redis |
| 数据库 | SQLite（SQLAlchemy ORM） |
| AI 服务 | DeepSeek（用户自备 Key）+ Agnes 2.5 Flash（平台免费），OpenAI 兼容 Function Calling |
| 音视频处理 | FFmpeg |
| 认证 | JWT（HS256） |
| 加密 | AES-256-CBC |
| 部署 | Docker Compose（Nginx + FastAPI + Worker + Redis） |

## 项目结构

```
media-workshop/
├── miniprogram/          # 微信小程序前端
│   ├── pages/            # 页面（首页/历史/我的/帮助/协议）
│   ├── utils/            # 工具函数 & 常量配置
│   └── images/           # 图标资源
├── backend/              # Python 后端
│   ├── app/
│   │   ├── models/       # 数据模型
│   │   ├── schemas/      # 请求/响应 Schema
│   │   ├── routers/      # API 路由
│   │   ├── services/     # 业务逻辑（AI 服务 / FFmpeg / 加密等）
│   │   ├── tasks/        # arq 异步任务
│   │   └── middleware/   # 中间件
│   ├── tests/            # 单元测试
│   ├── Dockerfile
│   └── requirements.txt
├── deploy/               # 部署配置
│   └── nginx-docker.conf
├── docs/                 # 项目文档
└── docker-compose.yml    # 一键部署
```

## 快速开始

### 1. 配置环境变量

```bash
# 复制配置模板
cp backend/.env.example backend/.env
cp miniprogram/utils/constants.example.js miniprogram/utils/constants.js
cp miniprogram/project.config.example.json miniprogram/project.config.json
```

编辑 `backend/.env`，填写你的微信小程序 AppID 和 AppSecret：

```env
WECHAT_APPID=wx你的AppID
WECHAT_SECRET=你的AppSecret
JWT_SECRET=生成一个随机字符串(至少32位)
API_KEY_ENCRYPTION_SECRET=生成一个随机字符串(至少32位)

# 可选：平台免费 AI 模型（Agnes 2.5 Flash），配置后所有用户无需自备 Key 即可使用
AGNES_API_KEY=
AGNES_BASE_URL=https://apihub.agnes-ai.com/v1
```

> DeepSeek API Key 由用户在小程序内自行配置（加密存储），服务端无需配置；Agnes Key 由服务端统一配置，未配置时 Agnes 免费模型不可用。

编辑 `miniprogram/project.config.json`，填写你的 AppID。

### 2. Docker Compose 部署（推荐）

```bash
docker compose up -d
```

服务启动后：
| 服务 | 端口 | 说明 |
|------|------|------|
| FastAPI | 8000 | 后端 API |
| Nginx | 80/443 | 反向代理 |
| Redis | 6379 | 消息队列 |
| Worker | — | arq 异步任务 |

### 3. 微信开发者工具

- 导入 `miniprogram/` 目录
- 填写 AppID
- 开发阶段勾选"不校验合法域名"

## API 接口

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/auth/login` | 微信登录 |
| POST | `/api/upload` | 上传文件（视频/音频/图片） |
| DELETE | `/api/upload/{file_id}` | 删除已上传但未创建任务的文件（多文件上传失败时清理） |
| POST | `/api/tasks` | 提交处理任务（支持 `file_ids` 数组） |
| POST | `/api/tasks/{task_id}/reuse` | 继续处理：复用旧任务结果文件创建新任务（支持可选 `file_ids` 追加） |
| GET | `/api/tasks/{task_id}` | 查询任务状态 |
| GET | `/api/tasks` | 历史任务列表 |
| GET | `/api/download/{task_id}` | 下载结果文件 |
| PUT | `/api/apikey` | 配置/更换 API Key（`service` 参数区分 DeepSeek / Agnes） |
| POST | `/api/apikey/verify` | 验证 API Key 有效性 |
| POST | `/api/apikey/toggle` | 切换 DeepSeek / Agnes 服务 |
| DELETE | `/api/apikey` | 清除 API Key（清除后降级 Agnes 免费模型） |
| GET | `/api/agreements/user` | 获取用户协议 |
| GET | `/api/agreements/privacy` | 获取隐私协议 |

## 开发说明

### 本地运行

```bash
cd backend
pip install -r requirements.txt

# 启动 Redis（需先安装）
redis-server

# 启动 FastAPI
uvicorn app.main:app --reload

# 启动 arq Worker
arq app.tasks.process_task.WorkerSettings
```

### 运行测试

```bash
cd backend
pytest tests/ -v
```

## License

[MIT](LICENSE)
