"""arq 异步任务队列管理"""

from urllib.parse import urlparse

from arq.connections import ArqRedis, RedisSettings, create_pool
from app.config import settings

_pool: ArqRedis | None = None


def _build_redis_settings() -> RedisSettings:
    """从 REDIS_URL 构建 arq RedisSettings 对象"""
    parsed = urlparse(settings.REDIS_URL)
    return RedisSettings(
        host=parsed.hostname or "localhost",
        port=parsed.port or 6379,
        password=parsed.password or None,
        database=int(parsed.path.lstrip("/") or 0) if parsed.path else 0,
    )


async def init_arq_pool() -> ArqRedis:
    """初始化 arq Redis 连接池（在 FastAPI lifespan 中调用）"""
    global _pool
    _pool = await create_pool(_build_redis_settings())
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
