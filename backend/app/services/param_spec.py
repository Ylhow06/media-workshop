"""参数归一化与校验。

基于 `operations.yaml` 的 `params.schema`（operation_config.ParamSpec）：
- `normalize(operation, params)`：规划期白名单过滤后调用，对已声明 schema 的操作生效
  - 丢弃自造键（记录 warning）
  - enum 值归一化：小写化 + `-`/空格 → `_` + 中文别名（aliases）
  - 数值按 min/max、字符串按 max_length / ratio_range 校验（越界判非法，不夹取）
  - 可选参数缺省填充（schema 声明 default 时）
  - 值无法识别或越界 → 抛 `InvalidParamError`
- `get_value`：builder 消费统一入口（缺省返回默认，已给但非法则抛错）
- `resolve_target_height` / `resolve_aspect_ratio`：白名单与结构化取参，
  避免把模型/用户给的原始字符串直接拼进 ffmpeg 滤镜表达式

越界不夹取：夹取会产出「成功但非用户意图」的结果，与参数非法一律明确的取向一致。

启动 fail-fast：
- 声明了 `position` enum 的操作，其 values 必须与 `globals.filters.overlay_positions` 键一致。
- 澄清表单候选项必须是后端可解析值（防选项与实现漂移）。
"""

import logging
import math

from app.services import text_guard
from app.services.operation_config import ops_config

logger = logging.getLogger(__name__)


class InvalidParamError(ValueError):
    """参数值无法识别/非法（继承 ValueError，执行期走 replan / 明确失败）。"""


def _schema(operation: str) -> dict:
    spec = ops_config.operations.get(operation)
    return (spec.params.fields if spec is not None else {}) or {}


def _resolve_enum(p, raw) -> str | None:
    """enum 值归一化：直接值 / 小写 / 分隔符归一（- 空格→_）/ 中文别名。

    返回 schema values 中的规范值；无法识别返回 None。
    """
    if not isinstance(raw, str):
        return None
    v = raw.strip()
    low = v.lower()
    candidates = [v, low]
    und = low.replace("-", "_").replace(" ", "_")
    if und != low:
        candidates.append(und)
    for c in candidates:
        if c in p.values:
            return c
    # 别名：键容忍 原始/小写/下划线 三种形态
    for c in candidates:
        alias = p.aliases.get(c)
        if alias in p.values:
            return alias
    return None


def _label(key: str, p) -> str:
    """参数中文名（报错文案用）；未声明 label 时回退键名。"""
    return getattr(p, "label", None) or key


def _range_text(lo: float | None, hi: float | None) -> str:
    if lo is not None and hi is not None:
        return f"{lo:g} ~ {hi:g}"
    if lo is not None:
        return f">= {lo:g}"
    return f"<= {hi:g}"


def _echo(value) -> str:
    """非法值回显：截断到固定长度。

    错误文案会写入 task.error_message 并回灌 replan 提示词，超长原文会被反复
    放大（既是注入载体也是请求体放大器），故统一截断。
    """
    return text_guard.clip(repr(value), text_guard.PARAM_ECHO_LIMIT)


def _invalid_number(operation: str, key: str, p, value, reason: str) -> InvalidParamError:
    return InvalidParamError(
        f"{operation} 参数 {_label(key, p)} 非法: {_echo(value)}（{reason}）"
    )


def _check_number(operation: str, key: str, p, value):
    """数值参数：转 int/float 并校验边界。

    越界与无法解析都判非法：夹取或忽略会让「倍速 100」这类请求静默跑成别的结果。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise _invalid_number(operation, key, p, value, "应为数值")
    try:
        num = float(str(value).strip())
    except ValueError:
        raise _invalid_number(operation, key, p, value, "应为数值") from None
    if math.isnan(num) or math.isinf(num):
        raise _invalid_number(operation, key, p, value, "应为有限数值")
    if p.type == "integer":
        if num != int(num):
            raise _invalid_number(operation, key, p, value, "应为整数")
        num = int(num)
    lo, hi = p.min_value, p.max_value
    if (lo is not None and num < lo) or (hi is not None and num > hi):
        raise InvalidParamError(
            f"{operation} 参数 {_label(key, p)} 超出允许范围（{_range_text(lo, hi)}），"
            f"当前: {num:g}"
        )
    return num


def _parse_ratio(operation: str, key: str, p, raw) -> tuple[int, int]:
    """解析「宽:高」并校验比例区间（宽高须为正整数，排除 h=0 的除零与 0 尺寸裁切）。"""
    if not isinstance(raw, str) or raw.count(":") != 1:
        raise InvalidParamError(
            f"{operation} 参数 {_label(key, p)} 非法: {_echo(raw)}"
            f"（应为「宽:高」，如 16:9）"
        )
    w_text, h_text = raw.split(":")
    try:
        w, h = int(w_text.strip()), int(h_text.strip())
    except ValueError:
        raise _invalid_number(operation, key, p, raw, "宽高须为正整数") from None
    if w <= 0 or h <= 0:
        raise _invalid_number(operation, key, p, raw, "宽高须为正整数")
    lo, hi = (getattr(p, "ratio_range", None) or [0, float("inf")])[:2]
    ratio = w / h
    if not lo <= ratio <= hi:
        raise InvalidParamError(
            f"{operation} 参数 {_label(key, p)} 比例 {ratio:g} 超出允许范围"
            f"（{lo:g} ~ {hi:g}），当前: {_echo(raw)}"
        )
    return w, h


def _check_value(operation: str, key: str, p, value):
    """非 enum 参数的统一校验：按契约类型转换/校验后返回可用值。"""
    if p.type in ("number", "integer"):
        return _check_number(operation, key, p, value)
    if p.type == "string":
        if p.max_length is not None and isinstance(value, str) and len(value) > p.max_length:
            raise InvalidParamError(
                f"{operation} 参数 {_label(key, p)} 长度超出上限（{p.max_length} 字符），"
                f"当前: {len(value)} 字符"
            )
        if p.ratio_range is not None:
            _parse_ratio(operation, key, p, value)
    return value


def resolve_target_height(raw) -> int:
    """目标分辨率 → 高度像素（白名单），非法值抛 InvalidParamError。

    ffmpeg 的 scale 宽高按表达式求值：直接透传「64*64」会被算成 4096，值里的逗号
    还能往 -vf 注入滤镜链，故只接受白名单取值（大小写与首尾空白归一）。
    """
    spec = ops_config.globals.resolution
    text = raw
    if isinstance(raw, bool):
        text = None
    elif isinstance(raw, (int, float)) and float(raw).is_integer():
        text = str(int(raw))
    height = spec.allowed.get(text.strip().lower()) if isinstance(text, str) else None
    if height is None:
        raise InvalidParamError(
            f"adjust_resolution 参数 目标分辨率 非法: {_echo(raw)}"
            f"（可选值: {sorted(spec.allowed)}）"
        )
    return height


def resolve_aspect_ratio(raw) -> tuple[int, int]:
    """crop 的「宽:高」→ (宽, 高) 整数元组，非法值抛 InvalidParamError。"""
    return _parse_ratio("crop", "aspect_ratio", _schema("crop").get("aspect_ratio"), raw)


def normalize(operation: str, params: dict) -> dict:
    """归一化 operation params（仅对已声明 schema 的操作生效）。

    Raises:
        InvalidParamError: enum 值无法识别（含白名单放行的自造同义键）
    """
    schema = _schema(operation)
    if not schema:
        return params

    out: dict = {}
    for key, value in params.items():
        p = schema.get(key)
        if p is None:
            logger.warning(
                "operation %s 收到未声明参数键 %s=%r（已丢弃，模型自造键？）",
                operation, key, value,
            )
            continue
        if p.type == "enum":
            norm = _resolve_enum(p, value)
            if norm is None:
                raise InvalidParamError(
                    f"{operation} 参数 {key} 值无法识别: {value!r}"
                    f"（可选值: {p.values}）"
                )
            out[key] = norm
        else:
            out[key] = _check_value(operation, key, p, value)

    # 可选参数缺省：schema 声明 default 且未提供时填充（必填缺失仍交给 required 判定）
    for key, p in schema.items():
        if key not in out and p.default is not None:
            out[key] = p.default
    return out


def get_value(operation: str, params: dict, key: str, default=None):
    """builder 读取已声明参数：缺省返回 default（或 schema 的 default），非法值抛错。

    Raises:
        InvalidParamError: 参数已提供但 enum 值无法识别
    """
    p = _schema(operation).get(key)
    if key not in params:
        if p is not None and p.default is not None:
            return p.default
        return default
    value = params[key]
    if p is None:
        return value
    if p.type == "enum":
        norm = _resolve_enum(p, value)
        if norm is None:
            raise InvalidParamError(
                f"{operation} 参数 {key} 值无法识别: {value!r}"
                f"（可选值: {p.values}）"
            )
        return norm
    return _check_value(operation, key, p, value)


# ═══════════════════════ 启动期 fail-fast 交叉校验 ═══════════════════════

# C1 直接防线：position enum 的 values 必须与 filters.overlay_positions 键一致
for _op_name, _op_spec in ops_config.operations.items():
    for _key, _p in (_op_spec.params.fields or {}).items():
        if _key == "position":
            declared = set(_p.values)
            known = set(ops_config.globals.filters.overlay_positions.keys())
            if declared != known:
                raise RuntimeError(
                    f"operations.yaml 参数契约非法：{_op_name}.position 的 values "
                    f"{sorted(declared)} 与 filters.overlay_positions 键 "
                    f"{sorted(known)} 不一致（启动中止）"
                )


def _resolvable_values(key: str) -> set[str] | None:
    """参数键 → 后端可解析值集合；无闭域取值（自由文本/数值）返回 None。"""
    if key == "target_resolution":
        return set(ops_config.globals.resolution.allowed)
    for op_spec in ops_config.operations.values():
        p = (op_spec.params.fields or {}).get(key)
        if p is not None and p.type == "enum":
            return set(p.values)
    return None


def validate_param_contract() -> None:
    """启动期交叉校验。

    由 `tool_mapping` 模块加载完成后调用。
    - #1：tool_mapping 白名单键 ⊆ operations.yaml params.schema 键
    - #2：prompts.TOOLS 中与 schema 同键的 enum == operations.yaml values
    - #3：澄清表单候选项 ⊆ 后端可解析值（防选项与实现漂移，如白名单外的分辨率）
    """
    from app.services import prompts, tool_mapping  # 延迟 import 防环

    # tool_mapping 白名单键 ⊆ operations.yaml params.schema（全量）
    for tool, actions in tool_mapping.MAPPING.items():
        for action, spec in actions.items():
            if not isinstance(spec.filter, list):     # None/自定义 callable 不在白名单语义内
                continue
            op_spec = ops_config.operations.get(spec.operation)
            declared = set((op_spec.params.fields or {}).keys()) if op_spec else set()
            undeclared = set(spec.filter) - declared
            if undeclared:
                raise RuntimeError(
                    f"tool_mapping {tool}.{action} 白名单键 {sorted(undeclared)} "
                    f"未在 operations.yaml {spec.operation}.params.schema 声明（启动中止）"
                )

    # prompts.TOOLS 枚举参数与 schema values 一致（全量）
    for td in prompts.TOOLS:
        fn = (td or {}).get("function", {}) or {}
        tool = fn.get("name")
        if tool not in tool_mapping.MAPPING:
            continue
        properties = ((fn.get("parameters") or {}).get("properties") or {})
        for prop, meta in properties.items():
            if prop in ("action", "sources") or not isinstance(meta, dict):
                continue
            if "enum" not in meta:
                continue
            # 该属性被 tool 下哪些 action 以白名单消费 → 定位到目标 operation
            targets = [
                spec.operation
                for action, spec in tool_mapping.MAPPING[tool].items()
                if isinstance(spec.filter, list) and prop in spec.filter
            ]
            for operation in targets:
                op_spec = ops_config.operations.get(operation)
                ps = op_spec.params.fields.get(prop) if op_spec else None
                if ps is None or ps.type != "enum":
                    # 白名单含 prop 但 schema 未声明为 enum：
                    # 键缺失由 #1 覆盖；值域开放（非闭域枚举）时不比对
                    continue
                if set(meta["enum"]) != set(ps.values):
                    raise RuntimeError(
                        f"prompts.TOOLS {tool}.{prop} 的 enum {meta['enum']} 与 "
                        f"operations.yaml {operation}.{prop}.values {ps.values} "
                        f"不一致（启动中止）"
                    )

    # #3：澄清表单候选项必须是后端可解析值——选项漂移会让用户「选了必失败」
    from app.services import operation_labels  # 延迟 import 防环

    for key, meta in operation_labels._PARAM_INPUT.items():
        options = meta.get("options") or []
        resolvable = _resolvable_values(key)
        if not options or resolvable is None:
            continue
        unknown = [o for o in options if o not in resolvable]
        if unknown:
            raise RuntimeError(
                f"澄清表单 {key} 的候选项 {unknown} 不是后端可解析值"
                f"（可解析值: {sorted(resolvable)}）（启动中止）"
            )
