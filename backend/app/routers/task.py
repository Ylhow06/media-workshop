import json
import os
import shutil
import uuid
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.user import User
from app.models.task import Task
from app.models.task_file import TaskFile
from app.schemas.task import (
    TaskCreate,
    TaskDetailResponse,
    TaskFileInfo,
    TaskListItem,
    TaskListResponse,
    TaskCreateResponse,
    TaskReuseCreate,
    TaskPreviewRequest,
    TaskPreviewResponse,
)
from app.middleware.jwt_auth import get_current_user, require_agreement
from app.tasks import get_arq_pool
from app.services.ffmpeg_service import detect_kind
from app.services import credit_service
from app.services.planner import preview_plan
from app.services.provider_config import providers_config


def _path_normalize(p: str) -> str:
    """路径规范化：统一分隔符、去掉末尾分隔符与空白，用于跨平台前缀比对。"""
    s = p.replace("\\", "/").strip().strip("'\"")
    while s.endswith("/"):
        s = s[:-1]
    return s


def _sensitive_dir_roots() -> list[str]:
    """返回应脱敏的服务器目录根（脱敏边界，按长度降序）。

    覆盖 settings.UPLOAD_DIR / RESULT_DIR。命令中的路径可能是相对路径
    （os.path.join 得到的 ./data/uploads/...，常见于测试）也可能是绝对路径
    （生产 /data/uploads/...、concat 列表内 abspath 等），故同时收录两者。
    """
    roots: set[str] = set()
    for raw in (settings.UPLOAD_DIR, settings.RESULT_DIR):
        if not raw:
            continue
        roots.add(_path_normalize(raw))                    # 保留原始（可能为相对）
        roots.add(_path_normalize(os.path.realpath(raw)))  # 绝对/真实路径（解析符号链接）
    return sorted(roots, key=len, reverse=True)


def _is_server_path(token: str, roots: list[str]) -> bool:
    """判断 token 是否为 UPLOAD_DIR / RESULT_DIR 下的真实文件路径（目录识别）。

    仅当 token 本身以敏感根开头时才判定为服务器路径，从而：
    - 独立文件路径（-i 后、命令末尾输出、concat 列表等）命中 → 脱敏
    - 滤镜内嵌路径（subtitles=filename='...'、filter_complex 内参数等）不以根开头，
      保持原样（避免破坏 filter 语法）
    """
    norm = _path_normalize(token)
    if not norm:
        return False
    for root in roots:
        if norm == root or norm.startswith(root + "/"):
            return True
    return False


def _sanitize_ffmpeg(cmd: str | None) -> str | None:
    """目录识别脱敏：把命令中落在 UPLOAD_DIR/RESULT_DIR 下的真实文件路径
    抹去目录前缀、仅保留文件名；多条命令（&& 拼接）分行展示。

    相比旧的「精确字符串替换 input_paths/result_path」，目录识别无需枚举每个
    具体文件，即可覆盖输入、结果及所有中间/临时产物（reverse 分段 *_seg/*_rseg、
    *_silent、*_audio_rev、concat 列表文件、水印 _wm.png、多步链式中间文件等）。

    Returns:
        脱敏后的命令字符串（保留原命令逻辑，仅目录被替换为文件名）；空命令返回 None
    """
    if not cmd:
        return None
    roots = _sensitive_dir_roots()
    lines = []
    # 兼容两种命令边界：步内多命令以 " && " 连接；多步任务各步以换行拼接
    for line in cmd.replace("\n", " && ").split(" && "):
        # 逐 token 处理：仅替换以敏感根开头的路径 token，其余原样保留（含空 token 以还原空格）
        masked = [
            os.path.basename(_path_normalize(tok)) if _is_server_path(tok, roots) else tok
            for tok in line.split(" ")
        ]
        lines.append(" ".join(masked))
    return "\n".join(lines)


def _get_result_ext(task: Task) -> str | None:
    """从结果文件路径解析扩展名（不含点），供前端区分视频/音频以选择保存方式"""
    if not task.result_path:
        return None
    return os.path.splitext(task.result_path)[1].lstrip(".").lower() or None


def _get_plan_total_steps(task: Task) -> int | None:
    """从 task.plan（JSON 文本）解析总步数；无 plan 或无 steps 返回 None"""
    if not task.plan:
        return None
    try:
        plan = json.loads(task.plan)
        steps = plan.get("steps") if isinstance(plan, dict) else None
        return len(steps) if isinstance(steps, list) else None
    except json.JSONDecodeError:
        return None


def _store_preview_plan(task: Task, preview_plan: list | None) -> None:
    if not preview_plan or not isinstance(preview_plan, list) or not preview_plan:
        return
    task.plan = json.dumps({"steps": preview_plan}, ensure_ascii=False)
    if len(preview_plan) == 1:
        step0 = preview_plan[0] if isinstance(preview_plan[0], dict) else {}
        task.operation_type = step0.get("operation")
        task.ai_params = json.dumps(step0.get("params", {}), ensure_ascii=False)


def _get_task_files(db: Session, task: Task) -> list[TaskFileInfo]:
    """读取 task_files 记录（多文件任务）；单文件任务返回 [主文件]。"""
    stmt = select(TaskFile).where(TaskFile.task_id == task.task_id).order_by(TaskFile.seq)
    records = list(db.execute(stmt).scalars().all())
    if records:
        return [
            TaskFileInfo(
                seq=r.seq,
                original_filename=r.original_filename,
                file_size=r.file_size,
                kind=r.kind,
            )
            for r in records
        ]
    # 兼容：单文件任务（v1.1.3）无 task_files 记录
    kind = detect_kind(task.input_path) if task.input_path else "video"
    return [TaskFileInfo(seq=0, original_filename=task.original_filename,
                         file_size=task.file_size, kind=kind)]


router = APIRouter(prefix="/api/tasks", tags=["任务管理"])


def _resolve_preview_provider(user: User) -> str | None:
    """按 user.provider_id 解析生效 provider_id（不可用降级默认免费）。"""
    pid = user.provider_id or settings.DEFAULT_PROVIDER_ID
    spec = providers_config.get_provider(pid)
    if spec and spec.enabled and spec.api_key.strip():
        return pid
    default = providers_config.get_default()
    if default and default.enabled and default.api_key.strip():
        return default.provider_id
    return None


@router.post("/preview", response_model=TaskPreviewResponse)
async def preview_task(
    req: TaskPreviewRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """执行前预检（阶段6/7）：AI 判断需求是可规划(plan)还是需澄清(clarify)。不创建任务。

    - 缺关键参数 → 返回 type=clarify + questions（前端追问后追加 clarify_history 再调）
    - 信息齐全 → 返回 type=plan + steps（底层 operation 列表，仅预览用）
    - 预检也是 LLM 调用，按 provider 倍率扣分（阶段7，付费模型才扣）
    """
    provider_id = _resolve_preview_provider(user)
    if provider_id is None:
        raise HTTPException(status_code=503, detail="AI 服务暂不可用，请稍后再试")
    spec = providers_config.get_provider(provider_id)

    def _on_usage(usage: dict) -> None:
        try:
            if spec is not None:
                credit_service.deduct_usage(db, user.id, spec, usage)
        except Exception:
            # 计费失败不阻断预检
            pass

    # v1.3：预检前已上传文件，解析 file_ids → 磁盘文件名清单（供 LLM 读到文件，减少无谓澄清）
    filenames: list[str] = []
    for fid in req.file_ids:
        matches = [f for f in os.listdir(settings.UPLOAD_DIR) if f.startswith(fid)]
        if not matches:
            raise HTTPException(status_code=400, detail=f"上传文件不存在或已过期: {fid}")
        filenames.append(matches[0])

    try:
        result = await preview_plan(
            provider_id, req.description, filenames, req.clarify_history, on_usage=_on_usage
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception:
        raise HTTPException(status_code=503, detail="AI 服务暂时不可用，请稍后再试")
    # discriminated union 自动按 type 序列化为 plan/clarify
    return result


@router.post("", response_model=TaskCreateResponse, status_code=201)
async def create_task(
    req: TaskCreate,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """提交处理任务（v1.3）：按 user.provider_id 校验可用模型 → 创建任务 + task_files → 入队 arq"""
    # 1. 服务可用性校验（v1.3：按 user.provider_id 选模型，不再读 APIKey。
    #    实际模型由 process_task 运行时解析；此处仅确认至少一个可用模型可放行）
    pid = user.provider_id or settings.DEFAULT_PROVIDER_ID
    spec = providers_config.get_provider(pid)
    if not (spec and spec.enabled and spec.api_key.strip()):
        spec = providers_config.get_default()
    if not (spec and spec.enabled and spec.api_key.strip()):
        raise HTTPException(status_code=503, detail="AI 模型服务暂不可用，请稍后再试")

    # 2. 解析 file_ids（v1.2.0：file_ids 优先；v1.1.3：file_id 兼容）
    file_ids = req.file_ids if req.file_ids else ([req.file_id] if req.file_id else [])
    if not file_ids:
        raise HTTPException(status_code=400, detail="file_ids 不能为空")

    # 3. 校验所有上传文件存在
    resolved: list[tuple[str, str, int]] = []  # [(input_path, original_filename, file_size)]
    for fid in file_ids:
        matches = [f for f in os.listdir(settings.UPLOAD_DIR) if f.startswith(fid)]
        if not matches:
            raise HTTPException(status_code=400, detail=f"上传文件不存在或已过期: {fid}")
        path = os.path.join(settings.UPLOAD_DIR, matches[0])
        resolved.append((path, matches[0], os.path.getsize(path)))

    # 4. 创建任务记录
    task_id = uuid.uuid4().hex
    task = Task(
        user_id=user.id,
        task_id=task_id,
        original_filename=req.original_filename or resolved[0][1],
        file_size=resolved[0][2],
        input_path=resolved[0][0],   # 主文件（seq 0），兼容现有查询
        task_description=req.description,
        status="pending",
    )
    # v1.3.0：预检确认快照提前落库（process_task 据此跳过二次 AI 拆解）
    _store_preview_plan(task, req.preview_plan)
    db.add(task)
    db.commit()
    db.refresh(task)

    # 5. 写入 task_files（v1.2.0：多文件；单文件可选写，不写也兼容）
    for seq, (path, name, size) in enumerate(resolved):
        db.add(TaskFile(
            task_id=task.task_id,
            file_id=file_ids[seq],
            input_path=path,
            original_filename=name,
            file_size=size,
            seq=seq,
            kind=detect_kind(path),
        ))
    db.commit()

    # 6. 入队 arq 异步任务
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

    if file_filter == "video":
        query = query.filter(
            Task.original_filename.like("%.mp4%") | Task.original_filename.like("%.avi%") |
            Task.original_filename.like("%.mov%") | Task.original_filename.like("%.mkv%") |
            Task.original_filename.like("%.flv%") | Task.original_filename.like("%.wmv%") |
            Task.original_filename.like("%.webm%")
        )
    elif file_filter == "audio":
        query = query.filter(
            Task.original_filename.like("%.mp3%") | Task.original_filename.like("%.wav%") |
            Task.original_filename.like("%.aac%") | Task.original_filename.like("%.flac%") |
            Task.original_filename.like("%.ogg%") | Task.original_filename.like("%.wma%") |
            Task.original_filename.like("%.m4a%")
        )

    total = query.count()
    tasks = cast(list[Task], query.order_by(Task.created_at.desc())
                 .offset((page - 1) * page_size).limit(page_size).all())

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
            result_filename=os.path.basename(t.result_path) if t.result_path else None,   # v1.2.4
            result_expired=(t.status == "success" and t.result_path and not os.path.isfile(t.result_path)),
            created_at=t.created_at,
        )
        for t in tasks
    ]

    return TaskListResponse(items=items, total=total, page=page, page_size=page_size)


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
    if task.user_id != user.id:
        raise HTTPException(status_code=404, detail="任务不存在")

    ai_params = None
    if task.ai_params:
        try:
            ai_params = json.loads(task.ai_params)
        except json.JSONDecodeError:
            ai_params = task.ai_params

    display_cmd = _sanitize_ffmpeg(task.ffmpeg_command)

    # v1.3：解析 plan 步数（total_steps）；无 plan 时视为单步
    total_steps = _get_plan_total_steps(task)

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
        result_filename=os.path.basename(task.result_path) if task.result_path else None,   # v1.2.4
        result_expired=(task.status == "success" and task.result_path and not os.path.isfile(task.result_path)),
        created_at=task.created_at,
        completed_at=task.completed_at,
        files=_get_task_files(db, task),   # v1.2.0 新增
        current_step=task.current_step,    # v1.3
        total_steps=total_steps,           # v1.3
    )


@router.post("/{task_id}/reuse", response_model=TaskCreateResponse, status_code=201)
async def reuse_task(
    task_id: str,
    req: TaskReuseCreate,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """继续处理：把旧任务结果文件复制为输入，创建独立的新任务（v1.2.4）。"""
    # 1. 校验旧任务
    task = cast(Task | None, db.query(Task).filter_by(task_id=task_id).first())
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.user_id != user.id:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status != "success" or not task.result_path:
        raise HTTPException(status_code=400, detail="仅成功且含结果文件的任务可继续处理")
    if not os.path.isfile(task.result_path):
        raise HTTPException(status_code=410, detail="结果文件已过期，请重新处理")

    # 2. 复制结果文件到 UPLOAD_DIR，生成唯一 file_id
    result_ext = os.path.splitext(task.result_path)[1].lower()
    base_file_id = uuid.uuid4().hex
    base_filename = f"{base_file_id}{result_ext}"
    base_input_path = os.path.join(settings.UPLOAD_DIR, base_filename)
    shutil.copy2(task.result_path, base_input_path)
    base_size = os.path.getsize(base_input_path)

    # 3. 解析新增 file_ids（与 create_task 相同的存在性校验）
    new_inputs: list[tuple[str, str, int]] = []
    if req.file_ids:
        for fid in req.file_ids:
            matches = [f for f in os.listdir(settings.UPLOAD_DIR) if f.startswith(fid)]
            if not matches:
                raise HTTPException(status_code=400, detail=f"上传文件不存在或已过期: {fid}")
            p = os.path.join(settings.UPLOAD_DIR, matches[0])
            new_inputs.append((p, matches[0], os.path.getsize(p)))

    # 4. 创建新任务（结果副本为主文件，即 seq 0）
    new_task_id = uuid.uuid4().hex
    new_task = Task(
        user_id=user.id,
        task_id=new_task_id,
        original_filename=os.path.basename(task.result_path),
        file_size=base_size,
        input_path=base_input_path,
        task_description=req.description,
        status="pending",
    )
    # v1.3.0：reuse 同步支持预检确认快照（落库语义同 create_task）
    _store_preview_plan(new_task, req.preview_plan)
    db.add(new_task)
    db.commit()
    db.refresh(new_task)

    # 5. 写入 task_files：结果副本 seq 0，新增文件从 seq 1 起
    all_inputs = [(base_input_path, os.path.basename(task.result_path), base_size)] + new_inputs
    all_file_ids = [base_file_id] + (req.file_ids or [])
    for seq, (path, name, size) in enumerate(all_inputs):
        db.add(TaskFile(
            task_id=new_task.task_id,
            file_id=all_file_ids[seq],
            input_path=path,
            original_filename=name,
            file_size=size,
            seq=seq,
            kind=detect_kind(path),
        ))
    db.commit()

    # 6. 入队 arq 异步任务
    pool = await get_arq_pool()
    if pool:
        await pool.enqueue_job("process_media_task", new_task_id)

    return TaskCreateResponse(task_id=new_task_id, status="pending")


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
