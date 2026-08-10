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


settings = Settings()
