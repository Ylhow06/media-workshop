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
