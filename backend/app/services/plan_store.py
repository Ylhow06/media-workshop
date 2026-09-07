"""plan 存取与校验（v1.3.1 S2 收口）。

v1.3.0 起 plan 的落库格式 / 确认快照读取与强校验 / 单步兼容字段回填 / 步数统计
分散在 `routers/task.py`（_store_preview_plan、_get_plan_total_steps）与
`tasks/process_task.py`（_load_confirmed_steps、_validate_confirmed_steps、执行期落库）两处，
本模块收口为唯一实现，行为与 v1.3.0 逐字一致（行为冻结）。

plan 结构（v1.3.0 定义，不变）：
    task.plan = json.dumps({"steps": [{"operation", "params", "sources"}, ...]})
确认快照语义：入队前已写入的 task.plan 即「预检确认快照」；process_task 采用前强校验，
失败回退 AI 拆解（validate_steps 抛 PlanSnapshotError）。
"""

import json

from app.services.ffmpeg_service import detect_kind
from app.services.operation_config import ops_config, missing_required_params


class PlanSnapshotError(ValueError):
    """确认快照校验失败（继承 ValueError，调用方「清空快照回退 AI 拆解」）。"""


def load_steps(task) -> list | None:
    """读取 create/reuse 阶段已落库的「预检确认快照」steps。

    process_task 运行前 task.plan 只可能由 create/reuse 提前写入，故非空即确认快照；
    解析失败返回 None（非错误，调用方回退 AI 拆解）。

    Returns:
        steps 列表；无确认快照 / 解析失败返回 None
    """
    if not task.plan:
        return None
    try:
        plan = json.loads(task.plan)
    except (json.JSONDecodeError, TypeError):
        return None
    steps = plan.get("steps") if isinstance(plan, dict) else None
    if not isinstance(steps, list) or not steps:
        return None
    return steps


def store_plan(task, steps: list[dict]) -> None:
    """落库 plan 并回填单步兼容字段（不 commit，事务由调用方管理）。

    - task.plan = {"steps": [...]}
    - 单步时回填 operation_type / ai_params（供列表/详情展示，v1.3.0 约定）
    - 空/非法输入直接忽略（幂等，不覆盖已有 plan）
    """
    if not steps or not isinstance(steps, list) or not steps:
        return
    task.plan = json.dumps({"steps": steps}, ensure_ascii=False)
    if len(steps) == 1:
        step0 = steps[0] if isinstance(steps[0], dict) else {}
        task.operation_type = step0.get("operation")
        task.ai_params = json.dumps(step0.get("params", {}), ensure_ascii=False)


def total_steps(task) -> int | None:
    """从 task.plan（JSON 文本）解析总步数；无 plan / 无 steps 返回 None"""
    if not task.plan:
        return None
    try:
        plan = json.loads(task.plan)
        steps = plan.get("steps") if isinstance(plan, dict) else None
        return len(steps) if isinstance(steps, list) else None
    except json.JSONDecodeError:
        return None


def validate_steps(
    steps: list[dict],
    upload_paths: list[str],
    upload_kinds: list[str],
) -> None:
    """预检确认快照强校验：结构与引用合法性 + role 与真实上传类型一致性。

    在采用快照执行前做可静态判定的预检：
    - step 结构 / operation 合法性（operations.yaml 白名单）
    - 必填参数（operations.yaml params.required/any_of 元数据）
    - sources 引用：ref 语法、upN 越界、stepK 前向/自引用、数量 min/max
    - role 与真实类型：upN 引用的 role=image/audio/subtitle 须与上传扩展名 kind 一致
      （step 引用的最终类型由执行器 detect_kind 兜底；role=main 由 build 期 _validate_inputs 兜底）

    Raises:
        PlanSnapshotError: 任一步骤校验失败（调用方清空快照并回退 AI 拆解）
    """
    if not steps or not isinstance(steps, list):
        raise PlanSnapshotError("预检 plan 为空")
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            raise PlanSnapshotError(f"第 {idx + 1} 步结构非法: {step!r}")
        operation = step.get("operation")
        params = step.get("params")
        if not isinstance(operation, str) or not operation:
            raise PlanSnapshotError(f"第 {idx + 1} 步缺少 operation")
        spec = ops_config.operations.get(operation)
        if spec is None:
            raise PlanSnapshotError(f"第 {idx + 1} 步操作不受支持: {operation}")
        if not isinstance(params, dict):
            raise PlanSnapshotError(f"第 {idx + 1} 步 params 非法: {params!r}")
        # v1.3.0：必填参数缺失（如 add_watermark 缺 text）→ 校验失败回退 AI 拆解，
        # 避免把缺参快照执行到一半才在 builder 报错（对应"系统异常: 'text'"案例）。
        missing = missing_required_params(operation, params)
        if missing:
            raise PlanSnapshotError(
                f"第 {idx + 1} 步 {operation} 缺少必要参数: {', '.join(missing)}"
            )
        raw_sources = step.get("sources") or []
        if not isinstance(raw_sources, list):
            raise PlanSnapshotError(f"第 {idx + 1} 步 sources 非法: {raw_sources!r}")
        # 显式 sources 数量对上界（单文件多填即拦，对应 136 类错误）与下界
        # （显式给了却不足 min，如 merge 只给 1 个）；空 sources 由执行器链式补默认，不在此限。
        if spec.inputs.max is not None and len(raw_sources) > spec.inputs.max:
            raise PlanSnapshotError(
                f"第 {idx + 1} 步 {operation} 最多 {spec.inputs.max} 个输入，"
                f"sources 给了 {len(raw_sources)} 个"
            )
        if len(raw_sources) and len(raw_sources) < spec.inputs.min:
            raise PlanSnapshotError(
                f"第 {idx + 1} 步 {operation} 至少需 {spec.inputs.min} 个输入，"
                f"sources 给了 {len(raw_sources)} 个"
            )
        for src in raw_sources:
            if not isinstance(src, dict):
                raise PlanSnapshotError(f"第 {idx + 1} 步 sources 元素非法: {src!r}")
            ref = src.get("ref")
            role = src.get("role") or "main"
            if not isinstance(ref, str):
                raise PlanSnapshotError(f"第 {idx + 1} 步 source 引用非法: {ref!r}")
            if ref.startswith("up"):
                try:
                    n = int(ref[2:])
                except ValueError:
                    raise PlanSnapshotError(f"第 {idx + 1} 步上传引用非法: {ref}")
                if n < 0 or n >= len(upload_paths):
                    raise PlanSnapshotError(
                        f"第 {idx + 1} 步上传引用越界: {ref}"
                        f"（共 {len(upload_paths)} 个上传）"
                    )
                actual_kind = (
                    upload_kinds[n]
                    if n < len(upload_kinds)
                    else detect_kind(upload_paths[n])
                )
                if role != "main" and actual_kind != role:
                    raise PlanSnapshotError(
                        f"第 {idx + 1} 步 source 类型不符：期望 {role}，实际 {actual_kind}: {ref}"
                    )
            elif ref.startswith("step"):
                try:
                    k = int(ref[4:])
                except ValueError:
                    raise PlanSnapshotError(f"第 {idx + 1} 步前序输出引用非法: {ref}")
                if k < 0 or k >= idx:
                    raise PlanSnapshotError(
                        f"第 {idx + 1} 步前向/越界引用前序输出: {ref}"
                    )
            else:
                raise PlanSnapshotError(f"第 {idx + 1} 步未知的 source 引用: {ref}")
