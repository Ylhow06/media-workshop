from pydantic import BaseModel
from datetime import datetime


class TaskCreate(BaseModel):
    """提交处理任务请求"""
    file_id: str
    description: str
    original_filename: str = ""


class TaskStatusResponse(BaseModel):
    """任务状态查询响应（处理中）"""
    task_id: str
    status: str
    stage: str | None = None
    created_at: datetime | None = None


class TaskDetailResponse(BaseModel):
    """任务详情响应（成功/失败）"""
    task_id: str
    status: str
    original_filename: str | None = None
    task_description: str | None = None
    operation_type: str | None = None
    ai_params: dict | None = None
    ffmpeg_command: str | None = None
    error_message: str | None = None
    result_size: int | None = None
    result_ext: str | None = None
    result_expired: bool = False
    created_at: datetime | None = None
    completed_at: datetime | None = None


class TaskListItem(BaseModel):
    """历史任务列表中的单条记录"""
    task_id: str
    original_filename: str
    task_description: str
    status: str
    operation_type: str | None = None
    file_size: int | None = None
    result_size: int | None = None
    result_ext: str | None = None
    result_expired: bool = False
    created_at: datetime | None = None


class TaskListResponse(BaseModel):
    """历史任务列表分页响应"""
    items: list[TaskListItem]
    total: int
    page: int
    page_size: int


class TaskCreateResponse(BaseModel):
    """任务提交成功响应"""
    task_id: str
    status: str
