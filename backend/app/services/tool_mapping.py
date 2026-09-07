"""通用 tool → 底层 operation 的映射 + 参数过滤（v1.3 / 阶段5；v1.3.0 sources 重构）。

背景：AI 可见的 tool 从 23 个细粒度合并为 8 个通用 tool（prompts.TOOLS）。
执行层（ffmpeg_service 的 23 个 builder + operations.yaml）保持不变。
本模块在 planner 拆 plan 时，把 AI 返回的「通用 tool + action + params」解析回
底层 operation 与「按 action 白名单过滤后的 params」；sources 的规范化/校验
统一委托 `source_resolver`（v1.3.1 S3 收口，错误以 SourceError 子类抛出）。

设计（开发文档 §五 + v1.3 sources 重构设计）：
- MAPPING[tool][action] = ActionSpec(operation, filter, src)
  - filter = None        → 无参操作，operation params 为空 dict
  - filter = [keys]      → 从 AI params 中按白名单同名提取
  - filter = callable    → 自定义参数构造（如 transform 的 direction→action 翻译）
  - src     = None                  → 单文件操作，AI 可省略 sources（默认引用 up0）
  - src     = [role, ...]           → 固定多角色输入（顺序即传给 builder 的 input_paths 顺序）
  - src     = {"min":N,"kind":K}    → 同类多文件输入（如 merge），AI 必须给 sources
- resolve(tool, action, params, source_ctx) -> (operation, operation_params, sources)
  - source_ctx: {"upload_count": int}，用于校验 upN 越界
  - sources: 规范化后的有序引用列表，如 [{"role":"video","ref":"step0"},{"role":"audio","ref":"up1"}]
    ref 命名空间：upN = 第 N 个上传文件（0 起，同文件列表行号）；stepK = 第 K 步输出（前序）
  - 结构性校验在 source_resolver.normalize_sources 做；kind 强校验与 ref→路径解析在执行器做
    （stepK 指向运行中输出，resolve_paths 在 executor）
- resolve 不再透传 file_indices / video_index / audio_index / image_index / subtitle_index
  到 params；这些位置语义改由 sources 表达（决策 6/7）
- 启动 fail-fast：23 个 operation 每个都能被某个 tool+action 映射到（防漏）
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


# ═══════════════════════════ sources 解析（v1.3.1 S3 收口） ═══════════════════════════
# 引用解析/规范化统一在 source_resolver（parse_ref / normalize_sources / resolve_paths），
# 错误为 SourceError 子类（ForwardRefError / OutOfRangeRefError / BadRefError 等），
# 取代 v1.3.0 曾依赖的中文错误文案跨模块匹配（"前向" in str(e)）。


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
        params: AI 填写的通用参数 dict（可能含 sources 与本 action 用不到的键；
            索引键 file_indices/video_index/... 一律忽略，位置语义由 sources 表达）
        source_ctx: {"upload_count": int}，上传文件总数（校验 upN）；缺省/为 None 表示
            上传数未知，跳过 upN 上界越界校验（仅做语法与 role 校验，供 preview 等无文件上下文场景）
        allow_step_index: 当前可引用的最大前序步（前向/自引用校验用；默认 -1 表示不可引前序输出）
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
    # v1.3.1 F1：已声明 params.schema 的操作做参数归一化（enum 别名/缺省/自造键丢弃），
    # 非法 enum 值在此抛 InvalidParamError（早失败，不静默兜底）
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

# §7.4 #1/#2 参数契约交叉校验（带 declared-schema guard）。
# 放在本模块底部：tool_mapping / param_spec 均已完整加载后才执行（validator 延迟 import prompts）。
_param_spec.validate_param_contract()
