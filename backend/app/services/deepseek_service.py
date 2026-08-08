import json
import httpx
from app.config import settings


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
            # 其他状态码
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

# DeepSeek Function Calling 工具定义
# 支持的四种操作类型：格式转换、裁剪、分辨率调整、提取音频
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "execute_media_task",
            "description": "执行音视频处理任务，根据用户描述生成操作参数",
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": [
                            "convert_format",
                            "trim",
                            "adjust_resolution",
                            "extract_audio",
                        ],
                        "description": "操作类型: convert_format(格式转换), trim(裁剪), adjust_resolution(调整分辨率), extract_audio(提取音频)",
                    },
                    "output_format": {
                        "type": "string",
                        "description": "convert_format 时的目标格式，如 mp3/mp4/avi/mov/wav",
                    },
                    "start_time": {
                        "type": "string",
                        "description": "trim 的开始时间，格式如 00:00:05 或 5s",
                    },
                    "duration": {
                        "type": "string",
                        "description": "trim 的持续时长，格式如 00:00:30 或 30s",
                    },
                    "target_resolution": {
                        "type": "string",
                        "description": "adjust_resolution 时的目标分辨率，如 720p/1080p",
                    },
                },
                "required": ["operation"],
            },
        },
    }
]

UNSUPPORTED_OPERATION = "unsupported"

# 不支持操作的友好提示
UNSUPPORTED_MESSAGE = "暂不支持此操作，敬请期待后续更新"


async def get_operation_params(
    api_key: str, description: str, filename: str
) -> tuple[str, dict]:
    """调用 DeepSeek Function Calling，将自然语言描述映射为结构化操作参数。

    Args:
        api_key: DeepSeek API Key（明文）
        description: 用户输入的任务描述
        filename: 原始文件名（用于 AI 理解文件上下文）

    Returns:
        (operation_type, params) 元组，如 ("convert_format", {"output_format": "mp3"})

    Raises:
        httpx.TimeoutException: API 调用超时
        ValueError: API 返回异常或操作类型不支持
    """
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
                    {
                        "role": "system",
                        "content": (
                            "你是一个 FFmpeg 命令生成助手。根据用户的描述，选择合适的操作类型和参数。"
                            "只通过 tool_call 返回结果，不要返回其他文字。"
                            "如果用户描述的操作不在支持的范围内（格式转换、裁剪、调整分辨率、提取音频），"
                            "请将 operation 设为 'unsupported'。"
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"文件名: {filename}\n用户要求: {description}",
                    },
                ],
                "tools": TOOLS,
                "tool_choice": {
                    "type": "function",
                    "function": {"name": "execute_media_task"},
                },
            },
        )
        response.raise_for_status()
        data = response.json()

    # 解析 tool_call 结果
    if "choices" not in data or len(data["choices"]) == 0:
        raise ValueError("AI 服务返回异常：无有效响应")

    message = data["choices"][0].get("message", {})
    tool_calls = message.get("tool_calls")

    if not tool_calls or len(tool_calls) == 0:
        raise ValueError("AI 服务返回异常：未生成处理参数")

    tool_call = tool_calls[0]
    params = json.loads(tool_call["function"]["arguments"])
    operation = params.pop("operation", "")

    if not operation or operation == UNSUPPORTED_OPERATION:
        raise ValueError(UNSUPPORTED_MESSAGE)

    return operation, params
