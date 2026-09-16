"""积分 / 模型 provider 相关 schema（v1.3 / 阶段7）。"""

from datetime import datetime

from pydantic import BaseModel


class ProviderInfo(BaseModel):
    """模型列表项（GET /api/providers）"""
    provider_id: str
    name: str
    is_free: bool
    is_default: bool
    credit_multiplier: float          # 积分倍率（付费模型如 deepseek 1.0）
    selected: bool = False            # 用户意愿：user.provider_id 指向该项
    effective: bool = False           # 当前实际生效（含积分不足/不可用的降级结果）


class CheckinResponse(BaseModel):
    """签到结果（POST /api/checkin）"""
    gained: int
    balance: int
    today_checked: bool = True


class CreditsResponse(BaseModel):
    """积分余额与签到状态（GET /api/credits）"""
    balance: int
    today_checked: bool
    # 降级信息随积分返回：前端积分卡与「我的」页模型展示无需额外请求
    downgraded: bool = False
    effective_provider_id: str | None = None
    effective_provider_name: str | None = None


class CreditTransactionItem(BaseModel):
    """积分流水条目"""
    amount: int        # 正=签到入账，负=任务消耗
    reason: str        # checkin | consume
    task_id: str | None
    created_at: datetime


class TransactionListResponse(BaseModel):
    """积分流水列表（GET /api/credits/transactions）"""
    items: list[CreditTransactionItem]


class ProviderSwitchRequest(BaseModel):
    """切换所选模型（POST /api/user/provider）"""
    provider_id: str


class ProviderSwitchResponse(BaseModel):
    """切换结果"""
    provider_id: str
    name: str
    is_free: bool
