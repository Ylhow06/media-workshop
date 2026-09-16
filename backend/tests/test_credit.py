"""积分服务测试（v1.3 / 阶段7）。

关注点：
- 签到发放积分 + 写流水；同日重复签到被拒
- 免费 provider 调用不扣分；付费 provider 按 usage×倍率 精确扣
- estimate_consume 换算正确（不足基准不扣）
- is_paid_and_insufficient 降级判断
- 流水记录
"""

import uuid
import pytest

from app.models.user import User
from app.models.credit_transaction import CreditTransaction
from app.services import credit_service, provider_resolver
from app.services.provider_config import ProviderSpec

FREE_SPEC = ProviderSpec(
    name="free", provider_id="free_test",
    base_url="https://x/v1", api_key="sk-x", model_name="m",
    credit_multiplier=0.0, is_free=True, is_default=False, enabled=True,
)
PAID_SPEC = ProviderSpec(
    name="paid", provider_id="paid_test",
    base_url="https://x/v1", api_key="sk-x", model_name="m",
    credit_multiplier=1.0, is_free=False, is_default=False, enabled=True,
)


def _user(db_session, credits=0):
    u = User(openid=f"credit_{uuid.uuid4().hex}", nickname="c", credits=credits)
    db_session.add(u)
    db_session.commit()
    db_session.refresh(u)
    return u


class TestCheckin:
    def test_checkin_adds_credits_and_transaction(self, db_session):
        u = _user(db_session, credits=0)
        gained, balance = credit_service.daily_checkin(db_session, u)
        assert gained == 10
        assert balance == 10
        tx = db_session.query(CreditTransaction).filter_by(user_id=u.id).all()
        assert len(tx) == 1 and tx[0].reason == "checkin" and tx[0].amount == 10

    def test_checkin_duplicate_raises(self, db_session):
        u = _user(db_session, credits=0)
        credit_service.daily_checkin(db_session, u)
        with pytest.raises(ValueError, match="已签到"):
            credit_service.daily_checkin(db_session, u)

    def test_has_checked_today(self, db_session):
        u = _user(db_session)
        assert credit_service.has_checked_today(db_session, u.id) is False
        credit_service.daily_checkin(db_session, u)
        assert credit_service.has_checked_today(db_session, u.id) is True


class TestDeduct:
    def test_free_provider_no_deduct(self, db_session):
        u = _user(db_session, credits=5)
        cost = credit_service.deduct_usage(
            db_session, u.id, FREE_SPEC, {"total_tokens": 5000}
        )
        assert cost == 0
        db_session.refresh(u)
        assert u.credits == 5

    def test_paid_deduct_by_usage(self, db_session):
        u = _user(db_session, credits=100)
        # 2000 token × 1.0 / 1000 = 2 分
        cost = credit_service.deduct_usage(
            db_session, u.id, PAID_SPEC, {"total_tokens": 2000}
        )
        assert cost == 2
        db_session.refresh(u)
        assert u.credits == 98
        tx = db_session.query(CreditTransaction).filter_by(
            user_id=u.id, reason="consume").first()
        assert tx is not None and tx.amount == -2

    def test_no_usage_no_deduct(self, db_session):
        u = _user(db_session, credits=100)
        cost = credit_service.deduct_usage(db_session, u.id, PAID_SPEC, None)
        assert cost == 0
        db_session.refresh(u)
        assert u.credits == 100

    def test_paid_below_min_unit_not_deduct(self, db_session):
        """不足 1000 token（=0 分）不扣"""
        u = _user(db_session, credits=100)
        cost = credit_service.deduct_usage(
            db_session, u.id, PAID_SPEC, {"total_tokens": 500}
        )
        assert cost == 0

    def test_balance_can_go_negative(self, db_session):
        u = _user(db_session, credits=1)
        cost = credit_service.deduct_usage(
            db_session, u.id, PAID_SPEC, {"total_tokens": 3000}
        )
        assert cost == 3
        db_session.refresh(u)
        assert u.credits == -2


class TestEstimate:
    def test_estimate_free_zero(self):
        assert credit_service.estimate_consume(FREE_SPEC, {"total_tokens": 9999}) == 0

    def test_estimate_paid(self):
        assert credit_service.estimate_consume(
            PAID_SPEC, {"total_tokens": 2500}) == 2

    def test_estimate_below_unit_zero(self):
        assert credit_service.estimate_consume(PAID_SPEC, {"total_tokens": 900}) == 0


class TestDowngradeJudge:
    def test_free_never_insufficient(self):
        u = User(openid="x", credits=-5)
        assert provider_resolver.is_paid_and_insufficient(u, FREE_SPEC) is False

    def test_paid_insufficient_when_low(self):
        u = User(openid="x", credits=0)
        assert provider_resolver.is_paid_and_insufficient(u, PAID_SPEC) is True

    def test_paid_sufficient(self):
        u = User(openid="x", credits=100)
        assert provider_resolver.is_paid_and_insufficient(u, PAID_SPEC) is False


class TestUsageMeter:
    """计费回调要能被当作 on_usage 使用，同时可读累计扣减量（终止时回报消耗）"""

    def test_hook_returns_meter_accumulating_across_calls(self, db_session):
        u = _user(db_session, credits=100)
        meter = credit_service.make_usage_hook(db_session, u.id, PAID_SPEC)
        assert isinstance(meter, credit_service.UsageMeter)

        meter({"total_tokens": 2000})      # 2 分
        meter({"total_tokens": 3000})      # 3 分
        assert meter.spent == 5
        db_session.refresh(u)
        assert u.credits == 95

    def test_free_provider_never_spends(self, db_session):
        u = _user(db_session, credits=5)
        meter = credit_service.make_usage_hook(db_session, u.id, FREE_SPEC)
        meter({"total_tokens": 9999})
        assert meter.spent == 0
        db_session.refresh(u)
        assert u.credits == 5

    def test_usage_without_tokens_not_spend(self, db_session):
        u = _user(db_session, credits=5)
        meter = credit_service.make_usage_hook(db_session, u.id, PAID_SPEC)
        meter({})
        assert meter.spent == 0

    def test_billing_failure_does_not_raise_and_not_accumulate(self, db_session, monkeypatch):
        """计费异常不得阻断主流程，也不得把未发生的扣减计入累计量"""
        u = _user(db_session, credits=100)
        meter = credit_service.make_usage_hook(db_session, u.id, PAID_SPEC)

        def _boom(*args, **kwargs):
            raise RuntimeError("db down")

        monkeypatch.setattr(credit_service, "deduct_usage", _boom)
        meter({"total_tokens": 2000})
        assert meter.spent == 0
        db_session.refresh(u)
        assert u.credits == 100
