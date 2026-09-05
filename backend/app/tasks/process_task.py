"""arq 异步任务：AI 拆 plan → 执行器循环（多步 FFmpeg 链式）→ 更新任务状态。

v1.3（阶段3）重构：
- 由「一次 AI → 单条命令」改为「planner 拆 plan → 执行器循环」：
  1. 按 user.provider_id 从 provider_config 取模型（去 APIKey / service_mode 分支；
     provider 不存在/停用则降级默认免费模型兜底）
  2. planner 一次 LLM 拆出有序 steps（底层 operation）
  3. task.plan 落库；遍历 steps 链式执行（第 1 步输入=用户上传文件，
     第 N 步输入=第 N-1 步输出）；推进 task.current_step
  4. 分类纠错：build 抛 ValueError / run 失败 → replan（限次）重跑；
     replan 超限则整单失败并统一清理
  5. 中间步骤输出与临时文件统一清理，仅保留最终结果
- 单步任务（plan 长度 1）退化为等价现有流程，行为不变。

v1.2.0 保留：多文件输入、build_ffmpeg_command、统一清理、失败也清理。
"""

import asyncio
import json
import logging
import os
import shutil
from datetime import datetime, UTC, timedelta
from urllib.parse import urlparse

from arq.connections import RedisSettings

from app.config import configure_logging, settings
from app.database import SessionLocal
from app.models.task import Task
from app.models.task_file import TaskFile
from app.models.user import User
from app.services import credit_service
from app.services.planner import plan_operation, replan_operation
from app.services.provider_config import providers_config
from app.services.ffmpeg_service import build_ffmpeg_command, run_ffmpeg, detect_kind
from app.services.operation_config import ops_config, missing_required_params

logger = logging.getLogger(__name__)
RESULT_RETENTION_SECONDS = 30 * 60  # 结果文件保留 30 分钟
MAX_REPLAN_COUNT = 1  # 规划类纠错 replan 限次

# arq worker 独立启动（`arq app.tasks.process_task.WorkerSettings`）不经过 main.py 的
# configure_logging；此处兜底配置（读取 settings.LOG_LEVEL），保证任务执行 / LLM 调用
# 日志在 worker 侧可观测。root 已有 handler（如 FastAPI 进程内）时不重复配置。
if not logging.getLogger().handlers:
    configure_logging()


def _safe_remove(path: str):
    """安全删除文件，忽略异常"""
    try:
        if path and os.path.isfile(path):
            os.remove(path)
            logger.info(f"已删除文件: {path}")
    except Exception as e:
        logger.warning(f"删除文件失败 {path}: {e}")


async def _schedule_cleanup(ctx, path: str):
    """入队延迟清理任务（30 分钟后执行）"""
    try:
        await ctx['redis'].enqueue_job(
            'cleanup_result_file', path,
            _defer_by=RESULT_RETENTION_SECONDS,
        )
        logger.info(f"已安排 {RESULT_RETENTION_SECONDS}s 后清理: {path}")
    except Exception as e:
        logger.warning(f"安排清理任务失败 {path}: {e}")


def _get_task_inputs(db, task: Task) -> list[dict]:
    """读取任务的全部输入文件。多文件从 task_files；单文件回退 tasks.input_path。"""
    records = db.query(TaskFile).filter_by(task_id=task.task_id).order_by(TaskFile.seq).all()
    if records:
        return [
            {
                "input_path": r.input_path,
                "original_filename": r.original_filename,
                "file_size": r.file_size,
                "kind": r.kind,
            }
            for r in records
        ]
    # 兼容单文件任务
    kind = detect_kind(task.input_path) if task.input_path else "video"
    return [{
        "input_path": task.input_path,
        "original_filename": task.original_filename,
        "file_size": task.file_size,
        "kind": kind,
    }]


def _cleanup_inputs(input_paths: list[str], temp_files: list[str]):
    """统一清理：全部输入文件 + 临时文件（concat 列表、水印 PNG、中间段等）"""
    for p in input_paths:
        _safe_remove(p)
    for tf in temp_files:
        _safe_remove(tf)


def _cleanup_workdir(workdir: str | None):
    """删除任务中间产物目录 RESULT_DIR/{task_id}/（含子目录递归）。"""
    if not workdir:
        return
    try:
        if os.path.isdir(workdir):
            shutil.rmtree(workdir, ignore_errors=True)
            logger.info(f"已删除中间产物目录: {workdir}")
    except Exception as e:
        logger.warning(f"删除中间产物目录失败 {workdir}: {e}")


def _step_workdir(task_id: str) -> str:
    """任务中间产物目录（RESULT_DIR/{task_id}），供中间步骤输出存放。"""
    return os.path.join(settings.RESULT_DIR, task_id)


def _resolve_step_inputs(
    sources: list[dict],
    upload_paths: list[str],
    upload_kinds: list[str],
    step_outputs: dict[int, str],
    step_idx: int,
) -> list[str]:
    """把 step.sources 解析为该步实际 input_paths（有序），并做 role 类型强校验。

    Args:
        sources: 规范化的 [{role, ref}]（ref 顺序即 input_paths 顺序）
        upload_paths: 上传文件全量路径（upN → 第 N 个）
        upload_kinds: 与 upload_paths 一一对应的 kind（detect_kind）
        step_outputs: {产出序号: 前序步骤输出路径}（已成功产出）
        step_idx: 本步在 plan 中的序号（校验 stepK 只能引用已产出的前序步）

    Returns:
        有序的 input_paths（供 build_ffmpeg_command）

    Raises:
        ValueError: source 引用越界 / 类型（role）不符
    """
    # sources 为空（单文件操作，AI 省略了 sources）：按线性链补默认输入
    #   第 1 步 → 主上传文件 up0；第 N>1 步 → 上一步输出（stepN-1）
    if not sources:
        if step_idx == 0:
            if not upload_paths:
                raise ValueError("没有可用输入文件")
            return [upload_paths[0]]
        prev = step_outputs.get(step_idx - 1)
        if prev is None:
            raise ValueError(f"缺少前序输出，无法作为第 {step_idx} 步输入")
        return [prev]

    resolved: list[str] = []
    for src in sources:
        ref = src.get("ref")
        role = src.get("role", "main")
        if isinstance(ref, str) and ref.startswith("up"):
            n = int(ref[2:])
            if n < 0 or n >= len(upload_paths):
                raise ValueError(f"source 引用越界: {ref}（共 {len(upload_paths)} 个上传）")
            path = upload_paths[n]
            actual_kind = upload_kinds[n] if n < len(upload_kinds) else detect_kind(path)
        elif isinstance(ref, str) and ref.startswith("step"):
            k = int(ref[4:])
            if k >= step_idx or k not in step_outputs:
                raise ValueError(f"source 前向/越界引用前序输出: {ref}（当前第 {step_idx} 步）")
            path = step_outputs[k]
            actual_kind = detect_kind(path)
        else:
            raise ValueError(f"source 引用非法: {ref!r}")
        # role 类型强校验（role=main 交给 _validate_inputs 的 kinds 集合校验，此处不苛求）
        if role != "main" and actual_kind != role:
            raise ValueError(
                f"source 类型不符：期望 {role}，实际 {actual_kind}: {path}"
            )
        resolved.append(path)
    return resolved


def _load_confirmed_steps(task: Task) -> list | None:
    """读取 create/reuse 阶段已落库的「预检确认快照」steps（v1.3）。

    process_task 运行前 task.plan 只可能由 create/reuse 提前写入，故非空即确认快照；
    解析失败返回 None（非错误，调用方回退 AI 拆解）。

    Returns:
        steps 列表；无确认快照 / 解析失败返回 None
    """
    if not task.plan:
        return None
    try:
        plan = json.loads(task.plan)
    except (json.JSONDecodeError, TypeError):
        return None
    steps = plan.get("steps") if isinstance(plan, dict) else None
    if not isinstance(steps, list) or not steps:
        return None
    return steps


def _validate_confirmed_steps(
    steps: list[dict],
    upload_paths: list[str],
    upload_kinds: list[str],
) -> None:
    """预检确认快照强校验：结构与引用合法性 + role 与真实上传类型一致性（v1.3）。

    在采用快照执行前做可静态判定的预检：
    - step 结构 / operation 合法性（operations.yaml 白名单）
    - sources 引用：ref 语法、upN 越界、stepK 前向/自引用
    - role 与真实类型：upN 引用的 role=image/audio/subtitle 须与上传扩展名 kind 一致
      （step 引用的最终类型由执行器 detect_kind 兜底；role=main 由 build 期 _validate_inputs 兜底）

    Raises:
        ValueError: 任一步骤校验失败（调用方清空快照并回退 AI 拆解）
    """
    if not steps or not isinstance(steps, list):
        raise ValueError("预检 plan 为空")
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ValueError(f"第 {idx + 1} 步结构非法: {step!r}")
        operation = step.get("operation")
        params = step.get("params")
        if not isinstance(operation, str) or not operation:
            raise ValueError(f"第 {idx + 1} 步缺少 operation")
        spec = ops_config.operations.get(operation)
        if spec is None:
            raise ValueError(f"第 {idx + 1} 步操作不受支持: {operation}")
        if not isinstance(params, dict):
            raise ValueError(f"第 {idx + 1} 步 params 非法: {params!r}")
        # v1.3.0：必填参数缺失（如 add_watermark 缺 text）→ 校验失败回退 AI 拆解，
        # 避免把缺参快照执行到一半才在 builder 报错（对应"系统异常: 'text'"案例）。
        missing = missing_required_params(operation, params)
        if missing:
            raise ValueError(
                f"第 {idx + 1} 步 {operation} 缺少必要参数: {', '.join(missing)}"
            )
        raw_sources = step.get("sources") or []
        if not isinstance(raw_sources, list):
            raise ValueError(f"第 {idx + 1} 步 sources 非法: {raw_sources!r}")
        # 显式 sources 数量对上界（单文件多填即拦，对应 136 类错误）与下界
        # （显式给了却不足 min，如 merge 只给 1 个）；空 sources 由执行器链式补默认，不在此限。
        if spec.inputs.max is not None and len(raw_sources) > spec.inputs.max:
            raise ValueError(
                f"第 {idx + 1} 步 {operation} 最多 {spec.inputs.max} 个输入，sources 给了 {len(raw_sources)} 个"
            )
        if len(raw_sources) and len(raw_sources) < spec.inputs.min:
            raise ValueError(
                f"第 {idx + 1} 步 {operation} 至少需 {spec.inputs.min} 个输入，sources 给了 {len(raw_sources)} 个"
            )
        for src in raw_sources:
            if not isinstance(src, dict):
                raise ValueError(f"第 {idx + 1} 步 sources 元素非法: {src!r}")
            ref = src.get("ref")
            role = src.get("role") or "main"
            if not isinstance(ref, str):
                raise ValueError(f"第 {idx + 1} 步 source 引用非法: {ref!r}")
            if ref.startswith("up"):
                try:
                    n = int(ref[2:])
                except ValueError:
                    raise ValueError(f"第 {idx + 1} 步上传引用非法: {ref}")
                if n < 0 or n >= len(upload_paths):
                    raise ValueError(
                        f"第 {idx + 1} 步上传引用越界: {ref}（共 {len(upload_paths)} 个上传）"
                    )
                actual_kind = (
                    upload_kinds[n]
                    if n < len(upload_kinds)
                    else detect_kind(upload_paths[n])
                )
                if role != "main" and actual_kind != role:
                    raise ValueError(
                        f"第 {idx + 1} 步 source 类型不符：期望 {role}，实际 {actual_kind}: {ref}"
                    )
            elif ref.startswith("step"):
                try:
                    k = int(ref[4:])
                except ValueError:
                    raise ValueError(f"第 {idx + 1} 步前序输出引用非法: {ref}")
                if k < 0 or k >= idx:
                    raise ValueError(f"第 {idx + 1} 步前向/越界引用前序输出: {ref}")
            else:
                raise ValueError(f"第 {idx + 1} 步未知的 source 引用: {ref}")


def _resolve_effective_provider_id(db, task: Task) -> str | None:
    """按 task.user.provider_id 解析生效的 provider_id（去 APIKey，v1.3）。

    降级规则（与协议 V4 一致）：
    - 所选 provider 不存在/停用/无可用 Key → 降级默认免费模型
    - 所选为付费 provider 但积分余额不足（<= CREDIT_DOWNGRADE_THRESHOLD）→ 降级默认免费
    返回 None 表示无任何可用模型（无法调用 AI）。
    """
    user = db.query(User).filter_by(id=task.user_id).first()
    pid = (user.provider_id if user and user.provider_id else None) or settings.DEFAULT_PROVIDER_ID

    spec = providers_config.get_provider(pid)
    if spec and spec.enabled and spec.api_key.strip():
        # 付费 provider 余额不足 → 降级默认免费
        if user is not None and credit_service.is_paid_and_insufficient(user, spec):
            default = providers_config.get_default()
            if default and default.enabled and default.api_key.strip():
                logger.warning(
                    f"task {task.task_id} 的付费 provider {pid} 积分不足，降级默认免费 "
                    f"{default.provider_id}"
                )
                return default.provider_id
        return pid

    # 降级默认免费模型
    default = providers_config.get_default()
    if default and default.enabled and default.api_key.strip():
        logger.warning(
            f"task {task.task_id} 的 provider {pid} 不可用，降级默认免费 {default.provider_id}"
        )
        return default.provider_id
    return None


def _fail_task(db, task: Task, message: str):
    """标记任务失败并落 completed_at"""
    task.status = "failed"
    task.error_message = message
    task.completed_at = datetime.now(UTC)
    db.commit()


async def process_media_task(ctx, task_id: str):
    """arq 异步任务：AI 拆 plan → 执行器循环 → 更新任务状态"""
    db = SessionLocal()
    temp_files: list[str] = []       # 临时文件（concat 列表、水印 PNG 等）
    workdir: str | None = None       # 中间产物目录 RESULT_DIR/{task_id}（进入执行器前为 None）
    deadline = datetime.now(UTC) + timedelta(seconds=settings.TASK_TOTAL_TIMEOUT_SECONDS)
    try:
        # 1. 查询任务
        task = db.query(Task).filter_by(task_id=task_id).first()
        if not task:
            return

        # 2. 读取全部输入文件
        inputs = _get_task_inputs(db, task)
        input_paths = [i["input_path"] for i in inputs]
        filenames = [i["original_filename"] for i in inputs]
        # 2b. 上传文件 kind 列表（供 sources role 强校验 / 确认快照校验）
        upload_kinds = [i.get("kind") or detect_kind(i["input_path"]) for i in inputs]

        # 3. 解析模型 provider（去 APIKey，不可用降级默认免费）
        provider_id = _resolve_effective_provider_id(db, task)
        if provider_id is None:
            _fail_task(db, task, "AI 服务暂不可用，请稍后再试")
            _cleanup_inputs(input_paths, temp_files)
            return

        # 4. 状态 → processing
        task.status = "processing"
        task.current_step = 0
        db.commit()

        # 4b. 计费回调：每次 LLM 调用（plan）后按 usage×credit_multiplier 扣分。
        #     计费失败只记日志，不阻断任务主流程。
        spec = providers_config.get_provider(provider_id)

        def _on_usage(usage: dict) -> None:
            try:
                if spec is not None:
                    credit_service.deduct_usage(
                        db, task.user_id, spec, usage, task_id=task.task_id
                    )
            except Exception as e:
                logger.warning("task %s 计费失败: %s", task.task_id, e)

        # 5. 获取 plan：优先采用 create 阶段落库的「预检确认快照」（v1.3）。
        #    无快照或快照校验失败 → 回退 AI 拆解（瞬时失败重试 1 次）
        steps = _load_confirmed_steps(task)
        if steps is not None:
            try:
                _validate_confirmed_steps(steps, input_paths, upload_kinds)
                logger.info("task %s 采用预检确认快照（%d 步）", task.task_id, len(steps))
            except ValueError as e:
                logger.warning(
                    "task %s 预检确认快照校验失败，回退 AI 拆解: %s", task.task_id, e
                )
                steps = None
                task.plan = None
                db.commit()

        if steps is None:
            for attempt in range(2):
                try:
                    steps = await plan_operation(
                        provider_id, task.task_description, filenames, on_usage=_on_usage
                    )
                    break
                except Exception as e:
                    if attempt == 1:
                        _fail_task(db, task, f"AI 服务暂时不可用: {e}")
                        _cleanup_inputs(input_paths, temp_files)
                        return
                    await asyncio.sleep(1)

        if not steps:
            _fail_task(db, task, "AI 无法解析任务，请换个说法重试")
            _cleanup_inputs(input_paths, temp_files)
            return

        # 6. plan 落库 + 兼容单步字段（确认快照已在 create 阶段落库，此处幂等重写）
        task.plan = json.dumps({"steps": steps}, ensure_ascii=False)
        if len(steps) == 1:
            task.operation_type = steps[0].get("operation")
            task.ai_params = json.dumps(steps[0].get("params", {}), ensure_ascii=False)
        db.commit()

        # 7. 执行器循环：pending 队列执行；每步按 sources 解析输入；失败分类纠错（replan）
        pending = list(steps)
        total_steps = len(steps)
        done = 0                       # 已成功完成的步数（= 已产出的 step 序号）
        step_outputs: dict[int, str] = {}   # 产出序号 → 输出文件路径（供 stepK 引用）
        step_cmds: dict[int, str] = {}      # 产出序号 → 该步命令（多步完整保留；replan 同一步覆盖旧规划）
        workdir = _step_workdir(task.task_id)  # 中间产物目录 RESULT_DIR/{task_id}
        result_path: str | None = None
        replan_count = 0

        while pending:
            # 全局超时预算检查
            if datetime.now(UTC) > deadline:
                _fail_task(db, task, "任务处理超时，请拆分后重试")
                _cleanup_inputs(input_paths, temp_files)
                _cleanup_workdir(workdir)
                return

            step = pending[0]
            operation = step.get("operation")
            params = step.get("params", {})
            step_idx = done               # 本步在已产出序列中的序号（引用前序需 < step_idx）

            # 当前正在执行第 (done+1) 步
            task.current_step = done + 1
            db.commit()

            # 6a. 解析本步 sources → 实际输入路径（role 强校验在 _resolve_step_inputs）
            step_sources = step.get("sources") or []
            logger.debug(
                "task %s 执行第 %d/%d 步 operation=%s params=%s sources=%s",
                task.task_id, done + 1, total_steps, operation, params,
                json.dumps(step_sources, ensure_ascii=False),
            )
            try:
                step_inputs = _resolve_step_inputs(
                    step_sources, input_paths, upload_kinds,
                    step_outputs, step_idx,
                )
            except ValueError as e:
                # 模型对线性链前序输出编号常有 0/1 偏移（把紧邻上一步写成 step1 而非 step0）。
                # 单输入步骤出现"前向/越界引用未产出步骤"时，回退到链式默认（上一步输出），
                # 使"先 X 再 Y"这类线性多步不被误判失败。
                if "前向" in str(e) and len(step_sources) <= 1:
                    logger.warning(
                        f"task {task.task_id} 第 {done + 1} 步 sources 前向引用，回退链式默认: {e}"
                    )
                    step_inputs = _resolve_step_inputs(
                        [], input_paths, upload_kinds, step_outputs, step_idx,
                    )
                else:
                    # 结构性/类型错（不该出现，planner 已校验；兜底 replan）
                    if replan_count >= MAX_REPLAN_COUNT:
                        _fail_task(db, task, f"任务规划无法继续: {e}")
                        _cleanup_inputs(input_paths, temp_files)
                        _cleanup_workdir(workdir)
                        return
                    replan_count += 1
                    new_pending = await _try_replan(
                        db, task, provider_id, pending, 0, operation, str(e),
                        input_paths, temp_files, workdir,
                        on_usage=_on_usage,
                    )
                    if new_pending is None:
                        return
                    pending = new_pending
                    continue

            # 6b. build 命令序列（单个操作可展开为多条命令，如分段倒放）
            try:
                is_last = len(pending) == 1
                if is_last:
                    # 末步输出到 RESULT_DIR/{task_id}.{ext}（= 最终结果，30 分钟后删）
                    out_dir = settings.RESULT_DIR
                    out_name = task.task_id
                else:
                    # 中间步输出到 RESULT_DIR/{task_id}/step{N}.{ext}（任务结束统一清）
                    os.makedirs(workdir, exist_ok=True)
                    out_dir = workdir
                    out_name = f"step{step_idx + 1}"
                try:
                    commands, output_path, step_temp = await build_ffmpeg_command(
                        step_inputs, out_dir, out_name,
                        operation, params,
                    )
                except (KeyError, TypeError) as e:
                    # KeyError/TypeError 多为 builder 缺必填参数（如文字水印缺 text，
                    # 原为直接索引 params["text"]）→ 记录后转规划类错误走 replan，
                    # 而非冒泡成"系统异常"。
                    logger.warning(
                        "task %s 第 %d 步 build 参数异常 op=%s params=%s: %r",
                        task.task_id, step_idx + 1, operation, params, e,
                    )
                    raise ValueError(f"{operation} 缺少必要参数或参数类型非法: {e}") from e
                temp_files.extend(step_temp)
            except ValueError as e:
                # 规划类错误（参数非法/操作不适用/输入校验失败/缺必填参数）→ replan
                if replan_count >= MAX_REPLAN_COUNT:
                    _fail_task(db, task, f"任务规划无法继续: {e}")
                    _cleanup_inputs(input_paths, temp_files)
                    _cleanup_workdir(workdir)
                    return
                replan_count += 1
                new_pending = await _try_replan(
                    db, task, provider_id, pending, 0, operation, str(e),
                    input_paths, temp_files, workdir,
                    on_usage=_on_usage,
                )
                if new_pending is None:
                    return
                pending = new_pending
                continue

            # 记录本步全部命令：按产出序号累积（多步保留每一步，最终换行拼接；
            # replan 重跑同一步时以同 key 覆盖，不残留旧规划）
            step_cmds[step_idx] = " && ".join(" ".join(c) for c in commands)
            task.ffmpeg_command = "\n".join(step_cmds[k] for k in sorted(step_cmds))
            db.commit()

            # 6c. 逐条执行命令（瞬时失败确定性重试 1 次；任一条失败则该步失败→replan）
            step_err: str | None = None
            for c in commands:
                ok, err = await run_ffmpeg(c)
                if not ok:
                    ok, err = await run_ffmpeg(c)   # 瞬时重试 1 次
                if not ok:
                    step_err = err or "文件处理失败"
                    break
            if step_err is not None:
                # 该步失败 → replan。中间产物（含此前已成功步骤输出）暂不清理，
                # 避免 AI 重出的步骤若要引用它们时找不到；任务最终终结才统一清。
                if replan_count >= MAX_REPLAN_COUNT:
                    _fail_task(db, task, step_err)
                    _cleanup_inputs(input_paths, temp_files)
                    _cleanup_workdir(workdir)
                    return
                replan_count += 1
                new_pending = await _try_replan(
                    db, task, provider_id, pending, 0, operation, step_err,
                    input_paths, temp_files, workdir,
                    on_usage=_on_usage,
                )
                if new_pending is None:
                    return
                pending = new_pending
                continue

            # 6d. 本步成功：记录输出，供后续 stepK 引用
            pending.pop(0)
            step_outputs[step_idx] = output_path
            done += 1
            if not pending:
                result_path = output_path

        # 8. 最终结果
        task.status = "success"
        task.result_path = result_path
        if result_path:
            task.result_size = os.path.getsize(result_path)
        task.current_step = total_steps
        task.completed_at = datetime.now(UTC)
        db.commit()

        # 9. 清理：全部上传输入 + 临时文件 + 中间产物目录（仅保留最终结果）
        _cleanup_inputs(input_paths, temp_files)
        _cleanup_workdir(workdir)

        # 10. 成功后安排结果文件 30 分钟后自动删除
        if result_path:
            await _schedule_cleanup(ctx, result_path)

    except Exception as e:
        # 兜底异常处理：标记失败 + 清理所有输入和临时/中间文件
        logger.exception("task %s 处理异常（已标记失败）: %s", task_id, e)
        try:
            task = db.query(Task).filter_by(task_id=task_id).first()
            if task:
                task.status = "failed"
                task.error_message = f"系统异常: {str(e)}"
                task.completed_at = datetime.now(UTC)
                db.commit()
                inputs = _get_task_inputs(db, task)
                _cleanup_inputs([i["input_path"] for i in inputs], temp_files)
                _cleanup_workdir(workdir)
        except Exception:
            pass
    finally:
        db.close()


async def _try_replan(
    db, task, provider_id: str, pending: list, failed_idx: int,
    failed_operation: str, error: str,
    input_paths, temp_files, workdir,
    on_usage=None,
) -> list | None:
    """调用 AI 重规划剩余 steps。失败返回 None（已标记任务失败 + 清理）。

    Args:
        workdir: 任务中间产物目录（失败清理一并删除）
        on_usage: 可选 usage 回调（计费），透传给 replan_operation

    Returns:
        list: 新的剩余 steps；None 表示 replan 失败，任务已标记 failed
    """
    try:
        new_pending = await replan_operation(
            provider_id, task.task_description, _filenames_from_task(db, task),
            pending, failed_idx, failed_operation, error,
            on_usage=on_usage,
        )
    except Exception as rerr:
        _fail_task(db, task, f"任务重规划失败: {rerr}")
        _cleanup_inputs(input_paths, temp_files)
        _cleanup_workdir(workdir)
        return None
    if not new_pending:
        _fail_task(db, task, "AI 重规划未能给出有效步骤")
        _cleanup_inputs(input_paths, temp_files)
        _cleanup_workdir(workdir)
        return None
    return new_pending


def _filenames_from_task(db, task: Task) -> list[str]:
    """从 task_files / task 读取文件名列表（供 replan 上下文）"""
    records = db.query(TaskFile).filter_by(task_id=task.task_id).order_by(TaskFile.seq).all()
    if records:
        return [r.original_filename for r in records]
    return [task.original_filename] if task.original_filename else []


async def cleanup_result_file(_ctx, file_path: str):
    """延迟清理结果文件（由 _schedule_cleanup 入队）"""
    _safe_remove(file_path)


# ── arq Worker 配置 ──────────────────────────────────────────────

# 从 REDIS_URL 构建 RedisSettings
_parsed = urlparse(settings.REDIS_URL)
_redis_settings = RedisSettings(
    host=_parsed.hostname or "localhost",
    port=_parsed.port or 6379,
    password=_parsed.password or None,
    database=int(_parsed.path.lstrip("/") or 0) if _parsed.path else 0,
)


class WorkerSettings:
    functions = [process_media_task, cleanup_result_file]
    redis_settings = _redis_settings
