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
    # v1.3 新增：积分 / 所选模型
    credits: int
    provider_id: str

    id                     = Column(Integer, primary_key=True, autoincrement=True)
    openid                 = Column(String(64), unique=True, nullable=False, index=True)
    nickname               = Column(String(128))
    avatar_url             = Column(String(512))
    agreed_user_version    = Column(Integer, comment="已同意的用户协议版本号，NULL=从未同意")
    agreed_privacy_version = Column(Integer, comment="已同意的隐私协议版本号，NULL=从未同意")
    created_at             = Column(DateTime, default=lambda: datetime.now(UTC))
    last_login_at          = Column(DateTime, default=lambda: datetime.now(UTC))
    # v1.3 新增：积分余额（默认 0）；所选模型 provider_id（默认指向 providers.yaml 的默认免费模型）
    credits                = Column(Integer, nullable=False, default=0, comment="积分余额（新用户 0，签到获取）")
    provider_id            = Column(String(32), nullable=False, default="agnes", comment="用户所选模型 provider_id，默认免费模型")
