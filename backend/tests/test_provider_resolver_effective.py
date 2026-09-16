"""生效模型解析与降级上报测试。

关注点：
- `resolve_effective`：生效模型 + downgraded 标记（正常 / 积分不足降级 /
  所选不可用降级 / 无任何可用模型）
- `resolve_for_call` 与 `resolve_effective().spec` 等价（执行层兼容入口）
- `select_denial`：拒绝原因可区分「积分不足」与「模型暂不可用」，`can_select` 与其一致
- 接口层降级上报：`/api/providers` 的 effective、`/api/credits` 的 downgraded、
  `/api/tasks/preview` 的生效模型与本次消耗

解析类判据全部基于假 provider 配置（monkeypatch providers_config），不依赖真实
providers.yaml 的 Key 与余额；上报类判据走 TestClient + 真实 providers_config，
验证的是字段契约而非具体模型值。
"""

import json
import uuid
from types import SimpleNamespace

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
    """假 provider 配置，并把默认 provider_id 对齐到 free 使 downgraded 判定自洽"""
    monkeypatch.setattr(pr, "providers_config", _FakeConfig([FREE, PAID, DOWN], FREE))
    monkeypatch.setattr(pr.settings, "DEFAULT_PROVIDER_ID", "free")


def _user(provider_id=None, credits=100) -> User:
    return User(openid=f"eff_{uuid.uuid4().hex}", provider_id=provider_id, credits=credits)


class TestResolveEffective:
    @pytest.mark.parametrize("provider_id,credits,expected,expected_downgraded", [
        (None, 100, FREE, False),
        ("free", 100, FREE, False),
        ("free", -5, FREE, False),
        ("paid", 100, PAID, False),
        ("paid", 0, FREE, True),
        ("paid", -2, FREE, True),
        ("unknown_zzz", 100, FREE, True),
        ("paid_down", 100, FREE, True),
    ])
    def test_truth_table(self, cfg, provider_id, credits, expected, expected_downgraded):
        """生效模型与降级标记的真值表（含 C2 样本：余额 0 / -2 均降级）"""
        res = pr.resolve_effective(_user(provider_id, credits))
        assert res.spec is expected
        assert res.downgraded is expected_downgraded
        # 执行层兼容入口必须取到同一模型
        assert pr.resolve_for_call(_user(provider_id, credits)) is expected

    def test_no_default_keeps_paid(self, monkeypatch):
        """付费且余额不足但无可用默认模型 → 沿用付费模型（宁负积分，不无模型），不标记降级"""
        monkeypatch.setattr(pr, "providers_config", _FakeConfig([PAID], None))
        res = pr.resolve_effective(_user("paid", 0))
        assert res.spec is PAID
        assert res.downgraded is False

    def test_no_available_model(self, monkeypatch):
        """所选与默认都不可用 → spec=None（调用方转 503），且不标记降级"""
        monkeypatch.setattr(pr, "providers_config", _FakeConfig([DOWN], None))
        res = pr.resolve_effective(_user("paid_down"))
        assert res.spec is None
        assert res.downgraded is False

    def test_none_user_uses_default_without_downgrade(self, cfg):
        """无用户上下文时按默认模型处理，未发生降级"""
        res = pr.resolve_effective(None)
        assert res.spec is FREE
        assert res.downgraded is False


class TestSelectDenial:
    def test_free_always_allowed(self, cfg):
        assert pr.select_denial(_user("x", credits=-5), FREE) is None

    def test_paid_allowed_with_balance(self, cfg):
        assert pr.select_denial(_user("x", credits=100), PAID) is None

    @pytest.mark.parametrize("credits", [0, -2])
    def test_paid_denied_for_insufficient_balance(self, cfg, credits):
        """拒绝原因必须点明「积分不足」，前端据此给出签到引导而非通用失败"""
        reason = pr.select_denial(_user("x", credits=credits), PAID)
        assert reason is not None and "积分不足" in reason

    def test_disabled_denied_as_unavailable(self, cfg):
        reason = pr.select_denial(_user("x"), DOWN)
        assert reason is not None and "积分不足" not in reason

    def test_none_denied_as_unavailable(self, cfg):
        reason = pr.select_denial(_user("x"), None)
        assert reason is not None and "积分不足" not in reason

    @pytest.mark.parametrize("credits", [-5, 0, 1, 100])
    @pytest.mark.parametrize("spec_name", ["FREE", "PAID", "DOWN", "NONE"])
    def test_can_select_matches_denial(self, cfg, credits, spec_name):
        """can_select 是 select_denial 的布尔包装，两者不得漂移"""
        spec = {"FREE": FREE, "PAID": PAID, "DOWN": DOWN, "NONE": None}[spec_name]
        user = _user("x", credits=credits)
        assert pr.can_select(user, spec) is (pr.select_denial(user, spec) is None)


# ─── 接口层降级上报（真实 providers.yaml：agnes 免费默认 / deepseek 付费） ───


def _plan_tool_call() -> list:
    return [{"function": {"name": "preview_response", "arguments": json.dumps({
        "decision": "plan",
        "steps": [{"tool": "overlay", "action": "watermark",
                   "params": {"text": "LOGO", "position": "bottom_right"}}],
    }, ensure_ascii=False)}}]


def _fake_llm(usage: dict | None = None):
    """伪造 chat_completions；给定 usage 时触发 on_usage，用于验证消耗上报链路"""

    async def _call(*args, on_usage=None, **kwargs):
        if on_usage and usage is not None:
            on_usage(usage)
        return SimpleNamespace(tool_calls=_plan_tool_call(), message=None)

    return _call


class TestDowngradeReporting:
    """降级可见化：接口必须回报「本次实际生效的模型」，否则用户以为在用付费模型"""

    def _set_model(self, db_session, user, provider_id, credits):
        user.provider_id = provider_id
        user.credits = credits
        db_session.add(user)
        db_session.commit()
        db_session.refresh(user)
        return user

    def _preview(self, client, auth_headers, usage=None):
        from unittest.mock import patch
        with patch("app.services.planner.chat_completions", _fake_llm(usage)):
            return client.post(
                "/api/tasks/preview",
                json={"description": "给视频加文字水印"},
                headers=auth_headers,
            )

    def test_free_default_not_downgraded(self, client, auth_headers, db_session, test_user):
        """新用户默认免费模型：未发生降级，也不产生消耗"""
        self._set_model(db_session, test_user, "agnes", 0)
        res = self._preview(client, auth_headers)
        assert res.status_code == 200
        body = res.json()
        assert body["type"] == "plan"
        assert body["effective_provider_id"] == "agnes"
        assert body["downgraded"] is False
        assert body["credits_spent"] == 0

    def test_paid_without_credits_reports_downgrade(self, client, auth_headers, db_session, test_user):
        """余额 <= 阈值：实际生效免费模型，且必须显式告知已降级"""
        self._set_model(db_session, test_user, "deepseek", 0)
        body = self._preview(client, auth_headers).json()
        assert body["effective_provider_id"] == "agnes"
        assert body["downgraded"] is True

    def test_paid_affordable_keeps_provider_and_reports_spend(self, client, auth_headers,
                                                             db_session, test_user):
        """余额充足：不降级，并按 usage×倍率回报本次消耗（2000 token × 1.0 / 1000 = 2）"""
        self._set_model(db_session, test_user, "deepseek", 100)
        body = self._preview(client, auth_headers, usage={"total_tokens": 2000}).json()
        assert body["effective_provider_id"] == "deepseek"
        assert body["downgraded"] is False
        assert body["credits_spent"] == 2
        db_session.refresh(test_user)
        assert test_user.credits == 98

    def test_providers_marks_effective_apart_from_selected(self, client, auth_headers,
                                                           db_session, test_user):
        """模型列表需同时给出用户意愿(selected)与实际生效(effective)，两者可不同"""
        self._set_model(db_session, test_user, "deepseek", 0)
        items = {p["provider_id"]: p for p in client.get("/api/providers", headers=auth_headers).json()}
        assert items["deepseek"]["selected"] is True
        assert items["deepseek"]["effective"] is False
        assert items["agnes"]["selected"] is False
        assert items["agnes"]["effective"] is True

    def test_credits_exposes_downgrade(self, client, auth_headers, db_session, test_user):
        """积分接口随余额一并返回降级状态，前端无需额外请求即可渲染提示"""
        self._set_model(db_session, test_user, "deepseek", 0)
        body = client.get("/api/credits", headers=auth_headers).json()
        assert body["downgraded"] is True
        assert body["effective_provider_id"] == "agnes"
        assert body["effective_provider_name"] == "Agnes"

    def test_credits_not_downgraded_when_affordable(self, client, auth_headers,
                                                    db_session, test_user):
        self._set_model(db_session, test_user, "deepseek", 100)
        body = client.get("/api/credits", headers=auth_headers).json()
        assert body["downgraded"] is False
        assert body["effective_provider_id"] == "deepseek"
        assert body["effective_provider_name"] == "DeepSeek"


class TestSwitchProviderDenial:
    """切换接口把拒绝原因直接作为 detail 返回，前端可原样提示"""

    def test_switch_paid_without_credits_returns_reason(self, client, auth_headers,
                                                        db_session, test_user):
        test_user.credits = 0
        db_session.add(test_user)
        db_session.commit()
        res = client.post("/api/user/provider", json={"provider_id": "deepseek"},
                          headers=auth_headers)
        assert res.status_code == 503
        assert "积分不足" in res.json()["detail"]
        db_session.refresh(test_user)
        assert test_user.provider_id != "deepseek"

    def test_switch_free_always_allowed(self, client, auth_headers, db_session, test_user):
        test_user.credits = -5
        db_session.add(test_user)
        db_session.commit()
        res = client.post("/api/user/provider", json={"provider_id": "agnes"},
                          headers=auth_headers)
        assert res.status_code == 200
        assert res.json()["is_free"] is True

    def test_switch_unknown_provider_404(self, client, auth_headers):
        res = client.post("/api/user/provider", json={"provider_id": "no_such_zzz"},
                          headers=auth_headers)
        assert res.status_code == 404
