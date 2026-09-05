from pydantic import BaseModel, Field
from datetime import datetime


class TaskCreate(BaseModel):
    """提交处理任务请求（v1.2.0：file_ids 数组，兼容单 file_id）"""
    file_id: str | None = None          # v1.1.3 兼容，单文件时可用
    file_ids: list[str] | None = None   # v1.2.0 新增，多文件
    description: str
    original_filename: str = ""
    preview_plan: list[dict] | None = None   # v1.3：预检确认的步骤 [{operation, params, sources}]


class TaskFileInfo(BaseModel):
    """任务输入文件信息（v1.2.0 新增）"""
    seq: int
    original_filename: str
    file_size: int
    kind: str


class TaskStatusResponse(BaseModel):
    """任务状态查询响应（处理中）"""
    task_id: str
    status: str
    stage: str | None = None
    created_at: datetime | None = None


class TaskReuseCreate(BaseModel):
    """继续处理：复用旧任务结果文件创建新任务（v1.2.4 新增）"""
    description: str
    file_ids: list[str] | None = None   # 可选：继续处理后新增上传的文件
    preview_plan: list[dict] | None = None   # v1.3.0：预检确认快照，语义同 TaskCreate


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
    result_filename: str | None = None   # v1.2.4 新增：结果文件名（仅 basename）
    result_expired: bool = False
    created_at: datetime | None = None
    completed_at: datetime | None = None
    files: list[TaskFileInfo] | None = None   # v1.2.0 新增：输入文件列表
    # v1.3 新增：管线进度（plan 多步时）
    current_step: int | None = None   # 当前执行到第几步（1 起）
    total_steps: int | None = None    # plan 总步数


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
    result_filename: str | None = None   # v1.2.4 新增：结果文件名（仅 basename）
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


# ═══════════ 阶段6：预检澄清（不创建真实任务） ═══════════

class TaskPreviewRequest(BaseModel):
    """执行前预检请求（阶段6）"""
    description: str
    # v1.3：预检前先上传，携带已上传文件 id（多文件），供 LLM 读到真实文件名/类型
    file_ids: list[str] = Field(default_factory=list)
    clarify_history: list[dict] | None = None   # 前端追加的澄清上下文


class PreviewQuestion(BaseModel):
    """预检需澄清的问题（前端渲染用）"""
    key: str
    question: str
    input: str = "text"                       # text | select
    options: list[str] | None = None          # select 时的候选项


class PreviewStep(BaseModel):
    """预检返回的可规划步骤（底层 operation，含 sources 供确认后回传）"""
    operation: str
    params: dict = {}
    sources: list[dict] | None = None   # v1.3.0：规范化 [{role, ref}]，顺序即输入顺序
    describe: str | None = None         # v1.3.0(C)：自然语言步骤描述（前端展示用）


class TaskPreviewPlan(BaseModel):
    """预检：可直接规划"""
    type: str = "plan"
    steps: list[PreviewStep]


class TaskPreviewClarify(BaseModel):
    """预检：需澄清"""
    type: str = "clarify"
    questions: list[PreviewQuestion]


# 用 discriminated union 表达 plan/clarify 两种结果
TaskPreviewResponse = TaskPreviewPlan | TaskPreviewClarify
