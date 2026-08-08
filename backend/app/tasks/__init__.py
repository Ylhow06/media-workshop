"""arq 异步任务队列管理"""

import logging
from urllib.parse import urlparse

from arq.connections import ArqRedis, RedisSettings, create_pool
from app.config import settings

logger = logging.getLogger(__name__)

_pool: ArqRedis | None = None


def _build_redis_settings() -> RedisSettings:
    """从 REDIS_URL 构建 arq RedisSettings 对象"""
    parsed = urlparse(settings.REDIS_URL)
    return RedisSettings(
        host=parsed.hostname or "localhost",
        port=parsed.port or 6379,
        password=parsed.password or None,
        database=int(parsed.path.lstrip("/") or 0) if parsed.path else 0,
        conn_timeout=3,       # 连接超时 3 秒，防止本机无 Redis 时卡死
        conn_retries=1,       # 只重试 1 次
    )


async def init_arq_pool() -> ArqRedis | None:
    """初始化 arq Redis 连接池（在 FastAPI lifespan 中调用）

    如果 Redis 不可用，打印警告但不阻止服务启动。
    """
    global _pool
    try:
        _pool = await create_pool(_build_redis_settings())
        logger.info("arq Redis 连接池已就绪")
    except Exception as e:
        logger.warning(f"Redis 不可用，任务队列功能将被禁用: {e}")
        _pool = None
    return _pool


async def close_arq_pool():
    """关闭 arq 连接池"""
    global _pool
    if _pool:
        await _pool.close()
        _pool = None


async def get_arq_pool() -> ArqRedis | None:
    """获取 arq 连接池（供 router 使用）"""
    return _pool
