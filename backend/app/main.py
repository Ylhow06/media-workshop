import logging
from contextlib import asynccontextmanager
from datetime import datetime, UTC

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.database import init_db
from app.config import settings
from app.routers import auth, upload, task, api_key, download, user, agreement
from app.tasks import init_arq_pool, close_arq_pool
from app.seed_data import AGREEMENT_SEEDS

logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(name)s | %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 启动时：初始化数据库 + seed → arq 连接池
    init_db()
    _seed_agreements()
    await init_arq_pool()
    yield
    # 关闭时：释放 arq 连接池
    await close_arq_pool()


enable_docs = settings.ENABLE_DOCS

app = FastAPI(
    title="言影智剪 API",
    version="1.0.1",
    docs_url="/docs" if enable_docs else None,
    redoc_url="/redoc" if enable_docs else None,
    openapi_url="/openapi.json" if enable_docs else None,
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
