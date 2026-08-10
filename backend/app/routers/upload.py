import os
import uuid
import aiofiles
from fastapi import APIRouter, UploadFile, File, Depends, HTTPException
from pydantic import BaseModel

from app.config import settings
from app.models.user import User
from app.middleware.jwt_auth import get_current_user

router = APIRouter(prefix="/api/upload", tags=["文件上传"])

# 文件类型分类
VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".flv", ".wmv", ".webm"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".aac", ".flac", ".ogg", ".wma", ".m4a"}


class UploadResponse(BaseModel):
    file_id: str
    original_filename: str
    file_size: int
    input_path: str


@router.post("", response_model=UploadResponse)
async def upload_file(
    file: UploadFile = File(...),
    _user: User = Depends(get_current_user),
):
    """上传音视频文件，校验大小后保存到 uploads 目录"""
    # 1. 校验扩展名
    _, ext = os.path.splitext(file.filename or "")
    ext = ext.lower()

    if ext not in VIDEO_EXTENSIONS and ext not in AUDIO_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件格式: {ext}，支持的格式: {', '.join(sorted(VIDEO_EXTENSIONS | AUDIO_EXTENSIONS))}",
        )

    # 2. 读取文件内容并校验大小
    content = await file.read()
    file_size = len(content)
    max_size = settings.MAX_VIDEO_SIZE_MB if ext in VIDEO_EXTENSIONS else settings.MAX_AUDIO_SIZE_MB
    max_bytes = max_size * 1024 * 1024

    if file_size > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"文件大小超过限制（{'视频' if ext in VIDEO_EXTENSIONS else '音频'}≤{max_size}MB）",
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
    )
