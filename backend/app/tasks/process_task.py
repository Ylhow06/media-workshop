"""arq 异步任务：AI 拆 plan → 执行器循环（多步 FFmpeg 链式）→ 更新任务状态。

v1.3（阶段3）重构：
- 由「一次 AI → 单条命令」改为「planner 拆 plan → 执行器循环」：
  1. 按 user.provider_id 从 provider_config 取模型（去 APIKey / service_mode 分支；
     provider 不存在/停用则降级默认免费模型兜底）
  2. planner 一次 LLM 拆出有序 steps（底层 operation）
  3. task.plan 落库；遍历 steps 链式执行（第 1 步输入=用户上传文件，
     第 N 步输入=第 N-1 步输出）；推进 task.current_step
  4. 分类纠错：build 抛 ValueError / run 失败 → replan（限次）重跑；
     replan 超限则整单失败并统一清理
  5. 中间步骤输出与临时文件统一清理，仅保留最终结果
- 单步任务（plan 长度 1）退化为等价现有流程，行为不变。

v1.2.0 保留：多文件输入、build_ffmpeg_command、统一清理、失败也清理。
"""

import asyncio
import json
import logging
import os
from datetime import datetime, UTC, timedelta
from urllib.parse import urlparse

from arq.connections import RedisSettings

from app.config import settings
from app.database import SessionLocal
from app.models.task import Task
from app.models.task_file import TaskFile
from app.models.user import User
from app.services import credit_service
from app.services.planner import plan_operation, replan_operation
from app.services.provider_config import providers_config
from app.services.ffmpeg_service import build_ffmpeg_command, run_ffmpeg, detect_kind

logger = logging.getLogger(__name__)
RESULT_RETENTION_SECONDS = 30 * 60  # 结果文件保留 30 分钟
MAX_REPLAN_COUNT = 1  # 规划类纠错 replan 限次


def _safe_remove(path: str):
    """安全删除文件，忽略异常"""
    try:
        if path and os.path.isfile(path):
            os.remove(path)
            logger.info(f"已删除文件: {path}")
    except Exception as e:
        logger.warning(f"删除文件失败 {path}: {e}")


async def _schedule_cleanup(ctx, path: str):
    """入队延迟清理任务（30 分钟后执行）"""
    try:
        await ctx['redis'].enqueue_job(
            'cleanup_result_file', path,
            _defer_by=RESULT_RETENTION_SECONDS,
        )
        logger.info(f"已安排 {RESULT_RETENTION_SECONDS}s 后清理: {path}")
    except Exception as e:
        logger.warning(f"安排清理任务失败 {path}: {e}")


def _get_task_inputs(db, task: Task) -> list[dict]:
    """读取任务的全部输入文件。多文件从 task_files；单文件回退 tasks.input_path。"""
    records = db.query(TaskFile).filter_by(task_id=task.task_id).order_by(TaskFile.seq).all()
    if records:
        return [
            {
                "input_path": r.input_path,
                "original_filename": r.original_filename,
                "file_size": r.file_size,
                "kind": r.kind,
            }
            for r in records
        ]
    # 兼容单文件任务
    kind = detect_kind(task.input_path) if task.input_path else "video"
    return [{
        "input_path": task.input_path,
        "original_filename": task.original_filename,
        "file_size": task.file_size,
        "kind": kind,
    }]


def _cleanup_inputs(input_paths: list[str], temp_files: list[str]):
    """统一清理：全部输入文件 + 临时文件（concat 列表、水印 PNG、中间段等）"""
    for p in input_paths:
        _safe_remove(p)
    for tf in temp_files:
        _safe_remove(tf)


def _resolve_effective_provider_id(db, task: Task) -> str | None:
    """按 task.user.provider_id 解析生效的 provider_id（去 APIKey，v1.3）。

    降级规则（与协议 V4 一致）：
    - 所选 provider 不存在/停用/无可用 Key → 降级默认免费模型
    - 所选为付费 provider 但积分余额不足（<= CREDIT_DOWNGRADE_THRESHOLD）→ 降级默认免费
    返回 None 表示无任何可用模型（无法调用 AI）。
    """
    user = db.query(User).filter_by(id=task.user_id).first()
    pid = (user.provider_id if user and user.provider_id else None) or settings.DEFAULT_PROVIDER_ID

    spec = providers_config.get_provider(pid)
    if spec and spec.enabled and spec.api_key.strip():
        # 付费 provider 余额不足 → 降级默认免费
        if user is not None and credit_service.is_paid_and_insufficient(user, spec):
            default = providers_config.get_default()
            if default and default.enabled and default.api_key.strip():
                logger.warning(
                    f"task {task.task_id} 的付费 provider {pid} 积分不足，降级默认免费 "
                    f"{default.provider_id}"
                )
                return default.provider_id
        return pid

    # 降级默认免费模型
    default = providers_config.get_default()
    if default and default.enabled and default.api_key.strip():
        logger.warning(
            f"task {task.task_id} 的 provider {pid} 不可用，降级默认免费 {default.provider_id}"
        )
        return default.provider_id
    return None


def _fail_task(db, task: Task, message: str):
    """标记任务失败并落 completed_at"""
    task.status = "failed"
    task.error_message = message
    task.completed_at = datetime.now(UTC)
    db.commit()


async def process_media_task(ctx, task_id: str):
    """arq 异步任务：AI 拆 plan → 执行器循环 → 更新任务状态"""
    db = SessionLocal()
    temp_files: list[str] = []       # 临时文件（concat 列表、水印 PNG 等）
    intermediate: list[str] = []     # 中间步骤输出文件（成功后需清理）
    deadline = datetime.now(UTC) + timedelta(seconds=settings.TASK_TOTAL_TIMEOUT_SECONDS)
    try:
        # 1. 查询任务
        task = db.query(Task).filter_by(task_id=task_id).first()
        if not task:
            return

        # 2. 读取全部输入文件
        inputs = _get_task_inputs(db, task)
        input_paths = [i["input_path"] for i in inputs]
        filenames = [i["original_filename"] for i in inputs]

        # 3. 解析模型 provider（去 APIKey，不可用降级默认免费）
        provider_id = _resolve_effective_provider_id(db, task)
        if provider_id is None:
            _fail_task(db, task, "AI 服务暂不可用，请稍后再试")
            _cleanup_inputs(input_paths, temp_files)
            return

        # 4. 状态 → processing
        task.status = "processing"
        task.current_step = 0
        db.commit()

        # 4b. 计费回调：每次 LLM 调用（plan）后按 usage×credit_multiplier 扣分。
        #     计费失败只记日志，不阻断任务主流程。
        spec = providers_config.get_provider(provider_id)

        def _on_usage(usage: dict) -> None:
            try:
                if spec is not None:
                    credit_service.deduct_usage(
                        db, task.user_id, spec, usage, task_id=task.task_id
                    )
            except Exception as e:
                logger.warning("task %s 计费失败: %s", task.task_id, e)

        # 5. planner 拆 plan（瞬时失败重试 1 次）
        steps = None
        for attempt in range(2):
            try:
                steps = await plan_operation(
                    provider_id, task.task_description, filenames, on_usage=_on_usage
                )
                break
            except Exception as e:
                if attempt == 1:
                    _fail_task(db, task, f"AI 服务暂时不可用: {e}")
                    _cleanup_inputs(input_paths, temp_files)
                    return
                await asyncio.sleep(1)

        if not steps:
            _fail_task(db, task, "AI 无法解析任务，请换个说法重试")
            _cleanup_inputs(input_paths, temp_files)
            return

        # 6. plan 落库 + 兼容单步字段
        task.plan = json.dumps({"steps": steps}, ensure_ascii=False)
        if len(steps) == 1:
            task.operation_type = steps[0].get("operation")
            task.ai_params = json.dumps(steps[0].get("params", {}), ensure_ascii=False)
        db.commit()

        # 7. 执行器循环：pending 队列链式执行；失败分类纠错（replan）
        pending = list(steps)
        total_steps = len(steps)
        done = 0                       # 已成功完成的步数（用于 current_step 展示）
        chain_inputs = input_paths     # 第 1 步输入 = 用户上传文件
        result_path: str | None = None
        replan_count = 0

        while pending:
            # 全局超时预算检查
            if datetime.now(UTC) > deadline:
                _fail_task(db, task, "任务处理超时，请拆分后重试")
                _cleanup_inputs(input_paths, temp_files + intermediate)
                return

            step = pending[0]
            operation = step.get("operation")
            params = step.get("params", {})

            # 当前正在执行第 (done+1) 步
            task.current_step = done + 1
            db.commit()

            # 6a. build 命令序列（单个操作可展开为多条命令，如分段倒放）
            try:
                # 中间步输出命名 {task_id}_step{N}；最后一步用 task_id（=最终结果）
                is_last = len(pending) == 1
                step_prefix = task.task_id if is_last else f"{task.task_id}_step{done + 1}"
                commands, output_path, step_temp = await build_ffmpeg_command(
                    chain_inputs, settings.RESULT_DIR, step_prefix,
                    operation, params,
                )
                temp_files.extend(step_temp)
            except ValueError as e:
                # 规划类错误（参数非法/操作不适用/输入校验失败）→ replan
                if replan_count >= MAX_REPLAN_COUNT:
                    _fail_task(db, task, f"任务规划无法继续: {e}")
                    _cleanup_inputs(input_paths, temp_files + intermediate)
                    return
                replan_count += 1
                new_pending = await _try_replan(
                    db, task, provider_id, pending, 0, operation, str(e),
                    input_paths, temp_files, intermediate,
                    on_usage=_on_usage,
                )
                if new_pending is None:
                    return
                pending = new_pending
                continue

            # 记录本步全部命令（展示）
            task.ffmpeg_command = " && ".join(" ".join(c) for c in commands)
            db.commit()

            # 6b. 逐条执行命令（瞬时失败确定性重试 1 次；任一条失败则该步失败→replan）
            step_err: str | None = None
            for c in commands:
                ok, err = await run_ffmpeg(c)
                if not ok:
                    ok, err = await run_ffmpeg(c)   # 瞬时重试 1 次
                if not ok:
                    step_err = err or "文件处理失败"
                    break
            if step_err is not None:
                # 该步失败 → replan
                if replan_count >= MAX_REPLAN_COUNT:
                    _fail_task(db, task, step_err)
                    _cleanup_inputs(input_paths, temp_files + intermediate)
                    return
                replan_count += 1
                new_pending = await _try_replan(
                    db, task, provider_id, pending, 0, operation, step_err,
                    input_paths, temp_files, intermediate,
                    on_usage=_on_usage,
                )
                if new_pending is None:
                    return
                pending = new_pending
                continue

            # 6c. 本步成功
            pending.pop(0)
            done += 1
            if pending:
                # 中间输出保留供下步输入，最后统一清理
                intermediate.append(output_path)
                chain_inputs = [output_path]
            else:
                result_path = output_path

        # 8. 最终结果
        task.status = "success"
        task.result_path = result_path
        if result_path:
            task.result_size = os.path.getsize(result_path)
        task.current_step = total_steps
        task.completed_at = datetime.now(UTC)
        db.commit()

        # 9. 清理：全部输入 + 临时文件 + 中间步骤输出（统一通道）
        _cleanup_inputs(input_paths, temp_files + intermediate)

        # 10. 成功后安排结果文件 30 分钟后自动删除
        if result_path:
            await _schedule_cleanup(ctx, result_path)

    except Exception as e:
        # 兜底异常处理：标记失败 + 清理所有输入和临时/中间文件
        try:
            task = db.query(Task).filter_by(task_id=task_id).first()
            if task:
                task.status = "failed"
                task.error_message = f"系统异常: {str(e)}"
                task.completed_at = datetime.now(UTC)
                db.commit()
                inputs = _get_task_inputs(db, task)
                _cleanup_inputs([i["input_path"] for i in inputs], temp_files + intermediate)
        except Exception:
            pass
    finally:
        db.close()


async def _try_replan(
    db, task, provider_id: str, pending: list, failed_idx: int,
    failed_operation: str, error: str,
    input_paths, temp_files, intermediate,
    on_usage=None,
) -> list | None:
    """调用 AI 重规划剩余 steps。失败返回 None（已标记任务失败 + 清理）。

    Args:
        on_usage: 可选 usage 回调（计费），透传给 replan_operation

    Returns:
        list: 新的剩余 steps；None 表示 replan 失败，任务已标记 failed
    """
    try:
        new_pending = await replan_operation(
            provider_id, task.task_description, _filenames_from_task(db, task),
            pending, failed_idx, failed_operation, error,
            on_usage=on_usage,
        )
    except Exception as rerr:
        _fail_task(db, task, f"任务重规划失败: {rerr}")
        _cleanup_inputs(input_paths, temp_files + intermediate)
        return None
    if not new_pending:
        _fail_task(db, task, "AI 重规划未能给出有效步骤")
        _cleanup_inputs(input_paths, temp_files + intermediate)
        return None
    return new_pending


def _filenames_from_task(db, task: Task) -> list[str]:
    """从 task_files / task 读取文件名列表（供 replan 上下文）"""
    records = db.query(TaskFile).filter_by(task_id=task.task_id).order_by(TaskFile.seq).all()
    if records:
        return [r.original_filename for r in records]
    return [task.original_filename] if task.original_filename else []


async def cleanup_result_file(_ctx, file_path: str):
    """延迟清理结果文件（由 _schedule_cleanup 入队）"""
    _safe_remove(file_path)


# ── arq Worker 配置 ──────────────────────────────────────────────

# 从 REDIS_URL 构建 RedisSettings
_parsed = urlparse(settings.REDIS_URL)
_redis_settings = RedisSettings(
    host=_parsed.hostname or "localhost",
    port=_parsed.port or 6379,
    password=_parsed.password or None,
    database=int(_parsed.path.lstrip("/") or 0) if _parsed.path else 0,
)


class WorkerSettings:
    functions = [process_media_task, cleanup_result_file]
    redis_settings = _redis_settings
