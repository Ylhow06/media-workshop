from datetime import datetime, UTC

from sqlalchemy import Column, Integer, String, Text, DateTime

from app.database import Base


class Agreement(Base):
    __tablename__ = "agreements"

    id: int
    type: str
    version: int
    title: str
    content: str
    created_at: datetime

    id         = Column(Integer, primary_key=True, autoincrement=True)
    type       = Column(String(16), nullable=False, index=True, comment="user | privacy")
    version    = Column(Integer, nullable=False, comment="协议版本号，递增")
    title      = Column(String(128), nullable=False, comment="协议标题")
    content    = Column(Text, nullable=False, comment="协议正文（Markdown）")
    created_at = Column(DateTime, default=lambda: datetime.now(UTC))
