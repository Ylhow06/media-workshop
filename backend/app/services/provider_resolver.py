"""AI 模型选择唯一入口。

调用方只判断「返回 None → AI 服务暂不可用」。
付费模型且余额不足时降级默认免费模型；负积分不可选付费模型。
"""

import logging

from app.config import settings
from app.models.user import User
from app.services.provider_config import ProviderSpec, providers_config

logger = logging.getLogger(__name__)


def is_paid_and_insufficient(user: User, provider: ProviderSpec) -> bool:
    """是否「付费 provider 且余额不足」，用于拆 plan 前降级免费。

    免费 provider 恒不触发；付费 provider 当余额 <= CREDIT_DOWNGRADE_THRESHOLD 时触发。
    """
    if provider.is_free:
        return False
    return (user.credits or 0) <= settings.CREDIT_DOWNGRADE_THRESHOLD


def _usable(spec: ProviderSpec | None) -> bool:
    """provider 是否启用且配置了可用 Key"""
    return spec is not None and spec.enabled and bool(spec.api_key.strip())


def _default_if_usable() -> ProviderSpec | None:
    default = providers_config.get_default()
    return default if _usable(default) else None


def resolve_for_call(user: User | None) -> ProviderSpec | None:
    """解析本次 LLM 调用实际应使用的 ProviderSpec（统一含积分闸门）。

    Args:
        user: 当前用户（None 表示无用户上下文，按默认模型处理）

    Returns:
        生效的 ProviderSpec；无任何可用模型返回 None

    降级规则：
    - 所选 provider 不存在/停用/无可用 Key → 降级默认免费
    - 所选为付费 provider 且余额不足 → 有可用默认模型则降级；
      无可用默认模型时仍返回所选付费模型（宁负积分，不无模型）
    """
    pid = (
        (user.provider_id if user and user.provider_id else None)
        or settings.DEFAULT_PROVIDER_ID
    )
    spec = providers_config.get_provider(pid)
    if _usable(spec):
        if user is not None and is_paid_and_insufficient(user, spec):
            default = _default_if_usable()
            if default is not None:
                logger.warning(
                    "user %s 的付费 provider %s 积分不足，降级默认免费 %s",
                    user.id, pid, default.provider_id,
                )
                return default
            logger.warning(
                "user %s 的付费 provider %s 积分不足且无可用默认模型，沿用付费模型",
                user.id, pid,
            )
        return spec

    default = _default_if_usable()
    if default is not None:
        logger.warning(
            "provider %s 不可用（不存在/停用/无 Key），降级默认免费 %s",
            pid, default.provider_id,
        )
        return default
    return None


def can_select(user: User, spec: ProviderSpec | None) -> bool:
    """用户能否切换到该模型（供 /user/provider）。

    - provider 未启用 / 无可用 Key → 不可选
    - 免费 provider → 恒可选
    - 付费 provider → 余额 > CREDIT_DOWNGRADE_THRESHOLD 才可选
    """
    if not _usable(spec):
        return False
    if spec.is_free:
        return True
    return (user.credits or 0) > settings.CREDIT_DOWNGRADE_THRESHOLD
