"""plan 操作类型 → 中文名（v1.3.0 C：确认弹窗展示可读步骤）。

把 add_watermark / change_speed 这类内部 operation 名翻译成自然语言
（“添加文字水印”“变速”），不掺入参数与输入来源等细节；未收录的操作原样返回。
"""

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


def operation_name(operation: str) -> str:
    """操作名 → 自然语言中文名；未收录时原样返回。"""
    return _OPERATION_CN.get(operation, operation)


def describe_step(step: dict) -> str:
    """单步描述：仅返回操作类型的中文名。"""
    return operation_name((step or {}).get("operation") or "")


def describe_plan(plan: dict) -> list[str]:
    """按顺序生成整条 plan 的描述列表（供确认弹窗展示）。"""
    steps = plan.get("steps") if isinstance(plan, dict) else plan
    if not isinstance(steps, list):
        return []
    return [describe_step(s) for s in steps]
