"""积分与模型 provider 相关接口（v1.3 / 阶段7）。

- GET  /api/providers            模型列表（含是否当前选中）
- POST /api/checkin              每日签到（防重复）
- GET  /api/credits              积分余额 + 今日是否已签
- GET  /api/credits/transactions 积分流水明细
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.jwt_auth import get_current_user
from app.models.user import User
from app.schemas.credit import (
    ProviderInfo,
    CheckinResponse,
    CreditsResponse,
    TransactionListResponse,
    CreditTransactionItem,
)
from app.services.provider_config import providers_config
from app.services.provider_resolver import resolve_effective
from app.services import credit_service

router = APIRouter(prefix="/api", tags=["积分与模型"])


@router.get("/providers", response_model=list[ProviderInfo])
async def list_providers(user: User = Depends(get_current_user)):
    """返回可用模型列表（含用户意愿 selected 与当前实际生效 effective）。

    两者可能不一致：积分不足或所选模型不可用时，实际生效的是降级后的免费模型，
    用户需要知道本次真正使用的是哪个模型。
    """
    resolution = resolve_effective(user)
    effective_id = resolution.spec.provider_id if resolution.spec else None
    return [
        ProviderInfo(
            provider_id=p.provider_id,
            name=p.name,
            is_free=p.is_free,
            is_default=p.is_default,
            credit_multiplier=p.credit_multiplier,
            selected=(user.provider_id == p.provider_id),
            effective=(p.provider_id == effective_id),
        )
        for p in providers_config.providers
    ]


@router.post("/checkin", response_model=CheckinResponse)
async def checkin(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """每日签到，发放固定积分"""
    try:
        gained, balance = credit_service.daily_checkin(db, user)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return CheckinResponse(gained=gained, balance=balance, today_checked=True)


@router.get("/credits", response_model=CreditsResponse)
async def credits(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """积分余额与今日签到状态，并附当前是否处于降级状态。

    降级信息随积分一起返回，前端积分卡与模型展示无需额外请求即可知道实际生效模型。
    """
    resolution = resolve_effective(user)
    effective = resolution.spec
    return CreditsResponse(
        balance=credit_service.get_balance(db, user.id),
        today_checked=credit_service.has_checked_today(db, user.id),
        downgraded=resolution.downgraded,
        effective_provider_id=effective.provider_id if effective else None,
        effective_provider_name=effective.name if effective else None,
    )


@router.get("/credits/transactions", response_model=TransactionListResponse)
async def credit_transactions(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """最近积分流水明细"""
    items = credit_service.list_transactions(db, user.id)
    return TransactionListResponse(items=[
        CreditTransactionItem(
            amount=t.amount,
            reason=t.reason,
            task_id=t.task_id,
            created_at=t.created_at,
        )
        for t in items
    ])
