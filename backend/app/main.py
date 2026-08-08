import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.database import init_db
from app.config import settings
from app.routers import auth, upload, task, api_key, download, user
from app.tasks import init_arq_pool, close_arq_pool

logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(name)s | %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动时：初始化数据库 + arq 连接池
    init_db()
    await init_arq_pool()
    yield
    # 关闭时：释放 arq 连接池
    await close_arq_pool()


app = FastAPI(
    title="智能音视频工坊 API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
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


@app.get("/api/health")
def health():
    return {"status": "ok"}

# 挂载静态文件服务 — 用于头像等静态资源访问（放在最后，避免拦截 API 路由）
app.mount("/static", StaticFiles(directory=settings.UPLOAD_DIR), name="static")
