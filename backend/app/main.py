import logging
from contextlib import asynccontextmanager
from datetime import datetime, UTC

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.staticfiles import StaticFiles
from uvicorn.logging import AccessFormatter, DefaultFormatter

from app.config import settings
from app.database import init_db
from app.routers import auth, upload, task, api_key, download, user, agreement, credit
from app.seed_data import AGREEMENT_SEEDS
from app.tasks import init_arq_pool, close_arq_pool

logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(name)s | %(message)s")


class _HealthCheckLogFilter(logging.Filter):
    """过滤健康检查请求（/api/health）的访问日志"""

    def filter(self, record: logging.LogRecord) -> bool:
        return (
            getattr(record, "path", None) != "/api/health"
            and "/api/health" not in record.getMessage()
        )


class _NotFoundLogFilter(logging.Filter):
    """过滤 404 响应日志（公网扫描器探测不存在路径产生的噪音）"""

    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn 访问日志把状态码作为位置参数传入（第 5 个）；非标准记录时安全保留
        status = getattr(record, "status_code", None)
        if not isinstance(status, int):
            args = record.args
            status = (
                args[4]
                if isinstance(args, tuple) and len(args) >= 5 and isinstance(args[4], int)
                else None
            )
        return status != 404


class _AccessLogFormatter(AccessFormatter):
    """uvicorn 访问日志格式化：在默认输出基础上增加时间戳；字段缺失时安全降级"""

    def __init__(self) -> None:
        super().__init__(
            fmt='%(levelprefix)s %(asctime)s %(client_addr)s - "%(request_line)s" %(status_code)s',
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        self._fallback_formatter = DefaultFormatter(
            fmt="%(levelprefix)s %(asctime)s %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

    def formatMessage(self, record: logging.LogRecord) -> str:
        try:
            return super().formatMessage(record)
        except (ValueError, TypeError):
            # 非标准访问日志（缺少 client_addr 等字段）：降级输出，避免崩溃
            return self._fallback_formatter.formatMessage(record)


def _configure_access_log() -> None:
    """自定义 uvicorn 访问日志：记录时间与真实客户端 IP，并过滤健康检查与 404 噪音"""
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _HealthCheckLogFilter) for f in access_logger.filters):
        access_logger.addFilter(_HealthCheckLogFilter())
    if not any(isinstance(f, _NotFoundLogFilter) for f in access_logger.filters):
        access_logger.addFilter(_NotFoundLogFilter())
    formatter = _AccessLogFormatter()
    for handler in access_logger.handlers:
        handler.setFormatter(formatter)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 启动时：初始化数据库 + seed → arq 连接池
    _configure_access_log()
    init_db()
    _seed_agreements()
    await init_arq_pool()
    yield
    # 关闭时：释放 arq 连接池
    await close_arq_pool()


enable_docs = settings.ENABLE_DOCS
_openapi_url: str | None = "/openapi.json" if enable_docs else None
_title = "言影智剪 API"

app = FastAPI(
    title=_title,
    version="1.2.1",
    docs_url=None,  # 手动注册以替换 CDN（jsdelivr 国内被墙）
    redoc_url="/redoc" if enable_docs else None,
    openapi_url=_openapi_url,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,  # type: ignore[arg-type]
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册路由
app.include_router(auth.router)
app.include_router(upload.router)
app.include_router(task.router)
app.include_router(api_key.router)
app.include_router(download.router)
app.include_router(user.router)
app.include_router(agreement.router)
app.include_router(credit.router)

# ── 手动注册 /docs（替换默认 CDN 为国内可访问的 bootcdn） ──
if enable_docs:
    @app.get("/docs", include_in_schema=False)
    async def custom_swagger_ui_html():
        return get_swagger_ui_html(
            openapi_url=_openapi_url,
            title=f"{_title} - Swagger UI",
            swagger_js_url="https://cdn.bootcdn.net/ajax/libs/swagger-ui/5.10.3/swagger-ui-bundle.js",
            swagger_css_url="https://cdn.bootcdn.net/ajax/libs/swagger-ui/5.10.3/swagger-ui.css",
        )


@app.get("/api/health")
def health():
    return {"status": "ok"}


def _seed_agreements():
    """插入 seed_data 中 DB 尚不存在的协议版本（按 type + version 去重）"""
    from app.models.agreement import Agreement
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        # 查出每种协议在 DB 中的最高版本
        existing: dict[str, int] = {}
        for row in db.query(Agreement.type, Agreement.version).all():
            existing[row[0]] = max(existing.get(row[0], 0), row[1])

        now = datetime.now(UTC)
        inserted = 0
        for a_type, version, title, content in AGREEMENT_SEEDS:
            if version > existing.get(a_type, 0):
                db.add(Agreement(
                    type=a_type, version=version, title=title,
                    content=content, created_at=now,
                ))
                inserted += 1
                existing[a_type] = max(existing.get(a_type, 0), version)
        if inserted:
            db.commit()
            logging.getLogger(__name__).info(f"Seeded {inserted} new agreement version(s)")
    finally:
        db.close()

# 挂载静态文件服务 — 用于头像等静态资源访问（放在最后，避免拦截 API 路由）
app.mount("/static", StaticFiles(directory=settings.UPLOAD_DIR), name="static")
