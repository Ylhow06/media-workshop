import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    # 微信
    WECHAT_APPID: str = os.getenv("WECHAT_APPID", "")
    WECHAT_SECRET: str = os.getenv("WECHAT_SECRET", "")

    # JWT
    JWT_SECRET: str = os.getenv("JWT_SECRET", "dev-secret-change-me")
    JWT_EXPIRE_HOURS: int = int(os.getenv("JWT_EXPIRE_HOURS", "720"))

    # AES 加密
    API_KEY_ENCRYPTION_SECRET: str = os.getenv("API_KEY_ENCRYPTION_SECRET", "dev-secret-change-me")

    # DeepSeek
    DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")

    # 文件存储
    UPLOAD_DIR: str = os.getenv("UPLOAD_DIR", "/data/uploads")
    RESULT_DIR: str = os.getenv("RESULT_DIR", "/data/results")
    MAX_VIDEO_SIZE_MB: int = int(os.getenv("MAX_VIDEO_SIZE_MB", "200"))
    MAX_AUDIO_SIZE_MB: int = int(os.getenv("MAX_AUDIO_SIZE_MB", "50"))

    # 任务
    FFMPEG_TIMEOUT_SECONDS: int = int(os.getenv("FFMPEG_TIMEOUT_SECONDS", "300"))
    FFMPEG_CONCURRENCY: int = int(os.getenv("FFMPEG_CONCURRENCY", "1"))
    TASK_POLL_MAX_SECONDS: int = int(os.getenv("TASK_POLL_MAX_SECONDS", "300"))
    # v1.3 新增：多步 plan 执行器的整体超时预算（秒）。单条 ffmpeg 仍按
    # FFMPEG_TIMEOUT_SECONDS；多步/多段累加超过本预算时整单失败，防长 plan 失控。
    TASK_TOTAL_TIMEOUT_SECONDS: int = int(os.getenv("TASK_TOTAL_TIMEOUT_SECONDS", "1800"))

    # Redis
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379")

    # 数据库
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./media_workshop.db")

    # 文档
    ENABLE_DOCS: bool = os.getenv("ENABLE_DOCS", "true").lower() == "true"

    # v1.1.0 新增：水印字体路径
    WATERMARK_FONT_PATH: str = os.getenv(
        "WATERMARK_FONT_PATH",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    )
    WATERMARK_FONT_PATH_CJK: str = os.getenv(
        "WATERMARK_FONT_PATH_CJK",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
    )

    # v1.1.0 新增：压缩 CRF 映射
    COMPRESS_QUALITY_CRF: dict[str, int] = {"low": 35, "medium": 28, "high": 23}

    # v1.1.1 新增：倒放时长上限（秒）。v1.3（阶段4）起 reverse 支持自动分段倒放，
    # 整体时长不再设上限；本配置保留用于兼容（不再触发拒倒）。
    REVERSE_MAX_DURATION_SECONDS: int = int(os.getenv("REVERSE_MAX_DURATION_SECONDS", "60"))

    # v1.3（阶段4）新增：reverse 分段倒放的单段时长阈值（秒）。
    # 视频时长 <= 该值时整段 reverse（单命令）；> 该值时自动分段倒放（切分→逐段reverse→
    # concat 命令序列）。低于原 REVERSE_MAX_DURATION_SECONDS 以留编码/拼接余量。
    REVERSE_SEGMENT_SECONDS: int = int(os.getenv("REVERSE_SEGMENT_SECONDS", "45"))

    # v1.1.3 新增：Agnes 2.5 Flash 免费模型配置
    AGNES_API_KEY: str = os.getenv("AGNES_API_KEY", "")
    AGNES_BASE_URL: str = os.getenv("AGNES_BASE_URL", "https://apihub.agnes-ai.com/v1")

    # v1.2.0 新增：FFmpeg 参数 YAML 路径 + 图片上传大小限制
    FFMPEG_OPS_YAML: str = os.getenv(
        "FFMPEG_OPS_YAML",
        os.path.join(os.path.dirname(__file__), "config", "operations.yaml"),
    )
    MAX_IMAGE_SIZE_MB: int = int(os.getenv("MAX_IMAGE_SIZE_MB", "10"))

    # v1.2.3 新增：字幕文件上传大小限制（字幕为纯文本，默认 2MB）
    MAX_SUBTITLE_SIZE_MB: int = int(os.getenv("MAX_SUBTITLE_SIZE_MB", "2"))

    # v1.3 新增：平台内置模型配置 YAML 路径（同 operations.yaml 目录）
    PROVIDERS_YAML: str = os.getenv(
        "PROVIDERS_YAML",
        os.path.join(os.path.dirname(__file__), "config", "providers.yaml"),
    )

    # v1.3 新增：积分体系默认值（可配置，协议 V4 声明以平台配置为准）
    # 签到每日发放积分
    CHECKIN_DAILY_CREDITS: int = int(os.getenv("CHECKIN_DAILY_CREDITS", "10"))
    # token→积分换算基准：每 CREDIT_TOKEN_BASE 个 token 折算 1 积分（向下取整）
    CREDIT_TOKEN_BASE: int = int(os.getenv("CREDIT_TOKEN_BASE", "1000"))
    # 最小积分单位（不足该单位不扣；积分均为整数）
    CREDIT_MIN_UNIT: int = int(os.getenv("CREDIT_MIN_UNIT", "1"))
    # 降级余额阈值：余额 <= 该值时，付费模型调用降级为免费模型
    CREDIT_DOWNGRADE_THRESHOLD: int = int(os.getenv("CREDIT_DOWNGRADE_THRESHOLD", "0"))
    # 新用户所选模型的默认 provider_id（指向 providers.yaml 的默认免费模型）
    DEFAULT_PROVIDER_ID: str = os.getenv("DEFAULT_PROVIDER_ID", "agnes")

    @property
    def has_agnes_key(self) -> bool:
        return bool(self.AGNES_API_KEY.strip())


settings = Settings()
