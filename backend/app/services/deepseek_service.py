"""DeepSeek Function Calling 服务封装。

调用 DeepSeek OpenAI 兼容接口，工具定义和响应解析与 Agnes 共用同一套。
"""

import httpx

from app.config import settings
from app.services.prompts import SYSTEM_PROMPT, TOOLS, parse_tool_call


async def verify_api_key(api_key: str) -> tuple[bool, str]:
    """验证 DeepSeek API Key 是否有效。

    Args:
        api_key: DeepSeek API Key（明文）

    Returns:
        (valid, message) 元组
    """
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            response = await client.post(
                f"{settings.DEEPSEEK_BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": "deepseek-chat",
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 1,
                },
            )
            if response.status_code == 200:
                return True, "API Key 验证通过"
            if response.status_code == 401:
                return False, "API Key 无效，请检查后重试"
            if response.status_code == 403:
                return False, "API Key 无权限，请检查账户余额或权限"
            if response.status_code == 429:
                return False, "请求过于频繁，请稍后重试"
            try:
                detail = response.json()
                err_msg = detail.get("error", {}).get("message", f"未知错误({response.status_code})")
            except Exception:
                err_msg = f"验证失败({response.status_code})"
            return False, err_msg
        except httpx.TimeoutException:
            return False, "验证超时，请检查网络后重试"
        except httpx.ConnectError:
            return False, "无法连接 DeepSeek 服务，请检查网络"
        except Exception as e:
            return False, f"验证异常: {str(e)}"


async def get_operation_params(
    api_key: str, description: str, filenames: list[str]
) -> tuple[str, dict]:
    """调用 DeepSeek Function Calling，将自然语言描述映射为结构化操作参数。

    Args:
        api_key: DeepSeek API Key（明文）
        description: 用户输入的任务描述
        filenames: 上传文件的名称列表（按上传顺序），用于 AI 理解文件上下文

    Returns:
        (tool_name, params) 元组，如 ("convert_format", {"output_format": "mp3"})

    Raises:
        httpx.TimeoutException: API 调用超时
        ValueError: API 返回异常或操作类型不支持
    """
    file_list = "\n".join(f"{i}: {name}" for i, name in enumerate(filenames))
    user_content = f"文件列表:\n{file_list}\n\n用户要求: {description}"

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            f"{settings.DEEPSEEK_BASE_URL}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": "deepseek-chat",
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                "tools": TOOLS,
                "tool_choice": "auto",
            },
        )
        response.raise_for_status()
        data = response.json()

    return parse_tool_call(data)
