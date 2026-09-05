"""通用低层 OpenAI 兼容调用服务（v1.3）。

抽象边界（开发文档 §二.2.2）：本模块**只负责低层 /chat/completions 调用**，
按 provider_id 从 provider_config 取 base_url/model_name/api_key，不做任何业务逻辑：
- 不组装业务 user message（文件列表+描述）
- 不解析 tool_calls 为 (operation, params)
- 不处理计费 / 积分 / 降级

上层模块（planner：plan 拆解 / 预检澄清 / 纠错 replan）复用本调用，各自处理业务语义。

对外唯一入口：chat_completions(provider_id, messages, tools=None) -> LLMResult
  LLMResult.tool_calls: 接口返回的原始 tool_calls 列表（可能为空）
  LLMResult.usage:      dict(prompt_tokens, completion_tokens, total_tokens) | None
                        （模型不返回 usage 时置 None，上层按免费处理）
  LLMResult.message:    message.content 文本（无 tool_call 时可能含"暂不支持"之类）
"""

from dataclasses import dataclass, field
import json
import logging
import time

import httpx

from app.services.provider_config import providers_config

logger = logging.getLogger(__name__)

# 单次请求超时（与原 deepseek/agnes service 一致）
_REQUEST_TIMEOUT = 30.0

# 日志文本截断长度（LLM 请求/响应可能较长；需全量时开 DEBUG）
_LOG_TEXT_LIMIT = 1000
_LOG_TOOLCALL_LIMIT = 2000


def _truncate(text: object, limit: int = _LOG_TEXT_LIMIT) -> str:
    """把可序列化对象转为截断后的日志串（便于记录 LLM 请求/响应，防日志过长）。"""
    s = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, default=str)
    return s if len(s) <= limit else s[:limit] + f"...(truncated {len(s) - limit})"


@dataclass
class LLMResult:
    """一次 chat/completions 的低层结果"""

    tool_calls: list = field(default_factory=list)   # 原始 tool_calls
    usage: dict | None = None                        # {prompt_tokens, completion_tokens, total_tokens}
    message: str | None = None                       # content 文本


def _resolve_provider(provider_id: str):
    """按 provider_id 取启用的 ProviderSpec。

    Raises:
        ValueError: provider 不存在或未启用（由上层决定降级默认免费）
    """
    spec = providers_config.get_provider(provider_id)
    if spec is None:
        raise ValueError(f"AI 模型 provider 不存在: {provider_id}")
    if not spec.enabled:
        raise ValueError(f"AI 模型 provider 已停用: {provider_id}")
    if not spec.api_key.strip():
        raise ValueError(f"AI 模型 provider 未配置可用 Key: {provider_id}")
    return spec


async def chat_completions(
    provider_id: str,
    messages: list[dict],
    tools: list[dict] | None = None,
    tool_choice: str = "auto",
    on_usage=None,
) -> LLMResult:
    """调用 OpenAI 兼容 /chat/completions，按 provider_id 路由。

    Args:
        provider_id: 平台内置模型的唯一标识（providers.yaml 的 provider_id）
        messages: OpenAI messages 列表（上层组装 system/user 等）
        tools: OpenAI tools 定义（可选；需 function calling 时传入）
        tool_choice: "auto" | "none" | {"type": "function", ...}
        on_usage: 可选回调 on_usage(usage)；响应含 usage 时触发，供上层计费
            （本层不感知积分/用户，由上层注入 credit_service.deduct）

    Returns:
        LLMResult(tool_calls, usage, message)

    Raises:
        ValueError: provider 不存在 / 未启用 / 无可用 Key
        httpx.TimeoutException / httpx.HTTPStatusError: 接口调用失败（上层重试）
    """
    spec = _resolve_provider(provider_id)
    base_url = spec.base_url.rstrip("/")
    url = f"{base_url}/chat/completions"

    payload: dict = {
        "model": spec.model_name,
        "messages": messages,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice

    start = time.monotonic()
    logger.debug(
        "LLM 请求 provider=%s model=%s tool_choice=%s tools=%s messages=%s",
        spec.provider_id, spec.model_name, tool_choice,
        [t["function"].get("name") for t in tools] if tools else None,
        _truncate(json.dumps(payload.get("messages", []), ensure_ascii=False), 4000),
    )
    async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT) as client:
        try:
            response = await client.post(
                url,
                headers={
                    "Authorization": f"Bearer {spec.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError:
            logger.error(
                "LLM HTTP 错误 status=%s provider=%s model=%s body=%s",
                response.status_code, spec.provider_id, spec.model_name,
                _truncate(response.text or "", 800),
            )
            raise
        except Exception:
            logger.exception("LLM 调用异常 provider=%s model=%s", spec.provider_id, spec.model_name)
            raise
        data = response.json()

    # 透出 tool_calls / usage / message（不在此做业务解析）
    result = LLMResult()
    if "choices" in data and len(data["choices"]) > 0:
        choice = data["choices"][0]
        msg = choice.get("message", {})
        result.tool_calls = msg.get("tool_calls", []) or []
        result.message = msg.get("content")
    result.usage = data.get("usage")  # 无 usage 时置 None（上层按免费处理）
    elapsed_ms = int((time.monotonic() - start) * 1000)
    logger.info(
        "LLM 完成 provider=%s model=%s elapsed_ms=%s usage=%s tool_calls=%s message=%s",
        spec.provider_id, spec.model_name, elapsed_ms,
        json.dumps(result.usage) if result.usage else None,
        _truncate(result.tool_calls, _LOG_TOOLCALL_LIMIT),
        _truncate(result.message or "", 300),
    )
    if on_usage and result.usage:
        try:
            on_usage(result.usage)
        except Exception as e:  # 计费失败不应阻断主流程，但需上抛由上层处理
            logger.warning("on_usage 回调失败: %s", e)
            raise
    return result
