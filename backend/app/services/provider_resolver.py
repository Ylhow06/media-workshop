"""AI 模型选择唯一入口（v1.3.1 S1 收口，F2 统一积分闸门）。

v1.3.0 起「按 user 选模型 + 积分不足降级」规则散落三处且互不一致：
- `process_task._resolve_effective_provider_id`（任务执行，含积分降级）
- `routers/task._resolve_preview_provider`（预检，**无积分降级** ← C2 根因之一）
- `routers/task.create_task` 内联可用性放行
- `routers/user.switch_provider` 内联可用性校验

本模块收口为唯一实现。调用方只判断「返回 None → AI 服务暂不可用」。

v1.3.1 S1：以 `purpose` 参数保留 preview/plan 的路径差异（行为冻结）。
v1.3.1 F2（C2 修复）：删除 `purpose`，**预检/执行/创建/切换统一走积分闸门**——
付费模型且余额 <= CREDIT_DOWNGRADE_THRESHOLD 时：
- resolve_for_call 降级默认免费模型
- can_select 拒绝切换该付费模型（负积分不可选付费）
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
    """解析本次 LLM 调用实际应使用的 ProviderSpec（统一含积分闸门，F2）。

    Args:
        user: 当前用户（None 表示无用户上下文，如内部调用，按默认模型处理）

    Returns:
        生效的 ProviderSpec；无任何可用模型返回 None（调用方转「AI 服务暂不可用」）

    降级规则：
    - 所选 provider 不存在/停用/无可用 Key → 降级默认免费
    - 所选为付费 provider 且余额不足（<= CREDIT_DOWNGRADE_THRESHOLD）
      → 有可用默认模型则降级；**无可用默认模型时仍返回所选付费模型**（宁负积分，不无模型）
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
    """用户能否切换到该模型（供 /user/provider，F2 起含余额判定）。

    - provider 未启用 / 无可用 Key → 不可选
    - 免费 provider → 恒可选
    - 付费 provider → 余额 > CREDIT_DOWNGRADE_THRESHOLD 才可选（负积分不可选付费模型，C2）
    """
    if not _usable(spec):
        return False
    if spec.is_free:
        return True
    return (user.credits or 0) > settings.CREDIT_DOWNGRADE_THRESHOLD
