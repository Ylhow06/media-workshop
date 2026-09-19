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
    TaskReusePrepareResponse,
    TaskPreviewRequest,
    TaskPreviewResponse,
)
from app.middleware.jwt_auth import get_current_user, require_agreement
from app.tasks import get_arq_pool
from app.services.ffmpeg_service import detect_kind
from app.services import credit_service, text_guard
from app.services.plan_store import store_plan, total_steps as plan_total_steps
from app.services.planner import preview_plan
from app.services.provider_resolver import resolve_effective


def _ensure_text_limit(label: str, value, limit: int) -> None:
    """文本入参限长：超限返回 422（文案含上限与当前长度）。

    不用 pydantic 的 max_length：其校验失败响应体的 detail 是**数组**，而小程序统一按
    `(e && e.detail) || '默认文案'` 展示，数组会渲染成无意义内容。
    """
    if isinstance(value, str) and len(value) > limit:
        raise HTTPException(
            status_code=422,
            detail=f"{label}过长（上限 {limit} 字符），当前 {len(value)} 字符",
        )


def _ensure_clarify_items(items: list[dict] | None, label: str) -> None:
    """澄清条目限长：条数与单条文本都受限，避免多轮澄清把提示词逐轮放大。

    Args:
        items: `clarify_history` 或 `last_answers`（结构相同：{key, question, answer}）。
        label: 报错文案里的来源名。
    """
    if not items:
        return
    if len(items) > settings.MAX_CLARIFY_ITEMS:
        raise HTTPException(
            status_code=422,
            detail=f"{label}条数过多（上限 {settings.MAX_CLARIFY_ITEMS} 条）",
        )
    for entry in items:
        if not isinstance(entry, dict):
            continue
        for key, field_label in (("question", "问题"), ("answer", "回答")):
            _ensure_text_limit(
                f"澄清{field_label}", entry.get(key), settings.MAX_CLARIFY_ANSWER_CHARS
            )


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


def _load_reusable_task(
    db: Session,
    task_id: str,
    user: User,
    *,
    require_result_file: bool = True,
) -> Task:
    """取出「继续处理」的旧任务（归属、成功态、结果文件）。

    可继续条件由 prepare 与 reuse 共用，避免两条路径的判定漂移导致「预检通过但
    创建被拒」。

    Args:
        require_result_file: 是否要求结果文件仍在磁盘上。prepare 需要复制结果文件，
            故必须校验；reuse 改用预置副本、不再读结果文件，故只校验归属与成功态——
            否则「预置成功但结果随后过期」会把本可完成的继续处理误判为过期。

    Returns:
        校验通过的旧任务。

    Raises:
        HTTPException: 404 任务不存在或不属于当前用户；400 任务非成功态或无结果文件；
            410 结果文件已过期（仅 require_result_file=True 时）。
    """
    task = cast(Task | None, db.query(Task).filter_by(task_id=task_id).first())
    if not task or task.user_id != user.id:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status != "success" or not task.result_path:
        raise HTTPException(status_code=400, detail="仅成功且含结果文件的任务可继续处理")
    if require_result_file and not os.path.isfile(task.result_path):
        raise HTTPException(status_code=410, detail="结果文件已过期，请重新处理")
    return task


router = APIRouter(prefix="/api/tasks", tags=["任务管理"])


@router.post("/preview", response_model=TaskPreviewResponse)
async def preview_task(
    req: TaskPreviewRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """执行前预检：AI 判断需求是可规划(plan)还是需澄清(clarify)。不创建任务。

    - 缺关键参数 → 返回 type=clarify + questions（前端追问后追加 clarify_history 再调）
    - 信息齐全 → 返回 type=plan + steps（底层 operation 列表，仅预览用）

    Note:
        预检本身也是一次 LLM 调用，按生效模型的倍率扣分；生效模型与本次消耗随响应
        回报，前端据此提示降级、累加澄清消耗。
    """
    # 用户可控文本先限长：超长描述/澄清记录会放大提示词体量与模型成本
    _ensure_text_limit("任务描述", req.description, settings.MAX_DESCRIPTION_CHARS)
    _ensure_clarify_items(req.clarify_history, "澄清记录")
    _ensure_clarify_items(req.last_answers, "本轮澄清")

    # 选模型唯一入口 provider_resolver，统一含积分闸门（余额不足降级默认免费）
    resolution = resolve_effective(user)
    spec = resolution.spec
    if spec is None:
        raise HTTPException(status_code=503, detail="AI 服务暂不可用，请稍后再试")
    # 计费回调唯一入口：失败只记日志、不阻断预检；meter.spent 供前端累加澄清消耗
    meter = credit_service.make_usage_hook(db, user.id, spec)

    # 预检前已上传文件，解析 file_ids → 磁盘文件名清单（供 LLM 读到文件，减少无谓澄清）
    filenames: list[str] = []
    for fid in req.file_ids:
        matches = [f for f in os.listdir(settings.UPLOAD_DIR) if f.startswith(fid)]
        if not matches:
            raise HTTPException(status_code=400, detail=f"上传文件不存在或已过期: {fid}")
        filenames.append(matches[0])

    try:
        result = await preview_plan(
            spec.provider_id, req.description, filenames, req.clarify_history,
            clarify_round=req.clarify_round,
            last_answers=req.last_answers,
            on_usage=meter,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception:
        raise HTTPException(status_code=503, detail="AI 服务暂时不可用，请稍后再试")

    # 统一附带生效模型信息：多轮澄清期间每轮都会返回，前端只在最终 plan 时提示一次
    result["effective_provider_id"] = spec.provider_id
    result["effective_provider_name"] = spec.name
    result["downgraded"] = resolution.downgraded
    result["credits_spent"] = meter.spent
    return result


@router.post("", response_model=TaskCreateResponse, status_code=201)
async def create_task(
    req: TaskCreate,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """提交处理任务：按 user.provider_id 校验可用模型 → 创建任务 + task_files → 入队 arq。

    Note:
        模型解析统一含积分闸门：余额不足时降级默认免费模型（仍非 None 放行），
        仅当连默认免费模型都不可用时返回 None → 503。响应回报实际生效的模型。
    """
    _ensure_text_limit("任务描述", req.description, settings.MAX_DESCRIPTION_CHARS)

    # 1. 服务可用性校验（选模型唯一入口 provider_resolver）
    resolution = resolve_effective(user)
    if resolution.spec is None:
        raise HTTPException(status_code=503, detail="AI 模型服务暂不可用，请稍后再试")

    # 2. 解析 file_ids（file_ids 优先，兼容单 file_id）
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
        # 客户端直传的文件名只用于展示与模型上下文，落库前净化（换行会伪造提示词结构）
        original_filename=text_guard.sanitize_filename(req.original_filename or resolved[0][1]),
        file_size=resolved[0][2],
        input_path=resolved[0][0],   # 主文件（seq 0），兼容现有查询
        task_description=req.description,
        status="pending",
    )
    # 预检确认快照提前落库（process_task 据此跳过二次 AI 拆解）
    store_plan(task, req.preview_plan)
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

    return TaskCreateResponse(
        task_id=task_id,
        status="pending",
        effective_provider_id=resolution.spec.provider_id,
        effective_provider_name=resolution.spec.name,
        downgraded=resolution.downgraded,
    )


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
    total_steps = plan_total_steps(task)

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


@router.post("/{task_id}/reuse/prepare", response_model=TaskReusePrepareResponse)
async def prepare_reuse(
    task_id: str,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """把旧任务结果预置为可引用的上传文件，返回其 file_id 供预检使用。

    预检只接受已存在于 UPLOAD_DIR 的 file_id，而旧结果文件此前是在 reuse 内部才复制
    并生成 id，预检阶段拿不到它；把复制提前到预检之前，继续处理即可复用与普通提交
    相同的 upN 语义。

    Note:
        依赖用 require_agreement 与 reuse 保持一致：若此处放行而 reuse 拒绝，预置的
        副本会立刻变成孤儿文件。用户取消时前端用 DELETE /api/upload/{file_id} 清理。

    Raises:
        HTTPException: 503 无可用模型（预检本身要调 LLM）；其余见 _load_reusable_task。
    """
    # 选模型唯一入口（统一含积分闸门）：预检会用该模型，故此处先判可用性
    if resolve_effective(user).spec is None:
        raise HTTPException(status_code=503, detail="AI 模型服务暂不可用，请稍后再试")

    task = _load_reusable_task(db, task_id, user)

    result_ext = os.path.splitext(task.result_path or "")[1].lower()
    file_id = uuid.uuid4().hex
    # 副本名必须与 file_id 同前缀：预检与创建都按前缀在 UPLOAD_DIR 中定位文件
    staged_path = os.path.join(settings.UPLOAD_DIR, f"{file_id}{result_ext}")
    shutil.copy2(task.result_path, staged_path)

    return TaskReusePrepareResponse(
        file_id=file_id,
        original_filename=os.path.basename(task.result_path or ""),
        file_size=os.path.getsize(staged_path),
        kind=detect_kind(staged_path),
    )


@router.post("/{task_id}/reuse", response_model=TaskCreateResponse, status_code=201)
async def reuse_task(
    task_id: str,
    req: TaskReuseCreate,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """继续处理：以预置的基础文件副本为输入，创建独立的新任务。

    Note:
        base_file_id 由 reuse/prepare 预置（预检阶段作为 up0），此处直接采用该副本而
        不再自行复制——否则预检看到的文件与实际执行的文件会是两份不同副本，「所见即
        所得」的确认快照失去意义。模型解析与 create_task 同源（含积分闸门），否则该
        路径会在负积分下继续使用付费模型扣费。

    Raises:
        HTTPException: 400 base_file_id 缺失或对应文件不存在；其余见 _load_reusable_task。
    """
    _ensure_text_limit("任务描述", req.description, settings.MAX_DESCRIPTION_CHARS)

    # 1. 服务可用性校验（选模型唯一入口 provider_resolver）
    resolution = resolve_effective(user)
    if resolution.spec is None:
        raise HTTPException(status_code=503, detail="AI 模型服务暂不可用，请稍后再试")

    # 2. 校验旧任务（不校验结果文件：本次输入是预置副本，结果过期不影响继续处理）
    task = _load_reusable_task(db, task_id, user, require_result_file=False)
    display_name = os.path.basename(task.result_path or "")

    # 3. 采用预置副本（预检阶段已用它作为 up0）
    if not req.base_file_id:
        raise HTTPException(status_code=400, detail="base_file_id 不能为空")
    matches = [f for f in os.listdir(settings.UPLOAD_DIR) if f.startswith(req.base_file_id)]
    if not matches:
        raise HTTPException(status_code=400, detail="基础文件不存在或已过期，请重新继续处理")
    base_input_path = os.path.join(settings.UPLOAD_DIR, matches[0])
    base_size = os.path.getsize(base_input_path)

    # 4. 解析新增 file_ids（与 create_task 相同的存在性校验）
    new_inputs: list[tuple[str, str, int]] = []
    if req.file_ids:
        for fid in req.file_ids:
            matches = [f for f in os.listdir(settings.UPLOAD_DIR) if f.startswith(fid)]
            if not matches:
                raise HTTPException(status_code=400, detail=f"上传文件不存在或已过期: {fid}")
            p = os.path.join(settings.UPLOAD_DIR, matches[0])
            new_inputs.append((p, matches[0], os.path.getsize(p)))

    # 5. 创建新任务（预置副本为主文件，即 seq 0）
    new_task_id = uuid.uuid4().hex
    new_task = Task(
        user_id=user.id,
        task_id=new_task_id,
        original_filename=display_name,
        file_size=base_size,
        input_path=base_input_path,
        task_description=req.description,
        status="pending",
    )
    # 预检确认快照落库语义同 create_task（有快照则执行期跳过二次 AI 拆解）
    store_plan(new_task, req.preview_plan)
    db.add(new_task)
    db.commit()
    db.refresh(new_task)

    # 6. 写入 task_files：预置副本 seq 0（展示名沿用结果文件名），新增文件从 seq 1 起
    all_inputs = [(base_input_path, display_name, base_size)] + new_inputs
    all_file_ids = [req.base_file_id] + (req.file_ids or [])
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

    # 7. 入队 arq 异步任务
    pool = await get_arq_pool()
    if pool:
        await pool.enqueue_job("process_media_task", new_task_id)

    return TaskCreateResponse(
        task_id=new_task_id,
        status="pending",
        effective_provider_id=resolution.spec.provider_id,
        effective_provider_name=resolution.spec.name,
        downgraded=resolution.downgraded,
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
