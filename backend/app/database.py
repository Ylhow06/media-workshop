from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker, declarative_base
from app.config import settings
import logging

logger = logging.getLogger(__name__)

engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in settings.DATABASE_URL else {}
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def init_db():
    """创建所有表 + 自动补全缺失列"""
    # 1. 创建不存在的表
    Base.metadata.create_all(bind=engine)

    # 2. 对已存在的表补全缺失的列（SQLite 不支持 ALTER COLUMN，手动 ALTER TABLE ADD）
    try:
        inspector = inspect(engine)
        for table_name in inspector.get_table_names():
            existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
            table = Base.metadata.tables.get(table_name)
            if table is None:
                continue
            for col in table.columns:
                if col.name not in existing_cols:
                    col_def = _column_to_sqlite(col)
                    sql = f"ALTER TABLE {table_name} ADD COLUMN {col_def}"
                    logger.info(f"Migrating: {sql}")
                    with engine.connect() as conn:
                        conn.execute(text(sql))
                        conn.commit()
    except Exception as e:
        logger.warning(f"Migration check failed (non-fatal): {e}")


def _column_to_sqlite(col) -> str:
    """将 SQLAlchemy Column 转为 SQLite ADD COLUMN 语句片段"""
    col_type = str(col.type)
    if isinstance(col.type, type) and issubclass(col.type.__class__, type):
        pass  # already a string from str()
    nullable = "" if col.nullable else " NOT NULL"
    default = ""
    if col.default:
        arg = col.default.arg
        if isinstance(arg, str):
            default = f" DEFAULT '{arg}'"
        elif isinstance(arg, (int, float)):
            default = f" DEFAULT {arg}"
    return f"{col.name} {col_type}{nullable}{default}"


def get_db():
    """FastAPI 依赖注入：返回 session 并在 finally 中关闭"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
