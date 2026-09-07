# 言影智剪

> 用自然语言驱动 AI，一句话完成音视频处理 — 微信小程序

## 项目简介

言影智剪是一个基于 **AI（Agnes 2.5 Flash / DeepSeek）+ FFmpeg** 的微信小程序，用户上传音视频文件后用自然语言描述处理需求（如"转为 MP3"、"裁剪前 30 秒"、"加个水印"、"压缩到 10MB"、"倒放"、"两个视频拼接后 2 倍速"），AI 自动理解意图、拆解为多步处理管线，后端拼装 FFmpeg 命令依次执行，完成后即可下载结果。

**核心链路**：上传文件 → 描述任务 → 执行前预检（参数缺失时自动追问澄清）→ AI 拆解多步 plan（8 个通用 tool）→ 用户确认步骤 → arq 异步队列串行执行 FFmpeg → 下载结果

> AI 模型由平台内置提供（Agnes 2.5 Flash 免费、DeepSeek 按积分计费），**用户无需自备 API Key**；每日签到可领取积分。

## 功能特性

- **自然语言驱动** — 说句话就能处理，无需学习任何命令
- **格式转换** — MP4、AVI、MOV、MP3、WAV、AAC、FLAC、OGG、M4A、WMA 等互转
- **视频裁剪** — 截取前 N 秒、后 N 秒或任意中间片段
- **分辨率调整** — 480p / 720p / 1080p / 4K 自由切换
- **提取音频** — 从视频中独立提取音轨
- **添加水印** — 文字水印自定义内容、位置和大小（支持中文）；图片水印叠加 PNG/JPG
- **变速播放** — 0.25~4.0 倍速自由调节
- **旋转翻转** — 90°/180°/270° 旋转、水平/垂直镜像
- **音量调节** — 0~5.0 倍音量调整
- **变调** — 音频升降调（不改变时长）
- **视频压缩** — 按质量或目标体积压缩
- **画面裁剪** — 居中裁剪到指定宽高比（1:1、16:9、4:3 等）
- **画质增强 / 降噪** — 视频画质增强、视频与音频降噪
- **倒放** — 视频画面与声音同时倒放，纯音频仅倒放声音；**长视频自动分段倒放**，不再受时长限制
- **去除原生音轨** — 移除视频原声，保留画面
- **添加音轨 / 配音** — 为视频叠加背景音或配音
- **替换音轨** — 用指定音频替换视频原声
- **多文件操作** — 支持一次处理最多 9 个文件，含：合并视频、音频拼接、混音
- **字幕烧录** — 上传 SRT/ASS 字幕文件（≤2MB）烧录到视频
- **图片上传** — 支持 PNG/JPG/JPEG/WebP 图片上传（≤10MB），用于图片水印等辅助场景
- **多步管线编排** — 一次描述拆解为多步流水线，支持"先多文件合成、再对结果做后处理"，执行器独立于任务入口，replan 失败限 1 次，全局超时预算防止长任务失控
- **参数契约单一数据源** — 每个操作的参数（类型/枚举/默认/别名/中文名）声明在 `operations.yaml`，规划期归一化校验，非法值显式失败
- **执行前预检澄清** — 提交前 AI 先拆解预览并展示中文步骤，参数缺失时自动追问；确认后的步骤即执行依据，所见即所得
- **平台内置 AI 模型** — 无需自备 API Key：Agnes 2.5 Flash 免费，DeepSeek 按积分计费，可在"我的"页切换
- **积分与签到** — 每日签到领取积分，任务按 token 消耗扣减，余额不足自动降级免费模型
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
       ├── Agnes / DeepSeek API（平台内置 AI 服务，OpenAI 兼容 Function Calling，按积分计费）
       └── FFmpeg（音视频处理引擎）
```

## 技术栈

| 层级 | 技术 |
|------|------|
| 前端 | 微信小程序原生框架 |
| 后端框架 | FastAPI |
| 异步队列 | arq + Redis |
| 数据库 | SQLite（SQLAlchemy ORM） |
| AI 服务 | 平台内置模型（Agnes 2.5 Flash 免费 / DeepSeek 付费），OpenAI 兼容 Function Calling |
| 音视频处理 | FFmpeg |
| 认证 | JWT（HS256） |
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
│   │   ├── services/     # 业务逻辑（AI 服务 / 规划编排 / FFmpeg / 积分等）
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

# 平台内置 AI 模型（providers.yaml 经 ${VAR} 引用；enabled 的模型缺 Key 会拒绝启动）
# Agnes：默认免费模型，不消耗积分
AGNES_API_KEY=
AGNES_BASE_URL=https://api.agnes-ai.cn/v1
# DeepSeek：付费模型，按积分计费
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1
DEEPSEEK_API_KEY=
```

> 模型由平台统一接入，用户无需在小程序内填写 API Key。Agnes 与 DeepSeek 的 Key 均由服务端配置，模型列表、积分倍率见 `backend/app/config/providers.yaml`。
>
> 积分规则（签到赠送额度、token→积分换算基准、降级阈值等）可在 `.env` 中调整，全部可配置项见 `backend/.env.example`。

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
| POST | `/api/upload` | 上传文件（视频/音频/图片/字幕） |
| DELETE | `/api/upload/{file_id}` | 删除已上传但未创建任务的文件（多文件上传失败时清理） |
| POST | `/api/tasks/preview` | 执行前预检：AI 拆解预览，参数缺失时返回澄清问题清单 |
| POST | `/api/tasks` | 提交处理任务（支持 `file_ids` 数组与 `preview_plan` 确认快照） |
| POST | `/api/tasks/{task_id}/reuse` | 继续处理：复用旧任务结果文件创建新任务（支持可选 `file_ids` 追加） |
| GET | `/api/tasks/{task_id}` | 查询任务状态（含 `current_step` / `total_steps` 步骤进度） |
| GET | `/api/tasks` | 历史任务列表 |
| DELETE | `/api/tasks/{task_id}` | 删除任务 |
| GET | `/api/download/{task_id}` | 下载结果文件 |
| GET | `/api/providers` | 可用 AI 模型列表 |
| POST | `/api/user/provider` | 切换用户所选模型 |
| POST | `/api/checkin` | 每日签到领取积分 |
| GET | `/api/credits` | 查询积分余额 |
| GET | `/api/credits/transactions` | 积分流水明细 |
| GET | `/api/user/profile` | 获取用户资料 |
| PUT | `/api/user/profile` | 更新用户资料 |
| POST | `/api/user/avatar` | 上传头像 |
| GET | `/api/agreements/user` | 获取用户协议 |
| GET | `/api/agreements/privacy` | 获取隐私协议 |
| POST | `/api/agreements/agree` | 提交协议同意记录 |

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
