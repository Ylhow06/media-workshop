import json
import os
import uuid
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.user import User
from app.models.task import Task
from app.models.api_key import APIKey
from app.schemas.task import (
    TaskCreate,
    TaskDetailResponse,
    TaskListItem,
    TaskListResponse,
    TaskCreateResponse,
)
from app.middleware.jwt_auth import get_current_user, require_agreement
from app.tasks import get_arq_pool


def _sanitize_ffmpeg(cmd: str | None, input_path: str | None, result_path: str | None) -> str | None:
    """将 ffmpeg 命令中的实际文件路径替换为 input/output/watermark 占位符"""
    if not cmd:
        return None
    if input_path:
        cmd = cmd.replace(input_path, "input")
    if result_path:
        cmd = cmd.replace(result_path, "output")
        # 同时脱敏水印临时 PNG 路径（PIL+overlay 方案生成）
        wm_path = result_path.replace(".mp4", "_wm.png")
        cmd = cmd.replace(wm_path, "watermark")
    return cmd


def _get_result_ext(task: Task) -> str | None:
    """从结果文件路径解析扩展名（不含点），供前端区分视频/音频以选择保存方式"""
    if not task.result_path:
        return None
    return os.path.splitext(task.result_path)[1].lstrip(".").lower() or None


router = APIRouter(prefix="/api/tasks", tags=["任务管理"])


@router.post("", response_model=TaskCreateResponse, status_code=201)
async def create_task(
    req: TaskCreate,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """提交处理任务 — 校验 API Key → 创建任务记录 → 入队 arq"""
    # 1. 检查是否配置了 API Key 及服务可用性（v1.1.3：支持双模型）
    api_key_record = db.query(APIKey).filter_by(user_id=user.id).first()
    service_mode = api_key_record.service_mode if api_key_record else None
    if service_mode is None:
        service_mode = "deepseek" if api_key_record else "agnes"

    if service_mode == "deepseek":
        if not api_key_record or not api_key_record.encrypted_key:
            raise HTTPException(
                status_code=400,
                detail="请先在'我的'页面配置 API Key",
            )
    elif service_mode == "agnes":
        if not settings.has_agnes_key:
            raise HTTPException(
                status_code=503,
                detail="免费模型服务暂未开放，请联系管理员",
            )
    else:
        raise HTTPException(
            status_code=500,
            detail="服务配置异常",
        )

    # 2. 校验上传文件是否存在
    test_files = [
        f for f in os.listdir(settings.UPLOAD_DIR)
        if f.startswith(req.file_id)
    ]
    if not test_files:
        raise HTTPException(status_code=400, detail="上传文件不存在或已过期，请重新上传")

    matched_file = test_files[0]
    input_path = os.path.join(settings.UPLOAD_DIR, matched_file)
    file_size = os.path.getsize(input_path)

    # 3. 创建任务记录
    task_id = uuid.uuid4().hex
    task = Task(
        user_id=user.id,
        task_id=task_id,
        original_filename=req.original_filename or matched_file,
        file_size=file_size,
        input_path=input_path,
        task_description=req.description,
        status="pending",
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    # 4. 入队 arq 异步任务
    pool = await get_arq_pool()
    if pool:
        await pool.enqueue_job("process_media_task", task_id)

    return TaskCreateResponse(task_id=task_id, status="pending")


@router.get("", response_model=TaskListResponse)
async def list_tasks(
    file_filter: str = Query(default="all", alias="filter", description="筛选: all/video/audio"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """获取历史任务列表（分页 + 筛选）"""
    query = db.query(Task).filter(Task.user_id == user.id)

    # 按文件类型筛选
    if file_filter == "video":
        query = query.filter(Task.original_filename.like("%.mp4%") |
                            Task.original_filename.like("%.avi%") |
                            Task.original_filename.like("%.mov%") |
                            Task.original_filename.like("%.mkv%") |
                            Task.original_filename.like("%.flv%") |
                            Task.original_filename.like("%.wmv%") |
                            Task.original_filename.like("%.webm%"))
    elif file_filter == "audio":
        query = query.filter(Task.original_filename.like("%.mp3%") |
                            Task.original_filename.like("%.wav%") |
                            Task.original_filename.like("%.aac%") |
                            Task.original_filename.like("%.flac%") |
                            Task.original_filename.like("%.ogg%") |
                            Task.original_filename.like("%.wma%") |
                            Task.original_filename.like("%.m4a%"))

    total = query.count()
    tasks = cast(
        list[Task],
        query.order_by(Task.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all(),
    )

    items = [
        TaskListItem(
            task_id=t.task_id,
            original_filename=t.original_filename,
            task_description=t.task_description,
            status=t.status,
            operation_type=t.operation_type,
            file_size=t.file_size,
            result_size=t.result_size,
            result_ext=_get_result_ext(t),
            result_expired=(t.status == "success" and t.result_path and not os.path.isfile(t.result_path)),
            created_at=t.created_at,
        )
        for t in tasks
    ]

    return TaskListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{task_id}")
async def get_task(
    task_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """查询单个任务状态/详情"""
    task = cast(Task | None, db.query(Task).filter_by(task_id=task_id).first())
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    # 权限校验：只能查自己的任务
    if task.user_id != user.id:
        raise HTTPException(status_code=404, detail="任务不存在")

    ai_params = None
    if task.ai_params:
        try:
            ai_params = json.loads(task.ai_params)
        except json.JSONDecodeError:
            ai_params = task.ai_params

    # 脱敏 ffmpeg 命令，替换文件路径为 input/output
    display_cmd = _sanitize_ffmpeg(task.ffmpeg_command, task.input_path, task.result_path)

    return TaskDetailResponse(
        task_id=task.task_id,
        status=task.status,
        original_filename=task.original_filename,
        task_description=task.task_description,
        operation_type=task.operation_type,
        ai_params=ai_params,
        ffmpeg_command=display_cmd,
        error_message=task.error_message,
        result_size=task.result_size,
        result_ext=_get_result_ext(task),
        result_expired=(task.status == "success" and task.result_path and not os.path.isfile(task.result_path)),
        created_at=task.created_at,
        completed_at=task.completed_at,
    )


@router.delete("/{task_id}")
async def delete_task(
    task_id: str,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """删除任务记录（只能删除自己的任务）"""
    task = db.query(Task).filter_by(task_id=task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    if task.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权删除此任务")

    if task.status not in ("success", "failed"):
        raise HTTPException(status_code=400, detail="任务处理中，无法删除")

    db.delete(task)
    db.commit()
    return {"detail": "删除成功"}
