"""积分服务（v1.3 / 阶段7）：签到发放、计费扣减、流水留痕。

核心换算（config.py 默认，可配）：
- 签到每日发放 CHECKIN_DAILY_CREDITS（10）
- token→积分：consumed = floor(total_tokens * credit_multiplier / CREDIT_TOKEN_BASE)
  免费模型 credit_multiplier=0 → 不扣
- 最小积分单位 CREDIT_MIN_UNIT（1）；不足 1 不扣
- 余额可为负（签到补）；CREDIT_DOWNGRADE_THRESHOLD 供付费降级判断

数据落库（阶段2 已建表）：
- user.credits 余额；Checkin 签到（unique(user_id, date)）；CreditTransaction 流水
"""

import logging
from datetime import datetime

from sqlalchemy.orm import Session

from app.config import settings
from app.models.user import User
from app.models.checkin import Checkin
from app.models.credit_transaction import CreditTransaction
from app.services.provider_config import ProviderSpec

logger = logging.getLogger(__name__)


def _today() -> str:
    """签到自然日（YYYY-MM-DD）。与前端本地自然日一致（服务器时区建议东八区）。"""
    return datetime.now().date().isoformat()


def get_balance(db: Session, user_id: int) -> int:
    """读取用户当前积分余额"""
    user = db.get(User, user_id)
    return user.credits if user else 0


def daily_checkin(db: Session, user: User) -> tuple[int, int]:
    """每日签到，发放固定积分。

    Args:
        db: db session
        user: User 对象（应已绑定 session）

    Returns:
        (gained, new_balance)

    Raises:
        ValueError: 同一天已签到过
    """
    date_str = _today()
    existing = (
        db.query(Checkin)
        .filter_by(user_id=user.id, date=date_str)
        .first()
    )
    if existing:
        raise ValueError("今天已签到，明天再来吧")

    gained = settings.CHECKIN_DAILY_CREDITS
    checkin = Checkin(user_id=user.id, date=date_str, credits_gained=gained)
    db.add(checkin)
    user.credits = (user.credits or 0) + gained
    db.add(user)
    # 流水（正）
    db.add(CreditTransaction(
        user_id=user.id, amount=gained, reason="checkin",
    ))
    db.commit()
    logger.info("user %s 签到 +%d", user.id, gained)
    return gained, user.credits


def _usage_tokens(usage: dict | None) -> int:
    """从 usage 提取总 token 数；无 usage 视为 0"""
    if not usage:
        return 0
    total = usage.get("total_tokens")
    if total is not None:
        return int(total)
    return int(usage.get("prompt_tokens", 0)) + int(usage.get("completion_tokens", 0))


def estimate_consume(provider: ProviderSpec, usage: dict | None) -> int:
    """估算某次 usage 折算的积分消耗（不做扣减，供前端预估价）。"""
    if provider.is_free:
        return 0
    tokens = _usage_tokens(usage)
    if tokens <= 0:
        return 0
    amount = int(tokens * provider.credit_multiplier / settings.CREDIT_TOKEN_BASE)
    # 小于最小积分单位视为 0（不扣）
    return max(0, amount)


def deduct_usage(
    db: Session,
    user_id: int,
    provider: ProviderSpec,
    usage: dict | None,
    task_id: str | None = None,
) -> int:
    """LLM 调用后按 usage×credit_multiplier 精确扣分。

    免费模型（is_free / multiplier=0）不扣。usage 缺失（模型未返回）视为 0 不扣。

    Returns:
        实际扣除的积分（免费/不足基准时为 0）
    """
    amount = estimate_consume(provider, usage)
    if amount <= 0:
        return 0

    user = db.get(User, user_id)
    if user is None:
        return 0
    user.credits = (user.credits or 0) - amount
    db.add(user)
    db.add(CreditTransaction(
        user_id=user.id, amount=-amount, reason="consume", task_id=task_id,
    ))
    db.commit()
    logger.info("user %s LLM(%s) 扣 -%d", user_id, provider.provider_id, amount)
    return amount


def is_paid_and_insufficient(user: User, provider: ProviderSpec) -> bool:
    """是否「付费 provider 且余额不足」，用于拆 plan 前降级免费。

    免费 provider 恒不触发；付费 provider 当余额 <= CREDIT_DOWNGRADE_THRESHOLD 时触发。
    """
    if provider.is_free:
        return False
    return (user.credits or 0) <= settings.CREDIT_DOWNGRADE_THRESHOLD


def list_transactions(db: Session, user_id: int, limit: int = 50) -> list[CreditTransaction]:
    """最近积分流水（倒序）"""
    return (
        db.query(CreditTransaction)
        .filter_by(user_id=user_id)
        .order_by(CreditTransaction.created_at.desc())
        .limit(limit)
        .all()
    )


def has_checked_today(db: Session, user_id: int) -> bool:
    """今天是否已签到"""
    date_str = _today()
    return (
        db.query(Checkin)
        .filter_by(user_id=user_id, date=date_str)
        .first()
        is not None
    )
