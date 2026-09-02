"""管线规划模块（v1.3）：plan 拆解、纠错 replan。

复用 llm_service（低层 OpenAI 兼容调用）。planner 负责业务语义：
- 组装 user message（文件列表 + 用户描述）
- 用现有 23 个 operation tool（prompts.TOOLS）让 AI 一次返回多个 tool_calls
  （数组顺序即执行顺序）→ 映射为有序 steps [{operation, params}]
- 无 tool_call（AI 表示暂不支持等）→ 抛 ValueError(UNSUPPORTED_MESSAGE)

stage3 阶段先用 23 个 operation tool 拆 plan（返回底层 operation）；
Tool 层重构（stage5，23→8 通用 + tool_mapping）再改 prompts.TOOLS 与映射，
planner 的执行语义不变（plan 仍存底层 operation）。
"""

import json
import logging

from app.services.llm_service import chat_completions
from app.services.prompts import SYSTEM_PROMPT, TOOLS, UNSUPPORTED_MESSAGE
from app.services.tool_mapping import resolve as resolve_tool

logger = logging.getLogger(__name__)


def _build_user_message(description: str, filenames: list[str]) -> str:
    """组装 user message（带序号文件名列表 + 用户要求），与旧 deepseek/agnes 一致"""
    file_list = "\n".join(f"{i}: {name}" for i, name in enumerate(filenames))
    return f"文件列表:\n{file_list}\n\n用户要求: {description}"


def _tool_calls_to_steps(tool_calls: list) -> list[dict]:
    """把接口返回的原始 tool_calls（通用 tool + action）映射为有序底层 operation steps。

    Returns:
        [{"operation": <底层 operation 名>, "params": {...}}, ...]

    Raises:
        ValueError: 通用 tool/action 无法映射到底层 operation 时
    """
    steps: list[dict] = []
    for tc in tool_calls or []:
        fn = (tc or {}).get("function", {}) or {}
        tool_name = fn.get("name")
        if not tool_name:
            continue
        args = fn.get("arguments") or "{}"
        try:
            params = json.loads(args)
        except (json.JSONDecodeError, TypeError):
            params = {}
        if not isinstance(params, dict):
            params = {}
        action = params.pop("action", None)
        if action is None:
            raise ValueError(f"通用 tool[{tool_name}] 缺少 action 子操作")
        operation, op_params = resolve_tool(tool_name, action, params)
        steps.append({"operation": operation, "params": op_params})
    return steps


async def plan_operation(
    provider_id: str,
    description: str,
    filenames: list[str],
) -> list[dict]:
    """AI 把用户描述拆解为有序 steps（底层 operation）。

    Args:
        provider_id: 平台内置模型 provider_id
        description: 用户任务描述
        filenames: 上传文件名称列表（按上传顺序）

    Returns:
        [{"operation": ..., "params": {...}}, ...]，顺序即执行顺序

    Raises:
        ValueError: AI 未返回有效 tool_call（暂不支持/异常）
        httpx 相关异常: 由调用方重试
    """
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _build_user_message(description, filenames)},
    ]
    result = await chat_completions(provider_id, messages, tools=TOOLS, tool_choice="auto")

    if not result.tool_calls:
        # 无 tool_call：AI 用 content 表达"暂不支持"或返回异常
        text = (result.message or "").strip()
        raise ValueError(text or UNSUPPORTED_MESSAGE)

    steps = _tool_calls_to_steps(result.tool_calls)
    if not steps:
        raise ValueError(UNSUPPORTED_MESSAGE)
    logger.info("planner 拆出 %d 步 plan", len(steps))
    return steps


async def replan_operation(
    provider_id: str,
    description: str,
    filenames: list[str],
    remaining: list[dict],
    failed_step_index: int,
    failed_operation: str,
    error: str,
) -> list[dict]:
    """纠错 replan：把失败信息回传 AI，重出从失败步起的剩余 steps。

    Args:
        provider_id: 模型 provider_id
        description: 原始用户描述
        filenames: 上传文件名称列表
        remaining: 失败时尚未执行/需重试的步骤（含失败步）
        failed_step_index: 失败步骤在 remaining 中的下标（0 起）
        failed_operation: 失败的操作名
        error: 失败原因

    Returns:
        新的剩余 steps（AI 重规划），由调用方从失败步重跑
    """
    remaining_preview = json.dumps(
        {"steps": remaining[failed_step_index:]}, ensure_ascii=False
    )
    instruction = (
        f"{_build_user_message(description, filenames)}\n\n"
        f"前面已规划了若干步骤，其中第 {failed_step_index + 1} 步操作 "
        f"{failed_operation} 执行失败：{error}。\n"
        f"请重新输出从该失败步起（含失败步本身，可修正参数或改用更稳妥的操作）"
        f"需要继续执行的步骤。已完成、无需重做的步骤不要再次输出。\n"
        f"原始剩余步骤参考：{remaining_preview}"
    )
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": instruction},
    ]
    result = await chat_completions(provider_id, messages, tools=TOOLS, tool_choice="auto")

    if not result.tool_calls:
        text = (result.message or "").strip()
        raise ValueError(text or UNSUPPORTED_MESSAGE)

    steps = _tool_calls_to_steps(result.tool_calls)
    if not steps:
        raise ValueError(UNSUPPORTED_MESSAGE)
    logger.info("planner replan 产出 %d 步剩余 steps", len(steps))
    return steps
