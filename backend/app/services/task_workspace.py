"""任务工作目录与文件清理（v1.3.1 S5 收口）。

从 `tasks/process_task.py` 迁出，统一管理：
- 结果文件保留期（30 分钟，之后延迟清理入队）
- 文件/目录的安全删除（忽略异常，记日志）
- 任务中间产物目录 `RESULT_DIR/{task_id}` 的推导与整体清理
- 输入文件 + 临时文件（concat 列表、水印 PNG 等）的逐路径清理
- 结果文件的延迟清理入队（arq）

命名与行为与 v1.3.0 `process_task` 内实现逐字一致（行为冻结）；S4 执行器独立后将由
executor / 任务入口共同使用。
"""

import logging
import os
import shutil

from app.config import settings

logger = logging.getLogger(__name__)

# 结果文件保留时长（30 分钟），到时由 arq 延迟任务删除
RESULT_RETENTION_SECONDS = 30 * 60


def safe_remove(path: str):
    """安全删除文件，忽略异常"""
    try:
        if path and os.path.isfile(path):
            os.remove(path)
            logger.info("已删除文件: %s", path)
    except Exception as e:
        logger.warning("删除文件失败 %s: %s", path, e)


def workdir_for_task(task_id: str) -> str:
    """任务中间产物目录（RESULT_DIR/{task_id}），供中间步骤输出存放。"""
    return os.path.join(settings.RESULT_DIR, task_id)


def cleanup_inputs(input_paths: list[str], temp_files: list[str]):
    """统一清理：全部输入文件 + 临时文件（concat 列表、水印 PNG、中间段等）"""
    for p in input_paths:
        safe_remove(p)
    for tf in temp_files:
        safe_remove(tf)


def cleanup_workdir(workdir: str | None):
    """删除任务中间产物目录 RESULT_DIR/{task_id}/（含子目录递归）。"""
    if not workdir:
        return
    try:
        if os.path.isdir(workdir):
            shutil.rmtree(workdir, ignore_errors=True)
            logger.info("已删除中间产物目录: %s", workdir)
    except Exception as e:
        logger.warning("删除中间产物目录失败 %s: %s", workdir, e)


async def schedule_cleanup(ctx, path: str):
    """入队延迟清理任务（RESULT_RETENTION_SECONDS 后执行）"""
    try:
        await ctx["redis"].enqueue_job(
            "cleanup_result_file", path,
            _defer_by=RESULT_RETENTION_SECONDS,
        )
        logger.info("已安排 %ss 后清理: %s", RESULT_RETENTION_SECONDS, path)
    except Exception as e:
        logger.warning("安排清理任务失败 %s: %s", path, e)
