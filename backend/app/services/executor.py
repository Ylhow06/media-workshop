"""多步 plan 执行器（v1.3.1 S4 收口）。

从 `tasks/process_task.py` 迁出的执行循环：pending 逐步执行，每步
按 sources 解析输入（source_resolver）→ build（ffmpeg_service）→ run →
失败分类纠错（replan，限 MAX_REPLAN_COUNT 次）。

职责边界：
- 本模块**只负责编排**与推进 `task.current_step` / `task.ffmpeg_command`；
  终结清理（输入/临时/中间产物目录）由调用方（任务入口）统一处理，本模块不碰文件生命周期，
  临时文件列表通过 `temp_files` 参数传入并原地累积（供调用方终局清理）。
- 每类失败按 v1.3.0 语义分类：
  - sources 前向引用（ForwardRefError）单输入步骤 → 回退链式默认
  - build 抛 ValueError / run 失败 → replan（限次）；replan 超限 → 整单失败
- 终结失败置 task=failed（_fail_task 提交）后返回 ExecutionResult(ok=False)；
  成功置 task=success 后返回 ExecutionResult(ok=True, result_path)。
"""

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.config import settings
from app.models.task import Task
from app.models.task_file import TaskFile
from app.services.ffmpeg_service import build_ffmpeg_command, run_ffmpeg
from app.services.planner import replan_operation
from app.services.source_resolver import (
    ForwardRefError,
    SourceError,
    resolve_paths,
)

logger = logging.getLogger(__name__)
MAX_REPLAN_COUNT = 1  # 规划类纠错 replan 限次


@dataclass
class ExecutionResult:
    """执行器终局结果（成功/失败信息供调用方做终局清理）"""

    ok: bool
    result_path: str | None = None          # ok=True 时：最终结果路径
    step_commands: dict[int, str] = field(default_factory=dict)  # 每步命令文本
    total_steps: int = 0
    fail_message: str | None = None         # ok=False 时：已写入 task.error_message 的文案


def _fail_task(db, task: Task, message: str):
    """标记任务失败并落 completed_at（事务提交）"""
    task.status = "failed"
    task.error_message = message
    task.completed_at = datetime.now(UTC)
    db.commit()


def _filenames_from_task(db, task: Task) -> list[str]:
    """从 task_files / task 读取文件名列表（供 replan 上下文）"""
    records = (
        db.query(TaskFile)
        .filter_by(task_id=task.task_id)
        .order_by(TaskFile.seq)
        .all()
    )
    if records:
        return [r.original_filename for r in records]
    return [task.original_filename] if task.original_filename else []


async def _try_replan(
    db,
    task: Task,
    provider_id: str,
    pending: list,
    failed_idx: int,
    failed_operation: str,
    error: str,
    *,
    step_offset: int,
    on_usage=None,
) -> list | None:
    """调用 AI 重规划剩余 steps。失败返回 None（已标记任务 failed，清理由调用方做）。

    Args:
        step_offset: 失败前已成功产出数（D1 加固），新 steps 可引用这些既有产出
        on_usage: 可选 usage 回调（计费），透传给 replan_operation

    Returns:
        list: 新的剩余 steps；None 表示 replan 失败，任务已标记 failed
    """
    try:
        new_pending = await replan_operation(
            provider_id,
            task.task_description,
            _filenames_from_task(db, task),
            pending,
            failed_idx,
            failed_operation,
            error,
            on_usage=on_usage,
            step_offset=step_offset,
        )
    except Exception as rerr:
        _fail_task(db, task, f"任务重规划失败: {rerr}")
        return None
    if not new_pending:
        _fail_task(db, task, "AI 重规划未能给出有效步骤")
        return None
    return new_pending


async def execute_plan(
    *,
    db,
    task: Task,
    steps: list[dict],
    provider_id: str,
    input_paths: list[str],
    upload_kinds: list[str],
    workdir: str,
    temp_files: list[str],
    on_usage=None,
    deadline: datetime,
) -> ExecutionResult:
    """pending 执行循环（v1.3.0 语义逐字迁移）。

    Args:
        db: 会话（任务状态/计划写入均在本会话）
        task: 任务对象（本模块推进 current_step / ffmpeg_command / status）
        steps: 有序底层 operation steps
        provider_id: 生效模型 provider_id（replan 用）
        input_paths: 上传文件全量路径（upN → 第 N 个）
        upload_kinds: 与 input_paths 对应的 kind
        workdir: 中间产物目录 RESULT_DIR/{task_id}
        temp_files: 临时文件列表（原地累积，调用方终局清理）
        on_usage: 计费回调（透传 replan）
        deadline: 全局超时预算（datetime，超过即整单失败）

    Returns:
        ExecutionResult：成功或失败（失败时任务已置 failed，调用方负责清理）
    """
    pending = list(steps)
    total_steps = len(steps)
    done = 0                       # 已成功完成的步数（= 已产出的 step 序号）
    step_outputs: dict[int, str] = {}   # 产出序号 → 输出文件路径（供 stepK 引用）
    step_cmds: dict[int, str] = {}      # 产出序号 → 该步命令（replan 同一步覆盖旧规划）
    result_path: str | None = None
    replan_count = 0

    def _terminal_fail(message: str) -> ExecutionResult:
        """统一终结失败：置 task failed 并返回 not-ok（清理交给调用方）"""
        _fail_task(db, task, message)
        return ExecutionResult(ok=False, fail_message=message)

    while pending:
        # 全局超时预算检查
        if datetime.now(UTC) > deadline:
            return _terminal_fail("任务处理超时，请拆分后重试")

        step = pending[0]
        operation = step.get("operation")
        params = step.get("params", {})
        step_idx = done               # 本步在已产出序列中的序号（引用前序需 < step_idx）

        # 当前正在执行第 (done+1) 步
        task.current_step = done + 1
        db.commit()

        # 6a. 解析本步 sources → 实际输入路径（source_resolver.resolve_paths，role 强校验在内）
        step_sources = step.get("sources") or []
        logger.debug(
            "task %s 执行第 %d/%d 步 operation=%s params=%s sources=%s",
            task.task_id, done + 1, total_steps, operation, params,
            json.dumps(step_sources, ensure_ascii=False),
        )
        try:
            step_inputs = resolve_paths(
                step_sources, input_paths, upload_kinds,
                step_outputs, step_idx,
            )
        except SourceError as e:
            # 模型对线性链前序输出编号常有 0/1 偏移（把紧邻上一步写成 step1 而非 step0）。
            # 单输入步骤出现前向引用（ForwardRefError）时，回退链式默认（上一步输出），
            # 使"先 X 再 Y"这类线性多步不被误判失败。
            if isinstance(e, ForwardRefError) and len(step_sources) <= 1:
                logger.warning(
                    f"task {task.task_id} 第 {done + 1} 步 sources 前向引用，回退链式默认: {e}"
                )
                step_inputs = resolve_paths(
                    [], input_paths, upload_kinds, step_outputs, step_idx,
                )
            else:
                # 结构性/类型错（不该出现，planner 已校验；兜底 replan）
                if replan_count >= MAX_REPLAN_COUNT:
                    return _terminal_fail(f"任务规划无法继续: {e}")
                replan_count += 1
                new_pending = await _try_replan(
                    db, task, provider_id, pending, 0, operation, str(e),
                    step_offset=done, on_usage=on_usage,
                )
                if new_pending is None:
                    return ExecutionResult(ok=False)
                pending = new_pending
                continue

        # 6b. build 命令序列（单个操作可展开为多条命令，如分段倒放）
        try:
            is_last = len(pending) == 1
            if is_last:
                # 末步输出到 RESULT_DIR/{task_id}.{ext}（= 最终结果，30 分钟后删）
                out_dir = settings.RESULT_DIR
                out_name = task.task_id
            else:
                # 中间步输出到 RESULT_DIR/{task_id}/step{N}.{ext}（任务结束统一清）
                os.makedirs(workdir, exist_ok=True)
                out_dir = workdir
                out_name = f"step{step_idx + 1}"
            try:
                commands, output_path, step_temp = await build_ffmpeg_command(
                    step_inputs, out_dir, out_name,
                    operation, params,
                )
            except (KeyError, TypeError) as e:
                # KeyError/TypeError 多为 builder 缺必填参数（如文字水印缺 text，
                # 原为直接索引 params["text"]）→ 记录后转规划类错误走 replan，
                # 而非冒泡成"系统异常"。
                logger.warning(
                    "task %s 第 %d 步 build 参数异常 op=%s params=%s: %r",
                    task.task_id, step_idx + 1, operation, params, e,
                )
                raise ValueError(f"{operation} 缺少必要参数或参数类型非法: {e}") from e
            temp_files.extend(step_temp)
        except ValueError as e:
            # 规划类错误（参数非法/操作不适用/输入校验失败/缺必填参数）→ replan
            if replan_count >= MAX_REPLAN_COUNT:
                return _terminal_fail(f"任务规划无法继续: {e}")
            replan_count += 1
            new_pending = await _try_replan(
                db, task, provider_id, pending, 0, operation, str(e),
                step_offset=done, on_usage=on_usage,
            )
            if new_pending is None:
                return ExecutionResult(ok=False)
            pending = new_pending
            continue

        # 记录本步全部命令：按产出序号累积（多步保留每一步，最终换行拼接；
        # replan 重跑同一步时以同 key 覆盖，不残留旧规划）
        step_cmds[step_idx] = " && ".join(" ".join(c) for c in commands)
        task.ffmpeg_command = "\n".join(step_cmds[k] for k in sorted(step_cmds))
        db.commit()

        # 6c. 逐条执行命令（瞬时失败确定性重试 1 次；任一条失败则该步失败→replan）
        step_err: str | None = None
        for c in commands:
            ok, err = await run_ffmpeg(c)
            if not ok:
                ok, err = await run_ffmpeg(c)   # 瞬时重试 1 次
            if not ok:
                step_err = err or "文件处理失败"
                break
        if step_err is not None:
            # 该步失败 → replan。中间产物（含此前已成功步骤输出）暂不清理，
            # 避免 AI 重出的步骤若要引用它们时找不到；任务最终终结才统一清。
            if replan_count >= MAX_REPLAN_COUNT:
                return _terminal_fail(step_err)
            replan_count += 1
            new_pending = await _try_replan(
                db, task, provider_id, pending, 0, operation, step_err,
                step_offset=done, on_usage=on_usage,
            )
            if new_pending is None:
                return ExecutionResult(ok=False)
            pending = new_pending
            continue

        # 6d. 本步成功：记录输出，供后续 stepK 引用
        pending.pop(0)
        step_outputs[step_idx] = output_path
        done += 1
        if not pending:
            result_path = output_path

    # 8. 最终结果
    task.status = "success"
    task.result_path = result_path
    if result_path:
        task.result_size = os.path.getsize(result_path)
    task.current_step = total_steps
    task.completed_at = datetime.now(UTC)
    db.commit()

    return ExecutionResult(
        ok=True,
        result_path=result_path,
        step_commands=step_cmds,
        total_steps=total_steps,
    )
