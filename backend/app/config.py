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

    # v1.1.1 新增：倒放时长上限（秒）。reverse 需将整段媒体缓存到内存，
    # 超长文件会占用大量内存，超限时任务直接失败并提示用户先裁剪。
    REVERSE_MAX_DURATION_SECONDS: int = int(os.getenv("REVERSE_MAX_DURATION_SECONDS", "60"))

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

    @property
    def has_agnes_key(self) -> bool:
        return bool(self.AGNES_API_KEY.strip())


settings = Settings()
