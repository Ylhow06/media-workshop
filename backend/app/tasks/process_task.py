"""arq 异步任务入口：读任务 → 取 plan → 执行 → 终局清理。

执行循环在 services/executor.py；本文件只保留编排主干：
1. session 生命周期与任务状态终局写入
2. 输入文件读取（task_files 全量 / 单文件兼容）
3. 选模型（含积分降级）+ 计费回调装配
4. 取 plan：优先「预检确认快照」，无/校验失败回退 AI 拆解
5. 调 executor.execute_plan 执行；成功/失败统一终结清理，成功后延迟清理入队
6. 兜底异常 → 标记 failed + 清理
"""

import asyncio
import logging
from datetime import datetime, UTC, timedelta
from urllib.parse import urlparse

from arq import cron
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

# arq worker 独立启动时不经过 main.py 的 configure_logging，此处兜底配置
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


def _finalize_failure(db, task_id: str, message: str, temp_files: list[str]):
    """兜底终局：置任务 failed + 清理输入/临时文件与中间产物目录。

    供「意外异常」与「协程被取消（arq 超时/worker 停机）」两条路径复用。
    全程同步、不抛异常：取消路径下调用方还需继续 re-raise CancelledError。
    """
    try:
        db.rollback()   # 清掉可能中断在半途的事务，保证后续写入可用
    except Exception:
        pass
    try:
        task = db.query(Task).filter_by(task_id=task_id).first()
        if task is None:
            return
        # 不覆盖已终态（如成功后被取消：结果文件须保留）
        if task.status not in ("success", "failed"):
            task.status = "failed"
            task.error_message = message
            task.completed_at = datetime.now(UTC)
            db.commit()
        _cleanup_inputs([i["input_path"] for i in _get_task_inputs(db, task)], temp_files)
        _cleanup_workdir(_step_workdir(task_id))
    except Exception:
        logger.exception("task %s 兜底终局处理失败", task_id)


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
        # 上传文件 kind 列表（供 sources role 强校验）
        upload_kinds = [i.get("kind") or detect_kind(i["input_path"]) for i in inputs]

        # 解析模型 provider（统一含积分闸门；None 无可用模型）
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

        # 计费回调（每次 LLM 调用返回 usage 后扣分；计费失败只记日志，不阻断任务）
        on_usage = credit_service.make_usage_hook(
            db, task.user_id, provider_spec, task_id=task.task_id
        )

        # 获取 plan：优先采用 create 阶段落库的「预检确认快照」；
        # 无快照或快照校验失败 → 回退 AI 拆解（瞬时失败重试 1 次）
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

        # plan 落库 + 兼容单步字段（幂等重写）
        store_plan(task, steps)
        db.commit()

        # 执行器循环（executor 独立）
        workdir = _step_workdir(task.task_id)
        result = await execute_plan(
            db=db, task=task, steps=steps, provider_id=provider_id,
            input_paths=input_paths, upload_kinds=upload_kinds,
            workdir=workdir, temp_files=temp_files,
            on_usage=on_usage, deadline=deadline,
        )

        # 终局清理（成功/失败统一：输入 + 临时 + 中间产物目录；结果文件保留）
        _cleanup_inputs(input_paths, temp_files)
        _cleanup_workdir(workdir)

        # 成功后安排结果文件 30 分钟后自动删除
        if result.ok and result.result_path:
            await _schedule_cleanup(ctx, result.result_path)

    except asyncio.CancelledError:
        # arq 到点取消（job_timeout）/ worker 停机：CancelledError 继承 BaseException，
        # 不会进入下面的 except Exception；不落库则任务永远停在 processing。
        logger.warning(
            "task %s 被取消（超时或 worker 停机），标记失败并清理", task_id
        )
        _finalize_failure(db, task_id, "任务处理超时被中断，请重试", temp_files)
        raise
    except Exception as e:
        logger.exception("task %s 处理异常（已标记失败）: %s", task_id, e)
        _finalize_failure(db, task_id, f"系统异常: {str(e)}", temp_files)
    finally:
        db.close()


async def cleanup_result_file(_ctx, file_path: str):
    """延迟清理结果文件（由 task_workspace.schedule_cleanup 入队）"""
    _safe_remove(file_path)


# 僵死任务判定阈值：超过执行器全局预算 + 缓冲仍未见终态，视为 worker 已被强杀
STALE_TASK_SECONDS = settings.TASK_TOTAL_TIMEOUT_SECONDS + 600


def _is_stale(created_at: datetime | None, threshold: datetime) -> bool:
    """created_at < threshold（兼容 SQLite 读出的 naive 与写入时的 aware 值）"""
    if created_at is None:
        return False
    if created_at.tzinfo is None:
        return created_at < threshold
    return created_at < threshold.replace(tzinfo=UTC)


async def reconcile_stale_tasks(_ctx):
    """定时兜底：回收僵死的 pending/processing 任务。

    arq 超时取消已由 process_media_task 自行落库；本任务只处理进程被 SIGKILL /
    宿主机宕机等**没有异常处理机会**的场景——否则任务会永久停留在「处理中」，
    前端无限轮询。
    """
    db = SessionLocal()
    try:
        threshold = datetime.now(UTC).replace(tzinfo=None)
        threshold -= timedelta(seconds=STALE_TASK_SECONDS)
        candidates = (
            db.query(Task)
            .filter(Task.status.in_(("pending", "processing")))
            .all()
        )
        stale = [t for t in candidates if _is_stale(t.created_at, threshold)]
        if not stale:
            return
        # 先落库终态再删文件：删除不可逆，需保证状态与文件不出现不一致
        paths: list[tuple[list[str], str]] = []
        for t in stale:
            t.status = "failed"
            t.error_message = "任务处理超时被中断，请重试"
            t.completed_at = datetime.now(UTC)
            paths.append(
                ([i["input_path"] for i in _get_task_inputs(db, t)], t.task_id)
            )
        db.commit()
        logger.warning("已回收 %d 个僵死任务（超过 %ds 无终态）", len(stale), STALE_TASK_SECONDS)
        for input_paths, tid in paths:
            _cleanup_inputs(input_paths, [])
            _cleanup_workdir(_step_workdir(tid))
    except Exception as e:
        logger.warning("僵死任务回收失败: %s", e)
    finally:
        db.close()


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
    # arq 默认 job_timeout=300s，会把倒放等耗时长任务在 ffmpeg 执行中直接杀掉；
    # 与执行器内部预算对齐（末尾留出终局清理缓冲）
    job_timeout = settings.TASK_TOTAL_TIMEOUT_SECONDS + 120
    # 不自动重投：输入文件已被清理，重跑必然失败，交由用户显式重试
    max_tries = 1
    keep_result = 0
    # 每 5 分钟回收一次僵死任务（worker 被强杀时无异常处理机会）
    cron_jobs = [cron(reconcile_stale_tasks, minute=set(range(0, 60, 5)))]
