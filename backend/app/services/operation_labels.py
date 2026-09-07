"""operation / 参数 → 中文展示名（v1.3.1 S6 收口）。

合并 v1.3.0 散落两处的三份表：
- `step_describe._OPERATION_CN`（确认弹窗中文步骤展示，23 全量）
- `planner._OPERATION_LABELS` / `_PARAM_LABELS` / `_PARAM_OPTIONS`（缺参澄清问题文案）

S6 合并取舍：澄清问题文案统一取本表名称——个别 operation 措辞取确认弹窗已上线的版本
（如 convert_format 用「转格式」而非旧澄清文案的「转码/转格式」；语义不变，仅文案统一）。

启动期 fail-fast：`operation_name` 必须覆盖 `ops_config.operations` 全集
（新增 operation 忘加中文名 → 启动中止，仿 tool_mapping.validate_coverage）。
"""

from app.services.operation_config import ops_config

# ═══════════════════════ operation 中文名（23 全量） ═══════════════════════

_OPERATION_CN: dict[str, str] = {
    "convert_format": "转格式",
    "compress": "压缩体积",
    "extract_audio": "提取音频",
    "adjust_resolution": "调整分辨率",
    "trim": "裁剪",
    "change_speed": "变速",
    "reverse": "倒放",
    "rotate": "旋转翻转",
    "crop": "画面裁切",
    "add_watermark": "添加文字水印",
    "add_image_watermark": "叠加图片水印",
    "burn_subtitle": "烧录字幕",
    "adjust_volume": "音量调节",
    "pitch_shift": "音高变调",
    "denoise_audio": "音频降噪",
    "enhance": "画面增强",
    "denoise_video": "画面降噪",
    "merge_videos": "合并视频",
    "merge_audios": "拼接音频",
    "mix_audio": "多轨混音",
    "replace_audio": "替换音轨",
    "add_audio_track": "添加音轨并混音",
    "remove_audio": "去除原音轨",
}

# 启动 fail-fast：operations.yaml 每个 operation 都必须有中文名（防漏）
_missing_labels = set(ops_config.operations) - set(_OPERATION_CN)
if _missing_labels:
    raise RuntimeError(
        f"operation_labels 未覆盖以下 operation 的中文名（漏翻译，启动中止）: "
        f"{sorted(_missing_labels)}"
    )


# ═══════════════════════ 参数中文名与澄清输入形态 ═══════════════════════

_PARAM_CN: dict[str, str] = {
    "output_format": "目标格式", "target_resolution": "目标分辨率",
    "text": "水印文字内容", "speed": "倍速", "volume": "音量倍率",
    "semitones": "变调半音数", "aspect_ratio": "目标宽高比",
    "quality": "压缩质量", "target_size_mb": "目标大小(MB)",
    "start_time": "开始时间", "duration": "持续时长", "end_time": "保留末尾时长",
    "position": "位置", "font_size": "文字大小", "scale": "图片缩放",
    "strength": "增强强度",
}

# 澄清表单输入形态（input=select 时给 options）；未收录参数默认 text 自由输入
_PARAM_INPUT: dict[str, dict] = {
    "output_format": {
        "input": "select",
        "options": ["mp3", "mp4", "avi", "mov", "wav", "aac", "flac", "mkv", "ogg"],
    },
    "target_resolution": {"input": "select", "options": ["480p", "720p", "1080p", "4k"]},
    "quality": {"input": "select", "options": ["low", "medium", "high"]},
}


def operation_name(operation: str) -> str:
    """操作名 → 自然语言中文名；未收录时原样返回。"""
    return _OPERATION_CN.get(operation, operation)


def param_label(key: str) -> str:
    """参数键 → 中文名（缺参澄清问题用）；未收录时原样返回。"""
    return _PARAM_CN.get(key, key)


def param_input_meta(key: str) -> dict:
    """参数键 → 澄清表单输入形态 {"input": "text"|"select", "options": [...]}。"""
    return _PARAM_INPUT.get(key, {"input": "text", "options": None})


def describe_step(step: dict) -> str:
    """单步描述：仅返回操作类型的中文名。"""
    return operation_name((step or {}).get("operation") or "")


def describe_plan(plan: dict) -> list[str]:
    """按顺序生成整条 plan 的描述列表（供确认弹窗展示）。"""
    steps = plan.get("steps") if isinstance(plan, dict) else plan
    if not isinstance(steps, list):
        return []
    return [describe_step(s) for s in steps]
