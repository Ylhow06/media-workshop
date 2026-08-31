import os
import uuid
import aiofiles
from fastapi import APIRouter, UploadFile, File, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel

from app.config import settings
from app.database import get_db
from app.models.user import User
from app.models.task_file import TaskFile
from app.middleware.jwt_auth import get_current_user

router = APIRouter(prefix="/api/upload", tags=["文件上传"])

# 文件类型分类
VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".flv", ".wmv", ".webm"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".aac", ".flac", ".ogg", ".wma", ".m4a"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}  # v1.2.0 新增
SUBTITLE_EXTENSIONS = {".srt", ".ass"}                 # v1.2.3 新增


class UploadResponse(BaseModel):
    file_id: str
    original_filename: str
    file_size: int
    input_path: str
    kind: str = "video"  # v1.2.0 新增：返回文件类型，供前端展示


# v1.2.0：按扩展名映射大小上限
_MAX_SIZE_MB_BY_EXT: dict[str, int] = {
    **{e: settings.MAX_VIDEO_SIZE_MB for e in VIDEO_EXTENSIONS},
    **{e: settings.MAX_AUDIO_SIZE_MB for e in AUDIO_EXTENSIONS},
    **{e: settings.MAX_IMAGE_SIZE_MB for e in IMAGE_EXTENSIONS},
    **{e: settings.MAX_SUBTITLE_SIZE_MB for e in SUBTITLE_EXTENSIONS},  # v1.2.3
}

# v1.2.0：按扩展名映射文件类型
_KIND_BY_EXT: dict[str, str] = {
    **{e: "video" for e in VIDEO_EXTENSIONS},
    **{e: "audio" for e in AUDIO_EXTENSIONS},
    **{e: "image" for e in IMAGE_EXTENSIONS},
    **{e: "subtitle" for e in SUBTITLE_EXTENSIONS},  # v1.2.3
}


@router.post("", response_model=UploadResponse)
async def upload_file(
    file: UploadFile = File(...),
    _user: User = Depends(get_current_user),
):
    """上传音视频/图片文件，校验大小后保存到 uploads 目录"""
    # 1. 校验扩展名
    _, ext = os.path.splitext(file.filename or "")
    ext = ext.lower()

    if ext not in VIDEO_EXTENSIONS and ext not in AUDIO_EXTENSIONS and ext not in IMAGE_EXTENSIONS and ext not in SUBTITLE_EXTENSIONS:
        all_exts = sorted(VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | IMAGE_EXTENSIONS | SUBTITLE_EXTENSIONS)
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件格式: {ext}，支持的格式: {', '.join(all_exts)}",
        )

    # 2. 读取文件内容并校验大小
    content = await file.read()
    file_size = len(content)
    max_mb = _MAX_SIZE_MB_BY_EXT.get(ext, 0)
    max_bytes = max_mb * 1024 * 1024

    if file_size > max_bytes:
        kind_label = ("视频" if ext in VIDEO_EXTENSIONS
                      else "音频" if ext in AUDIO_EXTENSIONS
                      else "图片" if ext in IMAGE_EXTENSIONS
                      else "字幕")
        raise HTTPException(
            status_code=413,
            detail=f"文件大小超过限制（{kind_label}≤{max_mb}MB）",
        )

    # 3. 保存文件
    file_id = uuid.uuid4().hex
    safe_filename = f"{file_id}{ext}"
    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    input_path = os.path.join(settings.UPLOAD_DIR, safe_filename)

    async with aiofiles.open(input_path, "wb") as f:
        await f.write(content)

    return UploadResponse(
        file_id=file_id,
        original_filename=file.filename or safe_filename,
        file_size=file_size,
        input_path=input_path,
        kind=_KIND_BY_EXT.get(ext, "video"),
    )


@router.delete("/{file_id}")
async def delete_uploaded_file(
    file_id: str,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """删除已上传但尚未创建任务的文件。

    用途：前端串行上传多文件时，若中途某个文件上传失败，任务未创建，
    需主动清理前面已成功上传的文件，避免产生孤儿文件（等 cleanup 兜底）。
    已创建任务引用的文件不允许删除（由 process_task 统一清理）。
    """
    # 1. 定位文件
    matches = [f for f in os.listdir(settings.UPLOAD_DIR) if f.startswith(file_id)]
    if not matches:
        raise HTTPException(status_code=404, detail="文件不存在或已过期")
    input_path = os.path.join(settings.UPLOAD_DIR, matches[0])

    # 2. 已被任务引用 → 不允许删（任务会自己清理）
    referenced = db.query(TaskFile).filter_by(file_id=file_id).first()
    if referenced:
        raise HTTPException(status_code=400, detail="文件已被任务引用，无法删除")

    # 3. 删除文件
    os.remove(input_path)
    return {"detail": "删除成功"}
