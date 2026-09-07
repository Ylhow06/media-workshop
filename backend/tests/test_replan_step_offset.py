"""replan stepK 命名空间加固测试（v1.3.1 D1）。

问题：replan_operation 内部 `_tool_calls_to_steps` 固定从 allow_step_index=-1 起编号，
导致 replan 出的新步骤若引用「失败前已产出的全局步骤」（step0..done-1）被误判前向引用。

加固：replan 透传 step_offset = 已成功产出数 done，允许引用这些既有产出。

- test_replan_with_offset_can_reference_prior_output：offset=2 时新步骤可引用 step0
- test_replan_without_offset_rejects_prior_ref：offset=0（等价 v1.3.0 旧行为）仍拒绝 step0
"""

import json

import pytest
from unittest.mock import AsyncMock, patch

from app.services.llm_service import LLMResult
from app.services.planner import replan_operation

_DESCRIPTION = "先压缩再替换音轨"
_FILENAMES = ["a.mp4", "b.mp3"]
_REMAINING = [{"operation": "replace_audio", "params": {},
               "sources": [{"role": "video", "ref": "step0"},
                           {"role": "audio", "ref": "up0"}]}]


def _tool_call():
    return {
        "function": {
            "name": "audio_track",
            "arguments": json.dumps({
                "action": "replace",
                "sources": [
                    {"role": "video", "ref": "step0"},   # 引用失败前已产出
                    {"role": "audio", "ref": "up0"},
                ],
            }),
        }
    }


def _patch_cc(monkeypatch):
    cc = AsyncMock(return_value=LLMResult(tool_calls=[_tool_call()]))
    monkeypatch.setattr("app.services.planner.chat_completions", cc)
    return cc


@pytest.mark.asyncio
async def test_replan_with_offset_can_reference_prior_output(monkeypatch):
    _patch_cc(monkeypatch)
    steps = await replan_operation(
        "agnes", _DESCRIPTION, _FILENAMES, _REMAINING,
        0, "replace_audio", "模拟失败", step_offset=2,
    )
    assert len(steps) == 1
    assert steps[0]["operation"] == "replace_audio"
    assert steps[0]["sources"] == [
        {"role": "video", "ref": "step0"},
        {"role": "audio", "ref": "up0"},
    ]


@pytest.mark.asyncio
async def test_replan_without_offset_rejects_prior_ref(monkeypatch):
    """offset=0（v1.3.0 旧行为）时引用 step0 仍被前向引用拦截"""
    _patch_cc(monkeypatch)
    with pytest.raises(ValueError, match="前向"):
        await replan_operation(
            "agnes", _DESCRIPTION, _FILENAMES, _REMAINING,
            0, "replace_audio", "模拟失败", step_offset=0,
        )
