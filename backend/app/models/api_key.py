from sqlalchemy import Column, Integer, String, DateTime, ForeignKey
from app.database import Base
from datetime import datetime, UTC


class APIKey(Base):
    __tablename__ = "api_keys"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    user_id       = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False)
    encrypted_key = Column(String(512), nullable=False)
    created_at    = Column(DateTime, default=lambda: datetime.now(UTC))
    updated_at    = Column(DateTime, default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC))
