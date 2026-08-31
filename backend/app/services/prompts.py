"""AI 服务共享层：操作工具定义、系统提示词、响应解析。

所有 OpenAI 兼容模型（DeepSeek、Agnes 等）共用同一套工具定义和提示词。
加新操作工具只需修改此处，无需改动各模型的服务文件。
"""

import json


# ── 操作工具定义（18 个独立工具）──
TOOLS = [
    # ── v1.0.0 保留 ──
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
                    "position": {"type": "string", "enum": ["top_left", "top_right", "bottom_left", "bottom_right", "center"], "description": "位置"},
                    "font_size": {"type": "integer", "description": "字号，默认24。大字48、小字16", "default": 24}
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
                        "enum": ["rotate_90", "rotate_180", "rotate_270", "flip_h", "flip_v"],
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
                    "quality": {"type": "string", "enum": ["low", "medium", "high"], "description": "质量等级。与 target_size_mb 二选一"},
                    "target_size_mb": {"type": "integer", "description": "目标文件大小(MB)，最终体积可能有±15%偏差"}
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
    },
    # ── v1.2.0 新增：多文件操作（5 个）──
    {
        "type": "function",
        "function": {
            "name": "merge_videos",
            "description": "将多个视频文件按顺序合并为一个视频（首尾拼接）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_indices": {
                        "type": "array", "items": {"type": "integer"}, "minItems": 2,
                        "description": "参与合并的文件索引（按上传顺序从0开始），数组顺序即合并顺序"
                    }
                },
                "required": ["file_indices"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "merge_audios",
            "description": "将多个音频文件按顺序拼接为一个音频。仅支持纯音频文件（如 MP3/WAV），不支持视频文件。",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_indices": {
                        "type": "array", "items": {"type": "integer"}, "minItems": 2,
                        "description": "参与拼接的文件索引（仅音频），数组顺序即拼接顺序"
                    },
                    "output_format": {
                        "type": "string",
                        "enum": ["mp3", "m4a", "wav", "aac", "flac", "ogg", "wma"],
                        "description": "目标格式，默认 mp3"
                    }
                },
                "required": ["file_indices"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "replace_audio",
            "description": "用一段音频替换视频的原有音轨（或为无音轨视频添加音轨），自动对齐时长。注意：此操作会用新音轨覆盖视频原音轨。",
            "parameters": {
                "type": "object",
                "properties": {
                    "video_index": {"type": "integer", "description": "视频文件的索引"},
                    "audio_index": {"type": "integer", "description": "音频文件的索引"}
                },
                "required": ["video_index", "audio_index"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "add_image_watermark",
            "description": "在视频上叠加图片水印（如 LOGO）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "video_index": {"type": "integer", "description": "视频文件的索引"},
                    "image_index": {"type": "integer", "description": "图片文件的索引"},
                    "position": {
                        "type": "string",
                        "enum": ["top_left", "top_right", "bottom_left", "bottom_right", "center"],
                        "description": "水印位置"
                    },
                    "scale": {
                        "type": "number",
                        "description": "水印宽度占视频宽度的比例，0.1~0.5，默认 0.2"
                    }
                },
                "required": ["video_index", "image_index", "position"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "mix_audio",
            "description": "将多个音频混合为一路，各轨音量自动均衡。",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_indices": {
                        "type": "array", "items": {"type": "integer"}, "minItems": 2,
                        "description": "参与混音的文件索引"
                    },
                    "output_format": {
                        "type": "string",
                        "enum": ["mp3", "m4a", "wav", "aac", "flac", "ogg", "wma"],
                        "description": "目标格式，默认 mp3"
                    }
                },
                "required": ["file_indices"]
            }
        }
    },
    # ── v1.2.1 新增：配音混音 / 去除原生音轨（2 个）──
    {
        "type": "function",
        "function": {
            "name": "add_audio_track",
            "description": "给视频添加一段音频（配音/背景音）：视频有原音轨时与原声混音（保留原声），无音轨时直接添加，自动对齐视频时长。注意：想完全覆盖原声请用 replace_audio。",
            "parameters": {
                "type": "object",
                "properties": {
                    "video_index": {"type": "integer", "description": "视频文件的索引"},
                    "audio_index": {"type": "integer", "description": "音频文件的索引"}
                },
                "required": ["video_index", "audio_index"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "remove_audio",
            "description": "去除视频的原生音轨（删除声音轨道，输出无声视频），画面保持原画质。",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    # ── v1.2.2 新增：图像增强 / 降噪 / 音高变换 ──
    {
        "type": "function",
        "function": {
            "name": "enhance",
            "description": "对视频做图像增强（皮肤柔化、细节锐化、肤色提亮）。注意：不含瘦脸/大眼等形变。",
            "parameters": {
                "type": "object",
                "properties": {
                    "strength": {
                        "type": "string",
                        "enum": ["subtle", "medium", "strong"],
                        "description": "增强强度，默认 medium"
                    }
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "denoise_audio",
            "description": "去除音频中的底噪/环境噪音（音频文件，或视频的音轨）。注意：只处理声音，不处理画面。",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "denoise_video",
            "description": "去除视频画面中的噪点。注意：只处理画面，不处理声音。",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "pitch_shift",
            "description": "改变音频（或视频音轨）的音高，同时保持时长不变。正数升高、负数降低，范围 -12~+12 半音。注意：仅改变音高，不改变音色。",
            "parameters": {
                "type": "object",
                "properties": {
                    "semitones": {"type": "integer", "description": "半音偏移，-12~+12，升为正、降为负"}
                },
                "required": ["semitones"]
            }
        }
    },
    # ── v1.2.3 新增：字幕烧录 ──
    {
        "type": "function",
        "function": {
            "name": "burn_subtitle",
            "description": "把字幕文件烧录进视频画面（字幕合成进视频，不可去除）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "video_index": {"type": "integer", "description": "视频文件的索引"},
                    "subtitle_index": {"type": "integer", "description": "字幕文件的索引（.srt/.ass）"},
                    "font_size": {"type": "integer", "description": "字号，默认 24"}
                },
                "required": ["video_index", "subtitle_index"]
            }
        }
    }
]

# ── 系统提示词（全模型共用）──
SYSTEM_PROMPT = (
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
    "- reverse：倒放（视频画面和声音同时倒放，音频文件只倒放声音）\n"
    "- merge_videos：合并多个视频，file_indices 顺序即合并顺序\n"
    "- merge_audios：拼接多个音频（仅纯音频文件）\n"
    "- replace_audio：用音频替换视频音轨（会覆盖原音轨；video_index + audio_index）\n"
    "- add_image_watermark：叠加图片水印（video_index + image_index）\n"
    "- mix_audio：多轨混音（仅纯音频文件）\n"
    "- add_audio_track：给视频添加配音/背景音并与原声混音（保留原声；视频无音轨时直接添加；video_index + audio_index）\n"
    "- remove_audio：去除视频原生音轨（输出无声视频）\n"
    "- enhance：视频图像增强（皮肤柔化/锐化/提亮，不含人脸形变）\n"
    "- denoise_audio：去除音频底噪/环境噪音（可作用于音频文件或视频音轨，只处理声音）\n"
    "- denoise_video：去除视频画面噪点（只处理画面）\n"
    "- pitch_shift：音高变换（变调不变速；仅音高，非音色）\n"
    "- burn_subtitle：把字幕烧录进视频（video_index + subtitle_index）\n"
    "\n输入类型约束：\n"
    "- merge_audios / mix_audio 仅接受纯音频文件；若上传的文件包含视频，不要选择这两个工具\n"
    "- add_audio_track / replace_audio 需要 1 个视频 + 1 个音频；若用户要求保留原声加配音请用 add_audio_track，覆盖原声用 replace_audio\n"
    "- burn_subtitle 需要 1 个视频 + 1 个字幕文件（.srt/.ass）"
)

UNSUPPORTED_MESSAGE = "暂不支持此操作，敬请期待后续更新"


def parse_tool_call(data: dict) -> tuple[str, dict]:
    """解析 OpenAI 兼容格式的 tool_call 响应，所有模型共用。

    Args:
        data: API 返回的 JSON 响应

    Returns:
        (tool_name, params) 元组

    Raises:
        ValueError: 无有效 tool_call 时抛出
    """
    if "choices" not in data or len(data["choices"]) == 0:
        raise ValueError("AI 服务返回异常：无有效响应")

    message = data["choices"][0].get("message", {})
    tool_calls = message.get("tool_calls")

    if not tool_calls or len(tool_calls) == 0:
        raise ValueError(UNSUPPORTED_MESSAGE)

    tool_call = tool_calls[0]
    tool_name = tool_call["function"]["name"]
    params = json.loads(tool_call["function"]["arguments"])

    return tool_name, params
