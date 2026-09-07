"""provider_resolver 选模型与积分降级测试（v1.3.1 S1 新增，F2 统一闸门后更新）。

原 test_executor.py::TestProviderResolution（provider 解析 3 用例）迁入本文件，
并改用**假 provider 配置**（monkeypatch provider_resolver.providers_config），
不依赖真实 providers.yaml 的 Key/余额，测试确定性强。

F2（C2）：resolve_for_call 统一含积分闸门（预检/执行不再有 purpose 差异）；
can_select 对付费模型要求余额 > CREDIT_DOWNGRADE_THRESHOLD。
"""

import uuid

import pytest

from app.models.user import User
from app.services import provider_resolver as pr
from app.services.provider_config import ProviderSpec


def _spec(pid: str, *, is_free=False, is_default=False, enabled=True) -> ProviderSpec:
    return ProviderSpec(
        name=pid, provider_id=pid, base_url="http://test.local/v1",
        api_key="sk-test" if enabled else "",
        model_name="m", credit_multiplier=0.0 if is_free else 1.0,
        is_free=is_free, is_default=is_default, enabled=enabled,
    )


FREE = _spec("free", is_free=True, is_default=True)
PAID = _spec("paid")
DOWN = _spec("paid_down", enabled=False)


class _FakeConfig:
    """最小可用替身：get_provider / get_default"""

    def __init__(self, providers, default):
        self._map = {p.provider_id: p for p in providers}
        self._default = default

    def get_provider(self, pid):
        return self._map.get(pid)

    def get_default(self):
        return self._default


@pytest.fixture
def cfg(monkeypatch):
    fake = _FakeConfig([FREE, PAID, DOWN], FREE)
    monkeypatch.setattr(pr, "providers_config", fake)
    return fake


def _user(provider_id=None, credits=100) -> User:
    return User(openid=f"prov_{uuid.uuid4().hex}", provider_id=provider_id, credits=credits)


class TestResolveForCall:
    def test_user_provider_none_uses_default(self, cfg):
        assert pr.resolve_for_call(_user(None)) is FREE

    def test_valid_provider_resolves(self, cfg):
        assert pr.resolve_for_call(_user("free")) is FREE

    def test_unknown_provider_falls_back_to_default(self, cfg):
        assert pr.resolve_for_call(_user("no_such_provider_zzz")) is FREE

    def test_disabled_provider_falls_back_to_default(self, cfg):
        assert pr.resolve_for_call(_user("paid_down")) is FREE

    def test_paid_insufficient_downgrades(self, cfg):
        """F2：无论预检/执行，付费且余额不足一律降级默认免费（C2 主路径）"""
        u = _user("paid", credits=0)
        assert pr.resolve_for_call(u) is FREE

    def test_paid_insufficient_negative_balance_downgrades(self, cfg):
        """C2 样本：余额 -2 也降级，不再扣到 -5"""
        u = _user("paid", credits=-2)
        assert pr.resolve_for_call(u) is FREE

    def test_paid_sufficient_keeps_paid(self, cfg):
        u = _user("paid", credits=100)
        assert pr.resolve_for_call(u) is PAID

    def test_paid_insufficient_without_default_keeps_paid(self, monkeypatch):
        """无可用默认模型时仍返回付费模型（宁负积分，不无模型）"""
        monkeypatch.setattr(pr, "providers_config", _FakeConfig([PAID], None))
        u = _user("paid", credits=0)
        assert pr.resolve_for_call(u) is PAID

    def test_no_available_model_returns_none(self, monkeypatch):
        """选中与默认都不可用 → None（调用方转「AI 服务暂不可用」）"""
        monkeypatch.setattr(pr, "providers_config", _FakeConfig([DOWN], None))
        u = _user("paid_down")
        assert pr.resolve_for_call(u) is None


class TestCanSelect:
    def test_free_always_selectable(self, cfg):
        assert pr.can_select(_user("x", credits=-5), FREE) is True

    def test_paid_selectable_with_positive_balance(self, cfg):
        assert pr.can_select(_user("x", credits=100), PAID) is True

    def test_paid_rejected_when_insufficient(self, cfg):
        """F2：负积分不可选付费模型（C2）"""
        assert pr.can_select(_user("x", credits=0), PAID) is False
        assert pr.can_select(_user("x", credits=-2), PAID) is False

    def test_disabled_not_selectable(self, cfg):
        assert pr.can_select(_user("x"), DOWN) is False

    def test_none_not_selectable(self, cfg):
        assert pr.can_select(_user("x"), None) is False


class TestIsPaidAndInsufficient:
    def test_free_never_insufficient(self):
        assert pr.is_paid_and_insufficient(_user("x", credits=-5), FREE) is False

    def test_paid_insufficient_when_low(self):
        assert pr.is_paid_and_insufficient(_user("x", credits=0), PAID) is True

    def test_paid_sufficient(self):
        assert pr.is_paid_and_insufficient(_user("x", credits=100), PAID) is False
