from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field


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
    """继续处理：以预置的基础文件副本为输入创建新任务。

    base_file_id 声明为可选而非必填：必填会让 FastAPI 直接返回 422，与接口约定的
    「缺失 → 400」不一致，故在路由里显式判空。
    """
    description: str
    base_file_id: str | None = None     # 由 POST /{task_id}/reuse/prepare 预置并返回
    file_ids: list[str] | None = None   # 可选：继续处理时新增上传的文件
    preview_plan: list[dict] | None = None   # 预检确认快照，语义同 TaskCreate


class TaskReusePrepareResponse(BaseModel):
    """继续处理的前置准备结果：旧任务结果已复制为可引用的上传文件。

    预检只认已存在于 UPLOAD_DIR 的 file_id，故把「复制结果文件」提前到预检之前，
    使继续处理与普通提交共用同一套 upN 语义——该副本即 up0，新增上传件从 up1 起。
    """
    file_id: str
    original_filename: str
    file_size: int
    kind: str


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
    """任务提交成功响应。

    effective_* 与 downgraded 回报本次实际生效的模型：积分不足或所选模型不可用时
    后端会降级到默认免费模型，用户需要知道本次真正使用的是哪个模型。
    """
    task_id: str
    status: str
    effective_provider_id: str | None = None
    effective_provider_name: str | None = None
    downgraded: bool = False


# ═══════════ 预检：执行前澄清/规划（不创建真实任务） ═══════════

class TaskPreviewRequest(BaseModel):
    """执行前预检请求"""
    description: str
    # 预检前先上传，携带已上传文件 id（多文件），供 LLM 读到真实文件名/类型
    file_ids: list[str] = Field(default_factory=list)
    clarify_history: list[dict] | None = None   # 前端追加的澄清上下文
    clarify_round: int = 0                      # 已完成的澄清轮数（首次 0，后端据此裁决上限）
    last_answers: list[dict] | None = None      # 本轮提交的答案（判定「是否提供有效信息」）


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


class TaskPreviewBase(BaseModel):
    """预检结果的公共字段。

    effective_* 与 downgraded 由路由层回填：预检本身按生效模型调用一次 LLM，
    降级与否必须让用户看见（否则用户以为在用付费模型）。
    credits_spent 为本次预检请求实际扣减的积分，前端逐轮累加后随终止提示展示。
    """
    effective_provider_id: str | None = None
    effective_provider_name: str | None = None
    downgraded: bool = False
    credits_spent: int = 0


class TaskPreviewPlan(TaskPreviewBase):
    """预检：可直接规划"""
    type: Literal["plan"] = "plan"
    steps: list[PreviewStep]


class TaskPreviewClarify(TaskPreviewBase):
    """预检：需澄清"""
    type: Literal["clarify"] = "clarify"
    questions: list[PreviewQuestion]
    clarify_round: int = 1        # 本次是第几轮澄清（1 起）
    remaining_rounds: int = 0     # 还剩几次补充机会，供前端展示进度


class TaskPreviewTerminated(TaskPreviewBase):
    """预检：无法澄清，终止本次提交

    由后端在「轮次上限」或「无效澄清」时给出，或由模型 decision=give_up 触发。
    reason 供前端区分文案来源，message 为面向用户的提示（含改写方向），
    missing 为仍缺的参数中文名（模型自拟问题可能为空列表）。
    """
    type: Literal["terminated"] = "terminated"
    reason: Literal["clarify_limit", "invalid_answers", "give_up"]
    message: str
    missing: list[str] = []


# 用 discriminated union 表达预检结果：type 必须声明为 Literal，否则多个成员
# 共享 type 字段时 Pydantic 只能按字段匹配猜测，可能选错模型。
TaskPreviewResponse = Annotated[
    TaskPreviewPlan | TaskPreviewClarify | TaskPreviewTerminated,
    Field(discriminator="type"),
]
