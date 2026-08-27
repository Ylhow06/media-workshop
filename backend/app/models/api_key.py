from datetime import datetime, UTC

from sqlalchemy import Column, Integer, String, DateTime, ForeignKey

from app.database import Base


class APIKey(Base):
    __tablename__ = "api_keys"

    id: int
    user_id: int
    encrypted_key: str
    service_mode: str  # v1.1.3: "deepseek" | "agnes"
    created_at: datetime
    updated_at: datetime

    id            = Column(Integer, primary_key=True, autoincrement=True)
    user_id       = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False)
    encrypted_key = Column(String(512), nullable=False)
    service_mode  = Column(String(20), nullable=False, default="deepseek")  # v1.1.3 新增
    created_at    = Column(DateTime, default=lambda: datetime.now(UTC))
    updated_at    = Column(DateTime, default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC))
