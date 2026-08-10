from datetime import datetime, UTC

from sqlalchemy import Column, Integer, String, DateTime

from app.database import Base


class User(Base):
    __tablename__ = "users"

    id: int
    openid: str
    nickname: str | None
    avatar_url: str | None
    agreed_user_version: int | None
    agreed_privacy_version: int | None
    created_at: datetime
    last_login_at: datetime

    id                     = Column(Integer, primary_key=True, autoincrement=True)
    openid                 = Column(String(64), unique=True, nullable=False, index=True)
    nickname               = Column(String(128))
    avatar_url             = Column(String(512))
    agreed_user_version    = Column(Integer, comment="已同意的用户协议版本号，NULL=从未同意")
    agreed_privacy_version = Column(Integer, comment="已同意的隐私协议版本号，NULL=从未同意")
    created_at             = Column(DateTime, default=lambda: datetime.now(UTC))
    last_login_at          = Column(DateTime, default=lambda: datetime.now(UTC))
