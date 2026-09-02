"""通用 tool → 底层 operation 的映射 + 参数过滤（v1.3 / 阶段5）。

背景：AI 可见的 tool 从 23 个细粒度合并为 8 个通用 tool（prompts.TOOLS）。
执行层（ffmpeg_service 的 23 个 builder + operations.yaml）保持不变。
本模块在 planner 拆 plan 时，把 AI 返回的「通用 tool + action + params」解析回
底层 operation 与「按 action 白名单过滤后的 params」。

设计（开发文档 §五）：
- MAPPING[tool][action] = ActionSpec(operation, filter)
  - filter = None        → 无参操作，operation params 为空 dict
  - filter = [keys]      → 从 AI params 中按白名单同名提取
  - filter = callable    → 自定义参数构造（如 transform 的 direction→action 翻译）
- resolve(tool, action, params) -> (operation, operation_params)
- 启动 fail-fast：23 个 operation 每个都能被某个 tool+action 映射到（防漏）
"""

from dataclasses import dataclass
from typing import Callable, Union

# 无参 / 同名白名单 / 自定义 三类参数过滤器
ParamFilter = Union[None, list[str], Callable[[dict], dict]]


@dataclass(frozen=True)
class ActionSpec:
    operation: str
    filter: ParamFilter = None


# ═══════════════════════════ 映射表 ═══════════════════════════════

# transform 的 direction/axis → rotate operation 的 action 值翻译
def _rot(params: dict) -> dict:
    """transform rotate：params.direction(90/180/270) → rotate operation 的 action"""
    direction = params.get("direction")
    if direction not in (90, 180, 270):
        raise ValueError(f"transform.rotate 的 direction 非法: {direction}")
    return {"action": f"rotate_{direction}"}


def _flip(params: dict) -> dict:
    """transform flip：params.axis(h/v) → rotate operation 的 action(flip_h/flip_v)"""
    axis = params.get("axis")
    if not isinstance(axis, str) or axis.lower() not in ("h", "v"):
        raise ValueError(f"transform.flip 的 axis 非法: {axis}")
    return {"action": f"flip_{axis.lower()}"}


MAPPING: dict[str, dict[str, ActionSpec]] = {
    # codec（转码 / 体积）
    "codec": {
        "format":       ActionSpec("convert_format", ["output_format"]),
        "compress":     ActionSpec("compress", ["quality", "target_size_mb"]),
        "extract_audio": ActionSpec("extract_audio", None),
        "resolution":   ActionSpec("adjust_resolution", ["target_resolution"]),
    },
    # timeline（时间轴）
    "timeline": {
        "trim":         ActionSpec("trim", ["start_time", "duration", "end_time"]),
        "speed":        ActionSpec("change_speed", ["speed"]),
        "reverse":      ActionSpec("reverse", None),
    },
    # transform（几何）
    "transform": {
        "rotate":       ActionSpec("rotate", _rot),
        "flip":         ActionSpec("rotate", _flip),
        "crop":         ActionSpec("crop", ["aspect_ratio"]),
    },
    # overlay（叠加合成）
    "overlay": {
        "watermark":       ActionSpec("add_watermark", ["text", "position", "font_size"]),
        "image_watermark": ActionSpec("add_image_watermark",
                                      ["video_index", "image_index", "position", "scale"]),
        "subtitle":        ActionSpec("burn_subtitle",
                                      ["video_index", "subtitle_index", "font_size"]),
    },
    # audio_effect（音频效果）
    "audio_effect": {
        "volume":   ActionSpec("adjust_volume", ["volume"]),
        "pitch":    ActionSpec("pitch_shift", ["semitones"]),
        "denoise":  ActionSpec("denoise_audio", None),
    },
    # video_enhance（画面增强）
    "video_enhance": {
        "enhance":  ActionSpec("enhance", ["strength"]),
        "denoise":  ActionSpec("denoise_video", None),
    },
    # combine（多文件合成）
    "combine": {
        "merge_videos": ActionSpec("merge_videos", ["file_indices"]),
        "merge_audios": ActionSpec("merge_audios", ["file_indices", "output_format"]),
        "mix_audio":    ActionSpec("mix_audio", ["file_indices", "output_format"]),
    },
    # audio_track（音轨操作）
    "audio_track": {
        "replace":  ActionSpec("replace_audio", ["video_index", "audio_index"]),
        "add_track": ActionSpec("add_audio_track", ["video_index", "audio_index"]),
        "remove":   ActionSpec("remove_audio", None),
    },
}


# ═══════════════════════════ 解析 ═══════════════════════════════


def resolve(tool: str, action: str, params: dict) -> tuple[str, dict]:
    """通用 tool + action → (底层 operation, 过滤后的 params)。

    Args:
        tool: 8 个通用 tool 名之一（如 timeline）
        action: 该 tool 的子操作枚举值（如 trim）
        params: AI 填写的通用参数 dict（可能含本 action 用不到的键）

    Returns:
        (operation, operation_params)

    Raises:
        ValueError: tool/action 非法，或 action 所需必填参数缺失
    """
    tool_specs = MAPPING.get(tool)
    if not tool_specs:
        raise ValueError(f"未知的通用 tool: {tool}")
    spec = tool_specs.get(action)
    if spec is None:
        raise ValueError(f"tool[{tool}] 不支持 action: {action}")

    if spec.filter is None:
        return spec.operation, {}
    if isinstance(spec.filter, list):
        # 白名单同名提取；非法/多余键被丢弃（安全边界，强校验不变）
        out = {k: params.get(k) for k in spec.filter if k in params}
        return spec.operation, out
    # 自定义构造（如 transform）
    try:
        return spec.operation, spec.filter(params)
    except Exception as e:
        raise ValueError(f"tool[{tool}].{action} 参数构造失败: {e}") from e


# ═══════════════════════════ 完备性校验 ═══════════════════════════

# 底层 operation 全集（与 operations.yaml / _OPERATION_BUILDERS 一致）
_ALL_OPERATIONS: set[str] = {
    "convert_format", "compress", "extract_audio", "adjust_resolution",
    "trim", "change_speed", "reverse",
    "rotate", "crop",
    "add_watermark", "add_image_watermark", "burn_subtitle",
    "adjust_volume", "pitch_shift", "denoise_audio",
    "enhance", "denoise_video",
    "merge_videos", "merge_audios", "mix_audio",
    "replace_audio", "add_audio_track", "remove_audio",
}


def _collect_mapped_operations() -> set[str]:
    """收集 MAPPING 中实际映射到的全部 operation"""
    ops: set[str] = set()
    for tool_specs in MAPPING.values():
        for spec in tool_specs.values():
            ops.add(spec.operation)
    return ops


def validate_coverage() -> None:
    """fail-fast：每个底层 operation 都必须能被某个 tool+action 映射到（防漏映射）。"""
    mapped = _collect_mapped_operations()
    missing = _ALL_OPERATIONS - mapped
    if missing:
        raise RuntimeError(
            f"tool_mapping 未覆盖以下 operation（漏映射，启动中止）: {sorted(missing)}"
        )


validate_coverage()
