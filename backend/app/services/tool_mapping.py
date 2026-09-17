"""通用 tool → 底层 operation 的映射 + 参数过滤。

AI 可见的 tool 从 23 个细粒度合并为 8 个通用 tool（prompts.TOOLS）。
本模块在 planner 拆 plan 时，把 AI 返回的「通用 tool + action + params」解析回
底层 operation 与「按 action 白名单过滤后的 params」；sources 的规范化/校验
统一委托 source_resolver（错误以 SourceError 子类抛出）。

MAPPING[tool][action] = ActionSpec(operation, filter, src)
- filter = None        → 无参操作，operation params 为空 dict
- filter = [keys]      → 从 AI params 中按白名单同名提取
- filter = callable    → 自定义参数构造（如 transform.direction → action 翻译）
- src = None           → 单文件操作，AI 可省略 sources（默认引用 up0）
- src = [role, ...]    → 固定多角色输入（顺序即 input_paths 顺序）
- src = {"min":N,"kind":K} → 同类多文件输入，AI 必须给 sources

启动 fail-fast：23 个 operation 每个都能被某个 tool+action 映射到（防漏）。
"""

from dataclasses import dataclass
from typing import Callable, Union

from app.services import param_spec as _param_spec
from app.services.param_spec import normalize as normalize_params
from app.services.source_resolver import normalize_sources

# 无参 / 同名白名单 / 自定义 三类参数过滤器
ParamFilter = Union[None, list[str], Callable[[dict], dict]]

# sources 描述：
#   None                  → 单文件操作（默认 [{"role":"main","ref":"up0"}]）
#   list[str]             → 固定多角色，顺序即 input_paths 顺序
#   dict{"min":N,"kind":K} → 同类多文件（至少 N 个），kind 供校验
SourceSpec = Union[None, list[str], dict]


@dataclass(frozen=True)
class ActionSpec:
    operation: str
    filter: ParamFilter = None
    src: SourceSpec = None


# ═══════════════════════════ 映射表 ═══════════════════════════════

# transform 的 direction/axis → rotate operation 的 action 值翻译
def _rot(params: dict) -> dict:
    """transform rotate：params.direction(90/180/270) → rotate operation 的 action

    方向可能是数值，也可能是澄清选项/用户作答带来的数字字符串（PREVIEW_TOOL 的
    options 为 array<string>，模型常原样透传 "270"），此处统一归一为 int 再校验，
    避免同一语义因类型差异被判非法。
    """
    direction = params.get("direction")
    if isinstance(direction, str):
        stripped = direction.strip()
        if stripped.isdigit():
            direction = int(stripped)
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
        "format":        ActionSpec("convert_format", ["output_format"]),
        "compress":      ActionSpec("compress", ["quality", "target_size_mb"]),
        "extract_audio": ActionSpec("extract_audio"),
        "resolution":    ActionSpec("adjust_resolution", ["target_resolution"]),
    },
    # timeline（时间轴）
    "timeline": {
        "trim":    ActionSpec("trim", ["start_time", "duration", "end_time"]),
        "speed":   ActionSpec("change_speed", ["speed"]),
        "reverse": ActionSpec("reverse"),
    },
    # transform（几何）
    "transform": {
        "rotate": ActionSpec("rotate", _rot),
        "flip":   ActionSpec("rotate", _flip),
        "crop":   ActionSpec("crop", ["aspect_ratio"]),
    },
    # overlay（叠加合成）
    "overlay": {
        # 文字水印：单文件（视频）
        "watermark": ActionSpec("add_watermark", ["text", "position", "font_size"]),
        # 图片水印：1 视频 + 1 图片（固定位置角色）
        "image_watermark": ActionSpec("add_image_watermark",
                                      ["position", "scale"],
                                      src=["video", "image"]),
        # 字幕烧录：1 视频 + 1 字幕
        "subtitle": ActionSpec("burn_subtitle",
                               ["font_size"],
                               src=["video", "subtitle"]),
    },
    # audio_effect（音频效果）
    "audio_effect": {
        "volume":  ActionSpec("adjust_volume", ["volume"]),
        "pitch":   ActionSpec("pitch_shift", ["semitones"]),
        "denoise": ActionSpec("denoise_audio"),
    },
    # video_enhance（画面增强）
    "video_enhance": {
        "enhance":  ActionSpec("enhance", ["strength"]),
        "denoise":  ActionSpec("denoise_video"),
    },
    # combine（多文件合成）
    "combine": {
        "merge_videos": ActionSpec("merge_videos", None,
                                   src={"min": 2, "kind": "video"}),
        "merge_audios": ActionSpec("merge_audios", ["output_format"],
                                   src={"min": 2, "kind": "audio"}),
        "mix_audio":    ActionSpec("mix_audio", ["output_format"],
                                   src={"min": 2, "kind": "audio"}),
    },
    # audio_track（音轨操作）
    "audio_track": {
        "replace":   ActionSpec("replace_audio", None, src=["video", "audio"]),
        "add_track": ActionSpec("add_audio_track", None, src=["video", "audio"]),
        "remove":    ActionSpec("remove_audio"),
    },
}


# ═══════════════════════════ 解析 ═══════════════════════════


def resolve(
    tool: str,
    action: str,
    params: dict,
    source_ctx: dict | None = None,
    allow_step_index: int = -1,
) -> tuple[str, dict, list[dict]]:
    """通用 tool + action → (底层 operation, 过滤后 params, 规范化 sources)。

    Args:
        tool: 8 个通用 tool 名之一（如 timeline）
        action: 该 tool 的子操作枚举值（如 trim）
        params: AI 填写的通用参数 dict（file_indices/video_index/... 等键一律忽略，
            位置语义由 sources 表达）
        source_ctx: {"upload_count": int}，上传文件总数；None 表示上传数未知
            （仅做语法与 role 校验，供 preview 等无文件上下文场景）
        allow_step_index: 当前可引用的最大前序步（默认 -1 表示不可引前序输出）
    Returns:
        (operation, operation_params, sources)

    Raises:
        ValueError / SourceError: tool/action 非法，或 action 所需必填参数缺失 / sources 非法
    """
    upload_count = (source_ctx or {}).get("upload_count")
    tool_specs = MAPPING.get(tool)
    if not tool_specs:
        raise ValueError(f"未知的通用 tool: {tool}")
    spec = tool_specs.get(action)
    if spec is None:
        raise ValueError(f"tool[{tool}] 不支持 action: {action}")

    # 从 params 中抽出 AI 填的 sources（若无则按 src_spec 默认/要求补全）
    raw_sources = params.get("sources")

    # 构造 operation params（不含 sources、不含旧索引键）
    if spec.filter is None:
        op_params: dict = {}
    elif isinstance(spec.filter, list):
        op_params = {k: params.get(k) for k in spec.filter if k in params}
    else:
        try:
            op_params = spec.filter(params)
        except Exception as e:
            raise ValueError(f"tool[{tool}].{action} 参数构造失败: {e}") from e

    sources = normalize_sources(raw_sources, spec.src, upload_count, allow_step_index)
    # 对已声明 schema 的操作做参数归一化（enum 别名/缺省/自造键丢弃）
    op_params = normalize_params(spec.operation, op_params)
    return spec.operation, op_params, sources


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

# 参数契约交叉校验（tool_mapping / param_spec 均已加载后才执行）
_param_spec.validate_param_contract()
