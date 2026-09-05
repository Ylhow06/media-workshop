"""通用 tool → 底层 operation 的映射 + 参数过滤（v1.3 / 阶段5；v1.3 sources 重构）。

背景：AI 可见的 tool 从 23 个细粒度合并为 8 个通用 tool（prompts.TOOLS）。
执行层（ffmpeg_service 的 23 个 builder + operations.yaml）保持不变。
本模块在 planner 拆 plan 时，把 AI 返回的「通用 tool + action + params」解析回
底层 operation 与「按 action 白名单过滤后的 params」，并规范化/校验 sources。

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
  - 结构性校验在 resolve 做；kind 强校验与 ref→路径解析在执行器做（stepK 指向运行中输出）
- resolve 不再透传 file_indices / video_index / audio_index / image_index / subtitle_index
  到 params；这些位置语义改由 sources 表达（决策 6/7）
- 启动 fail-fast：23 个 operation 每个都能被某个 tool+action 映射到（防漏）
"""

from dataclasses import dataclass
from typing import Callable, Union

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


# ═══════════════════════════ sources 解析与校验 ═══════════════════════════

class SourceSpecError(ValueError):
    """sources 结构性/引用错误。"""


def _parse_ref(ref: str, upload_count: int | None, allow_step_index: int) -> tuple[str, int]:
    """解析单个 ref（'upN' / 'stepK'），校验范围。

    Args:
        ref: 原始引用串
        upload_count: 上传文件总数（校验 upN 越界；None 表示未知，跳过上界检查）
        allow_step_index: 当前允许引用的最大前序步下标（stepK <= allow_step_index）
            （stepK 前向/自引用由调用方按进度约束，此处传允许的最大 K）
    Returns:
        (kind, index)：kind ∈ {"up","step"}
    """
    if not isinstance(ref, str):
        raise SourceSpecError(f"sources ref 必须是字符串: {ref!r}")
    if ref.startswith("up"):
        try:
            n = int(ref[2:])
        except ValueError:
            raise SourceSpecError(f"非法的上传文件引用: {ref}")
        if n < 0:
            raise SourceSpecError(f"非法的上传文件引用: {ref}")
        if upload_count is not None and n >= upload_count:
            raise SourceSpecError(f"上传文件引用越界: {ref}（共 {upload_count} 个）")
        return "up", n
    if ref.startswith("step"):
        try:
            k = int(ref[4:])
        except ValueError:
            raise SourceSpecError(f"非法的前序输出引用: {ref}")
        if k < 0:
            raise SourceSpecError(f"非法的前序输出引用: {ref}")
        if k > allow_step_index:
            # 模型常把"紧邻上一步产物"按 1 起编号：第 N 步引用第 1 步产物写成 step1
            # （执行层 0 起，应为 step0）。当引用号恰比已产出数多 1（即最近一个产出的
            # 1 起编号）时归一为 0 起的最近产物，避免合法多步 plan 被误判前向引用
            # （样本：change_speed(up0) → merge(step1, up1) 的 step1 实指 step0）。
            if allow_step_index >= 0 and k == allow_step_index + 1:
                k = allow_step_index
            else:
                raise SourceSpecError(f"前序输出引用越界/前向引用: {ref}（最多引用已执行到第 {allow_step_index} 步）")
        return "step", k
    raise SourceSpecError(f"未知的 source 引用（须为 upN 或 stepK）: {ref}")


def _normalize_sources(
    raw_sources: object,
    src_spec: SourceSpec,
    upload_count: int,
    allow_step_index: int = -1,
) -> list[dict]:
    """把 AI 填的 sources 规范化为有序 [{role, ref}]，并做结构性校验。

    Args:
        raw_sources: AI 填的 sources（list 或 None）
        src_spec: ActionSpec.src（None=单文件；list=固定角色；dict=同类多文件）
        upload_count: 上传文件总数
        allow_step_index: 当前可引用的最大前序步（本步处理前已成功步数 -1）
    Returns:
        规范化 sources 列表
    """
    # 单文件操作：AI 可省略 sources → 返回空列表，由执行器按链式规则补默认输入：
    #   第 1 步 = 主上传文件 up0；第 N>1 步 = 上一步输出（线性链继续，无需 AI 写 stepK）。
    #   AI 显式给 ref 时须为 1 个（可引用上传 upN 或前序 stepK）。
    #   ★ 单文件步骤的 stepK 做语法/上传越界校验即可（_parse_ref 允许紧邻前序的 1 起编号
    #     归一到 0 起）；真正的可解析性由执行器 _resolve_step_inputs 判定，
    #     单输入步骤遇前向引用会回退链式默认。
    if src_spec is None:
        if not raw_sources:
            return []
        if not isinstance(raw_sources, list) or len(raw_sources) != 1:
            raise SourceSpecError("单文件操作 sources 应只引用 1 个文件")
        item = raw_sources[0]
        if isinstance(item, dict):
            ref = item.get("ref", "")
            kind, n = _parse_ref(ref, upload_count, allow_step_index=10**9)
            return [{"role": item.get("role", "main"), "ref": f"{kind}{n}"}]
        if isinstance(item, str):
            kind, n = _parse_ref(item, upload_count, allow_step_index=10**9)
            return [{"role": "main", "ref": f"{kind}{n}"}]
        raise SourceSpecError(f"单文件操作 sources 元素非法: {item!r}")

    # 固定多角色：role 列表即 input_paths 位置语义
    if isinstance(src_spec, list):
        if not raw_sources:
            raise SourceSpecError(
                f"该操作需 {len(src_spec)} 个输入，但未提供 sources")
        if not isinstance(raw_sources, list) or len(raw_sources) != len(src_spec):
            raise SourceSpecError(
                f"该操作需 {len(src_spec)} 个输入（角色 {src_spec}），实际 {raw_sources!r}")
        out = []
        for role, item in zip(src_spec, raw_sources):
            if isinstance(item, dict):
                ref = item.get("ref")
                kind, n = _parse_ref(ref, upload_count, allow_step_index)
                given_role = item.get("role", role)
                if given_role != role:
                    raise SourceSpecError(
                        f"sources 角色不符：位置 {role} 给了 {given_role}")
                out.append({"role": role, "ref": f"{kind}{n}"})
            elif isinstance(item, str):
                kind, n = _parse_ref(item, upload_count, allow_step_index)
                out.append({"role": role, "ref": f"{kind}{n}"})
            else:
                raise SourceSpecError(f"sources 元素非法: {item!r}")
        return out

    # 同类多文件（merge/mix）：min + kind
    if isinstance(src_spec, dict):
        minimum = int(src_spec.get("min", 2))
        kind = src_spec.get("kind")
        if not raw_sources or not isinstance(raw_sources, list) or len(raw_sources) < minimum:
            raise SourceSpecError(
                f"该操作至少需 {minimum} 个同类型输入，实际 {raw_sources!r}")
        out = []
        for item in raw_sources:
            if isinstance(item, dict):
                ref = item.get("ref")
                knd, n = _parse_ref(ref, upload_count, allow_step_index)
                out.append({"role": item.get("role", kind), "ref": f"{knd}{n}"})
            elif isinstance(item, str):
                knd, n = _parse_ref(item, upload_count, allow_step_index)
                out.append({"role": kind, "ref": f"{knd}{n}"})
            else:
                raise SourceSpecError(f"sources 元素非法: {item!r}")
        return out

    raise SourceSpecError(f"内部错误：未知的 src_spec {src_spec!r}")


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
        ValueError: tool/action 非法，或 action 所需必填参数缺失 / sources 非法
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

    sources = _normalize_sources(raw_sources, spec.src, upload_count, allow_step_index)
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
