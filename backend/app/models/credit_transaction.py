"""积分流水表（v1.3）：记录每笔积分变动（签到入账 / 任务消耗），留痕防滥用。"""

from datetime import datetime, UTC

from sqlalchemy import Column, Integer, String, DateTime, ForeignKey

from app.database import Base


class CreditTransaction(Base):
    __tablename__ = "credit_transactions"

    id: int
    user_id: int
    amount: int
    reason: str
    task_id: str | None
    created_at: datetime

    id         = Column(Integer, primary_key=True, autoincrement=True)
    user_id    = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    amount     = Column(Integer, nullable=False, comment="正=入账(签到)，负=消费(计费)")
    reason     = Column(String(20), nullable=False, comment="checkin | consume")
    task_id    = Column(String(36), nullable=True, comment="关联任务 task_id（消耗时有）")
    created_at = Column(DateTime, default=lambda: datetime.now(UTC), index=True)
