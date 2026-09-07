"""arq 异步任务入口（v1.3.1 S4 瘦身）：读任务 → 取 plan → 执行 → 终局清理。

v1.3（阶段3）引入管线编排；v1.3.1 S4 起执行循环迁至 `services/executor.py`，
本文件只保留**编排主干**：
1. session 生命周期与任务状态终局写入
2. 输入文件读取（task_files 全量 / 单文件兼容）
3. 选模型（provider_resolver，含积分降级）+ 计费回调装配（credit_service.make_usage_hook）
4. 取 plan：优先「预检确认快照」（plan_store），无/校验失败回退 AI 拆解
5. 调 `executor.execute_plan` 执行；成功/失败统一终结清理，成功后延迟清理入队
6. 兜底异常 → 标记 failed + 清理

执行器细节（sources 解析 / build / run / replan / 超时预算 / ffmpeg_command 累积）见 executor。
"""

import asyncio
import logging
from datetime import datetime, UTC, timedelta
from urllib.parse import urlparse

from arq.connections import RedisSettings

from app.config import configure_logging, settings
from app.database import SessionLocal
from app.models.task import Task
from app.models.task_file import TaskFile
from app.models.user import User
from app.services import credit_service
from app.services.executor import execute_plan
from app.services.ffmpeg_service import detect_kind
from app.services.plan_store import load_steps as _load_confirmed_steps
from app.services.plan_store import store_plan, validate_steps as _validate_confirmed_steps
from app.services.planner import plan_operation
from app.services.provider_resolver import resolve_for_call
from app.services.task_workspace import (
    cleanup_inputs as _cleanup_inputs,
    cleanup_workdir as _cleanup_workdir,
    safe_remove as _safe_remove,
    schedule_cleanup as _schedule_cleanup,
    workdir_for_task as _step_workdir,
)

logger = logging.getLogger(__name__)

# arq worker 独立启动（`arq app.tasks.process_task.WorkerSettings`）不经过 main.py 的
# configure_logging；此处兜底配置（读取 settings.LOG_LEVEL），保证任务执行 / LLM 调用
# 日志在 worker 侧可观测。root 已有 handler（如 FastAPI 进程内）时不重复配置。
if not logging.getLogger().handlers:
    configure_logging()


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


def _fail_task(db, task: Task, message: str):
    """标记任务失败并落 completed_at"""
    task.status = "failed"
    task.error_message = message
    task.completed_at = datetime.now(UTC)
    db.commit()


async def process_media_task(ctx, task_id: str):
    """arq 异步任务：读任务 → 取 plan（确认快照/AI） → execute_plan → 终局清理"""
    db = SessionLocal()
    temp_files: list[str] = []       # 临时文件（executor 原地累积，供终局清理）
    workdir: str | None = None       # 中间产物目录 RESULT_DIR/{task_id}（进入执行器前为 None）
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
        # 2b. 上传文件 kind 列表（供 sources role 强校验 / 确认快照校验）
        upload_kinds = [i.get("kind") or detect_kind(i["input_path"]) for i in inputs]

        # 3. 解析模型 provider（唯一入口 provider_resolver：统一含积分闸门 F2；None 无可用模型）
        provider_spec = resolve_for_call(
            db.query(User).filter_by(id=task.user_id).first()
        )
        if provider_spec is None:
            _fail_task(db, task, "AI 服务暂不可用，请稍后再试")
            _cleanup_inputs(input_paths, temp_files)
            return
        provider_id = provider_spec.provider_id

        # 4. 状态 → processing
        task.status = "processing"
        task.current_step = 0
        db.commit()

        # 4b. 计费回调（唯一入口 credit_service.make_usage_hook）：
        #     每次 LLM 调用（plan/replan）返回 usage 后按 usage×credit_multiplier 扣分；
        #     计费失败只记日志，不阻断任务主流程。
        on_usage = credit_service.make_usage_hook(
            db, task.user_id, provider_spec, task_id=task.task_id
        )

        # 5. 获取 plan：优先采用 create 阶段落库的「预检确认快照」（v1.3）。
        #    无快照或快照校验失败 → 回退 AI 拆解（瞬时失败重试 1 次）
        steps = _load_confirmed_steps(task)
        if steps is not None:
            try:
                _validate_confirmed_steps(steps, input_paths, upload_kinds)
                logger.info("task %s 采用预检确认快照（%d 步）", task.task_id, len(steps))
            except ValueError as e:
                logger.warning(
                    "task %s 预检确认快照校验失败，回退 AI 拆解: %s", task.task_id, e
                )
                steps = None
                task.plan = None
                db.commit()

        if steps is None:
            for attempt in range(2):
                try:
                    steps = await plan_operation(
                        provider_id, task.task_description, filenames, on_usage=on_usage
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

        # 6. plan 落库 + 兼容单步字段（plan_store.store_plan；确认快照已在 create 阶段落库，此处幂等重写）
        store_plan(task, steps)
        db.commit()

        # 7. 执行器循环（executor 独立；终结失败 task 已置 failed，成功已置 success）
        workdir = _step_workdir(task.task_id)
        result = await execute_plan(
            db=db, task=task, steps=steps, provider_id=provider_id,
            input_paths=input_paths, upload_kinds=upload_kinds,
            workdir=workdir, temp_files=temp_files,
            on_usage=on_usage, deadline=deadline,
        )

        # 9. 终局清理（成功/失败统一：输入 + 临时 + 中间产物目录；结果文件保留）
        _cleanup_inputs(input_paths, temp_files)
        _cleanup_workdir(workdir)

        # 10. 成功后安排结果文件 30 分钟后自动删除
        if result.ok and result.result_path:
            await _schedule_cleanup(ctx, result.result_path)

    except Exception as e:
        # 兜底异常处理：标记失败 + 清理所有输入和临时/中间文件
        logger.exception("task %s 处理异常（已标记失败）: %s", task_id, e)
        try:
            task = db.query(Task).filter_by(task_id=task_id).first()
            if task:
                task.status = "failed"
                task.error_message = f"系统异常: {str(e)}"
                task.completed_at = datetime.now(UTC)
                db.commit()
                inputs = _get_task_inputs(db, task)
                _cleanup_inputs([i["input_path"] for i in inputs], temp_files)
                _cleanup_workdir(workdir)
        except Exception:
            pass
    finally:
        db.close()


async def cleanup_result_file(_ctx, file_path: str):
    """延迟清理结果文件（由 task_workspace.schedule_cleanup 入队）"""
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
