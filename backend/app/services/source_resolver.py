"""`upN`/`stepK` 引用解析的唯一实现（v1.3.1 S3 收口）。

v1.3.0 起 sources 引用解析/校验散落 4 处且规则漂移：
- `tool_mapping._parse_ref` / `_normalize_sources`（规划期规范化，含 1 起编号归一并落库）
- `process_task._resolve_step_inputs`（执行期 ref → 实际路径 + role 类型强校验）
- `process_task._validate_confirmed_steps`（确认快照静态强校验，S2 迁 plan_store 后复用本模块）
- 执行侧曾用 `"前向" in str(e)` 匹配中文错误文案做链式回退（跨模块隐式契约）

本模块提供两类能力：
1. `normalize_sources`：规划期把 AI 填的 sources 规范化为有序 [{role, ref}]（tool_mapping 用）
2. `resolve_paths`：执行期把规范化 sources 解析为实际 input_paths（executor/process_task 用）

错误一律以 `SourceError` 子类抛出（结构化类型，取代字符串匹配）：
- `ForwardRefError`：stepK 前向/引用未产出（原"前向"文案判定点）
- `OutOfRangeRefError`：upN 越界
- `KindMismatchError`：role 与真实文件类型不符
- `BadRefError`：ref 语法/引用形式非法
错误 message 与 v1.3.0 逐字一致（既有测试按文案 match 断言）。

设计取舍（决策，见开发文档_v1.3.1 §五.3）：阶段一保留全部行为——包括
1 起编号归一边界（`k == allow_step_index + 1` → 最近产物）与单输入步骤前向引用回退
（由调用方依据 `ForwardRefError` 决定是否回退链式默认，本模块只抛类型不自行回退）。
"""

import logging
from typing import Any

from app.services.ffmpeg_service import detect_kind

logger = logging.getLogger(__name__)


# ═══════════════════════════ 异常类型 ═══════════════════════════


class SourceError(ValueError):
    """sources 引用/规范化错误基类。"""


class BadRefError(SourceError):
    """ref 语法非法（非字符串 / 非 upN|stepK / 序号非整数）。"""


class OutOfRangeRefError(SourceError):
    """upN 越界（超出上传文件数）。"""


class ForwardRefError(SourceError):
    """stepK 前向引用 / 引用未产出的前序步骤。"""


class KindMismatchError(SourceError):
    """role 与文件真实类型不符。"""


# ═══════════════════════════ 引用解析 ═══════════════════════════


def parse_ref(ref: Any, upload_count: int | None, allow_step_index: int) -> tuple[str, int]:
    """解析单个 ref（'upN' / 'stepK'），校验范围。

    Args:
        ref: 原始引用串
        upload_count: 上传文件总数（校验 upN 越界；None 表示未知，跳过上界检查）
        allow_step_index: 当前允许引用的最大前序步下标（stepK <= allow_step_index）
            （stepK 前向/自引用由调用方按进度约束，此处传允许的最大 K）
    Returns:
        (kind, index)：kind ∈ {"up","step"}

    Raises:
        SourceError 子类：BadRefError / OutOfRangeRefError / ForwardRefError
    """
    if not isinstance(ref, str):
        raise BadRefError(f"sources ref 必须是字符串: {ref!r}")
    if ref.startswith("up"):
        try:
            n = int(ref[2:])
        except ValueError:
            raise BadRefError(f"非法的上传文件引用: {ref}")
        if n < 0:
            raise BadRefError(f"非法的上传文件引用: {ref}")
        if upload_count is not None and n >= upload_count:
            raise OutOfRangeRefError(
                f"上传文件引用越界: {ref}（共 {upload_count} 个）"
            )
        return "up", n
    if ref.startswith("step"):
        try:
            k = int(ref[4:])
        except ValueError:
            raise BadRefError(f"非法的前序输出引用: {ref}")
        if k < 0:
            raise BadRefError(f"非法的前序输出引用: {ref}")
        if k > allow_step_index:
            # 模型常把"紧邻上一步产物"按 1 起编号：第 N 步引用第 1 步产物写成 step1
            # （执行层 0 起，应为 step0）。当引用号恰比已产出数多 1（即最近一个产出的
            # 1 起编号）时归一为 0 起的最近产物，避免合法多步 plan 被误判前向引用
            # （样本：change_speed(up0) → merge(step1, up1) 的 step1 实指 step0）。
            if allow_step_index >= 0 and k == allow_step_index + 1:
                k = allow_step_index
            else:
                raise ForwardRefError(
                    f"前序输出引用越界/前向引用: {ref}"
                    f"（最多引用已执行到第 {allow_step_index} 步）"
                )
        return "step", k
    raise BadRefError(f"未知的 source 引用（须为 upN 或 stepK）: {ref}")


def _normalize_sources(
    raw_sources: object,
    src_spec: Any,
    upload_count: int | None,
    allow_step_index: int = -1,
) -> list[dict]:
    """把 AI 填的 sources 规范化为有序 [{role, ref}]，并做结构性校验。

    src_spec 语义沿用 v1.3.0 tool_mapping.ActionSpec.src：
    - None                → 单文件操作（AI 可省略 sources，返回 []，由执行器链式补默认；
                            显式给时须恰好 1 个，role 缺省 "main"）
    - list[str]           → 固定多角色，顺序即 input_paths 顺序（须恰好 len(src_spec) 个）
    - {"min": N, "kind": K} → 同类多文件（至少 N 个），role 缺省为 K
    """
    if src_spec is None:
        if not raw_sources:
            return []
        if not isinstance(raw_sources, list) or len(raw_sources) != 1:
            raise SourceError("单文件操作 sources 应只引用 1 个文件")
        item = raw_sources[0]
        if isinstance(item, dict):
            ref = item.get("ref", "")
            kind, n = parse_ref(ref, upload_count, allow_step_index=10**9)
            return [{"role": item.get("role", "main"), "ref": f"{kind}{n}"}]
        if isinstance(item, str):
            kind, n = parse_ref(item, upload_count, allow_step_index=10**9)
            return [{"role": "main", "ref": f"{kind}{n}"}]
        raise SourceError(f"单文件操作 sources 元素非法: {item!r}")

    # 固定多角色：role 列表即 input_paths 位置语义
    if isinstance(src_spec, list):
        if not raw_sources:
            raise SourceError(
                f"该操作需 {len(src_spec)} 个输入，但未提供 sources")
        if not isinstance(raw_sources, list) or len(raw_sources) != len(src_spec):
            raise SourceError(
                f"该操作需 {len(src_spec)} 个输入（角色 {src_spec}），实际 {raw_sources!r}")
        out = []
        for role, item in zip(src_spec, raw_sources):
            if isinstance(item, dict):
                ref = item.get("ref")
                kind, n = parse_ref(ref, upload_count, allow_step_index)
                given_role = item.get("role", role)
                if given_role != role:
                    raise SourceError(
                        f"sources 角色不符：位置 {role} 给了 {given_role}")
                out.append({"role": role, "ref": f"{kind}{n}"})
            elif isinstance(item, str):
                kind, n = parse_ref(item, upload_count, allow_step_index)
                out.append({"role": role, "ref": f"{kind}{n}"})
            else:
                raise SourceError(f"sources 元素非法: {item!r}")
        return out

    # 同类多文件（merge/mix）：min + kind
    if isinstance(src_spec, dict):
        minimum = int(src_spec.get("min", 2))
        kind = src_spec.get("kind")
        if not raw_sources or not isinstance(raw_sources, list) or len(raw_sources) < minimum:
            raise SourceError(
                f"该操作至少需 {minimum} 个同类型输入，实际 {raw_sources!r}")
        out = []
        for item in raw_sources:
            if isinstance(item, dict):
                ref = item.get("ref")
                knd, n = parse_ref(ref, upload_count, allow_step_index)
                out.append({"role": item.get("role", kind), "ref": f"{knd}{n}"})
            elif isinstance(item, str):
                knd, n = parse_ref(item, upload_count, allow_step_index)
                out.append({"role": kind, "ref": f"{knd}{n}"})
            else:
                raise SourceError(f"sources 元素非法: {item!r}")
        return out

    raise SourceError(f"内部错误：未知的 src_spec {src_spec!r}")


def normalize_sources(
    raw_sources: object,
    src_spec: Any,
    upload_count: int | None,
    allow_step_index: int = -1,
) -> list[dict]:
    """规划期 sources 规范化入口（供 tool_mapping.resolve 调用，语义同 v1.3.0）。"""
    return _normalize_sources(raw_sources, src_spec, upload_count, allow_step_index)


# ═══════════════════════════ 执行期解析 ═══════════════════════════


def resolve_paths(
    sources: list[dict],
    upload_paths: list[str],
    upload_kinds: list[str],
    step_outputs: dict[int, str],
    step_idx: int,
) -> list[str]:
    """把规范化 sources 解析为该步实际 input_paths（有序），并做 role 类型强校验。

    Args:
        sources: 规范化的 [{role, ref}]（ref 顺序即 input_paths 顺序）
        upload_paths: 上传文件全量路径（upN → 第 N 个）
        upload_kinds: 与 upload_paths 一一对应的 kind（detect_kind）
        step_outputs: {产出序号: 前序步骤输出路径}（已成功产出）
        step_idx: 本步在 plan 中的序号（校验 stepK 只能引用已产出的前序步）

    Returns:
        有序的 input_paths（供 build_ffmpeg_command）

    Raises:
        SourceError 子类：引用越界 / 前向 / 类型不符 / 引用非法
    """
    # sources 为空（单文件操作，AI 省略了 sources）：按线性链补默认输入
    #   第 1 步 → 主上传文件 up0；第 N>1 步 → 上一步输出（stepN-1）
    if not sources:
        if step_idx == 0:
            if not upload_paths:
                raise SourceError("没有可用输入文件")
            return [upload_paths[0]]
        prev = step_outputs.get(step_idx - 1)
        if prev is None:
            raise SourceError(f"缺少前序输出，无法作为第 {step_idx} 步输入")
        return [prev]

    resolved: list[str] = []
    for src in sources:
        ref = src.get("ref")
        role = src.get("role", "main")
        if isinstance(ref, str) and ref.startswith("up"):
            try:
                n = int(ref[2:])
            except ValueError:
                raise BadRefError(f"source 引用非法: {ref!r}")
            if n < 0 or n >= len(upload_paths):
                raise OutOfRangeRefError(
                    f"source 引用越界: {ref}（共 {len(upload_paths)} 个上传）"
                )
            path = upload_paths[n]
            actual_kind = (
                upload_kinds[n]
                if n < len(upload_kinds)
                else detect_kind(path)
            )
        elif isinstance(ref, str) and ref.startswith("step"):
            try:
                k = int(ref[4:])
            except ValueError:
                raise BadRefError(f"source 引用非法: {ref!r}")
            if k >= step_idx or k not in step_outputs:
                raise ForwardRefError(
                    f"source 前向/越界引用前序输出: {ref}（当前第 {step_idx} 步）"
                )
            path = step_outputs[k]
            actual_kind = detect_kind(path)
        else:
            raise BadRefError(f"source 引用非法: {ref!r}")
        # role 类型强校验（role=main 交给 _validate_inputs 的 kinds 集合校验，此处不苛求）
        if role != "main" and actual_kind != role:
            raise KindMismatchError(
                f"source 类型不符：期望 {role}，实际 {actual_kind}: {path}"
            )
        resolved.append(path)
    return resolved
