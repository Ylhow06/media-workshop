"""参数归一化与校验（v1.3.1 F1 / §七 参数契约单一数据源）。

基于 `operations.yaml` 的 `params.schema`（operation_config.ParamSpec）：
- `normalize(operation, params)`：规划期（tool_mapping.resolve）白名单过滤后调用。
  只对**已声明 schema** 的操作生效（未声明的原样透传，不影响既有操作）：
  - 丢弃自造键（记 warning——模型自造同义键的早期信号）
  - enum 值归一化：小写化 + `-`/空格 → `_` + 中文别名（aliases）
  - 可选参数缺省：schema 声明 default 且缺省时填充
  - 值无法识别 → 抛 `InvalidParamError`（不再静默兜底，决策 7）
- `get_value` / `require`：builder 消费统一入口。缺省合法返回默认；值非法直接抛错
  （移除 ffmpeg_service 中"未收录 → 静默 bottom_right"的兜底）。

启动 fail-fast：声明了 `position` enum 的操作，其 values 必须与
`globals.filters.overlay_positions` 键一致（C1 根因的直接防线）。
"""

import logging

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
            out[key] = value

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
    if p is not None and p.type == "enum":
        norm = _resolve_enum(p, value)
        if norm is None:
            raise InvalidParamError(
                f"{operation} 参数 {key} 值无法识别: {value!r}"
                f"（可选值: {p.values}）"
            )
        return norm
    return value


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


def validate_param_contract() -> None:
    """启动期交叉校验（开发文档_v1.3.1 §7.4 #1/#2）。

    由 `tool_mapping` 模块加载完成后调用（本模块被 tool_mapping import，须等其就绪）。
    23 个操作的 params.schema 已全量补齐，此处为**全量校验**（无 guard）：
    任何带 list 白名单的 action，其白名单键必须已声明；prompts 枚举必须与 values 一致。

    - #1：tool_mapping 白名单键 ⊆ operations.yaml params.schema 键
      （防「白名单放行的键在契约里漏声明」→ 又回到参数无人校验）
    - #2：prompts.TOOLS 中与 schema 同键的 enum == operations.yaml values
      （防「模型看到的枚举与后端认的枚举漂移」）
    """
    from app.services import prompts, tool_mapping  # 延迟 import 防环

    # #1 tool_mapping 白名单键 ⊆ operations.yaml params.schema（全量）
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

    # #2 prompts.TOOLS 枚举参数与 schema values 一致（全量）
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
