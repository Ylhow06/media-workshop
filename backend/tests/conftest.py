"""测试夹具 — 共享的数据库、客户端、用户等"""

import os
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

# 测试环境变量必须在导入 app 之前设置
os.environ.setdefault("WECHAT_APPID", "wx_test")
os.environ.setdefault("WECHAT_SECRET", "test_secret")
os.environ.setdefault("JWT_SECRET", "test-jwt-secret-for-testing")
os.environ.setdefault("JWT_EXPIRE_HOURS", "720")
os.environ.setdefault("API_KEY_ENCRYPTION_SECRET", "test-aes-secret-for-testing-only")
os.environ.setdefault("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
os.environ.setdefault("UPLOAD_DIR", "./data/uploads")
os.environ.setdefault("RESULT_DIR", "./data/results")
os.environ.setdefault("MAX_VIDEO_SIZE_MB", "200")
os.environ.setdefault("MAX_AUDIO_SIZE_MB", "50")
os.environ.setdefault("FFMPEG_TIMEOUT_SECONDS", "300")
os.environ.setdefault("FFMPEG_CONCURRENCY", "1")
os.environ.setdefault("TASK_POLL_MAX_SECONDS", "300")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379")
# v1.3：平台内置模型配置（provider_config 启动加载 providers.yaml 需解析这些占位符）
os.environ.setdefault("AGNES_API_KEY", "sk-test-agnes-key")
os.environ.setdefault("AGNES_BASE_URL", "https://apihub.agnes-ai.com/v1")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test-deepseek-key")
os.environ.setdefault("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
# v1.2.0：指向测试用的 YAML（由 test_operation_config.py 的 fixture 覆盖）
os.environ.setdefault("FFMPEG_OPS_YAML", "./app/config/operations.yaml")
os.environ.setdefault("MAX_IMAGE_SIZE_MB", "10")

# 使用内存数据库进行测试
TEST_DATABASE_URL = "sqlite:///:memory:"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

from app.database import Base, get_db
from app.main import app
from app.models.user import User
from app.models.api_key import APIKey
from app.models.task import Task
from app.models.agreement import Agreement
from app.models.task_file import TaskFile  # v1.2.0：确保 Base.metadata 包含 task_files 表
from app.models.checkin import Checkin        # v1.3：签到记录表
from app.models.credit_transaction import CreditTransaction  # v1.3：积分流水表
from app.services.auth_service import create_token

# 创建测试引擎（SQLite 内存数据库，单连接保持表存活）
test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


def override_get_db():
    """测试用的数据库依赖注入"""
    db = TestSessionLocal()
    try:
        yield db
    finally:
        db.close()


# 覆盖 FastAPI 的数据库依赖
app.dependency_overrides[get_db] = override_get_db  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def setup_db():
    """每个测试前重建表"""
    # 确保所有模型都已注册到 Base.metadata（防止 app.main 导入导致 Base 实例不一致）
    from app.models.user import User        # noqa: F401
    from app.models.api_key import APIKey   # noqa: F401
    from app.models.task import Task        # noqa: F401
    from app.models.agreement import Agreement  # noqa: F401
    from app.models.task_file import TaskFile  # noqa: F401
    from app.models.checkin import Checkin          # noqa: F401
    from app.models.credit_transaction import CreditTransaction  # noqa: F401
    Base.metadata.create_all(bind=test_engine)
    yield
    Base.metadata.drop_all(bind=test_engine)


@pytest.fixture
def client():
    """FastAPI TestClient"""
    return TestClient(app)


@pytest.fixture
def db_session():
    """独立的数据库 session"""
    db = TestSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def test_user(db_session):
    """创建测试用户并返回"""
    user = User(openid="test_openid_abc123", nickname="测试用户")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def auth_token(test_user):
    """为测试用户生成有效的 JWT"""
    return create_token(test_user.openid, test_user.id)


@pytest.fixture
def auth_headers(auth_token):
    """携带 JWT 的请求头"""
    return {"Authorization": f"Bearer {auth_token}"}


@pytest.fixture
def test_user_with_api_key(db_session, test_user):
    """创建已配置 API Key 的测试用户"""
    from app.services.encryption_service import encrypt
    encrypted = encrypt("sk-test-key-for-integration-test")
    apikey = APIKey(user_id=test_user.id, encrypted_key=encrypted, service_mode="deepseek")
    db_session.add(apikey)
    db_session.commit()
    return test_user
