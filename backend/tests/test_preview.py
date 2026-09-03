"""预检澄清测试（v1.3 / 阶段6）。

关注点：
- preview_plan：AI 返回 plan（decision=plan + steps）→ 经 tool_mapping 映射为 operation 列表
- preview_plan：AI 返回 clarify（decision=clarify + questions）→ 结构化 questions
- 无有效 preview_response → 抛 ValueError
- router _resolve_preview_provider 按 user.provider_id 解析与降级
"""

import json
import pytest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace


def _mock_result(tool_calls=None, message=None):
    return SimpleNamespace(tool_calls=tool_calls or [], message=message)


def _tool_call(name, arguments):
    return [{"function": {"name": name, "arguments": json.dumps(arguments)}}]


class TestPreviewPlan:
    async def _run(self, tool_calls=None, message=None):
        from app.services.planner import preview_plan
        mock_cc = AsyncMock(return_value=_mock_result(tool_calls, message))
        with patch("app.services.planner.chat_completions", mock_cc):
            return await preview_plan("agnes", "给视频加个水印")

    @pytest.mark.asyncio
    async def test_plan_maps_to_operation(self):
        """decision=plan：steps 经 tool_mapping 映射为底层 operation"""
        result = await self._run(_tool_call("preview_response", {
            "decision": "plan",
            "steps": [
                {"tool": "overlay", "action": "watermark",
                 "params": {"text": "LOGO", "position": "bottom_right"}},
            ],
        }))
        assert result["type"] == "plan"
        assert result["steps"][0]["operation"] == "add_watermark"
        assert result["steps"][0]["params"]["text"] == "LOGO"

    @pytest.mark.asyncio
    async def test_filenames_forwarded_to_llm(self):
        """v1.3(甲)：预检前已上传 → filenames 写入用户消息，LLM 读到真实文件名，
        避免追问'处理哪个文件/文件格式'等可由文件列表回答的问题。"""
        from app.services.planner import preview_plan
        mock_cc = AsyncMock(return_value=_mock_result(_tool_call("preview_response", {
            "decision": "clarify",
            "questions": [{"key": "k", "question": "q", "input": "text"}],
        })))
        with patch("app.services.planner.chat_completions", mock_cc) as mc:
            await preview_plan("agnes", "把这两个视频拼起来",
                               ["ab12.mp4", "cd34.mp4"], on_usage=None)
        messages = mc.call_args.args[1]
        user_content = messages[1]["content"]
        assert "0: ab12.mp4" in user_content
        assert "1: cd34.mp4" in user_content

    @pytest.mark.asyncio
    async def test_plan_multi_steps(self):
        result = await self._run(_tool_call("preview_response", {
            "decision": "plan",
            "steps": [
                {"tool": "timeline", "action": "speed", "params": {"speed": 2}},
                {"tool": "transform", "action": "rotate", "params": {"direction": 90}},
            ],
        }))
        assert result["type"] == "plan"
        assert [s["operation"] for s in result["steps"]] == ["change_speed", "rotate"]
        assert result["steps"][1]["params"] == {"action": "rotate_90"}

    @pytest.mark.asyncio
    async def test_clarify_questions(self):
        """decision=clarify：返回结构化 questions"""
        result = await self._run(_tool_call("preview_response", {
            "decision": "clarify",
            "questions": [
                {"key": "quality", "question": "压缩到什么画质？",
                 "input": "select", "options": ["高", "中", "低"]},
            ],
        }))
        assert result["type"] == "clarify"
        q = result["questions"][0]
        assert q["key"] == "quality" and q["input"] == "select"
        assert "高" in q["options"]

    @pytest.mark.asyncio
    async def test_no_tool_call_raises(self):
        with pytest.raises(ValueError):
            await self._run(message="暂不支持")

    @pytest.mark.asyncio
    async def test_empty_plan_steps_raises(self):
        with pytest.raises(ValueError):
            await self._run(_tool_call("preview_response", {"decision": "plan", "steps": []}))

    @pytest.mark.asyncio
    async def test_unknown_tool_in_step_raises(self):
        with pytest.raises(ValueError):
            await self._run(_tool_call("preview_response", {
                "decision": "plan",
                "steps": [{"tool": "no_such_tool", "action": "x", "params": {}}],
            }))


class TestPreviewProviderResolution:
    """router 的 provider 解析（复用真实 providers_config）"""

    def _user(self, provider_id):
        return SimpleNamespace(provider_id=provider_id)

    def test_valid_provider(self):
        from app.routers.task import _resolve_preview_provider
        assert _resolve_preview_provider(self._user("agnes")) == "agnes"

    def test_none_falls_to_default(self):
        from app.routers.task import _resolve_preview_provider
        pid = _resolve_preview_provider(self._user(None))
        assert pid is not None

    def test_unknown_falls_back_default(self):
        from app.routers.task import _resolve_preview_provider
        assert _resolve_preview_provider(self._user("bad_provider_zzz")) == "agnes"


# ─── plan_operation 对"AI 偶发只回文字、无 tool_call"的纠正重试（方案①） ───


@pytest.mark.asyncio
async def test_plan_operation_corrective_retry_on_no_tool_call():
    """首次 AI 只回文字（如'合并后倒放'的步骤描述），纠正后应强制 tool_choice=required
    再调一次并成功解析 steps，避免直接判失败（原'重试后正常'的偶发）。"""
    from app.services.planner import plan_operation
    # 第 1 次：无 tool_call，content 是文字步骤（非"暂不支持"）
    # 第 2 次：返回 merge_videos 的 tool_call
    mock_cc = AsyncMock(side_effect=[
        _mock_result(message="先合并视频，再倒放结果"),
        _mock_result(_tool_call("combine", {
            "action": "merge_videos",
            "sources": [{"ref": "up0"}, {"ref": "up1"}],
        })),
    ])
    with patch("app.services.planner.chat_completions", mock_cc) as mc:
        steps = await plan_operation("agnes", "把两个视频拼起来", ["a.mp4", "b.mp4"])

    assert mc.call_count == 2
    # 第 2 次纠正调用必须用 tool_choice=required 强制走工具
    assert mc.await_args.kwargs.get("tool_choice") == "required"
    assert steps and steps[0]["operation"] == "merge_videos"


@pytest.mark.asyncio
async def test_plan_operation_no_correction_when_unsupported():
    """AI 明确表示'暂不支持'时，不应浪费一次纠正调用，直接抛错。"""
    from app.services.planner import plan_operation
    mock_cc = AsyncMock(return_value=_mock_result(message="暂不支持此操作"))
    with patch("app.services.planner.chat_completions", mock_cc) as mc:
        with pytest.raises(ValueError):
            await plan_operation("agnes", "把这些转成 gif", ["a.mp4"])
    assert mc.call_count == 1
