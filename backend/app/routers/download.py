import os

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User
from app.models.task import Task
from app.middleware.jwt_auth import get_current_user

router = APIRouter(prefix="/api/download", tags=["文件下载"])


@router.get("/{task_id}")
async def download_result(
    task_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """下载处理完成的结果文件"""
    task = db.query(Task).filter_by(task_id=task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    # 权限校验
    if task.user_id != user.id:
        raise HTTPException(status_code=404, detail="任务不存在")

    # 只有成功状态的任务才能下载
    if task.status != "success":
        raise HTTPException(status_code=404, detail="结果文件不存在或尚未处理完成")

    if not task.result_path:
        raise HTTPException(status_code=404, detail="结果文件不存在或尚未处理完成")

    if not os.path.isfile(task.result_path):
        raise HTTPException(status_code=404, detail="文件已被清理，结果文件仅保留30分钟")

    # 确定 Content-Type
    _, ext = os.path.splitext(task.result_path)
    ext = ext.lower()
    media_types = {
        ".mp4": "video/mp4",
        ".mp3": "audio/mpeg",
        ".avi": "video/x-msvideo",
        ".mov": "video/quicktime",
        ".mkv": "video/x-matroska",
        ".wav": "audio/wav",
        ".aac": "audio/aac",
        ".flac": "audio/flac",
    }
    media_type = media_types.get(ext, "application/octet-stream")

    return FileResponse(
        path=task.result_path,
        filename=task.original_filename or f"{task_id}{ext}",
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{task.original_filename or task_id + ext}"',
        },
    )
