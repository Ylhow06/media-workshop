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

# DeepSeek Function Calling 工具定义（v1.1.0：10 个独立工具）
TOOLS = [
    # ── v1.0.0 保留（从合体工具拆出） ──
    {
        "type": "function",
        "function": {
            "name": "convert_format",
            "description": "将音视频文件转换为指定格式。",
            "parameters": {
                "type": "object",
                "properties": {
                    "output_format": {
                        "type": "string",
                        "enum": ["mp3", "mp4", "avi", "mov", "wav", "aac", "flac", "mkv", "ogg"],
                        "description": "目标格式"
                    }
                },
                "required": ["output_format"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "trim",
            "description": "裁剪视频片段。截取开头用 duration，截取末尾用 end_time，截取中间段用 start_time+duration。",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_time": {"type": "string", "description": "开始时间，如 00:00:05 或 5s。用于跳过开头"},
                    "duration":   {"type": "string", "description": "持续时长，如 00:00:30 或 30s。从开头或 start_time 处截取"},
                    "end_time":    {"type": "string", "description": "从末尾截取的时长，如 5s 表示保留最后 5 秒。用户要求'后N秒'时使用此参数"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "adjust_resolution",
            "description": "调整视频分辨率（画面尺寸）。如果要减小文件体积请用 compress。",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_resolution": {
                        "type": "string",
                        "enum": ["480p", "720p", "1080p", "4k"],
                        "description": "目标分辨率"
                    }
                },
                "required": ["target_resolution"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "extract_audio",
            "description": "从视频文件中提取音频。",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    # ── v1.1.0 新增 ──
    {
        "type": "function",
        "function": {
            "name": "add_watermark",
            "description": "在视频上添加文字水印。",
            "parameters": {
                "type": "object",
                "properties": {
                    "text":     {"type": "string", "description": "水印文字内容"},
                    "position": {"type": "string", "enum": ["top_left","top_right","bottom_left","bottom_right","center"], "description": "位置"},
                    "font_size":{"type": "integer", "description": "字号，默认24。大字48、小字16", "default": 24}
                },
                "required": ["text", "position"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "change_speed",
            "description": "调整播放速度。0.5=慢放一半，2.0=快进一倍。",
            "parameters": {
                "type": "object",
                "properties": {"speed": {"type": "number", "description": "倍速 0.25~4.0"}},
                "required": ["speed"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "rotate",
            "description": "旋转或翻转画面。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["rotate_90","rotate_180","rotate_270","flip_h","flip_v"],
                        "description": "rotate_90=顺时针90°, flip_h=水平镜像"
                    }
                },
                "required": ["action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "adjust_volume",
            "description": "调整音量。0=静音, 0.5=减半, 2.0=翻倍。",
            "parameters": {
                "type": "object",
                "properties": {"volume": {"type": "number", "description": "倍数 0~5.0"}},
                "required": ["volume"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "compress",
            "description": "压缩视频体积。与 adjust_resolution 不同：compress 目标是小体积。",
            "parameters": {
                "type": "object",
                "properties": {
                    "quality":       {"type": "string", "enum": ["low","medium","high"], "description": "质量等级。与 target_size_mb 二选一"},
                    "target_size_mb":{"type": "integer", "description": "目标文件大小(MB)，最终体积可能有±15%偏差"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "crop",
            "description": "居中裁剪到指定宽高比。",
            "parameters": {
                "type": "object",
                "properties": {"aspect_ratio": {"type": "string", "description": "宽高比，如 16:9、4:3、1:1"}},
                "required": ["aspect_ratio"]
            }
        }
    },
    # ── v1.1.1 新增 ──
    {
        "type": "function",
        "function": {
            "name": "reverse",
            "description": "将视频或音频倒放。视频：画面与声音同时倒放；音频：仅倒放声音。",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    }
]

# 不支持操作的友好提示
UNSUPPORTED_MESSAGE = "暂不支持此操作，敬请期待后续更新"


async def get_operation_params(
    api_key: str, description: str, filename: str
) -> tuple[str, dict]:
    """调用 DeepSeek Function Calling，将自然语言描述映射为结构化操作参数。

    v1.1.0 变化：tool_choice 改为 "auto"，10 个独立工具由 AI 自动选择。

    Args:
        api_key: DeepSeek API Key（明文）
        description: 用户输入的任务描述
        filename: 原始文件名（用于 AI 理解文件上下文）

    Returns:
        (tool_name, params) 元组，如 ("convert_format", {"output_format": "mp3"})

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
                            "你是一个 FFmpeg 命令生成助手。"
                            "从可用函数中选择最匹配的一个。"
                            "如果无法匹配任何函数，回复'暂不支持此操作'。"
                            "\n\n函数职责边界：\n"
                            "- adjust_resolution：仅改变分辨率，不关心文件大小\n"
                            "- compress：目标就是减小文件体积\n"
                            "- crop：改变画面宽高比\n"
                            "- adjust_volume：改变音量\n"
                            "- rotate：旋转或翻转\n"
                            "- change_speed：改变播放速度\n"
                            "- add_watermark：叠加文字\n"
                            "- reverse：倒放（视频画面和声音同时倒放，音频文件只倒放声音）"
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"文件名: {filename}\n用户要求: {description}",
                    },
                ],
                "tools": TOOLS,
                "tool_choice": "auto",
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
        raise ValueError(UNSUPPORTED_MESSAGE)

    # v1.1.0：直接取 function name 作为 tool name，不再从 params 中 pop operation
    tool_call = tool_calls[0]
    tool_name = tool_call["function"]["name"]
    params = json.loads(tool_call["function"]["arguments"])

    return tool_name, params
