"""预检澄清的收敛测试：轮次上限与无效澄清终止。

关注点：
- 达到 MAX_CLARIFY_ROUNDS 后直接终止，且**不再调用 LLM**（省成本、结果确定）
- 无效澄清的三条确定性规则：本轮全空、同一键上次也答空、同一键累计追问达上限
- 合法用法不误伤：分轮只答一个参数时不得终止
- 模型 decision=give_up → terminated(give_up)，并透出模型给出的原因与改写建议
- clarify 结果携带 clarify_round / remaining_rounds；终止结果携带中文缺失项
- 终止结果能通过 discriminated union 序列化（路由级契约）

确定性规则全部只依赖请求携带的数据，故测试不需要服务端状态。
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.config import settings

MAX_ROUNDS = settings.MAX_CLARIFY_ROUNDS
MAX_ASKS = settings.MAX_SAME_PARAM_ASKS


def _mock_result(tool_calls=None, message=None):
    return SimpleNamespace(tool_calls=tool_calls or [], message=message)


def _tool_call(args: dict):
    return [{"function": {"name": "preview_response",
                          "arguments": json.dumps(args, ensure_ascii=False)}}]


def _patch_llm(tool_calls=None, message=None):
    """伪造 chat_completions；返回的 mock 可断言「未被调用」"""
    return patch(
        "app.services.planner.chat_completions",
        AsyncMock(return_value=_mock_result(tool_calls, message)),
    )


def _clarify_args(count: int = 1) -> dict:
    return {
        "decision": "clarify",
        "questions": [
            {"key": "required_change_speed_speed", "question": "倍速是多少？", "input": "text"},
        ][:count],
    }


def _plan_args() -> dict:
    return {
        "decision": "plan",
        "steps": [{"tool": "overlay", "action": "watermark",
                   "params": {"text": "LOGO", "position": "bottom_right"}}],
    }


def _entry(key: str, answer) -> dict:
    return {"key": key, "question": "q", "answer": answer}


class TestRoundLimit:
    @pytest.mark.asyncio
    async def test_limit_terminates_without_llm_call(self):
        """已达轮次上限：不再调用 LLM，直接给出终止结论"""
        from app.services.planner import preview_plan
        with _patch_llm(_tool_call(_clarify_args())) as mc:
            result = await preview_plan("agnes", "拼接开倍速", clarify_round=MAX_ROUNDS)
        assert result["type"] == "terminated"
        assert result["reason"] == "clarify_limit"
        assert result["message"]
        mc.assert_not_called()

    @pytest.mark.asyncio
    async def test_last_allowed_round_still_calls_llm(self):
        """上限内的最后一轮仍正常走 LLM（只有越界才终止）"""
        from app.services.planner import preview_plan
        with _patch_llm(_tool_call(_plan_args())) as mc:
            result = await preview_plan("agnes", "加水印", clarify_round=MAX_ROUNDS - 1)
        assert result["type"] == "plan"
        assert mc.call_count == 1

    @pytest.mark.asyncio
    async def test_terminated_reports_missing_labels(self):
        """终止时要点名还缺什么（操作中文名·参数中文名），用户才知道怎么改"""
        from app.services.planner import preview_plan
        history = [_entry("required_add_watermark_text", "")]
        with _patch_llm() as mc:
            result = await preview_plan(
                "agnes", "加水印", clarify_history=history, clarify_round=MAX_ROUNDS)
        assert result["missing"] == ["添加文字水印·水印文字内容"]
        mc.assert_not_called()


class TestInvalidClarifyRules:
    @pytest.mark.asyncio
    async def test_all_answers_empty_terminates(self):
        """R-a：本轮提交的答案全为空 → 无新信息，直接终止且不调用 LLM"""
        from app.services.planner import preview_plan
        last = [_entry("required_change_speed_speed", ""), _entry("free_text_key", "  ")]
        with _patch_llm() as mc:
            result = await preview_plan("agnes", "拼接开倍速", last_answers=last)
        assert result["type"] == "terminated"
        assert result["reason"] == "invalid_answers"
        assert "变速·倍速" in result["message"]
        mc.assert_not_called()

    @pytest.mark.asyncio
    async def test_same_key_empty_twice_terminates(self):
        """R-b：同一键上次答空、本轮仍答空 → 判无效澄清（即使本轮别的问题答了）"""
        from app.services.planner import preview_plan
        history = [_entry("required_add_watermark_text", "")]
        last = [
            _entry("required_change_speed_speed", "2"),      # 本轮确实提供了信息
            _entry("required_add_watermark_text", ""),        # 该键连续两轮为空
        ]
        with _patch_llm() as mc:
            result = await preview_plan(
                "agnes", "拼接并加水印", clarify_history=history, last_answers=last)
        assert result["reason"] == "invalid_answers"
        assert result["missing"] == ["添加文字水印·水印文字内容"]
        mc.assert_not_called()

    @pytest.mark.asyncio
    async def test_same_key_asked_too_many_times_terminates(self):
        """R-c：同一键累计被追问达上限（兜底非连续的重复追问）"""
        from app.services.planner import preview_plan
        history = [
            _entry("required_add_watermark_text", "abc"),
            _entry("required_add_watermark_text", "def"),
        ]
        last = [_entry("required_add_watermark_text", "ghi")]
        with _patch_llm() as mc:
            result = await preview_plan(
                "agnes", "加水印", clarify_history=history, last_answers=last)
        assert result["reason"] == "invalid_answers"
        # 每次都答了东西，因此不能声称「未提供有效信息」
        assert result["missing"] == []
        assert "仍缺少必要信息" not in result["message"]
        mc.assert_not_called()

    @pytest.mark.asyncio
    async def test_partial_answers_not_terminated(self):
        """合法用法：分轮只答一个参数不得被误判为无效澄清"""
        from app.services.planner import preview_plan
        history = [_entry("required_change_speed_speed", "2")]
        last = [_entry("required_add_watermark_text", "LOGO")]
        with _patch_llm(_tool_call(_plan_args())):
            result = await preview_plan(
                "agnes", "拼接并加水印", clarify_history=history, last_answers=last)
        assert result["type"] == "plan"

    @pytest.mark.asyncio
    async def test_answered_key_removed_from_missing(self):
        """已回答过的键不再列为缺失（按历次答案的最后一次判断）"""
        from app.services.planner import preview_plan
        history = [
            _entry("required_add_watermark_text", ""),
            _entry("required_add_watermark_text", "LOGO"),
        ]
        last = [_entry("required_change_speed_speed", "")]      # 只有这项仍缺
        with _patch_llm() as mc:
            result = await preview_plan(
                "agnes", "加水印并变速", clarify_history=history, last_answers=last)
        assert result["missing"] == ["变速·倍速"]
        mc.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_required_key_ignored(self):
        """无法解析成已声明 operation 的键不参与缺失展示，也不得报错"""
        from app.services.planner import preview_plan
        last = [_entry("required_no_such_op_x", "")]
        with _patch_llm():
            result = await preview_plan("agnes", "随便", last_answers=last)
        assert result["type"] == "terminated"
        assert result["missing"] == []

    @pytest.mark.asyncio
    async def test_longest_operation_prefix_wins(self):
        """required_add_image_watermark_* 必须解析成 add_image_watermark 而非 add_watermark"""
        from app.services.planner import preview_plan
        last = [_entry("required_add_image_watermark_position", "")]
        with _patch_llm():
            result = await preview_plan("agnes", "加图片水印", last_answers=last)
        assert result["missing"] == ["叠加图片水印·位置"]

    @pytest.mark.asyncio
    async def test_empty_last_answers_not_terminated(self):
        """首轮请求没有 last_answers：不得被当成「提交了空表单」而终止"""
        from app.services.planner import preview_plan
        with _patch_llm(_tool_call(_clarify_args())):
            result = await preview_plan("agnes", "拼接开倍速")
        assert result["type"] == "clarify"


class TestClarifyRounds:
    @pytest.mark.asyncio
    async def test_round_and_remaining_reported(self):
        """clarify 结果要回报轮次与剩余次数，前端据此展示进度并自我限流"""
        from app.services.planner import preview_plan
        with _patch_llm(_tool_call(_clarify_args())):
            first = await preview_plan("agnes", "拼接开倍速")
        assert first["clarify_round"] == 1
        assert first["remaining_rounds"] == MAX_ROUNDS - 1

        with _patch_llm(_tool_call(_clarify_args())):
            second = await preview_plan("agnes", "拼接开倍速", clarify_round=2)
        assert second["clarify_round"] == 3
        assert second["remaining_rounds"] == MAX_ROUNDS - 3

    @pytest.mark.asyncio
    async def test_remaining_never_negative(self):
        from app.services.planner import preview_plan
        with _patch_llm(_tool_call(_clarify_args())):
            result = await preview_plan("agnes", "拼接开倍速", clarify_round=MAX_ROUNDS - 1)
        assert result["remaining_rounds"] == 0

    @pytest.mark.asyncio
    async def test_missing_required_param_clarify_carries_round(self):
        """模型产出缺必填参数自动转澄清时，同样要带轮次信息"""
        from app.services.planner import preview_plan
        args = {
            "decision": "plan",
            "steps": [{"tool": "overlay", "action": "watermark",
                       "params": {"position": "bottom_right"}}],
        }
        with _patch_llm(_tool_call(args)):
            result = await preview_plan("agnes", "加水印", clarify_round=2)
        assert result["type"] == "clarify"
        assert result["questions"][0]["key"] == "required_add_watermark_text"
        assert result["clarify_round"] == 3
        assert result["remaining_rounds"] == MAX_ROUNDS - 3


class TestGiveUp:
    @pytest.mark.asyncio
    async def test_give_up_maps_to_terminated_with_reason_and_suggestion(self):
        """模型主动放弃 → terminated(give_up)，文案包含模型给出的原因与改写建议"""
        from app.services.planner import preview_plan
        args = {
            "decision": "give_up",
            "reason": "无法确定要保留哪一段",
            "suggestion": "请说明起止时间，例如 00:00:10-00:00:30。",
        }
        with _patch_llm(_tool_call(args)):
            result = await preview_plan("agnes", "剪一下", clarify_round=1)
        assert result["type"] == "terminated"
        assert result["reason"] == "give_up"
        assert "无法确定要保留哪一段" in result["message"]
        assert "请说明起止时间" in result["message"]

    @pytest.mark.asyncio
    async def test_give_up_without_text_falls_back(self):
        """模型没给说明时回退到通用提示，不能出现空文案"""
        from app.services.planner import preview_plan
        with _patch_llm(_tool_call({"decision": "give_up"})):
            result = await preview_plan("agnes", "剪一下")
        assert result["type"] == "terminated"
        assert result["message"].strip()


class TestTerminatedRouteContract:
    """终止结果是 discriminated union 的第三个成员，需能经路由正常序列化并带上生效模型"""

    def test_route_serializes_terminated(self, client, auth_headers):
        res = client.post(
            "/api/tasks/preview",
            json={"description": "拼接开倍速", "clarify_round": MAX_ROUNDS},
            headers=auth_headers,
        )
        assert res.status_code == 200
        body = res.json()
        assert body["type"] == "terminated"
        assert body["reason"] == "clarify_limit"
        assert body["message"]
        assert body["missing"] == []
        assert body["effective_provider_id"] == "agnes"
        assert body["downgraded"] is False
        assert body["credits_spent"] == 0
