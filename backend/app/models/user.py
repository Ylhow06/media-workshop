from sqlalchemy import Column, Integer, String, DateTime
from app.database import Base
from datetime import datetime, UTC


class User(Base):
    __tablename__ = "users"

    id                     = Column(Integer, primary_key=True, autoincrement=True)
    openid                 = Column(String(64), unique=True, nullable=False, index=True)
    nickname               = Column(String(128))
    avatar_url             = Column(String(512))
    agreed_user_version    = Column(Integer, comment="已同意的用户协议版本号，NULL=从未同意")
    agreed_privacy_version = Column(Integer, comment="已同意的隐私协议版本号，NULL=从未同意")
    created_at             = Column(DateTime, default=lambda: datetime.now(UTC))
    last_login_at          = Column(DateTime, default=lambda: datetime.now(UTC))
