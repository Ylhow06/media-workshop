"""arq 异步任务：AI 分析 → FFmpeg 处理 → 更新任务状态。

v1.2.0 变更：
- 支持多文件输入（读取 task_files 子表；单文件任务回退到 tasks.input_path）
- AI 调用传文件名列表（user message 带序号文件名）
- build_ffmpeg_command 返回值改三元组 (cmd, output_path, temp_files)
- 统一清理：全部输入文件 + 临时文件（concat 列表、水印 PNG 等）
- 失败路径也清理全部输入和临时文件
"""

import asyncio
import json
import logging
import os
from datetime import datetime, UTC
from urllib.parse import urlparse

from arq.connections import RedisSettings

from app.config import settings
from app.database import SessionLocal
from app.models.api_key import APIKey
from app.models.task import Task
from app.models.task_file import TaskFile
from app.services.deepseek_service import get_operation_params as deepseek_get_params
from app.services.agnes_service import get_operation_params as agnes_get_params
from app.services.encryption_service import decrypt
from app.services.ffmpeg_service import build_ffmpeg_command, run_ffmpeg
from app.services.ffmpeg_service import _detect_kind

logger = logging.getLogger(__name__)
RESULT_RETENTION_SECONDS = 30 * 60  # 结果文件保留 30 分钟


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
    """读取任务的全部输入文件。

    - 多文件任务（v1.2.0+）：从 task_files 表读取，按 seq 排序
    - 单文件任务（v1.1.3 及之前）：从 tasks.input_path 回退
    """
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
    kind = _detect_kind(task.input_path) if task.input_path else "video"
    return [{
        "input_path": task.input_path,
        "original_filename": task.original_filename,
        "file_size": task.file_size,
        "kind": kind,
    }]


def _cleanup_inputs(input_paths: list[str], temp_files: list[str]):
    """统一清理：全部输入文件 + 临时文件（concat 列表、水印 PNG 等）"""
    for p in input_paths:
        _safe_remove(p)
    for tf in temp_files:
        _safe_remove(tf)


async def process_media_task(ctx, task_id: str):
    """arq 异步任务：AI 分析 → FFmpeg 处理 → 更新任务状态"""
    db = SessionLocal()
    # temp_files 在异常路径也需要清理，提升到外层
    temp_files: list[str] = []
    try:
        # 1. 查询任务记录
        task = db.query(Task).filter_by(task_id=task_id).first()
        if not task:
            return

        # 2. 读取全部输入文件（多文件 / 单文件兼容）
        inputs = _get_task_inputs(db, task)
        input_paths = [i["input_path"] for i in inputs]
        filenames = [i["original_filename"] for i in inputs]

        # 3. 获取用户 API Key 记录，确定服务提供方
        api_key_record = db.query(APIKey).filter_by(user_id=task.user_id).first()
        service_mode = api_key_record.service_mode if api_key_record else None
        if service_mode is None:
            service_mode = "agnes"  # v1.1.3 不存在时默认为免费模型

        if service_mode == "deepseek":
            if not api_key_record or not api_key_record.encrypted_key:
                task.status = "failed"
                task.error_message = "API Key 未配置"
                task.completed_at = datetime.now(UTC)
                db.commit()
                _cleanup_inputs(input_paths, temp_files)
                return
            ai_key = decrypt(api_key_record.encrypted_key)
            get_params = deepseek_get_params

        elif service_mode == "agnes":
            if not settings.has_agnes_key:
                task.status = "failed"
                task.error_message = "Agnes 免费模型服务暂未开放"
                task.completed_at = datetime.now(UTC)
                db.commit()
                _cleanup_inputs(input_paths, temp_files)
                return
            ai_key = settings.AGNES_API_KEY
            get_params = agnes_get_params

        else:
            task.status = "failed"
            task.error_message = f"未知的服务模式: {service_mode}"
            task.completed_at = datetime.now(UTC)
            db.commit()
            _cleanup_inputs(input_paths, temp_files)
            return

        # 4. 更新状态 → processing
        task.status = "processing"
        db.commit()

        # 5. AI Function Calling（失败重试 1 次，传文件名列表）
        operation = None
        params = None
        for attempt in range(2):
            try:
                operation, params = await get_params(
                    ai_key, task.task_description, filenames
                )
                break
            except Exception as e:
                if attempt == 1:
                    task.status = "failed"
                    task.error_message = f"AI 服务暂时不可用: {str(e)}"
                    task.completed_at = datetime.now(UTC)
                    db.commit()
                    _cleanup_inputs(input_paths, temp_files)
                    return
                await asyncio.sleep(1)

        # 6. 保存 AI 分析结果
        task.operation_type = operation
        task.ai_params = json.dumps(params, ensure_ascii=False)
        db.commit()

        # 7. 拼装 FFmpeg 命令（三元组：cmd, output_path, temp_files）
        try:
            cmd, output_path, temp_files = await build_ffmpeg_command(
                input_paths,
                settings.RESULT_DIR,
                task.task_id,
                operation,
                params,
            )
        except ValueError as e:
            task.status = "failed"
            task.error_message = str(e)
            task.completed_at = datetime.now(UTC)
            db.commit()
            _cleanup_inputs(input_paths, temp_files)
            return

        task.ffmpeg_command = " ".join(cmd)
        task.result_path = output_path
        db.commit()

        # 8. 执行 FFmpeg
        success, error = await run_ffmpeg(cmd)

        # 9. 更新最终结果
        if success:
            task.status = "success"
            task.result_size = os.path.getsize(output_path)
        else:
            task.status = "failed"
            task.error_message = error

        task.completed_at = datetime.now(UTC)
        db.commit()

        # 10. 清理：全部输入文件 + 临时文件（统一通道，不再有特判）
        _cleanup_inputs(input_paths, temp_files)

        # 11. 成功后安排结果文件 30 分钟后自动删除
        if success:
            await _schedule_cleanup(ctx, output_path)

    except Exception as e:
        # 兜底异常处理：标记失败 + 清理所有输入和临时文件
        try:
            task = db.query(Task).filter_by(task_id=task_id).first()
            if task:
                task.status = "failed"
                task.error_message = f"系统异常: {str(e)}"
                task.completed_at = datetime.now(UTC)
                db.commit()
                # 重新读取输入路径用于清理
                inputs = _get_task_inputs(db, task)
                _cleanup_inputs([i["input_path"] for i in inputs], temp_files)
        except Exception:
            pass
    finally:
        db.close()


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
    max_jobs = settings.FFMPEG_CONCURRENCY  # concurrency = 1，串行处理
