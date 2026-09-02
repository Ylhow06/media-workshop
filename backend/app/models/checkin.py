"""签到记录表（v1.3）：积分唯一获取途径为每日签到。"""

from datetime import datetime, UTC

from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, UniqueConstraint

from app.database import Base


class Checkin(Base):
    __tablename__ = "checkins"
    __table_args__ = (
        # 同一用户同一天只能签到一次（防重复签到）
        UniqueConstraint("user_id", "date", name="uq_checkin_user_date"),
    )

    id: int
    user_id: int
    date: str
    credits_gained: int
    created_at: datetime

    id             = Column(Integer, primary_key=True, autoincrement=True)
    user_id        = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    date           = Column(String(10), nullable=False, comment="签到日期 YYYY-MM-DD")
    credits_gained = Column(Integer, nullable=False, default=0, comment="本次签到获得积分")
    created_at     = Column(DateTime, default=lambda: datetime.now(UTC))
