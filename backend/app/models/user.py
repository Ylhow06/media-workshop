from sqlalchemy import Column, Integer, String, DateTime
from app.database import Base
from datetime import datetime


class User(Base):
    __tablename__ = "users"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    openid        = Column(String(64), unique=True, nullable=False, index=True)
    nickname      = Column(String(128))
    avatar_url    = Column(String(512))
    created_at    = Column(DateTime, default=datetime.utcnow)
    last_login_at = Column(DateTime, default=datetime.utcnow)
