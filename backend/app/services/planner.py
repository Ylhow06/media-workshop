"""管线规划模块（v1.3）：plan 拆解、纠错 replan、预检澄清（阶段6）。

复用 llm_service（低层 OpenAI 兼容调用）。planner 负责业务语义：
- 组装 user message（文件列表 + 用户描述）
- 用 8 个通用 tool（prompts.TOOLS，阶段5 由 23 operation 合并而来）让 AI
  一次返回多个 tool_calls（数组顺序即执行顺序）
- 每个 tool_call 是「通用 tool + action + params」，经 tool_mapping.resolve
  映射回底层 operation 有序 steps [{operation, params}]，供执行器使用
- 无 tool_call（AI 表示暂不支持等）→ 抛 ValueError(UNSUPPORTED_MESSAGE)
- 阶段6：preview_plan 用专用 preview_response tool 做执行前预检
  （可规划 plan / 需澄清 clarify）
"""

import json
import logging
from typing import cast

from app.services.llm_service import chat_completions
from app.services.operation_config import missing_required_params
from app.services.prompts import SYSTEM_PROMPT, TOOLS, UNSUPPORTED_MESSAGE
from app.services.step_describe import describe_step
from app.services.tool_mapping import resolve as resolve_tool

logger = logging.getLogger(__name__)


def _build_user_message(description: str, filenames: list[str]) -> str:
    """组装 user message（带序号文件名列表 + 用户要求），与旧 deepseek/agnes 一致"""
    file_list = "\n".join(f"{i}: {name}" for i, name in enumerate(filenames))
    return f"文件列表:\n{file_list}\n\n用户要求: {description}"


def _tool_calls_to_steps(tool_calls: list, filenames: list[str]) -> list[dict]:
    """把接口返回的原始 tool_calls（通用 tool + action）映射为有序底层 operation steps。

    Args:
        tool_calls: LLM 返回的 tool_calls
        filenames: 上传文件名称列表（顺序 0 起，长度=上传文件数，用于 source_ctx 校验 upN）

    Returns:
        [{"operation": <底层 operation 名>, "params": {...}, "sources": [...]}, ...]
        sources: 有序 [{role, ref}]，ref 顺序即传给 builder 的 input_paths 顺序

    Raises:
        ValueError: 通用 tool/action 无法映射到底层 operation 时 / sources 非法
    """
    steps: list[dict] = []
    source_ctx = {"upload_count": len(filenames)}
    # 当前可引用的最大前序步下标：处理第 i 个 step 时仅可引用 step0..i-1（前向/自引用拒绝）
    allow_step_index = -1
    for tc in tool_calls or []:
        fn = (tc or {}).get("function", {}) or {}
        tool_name = fn.get("name")
        if not tool_name:
            continue
        args = fn.get("arguments") or "{}"
        try:
            params = json.loads(args)
        except (json.JSONDecodeError, TypeError):
            params = {}
        if not isinstance(params, dict):
            params = {}
        action = params.pop("action", None)
        if not isinstance(action, str) or not action:
            raise ValueError(f"通用 tool[{tool_name}] 缺少 action 子操作")
        action = cast(str, action)
        try:
            operation, op_params, sources = resolve_tool(
                tool_name, action, params, source_ctx, allow_step_index=allow_step_index
            )
        except Exception as e:
            # 记录失败发生的 tool/action/原始 params，便于复盘模型输出（如 sources 结构错乱）
            logger.warning(
                "步骤解析失败 tool=%s action=%s params=%s 错误=%s",
                tool_name, action, str(params)[:500], e,
            )
            raise
        steps.append({"operation": operation, "params": op_params, "sources": sources})
        # 本步已产出（其输出可被后续引用），允许后续 step 引用到本步
        allow_step_index += 1
    return steps


# AI 偶发只回文字（无 tool_call）时，追加一条纠正提示强制其用工具表达步骤。
# 借此避免"重试后正常"的偶发失败：多数模型会正确返回 tool_calls，偶尔仅回文字描述。
_NO_TOOL_RETRY_HINT = (
    "你上一次没有调用任何工具，而是用文字描述了步骤，这不符合要求。"
    "本次你必须直接通过调用工具（function call / tool_calls）来表达每一个可执行步骤，"
    "禁止用纯文字列出步骤。若确实无法用现有工具完成，再回复‘暂不支持此操作’。"
)

# 判定 AI 文本是否属于"明确表示无法完成"（此时不浪费一次纠正调用，直接失败给用户）
_UNSUPPORTED_MARKERS = ("暂不支持", "无法完成", "不支持此操作", "无法用工具", "不能完成")


def _looks_unsupported(text: str) -> bool:
    t = text or ""
    return any(m in t for m in _UNSUPPORTED_MARKERS)


async def plan_operation(
    provider_id: str,
    description: str,
    filenames: list[str],
    on_usage=None,
) -> list[dict]:
    """AI 把用户描述拆解为有序 steps（底层 operation）。

    v1.3 方案①：AI 偶发只回文字、无 tool_call 时，追加一次带纠正提示的调用
    （tool_choice=required 强制走工具），命中该偶发而非直接判失败；若明确表达
    "暂不支持"则不纠正，直接失败。网络异常仍由调用方（process_task）重试。

    Args:
        provider_id: 平台内置模型 provider_id
        description: 用户任务描述
        filenames: 上传文件名称列表（按上传顺序）
        on_usage: 可选 usage 回调，透传给 llm_service 供上层计费

    Returns:
        [{"operation": ..., "params": {...}}, ...]，顺序即执行顺序

    Raises:
        ValueError: AI 明确暂不支持 / 纠正后仍无有效 tool_call
        httpx 相关异常: 由调用方重试
    """
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _build_user_message(description, filenames)},
    ]
    result = await chat_completions(
        provider_id, messages, tools=TOOLS, tool_choice="auto", on_usage=on_usage
    )

    if not result.tool_calls:
        text = (result.message or "").strip()
        # 明确表示无法完成 → 不纠正，直接失败
        if not _looks_unsupported(text):
            # 偶发回文字：把 AI 上次的文本作为 assistant 消息，追加纠正 user 提示，
            # 并用 tool_choice=required 强制其走工具调用。
            corrected_messages = list(messages) + [
                {"role": "assistant", "content": text or ""},
                {"role": "user", "content": _NO_TOOL_RETRY_HINT},
            ]
            result = await chat_completions(
                provider_id, corrected_messages,
                tools=TOOLS, tool_choice="required", on_usage=on_usage,
            )

    if not result.tool_calls:
        text2 = (result.message or "").strip()
        logger.warning("plan_operation 无有效 tool_calls，回复原文: %s", text2[:300])
        raise ValueError(text2 or UNSUPPORTED_MESSAGE)

    steps = _tool_calls_to_steps(result.tool_calls, filenames)
    if not steps:
        logger.warning("plan_operation 解析后 steps 为空")
        raise ValueError(UNSUPPORTED_MESSAGE)
    logger.info("planner 拆出 %d 步 plan", len(steps))
    logger.debug("plan steps=%s", json.dumps(steps, ensure_ascii=False)[:2000])
    return steps


async def replan_operation(
    provider_id: str,
    description: str,
    filenames: list[str],
    remaining: list[dict],
    failed_step_index: int,
    failed_operation: str,
    error: str,
    on_usage=None,
) -> list[dict]:
    """纠错 replan：把失败信息回传 AI，重出从失败步起的剩余 steps。

    Args:
        provider_id: 模型 provider_id
        description: 原始用户描述
        filenames: 上传文件名称列表
        remaining: 失败时尚未执行/需重试的步骤（含失败步）
        failed_step_index: 失败步骤在 remaining 中的下标（0 起）
        failed_operation: 失败的操作名
        error: 失败原因
        on_usage: 可选 usage 回调，透传给 llm_service 供上层计费

    Returns:
        新的剩余 steps（AI 重规划），由调用方从失败步重跑
    """
    remaining_preview = json.dumps(
        {"steps": remaining[failed_step_index:]}, ensure_ascii=False
    )
    instruction = (
        f"{_build_user_message(description, filenames)}\n\n"
        f"前面已规划了若干步骤，其中第 {failed_step_index + 1} 步操作 "
        f"{failed_operation} 执行失败：{error}。\n"
        f"请重新输出从该失败步起（含失败步本身，可修正参数或改用更稳妥的操作）"
        f"需要继续执行的步骤。已完成、无需重做的步骤不要再次输出。\n"
        f"原始剩余步骤参考：{remaining_preview}"
    )
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": instruction},
    ]
    result = await chat_completions(
        provider_id, messages, tools=TOOLS, tool_choice="auto", on_usage=on_usage
    )

    if not result.tool_calls:
        text = (result.message or "").strip()
        raise ValueError(text or UNSUPPORTED_MESSAGE)

    steps = _tool_calls_to_steps(result.tool_calls, filenames)
    if not steps:
        logger.warning("replan_operation 解析后 steps 为空")
        raise ValueError(UNSUPPORTED_MESSAGE)
    logger.info("planner replan 产出 %d 步剩余 steps", len(steps))
    logger.debug("replan steps=%s", json.dumps(steps, ensure_ascii=False)[:2000])
    return steps


# ═══════════════════ 预检澄清（阶段6） ═════════════════════════════

# 8 个通用 tool 名与 action 简表（preview 系统提示用）
_PREVIEW_TOOL_GUIDE = (
    "codec(format/compress/extract_audio/resolution); "
    "timeline(trim/speed/reverse); transform(rotate/flip/crop); "
    "overlay(watermark/image_watermark/subtitle); "
    "audio_effect(volume/pitch/denoise); video_enhance(enhance/denoise); "
    "combine(merge_videos/merge_audios/mix_audio); "
    "audio_track(replace/add_track/remove)"
)

# 各 action 的 params 标准键对照（与 tool_mapping.MAPPING 白名单 / prompts.TOOLS 保持一致）。
# 模型若自造同义键（如倍速写 ratio/rate/times 而非 speed），会被白名单过滤丢弃 → 误判
# "缺必填参数" → 反复自动澄清（真实样本：拼接开倍速，speed 值已答多次仍循环追问变速缺倍速）。
_PREVIEW_PARAM_GUIDE = (
    "步骤的 params 必须使用下面列出的标准参数键，禁止自造/改写同义键"
    "（如变速倍速写 speed，不要写 ratio/rate/times）。\n"
    "- codec.format: output_format；codec.compress: quality 或 target_size_mb；"
    "codec.resolution: target_resolution\n"
    "- timeline.trim: start_time/duration/end_time（时间，如 5s/00:00:05）；"
    "timeline.speed: speed（倍速数值）\n"
    "- transform.rotate: direction（90/180/270）；transform.flip: axis（h/v）；"
    "transform.crop: aspect_ratio（如 16:9 / 9:16 / 1:1）\n"
    "- overlay.watermark: text（必填）+ position + font_size；"
    "overlay.image_watermark: position + scale；overlay.subtitle: font_size\n"
    "- audio_effect.volume: volume；audio_effect.pitch: semitones\n"
    "- video_enhance.enhance: strength\n"
    "- combine.merge_audios/mix_audio: output_format\n"
    "另：步骤引用前序步骤产物时 step 序号 0 起——step0=第 1 步产物、step1=第 2 步产物。"
)

_PREVIEW_SYSTEM = (
    "你是多媒体处理任务的预检助手。用户将给出已上传文件列表与其处理需求，"
    "你需要判断该需求的关键执行参数是否明确。"
    "\n可用子操作：\n" + _PREVIEW_TOOL_GUIDE +
    "\n\n规则：\n"
    "- 已上传文件列表在用户消息顶部，行号 'i: 文件名' 即文件引用序号 upN；"
    "请基于这些真实文件名/类型判断，不要追问'要处理哪个文件''文件是什么格式'等"
    "本可从文件列表得知的问题。\n"
    "- 若所有关键参数都已明确，输出 decision=plan，并给出按顺序执行的 steps"
    "（每步 tool+action+params；sources 放在步骤顶层，用有序 ref 引用 upN/stepK）。"
    "单步即可完成则只给 1 步。\n"
    "- 若缺少执行所必需的关键参数（如压缩要目标质量/大小、加水印要水印文字与位置、"
    "变速要倍速等），输出 decision=clarify，列出最多 3 个最关键的澄清问题。\n"
    "- clarify 的每个 question 需给唯一 key、面向用户的中文问题 question、输入形式 "
    "input(text 自由文本 / select 下拉) 与 options(select 时的候选项)。"
    "若该问题就是某步骤的必填参数，key 尽量用其标准参数键（speed/text/volume/"
    "semitones/quality/target_size_mb/output_format/target_resolution 等）。\n"
    "- steps 的 params 不要包含 action 字段；action 单列在 step 顶层；"
    "也不要把视频/图片等输入角色写进 params（video/image/audio_index 等一律不认）。\n"
    "- 双输入步骤（overlay.image_watermark、overlay.subtitle、audio_track 的 replace/add_track）"
    "必须在步骤顶层 sources 给恰好 2 个有序引用：**首位是视频、次位是图片/字幕/音频**；"
    "角色由位置决定，不要写进 params。\n"
    "\n参数键规范：\n" + _PREVIEW_PARAM_GUIDE
)

# 预检专用工具（结构化：一次 tool_call 表达 plan 或 clarify）
# ═════════════ 缺必填参数自动澄清（v1.3.0）═════════════════════════════════
# operations.yaml 声明每个 operation 的 required/any_of 后，模型产出的 plan 若漏关键
# 参数（如文字水印漏 text），preview 不再产出"坏 plan"交给用户确认，而是转成结构化
# 澄清问题让用户补全（数据源自 operations.yaml params 元数据，不靠模型自问自答）。
_OPERATION_LABELS: dict[str, str] = {
    "convert_format": "转码/转格式", "compress": "压缩", "trim": "裁剪",
    "adjust_resolution": "调整分辨率", "add_watermark": "添加文字水印",
    "change_speed": "变速", "adjust_volume": "音量调节",
    "pitch_shift": "音高调节", "crop": "画面裁剪",
}
_PARAM_LABELS: dict[str, str] = {
    "output_format": "目标格式", "target_resolution": "目标分辨率",
    "text": "水印文字内容", "speed": "倍速", "volume": "音量倍率",
    "semitones": "变调半音数", "aspect_ratio": "目标宽高比",
    "quality": "压缩质量", "target_size_mb": "目标大小(MB)",
    "start_time": "开始时间", "duration": "持续时长", "end_time": "保留末尾时长",
}
_PARAM_OPTIONS: dict[str, dict] = {
    "output_format": {"input": "select",
                      "options": ["mp3", "mp4", "avi", "mov", "wav", "aac", "flac", "mkv", "ogg"]},
    "target_resolution": {"input": "select", "options": ["480p", "720p", "1080p", "4k"]},
    "quality": {"input": "select", "options": ["low", "medium", "high"]},
}


def _required_param_questions(operation: str, params: dict) -> list[dict]:
    """把 operation 缺失的必填参数转成 preview 澄清问题（最多 3 个）。"""
    missing = missing_required_params(operation, params)
    questions: list[dict] = []
    for key in missing[:3]:
        single = key.split("/")[0]      # any_of 组形如 "quality/target_size_mb"，取首键作标签
        label = _PARAM_LABELS.get(single, single)
        meta = _PARAM_OPTIONS.get(single, {"input": "text", "options": None})
        op_cn = _OPERATION_LABELS.get(operation, operation)
        questions.append({
            "key": f"required_{operation}_{single}",
            "question": f"“{op_cn}”还缺少必要参数：{label}，请补充。",
            "input": meta["input"],
            "options": meta["options"],
        })
    return questions


def _fill_params_from_history(operation: str, params: dict, history: list[dict]) -> None:
    """把 clarify_history 中已答的必填参数回填进步骤 params（v1.3.0）。

    自动澄清问题 key 形如 required_<operation>_<pk>（pk 为 operations.yaml 必填键）。
    当模型下轮 plan 仍把该值写到非标准键（如 ratio 替代 speed）或直接漏填时，
    这里按 metadata 确定性回填，避免"用户已答、系统仍反复追问同一参数"的澄清死循环。
    值原样回填即可：builder 内部会自行 float()/split() 处理类型。
    """
    answers: dict = {}
    for h in history or []:
        if isinstance(h, dict) and h.get("key"):
            answers[h.get("key")] = h.get("answer")
    if not answers:
        return
    for missing in missing_required_params(operation, params):
        for pk in missing.split("/"):
            key = f"required_{operation}_{pk}"
            val = answers.get(key)
            if val is None:
                val = answers.get(pk)
            if val not in (None, ""):
                params[pk] = val


PREVIEW_TOOL = {
    "type": "function",
    "function": {
        "name": "preview_response",
        "description": "返回预检结论：信息齐全给 plan(步骤)，缺必要参数给 clarify(澄清问题)",
        "parameters": {
            "type": "object",
            "properties": {
                "decision": {
                    "type": "string",
                    "enum": ["plan", "clarify"],
                    "description": "plan=可直接执行；clarify=需先澄清",
                },
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tool": {"type": "string", "enum": [
                                "codec", "timeline", "transform", "overlay",
                                "audio_effect", "video_enhance", "combine", "audio_track"]},
                            "action": {"type": "string"},
                            "params": {"type": "object"},
                            "sources": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "(可选)输入引用，ref 顺序即该步处理输入顺序。"
                                               "双输入操作（image_watermark/subtitle/audio_track 的 "
                                               "replace|add_track）须给恰好 2 个有序引用：首位视频、"
                                               "次位图片/字幕/音频。单文件操作可省略。ref: upN/stepK。",
                            },
                        },
                        "required": ["tool", "action"],
                    },
                    "description": "[decision=plan] 按顺序的步骤（sources 放本步骤顶层，与 params 平级）",
                },
                "questions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "key": {"type": "string"},
                            "question": {"type": "string"},
                            "input": {"type": "string", "enum": ["text", "select"]},
                            "options": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["key", "question", "input"],
                    },
                    "description": "[decision=clarify] 需澄清的问题（最多3个）",
                },
            },
            "required": ["decision"],
        },
    },
}


async def preview_plan(
    provider_id: str,
    description: str,
    filenames: list[str] | None = None,
    clarify_history: list[dict] | None = None,
    on_usage=None,
) -> dict:
    """执行前预检：AI 判断需求是可规划(plan)还是需澄清(clarify)。

    Args:
        provider_id: 平台内置模型 provider_id
        description: 用户任务描述
        filenames: 已上传文件磁盘名清单（顺序 0 起，供 LLM 读到文件名/类型，减少无谓澄清）
        clarify_history: 前端追加的澄清回答上下文（列表，保留返回给用户）
        on_usage: 可选 usage 回调，透传给 llm_service 供上层计费

    Returns:
        {"type": "plan", "steps": [{"operation", "params"}, ...]} 或
        {"type": "clarify", "questions": [...]}

    Raises:
        ValueError: AI 未返回有效 preview_response / 解析失败
    """
    file_lines = []
    for i, fn in enumerate(filenames or []):
        file_lines.append(f"{i}: {fn}")
    user_msg = "已上传文件列表（顺序=序号，行号即文件索引 upN）：\n" + "\n".join(file_lines) if file_lines else ""
    user_msg += f"\n用户需求: {description}"
    if clarify_history:
        # 说明式澄清为增量确认：保留用户上下文，避免 AI 反复问同一问题
        user_msg += (
            "\n\n用户补充/澄清：\n"
            + json.dumps(clarify_history, ensure_ascii=False)
        )

    messages = [
        {"role": "system", "content": _PREVIEW_SYSTEM},
        {"role": "user", "content": user_msg},
    ]
    result = await chat_completions(
        provider_id, messages, tools=[PREVIEW_TOOL], tool_choice="auto",
        on_usage=on_usage,
    )

    if not result.tool_calls:
        text = (result.message or "").strip()
        raise ValueError(text or UNSUPPORTED_MESSAGE)

    fn = (result.tool_calls[0] or {}).get("function", {}) or {}
    if fn.get("name") != "preview_response":
        logger.warning("preview_plan 返回非 preview_response 的 tool_call: %s", fn.get("name"))
        raise ValueError("AI 预检返回异常")
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except (json.JSONDecodeError, TypeError):
        logger.warning("preview_plan arguments 解析失败: %s", str(fn.get("arguments"))[:300])
        raise ValueError("AI 预检返回解析失败")
    logger.debug("preview_plan AI 返回=%s", json.dumps(args, ensure_ascii=False)[:2000])

    decision = args.get("decision")
    if decision == "plan":
        steps_out: list[dict] = []
        allow_step_index = -1
        for step in args.get("steps") or []:
            tool = step.get("tool")
            action = step.get("action")
            params = step.get("params") or {}
            if not isinstance(params, dict):
                params = {}
            # 兼容模型把 sources 放步骤顶层（PREVIEW_TOOL schema 顶层已声明 sources）：
            # params 未给 sources 时把 step.sources 并入，统一走 resolve 的引用解析。
            if "sources" not in params and isinstance(step.get("sources"), list):
                params["sources"] = step["sources"]
            # preview 无上传文件上下文：不传 source_ctx，upN 仅做语法/role 校验，
            # 越界强校验在执行侧（process_task 带真实 filenames）做。
            operation, op_params, sources = resolve_tool(
                tool, action, params, allow_step_index=allow_step_index
            )
            # v1.3.0：先把用户已答的必填参数（auto 澄清 key=required_<op>_<key>）
            # 确定性回填，再判缺参——防止模型把值写到非标准键（如 speed 写成 ratio）
            # 导致同一缺参被反复自动澄清（拼接开倍速死循环样本）。
            _fill_params_from_history(operation, op_params, clarify_history or [])
            # v1.3.0：模型产出的步骤缺必填参数（如文字水印缺 text）→ 不产出坏 plan，
            # 转 clarify 让用户补全（元数据来自 operations.yaml params）。
            if missing_required_params(operation, op_params):
                questions = _required_param_questions(operation, op_params)
                logger.info(
                    "preview 步骤 %s 缺必填参数，转澄清: %s",
                    operation, json.dumps(questions, ensure_ascii=False),
                )
                return {"type": "clarify", "questions": questions}
            # C(v1.3.0)：为展示生成自然语言描述，前端确认弹窗不再只显示 operation 名
            steps_out.append({
                "operation": operation,
                "params": op_params,
                "sources": sources,
                "describe": describe_step({"operation": operation}),
            })
            allow_step_index += 1
        if not steps_out:
            logger.warning("preview decision=plan 但 steps 为空")
            raise ValueError(UNSUPPORTED_MESSAGE)
        logger.info("preview 判定可规划：%d 步", len(steps_out))
        logger.debug("preview steps=%s", json.dumps(steps_out, ensure_ascii=False)[:2000])
        return {"type": "plan", "steps": steps_out}
    if decision == "clarify":
        questions = args.get("questions") or []
        if not questions:
            logger.warning("preview decision=clarify 但 questions 为空")
            raise ValueError("AI 预检未给出澄清问题")
        logger.info("preview 判定需澄清: %s", json.dumps(
            [q.get("key") for q in questions], ensure_ascii=False))
        return {"type": "clarify", "questions": questions}
    logger.warning("preview_plan decision 非法: %r", decision)
    raise ValueError("AI 预检 decision 非法")
