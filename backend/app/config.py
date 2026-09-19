import logging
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

    # DeepSeek（平台内置付费模型 base_url，providers.yaml 经 ${DEEPSEEK_BASE_URL} 引用）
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
    # 多步 plan 执行器的整体超时预算（秒）
    TASK_TOTAL_TIMEOUT_SECONDS: int = int(os.getenv("TASK_TOTAL_TIMEOUT_SECONDS", "1800"))

    # Redis
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379")

    # 数据库
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./media_workshop.db")

    # 文档
    ENABLE_DOCS: bool = os.getenv("ENABLE_DOCS", "true").lower() == "true"

    # 水印字体路径
    WATERMARK_FONT_PATH: str = os.getenv(
        "WATERMARK_FONT_PATH",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    )
    WATERMARK_FONT_PATH_CJK: str = os.getenv(
        "WATERMARK_FONT_PATH_CJK",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
    )

    # 压缩 CRF 映射
    COMPRESS_QUALITY_CRF: dict[str, int] = {"low": 35, "medium": 28, "high": 23}

    # 倒放时长上限（秒，v1.3 起不再触发拒倒，保留用于兼容）
    REVERSE_MAX_DURATION_SECONDS: int = int(os.getenv("REVERSE_MAX_DURATION_SECONDS", "60"))

    # reverse 分段倒放的单段时长阈值（秒）
    REVERSE_SEGMENT_SECONDS: int = int(os.getenv("REVERSE_SEGMENT_SECONDS", "45"))

    # Agnes 2.5 Flash 免费模型配置
    AGNES_API_KEY: str = os.getenv("AGNES_API_KEY", "")
    AGNES_BASE_URL: str = os.getenv("AGNES_BASE_URL", "https://api.agnes-ai.cn/v1")

    # FFmpeg 参数 YAML 路径 + 图片上传大小限制
    FFMPEG_OPS_YAML: str = os.getenv(
        "FFMPEG_OPS_YAML",
        os.path.join(os.path.dirname(__file__), "config", "operations.yaml"),
    )
    MAX_IMAGE_SIZE_MB: int = int(os.getenv("MAX_IMAGE_SIZE_MB", "10"))

    # 字幕文件上传大小限制（字幕为纯文本）
    MAX_SUBTITLE_SIZE_MB: int = int(os.getenv("MAX_SUBTITLE_SIZE_MB", "2"))

    # 平台内置模型配置 YAML 路径
    PROVIDERS_YAML: str = os.getenv(
        "PROVIDERS_YAML",
        os.path.join(os.path.dirname(__file__), "config", "providers.yaml"),
    )

    # 积分体系默认值（可配置）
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

    # 执行前澄清的最大轮数：达到上限仍缺参则终止本次提交，提示用户改写描述。
    # 追问无果必须有终点，否则前端会无限循环追问同一参数并持续计费。
    MAX_CLARIFY_ROUNDS: int = int(os.getenv("MAX_CLARIFY_ROUNDS", "5"))

    # 用户可控文本的长度上限（提示词注入加固）。
    # 描述与澄清答案是指令/意图的载体，超限直接拒绝；文件名只作展示与模型上下文，
    # 超限截断（见 text_guard.sanitize_filename）。上限同时约束单次请求的提示词体量。
    MAX_DESCRIPTION_CHARS: int = int(os.getenv("MAX_DESCRIPTION_CHARS", "2000"))
    MAX_FILENAME_CHARS: int = int(os.getenv("MAX_FILENAME_CHARS", "128"))
    MAX_CLARIFY_ITEMS: int = int(os.getenv("MAX_CLARIFY_ITEMS", "20"))
    MAX_CLARIFY_ANSWER_CHARS: int = int(os.getenv("MAX_CLARIFY_ANSWER_CHARS", "500"))
    # 同一必填参数被重复追问的次数上限：达到即判「无效澄清」终止（不再调用 LLM）
    MAX_SAME_PARAM_ASKS: int = int(os.getenv("MAX_SAME_PARAM_ASKS", "3"))

    # 应用日志级别（DEBUG/INFO/WARNING/ERROR，默认 INFO）
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO").upper()


_LOG_LEVELS: dict[str, int] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}


def configure_logging() -> None:
    """应用日志统一初始化（main.py 与 arq worker 共用）：
    - root 固定 INFO（避免全局 DEBUG 时第三方日志刷屏）
    - app.* 包内日志级别 = settings.LOG_LEVEL，用于定位 AI 拆解 / 任务执行链路
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)-8s %(name)s | %(message)s",
        force=True,
    )
    logging.getLogger("app").setLevel(_LOG_LEVELS.get(settings.LOG_LEVEL, logging.INFO))


settings = Settings()
