"""AI 模型选择唯一入口。

调用方只判断「返回 None → AI 服务暂不可用」。
付费模型且余额不足时降级默认免费模型；负积分不可选付费模型。

接口层需要把「本次实际生效的模型」回报给用户（降级必须可见），故解析结果
同时带一个降级标记；降级并不等于「积分不足」——provider 不存在/停用/无 Key
同样会降级，归因由调用方按用户意愿与实际生效的差异派生。
"""

import logging
from dataclasses import dataclass

from app.config import settings
from app.models.user import User
from app.services.provider_config import ProviderSpec, providers_config

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolvedProvider:
    """选模型结果：生效模型 + 是否发生降级。

    Attributes:
        spec: 本次实际生效的模型；None 表示无任何可用模型。
        downgraded: 生效模型是否与用户所选不同（含积分不足降级与模型不可用降级）。
    """

    spec: ProviderSpec | None
    downgraded: bool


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


def _selected_provider_id(user: User | None) -> str:
    """用户所选 provider_id（未选择时取默认模型），用于与生效模型比对是否降级"""
    return (
        (user.provider_id if user and user.provider_id else None)
        or settings.DEFAULT_PROVIDER_ID
    )


def resolve_effective(user: User | None) -> ResolvedProvider:
    """解析本次 LLM 调用生效的模型与降级状态（统一含积分闸门）。

    Args:
        user: 当前用户（None 表示无用户上下文，按默认模型处理）。

    Returns:
        ResolvedProvider；spec 为 None 表示无任何可用模型（调用方按 503 处理），
        此时 downgraded 恒为 False。

    Note:
        降级规则：所选 provider 不存在/停用/无可用 Key → 降级默认免费；
        所选为付费 provider 且余额不足 → 有可用默认模型则降级，无可用默认模型时
        仍返回所选付费模型（宁负积分，不无模型）。
    """
    pid = _selected_provider_id(user)
    spec = providers_config.get_provider(pid)
    if _usable(spec):
        if user is not None and is_paid_and_insufficient(user, spec):
            default = _default_if_usable()
            if default is not None:
                logger.warning(
                    "user %s 的付费 provider %s 积分不足，降级默认免费 %s",
                    user.id, pid, default.provider_id,
                )
                return ResolvedProvider(default, default.provider_id != pid)
            logger.warning(
                "user %s 的付费 provider %s 积分不足且无可用默认模型，沿用付费模型",
                user.id, pid,
            )
        return ResolvedProvider(spec, False)

    default = _default_if_usable()
    if default is not None:
        logger.warning(
            "provider %s 不可用（不存在/停用/无 Key），降级默认免费 %s",
            pid, default.provider_id,
        )
        return ResolvedProvider(default, default.provider_id != pid)
    return ResolvedProvider(None, False)


def resolve_for_call(user: User | None) -> ProviderSpec | None:
    """兼容入口：只取生效模型（执行层不关心是否降级）。"""
    return resolve_effective(user).spec


def select_denial(user: User, spec: ProviderSpec | None) -> str | None:
    """返回「不能切换到该模型」的面向用户原因；可切换时返回 None。

    调用方（切换接口）需要可直接展示的文案，「积分不足」与「模型暂不可用」的
    处理建议完全不同，故把原因与可否一并收口在此，避免两处判定漂移。

    Args:
        user: 当前用户。
        spec: 目标 provider（None 表示不存在）。

    Returns:
        面向用户的中文原因；可切换时返回 None。
    """
    if not _usable(spec):
        return "所选模型暂不可用，请稍后再试"
    if spec.is_free:
        return None
    if (user.credits or 0) <= settings.CREDIT_DOWNGRADE_THRESHOLD:
        return "积分不足，签到获取积分后可切换"
    return None


def can_select(user: User, spec: ProviderSpec | None) -> bool:
    """用户能否切换到该模型（select_denial 的布尔包装）。"""
    return select_denial(user, spec) is None
