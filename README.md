# 言影智剪

> 用自然语言驱动 AI，一句话完成音视频处理 — 微信小程序

## 项目简介

言影智剪是一个基于 **DeepSeek AI + FFmpeg** 的微信小程序，用户上传音视频文件后用自然语言描述处理需求（如"转为 MP3"、"裁剪后 5 秒"、"加个水印"、"压缩到 10MB"），AI 自动理解意图、生成处理参数，后端拼装 FFmpeg 命令执行，完成后即可下载结果。

**核心链路**：上传文件 → 描述任务 → DeepSeek Function Calling 生成结构化参数 → arq 异步队列执行 FFmpeg → 下载结果

## 功能特性

- **自然语言驱动** — 说句话就能处理，无需学习任何命令
- **格式转换** — MP4、AVI、MOV、MP3、WAV、AAC、FLAC、OGG 等互转
- **视频裁剪** — 截取前 N 秒、后 N 秒或任意中间片段
- **分辨率调整** — 480p / 720p / 1080p / 4K 自由切换
- **提取音频** — 从视频中独立提取音轨
- **添加水印** — 自定义文字、位置和大小（支持中文）
- **变速播放** — 0.25~4.0 倍速自由调节
- **旋转翻转** — 90°/180°/270° 旋转、水平/垂直镜像
- **音量调节** — 0~5.0 倍音量调整
- **视频压缩** — 按质量或目标体积压缩
- **画面裁剪** — 居中裁剪到指定宽高比（1:1、16:9、4:3 等）
- **API Key 自行配置** — 用户自己的 DeepSeek API Key，数据安全感强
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
       ├── DeepSeek API（AI 处理，Function Calling）
       └── FFmpeg（音视频处理引擎）
```

## 技术栈

| 层级 | 技术 |
|------|------|
| 前端 | 微信小程序原生框架 |
| 后端框架 | FastAPI |
| 异步队列 | arq + Redis |
| 数据库 | SQLite（SQLAlchemy ORM） |
| AI 服务 | DeepSeek API（Function Calling） |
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
│   │   ├── services/     # 业务逻辑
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
```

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
| POST | `/api/upload` | 上传文件 |
| POST | `/api/tasks` | 提交处理任务 |
| GET | `/api/tasks/{task_id}` | 查询任务状态 |
| GET | `/api/tasks` | 历史任务列表 |
| GET | `/api/download/{task_id}` | 下载结果文件 |
| PUT | `/api/apikey` | 配置 API Key |
| GET | `/api/agreements/user` | 获取用户协议 |
| GET | `/api/agreements/privacy` | 获取隐私协议 |

详见 [开发文档_v1.0](docs/开发文档_v1.0.md)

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
