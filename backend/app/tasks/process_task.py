"""arq 异步任务：AI 分析 → FFmpeg 处理 → 更新任务状态"""

import asyncio
import json
import os
from datetime import datetime
from urllib.parse import urlparse

from arq.connections import RedisSettings

from app.config import settings
from app.database import SessionLocal
from app.models.task import Task
from app.models.api_key import APIKey
from app.services.encryption_service import decrypt
from app.services.deepseek_service import get_operation_params, UNSUPPORTED_MESSAGE
from app.services.ffmpeg_service import build_ffmpeg_command, run_ffmpeg


async def process_media_task(ctx, task_id: str):
    """arq 异步任务：AI 分析 → FFmpeg 处理 → 更新任务状态"""
    db = SessionLocal()
    try:
        # 1. 查询任务记录
        task = db.query(Task).filter_by(task_id=task_id).first()
        if not task:
            return

        # 2. 获取并解密 API Key
        api_key_record = db.query(APIKey).filter_by(user_id=task.user_id).first()
        if not api_key_record:
            task.status = "failed"
            task.error_message = "API Key 未配置"
            task.completed_at = datetime.utcnow()
            db.commit()
            return

        api_key = decrypt(api_key_record.encrypted_key)

        # 3. 更新状态 → processing
        task.status = "processing"
        db.commit()

        # 4. DeepSeek Function Calling（失败重试 1 次）
        operation = None
        params = None
        for attempt in range(2):
            try:
                operation, params = await get_operation_params(
                    api_key, task.task_description, task.original_filename
                )
                break
            except Exception as e:
                if attempt == 1:
                    task.status = "failed"
                    task.error_message = f"AI 服务暂时不可用: {str(e)}"
                    task.completed_at = datetime.utcnow()
                    db.commit()
                    return
                await asyncio.sleep(1)

        # 5. 保存 AI 分析结果
        task.operation_type = operation
        task.ai_params = json.dumps(params, ensure_ascii=False)
        db.commit()

        # 6. 拼装 FFmpeg 命令
        try:
            cmd, output_path = build_ffmpeg_command(
                task.input_path,
                settings.RESULT_DIR,
                task.task_id,
                operation,
                params,
            )
        except ValueError as e:
            task.status = "failed"
            task.error_message = str(e)
            task.completed_at = datetime.utcnow()
            db.commit()
            return

        task.ffmpeg_command = " ".join(cmd)
        db.commit()

        # 7. 执行 FFmpeg
        success, error = await run_ffmpeg(cmd)

        # 8. 更新最终结果
        if success:
            task.status = "success"
            task.result_path = output_path
            task.result_size = os.path.getsize(output_path)
        else:
            task.status = "failed"
            task.error_message = error

        task.completed_at = datetime.utcnow()
        db.commit()

    except Exception as e:
        # 兜底异常处理
        try:
            task = db.query(Task).filter_by(task_id=task_id).first()
            if task:
                task.status = "failed"
                task.error_message = f"系统异常: {str(e)}"
                task.completed_at = datetime.utcnow()
                db.commit()
        except Exception:
            pass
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
    functions = [process_media_task]
    redis_settings = _redis_settings
    max_jobs = settings.FFMPEG_CONCURRENCY  # concurrency = 1，串行处理
